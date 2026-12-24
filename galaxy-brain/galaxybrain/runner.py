"""The runner daemon: pull the conductor's bus, run at most one attempt, report by event.

This is the process that actually runs jobs. Everything it does is a consequence of four
decisions taken elsewhere, and the shape of this file is those four decisions:

**1. It PULLS. Nothing is ever pushed to it** (D-10, CONTRACT §10.1). Dispatch arrives by
tailing the conductor's bus from a persisted byte cursor. Cancellation arrives the same way
(`events.CANCEL_STATES`) — there is deliberately no inbound cancel route, because "no
inbound route can cause execution or mutation" is worth more than a cancel that takes effect
one tail sooner. The HTTP surface this daemon serves (`api.py`) is GET-only for the same
reason.

**2. Read first, act, ack last** (PROPOSALS §1.3). The cursor advances only past events
whose claim attempt has been *decided* — claim created, claim observed to already exist, or
the job refused with a durable record. A crash therefore replays, and replay is a no-op
because `claim.claim()` returns False and this daemon starts nothing. `claim()` returning
False is the mechanism, not an error.

**3. `transport.Unreachable` is NEVER a job failure** (CONTRACT §5.2). The laptop sleeps and
roams by design, and the first proof (T6.4) *requires* the lid closed mid-run. A runner that
cannot reach the conductor has learned nothing about its job: it keeps working and queues
results on its own bus, where federation collects them when the laptop returns. `Unauthorized`
is the opposite — a decision no retry changes — and is recorded loudly, still without
touching any job.

**4. `reconcile()` decides; this file emits** (CONTRACT §16.2). `claim.py` is pure and does
not import `bus`; one component decides outcomes and one publishes them. So startup
reconciliation here means: adopt the still-running child by re-registering it and emit
nothing yet (exactly one result when it ends), or write the done record and emit exactly one
`job-failed` citing the recorded pid and pid_start as evidence.

ORDER OF OPERATIONS FOR ONE DISPATCH, AND WHY IT IS THAT ORDER
--------------------------------------------------------------
    validate spec  ->  needs: held?  ->  requires: probes  ->  claim()  ->  worktree
      ->  spawn_to_file  ->  record_child()  ->  job-claimed  ->  job-running

The two refusals come first because they are free: a `needs:` name the runner does not hold
and a failing `requires:` probe are both `job-refused` **before a worktree exists**
(CONTRACT §6, PROPOSALS §2.4 — measured: host-a has no `stockfish`), so a missing
credential or a missing binary costs nothing rather than eight minutes and a checkout.

`claim()` comes before the spawn because a daemon that spawns first has already made an
attempt by the time it loses the race, which would make `O_EXCL` decoration. The claim
cannot carry a pid that does not exist yet, so the child's identity lands in the
`.child` sidecar immediately after `spawn_to_file` returns — two facts, two files, each
written once and atomically (CONTRACT §16.1).

One file is written here that CONTRACT §2 does not list: `jobs/<job_id>.spec`, the spec this
runner acted on. CONTRACT §10.1 requires `/api/jobs/<job_id>` to return the spec, and the
runner has no other copy — `job-queued` lives on the *conductor's* bus, which is read by
cursor and not kept. It is also what lets an adopted child's result know its artifact path
after a daemon restart. Flagged in the W2-A report rather than assumed.

SESSIONS ARRIVE THE SAME WAY, IN THE SAME ORDER (CONTRACT §16.28)
-----------------------------------------------------------------
    validate spec  ->  needs: held?  ->  requires: probes  ->  sessions.create()

`session-requested` is the conductor's intent on its own bus, exactly the shape `job-queued`
has, and this daemon acts on it while tailing — **nothing is pushed; the runner still pulls,
and §10.1's GET-only surface is untouched.** The order is the job's order for the job's
reasons: the two refusals are free, and a session that cannot have what it asked for should
cost nothing rather than a tmux session somebody then has to find and kill by hand. A refusal
is `session-refused`, the counterpart of `job-refused`, and the two vocabularies now run the
same course: requested -> unassigned | refused | started -> ended.

Two differences from a job, both deliberate:

* **There is no claim file.** A job's exclusion token is `O_EXCL` because two daemons may race
  for one job_id; a session's exclusion is the tmux server itself plus the session record, and
  `create()` refuses outright to touch a name that already exists. Replay safety therefore
  comes from the record: see `session_already_created`.
* **`needs:` is a gate, not a delivery.** The runner checks the named credentials are held on
  this machine and **discards the values** — `sessions.create()` has no way to accept them and
  will never grow one, because a session's environment would be a place a credential lives
  where §7's read-only stream can print it. §16.16 says it plainly: `needs` carries names the
  session module never resolves. If a session genuinely needs a secret in its environment, that
  is a job.

EXTENSION MODULES SEE ONLY VERIFIED EXEC LINES (C3)
--------------------------------------------------
The optional modules (`_ext_module`) are reached two ways. A request kind in `EXT_EXEC_HANDLERS` goes to its module's
`handle` only through `Runner._dispatch_ext`, which checks the addressing, the seen-set, the pinned conductor's
signature, its freshness window and the seen-set's room first, and marks the line seen after the call (R1); a raise out of the handler or its import is logged by type and decides the line, so it cannot stall the
bus. A tick hook in `TICK_HOOKS` gets the runner and acts on an exec kind only through `verified_exec` /
`verified_exec_events` (held by a static test).

WHAT AN UNREAPABLE CHILD'S RESULT LOOKS LIKE
--------------------------------------------
A child this process spawned is polled through its `Popen` and its exit code is real. A child
adopted after a restart was reparented to init and is no longer waitable, so its result
carries `exit_code: null` (`docs/EVENTS.md` §5.2: "do not treat null as 0") and its outcome
is decided by the artifact — present means done, absent means failed, and the reason says
which. That is the only honest verdict available, and it is why §4.3 requires the child's
output to be in a file from the first instant rather than in a pipe this daemon holds.

CANCELLATION IS TWO STAGES, AND THE MECHANISM IS PER-PLATFORM (CONTRACT §17.1)
-----------------------------------------------------------------------------
Ask, then insist. POSIX: SIGTERM to the process group, then SIGKILL after `KILL_GRACE_S`.
win32: `CTRL_BREAK_EVENT` to the process group (which requires the child to have been spawned
with `CREATE_NEW_PROCESS_GROUP` — §17.2, and it is why that flag is chosen at spawn time and
not at cancel time), then `taskkill /T /F` on the **tree**.

The win32 half is not the POSIX half with different numbers. Windows has no SIGTERM at all;
`Popen.terminate()` and `Popen.kill()` both reach `TerminateProcess`, which is immediate,
unblockable, and kills **one** process — and `claude` spawns children, so a naive port leaves
grandchildren holding the worktree. Hence `kill_windows`, hence the tree, and hence the extra
field: `job-cancelled` records WHICH STAGE ended the child, because a CTRL_BREAK exit and a
TerminateProcess exit are different facts and the bus carries facts.
"""
from __future__ import annotations

import collections
import importlib
import json
import os
import shutil
import platform
import secrets
import signal
import sys
import tempfile
import threading
import time

from . import __version__, peers_dir, state_home
from . import addresses as addresses_mod
from . import agents
from . import api
from . import bus
from . import claim
from . import creds
from . import dispatch as dispatch_mod
from . import events
from . import federation
from . import remotesig
from . import ids
from . import jobarchive
from . import jobbodies
from . import labels as labels_mod
from . import proc
from . import spec as spec_mod
from . import transport
from . import worktree as worktree_mod

try:
    # OPTIONAL BY CONTRACT, not by accident. The Windows runner is a jobs-only shape (OQ9,
    # CONTRACT §13): no tmux, therefore no sessions, therefore `sessions.py` may simply not be
    # in the install. `bin/gb` already guards its import the same way. A daemon that
    # refused to start because an optional module is absent would turn "this machine cannot
    # host sessions" into "this machine cannot run jobs".
    from . import sessions as sessions_mod
except ImportError:                              # pragma: no cover - jobs-only install
    sessions_mod = None

#: How long between bus polls when nothing is happening. A dispatch that waits two seconds
#: is invisible to a human and cheap for a machine that is otherwise doing the job's work.
POLL_S = 2.0

#: How often to emit `runner-health`. The conductor uses `agent_auth` off this event to
#: refuse placement on a runner whose auth dies inside a job's timeout (CONTRACT §6), so it
#: has to be fresher than a job is long, and much less frequent than a poll.
HEALTH_EVERY_S = 300

#: How often the conductor's own daemon prunes old job bodies (`jobbodies.prune`). Hourly is
#: plenty for a 7-day retention, and a pass with nothing old enough reads no bus at all.
PRUNE_EVERY_S = 3600

#: The `job-refused` reasons for a job body that never arrived (CONTRACT §4.1a). The reasons
#: for a body that arrived wrong are `spec.BODY_REASONS`.
BODY_MISSING = "body-missing"
BODY_FETCH_FAILED = "body-fetch-failed"

#: How often to re-read this machine's addresses. A dock, a Wi-Fi join or a DHCP renewal
#: changes them with no event this daemon can subscribe to portably, so it looks: one
#: interface listing every 15 s is nothing, and a runner that took five minutes to notice it
#: had moved would sit dark for five minutes (host-b, 2026-10-07).
ADDRESS_CHECK_S = 15

#: `--bind lan`: serve on loopback plus every LAN address `transport.is_allowed_bind` admits,
#: and re-bind as they change, instead of one address fixed at launch.
LAN_BIND = addresses_mod.LAN_BIND

#: Grace between the graceful and the forceful stage when a job is cancelled or times out. The
#: child gets a chance to flush its log — which is the only record of what it was doing.
KILL_GRACE_S = 5

#: The stage that actually ended a child, recorded in `job-cancelled` because CONTRACT §17.1
#: requires the payload to say which one it was: "a CTRL_BREAK exit and a TerminateProcess exit
#: are different facts and the bus carries facts". The same vocabulary is used on POSIX, where
#: the same distinction exists between a SIGTERM the agent handled and a SIGKILL it could not.
#:
#: `already-dead` is not a nicety: a job cancelled a moment after it finished on its own must
#: not be reported as having been killed, and an event that says "graceful" for a corpse
#: nobody signalled is a false fact.
KILL_STAGE_ALREADY_DEAD = "already-dead"
KILL_STAGE_GRACEFUL = "graceful"
KILL_STAGE_FORCEFUL = "forceful"
#: Signalling failed outright — no such process group, or not ours to signal. Distinct from
#: `already-dead` because it means we do not know that the tree is gone.
KILL_STAGE_UNREACHABLE = "unreachable"

#: Where the conductor's peer record lives — now owned by `transport` (CONTRACT §16.22, which
#: fixed the file `state_home()/conductor.json` and observed that nobody wrote it). These two
#: names stay here because this daemon is the record's oldest reader and callers import them
#: from here; the path, the reader, the validator and the WRITER are all one implementation in
#: `transport`, so a runner and `gb conductor set` cannot disagree about the file.
CONDUCTOR_FILE = transport.CONDUCTOR_FILE


def _ext_module(name):
    """`galaxybrain.<name>`, or None when this install does not have that module.

    Only that one absence is answered with None: a module that is there and fails to import something of its
    own raises, so a broken install is never mistaken for one without the feature.

    THE CONTRACT FOR WHAT THESE MODULES SEE (C3). A request handler (EXT_EXEC_HANDLERS) is called only by
    `Runner._dispatch_ext`, and only with a line addressed to this runner, not already decided, signed by its pinned conductor and inside the
    freshness window; the line is marked seen after the call returns or raises (R1); a raise
    out of it, or out of its import, is logged and the line is decided, so it cannot stall the bus. A tick hook
    (TICK_HOOKS) gets the runner itself, and when it acts on any remotesig.EXEC_KINDS line it must take that line from
    `Runner.verified_exec_events` or check it with `Runner.verified_exec` first.
    """
    full = "%s.%s" % (__package__, name)
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as exc:
        if exc.name != full:
            raise
        return None


def conductor_path():
    """`transport.conductor_path()` — see §16.22. Kept as a name, not as a second copy."""
    return transport.conductor_path()


def read_conductor():
    """`transport.read_conductor()` — `{}` when this runner has not been pointed anywhere."""
    return transport.read_conductor()


def write_json_private(path, obj, prefix=".spec-"):
    """Atomic 0600 write of one JSON object. temp + fsync + rename.

    Used for the spec sidecar. Private because a spec carries a prompt, and 0600 is the
    house default for everything under `state_home()` (a runner shares host-a with
    unrelated media workloads).
    """
    parent = os.path.dirname(os.path.abspath(path)) or "."
    try:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=prefix)
    try:
        # os.fchmod is ABSENT on win32 (raises AttributeError, not OSError), so a bare call
        # takes the whole claim down here — this is the line that silently killed every
        # command-job claim on the first Windows box (worktree created, then nothing). Guard
        # it like proc/transport do; where it is missing, chmod the path after the rename.
        fchmod = getattr(os, "fchmod", None)
        if os.name == "nt":
            if not proc.restrict_windows_acl(tmp):
                raise OSError("could not protect temporary Windows spec ACL"
                              + proc.acl_error_detail())
        elif fchmod is not None:
            fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(obj, sort_keys=True, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name == "nt":
            if not proc.restrict_windows_acl(path):
                raise OSError("could not protect Windows spec ACL" + proc.acl_error_detail())
        elif fchmod is None:
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


#: The permission mode the headless agent runs under (measured 2026-08-17, first proof). Plain
#: `claude -p` cannot even write its own artifact: every file write waits on an interactive
#: approval that never comes headlessly, so the job exits 0 with the artifact missing — which is
#: exactly what the first green re-run hit. `acceptEdits` is the SMALLEST mode that unblocks it:
#: it auto-accepts file edits **inside the disposable worktree** and nothing else. It does NOT
#: auto-accept Bash or other tools, so a job that needs to run shell commands unattended still
#: stalls — that broader policy (`bypassPermissions` / an allow-list) grants arbitrary command
#: execution on the runner and is a security decision reserved for the operator, not a default we pick.
#: Named here so the whole policy is one line to find and change.
AGENT_PERMISSION_MODE = "acceptEdits"


def default_argv(spec, worktree_path):
    """`claude -p <prompt> --permission-mode acceptEdits` in the job's worktree (T6.2).

    The permission mode is load-bearing, not cosmetic: without it `claude -p` cannot write the
    artifact the job exists to produce — it asks for approval that headless execution can never
    give (measured in the first proof). See `AGENT_PERMISSION_MODE`.

    `prompt_file` is read from the worktree rather than passed as a path, because the file
    is worktree-relative by contract (§16.7) and reading it here is where the containment
    rule can actually be enforced: `os.path.realpath` must still be inside the worktree
    after symlinks are followed. A spec that pointed at `~/.claude/.credentials.json` would
    otherwise turn a convenience field into a credential-exfiltration path.
    """
    # A COMMAND job runs its declared argv directly (a test suite, a build) — no `claude`, no
    # permission mode. This is the same `spawn_to_file` path claude uses, so a command job is
    # exactly what exercises the win32 spawn/cancel/pid branch with a REAL workload rather than a
    # synthetic one. The argv came off the wire as a validated list of strings (spec._validate_prompt
    # refuses a shell string), so no shell is interposed here.
    if spec.is_command():
        return list(spec.command)
    # WHICH agent runs a prompt job is `spec.agent` ("" -> claude, the default). The per-kind
    # argv lives in the `agents` registry so adding an agent is one entry there, not an edit
    # here. The claude branch is byte-for-byte what it always was — `agents._claude_invoke`
    # produces `["claude","-p",prompt,"--permission-mode","acceptEdits"]` — so the proven path
    # carries zero regression; `AGENT_PERMISSION_MODE` above stays the one place that policy is
    # named and is asserted equal to the registry's in the tests.
    kind = spec.agent or agents.DEFAULT
    if spec.prompt:
        return agents.invoke(kind, spec.prompt)
    target = os.path.realpath(os.path.join(worktree_path, spec.prompt_file))
    root = os.path.realpath(worktree_path)
    if not (target == root or target.startswith(root + os.sep)):
        raise ValueError("prompt_file escapes the worktree: %s" % spec.prompt_file)
    with open(target, "r", encoding="utf-8", errors="replace") as f:
        return agents.invoke(kind, f.read())


# ----- killing a child, per platform (CONTRACT §17.1) ------------------------
#
# Module-level functions rather than methods, for one reason: on darwin there is no way to
# deliver a CTRL_BREAK or to run `taskkill`, so the win32 stages have to be drivable with
# fakes. A method reaching for `os.kill` and `proc.taskkill_tree` through globals is a method
# no darwin test can drive, and §17 exists precisely because nobody wants to discover this
# code's shape while sitting at the box.


def _kill_result(stage, detail, signal_name="", tree_exit_code=None, terminated_pids=None):
    """One killing, described. Goes into `job-cancelled` verbatim (§17.1).

    `stage` is the fact the bus needs ("which stage ended it"); `detail` is the sentence a
    human reads; `signal_name`/`tree_exit_code`/`terminated_pids` are the mechanism, because
    "SIGTERM to the process group" and "taskkill terminated 4 processes" are different events
    and a payload that flattened them to `"killed": true` would make the two unfalsifiable.
    """
    return {
        "stage": stage,
        "detail": detail,
        "signal": signal_name,
        "tree_exit_code": tree_exit_code,
        "terminated_pids": list(terminated_pids or []),
    }


def _signal_group_posix(pid, sig):
    """Signal the child's process group, falling back to the bare pid. True if delivered.

    The group first because `spawn_to_file` used `start_new_session=True`: an agent that
    spawned its own tools leaves children a bare `kill` would not touch, and a leaked process
    on a runner outlives the job that made it and is invisible in every event this daemon
    emits.
    """
    try:
        os.killpg(os.getpgid(pid), sig)
        return True
    except OSError:
        try:
            os.kill(pid, sig)
            return True
        except OSError:
            return False


def kill_posix(pid, pid_start="", popen=None, grace_s=KILL_GRACE_S, alive_fn=None,
               sleep_fn=None, clock_fn=None):
    """SIGTERM the child's process group, then SIGKILL after a grace period.

    Returns a `_kill_result`. The two stages exist so the child can flush its log — which is
    the only record of what it was doing — and the grace period is bounded so a job that
    ignores SIGTERM still dies.

    A child we own becomes a zombie the instant it dies and stays visible to `alive()` until
    somebody reaps it, so the Popen's own verdict is the one that can tell "dead" from
    "dying" — otherwise every SIGTERM is followed by the full grace period and a pointless
    SIGKILL at a corpse.
    """
    alive_fn = alive_fn or proc.alive
    sleep_fn = sleep_fn or time.sleep
    clock_fn = clock_fn or time.time

    def dead():
        if popen is not None:
            return popen.poll() is not None
        return not alive_fn(pid, pid_start)

    if popen is not None and popen.poll() is not None:
        return _kill_result(KILL_STAGE_ALREADY_DEAD, "the child had already exited")
    stages = ((signal.SIGTERM, "SIGTERM", KILL_STAGE_GRACEFUL, grace_s),
              (signal.SIGKILL, "SIGKILL", KILL_STAGE_FORCEFUL, 0))
    for sig, name, stage, wait_s in stages:
        if not _signal_group_posix(pid, sig):
            if dead():
                return _kill_result(KILL_STAGE_ALREADY_DEAD,
                                    "no process to send %s to" % name)
            return _kill_result(KILL_STAGE_UNREACHABLE,
                                "%s could not be delivered to pid %s" % (name, pid),
                                signal_name=name)
        detail = "%s to the child's process group" % name
        if not wait_s:
            return _kill_result(stage, detail, signal_name=name)
        deadline = clock_fn() + wait_s
        while clock_fn() < deadline:
            if dead():
                return _kill_result(stage, detail, signal_name=name)
            sleep_fn(0.1)
    return _kill_result(KILL_STAGE_FORCEFUL, "SIGKILL to the child's process group",
                        signal_name="SIGKILL")


def kill_windows(pid, pid_start="", popen=None, grace_s=KILL_GRACE_S, signal_fn=None,
                 tree_kill_fn=None, alive_fn=None, sleep_fn=None, clock_fn=None,
                 job_kill_fn=None):
    """Two-stage cancellation for native win32 (CONTRACT §17.1). Returns a `_kill_result`.

    WHY THIS CANNOT BE THE POSIX FUNCTION WITH DIFFERENT SIGNAL NUMBERS. Windows has no
    SIGTERM. `Popen.terminate()` and `Popen.kill()` both map to `TerminateProcess`, which is
    immediate, unblockable, gives the child no chance to flush, and kills exactly **one**
    process — while `claude` spawns children. A naive port therefore leaves orphaned
    grandchildren holding the worktree, and on win32 an open handle means the worktree cannot
    even be deleted afterwards.

    Stage 1, graceful: `os.kill(pid, CTRL_BREAK_EVENT)`. This is `GenerateConsoleCtrlEvent`
    under the covers and it reaches the whole **process group** — which is why
    `spawn_to_file` must have used `CREATE_NEW_PROCESS_GROUP` (§17.2): that flag is what makes
    the child's pid a group id, and there is no way to add a running process to a new group
    afterwards. A child spawned without it can only ever be killed forcefully.

    Stage 2, forceful: `TerminateJobObject` on the Job Object the child was put in at spawn
    (`proc.terminate_job_object`), which reaches every descendant with no snapshot race. A child
    with no job here (assignment failed, or adopted after a restart) gets `taskkill /T /F /PID`,
    the tree with the snapshot race `proc.taskkill_tree` documents, by pid and never by name.

    **CONSOLE CAVEAT, and it decides how `fabricd` may be supervised on Windows.**
    `GenerateConsoleCtrlEvent` delivers to a process group *within the caller's console*. A
    daemon running in a console window has one; a daemon running as a Windows **service** (or
    otherwise in session 0) does not, and neither do its children. Stage 1 then cannot be
    delivered at all, `signal_fn` fails, and every cancellation on that machine is a
    `TerminateProcess` of the tree with no flush. The stage is recorded in the event precisely
    so this is visible in the bus rather than inferred from missing log tails. See the service
    design note in `install/install.ps1`.
    """
    signal_fn = signal_fn or os.kill
    tree_kill_fn = tree_kill_fn or proc.taskkill_tree
    job_kill_fn = job_kill_fn or proc.terminate_job_object
    alive_fn = alive_fn or proc.alive
    sleep_fn = sleep_fn or time.sleep
    clock_fn = clock_fn or time.time
    # `signal.CTRL_BREAK_EVENT` is 1 and exists only in the win32 build of the signal module,
    # so it is read defensively: this file is imported on darwin every time the suite runs.
    ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", 1)

    def dead():
        if popen is not None:
            return popen.poll() is not None
        return not alive_fn(pid, pid_start)

    if popen is not None and popen.poll() is not None:
        return _kill_result(KILL_STAGE_ALREADY_DEAD, "the child had already exited")

    delivered = True
    try:
        signal_fn(pid, ctrl_break)
    except (OSError, ValueError, AttributeError, SystemError):
        # Most likely causes, in order: the daemon has no console (a service), or the child was
        # not created with CREATE_NEW_PROCESS_GROUP so pid is not a group id. Both mean stage 1
        # is unavailable on this machine, not that the job is gone — so stage 2 still runs.
        delivered = False

    if delivered:
        deadline = clock_fn() + grace_s
        while clock_fn() < deadline:
            if dead():
                return _kill_result(KILL_STAGE_GRACEFUL,
                                    "CTRL_BREAK_EVENT to the child's process group",
                                    signal_name="CTRL_BREAK_EVENT")
            sleep_fn(0.1)

    prefix = "" if delivered else "CTRL_BREAK_EVENT could not be delivered; "
    try:
        by_job = job_kill_fn(pid)
    except Exception:                                     # noqa: BLE001 - fall back to taskkill
        by_job = False
    if by_job:
        return _kill_result(
            KILL_STAGE_FORCEFUL,
            "%sTerminateJobObject on the child's Job Object" % prefix,
            signal_name="TerminateJobObject")
    code, terminated = tree_kill_fn(pid)
    if code == 0:
        return _kill_result(
            KILL_STAGE_FORCEFUL,
            "%staskkill /T /F terminated %d process(es)" % (prefix, len(terminated)),
            signal_name="TerminateProcess", tree_exit_code=code, terminated_pids=terminated)
    if dead():
        return _kill_result(KILL_STAGE_ALREADY_DEAD,
                            "%staskkill exited %s and the tree is gone" % (prefix, code),
                            tree_exit_code=code, terminated_pids=terminated)
    return _kill_result(KILL_STAGE_UNREACHABLE,
                        "%staskkill exited %s and pid %s is still alive"
                        % (prefix, code, pid),
                        tree_exit_code=code, terminated_pids=terminated)


#: The remote-send kinds a runner takes in (brainstem/schema/events.md, "Remote send"). A narrow, fixed list, matched by name and
#: never by pattern: adding a kind here is a decision, not a side effect.
REMOTE_SEND_KINDS = federation.REMOTE_SEND_KINDS
#: The exec kinds (remotesig.EXEC_KINDS) this file handles itself; each handler verifies the signature after its own
#: cheap addressing and replay checks.
BUILTIN_EXEC_KINDS = ("job-queued", "session-requested", "job-cancel-requested")
#: The exec kinds handled by an optional extension module (C-01b), and which module. They reach that module ONLY through
#: `Runner._dispatch_ext`, which verifies the conductor's signature and freshness first (C3, R1): an extension handler never sees an
#: unverified exec line. Together with BUILTIN_EXEC_KINDS this is every remotesig.EXEC_KINDS member (tested), so a new
#: exec kind cannot be wired to a handler without going through one of the two.
EXT_EXEC_HANDLERS = (("project-open-requested", "projectops"),
                     ("project-evict-requested", "projectops"),
                     ("session-end-requested", "sessionend"))
#: The tick hooks (C-01b), called with the runner once per tick before the bus is fetched. A hook that acts on an exec
#: kind must do so only through `Runner.verified_exec` / `Runner.verified_exec_events` (C3).
TICK_HOOKS = ("lanefacts", "housekeeping")
#: The durable seen-set of signed session requests already decided (remotesig.ExecSeen), under the state home.
EXEC_SEEN_FILE = "exec-seen"
#: A line that fails its signature check is somebody's forgery or a misconfigured pin (the security review's C2). It
#: writes NOTHING durable (no done record, no file per line), so an impostor streaming forged lines can neither fill the
#: disk nor squat a job id a genuine line will use later. What it leaves is a counter (`Runner.signature_refusals`) and,
#: per kind and reason, at most one log line and one refusal on the bus per this many seconds, carrying how many were
#: folded into it. One line per ten minutes is enough for a human or the conductor to see that a runner is refusing
#: (a missing pin shows up within one poll) and too few for a flood to be anything but a counter.
SIGNATURE_REFUSAL_EVERY_S = 600
#: When each (kind, reason) last put a refusal line on the bus, under the state home (A'' C2-persist). The limiter above
#: lived in memory, so a gbd restart re-armed it and a restart loop multiplied the lines; this small owner-only file keeps
#: the last line's wall-clock time and running total per key. Written only when a line is emitted (at most once per key
#: per SIGNATURE_REFUSAL_EVERY_S), at most SIGNATURE_REFUSAL_KEYS keys (the kinds times the reason codes, an enum).
SIGNATURE_REFUSALS_FILE = "signature-refusals"
SIGNATURE_REFUSAL_KEYS = 32
#: A job's or session's `requires` probe result, kept per signed line so a line that stays undecided (an exception after
#: the probe, the cursor held, the line replayed every poll) probes once, not once per poll (A'' P6). Bounded, oldest out.
PROBE_CACHE_MAX = 256
#: Cancels for jobs this runner does not hold, kept UNVERIFIED until one of them could matter (A'' F4): verified only when
#: the job turns up here. Bounded per job and overall, oldest out.
PENDING_CANCELS_MAX = 1024
PENDING_CANCELS_PER_JOB = 4
#: A kept cancel line larger than this is dropped unverified (a genuine one is well under 2 KiB with its signature).
#: KNOWN LIMITS, stated: whoever can put lines on the stream this runner reads can still crowd the list (4 per job,
#: 1024 jobs) and so push out a genuine cancel that arrived BEFORE its job (the rare order); a cancel that arrives
#: after its job starts is verified at once and never waits here. And a kept cancel is judged fresh at first sight;
#: its job, signed before it, would itself be stale by the time a stale cancel mattered.
PENDING_CANCEL_MAX_BYTES = 8192


#: Backoff for a done record whose protected write failed: 5 s, doubling, at most 5 minutes.
DONE_RETRY_BASE_S = 5
DONE_RETRY_MAX_S = 300


def _done_backoff(attempts):
    return min(DONE_RETRY_MAX_S, DONE_RETRY_BASE_S * (2 ** max(0, int(attempts) - 1)))


class HoldBatch(Exception):
    """Raised by a line's handler when it cannot be DECIDED yet and must be read again: `handle_batch` stops at that line and
    does not advance the cursor past it, so the next tick replays it (the mirror's rule for a failed append)."""


def remotesig_nonce():
    """A fresh 128-bit challenge for the conductor's remote-send proof."""
    import secrets
    return secrets.token_hex(16)


class Runner(object):
    """One machine's runner daemon.

    Every collaborator that touches the outside world is injectable — `fetch`, `argv_for`,
    `probe_fn`, `now_fn` — not for elegance but because the alternative is a daemon whose
    only test is an integration test against a real conductor over a real network. The
    defaults are the production ones.
    """

    def __init__(self, name=None, bind="127.0.0.1", port=None, conductor=None,
                 fetch=None, argv_for=None, probe_fn=None, source=None,
                 poll_s=POLL_S, identity=None, platform_name=None, kill_hooks=None,
                 local_addresses=None, body_fetch=None, jobs_keep_days=None):
        #: Which platform's cancellation mechanism this daemon uses (§17.1). Injectable for
        #: the same reason `proc.pid_start` takes `platform=`: there is no win32 here, and the
        #: only alternative to a seam is shipping a kill path nobody has executed. `kill_hooks`
        #: carries the fakes for the calls a darwin process genuinely cannot make —
        #: `signal_fn`, `tree_kill_fn`, `alive_fn`, `sleep_fn`, `clock_fn`.
        #:
        #: SCOPE, stated so nobody reads more into it: this decides only how children are
        #: KILLED. `proc.spawn_to_file` and `proc.pid_start` still ask the real platform,
        #: because there is no way to fake a win32 process group into existence on darwin —
        #: so a Runner with `platform_name="win32"` on this laptop spawns a POSIX child and
        #: then cancels it through the win32 stages. That is the most a darwin test can drive,
        #: and it is exactly the part where the logic lives.
        self.platform_name = platform_name or proc.current_platform()
        self._kill_hooks = dict(kill_hooks or {})
        self.identity = identity if identity is not None else self._identity()
        self.fingerprint = self.identity.get("fingerprint") or ""
        self.name = self._resolve_name(name)
        self.labels = api.runner_labels(self.fingerprint)
        self.source = source or ("runner/%s" % self.name)
        #: `--bind lan` keeps every LAN address served and re-binds as they change; any
        #: other value is one fixed address, exactly as before.
        self.lan_mode = (str(bind or "").strip().lower() == LAN_BIND)
        self.bind = "127.0.0.1" if self.lan_mode else bind
        self.port = transport.DEFAULT_PORT if port is None else int(port)
        #: A record handed in is kept; one read from `conductor.json` is re-read each pass (`refresh_conductor`).
        self._conductor_given = isinstance(conductor, dict)
        self.conductor = dict(conductor) if self._conductor_given else read_conductor()
        #: This machine's current usable LAN addresses (`addresses.lan_addresses`), best first.
        #: Reported to the conductor and carried on every heartbeat.
        self.addresses = []
        self._local_addresses = local_addresses
        self._last_address_check = 0.0
        #: The address set last ACCEPTED by the conductor, and when. A report is due when the
        #: set differs or a heartbeat interval has passed.
        self._reported = None
        self._reported_at = 0.0
        #: addr -> (httpd, thread) for every socket this daemon is serving on.
        self._servers = {}
        self.poll_s = float(poll_s)
        #: `gbd --jobs-keep-days N` (LN-14): archive jobs finished more than N days ago, once a day,
        #: never forcing a worktree (`housekeeping.tick`). None = off. Only the daemon's argv sets
        #: it (set by the operator's service unit; a change there takes effect only on restart);
        #: nothing under the state home, and no file gb reads, does.
        self.jobs_keep_days = jobs_keep_days
        self.started_at = ids.now()
        self.stop = threading.Event()

        self._fetch = fetch
        #: `(digest, max_bytes) -> bytes` for a job body this machine does not hold — the
        #: conductor's `GET /api/job-bodies/<digest>` by default. Injectable like `fetch`.
        self._body_fetch = body_fetch
        self._last_prune = 0.0
        self._argv_for = argv_for or default_argv
        self._probe_fn = probe_fn or labels_mod.run_probes

        #: job_id -> a live-child record. The daemon's own view; the filesystem's view is
        #: the claim/done records, and `/api/jobs` reads those rather than this.
        self.running = {}
        #: This daemon instance, written into every claim it makes. A replay compares it to tell
        #: this instance's own orphaned claim from a concurrent daemon's (`held_claim_is_mine_to_decide`).
        self.instance_id = "%d-%s" % (os.getpid(), secrets.token_hex(6))
        #: job_id -> a decided outcome whose done record could not be written yet (the protected
        #: write failed): {record, attempts, error, next_at}. Retried by `retry_pending_done`.
        self._pending_done = {}
        self._clock = time.time
        #: Cancel intents seen on the bus for jobs this runner does not (yet) hold. Kept so
        #: a cancel that arrives in the same batch as its dispatch is not lost.
        self.cancelled = set()
        #: Last transport outcome, for `/api/health` and for a human reading the log. An
        #: absence is recorded, never converted into a job verdict.
        self.last_fetch_error = ""
        #: Names of the gb sessions this daemon is responsible for trimming. `sessions.py`
        #: names the runner as the ONE owner of `trim_stream` (a reader that trimmed would
        #: manufacture gaps for every other reader), and until now nobody owned it — so
        #: `RING_BYTES` was a constant with no enforcer. Populated at reconciliation from the
        #: records on disk and on every create, rather than by enumerating the tmux server:
        #: a daemon that listed a human's tmux fleet is one careless line from acting on it.
        self.session_names = set()
        #: (kind, reason) -> how many lines failed their signature check (C2), or were refused as stale sessions (N4).
        #: The last line's (wall time, total) per key is persisted (C2-persist), so a restart does not re-arm the limiter.
        self.wall_fn = time.time
        self._signature_refusal_last = self._load_refusal_marks()
        self.signature_refusals = dict((k, v[1]) for k, v in self._signature_refusal_last.items())
        #: Lines dropped because the seen-set already holds their signed payload: decided before, nothing to do.
        self.replays_dropped = 0
        #: Extension modules whose import failed, already logged this tick (C3): one line per module per tick.
        self._ext_broken_logged = set()
        self._probe_cache = collections.OrderedDict()
        #: job_id -> [unverified cancel lines] for jobs this runner does not hold yet (F4).
        self._pending_cancels = collections.OrderedDict()
        self._last_health = 0
        self._httpd = None
        self._http_thread = None

    # ----- identity and naming ---------------------------------------------

    def _identity(self):
        """This machine's peer identity. Created once, stable forever after (D-19).

        Tolerates failure: a runner that cannot write `peer/` still serves health, and a
        health response that says "no fingerprint" is a better diagnosis than a daemon that
        refused to start for a reason nobody can see.
        """
        try:
            return transport.ensure_identity()
        except Exception:
            return {}

    #: The pinned canonical name lives here, one line, 0644. It exists so a name resolved once
    #: never silently changes: see `_resolve_name`.
    NAME_PIN = "runner-name"

    def _name_pin_path(self):
        return os.path.join(state_home(), self.NAME_PIN)

    def _read_name_pin(self):
        """The pinned name, or "" if none has been written."""
        try:
            with open(self._name_pin_path(), "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def _pin_name(self, name):
        """Persist `name` as this host's canonical name and return it. Best-effort: a machine
        that cannot write its state dir still runs, it just re-derives next time."""
        name = (name or "").strip()
        if not name:
            return name
        if self._read_name_pin() == name:
            return name  # already pinned; don't churn the file's mtime every restart
        try:
            path = self._name_pin_path()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
            try:
                os.write(fd, (name + "\n").encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            pass
        return name

    def _resolve_name(self, explicit):
        """This host's ONE canonical runner name, resolved once per start and PINNED so it
        cannot silently change between restarts.

        WHY A PIN. The name appears in `source` and every `session` field on the bus, so a
        machine that renames itself forks its own health history and litters the fold with
        ghosts of its former names. The old fallback was the hostname, which on macOS flaps
        under DHCP (this Mac was seen as `Mac`, `My-MacBook`, then `laptop` inside an hour).
        Pinning makes the hostname a FIRST-TIME seed only; after that a rename is a DELIBERATE
        operator act, never a side effect.

        Precedence, highest first — each non-pin source also refreshes the pin, so the
        operator's latest deliberate statement always wins and becomes the new sticky default:
          1. `--name` (an explicit operator override at launch);
          2. the D-20 inventory entry for this fingerprint (the authoritative fleet record —
             editing it is the normal way to rename a host);
          3. `$GB_RUNNER_NAME` (falling back to `$FABRIC_RUNNER_NAME`);
          4. the pinned last-used name (the anti-flap: a known machine keeps its name even if
             the inventory is briefly unreadable or absent);
          5. the hostname, used only the very first time and then pinned.
        """
        explicit = (explicit or "").strip()
        if explicit:
            return self._pin_name(explicit)
        entry = labels_mod.read_inventory().get(self.fingerprint) or {}
        if entry.get("name"):
            return self._pin_name(entry["name"])
        env = (os.environ.get("GB_RUNNER_NAME")
               or os.environ.get("FABRIC_RUNNER_NAME") or "").strip()
        if env:
            return self._pin_name(env)
        pinned = self._read_name_pin()
        if pinned:
            return pinned
        try:
            import socket
            host = (socket.gethostname() or "runner").split(".")[0]
        except Exception:
            host = "runner"
        return self._pin_name(host)

    # ----- the bus ----------------------------------------------------------

    def cursor_path(self):
        """`state_home()/peers/<conductor>.cursor` — this runner's position in the
        conductor's bus.

        One of three unrelated cursor families (docs/EVENTS.md §3). **The fabric never
        writes `~/.cockpit/events.cursor`**: that is the conductor's own file, `cockpitd`
        never writes it either, and the cockpit's drain nudge is defined as bus size minus
        that cursor — a fabric process that advanced it would silently switch off the operator's
        unread-event detection.

        Computed, never created (CONTRACT §16.27). `bus.write_cursor` makes `peers/` when it
        actually records a position, so the directory's presence means "this runner has
        tailed a conductor at least once" rather than "somebody called a path helper".
        """
        peer = str(self.conductor.get("name") or "conductor")
        safe = "".join(c for c in peer if c.isalnum() or c in "._-") or "conductor"
        return os.path.join(peers_dir(), safe + ".cursor")

    def emit(self, ev):
        """Append one event to THIS machine's bus, after validating its shape.

        Validation before append because the bus is append-only and replayed forever: a
        malformed line cannot be withdrawn. A rejected event is dropped with its problems on
        stderr rather than written, since writing a line no consumer can parse is worse than
        writing none. `bus.append` returns False on a full disk and never raises.
        """
        problems = events.validate(ev)
        if problems:
            self.log("refusing to append a malformed event: %s" % "; ".join(problems))
            return False
        return bus.append(ev)

    def log(self, message):
        """The daemon's own diary. Not the bus, and never a credential.

        Deliberately stderr and not a bus event: the bus carries facts about jobs and
        runners, and a daemon's plumbing complaints would drown it. systemd/launchd captures
        this.
        """
        try:
            sys.stderr.write("gbd[%s] %s\n" % (self.name, message))
            sys.stderr.flush()
        except Exception:
            pass

    def fetch(self, offset):
        """`(text, new_offset)` from the conductor's bus, or raise a transport error.

        The default is `transport.fetch_since`, an authenticated read-only GET of the peer's
        `/api/bus` by byte offset. Injectable so the whole dispatch path is testable without
        a network — and so a single-machine test can point the runner at the conductor's bus
        file directly, which is exactly the deployment where the cockpit and the runner share
        one bus (CONTRACT §2).

        THE CONDUCTOR IS ALSO A RUNNER. A machine with no `conductor.json` IS the conductor
        (the same convention `federation.mirror_plan` and preflight use), and it tails its OWN
        local bus rather than refusing: it claims jobs whose assignee is its own fingerprint,
        runs them in a worktree, and reports on the very bus it is reading — no HTTP, no
        federation, because the events are already local. This is what lets the pilot run
        workloads on the laptop runner (PROPOSALS-PILOT-MIGRATION prereq 1.5) and is the exact
        same event stream a remote runner already tails over `/api/bus`, so the claim/decide
        path is unchanged: the conductor only ever claims its own fingerprint's jobs and
        advances past everything else, just as host-f does when it reads this bus.
        """
        if self._fetch is not None:
            return self._fetch(offset)
        if not self.conductor:
            return bus.read_from(offset)
        report = self.due_report()
        peer = dict(self.conductor)
        if report:
            peer["_report"] = addresses_mod.encode_report(report)
        if self.remote_send_proof_due():
            peer["_remote_send_nonce"] = remotesig_nonce()     # "prove remote send is on": answered with the conductor's signature
        result = transport.fetch_since(peer, offset)
        if report:
            self.report_sent(report, peer.get("_report_result"))
        self.note_remote_send(peer)
        return result

    def remote_send_proof_due(self):
        """True when the next pull must carry a nonce: the kill mark is there (only a proof made for THIS pull may clear it),
        or no proof was verified in the last `remotesig.PROOF_ASK_S`."""
        if os.path.lexists(os.path.join(state_home(), remotesig.FLEET_OFF_MARK)):
            return True
        at = getattr(self, "_remote_send_proven_at", None)
        return at is None or time.monotonic() - at > remotesig.PROOF_ASK_S

    def note_remote_send(self, peer):
        """Record what the conductor's last bus answer said about remote send. `remote-send-fleet-off` in this machine's state
        dir is the conductor's kill switch as this runner knows it: the target's stemd refuses while it is there, so the kill
        reaches every target, in-flight requests included.

        OFF IS BELIEVED FROM ANYONE; ON ONLY FROM THE CONDUCTOR (finding F1 on 8f23ba31: an impostor at the conductor's
        address said `on`, the mark went, and a request stopped by the kill was typed). The plain header and the fingerprint
        header are claims. So:
          * an answer that does not say "on", or names no fingerprint, sets the mark, at once;
          * the mark is CLEARED only by a proof made for this very pull: the conductor's signature (the key this runner pinned)
            over the nonce this pull sent (`remotesig.verify_statement`). No clock is trusted and an old proof cannot be
            shown again;
          * with no mark, "on" stays believed for `remotesig.PROOF_TTL_S` after the last verified proof. The runner starts
            asking again after `PROOF_ASK_S`, on every pull, so a conductor that fails to sign once is asked again two
            seconds later; an "on" with no new proof by the TTL sets the mark.
        A verified proof also carries the conductor's kill epoch, kept in `remote-send-kill-epoch` (it never goes down): a
        request signed at or before it is dead here whatever the mark says."""
        said_on = (peer.get("_remote_send") or "") == "on" and bool(peer.get("_fingerprint_stated"))
        nonce = peer.get("_remote_send_nonce") or ""
        mark = os.path.join(state_home(), remotesig.FLEET_OFF_MARK)
        fresh = False                                    # a proof verified for THIS pull
        if said_on and nonce:
            pinned = str((self.conductor or {}).get("fingerprint") or "").strip()
            why, doc = remotesig.verify_statement(peer.get("_remote_send_proof"), pinned, nonce)
            if not why:
                fresh = True
                self._remote_send_proven_at = time.monotonic()
                self._remote_send_ever_proven = True     # since this process started (N5: `held_for_first_proof`)
                remotesig.raise_kill_epoch(state_home(), doc["epoch"])
            elif why != getattr(self, "_remote_send_unproven", ""):
                self.log("remote send stays off: the conductor's answer said on but proved nothing (%s)" % why)
            self._remote_send_unproven = "" if fresh else why
        at = getattr(self, "_remote_send_proven_at", None)
        believed = said_on and (fresh or (at is not None and time.monotonic() - at <= remotesig.PROOF_TTL_S))
        if not believed:
            self._remote_send_proven_at = None
        self._remote_send_meta = {"state": peer.get("_remote_send") or "", "stated": bool(peer.get("_fingerprint_stated")),
                                  "proven": bool(believed)}
        try:
            if fresh:
                if os.path.lexists(mark):
                    os.unlink(mark)
            elif not believed and not os.path.lexists(mark):
                fd = os.open(mark, os.O_WRONLY | os.O_CREAT, 0o600)
                os.close(fd)
        except OSError:
            pass

    # ----- where this machine is (addresses.py) -----------------------------

    def refresh_addresses(self, force=False):
        """Re-read this machine's LAN addresses. True when the set changed.

        On a change in `--bind lan` mode the sockets follow (`rebind`), and the next pull of
        the conductor's bus carries a report, because a report is due whenever the set differs
        from the one the conductor last accepted.
        """
        clock = time.monotonic()
        if not force and clock - self._last_address_check < ADDRESS_CHECK_S:
            return False
        self._last_address_check = clock
        route_to = ""
        if self.conductor and not self.conductor.get("url"):
            route_to = str(self.conductor.get("host") or "")
        found = addresses_mod.lan_addresses(local=self._local_addresses, route_to=route_to)
        if found == self.addresses:
            return False
        if set(found) != set(self.addresses):
            self.log("addresses %s -> %s" % (", ".join(self.addresses) or "(none)",
                                              ", ".join(found) or "(none)"))
        self.addresses = found
        if self.lan_mode and self._servers:
            self.rebind()
        return True

    def due_report(self):
        """The report to send on this pull, or None. Only a runner with a remote conductor
        reports — the conductor itself has nobody to tell."""
        if not self.conductor or not self.fingerprint or not self.addresses:
            return None
        stale = time.monotonic() - self._reported_at >= HEALTH_EVERY_S
        if self._reported == tuple(self.addresses) and not stale:
            return None
        return addresses_mod.make_report(self.fingerprint, self.name, self.addresses,
                                         self.port)

    def report_sent(self, report, verdict):
        """The pull carrying `report` succeeded. A conductor too old to answer still counts
        as sent: retrying on every poll would not make it understand."""
        self._reported = tuple(report.get("addresses") or ())
        self._reported_at = time.monotonic()
        if verdict and verdict.startswith("ignored"):
            self.log("conductor %s our address report: %s"
                     % (self.conductor.get("name") or "?", verdict))

    # ----- one pass ---------------------------------------------------------

    def refresh_conductor(self):
        """Re-read `conductor.json` before a pass, so a rewritten record is the conductor tailed next. Read every time:
        an `(mtime_ns, size)` check can miss a rewrite, and this is who the runner obeys. False when the file is there
        but yields no record (half written, unreadable): no record would mean "I am the conductor", so the caller must
        not fetch."""
        if self._conductor_given:
            return True
        record = read_conductor()
        if not record and os.path.lexists(conductor_path()):
            return False
        if record != self.conductor:
            self.conductor = record
            # What was proven to, or reported to, the old record does not count for the new one.
            self._remote_send_proven_at = None
            self._reported = None
        return True

    def tick(self):
        """One pass: poll children, then tail the bus, then decide. Returns a small report.

        Children first, on purpose. A batch that dispatches work before collecting finished
        work would report a result later than it knew it, and a `job-done` whose timestamp
        is a poll interval late is a measurement nobody can trust afterwards.
        """
        self.retry_pending_done()
        known = self.refresh_conductor()
        report = {"finished": self.poll_children(), "handled": 0, "fetch_error": "",
                  # Trimmed here rather than after the fetch, because a session keeps printing
                  # while the conductor is unreachable and an unbounded ring buffer is the
                  # disk-eating credential store GROUND-UP §5.3 shrank the cockpit's capture to
                  # avoid. An absence of dispatch is not a reason to stop housekeeping.
                  "sessions_trimmed": self.trim_sessions()}
        self.maybe_prune_job_bodies()
        self._ext_broken_logged = set()
        # The tick hooks (C-01b). A hook acts on an exec kind (remotesig.EXEC_KINDS) only through verified_exec /
        # verified_exec_events (C3): it gets the whole runner, so that is a contract, held by a static test over the
        # hook modules. A raise is logged by type and never stops this tick's fetch below.
        for name in TICK_HOOKS:
            try:
                module = _ext_module(name)
                if module is not None:
                    module.tick(self)
            except Exception as exc:                  # noqa: BLE001 - an add-on never takes the daemon down
                self.log("%s tick failed: %s" % (name, type(exc).__name__))
        if not self.conductor and self._fetch is None:
            remotesig.observe_kill()                      # the conductor keeps its kill epoch even when no runner is asking
        if not known:
            self.last_fetch_error = "conductor.json is there but holds no record: nothing fetched"
            report["fetch_error"] = self.last_fetch_error
            return report
        offset, _extra = bus.read_cursor(self.cursor_path())
        try:
            text, new_offset = self.fetch(offset)
        except transport.Unreachable as exc:
            # THE LOAD-BEARING except. An absence is not a verdict: no job is failed, no
            # claim is released, no cursor moves. The lid is closed; the work continues.
            self.last_fetch_error = "unreachable: %s" % exc
            report["fetch_error"] = self.last_fetch_error
            return report
        except transport.Unauthorized as exc:
            # A decision by the far end that retrying will not change (a removed
            # admitted-peers line, a rotated token). Still not a job failure.
            self.last_fetch_error = "unauthorized: %s" % exc
            report["fetch_error"] = self.last_fetch_error
            self.log(self.last_fetch_error)
            return report
        except transport.TransportError as exc:
            self.last_fetch_error = "transport: %s" % exc
            report["fetch_error"] = self.last_fetch_error
            self.log(self.last_fetch_error)
            return report
        self.last_fetch_error = ""
        report["handled"] = self.handle_batch(text, new_offset)
        return report

    def handle_batch(self, text, new_offset):
        """Handle every event in a chunk, advancing the cursor only past decided ones.

        The batch's start offset is derived as `new_offset - len(bytes)` rather than from
        what we asked for, because a past-EOF read resets to 0 and replays (bus.read_from,
        CONTRACT §16.3). Each line's end offset is then exact, so the cursor can be left
        precisely after the last event that was *decided* — a crash mid-batch replays only
        the undecided tail, and the claim makes that replay a no-op.
        """
        handled = 0
        start = max(0, new_offset - len(text.encode("utf-8")))
        previous, _extra = bus.read_cursor(self.cursor_path())
        cursor = start
        for raw in bus.split_lines(text, True):       # "\n" only: a U+2028 or U+0085 inside a line is not an end
            line_end = cursor + len(raw.encode("utf-8"))
            line = raw.strip()
            if line:
                ev = bus.parse(line)
                if ev is not None:
                    self._line_offset = cursor        # where this line starts on the far bus (the intake stamps it)
                    try:
                        if self.handle_event(ev):
                            handled += 1
                    except HoldBatch as exc:
                        self.log("held at offset %d: %s" % (cursor, exc))   # read again next tick, nothing decided
                        break
                    except Exception as exc:                       # noqa: BLE001
                        # An undecided event: stop here and do NOT advance past it. The
                        # cursor stays behind this line, the next tick replays it, and the
                        # claim (if one was made) makes the replay harmless. Skipping it
                        # instead would lose a dispatch silently, which is the one outcome
                        # nobody can debug later.
                        self.log("undecided event at offset %d (%s): %r"
                                 % (cursor, type(exc).__name__, exc))
                        break
            cursor = line_end
        if cursor < previous:
            # Said out loud (finding F7 on 8f23ba31): the far bus answered shorter than this runner had read. A rotated bus
            # does that honestly; so does anything else answering at the conductor's address before the responder is
            # authenticated. Either way everything from here is a REPLAY, which claims make harmless (jobs: the claim;
            # remote send: remote-send-intake-seen).
            self.log("the conductor's bus position went BACK from %d to %d: lines from there are read again" % (previous, cursor))
        if cursor != previous:
            # Written only when the position actually moved — including *backwards*, which is
            # what a far-end shrink looks like from here (bus.read_from replays from 0). An
            # unconditional write would fsync a cursor file every poll forever for nothing.
            try:
                bus.write_cursor(self.cursor_path(), cursor)
            except OSError as exc:
                # A cursor we could not persist means the next tick replays this batch, and
                # replay is a no-op by construction (the claim). Taking the daemon down over
                # it would turn a full disk into a stopped fabric.
                self.log("could not persist the cursor at %d: %s" % (cursor, exc))
        return handled

    def handle_event(self, ev):
        """Act on one bus line. True when it was ours to act on.

        Three states matter to a runner: `job-queued` addressed to this machine,
        `job-cancel-requested` for a job it holds, and `session-requested` addressed to this
        machine (CONTRACT §16.28 — the conductor's intent, acted on by pull exactly as a job
        is). Everything else on the conductor's bus — hook events, other runners' results, its
        own mirrored lines — is somebody else's.
        """
        state = ev.get("state")
        if state == "job-queued":
            return self.handle_queued(ev)
        if state == "job-cancel-requested":
            return self.handle_cancel(ev)
        if state == events.SESSION_REQUEST_STATE:
            return self.handle_session_request(ev)
        if state in REMOTE_SEND_KINDS:
            return self.handle_remote_send(ev)
        module_name = dict(EXT_EXEC_HANDLERS).get(state)
        if module_name is not None:
            return self._dispatch_ext(module_name, ev)
        return False

    def _dispatch_ext(self, module_name, ev):
        """Hand one extension exec line to `galaxybrain.<module_name>.handle`, VERIFIED FIRST (C3). The only way an
        extension handler is reached.

        In the order the built-in handlers use, cheapest first:
          1. addressed to me? (`for_me` on the body's `assignee`) -> not mine: False, no ssh-keygen, no import;
          2. already decided? (the seen-set, keyed on the signed payload) -> dropped and counted, nothing acts;
          3. signed by the pinned conductor? -> `refuse_unverified` (rate-limited log, nothing durable), decided;
          4. signed recently? (`remotesig.exec_freshness` on the signed ts) -> refused as `stale-signature`
             (rate-limited per (kind, reason) like a forgery, nothing durable), decided, NOT marked: the window refuses
             every later copy too (R1);
          5. room in the seen-set? -> refused as `seen-set-full` with an ALARM, decided, NOT marked (fail closed, as
             `handle_session_request` does: admitting it would need a live entry forgotten) (R1);
          6. the module: absent -> False (not ours, as before); its import raises -> logged once per tick, decided;
          7. the module's `handle`: a raise is logged by type only and the line is decided. Whatever it did (True,
             False, a raise), the line is then marked seen in a `finally:`, so a replay of it is refused at step 2
             even by a handler that forgot to mark it (R1). A failed mark is logged by `mark_seen` and the line stays
             decided; the window still bounds a replay.
        Steps 4-7 run before the module is imported or called (except 7, by definition). The mark comes AFTER the call,
        never before it: the real handlers check this same seen-set first and would take a pre-marked line for a replay
        and never act; their own mark-before-act is what gives crash safety, this mark is the central floor.
        Steps 6 and 7 decide the line rather than holding it, unlike the built-in kinds' stop-and-replay: an extension
        that always raises would otherwise stop this runner reading its bus for good. The handler still runs its own
        checks; this is the floor under them, not a replacement.
        """
        state = ev.get("state")
        body = ev.get(remotesig.BODY_KEYS.get(state, ""))
        if not isinstance(body, dict) or not self.for_me(body.get("assignee")):
            return False
        seen = self.exec_seen()
        if remotesig.exec_seen_key(ev) in seen:
            self.replays_dropped += 1
            return True
        problem = self.exec_signature_problem(ev)
        if problem:
            name = body.get("name")
            return self.refuse_unverified(state, problem, name=name if isinstance(name, str) else None)
        if remotesig.exec_freshness(ev):
            return self._refuse_ext(state, remotesig.STALE_SIGNATURE)
        if not seen.has_room():
            self.log("ALARM: %s holds %d requests inside the replay window; refusing a %s (%s)"
                     % (EXEC_SEEN_FILE, remotesig.EXEC_SEEN_MAX, state, remotesig.SEEN_SET_FULL))
            return self._refuse_ext(state, remotesig.SEEN_SET_FULL)
        try:
            module = _ext_module(module_name)
        except Exception as exc:                          # noqa: BLE001 - a broken add-on never stalls the bus
            if module_name not in self._ext_broken_logged:
                self._ext_broken_logged.add(module_name)
                self.log("%s could not be imported (%s): %s line decided, not acted on"
                         % (module_name, type(exc).__name__, state))
            return True
        if module is None:
            return False
        try:
            return module.handle(self, ev)
        except Exception as exc:                          # noqa: BLE001 - type only: the message may quote the line
            self.log("%s handle raised %s: %s line decided, not acted on" % (module_name, type(exc).__name__, state))
            return True
        finally:
            try:
                self.mark_seen(ev)                        # after the call, never before: see step 7 (R1)
            except Exception as exc:                      # noqa: BLE001 - decided all the same; never stall the bus
                self.log("ALARM: marking a decided %s seen raised %s" % (state, type(exc).__name__))

    def _refuse_ext(self, kind, reason):
        """An extension line refused centrally for `reason` (stale-signature, seen-set-full) before its module was
        imported. Counted and rate-limited per (kind, reason) like `refuse_unverified`; nothing durable, nothing on the
        bus (the dispatcher does not know the extension's refusal kind). True: decided."""
        limited = self._limited_refusal(kind, reason)
        if limited is not None:
            total, folded = limited
            self.log("refused a %s (%s): %d so far, %d since the last line; nothing ran"
                     % (kind, reason, total, folded))
        return True

    def verified_exec(self, ev):
        """True only when `ev` is a remotesig.EXEC_KINDS line signed by this runner's pinned conductor and inside the
        freshness window (`remotesig.exec_freshness`, so a stale line is never verified). THE way a tick hook (TICK_HOOKS)
        may decide to act on an exec line (C3). Addressing, replay (`exec_seen` / `remotesig.exec_seen_key`), seen-set
        room and `mark_seen` after deciding stay the CALLER's: this answers "is it genuine and recent", not "has it
        already been acted on". Never raises."""
        if not isinstance(ev, dict) or ev.get("state") not in remotesig.EXEC_KINDS:
            return False
        try:
            return not self.exec_signature_problem(ev) and not remotesig.exec_freshness(ev)
        except Exception:                                 # noqa: BLE001 - "not verified" is the only safe answer
            return False

    def verified_exec_events(self, text, addressed=True):
        """Yield the exec lines in bus text `text` (as `bus.read_from` returns it) that pass `verified_exec`; with
        `addressed` (the default) only those whose body's `assignee` names this runner, checked first so other runners'
        lines cost no ssh-keygen. For a tick hook that reads a bus for exec kinds (C3)."""
        for raw in bus.split_lines(text, True):
            ev = bus.parse(raw.strip()) if raw.strip() else None
            if not isinstance(ev, dict) or ev.get("state") not in remotesig.EXEC_KINDS:
                continue
            if addressed:
                body = ev.get(remotesig.BODY_KEYS.get(ev.get("state"), ""))
                if not isinstance(body, dict) or not self.for_me(body.get("assignee")):
                    continue
            if self.verified_exec(ev):
                yield ev

    # ----- remote send: take in the lines addressed to this machine ----------

    def intake_enabled(self):
        """ON BY DEFAULT for a runner with a conductor (the default-on ruling of 2026-12-08, section 3), and only while: this
        machine's own `remote-send-off` is absent, the conductor's last bus answer said remote send is on and named its
        fingerprint (no `remote-send-fleet-off` mark), and the link to the conductor uses a per-node credential (checked per
        line in `handle_remote_send`). Read per line, no restart.

        THE DEFAULT IS ONE CONSTANT, `remotesig.REMOTE_SEND_DEFAULT_ON` (agreeing with brainstem's). When it is False the
        intake is the per-pair opt-in instead: off unless the operator's `remote-send-intake` file is in the state dir (a
        regular file, not a symlink), with every other check above still applying."""
        state = state_home()
        if remotesig.off_here(state) or os.path.lexists(os.path.join(state, remotesig.FLEET_OFF_MARK)):
            return False                                 # the opt-out, in galaxy-brain's state dir or brainstem's (F3), or the kill
        if not remotesig.REMOTE_SEND_DEFAULT_ON:
            path = os.path.join(state, remotesig.INTAKE_FILE)
            if not os.path.isfile(path) or os.path.islink(path):
                return False
        meta = getattr(self, "_remote_send_meta", None)
        if self._fetch is None and (not meta or meta.get("state") != "on" or not meta.get("stated")
                                    or not meta.get("proven")):
            return False                                 # "on" is believed only with the conductor's proof (F1)
        return True

    def intake_seen(self):
        """The request ids this intake has decided (`remotesig.IntakeSeen`), loaded once."""
        seen = getattr(self, "_intake_seen", None)
        if seen is None or seen.path != os.path.join(state_home(), remotesig.INTAKE_SEEN_FILE):
            seen = self._intake_seen = remotesig.IntakeSeen(state_home())
        return seen

    def intake_stop_reason(self, ev, now=None):
        """Why a signed request addressed here is STOPPED at the intake, or "": `switched-off` (this machine's opt-out, the
        conductor's kill as recorded here, or no proof that the conductor is on), `stopped-by-kill` (signed at or before the
        conductor's kill epoch) or `expired` (older than `remotesig.EXPIRES_S`, or undated)."""
        if not self.intake_enabled():
            return "switched-off"
        ts = ev.get("ts")
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            return "expired"
        if ts <= remotesig.read_kill_epoch(state_home()):
            return "stopped-by-kill"
        if (time.time() if now is None else now) - ts > remotesig.EXPIRES_S:
            return "expired"
        return ""

    def held_for_first_proof(self, ev):
        """True when a request stopped as `switched-off` is to be HELD for the first retry pull instead of stopped for good
        (N5 of the M1 review, narrowed by C1 of the N2-N6 review): right after a gbd (re)start no proof has been verified yet,
        so one slow or failed signing on the conductor would set the mark and kill the requests in that batch.

        ONE HOLD PER DAEMON START, not one per request id: the first hold stops the batch (`HoldBatch`, the cursor behind
        it), the next tick's pull carries a fresh nonce, and from then on nothing is held again: that retry decides every
        request as on, or stops and claims it as before. So a restart over a backlog costs at most one tick of bus intake.
        Granted only while ALL of these hold:
          * this daemon reads the conductor over the network (gbd's own fetch) and has verified no proof since it started,
            and has not held before;
          * the switch-off is not the operator's (no `remote-send-off` here; the opt-in file is there on an opt-in build);
          * the conductor's answer SAID "on" and named its fingerprint (only the proof was missing): an answer that said
            "off", or said nothing, is the conductor's kill and is never held;
          * the request would otherwise be taken in: dated, not older than `remotesig.EXPIRES_S`, and signed after the kill
            epoch on record (an expired or killed request is stopped at once)."""
        if self._fetch is not None or getattr(self, "_remote_send_ever_proven", False):
            return False
        if getattr(self, "_remote_send_first_hold_used", False):
            return False
        meta = getattr(self, "_remote_send_meta", None) or {}
        if meta.get("state") != "on" or not meta.get("stated"):
            return False                                 # the conductor said off (or nothing): its kill, never held
        state = state_home()
        if remotesig.off_here(state):
            return False
        if not remotesig.REMOTE_SEND_DEFAULT_ON:
            path = os.path.join(state, remotesig.INTAKE_FILE)
            if not os.path.isfile(path) or os.path.islink(path):
                return False
        ts = ev.get("ts")
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            return False
        if ts <= remotesig.read_kill_epoch(state) or time.time() - ts > remotesig.EXPIRES_S:
            return False                                 # killed or expired: stopped now, whatever a retry would say
        self._remote_send_first_hold_used = True
        return True

    def stop_remote_send(self, ev, why, conductor):
        """A STOPPED REQUEST IS DEAD (finding F7, the two-machine run on 8f23ba31: a request dropped at the intake by the
        opt-out was read again after the cursor went back, and typed 171 s later with the switch off again). The id is
        claimed durably BEFORE anything else, so no later read of the conductor's bus, from any offset, takes it in; then one
        `send-request-refused` line with the reason code goes on this machine's bus, addressed to the conductor, so the
        sender hears a reason instead of a timeout. No text is fetched and none is in the line.

        A CLAIM THAT CANNOT BE WRITTEN HOLDS THE BATCH (N4 of the M1 review): with the id not on record (a full disk, a
        read-only state dir) a later re-read could revive the request once the switch is back on. So nothing is answered and
        `HoldBatch` stops the batch at this line with the cursor behind it: the line is decided again next tick, once the
        claim can be written. NOTE: until then EVERY line after it on the conductor's bus waits too, job-queued and
        job-cancel-requested included; on a full disk this runner takes nothing in from its conductor (it could record
        nothing anyway), and the log says so each tick."""
        rid = str(ev.get("rid") or "")
        if not self.intake_seen().claim(rid):
            raise HoldBatch("remote send %s: stopped (%s) but the claim could not be written; ALL intake from the "
                            "conductor's bus (jobs and cancels too) waits here until it can be" % (rid, why))
        bus.append({"ts": int(time.time()), "session": str(ev.get("session") or "")[:64], "window": "",
                    "state": "send-request-refused", "source": "gb-intake", "rid": rid, "to_host": conductor,
                    "from_host": str(self.name or "").strip().lower(), "reason": why,
                    "msg": "remote send refused: %s" % why, "last_msg": ""})

    def handle_remote_send(self, ev):
        """Take in one remote-send line (H1, Option 1 of katra/tasks/2026-11-29-decision-for-the-conductor-...). True when it was
        copied onto this machine's own bus.

        A runner mirrors nothing, but it may take in a line ADDRESSED TO IT: the four kinds in REMOTE_SEND_KINDS and only
        when `to_host` is this machine's name, copied VERBATIM, with the one stamp a mirror gives (`origin`, `origin_offset`).
        Everything else on the conductor's bus stays there, and nothing here runs, types or answers: the target's stemd
        reads this bus, and its own allow file (`send-hosts`) still decides who may type.

        WHERE `origin` COMES FROM. Never from the body. A line the conductor's bus carries with no `origin` is the
        CONDUCTOR'S OWN, and is stamped with the conductor's name from this runner's own `conductor.json`
        (`federation.mirrored_line`, the one stamping function, so the same rules apply).

        ONLY A SIGNED REQUEST, OVER A PER-NODE LINK (conditions 2 and 4). A `send-requested` line is taken in only when it
        carries the conductor's signature by the key whose fingerprint this runner pinned in `conductor.json`
        (`remotesig.verify`): a machine answering at the conductor's address cannot make one. And nothing remote-send is
        taken in while this runner reaches the conductor with the legacy shared token rather than its own per-node
        credential (`peer-creds/<conductor fingerprint>`): a legacy-token holder could otherwise stand in for the conductor.
        The answers (accepted, refused, outcome) carry no text to type and need no signature.

        A LINE THAT ARRIVES ALREADY STAMPED IS REFUSED (the H1 review's condition 3). Anything carrying `origin` or
        `origin_offset` claims to come from a third machine through the conductor's mirror, but any process that can write
        the conductor's bus can write that claim, so the target's allow file would not decide who types. Until a line
        carries a signature from the machine it names (a later condition), only the conductor's OWN lines are taken in, and a
        target's `send-hosts` therefore names the conductor and nothing else.

        ONE DECISION PER REQUEST ID (finding F7 on 8f23ba31). A signed request addressed here that a switch stops (this
        machine's opt-out, the conductor's kill, no proof the conductor is on), or that was signed at or before the
        conductor's kill epoch, or that is older than EXPIRES_S, is CLAIMED as refused in `remote-send-intake-seen` and
        answered with one `send-request-refused` reason line (`stop_remote_send`). A request taken in is claimed too. A
        claimed id is never looked at again, so a cursor that goes back (a shrunk bus, an impostor's shorter answer)
        replays nothing into a pane. An unsigned or wrongly signed line claims nothing and gets no answer.

        LOOP GUARD. A line taken in carries an `origin`, so the conductor's mirror will not mirror it back
        (`federation.mirror_once` skips every line that carries one).
        """
        if not self.conductor:
            return False
        if str(ev.get("to_host") or "").strip().lower() != str(self.name or "").strip().lower():
            return False
        conductor = str(self.conductor.get("name") or "").strip()
        if "origin" in ev or "origin_offset" in ev:
            return False                                 # pre-stamped: refused (condition 3), never copied
        pinned = str(self.conductor.get("fingerprint") or "").strip()
        if not pinned or not transport.read_peer_cred(pinned):
            return False                                 # no pinned conductor, or a legacy-token link: nothing taken in (4)
        request = ev.get("state") == "send-requested"
        if not request:
            if not self.intake_enabled():
                return False                             # the answers carry nothing to type; off, they are simply not copied
        else:
            rid = str(ev.get("rid") or "")
            if not remotesig.RID_RE.match(rid):
                return False
            seen = self.intake_seen()
            if seen.has(rid):
                return False                             # DECIDED ONCE: a re-read of the conductor's bus revives nothing (F7)
            stopped = self.intake_stop_reason(ev)
            if remotesig.verify(ev, pinned):
                return False                             # not signed by the pinned conductor (2): never claims an id
            if stopped:
                if stopped == "switched-off" and self.held_for_first_proof(ev):
                    raise HoldBatch("remote send %s: no proof from the conductor yet since this daemon started; the batch "
                                    "is read again once, after the next pull" % rid)
                self.stop_remote_send(ev, stopped, conductor)
                return False
            self.take_remote_text(ev)                    # the text, off the bus; a miss is the target's refusal to give
        try:
            line = federation.mirrored_line(ev, conductor, getattr(self, "_line_offset", 0))
        except ValueError:
            return False                                 # no usable conductor name: nothing can be stamped
        took = bool(bus.append(line, stamp=False))
        if took and request:
            self.intake_seen().claim(rid)                # after the copy: a crash between the two repeats the copy, and the
        return took                                      # target's own claim (send-requests-seen) makes that harmless

    def take_remote_text(self, ev):
        """Fetch a signed request's text from the conductor (never the bus), check it against the signed sha256 and keep it
        owner-only for the target's stemd. True when kept. Failing quietly is right: the target then answers the request with
        `text-unavailable`, so the sender still hears back."""
        rid = str(ev.get("rid") or "")
        if not remotesig.RID_RE.match(rid):
            return False
        fetch = getattr(self, "_fetch_text", None) or (lambda r: transport.fetch_remote_text(self.conductor, r))
        try:
            text = fetch(rid)
        except Exception as e:                           # noqa: BLE001 -- any failure is "no text", never a crash
            self.log("remote send %s: no text from the conductor (%s)" % (rid, type(e).__name__))
            return False
        if remotesig.text_sha256(text) != ev.get("text_sha256"):
            self.log("remote send %s: the conductor's text does not match the signed sha256; not kept" % rid)
            return False
        return not remotesig.store_text(state_home(), rid, ev.get("to_host"), text, int(ev.get("ts") or 0))

    # ----- dispatch ---------------------------------------------------------

    def for_me(self, assignee):
        """True when this dispatch names this machine.

        The **fingerprint** is the identity and is checked first; the name is a convenience
        for humans and is accepted only when this runner has no fingerprint of its own
        (a machine whose `peer/` could not be created still has to be able to work).
        """
        if not isinstance(assignee, dict):
            return False
        fingerprint = str(assignee.get("fingerprint") or "").strip()
        if self.fingerprint and fingerprint:
            return fingerprint == self.fingerprint
        name = str(assignee.get("name") or "").strip()
        return bool(name) and name == self.name

    def exec_pin(self):
        """The fingerprint whose signature this runner obeys: its conductor's, pinned in conductor.json; on the conductor
        itself (no conductor.json) its own. "" when a conductor is configured without a fingerprint: nothing runs."""
        if self.conductor:
            return str(self.conductor.get("fingerprint") or "").strip()
        return str(self.fingerprint or "").strip()

    def job_already_decided(self, job_id):
        """True when `job_id` has a done or claim record in `jobs/`, or any record in `jobs-archive/` (C1)."""
        if claim.has_done(job_id) or claim.has_claim(job_id):
            return True
        try:
            return jobarchive.archived_base(job_id) is not None
        except ValueError:
            return True                                    # an unsafe id: never ours to start

    def stale_reason(self, ev):
        ts = ev.get("ts")
        return ("%s: signed at %s, outside the %d s a runner accepts at first sight (or more than %d s ahead of its "
                "clock); nothing ran: re-post it if it is still wanted"
                % (remotesig.STALE_SIGNATURE, ts if isinstance(ts, int) else "?", remotesig.EXEC_MAX_AGE_S,
                   remotesig.EXEC_MAX_FUTURE_S))

    def exec_seen(self):
        return remotesig.ExecSeen(os.path.join(state_home(), EXEC_SEEN_FILE))

    def mark_seen(self, ev):
        """Record a decided exec request (a session request, or an extension line via `_dispatch_ext`) in the seen-set
        (C1, R1). A failed write is logged, not raised: the request was decided, and the freshness window still bounds a
        replay of it."""
        try:
            self.exec_seen().add(remotesig.exec_seen_key(ev), ev.get("ts"))
        except OSError as exc:
            self.log("ALARM: could not record a decided session request in %s: %s" % (EXEC_SEEN_FILE, exc))

    def _refusals_path(self):
        return os.path.join(state_home(), SIGNATURE_REFUSALS_FILE)

    def _load_refusal_marks(self):
        """{(kind, reason): (wall ts of the last line, running total then)} from SIGNATURE_REFUSALS_FILE; {} when absent
        or unreadable (the limiter then starts fresh, as it did before C2-persist)."""
        try:
            with open(self._refusals_path(), "r", encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            return {}
        out = {}
        for item in (doc.get("marks") if isinstance(doc, dict) else None) or []:
            if len(out) >= SIGNATURE_REFUSAL_KEYS:
                break
            try:
                kind, reason, ts, total = item
            except (TypeError, ValueError):
                continue
            if (isinstance(kind, str) and isinstance(reason, str) and len(kind) < 64 and len(reason) < 64
                    and isinstance(ts, (int, float)) and not isinstance(ts, bool)
                    and isinstance(total, int) and not isinstance(total, bool) and total >= 0):
                out[(kind, reason)] = (float(ts), total)
        return out

    def _save_refusal_marks(self):
        marks = sorted(self._signature_refusal_last.items(), key=lambda kv: kv[1][0], reverse=True)
        doc = {"marks": [[k[0], k[1], v[0], v[1]] for k, v in marks[:SIGNATURE_REFUSAL_KEYS]]}
        try:
            write_json_private(self._refusals_path(), doc, prefix=".signature-refusals-")
        except OSError as exc:
            self.log("could not persist the refusal limiter in %s: %s (it holds in memory until a restart)"
                     % (SIGNATURE_REFUSALS_FILE, exc))

    def _limited_refusal(self, kind, reason):
        """Count one refusal of (kind, reason). None when a line for that key went out less than
        SIGNATURE_REFUSAL_EVERY_S ago (by the wall clock, persisted across restarts); else (total, folded) and the
        caller emits ONE line. A last line stamped in the future (a clock stepped back) does not silence the key."""
        key = (kind, reason)
        total = self.signature_refusals.get(key, 0) + 1
        self.signature_refusals[key] = total
        now = float(self.wall_fn())
        last = self._signature_refusal_last.get(key)
        if last is not None and 0 <= now - last[0] < SIGNATURE_REFUSAL_EVERY_S:
            return None
        folded = max(0, total - 1 - (last[1] if last else 0))
        self._signature_refusal_last[key] = (now, total)
        self._save_refusal_marks()
        return total, folded

    def refuse_unverified(self, kind, reason, job_id=None, assignee=None, name=None):
        """A line that failed its signature check (C2). True: decided, so the cursor moves past it.

        Nothing durable is written: no done record (a forged id must not squat a genuine job's id), no per-line file.
        The counter always moves; the log line and the bus refusal are rate-limited per (kind, reason) to one per
        SIGNATURE_REFUSAL_EVERY_S, across restarts, and say how many were folded in since the last one. The forged
        assignee is trimmed to the two strings a reader needs (N5); `recorded: false` is what tells the conductor this
        is not the job's terminal answer (shard.wait and every terminal fold skip it, events.is_terminal_job_event)."""
        limited = self._limited_refusal(kind, reason)
        if limited is None:
            return True
        total, folded = limited
        self.log("refused an unverified %s (%s): %d so far, %d since the last line; nothing recorded"
                 % (kind, reason, total, folded))
        extra = {"signature": reason, "recorded": False, "refused_unverified": total, "folded": folded}
        text = "not signed by this runner's conductor: %s" % reason
        if kind == "job-queued":
            src = assignee if isinstance(assignee, dict) else {}
            trimmed = dict((k, str(src.get(k) or "")[:128]) for k in ("name", "fingerprint"))
            payload = {"reason": text, "assignee": trimmed}
            payload.update(extra)
            self.emit(events.job_event(
                "job-refused", job_id, payload,
                "refused by %s: unverified job-queued (%s); %d more since the last line, nothing recorded"
                % (self.name, reason, folded), self.source, cwd=""))
        elif kind == events.SESSION_REQUEST_STATE:
            self.refuse_session(name, text, extra)
        return True

    def refuse_stale_session(self, ev, name):
        """A genuine session request signed outside the window (N4): nothing created, and like a forgery the refusal is
        counted and rate-limited per (kind, reason) instead of one bus line per copy, so an impostor re-serving old
        genuine lines gets a counter. The first copy in each window still names the session and the signed time."""
        limited = self._limited_refusal(events.SESSION_REQUEST_STATE, remotesig.STALE_SIGNATURE)
        if limited is None:
            return True
        total, folded = limited
        return self.refuse_session(name, self.stale_reason(ev),
                                   {"signature": remotesig.STALE_SIGNATURE, "signed_ts": ev.get("ts"),
                                    "refused_stale": total, "folded": folded})

    def probe_once(self, key, requires):
        """`self._probe_fn(requires)`, at most once per signed line (P6): the result is cached under `key` (the line's
        seen-key), so a line replayed while undecided does not re-run its probes every poll."""
        if not key:
            return self._probe_fn(requires)
        hit = self._probe_cache.get(key)
        if hit is not None:
            self._probe_cache.move_to_end(key)
            return hit
        result = self._probe_fn(requires)
        self._probe_cache[key] = result
        while len(self._probe_cache) > PROBE_CACHE_MAX:
            self._probe_cache.popitem(last=False)
        return result

    def log_exec_pin(self):
        """One line at start saying whose signature this daemon obeys, LOUD when nobody's (the security review's C4): a
        runner whose conductor.json pins no fingerprint refuses every job and session, and must not look merely idle.
        Returns the line."""
        pin = self.exec_pin()
        if pin:
            line = "runs only lines signed by %s (%s)" % (pin, "the conductor pinned in conductor.json" if self.conductor
                                                         else "this machine's own identity: it is the conductor")
        elif self.conductor:
            line = ("ALARM: conductor.json pins no conductor fingerprint, so this runner refuses EVERY job, session and "
                    "cancel (no-pinned-conductor). Fix: gb conductor set --fingerprint <the conductor's fingerprint>; "
                    "check: gb preflight, line conductor-pin")
        else:
            line = ("ALARM: this machine has no gb identity fingerprint, so as the conductor it obeys nothing and runs "
                    "no job (no-pinned-conductor). Fix: gb identity; check: gb preflight, line conductor-pin")
        self.log(line)
        return line

    def exec_signature_problem(self, ev):
        """"" when `ev` (job-queued, session-requested, job-cancel-requested) carries a valid signature by exec_pin(); else
        the reason code. Checked only for lines addressed to this machine, so other runners' work costs nothing."""
        return remotesig.verify_exec(ev, self.exec_pin())

    def handle_queued(self, ev):
        """One dispatch, in the order the module docstring fixes. True if it was ours."""
        payload = ev.get("job") or {}
        if not self.for_me(payload.get("assignee")):
            return False
        job_id = str(payload.get("job_id") or "")
        if not job_id:
            return False
        try:
            claim.claim_path(job_id)           # the safety check, for its exception
        except ValueError:
            self.log("refusing an unsafe job_id from the bus: %r" % (job_id,))
            return False

        # Already decided. A replayed cursor, a duplicated dispatch and a second daemon all
        # land here and start nothing (D-10). Checked before anything is created.
        # The archive counts too (C1): `gb jobs archive` moves done records out of `jobs/`, and a replayed line for an
        # archived job must not run it again.
        if self.job_already_decided(job_id):
            # A HELD CLAIM WITH NOTHING RUNNING FOR IT is decided here, in place, the way startup
            # reconciliation decides it (fix/runner-orphan-after-spawn): this early return is
            # where a replayed line used to skip an orphan until the next daemon restart. It
            # runs before the signature check on purpose, like the return it sits in: it starts
            # nothing and trusts nothing from the line, only this daemon's own claim, child
            # record and the OS, so an unsigned replay can at most make an orphan be decided
            # sooner. A running job, a decided one and another daemon's claim are left alone.
            self.reconcile_held_claim(job_id, "replayed job-queued")
            return True

        # SIGNED BY THE PINNED CONDUCTOR, OR NOTHING RUNS (FIX-SCOPE-gb-federation-auth item 2): before the spec is read, a
        # command_ref fetched, a probe run, a claim written or a worktree made. A failure writes nothing durable (C2).
        unsigned = self.exec_signature_problem(ev)
        if unsigned:
            return self.refuse_unverified("job-queued", unsigned, job_id=job_id, assignee=payload.get("assignee"))

        # SIGNED RECENTLY, OR NOTHING RUNS (C1): judged on the signed ts, the first time this runner sees the line. The
        # line is the conductor's own, so the refusal is an ordinary terminal one (a done record, exactly once per id)
        # and says what to do about it.
        stale = remotesig.exec_freshness(ev)
        if stale:
            return self.refuse(job_id, self.stale_reason(ev), {"signature": stale, "signed_ts": ev.get("ts")},
                               assignee=payload.get("assignee"))

        # A FULL DISK TAKES NO NEW JOB (LN-14): before a body is fetched, a probe run or anything claimed.
        housekeeping = _ext_module("housekeeping")
        if housekeeping is not None and housekeeping.claim_refusal(state_home(), _disk_free):
            return self.refuse(job_id, "disk-floor", {"retryable": True}, assignee=payload.get("assignee"))

        # A COMMAND argv moved off the bus (DESIGN-job-queued-argv-cap-2026-11-27). Resolved
        # HERE: after the assignee match, so no runner ever fetches a body for a job that is not
        # its own (review C3), and after the replay check, so a replay fetches nothing; before
        # the refusals, the claim and the spec hash, which all see the rebuilt FULL spec — so
        # the claim's `spec_sha256` equals dispatch's.
        try:
            command_ref = spec_mod.split_queued(payload)
        except spec_mod.SpecError as exc:
            return self.refuse(job_id, "invalid spec", {"problems": list(exc.problems)},
                               assignee=payload.get("assignee"))
        if command_ref is not None:
            payload, refusal = self.resolve_command_ref(job_id, payload, command_ref)
            if refusal is not None:
                return refusal

        try:
            job_spec = spec_mod.parse(payload)
        except spec_mod.SpecError as exc:
            # Refused for shape, before a worktree and before a claim. The problems go into
            # the payload because the spec's author is on the far side of a round-trip; none
            # of them can quote a `needs:` value (spec.py refuses to echo those on purpose).
            return self.refuse(job_id, "invalid spec", {"problems": list(exc.problems)},
                               assignee=payload.get("assignee"))

        # `needs:` FIRST, because it is the cheapest refusal there is and the error names a
        # credential NAME only — never a value, not even truncated (CONTRACT §0.5, §6).
        try:
            child_env = self.env_for_job(job_spec)
        except creds.MissingCredential as exc:
            return self.refuse(job_id, "missing credential",
                               {"credential": exc.name}, assignee=job_spec.assignee)
        except creds.CredentialError as exc:
            return self.refuse(job_id, "credentials unavailable",
                               {"detail": str(exc)}, assignee=job_spec.assignee)

        # Then the probes, still before the claim: a machine that lacks a binary refuses
        # instead of discovering it eight minutes in (PROPOSALS §2.4).
        ok, failed = self.probe_once(remotesig.exec_seen_key(ev), job_spec.requires or [])
        if not ok:
            return self.refuse(job_id, "probe failed", {"probe": failed},
                               assignee=job_spec.assignee)

        if self.cancel_intent(job_id):
            # Cancelled before it ever started. Recorded as a terminal outcome so the id has
            # exactly one, and no worktree is ever created for it.
            return self.finish_unstarted(job_id, job_spec, "cancelled before it started")

        record = {
            "job_id": job_id,
            "pid": None,
            "pid_start": "",
            "started_at": ids.now(),
            "worktree": claim.worktree_path(job_id),
            "assignee": dict(job_spec.assignee or {}),
            "spec_sha256": job_spec.sha256(),
            # Which daemon instance holds it, so a replay can tell its own orphan from a claim
            # a concurrent daemon on the same state home made after this one started.
            "runner_instance": self.instance_id,
        }
        if not claim.claim(job_id, record):
            # Somebody already holds it. Not an error — this IS the at-most-one mechanism. But
            # a held claim with nothing running for it here is decided now, the way startup
            # reconciliation decides it, rather than skipped until the next restart.
            self.reconcile_held_claim(job_id, "claim already held at claim time")
            return True

        return self.start(job_id, job_spec, child_env, record)

    def read_job_body(self, digest):
        """The raw body for a sha: this machine's own store first, then the conductor.

        Local first (review C6) covers the conductor's own runner and a co-located runner that
        shares its state home; a missing local body on a machine pointed at a conductor falls
        through to `GET /api/job-bodies/<digest>`. An untrusted local store is a refusal, not a
        fall-through. Neither read is trusted: `spec.check_command_body` verifies both.
        """
        try:
            return jobbodies.read_body(digest)
        except jobbodies.BodyOverCap as exc:
            raise spec_mod.CommandBodyError(spec_mod.BODY_OVER_CAP, str(exc))
        except jobbodies.BodyMissing:
            if not self.conductor and self._body_fetch is None:
                raise
        if self._body_fetch is not None:
            return self._body_fetch(digest, spec_mod.JOB_BODY_MAX_BYTES)
        return transport.fetch_job_body(self.conductor, digest, spec_mod.JOB_BODY_MAX_BYTES)

    def resolve_command_ref(self, job_id, payload, ref):
        """`(full payload, None)`, or `(None, <the job-refused result>)`.

        Every failure is a terminal `job-refused` naming its reason — never a retry loop and
        never a run with a partial argv. That includes `Unreachable`: unlike a bus poll, this
        runner has just read the line from the conductor, and a job it cannot fully assemble is
        not one it can start. Nothing here logs or emits a byte of the body (security review N1): the
        refusal carries the sha and the byte count.
        """
        digest = ref["sha256"]
        named = {"command_ref": {"sha256": digest, "bytes": ref["bytes"]}}
        assignee = payload.get("assignee")
        try:
            raw = self.read_job_body(digest)
            argv = spec_mod.check_command_body(ref, raw)
        except spec_mod.CommandBodyError as exc:
            named["detail"] = _one_line(exc.detail)
            return None, self.refuse(job_id, exc.reason, named, assignee=assignee)
        except (jobbodies.BodyMissing, transport.BodyMissing):
            return None, self.refuse(job_id, BODY_MISSING, named, assignee=assignee)
        except transport.BodyOverCap as exc:
            named["detail"] = _one_line(str(exc))
            return None, self.refuse(job_id, spec_mod.BODY_OVER_CAP, named, assignee=assignee)
        except (jobbodies.BodyStoreError, transport.TransportError, OSError,
                ValueError) as exc:
            named["detail"] = "%s: %s" % (type(exc).__name__, _one_line(str(exc))[:200])
            return None, self.refuse(job_id, BODY_FETCH_FAILED, named, assignee=assignee)
        return spec_mod.rebuild_queued(payload, argv), None

    def maybe_prune_job_bodies(self):
        """On the conductor only (it holds the store), at most every `PRUNE_EVERY_S`.

        Housekeeping never takes the daemon down: any failure is logged by type and the next
        pass tries again.
        """
        if self.conductor:
            return []
        now = time.time()
        if now - self._last_prune < PRUNE_EVERY_S:
            return []
        self._last_prune = now
        try:
            return jobbodies.prune(now=now)
        except Exception as exc:                          # noqa: BLE001
            self.log("job-body prune failed: %s" % type(exc).__name__)
            return []

    def env_for_job(self, job_spec):
        """The child's environment: the job's `needs:` names, over a minimal base.

        `creds.env_for` is a whitelist door: everything the runner holds and the spec did not
        name is **absent** from the result, not empty-stringed — so a canary planted in
        `runner.env` but omitted from `needs:` cannot appear in the child's output (T6.4).

        The base is a deliberately small slice of this daemon's own environment. `HOME` is
        the one that matters on POSIX: the agent CLI reads its own credentials file from
        there, and the fabric never distributes agent auth (PROPOSALS §2.1) — the child
        inherits the runner user's own login and nothing else.

        THE WHITELIST IS PER-PLATFORM, and that is not cosmetic. The POSIX list strips a
        Windows child of everything it needs to run at all: with no `PATHEXT`, `cmd` cannot
        resolve `npm` (which is `npm.cmd`); with no `SystemRoot`/`ComSpec`/`TEMP`/`APPDATA`,
        node, git and npm fail on startup. The first getvect command job on the Windows box
        exited 1 in two seconds with no output for exactly this reason — the child had a PATH
        but none of the rest of Windows. So win32 gets the Windows essentials; the
        credential-leak guard is unchanged, because secrets travel through `creds.env_for`
        (the `needs:` whitelist), never through these OS variables.
        """
        base = {}
        if proc.is_windows():
            keys = ("PATH", "PATHEXT", "SystemRoot", "SystemDrive", "windir", "ComSpec",
                    "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOMEDRIVE",
                    "HOMEPATH", "HOME", "USERNAME", "USERDOMAIN", "NUMBER_OF_PROCESSORS",
                    "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "ProgramData",
                    "ProgramFiles", "ProgramFiles(x86)", "CommonProgramFiles", "LANG",
                    "LC_ALL", "CLAUDE_CONFIG_DIR")
        else:
            keys = ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "USER", "SHELL",
                    "TERM", "CLAUDE_CONFIG_DIR", "XDG_RUNTIME_DIR")
        for key in keys:
            if key in os.environ:
                base[key] = os.environ[key]
        if not proc.is_windows():
            base.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        wanted = creds.env_for(job_spec.needs or [])
        child = dict(base)
        child.update(wanted)
        # Named so a job can find its own records without being told, and so an outside `ps`
        # can bind an environment to a job_id (D-18).
        child["FABRIC_JOB_ID"] = job_spec.job_id
        child["GIT_TERMINAL_PROMPT"] = "0"
        return child

    def start(self, job_id, job_spec, child_env, record):
        """Worktree, spawn, sidecar, then `job-claimed` and `job-running`.

        The claim is already held when this runs, so every failure below is a *failure of a
        claimed job* and must be reported as such — a claim with no done record would
        otherwise be re-decided by the next reconciliation, which is how one job acquires two
        outcomes.
        """
        worktree = claim.worktree_path(job_id)
        log_path = claim.log_path(job_id)
        try:
            checked_out = worktree_mod.create(job_spec.repo, job_spec.ref, worktree)
        except worktree_mod.WorktreeError as exc:
            return self.fail(job_id, job_spec, "worktree failed", str(exc), worktree=worktree)
        if checked_out != job_spec.ref:
            # D-18 binds "checked-out commit == spec ref" into the acceptance chain, and
            # `spec.ref` is a full 40-hex sha precisely so this comparison measures the
            # filesystem instead of restating its own input.
            worktree_mod.teardown(job_spec.repo, worktree)
            return self.fail(job_id, job_spec, "checkout mismatch",
                             "worktree is at %s, spec ref is %s" % (checked_out, job_spec.ref),
                             worktree=worktree)

        # The spec this runner acted on, beside the claim. See the module docstring: the
        # runner has no other copy, and an adopted child's result needs the artifact path.
        try:
            write_json_private(api.spec_path(job_id), job_spec.to_dict())
        except OSError as exc:
            self.log("could not persist the spec for %s: %s" % (job_id, exc))

        try:
            argv = self._argv_for(job_spec, worktree)
        except (OSError, ValueError) as exc:
            worktree_mod.teardown(job_spec.repo, worktree)
            return self.fail(job_id, job_spec, "prompt unavailable", str(exc),
                             worktree=worktree)
        try:
            pid, pid_start = proc.spawn_to_file(argv, worktree, child_env, log_path)
        except (OSError, ValueError) as exc:
            return self.fail(job_id, job_spec, "spawn failed", str(exc), worktree=worktree)

        # FROM HERE A CHILD EXISTS, and nothing below may let an exception escape this method
        # with the job in neither `self.running` nor a done record (fix/runner-orphan-after-spawn).
        # That was the live bug: `record_child` raised on a failed win32 ACL step, the exception
        # left `start()` before the job was registered, the batch logged the line undecided, and
        # the replay found the claim held and skipped it, so the job read "running" until the
        # next daemon restart. Two outcomes only, chosen per failure:
        #   (b) the child record could not be written: kill the tree, fail the job (`abort_spawned`);
        #   (a) anything after that: the job is registered first, so poll and completion own it,
        #       and the failure is a warning on the entry and in the log.
        warnings = []

        # The identity record, post-spawn, O_EXCL (CONTRACT §16.1). False here means a
        # second child record for one job_id, which would mean a second attempt: worth an
        # alarm, never a merge.
        try:
            recorded = claim.record_child(job_id, pid, pid_start)
        except claim.ChildRecordUnprotected as exc:
            # FAIL CLOSED: the ACL step that makes the job's files owner-only failed, and the
            # same step protects the claim, the log and the done record. A job whose records
            # cannot be made private does not keep running.
            return self.abort_spawned(job_id, job_spec, pid, pid_start, worktree,
                                      "child record unprotected", str(exc))
        except Exception as exc:                          # noqa: BLE001
            # FAIL CLOSED here too: without the sidecar the claim carries no identity, so after
            # any daemon restart this child is unverifiable (`reconcile` fails it while it keeps
            # running). A process nobody can identify later is not one to leave running now.
            return self.abort_spawned(job_id, job_spec, pid, pid_start, worktree,
                                      "child record failed",
                                      "%s: %s" % (type(exc).__name__, exc))
        if not recorded:
            self.log("ALARM: a child record already exists for %s" % job_id)
            warnings.append("a child record already existed for this job_id")
        job_problem = proc.job_object_problem(pid)
        if job_problem:
            # (a): the files are protected; only the Job Object is missing, and cancel falls
            # back to `taskkill /T /F /PID`.
            warnings.append("no Job Object (%s): cancel falls back to taskkill /T /F /PID"
                            % job_problem)

        self.running[job_id] = {
            "job_id": job_id,
            "spec": job_spec,
            "pid": pid,
            "pid_start": pid_start,
            "started_at": ids.now(),
            "worktree": worktree,
            "checked_out": checked_out,
            "adopted": False,
            "cancelled": False,
            "warnings": warnings,
        }
        try:
            self._announce_started(job_id, job_spec, pid, pid_start, worktree, checked_out,
                                   warnings)
        except Exception as exc:                          # noqa: BLE001
            warnings.append("post-spawn bookkeeping failed: %s: %s" % (type(exc).__name__, exc))
        for warning in warnings:
            self.log("WARNING %s (pid %s): %s" % (job_id, pid, warning))
        return True

    def _announce_started(self, job_id, job_spec, pid, pid_start, worktree, checked_out, warnings):
        """`job-claimed` and `job-running`, then a same-batch cancel. Runs with the job already
        registered, so a failure in here can lose an event but never the job."""
        extra = {"warnings": list(warnings)} if warnings else {}
        claimed = {"pid": pid, "pid_start": pid_start, "spec_sha256": job_spec.sha256(),
                   "worktree": worktree, "assignee": dict(job_spec.assignee or {})}
        claimed.update(extra)
        self.emit(events.job_event(
            "job-claimed", job_id, claimed,
            "claimed by %s (pid %s)" % (self.name, pid), self.source, cwd=worktree))
        running = {"pid": pid, "pid_start": pid_start, "ref": job_spec.ref,
                   "checked_out": checked_out, "worktree": worktree}
        running.update(extra)
        self.emit(events.job_event(
            "job-running", job_id, running,
            "running on %s (pid %s) in worktree" % (self.name, pid),
            self.source, cwd=worktree))
        if self.cancel_intent(job_id):
            # The cancel arrived in the same batch as the dispatch. Honour it immediately
            # rather than one tick later; the child has existed for microseconds.
            self.cancel_running(job_id)

    def abort_spawned(self, job_id, job_spec, pid, pid_start, worktree, reason, detail):
        """Outcome (b): kill a just-spawned child's whole tree and fail its job. Never raises.

        The kill is the platform's ordinary cancel (`_kill`: the process group on POSIX; the Job
        Object, else `taskkill /T /F /PID`, on win32), so "whole tree" means exactly what a
        cancel means. The done record is written by `fail()` before `job-failed` as always, so a
        replay finds the job decided. If the kill could not be confirmed the job is still
        failed, and the evidence and an ALARM line say the process may be alive.
        """
        entry = {"pid": pid, "pid_start": pid_start}
        try:
            kill = self._kill(entry) or {}
        except Exception as exc:                          # noqa: BLE001
            kill = {"stage": KILL_STAGE_UNREACHABLE,
                    "detail": "kill raised %s: %s" % (type(exc).__name__, exc)}
        if kill.get("stage") == KILL_STAGE_UNREACHABLE:
            self.log("ALARM: %s failed after spawn (%s) and pid %s could not be confirmed dead: %s"
                     % (job_id, reason, pid, kill.get("detail")))
        popen = proc.spawned_popen(pid)
        exit_code = None
        if popen is not None:
            try:
                exit_code = popen.wait(timeout=KILL_GRACE_S)
            except Exception:                             # noqa: BLE001 - still alive: say so below
                exit_code = popen.poll()
        try:
            proc.release_job_object(pid)
        except Exception:                                 # noqa: BLE001
            pass
        return self.fail(job_id, job_spec, reason, detail, worktree=worktree,
                         evidence={"pid": pid, "pid_start": pid_start,
                                   "kill_stage": kill.get("stage") or "",
                                   "kill_detail": kill.get("detail") or ""},
                         exit_code=exit_code)

    # ----- terminal outcomes ------------------------------------------------

    def refuse(self, job_id, reason, extra=None, assignee=None):
        """`job-refused` — terminal, before a worktree and before a claim exist.

        A durable record is written first, for the same reason every other terminal outcome
        writes one: the cursor may not have advanced when this daemon dies, and a replay with
        no record on disk would refuse the same job twice. `docs/EVENTS.md` §4 promises
        **exactly one terminal event per job_id**, and a refusal is a terminal event.

        No claim file is created. "Refused before a claim" is an acceptance case (a failing
        `requires:` probe must leave no claim behind), and the done record is enough
        exclusion for a decision that created nothing.
        """
        payload = {"reason": reason, "assignee": dict(assignee or {})}
        payload.update(extra or {})
        detail = _msg_detail(payload)
        record = {"outcome": "refused", "reason": reason, "exit_code": None,
                  "job_id": job_id}
        record.update(extra or {})
        try:
            claim.write_done(job_id, record)
        except OSError as exc:
            self.log("could not record the refusal of %s: %s" % (job_id, exc))
        self.emit(events.job_event(
            "job-refused", job_id, payload,
            "refused by %s: %s%s" % (self.name, events.msg_reason(reason, payload), detail), self.source, cwd=""))
        return True

    def finish_unstarted(self, job_id, job_spec, reason):
        """A job cancelled before it ever ran. Terminal, with nothing created."""
        record = {"outcome": "cancelled", "reason": reason, "exit_code": None,
                  "job_id": job_id}
        try:
            claim.write_done(job_id, record)
        except OSError:
            pass
        self.cancelled.discard(job_id)
        self.emit(events.job_event(
            "job-cancelled", job_id,
            {"reason": reason, "assignee": dict(job_spec.assignee or {})},
            "cancelled on %s: %s" % (self.name, events.msg_reason(reason, default="cancelled")), self.source,
            cwd=""))
        return True

    def fail(self, job_id, job_spec, reason, detail="", worktree="", evidence=None,
             duration_s=None, exit_code=None):
        """`job-failed`, done record first (CONTRACT §4.3).

        Ordering is the whole point: if the process dies between the two writes the outcome
        is still on disk and reconciliation leaves the job alone. The other order leaves a
        bus event with no local record — and a claim with no done, which reconciliation would
        then re-decide, inventing a second outcome for a finished job.
        """
        artifact, artifact_sha, artifact_bytes = self._artifact(job_spec, worktree)
        record = {
            "outcome": "failed", "reason": reason, "detail": detail,
            "exit_code": exit_code,
            "duration_s": duration_s if duration_s is not None else 0,
            "artifact": artifact, "artifact_sha256": artifact_sha,
            "artifact_bytes": artifact_bytes,
            "log": claim.log_path(job_id), "worktree": worktree,
            "assignee": dict((job_spec.assignee if job_spec else None) or {}),
        }
        if evidence:
            record["evidence"] = dict(evidence)
        payload = dict(record)
        payload["job_id"] = job_id
        self._write_done_or_defer(job_id, record, payload, "failure")
        # `msg` is a template over ids and codes (it crosses machines: federation.foreign_line).
        # `detail` can be an exception's text, git's stderr or a spec path, so it stays in the
        # payload, which the mirror does not carry; the exit code is a number and may travel.
        message = "failed on %s: %s" % (self.name, events.msg_reason(reason, default="failed"))
        if exit_code is not None:
            message += " (exit %s)" % exit_code
        self.emit(events.job_event("job-failed", job_id, payload, message, self.source,
                                   cwd=worktree))
        self._forget_running(job_id)
        return True

    def succeed(self, job_id, job_spec, worktree, duration_s, exit_code):
        """`job-done`, done record first, artifact hashed off disk.

        The artifact hash is read from the filesystem rather than reported by the child: "it
        printed something plausible" is exactly the evidence D-18's templates exist to
        refuse.
        """
        artifact, artifact_sha, artifact_bytes = self._artifact(job_spec, worktree)
        record = {
            "outcome": "done", "exit_code": exit_code, "duration_s": duration_s,
            "artifact": artifact, "artifact_sha256": artifact_sha,
            "artifact_bytes": artifact_bytes,
            "log": claim.log_path(job_id), "worktree": worktree,
            "assignee": dict((job_spec.assignee if job_spec else None) or {}),
        }
        payload = dict(record)
        payload["job_id"] = job_id
        self._write_done_or_defer(job_id, record, payload, "success")
        self.emit(events.job_event(
            "job-done", job_id, payload,
            # the artifact path is the spec's: a plain token or "?" (msg crosses machines)
            "done on %s in %ss: %s" % (self.name, duration_s,
                                        labels_mod.msg_token(artifact) if artifact else "(no artifact)"),
            self.source, cwd=worktree))
        self._forget_running(job_id)
        return True

    def _write_done_or_defer(self, job_id, record, payload, what):
        """Write the done record; if it cannot be written, FAIL CLOSED and keep trying.

        A done record that cannot be protected is never written unprotected. Instead the
        outcome is held in memory (`self._pending_done`), the result event that follows carries
        `done_record_error` naming the error, and `retry_pending_done` retries the same
        protected write with backoff each tick. Until it lands, a replay or a cancel for the job
        is not re-decided (`held_claim_is_mine_to_decide`), so this daemon never puts a second
        outcome on the bus. Before this, such a job read "running" on disk forever.
        """
        try:
            claim.write_done(job_id, record)
            self._pending_done.pop(job_id, None)
            return ""
        except OSError as exc:
            error = "%s: %s" % (type(exc).__name__, exc)
        self.log("could not record the %s of %s: %s; held in memory, retrying with backoff"
                 % (what, job_id, error))
        self._pending_done[job_id] = {"record": dict(record), "attempts": 1, "error": error,
                                      "next_at": self._clock() + _done_backoff(1)}
        payload["done_record_error"] = error
        return error

    def retry_pending_done(self):
        """Retry each held done record whose backoff has passed. Returns the job_ids written."""
        written = []
        now = self._clock()
        for job_id in list(self._pending_done):
            pending = self._pending_done[job_id]
            if pending["next_at"] > now:
                continue
            try:
                claim.write_done(job_id, pending["record"])
            except OSError as exc:
                pending["attempts"] += 1
                pending["error"] = "%s: %s" % (type(exc).__name__, exc)
                pending["next_at"] = now + _done_backoff(pending["attempts"])
                self.log("done record for %s still unwritten (attempt %d): %s"
                         % (job_id, pending["attempts"], pending["error"]))
                continue
            self._pending_done.pop(job_id, None)
            self.log("done record for %s written on attempt %d"
                     % (job_id, pending["attempts"] + 1))
            written.append(job_id)
        return written

    def _forget_running(self, job_id):
        """Drop a decided job from the live set and close its win32 Job Object handle, if any.

        The close kills nothing (the job has no KILL_ON_JOB_CLOSE). On either platform a lingering
        grandchild is not killed at completion, but it never holds the job "running" either,
        because completion keys on the direct child's exit and the output is a regular file.
        """
        entry = self.running.pop(job_id, None)
        pid = (entry or {}).get("pid")
        if pid:
            try:
                proc.release_job_object(pid)
            except Exception:                             # noqa: BLE001
                pass

    def _artifact(self, job_spec, worktree):
        """`(relative_path, sha256, bytes)` for the spec's declared artifact.

        A missing artifact is `("path", "", 0)` — a result to report, not an exception to
        raise inside a reporting path (`ids.sha256_file` returns "" for a missing file).
        """
        relative = getattr(job_spec, "artifact", "") if job_spec else ""
        if not relative or not worktree:
            return relative or "", "", 0
        path = os.path.join(worktree, relative)
        sha = ids.sha256_file(path)
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        return relative, sha, size

    # ----- children ---------------------------------------------------------

    def poll_children(self):
        """Collect finished children and enforce timeouts. Returns the job_ids finished.

        Two kinds of child, and the difference is not cosmetic:

        * one this process spawned — `proc.spawned_popen` gives a `Popen`, so the exit code
          is real and `job-done`/`job-failed` reports it;
        * one adopted after a restart — reparented to init and no longer waitable, so
          liveness is `proc.alive(pid, pid_start)` and the exit code is `null`. Its outcome
          is decided by the artifact, which is the only evidence that survived the daemon.
        """
        finished = []
        for job_id in list(self.running.keys()):
            entry = self.running.get(job_id)
            if entry is None:
                continue
            job_spec = entry.get("spec")
            timeout_s = int(getattr(job_spec, "timeout_s", 0) or 0)
            age = ids.now() - int(entry.get("started_at") or 0)
            popen = proc.spawned_popen(entry.get("pid"))

            if timeout_s and age > timeout_s and not entry.get("cancelled"):
                kill = self._kill(entry) or {}
                self.fail(job_id, job_spec, "timeout",
                          "exceeded timeout_s=%d after %ds" % (timeout_s, age),
                          worktree=entry.get("worktree") or "", duration_s=age,
                          # Same reason as the cancelled branch: a timeout is a killing too,
                          # and "which stage ended it" is the fact that tells a flushed log
                          # from a truncated one.
                          evidence={"kill_stage": kill.get("stage") or "",
                                    "kill_detail": kill.get("detail") or ""},
                          exit_code=(popen.poll() if popen is not None else None))
                finished.append(job_id)
                continue

            if popen is not None:
                code = popen.poll()
                if code is None:
                    continue
                finished.append(job_id)
                self._finish_reaped(job_id, entry, code, age)
                continue

            # Adopted: no Popen, so identity is the only liveness test there is. Three answers:
            # UNKNOWN (a timeout, an error) is NOT gone, so the job is kept, never failed on it.
            state = proc.alive_state(entry.get("pid"), entry.get("pid_start"))
            if state != proc.PID_GONE:
                if state == proc.PID_ALIVE:
                    entry["unverified"] = False
                    if entry.get("cancelled") and entry.get("kill_pending"):
                        self._kill(entry)        # a cancel that could not verify the target, retried
                continue
            finished.append(job_id)
            self._finish_unreaped(job_id, entry, age)
        return finished

    def _finish_reaped(self, job_id, entry, code, age):
        job_spec = entry.get("spec")
        worktree = entry.get("worktree") or ""
        if entry.get("cancelled"):
            # §17.1: the payload records WHICH STAGE ended it alongside the real exit code,
            # because a CTRL_BREAK exit and a TerminateProcess exit are different facts (as are
            # a SIGTERM exit and a SIGKILL one), and the bus carries facts. `exit_code` alone
            # cannot tell them apart: on win32 both stages surface as a non-zero code with no
            # signal number anywhere in it.
            kill = entry.get("kill") or {}
            record = {"outcome": "cancelled", "reason": "cancel requested by the conductor",
                      "exit_code": code, "duration_s": age, "worktree": worktree,
                      "log": claim.log_path(job_id),
                      "kill_stage": kill.get("stage") or "",
                      "kill_detail": kill.get("detail") or "",
                      "kill_signal": kill.get("signal") or "",
                      "killed_pids": list(kill.get("terminated_pids") or [])}
            payload = dict(record)
            payload["job_id"] = job_id
            self._write_done_or_defer(job_id, record, payload, "cancellation")
            self.emit(events.job_event(
                "job-cancelled", job_id, payload,
                "cancelled on %s after %ss" % (self.name, age), self.source, cwd=worktree))
            self._forget_running(job_id)
            return
        artifact, sha, _size = self._artifact(job_spec, worktree)
        if code == 0 and (not artifact or sha):
            self.succeed(job_id, job_spec, worktree, age, code)
        elif code == 0:
            self.fail(job_id, job_spec, "artifact missing",
                      "exit 0 but %s is not on disk" % artifact, worktree=worktree,
                      duration_s=age, exit_code=code)
        else:
            self.fail(job_id, job_spec, "nonzero exit", "exit %s" % code,
                      worktree=worktree, duration_s=age, exit_code=code)

    def _finish_unreaped(self, job_id, entry, age):
        """The result of a child nobody could wait for. `exit_code` is null, and stays null.

        `docs/EVENTS.md` §5.2 is explicit that null must not be read as 0, which is why the
        artifact decides here: present means the job got where it was going, absent means it
        did not, and the reason says which so nobody has to infer it from a null.
        """
        job_spec = entry.get("spec")
        worktree = entry.get("worktree") or ""
        artifact, sha, _size = self._artifact(job_spec, worktree)
        evidence = {"pid": entry.get("pid"), "pid_start": entry.get("pid_start"),
                    "observed_start": proc.pid_start(entry.get("pid")),
                    "adopted": bool(entry.get("adopted"))}
        if entry.get("cancelled"):
            kill = entry.get("kill") or {}
            evidence["kill_stage"] = kill.get("stage") or ""
            evidence["kill_detail"] = kill.get("detail") or ""
            self.fail(job_id, job_spec, "cancelled", "child was killed on request",
                      worktree=worktree, evidence=evidence, duration_s=age)
            return
        if artifact and sha:
            self.succeed(job_id, job_spec, worktree, age, None)
            return
        self.fail(job_id, job_spec, "process gone at reconciliation",
                  "pid %s is no longer alive and %s was not written"
                  % (entry.get("pid"), artifact or "(no artifact declared)"),
                  worktree=worktree, evidence=evidence, duration_s=age)

    def _kill(self, entry):
        """Ask, then insist — by the mechanism this platform actually has (§17.1).

        POSIX gets SIGTERM then SIGKILL, both to the process group. win32 gets
        CTRL_BREAK_EVENT then `taskkill /T /F`, because it has no SIGTERM at all and its
        `terminate()` kills one process out of a tree. The result is stashed on the entry
        rather than returned into a void: `job-cancelled` has to say which stage ended the
        child, and the code that emits it runs later, in `_finish_reaped`.
        """
        pid = entry.get("pid")
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return None
        if pid <= 0:
            return None
        popen = proc.spawned_popen(pid)
        pid_start = entry.get("pid_start") or ""
        if popen is None:
            # NOT OUR CHILD (adopted after a restart): the pid could be anyone's by now, and on win32
            # there is no Job Object handle any more, so `taskkill /T /F /PID` is the mechanism.
            # Nothing is signalled until the pid AND its start time match the claim.
            state = proc.alive_state(pid, pid_start)
            if state == proc.PID_GONE:
                entry["kill_pending"] = False
                result = _kill_result(KILL_STAGE_ALREADY_DEAD,
                                      "pid %s is gone or is another process now" % pid)
                entry["kill"] = result
                return result
            if state != proc.PID_ALIVE:
                entry["kill_pending"] = True
                result = _kill_result(KILL_STAGE_UNREACHABLE,
                                      "pid %s could not be verified against the claim; nothing "
                                      "was signalled (retried when it can be)" % pid)
                entry["kill"] = result
                return result
            entry["kill_pending"] = False
        if proc.is_windows(self.platform_name):
            result = kill_windows(pid, pid_start=pid_start, popen=popen,
                                  grace_s=KILL_GRACE_S, **self._kill_hooks)
        else:
            result = kill_posix(pid, pid_start=pid_start, popen=popen,
                                grace_s=KILL_GRACE_S, **self._kill_hooks)
        entry["kill"] = result
        return result

    # ----- cancellation, by pull only --------------------------------------

    def handle_cancel(self, ev):
        """`job-cancel-requested` seen while tailing. There is no inbound cancel route.

        CONTRACT §10.1 and `events.CANCEL_STATES`: a cancel that must wait for the next tail
        is the price of "no inbound route can cause execution or mutation" being absolutely
        true, and it is worth paying. The conductor's own `POST /api/jobs/<id>/cancel` returns
        202 for this reason — the runner acts on its next tail, and claiming otherwise would
        be a verdict the bus is not allowed to carry.

        THE CHEAP TESTS COME FIRST (A'' F4). Every runner tails every cancel, and a signature check is an ssh-keygen spawn,
        so a cancel is verified only when it could stop something HERE:
          * a job this runner is running: verified now, and if it passes (and is fresh) the child is killed;
          * a job already decided here (a done record, or archived): nothing to stop, dropped unverified;
          * any other job (another runner's, or one not dispatched yet): its signed ts is checked for freshness (a stale
            one is dropped: it could not have been fresh after verifying either), and the line is KEPT UNVERIFIED in a
            bounded list. It is verified only if that job then turns up here (`cancel_intent`, from handle_queued and
            start), so other runners' cancels cost this machine no ssh-keygen at all. An unverified cancel never stops
            or skips anything: `cancel_intent` verifies before it answers True.
        """
        payload = ev.get("job") or {}
        job_id = str(payload.get("job_id") or "")
        if not job_id:
            return False
        if job_id in self.running:
            if not self.verified_cancel(ev):
                return False
            self.cancelled.add(job_id)
            self.cancel_running(job_id)
            return True
        if job_id in self.cancelled:
            return False
        try:
            if claim.has_done(job_id) or jobarchive.archived_base(job_id) is not None:
                return False
        except ValueError:
            return False                                  # an unsafe id: never ours
        if self.held_claim_is_mine_to_decide(job_id):
            # CLAIMED HERE BUT NOT RUNNING (fix/runner-orphan-after-spawn): verified now, like a
            # cancel for a running job, and never parked. A live recorded child is adopted and
            # killed through the ordinary cancel (its whole tree), and poll reports the result;
            # no live child means the job is failed from its claim, now.
            if not self.verified_cancel(ev):
                return False
            self.cancelled.add(job_id)
            outcome = claim.reconcile_one(job_id)
            if outcome is None:
                return False
            if outcome.get("outcome") in ("adopted", "unknown"):
                self._apply_reconciled(outcome)
                self.cancel_running(job_id)
            else:
                self._apply_reconciled(outcome, fail_reason="cancelled")
            return True
        if remotesig.exec_freshness(ev):
            return False                                  # a replayed cancel (C1): it stops nothing, verified or not
        try:
            size = len(json.dumps(ev, sort_keys=True))
        except (TypeError, ValueError):
            return False
        if size > PENDING_CANCEL_MAX_BYTES:
            return False                                  # a genuine cancel is a few hundred bytes plus a signature
        pending = self._pending_cancels.setdefault(job_id, [])
        if len(pending) < PENDING_CANCELS_PER_JOB:
            pending.append(ev)
        self._pending_cancels.move_to_end(job_id)
        while len(self._pending_cancels) > PENDING_CANCELS_MAX:
            self._pending_cancels.popitem(last=False)
        # Not ours, or not started yet. Remembered, not answered: a cancel for a job this
        # machine never held is not this machine's event to emit, and `handle_queued` asks
        # `cancel_intent` so an intent that arrived before its dispatch still takes effect.
        return False

    def verified_cancel(self, ev):
        """True when the cancel `ev` is signed by the pinned conductor and fresh; else counted (C1, C2) and False."""
        problem = self.exec_signature_problem(ev)
        if problem:                                       # an unsigned cancel is somebody's forgery: nothing stops
            self.signature_refusals[("job-cancel-requested", problem)] = \
                self.signature_refusals.get(("job-cancel-requested", problem), 0) + 1
            return False
        if remotesig.exec_freshness(ev):
            # A replayed cancel (C1). Fail closed: a cancel signed too long ago stops nothing; a fresh one does.
            self.signature_refusals[("job-cancel-requested", remotesig.STALE_SIGNATURE)] = \
                self.signature_refusals.get(("job-cancel-requested", remotesig.STALE_SIGNATURE), 0) + 1
            return False
        return True

    def cancel_intent(self, job_id):
        """True when a VERIFIED cancel for `job_id` has been seen. A cancel kept unverified by handle_cancel is verified
        here, the first time the job turns up on this runner, and only then counts."""
        if job_id in self.cancelled:
            return True
        for ev in self._pending_cancels.pop(job_id, None) or []:
            if self.verified_cancel(ev):
                self.cancelled.add(job_id)
                return True
        return False

    def cancel_running(self, job_id):
        entry = self.running.get(job_id)
        if entry is None:
            return
        entry["cancelled"] = True
        self._kill(entry)

    # ----- sessions, by pull only (CONTRACT §16.28) -------------------------

    def handle_session_request(self, ev):
        """One `session-requested`, in the order the module docstring fixes.

        THE ORDER, AND WHAT EACH STEP IS BUYING:

        1. **is it addressed to me?** — `for_me` on `sess.assignee`, fingerprint first. An
           event naming another machine returns False here and this daemon does nothing. Only
           `session-requested` reaches this function at all (`handle_event` switches on
           `state`), so an unplaceable request — `session-unassigned` — is inert because there
           is no branch for its state, not because a key happened to be missing.
        2. **is the name usable?** — refused *without emitting anything*, exactly as an unsafe
           job_id is. The name becomes a filename and a tmux target; a bad one arriving off the
           bus is a bug or an attack, and neither deserves a bus event that quotes it back.
        3. **has this request already been satisfied?** — the replay guards, before anything is
           created, in the position `claim.has_done`/`has_claim` occupies for a job: the
           seen-set of signed requests already decided (C1), then the conductor's signature and
           its freshness window, then `session_already_created`.
        4. **is the spec well-formed?** — `dispatch.session_spec_problems`, the same function
           the conductor ran, re-run here because a pulled spec is remote text (§16.16). This is
           where a `command` that is a string and a spec carrying `env` are refused.
        5. **are the `needs:` names held?** — a NAME in the refusal, never a value (§0.5, §6).
        6. **do the `requires:` probes pass?** — last of the free checks, and the only one that
           executes anything.
        7. **create.** `sessions.create()` emits `session-started` itself; this daemon does not
           duplicate it, for the same one-emitter reason §16.17 gives for attach/detach.

        Steps 4-6 refuse *before* a tmux session, a buffer file or a record exists. Returns
        True when the event was this machine's to act on.
        """
        payload = ev.get("sess") or {}
        if not self.for_me(payload.get("assignee")):
            return False
        name = payload.get("name")
        # Checked against `dispatch`'s copy of the rule rather than `sessions`', because this
        # has to be answerable on an install that has no `sessions.py` at all — and a name that
        # cannot be a filename must be refused BEFORE it is quoted into a bus event.
        if not isinstance(name, str) or not dispatch_mod.SESSION_NAME_RE.match(name):
            self.log("refusing an unsafe session name from the bus: %r" % (name,))
            return False
        # THIS SIGNED REQUEST WAS ALREADY DECIDED (C1): the seen-set, keyed on the signed payload, not on "a live record
        # exists", so a session that has since ended is not re-created by a replay. Read-only; a match does nothing.
        #
        # BEFORE the signature check, on purpose (A''): the key is sha256 of the canonical signed payload, and only a line
        # that VERIFIED was ever added (mark_seen runs after verify, freshness and the decision). So a hit means "a line
        # with these exact signed bytes was already decided here", whatever its `sig` text says, and the only action a
        # hit takes is to do nothing. A copy of a decided request with a garbage or re-armored signature is dropped
        # without an ssh-keygen spawn and is counted as a replay (`replays_dropped`), not as a forgery. A miss is
        # verified exactly as before, so no unverified line can be acted on through this lookup.
        seen = self.exec_seen()
        key = remotesig.exec_seen_key(ev)
        if key in seen:
            self.replays_dropped += 1
            return True

        unsigned = self.exec_signature_problem(ev)       # before any probe or create (FIX-SCOPE item 2), and before
        if unsigned:                                     # the jobs-only refusal below (F3); nothing durable (C2)
            return self.refuse_unverified(events.SESSION_REQUEST_STATE, unsigned, name=name)
        if remotesig.exec_freshness(ev):                 # signed recently, or nothing runs (C1); rate-limited (N4)
            return self.refuse_stale_session(ev, name)
        if not seen.has_room():
            # N2: the seen-set holds EXEC_SEEN_MAX requests still inside the window. Admitting this one would need an
            # entry that still guards a replay to be forgotten, so it is refused instead (fail closed), and LOUDLY.
            self.log("ALARM: %s holds %d session requests inside the replay window; refusing session %s (%s)"
                     % (EXEC_SEEN_FILE, remotesig.EXEC_SEEN_MAX, name, remotesig.SEEN_SET_FULL))
            return self.refuse_session(name, "%s: this runner has decided %d session requests in the last %d s and "
                                       "will not forget one that still guards a replay; nothing ran: re-request it "
                                       "later" % (remotesig.SEEN_SET_FULL, remotesig.EXEC_SEEN_MAX,
                                                  remotesig.EXEC_MAX_AGE_S),
                                       {"signature": remotesig.SEEN_SET_FULL, "retryable": True})

        result = self.handle_verified_session_request(payload, name, key)
        self.mark_seen(ev)                               # decided (an exception above leaves it undecided: replayed)
        return result

    def handle_verified_session_request(self, payload, name, key=""):
        """Steps 3-7 of handle_session_request, for a request whose signature and freshness passed."""
        if sessions_mod is None:
            # A jobs-only install (OQ9). Recorded rather than ignored: a request that silently
            # evaporates on a machine with no tmux is the failure nobody can debug, and the
            # message names the actual condition rather than the symptom.
            return self.refuse_session(
                name, "sessions are not installed on this runner",
                {"detail": "galaxybrain/sessions.py is absent — a jobs-only install has no "
                           "tmux and cannot host gb sessions (CONTRACT §13, OQ9)"})

        spec = payload.get("spec")
        if self.session_already_created(name, spec):
            # A replayed cursor, a duplicated request and a second daemon all land here and
            # create nothing. Nothing is emitted either: the `session-started` for this exact
            # request is already on the bus, and a second one would make a cockpit's session
            # rows unsettleable (`sessions.create` says the same about a double start).
            return True

        problems = dispatch_mod.session_spec_problems(spec)
        if problems:
            return self.refuse_session(name, "invalid session spec", {"problems": problems})

        try:
            # Checked and DISCARDED. `env_for` is the whitelist door and raises on a name this
            # machine does not hold; the mapping it returns is deliberately dropped on the
            # floor, because `sessions.create()` has no env parameter and must never grow one
            # (module docstring, §16.16).
            creds.env_for(spec.get("needs") or [])
        except creds.MissingCredential as exc:
            return self.refuse_session(name, "missing credential", {"credential": exc.name})
        except creds.CredentialError as exc:
            return self.refuse_session(name, "credentials unavailable", {"detail": str(exc)})

        ok, failed = self.probe_once(key, payload.get("requires") or [])
        if not ok:
            return self.refuse_session(name, "probe failed", {"probe": failed})

        try:
            record = sessions_mod.create(self.name, name, spec)
        except sessions_mod.SessionError as exc:
            # Every refusal `create()` makes is a DECISION, not a transient fault: tmux is
            # absent, the name belongs to a session the fabric did not create, one is already
            # running, the cwd does not exist. Recording it here and letting the cursor advance
            # is right — replaying it would produce the identical refusal forever.
            return self.refuse_session(name, "session refused", {"detail": _one_line(exc)})
        except Exception as exc:                              # noqa: BLE001
            # Anything else (an OSError writing the record, a wedged tmux server) is still
            # DECIDED rather than replayed: `create()` may already have made the tmux session,
            # and a request that replays forever would try to make it again every two seconds.
            self.log("ALARM: session %s failed after tmux may already have started it: %s: %s"
                     % (name, type(exc).__name__, exc))
            return self.refuse_session(name, "session failed",
                                       {"detail": "%s: %s" % (type(exc).__name__,
                                                              _one_line(exc))})
        self.session_names.add(name)
        self.log("session %s started (%s)" % (name, record.get("subject") or ""))
        return True

    def session_already_created(self, name, spec):
        """True when THIS request has already produced a session on this machine.

        The replay guard, and it is a record on disk rather than a set in memory on purpose: a
        daemon that crashed before persisting its cursor replays the batch after a restart,
        which is exactly the moment an in-memory guard is empty.

        The test is "a record for this name exists, was never ended, and carries this request's
        `spec_sha256`". Each clause is load-bearing:

        * **the name** — the tmux session, the buffer and the bus subject are all that one name;
        * **not ended** — a session that was ended and is being asked for again is a NEW
          request, and `gb session end` is how a human says so;
        * **the same spec hash** — a *different* spec under a live name is not a replay. It
          falls through to `create()`, which refuses it ("create is not a restart") and says so
          on the bus, which is more useful than this function silently swallowing it.

        The consequence worth stating: replaying an identical request whose session has since
        died does NOT restart it. That is `sessions.create()`'s rule, not a limitation invented
        here — a supervisor that resurrected sessions from a replayed bus would restart every
        session on the bus after any cursor loss.
        """
        if sessions_mod is None or not isinstance(spec, dict):
            return False
        record = sessions_mod.get_session(name)          # never raises; None when unknown
        if not record or record.get("ended_at"):
            return False
        return (record.get("spec_sha256") or "") == ids.spec_sha256(spec)

    def refuse_session(self, name, reason, extra=None):
        """`session-refused` — a session that will NOT be started on this machine. Terminal.

        The exact counterpart of `refuse()` for jobs, in the same position in the same order,
        and now on its own state for the same reason `job-refused` has one. It rode
        `session-ended` with `sess.refused` once; that was ruled against, because **a session
        that never started did not end** and `docs/EVENTS.md` tells consumers to switch on
        `state` — so anything counting `session-ended` counted sessions that never ran. From
        here on `session-ended` means a session that actually ran (`sessions.py` emits it, and
        only after `session-started`).

        Recorded rather than merely logged, for the reason D-20 gives about jobs: a session
        that exists in the operator's head and nowhere else has no answer to "why didn't it start?" an
        hour later, and the daemon's stderr is on the other machine.

        No `assignee` rides the payload, where `job-refused` carries one: a session subject is
        already `fsession/<runner>/<name>` and `session_event` setdefaults `sess.runner`, so the
        machine that refused is stated twice before this function adds anything.

        Nothing durable is written, so a replay before the cursor advances can emit a second
        refusal. Accepted deliberately: the session vocabulary makes no exactly-once promise
        (jobs do, and pay for it with a done record), and the property that actually matters —
        **no second tmux session** — is guaranteed by `session_already_created` plus
        `create()`'s own refusal, neither of which depends on this event.
        """
        payload = {"outcome": "refused", "reason": reason, "kind": ""}
        payload.update(extra or {})
        detail = _msg_detail(payload)
        self.emit(events.session_event(
            "session-refused", self.name, name, payload,
            "session %s refused by %s: %s%s" % (name, self.name, events.msg_reason(reason, payload), detail),
            self.source))
        return True

    def discover_sessions(self):
        """Re-learn which sessions this daemon owns the trim for, from the records on disk.

        Called at reconciliation, for the same reason claims are reconciled there: a restart
        must not lose responsibility for something that is still running. Reads the fabric's
        own records — it never enumerates the tmux server, because a daemon that lists a
        human's tmux fleet is one careless line away from acting on it (`sessions.py`).
        """
        if sessions_mod is None:
            return []
        found = []
        try:
            for record in sessions_mod.list_sessions():     # never raises; [] with no tmux
                name = record.get("name") or ""
                if name and not record.get("ended_at"):
                    self.session_names.add(name)
                    found.append(name)
        except Exception as exc:                            # noqa: BLE001
            self.log("could not enumerate this runner's sessions: %s" % exc)
        return found

    def trim_sessions(self):
        """Keep each owned session's ring buffer bounded. Returns the names actually trimmed.

        `sessions.py` names the runner as the **one owner** of `trim_stream` — readers are
        plural and a reader that dropped bytes would manufacture gaps for every other reader —
        and until this existed nobody owned it, so `RING_BYTES` was a constant with no enforcer.

        Cheap enough for every tick: `trim_stream` reads the record and stats the buffer, and
        returns before it touches tmux at all unless the file is over the high-water mark.
        A failure is logged and dropped: a buffer that could not be trimmed is a large file,
        and taking the daemon down over it would stop the jobs too.
        """
        trimmed = []
        if sessions_mod is None:
            return trimmed
        for name in sorted(self.session_names):
            try:
                result = sessions_mod.trim_stream(name)
            except sessions_mod.SessionError as exc:
                self.log("could not trim the buffer for session %s: %s" % (name, exc))
                continue
            if result.get("trimmed"):
                trimmed.append(name)
        return trimmed

    # ----- startup, reconciliation, shutdown -------------------------------

    def reconcile(self):
        """Startup reconciliation. `claim.reconcile()` decides; THIS emits (CONTRACT §16.2).

        * **adopted** — the pid and start-time still match, so the child survived this
          daemon's death. It is re-registered and nothing is emitted yet: exactly one result
          when it ends, which is the guarantee `docs/EVENTS.md` §4 makes.
        * **failed** — `job-failed` citing the recorded pid and pid_start as evidence, plus
          the start-time observed now, because that is what distinguishes "the process is
          gone" from "that pid belongs to something else now" — a crash and a pid reuse want
          different human responses.

        Sessions are re-learned here too (`discover_sessions`), for the same reason: a restart
        must not lose responsibility for something that is still running. There is no session
        equivalent of adoption to do — a tmux session survives this daemon's death by design,
        which is the whole reason sessions are tmux — only the trim to take back ownership of.

        Returns the outcomes so a caller (and `--once`) can see what happened.
        """
        self.discover_sessions()
        outcomes = claim.reconcile()
        for outcome in outcomes:
            self._apply_reconciled(outcome)
        return outcomes

    def _apply_reconciled(self, outcome, fail_reason="process gone at reconciliation"):
        """Act on one `claim.reconcile_one` outcome: register an adopted child, or fail the job."""
        job_id = outcome.get("job_id")
        evidence = dict(outcome.get("evidence") or {})
        job_spec = self._spec_for(job_id)
        worktree = evidence.get("worktree") or claim.worktree_path(job_id)
        if outcome.get("outcome") in ("adopted", "unknown"):
            # "unknown": the process could not be checked (a timeout, an error). Kept and watched
            # exactly like an adopted child, never failed on that; poll decides it later.
            self.running[job_id] = {
                "job_id": job_id,
                "spec": job_spec,
                "pid": evidence.get("pid"),
                "pid_start": evidence.get("pid_start"),
                "started_at": evidence.get("started_at") or ids.now(),
                "worktree": worktree,
                "checked_out": getattr(job_spec, "ref", "") if job_spec else "",
                "adopted": True,
                "cancelled": False,
                "unverified": outcome.get("outcome") == "unknown",
            }
            self.log("adopted %s (pid %s): %s"
                     % (job_id, evidence.get("pid"), evidence.get("reason")))
            return
        started = evidence.get("started_at") or ids.now()
        try:
            started = int(started)
        except (TypeError, ValueError):
            started = ids.now()
        self.fail(job_id, job_spec, fail_reason,
                  str(evidence.get("reason") or ""), worktree=worktree,
                  evidence={"pid": evidence.get("pid"),
                            "pid_start": evidence.get("pid_start"),
                            "pid_source": evidence.get("pid_source"),
                            "observed_start": evidence.get("observed_pid_start") or ""},
                  duration_s=max(0, ids.now() - started))

    def held_claim_is_mine_to_decide(self, job_id):
        """True when a claim with no done record and nothing in `self.running` is this daemon's to
        reconcile now, after startup (fix/runner-orphan-after-spawn).

        Startup `reconcile()` already decided every claim that existed when this daemon started
        (adopted into `running`, or failed with a done record). So a held, undecided claim not in
        `running` is either this instance's own orphan, a pre-instance-field claim, or a claim a
        CONCURRENT daemon on the same state home made after this one started. The last is that
        daemon's to run and is left alone, as is an unreadable claim (a writer mid-write).
        """
        if job_id in self.running or job_id in self._pending_done:
            return False                                  # running, or decided with its record pending
        try:
            if claim.has_done(job_id) or not claim.has_claim(job_id):
                return False
        except ValueError:
            return False                                  # an unsafe id: never ours
        record = claim.read_claim(job_id)
        if not record:
            self.log("left %s alone: its claim is unreadable or empty" % job_id)
            return False
        owner = record.get("runner_instance")
        if owner and owner != self.instance_id:
            self.log("left %s alone: claimed by another daemon instance (%s)" % (job_id, owner))
            return False
        return True

    def reconcile_held_claim(self, job_id, why):
        """Decide one held claim in place, exactly as startup does. Returns the outcome or None."""
        if not self.held_claim_is_mine_to_decide(job_id):
            return None
        outcome = claim.reconcile_one(job_id)
        if outcome is None:
            return None
        self.log("reconciled %s in place (%s): %s"
                 % (job_id, why, outcome.get("outcome")))
        self._apply_reconciled(outcome)
        return outcome

    def _spec_for(self, job_id):
        """The persisted spec for a job, as a JobSpec, or None.

        None is survivable: a reconciled job with no spec file still gets a result event,
        just one with no artifact hash. Refusing to report an outcome because a sidecar is
        missing would be the worse failure.
        """
        raw = api.read_spec(job_id)
        if not raw:
            return None
        try:
            return spec_mod.JobSpec.from_dict(raw)
        except spec_mod.SpecError:
            return None

    def announce(self):
        """`runner-online`, after the bind guard has already passed.

        Emitted after `serve()` rather than before it, so the event can only exist for a
        daemon that is actually listening on an allowed address — `docs/EVENTS.md` §7 says
        `bind` is always loopback or inside the tailnet, and this ordering is why that is
        true rather than hoped.
        """
        self.emit(events.fabric_event(
            "runner-online", self.name,
            {"labels": dict(self.labels), "version": __version__,
             "bind": self.bind, "port": self.port, "addresses": list(self.addresses),
             "python": platform.python_version(), "fingerprint": self.fingerprint},
            "runner %s online on %s:%s" % (self.name, self.bind, self.port), self.source))

    def health_event(self):
        """`runner-health` — periodic self-measurement, timestamps only for auth.

        `agent_auth` is the highest-value field on the bus (CONTRACT §6): the conductor
        refuses to place a job on a runner whose auth expires inside the job's `timeout_s`,
        which turns a 3am auth failure into a placement refusal that names its reason.
        Measured 2026-08-17: host-a's record carried a refresh expiry of 2026-08-09.
        (CORRECTED 2026-08-17: the refresh-token timestamp was real, but the conclusion that host-a could not run `claude` was wrong — it was working, with an emptied credentials record. See PROPOSALS §2.1.)
        """
        payload = {
            "jobs_running": len(self.running),
            "agent_auth": creds.agent_auth_expiry(),
            # The generalised per-kind auth map (claude, codex, ...), mirroring /api/health so a
            # conductor tailing the bus can judge a non-claude agent's presence+auth on this
            # runner without an HTTP fetch. `agent_auth` stays authoritative for claude.
            "agents": agents.probe_all(),
            "load1": _load1(),
            # `load1` means nothing without the cores it is spread over, and a box with no free
            # memory is saturated at any load: `gb shard` places by both (galaxybrain/shard.py).
            "cpus": os.cpu_count(),
            "mem_available_bytes": _mem_available(),
            "disk_free_bytes": _disk_free(state_home()),
            "addresses": list(self.addresses),
            # This runner resolves `command_ref` (DESIGN-job-queued-argv-cap-2026-11-27). The
            # conductor elides a large argv only for an assignee whose LAST health line says
            # so; an absent field — every older runner — means "send the full argv".
            "job_bodies": 1,
        }
        if self.fingerprint:
            # security review N8: the conductor keys its job_bodies gate on this, not the name.
            payload["fingerprint"] = self.fingerprint
        if self.last_fetch_error:
            payload["conductor"] = _one_line(self.last_fetch_error)
        if self._pending_done:
            # Decided and announced, not yet on disk: the local /api/jobs reads these as running
            # until the retry lands, so the bus says which ones.
            payload["done_records_pending"] = sorted(self._pending_done)[:20]
        self.emit(events.fabric_event(
            "runner-health", self.name, payload,
            "runner %s healthy: %d job(s) running" % (self.name, len(self.running)),
            self.source))
        self._last_health = ids.now()

    def _write_observed(self):
        """Refresh this node's observed agent-session inventory into `observed.json` — the
        census of the plain-tmux Claude/codex sessions the fabric did not create (OBSERVED
        SESSION INVENTORY). Pure poll state, written (not appended to the bus); best-effort so a
        tmux/ps hiccup never takes the daemon down. On the conductor this file is what `fab`
        lands on."""
        try:
            from . import observed
            from . import sessions as sessions_mod
            # `sessions.tmux_socket()`, not a raw environ read: it resolves GB_TMUX_SOCKET
            # ahead of FABRIC_TMUX_SOCKET, and reading only the legacy name here meant an
            # operator who set the CURRENT spelling got sessions created on a labelled server
            # (sessions.py honoured it) that this census never looked at. Split brain on one
            # variable. The enclosing `except Exception` keeps a malformed label from taking
            # the daemon down; session creation reports it properly.
            observed.write_observed(state_home(), self.name, sessions_mod.tmux_socket())
        except Exception:
            pass

    def offline(self, reason="daemon stopped"):
        """`runner-offline` on a clean shutdown. **Its absence is normal** — a killed daemon
        never emits it, and `docs/EVENTS.md` §7 tells consumers not to treat that as an
        anomaly."""
        self.emit(events.fabric_event(
            "runner-offline", self.name,
            {"reason": reason, "last_seen": ids.now()},
            "runner %s offline: %s" % (self.name, reason), self.source))

    def context(self):
        """The `api.Context` this runner's HTTP surface serves from."""
        return api.Context(name=self.name, fingerprint=self.fingerprint,
                           labels=self.labels, bind=self.bind, port=self.port,
                           started_at=self.started_at, stop=self.stop,
                           source=self.source, jobs_running=lambda: len(self.running),
                           addresses=lambda: list(self.addresses))

    def serve(self):
        """Start the GET-only HTTP surface. Raises `BindRefused` for anything public.

        In `--bind lan` mode: one socket on loopback and one per LAN address, each through the
        same bind guard (`api.serve` -> `transport.resolve_bind`), never `0.0.0.0` — so the
        guard's absolute refusals stand and a public interface is still unbindable.
        """
        if self.lan_mode:
            self.refresh_addresses(force=True)
            self.rebind()
            return self._httpd
        ctx = self.context()
        self._httpd, self._http_thread = api.serve(ctx, bind=self.bind, port=self.port)
        self.bind, self.port = ctx.bind, ctx.port
        self._servers[self.bind] = (self._httpd, self._http_thread)
        return self._httpd

    def bind_targets(self):
        """What `--bind lan` serves on: loopback, then every current LAN address."""
        return ["127.0.0.1"] + [a for a in self.addresses if a != "127.0.0.1"]

    def rebind(self):
        """Make the open sockets match `bind_targets()`: close the gone, open the new.

        A refused or unbindable address is logged and skipped, never fatal — the address may
        have vanished between the listing and the bind, and the next check will try again.
        """
        wanted = self.bind_targets()
        for addr in list(self._servers):
            if addr not in wanted:
                httpd, _thread = self._servers.pop(addr)
                try:
                    httpd.shutdown()
                    httpd.server_close()
                except Exception:
                    pass
                self.log("stopped serving on %s:%s" % (addr, self.port))
        for addr in wanted:
            if addr in self._servers:
                continue
            ctx = self.context()
            try:
                httpd, thread = api.serve(ctx, bind=addr, port=self.port)
            except (transport.BindRefused, OSError) as exc:
                self.log("cannot serve on %s:%s: %s" % (addr, self.port, exc))
                continue
            # port=0 (tests) asks the kernel once; every later socket reuses that port.
            self.port = ctx.port
            self._servers[addr] = (httpd, thread)
            if addr != "127.0.0.1":
                self.log("serving on %s:%s" % (addr, self.port))
        lan = [a for a in wanted if a in self._servers and a != "127.0.0.1"]
        self.bind = lan[0] if lan else "127.0.0.1"
        self._httpd = (self._servers.get(self.bind) or (None, None))[0]

    def run_once(self):
        """Reconcile, then one tick. What `fabricd --once` runs.

        Reconciliation first and unconditionally: a daemon that dispatched before deciding
        the fate of the claims it left behind could spawn a second attempt for a job whose
        first attempt is still running.
        """
        outcomes = self.reconcile()
        report = self.tick()
        report["reconciled"] = outcomes
        return report

    def run_forever(self, serve_http=True):
        """The daemon. Serve, reconcile, announce, then tick until stopped.

        THE LISTENER COMES FIRST (fix/runner-orphan-after-spawn, scope update after the
        2026-12-10 Windows-runner restart). Reconciliation writes done records, and on win32 each
        one runs the ACL helper (powershell + icacls, up to WIN32_ACL_TIMEOUT_S per path); with
        the helper failing, a reconcile ahead of the bind kept 8787 closed for ~100 s, and the
        tunnel with it. The HTTP surface is GET-only and reads the files as they are, so
        nothing it serves depends on reconciliation having finished; what DOES depend on it,
        dispatch, still waits for it, because `tick()` runs only after `reconcile()` returns.
        """
        self.log_exec_pin()
        self.refresh_addresses(force=True)
        if serve_http:
            self.serve()
        self.reconcile()
        self.announce()
        self.health_event()
        self._write_observed()
        try:
            while not self.stop.is_set():
                self.refresh_addresses()
                self.tick()
                api.flush_held_events()     # S-7: a stopped flood still reports its count
                api.watch_loopback_trust(self.name, self.source)   # security review R3
                if ids.now() - self._last_health >= HEALTH_EVERY_S:
                    self.health_event()
                    self._write_observed()
                self.stop.wait(self.poll_s)
        finally:
            self.shutdown()

    def shutdown(self, reason="daemon stopped"):
        """Stop serving and record it. The children are deliberately left alone.

        A restart adopts them (D-10); killing a job because its supervisor is restarting
        would make every deploy a lost run, and adoption is the whole reason the child's
        output goes to a file rather than into this process's pipe.
        """
        self.stop.set()
        servers = list(self._servers.values())
        if self._httpd is not None and all(h is not self._httpd for h, _t in servers):
            servers.append((self._httpd, None))
        for httpd, _thread in servers:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        self._servers = {}
        self._httpd = None
        self.offline(reason)


def _one_line(text):
    return " ".join(str(text).split())[:200]


def _msg_detail(payload):
    """The part of a refusal's `msg` after its reason: a credential NAME (spec.NEEDS_RE), or "".

    `msg` crosses machines (federation.foreign_line keeps a fabric template), so it carries ids
    and codes only. A failed probe is a shell command from the spec (`env | grep TOKEN` is a
    legal one) and stays in the payload, which the mirror does not carry."""
    name = payload.get("credential")
    if isinstance(name, str) and spec_mod.NEEDS_RE.match(name):
        return ": %s" % name
    return ""


def _load1():
    try:
        return round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        return None


def _mem_available(meminfo="/proc/meminfo"):
    """Bytes of memory available to new work (Linux `MemAvailable`), or None where it cannot be read
    (macOS and Windows have no /proc/meminfo; None means "not measured", never "none free")."""
    try:
        with open(meminfo) as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _disk_free(path):
    """Free bytes available to this user on `path`'s volume, or None if it cannot be read.

    `shutil.disk_usage`, not `os.statvfs`: Windows has no statvfs, so the AttributeError
    was swallowed and every Windows runner reported null. host-b ran out of disk on
    2026-10-01 while its heartbeat carried no number that could have warned anyone.
    """
    try:
        return int(shutil.disk_usage(path).free)
    except (OSError, ValueError):
        return None
