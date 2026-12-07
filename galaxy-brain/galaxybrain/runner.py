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

import json
import os
import shutil
import platform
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
from . import ids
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


def conductor_path():
    """`transport.conductor_path()` — see §16.22. Kept as a name, not as a second copy."""
    return transport.conductor_path()


def read_conductor():
    """`transport.read_conductor()` — `{}` when this runner has not been pointed anywhere."""
    return transport.read_conductor()


def write_json_private(path, obj):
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
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".spec-")
    try:
        # os.fchmod is ABSENT on win32 (raises AttributeError, not OSError), so a bare call
        # takes the whole claim down here — this is the line that silently killed every
        # command-job claim on the first Windows box (worktree created, then nothing). Guard
        # it like proc/transport do; where it is missing, chmod the path after the rename.
        fchmod = getattr(os, "fchmod", None)
        if os.name == "nt":
            if not proc.restrict_windows_acl(tmp):
                raise OSError("could not protect temporary Windows spec ACL")
        elif fchmod is not None:
            fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(obj, sort_keys=True, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name == "nt":
            if not proc.restrict_windows_acl(path):
                raise OSError("could not protect Windows spec ACL")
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
                 tree_kill_fn=None, alive_fn=None, sleep_fn=None, clock_fn=None):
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

    Stage 2, forceful: `taskkill /T /F /PID` — the tree, with the snapshot race
    `proc.taskkill_tree` documents. A Job Object is the more correct mechanism and is named
    there as the intended successor.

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

    code, terminated = tree_kill_fn(pid)
    prefix = "" if delivered else "CTRL_BREAK_EVENT could not be delivered; "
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
REMOTE_SEND_KINDS = ("send-requested", "send-request-accepted", "send-request-refused", "send-request-outcome")
#: The operator's switch for taking them in: absent means OFF.
INTAKE_SWITCH = "remote-send-intake"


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
                 local_addresses=None, body_fetch=None):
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
        self.conductor = dict(conductor) if isinstance(conductor, dict) else read_conductor()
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
        result = transport.fetch_since(peer, offset)
        if report:
            self.report_sent(report, peer.get("_report_result"))
        return result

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

    def tick(self):
        """One pass: poll children, then tail the bus, then decide. Returns a small report.

        Children first, on purpose. A batch that dispatches work before collecting finished
        work would report a result later than it knew it, and a `job-done` whose timestamp
        is a poll interval late is a measurement nobody can trust afterwards.
        """
        report = {"finished": self.poll_children(), "handled": 0, "fetch_error": "",
                  # Trimmed here rather than after the fetch, because a session keeps printing
                  # while the conductor is unreachable and an unbounded ring buffer is the
                  # disk-eating credential store GROUND-UP §5.3 shrank the cockpit's capture to
                  # avoid. An absence of dispatch is not a reason to stop housekeeping.
                  "sessions_trimmed": self.trim_sessions()}
        self.maybe_prune_job_bodies()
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
        for raw in text.splitlines(True):
            line_end = cursor + len(raw.encode("utf-8"))
            line = raw.strip()
            if line:
                ev = bus.parse(line)
                if ev is not None:
                    self._line_offset = cursor        # where this line starts on the far bus (the intake stamps it)
                    try:
                        if self.handle_event(ev):
                            handled += 1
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
        return False

    # ----- remote send: take in the lines addressed to this machine ----------

    def intake_enabled(self):
        """True only while the operator has put `remote-send-intake` in the state dir: a regular file, not a symlink.

        OFF BY DEFAULT, and a file rather than a flag so turning it on is one visible act per machine, read per line with no
        restart (the same shape as `legacy-token-ok`). With it off a runner copies nothing off the conductor's bus."""
        path = os.path.join(state_home(), INTAKE_SWITCH)
        return os.path.isfile(path) and not os.path.islink(path)

    def handle_remote_send(self, ev):
        """Take in one remote-send line (H1, Option 1 of katra/tasks/2026-11-29-decision-for-the-conductor-...). True when it was
        copied onto this machine's own bus.

        A runner mirrors nothing, but it may take in a line ADDRESSED TO IT: the four kinds in REMOTE_SEND_KINDS and only
        when `to_host` is this machine's name, copied VERBATIM, with the one stamp a mirror gives (`origin`, `origin_offset`).
        Everything else on the conductor's bus stays there, and nothing here runs, types or answers: the target's stemd
        reads this bus, and its own allow file (`send-hosts`) still decides who may type.

        WHERE `origin` COMES FROM. Never from the body. A line the conductor's bus carries with no `origin` is the
        CONDUCTOR'S OWN, and is stamped with the conductor's name from this runner's own `conductor.json`
        (`federation.mirrored_line`, the one stamping function, so the same rules apply). A line that arrives already stamped
        was stamped by the conductor's mirror when it carried a runner's line, and is copied as it came: NEVER RESTAMPED, so
        a middle hop cannot rename who a request came from. A line carrying `origin` without the integer `origin_offset` a
        mirror always adds is malformed, not mirrored, and is refused; so is one whose origin is this machine itself (its own
        line coming back) and one whose origin is not a valid name.

        LOOP GUARD. A line taken in carries an `origin`, so the conductor's mirror will not mirror it back
        (`federation.mirror_once` skips every line that carries one), and a line whose origin is this machine is not taken
        in again.
        """
        if not self.intake_enabled() or not self.conductor:
            return False
        if str(ev.get("to_host") or "").strip().lower() != str(self.name or "").strip().lower():
            return False
        conductor = str(self.conductor.get("name") or "").strip()
        if "origin" in ev or "origin_offset" in ev:
            origin, off = ev.get("origin"), ev.get("origin_offset")
            if not isinstance(origin, str) or not federation._NAME_RE.match(origin):
                return False
            if not isinstance(off, int) or isinstance(off, bool) or off < 0:
                return False
            if origin.lower() == str(self.name or "").lower():
                return False
            line = dict(ev)                              # already stamped by the conductor's mirror: copied as it came
        else:
            try:
                line = federation.mirrored_line(ev, conductor, getattr(self, "_line_offset", 0))
            except ValueError:
                return False                             # no usable conductor name: nothing can be stamped
        return bool(bus.append(line, stamp=False))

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
        if claim.has_done(job_id) or claim.has_claim(job_id):
            return True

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
        ok, failed = self._probe_fn(job_spec.requires or [])
        if not ok:
            return self.refuse(job_id, "probe failed", {"probe": failed},
                               assignee=job_spec.assignee)

        if job_id in self.cancelled:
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
        }
        if not claim.claim(job_id, record):
            # Somebody already holds it. Not an error — this IS the at-most-one mechanism.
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

        # The identity record, post-spawn, O_EXCL (CONTRACT §16.1). False here means a
        # second child record for one job_id, which would mean a second attempt: worth an
        # alarm, never a merge.
        if not claim.record_child(job_id, pid, pid_start):
            self.log("ALARM: a child record already exists for %s" % job_id)

        started_at = ids.now()
        self.running[job_id] = {
            "job_id": job_id,
            "spec": job_spec,
            "pid": pid,
            "pid_start": pid_start,
            "started_at": started_at,
            "worktree": worktree,
            "checked_out": checked_out,
            "adopted": False,
            "cancelled": False,
        }
        self.emit(events.job_event(
            "job-claimed", job_id,
            {"pid": pid, "pid_start": pid_start, "spec_sha256": job_spec.sha256(),
             "worktree": worktree, "assignee": dict(job_spec.assignee or {})},
            "claimed by %s (pid %s)" % (self.name, pid), self.source, cwd=worktree))
        self.emit(events.job_event(
            "job-running", job_id,
            {"pid": pid, "pid_start": pid_start, "ref": job_spec.ref,
             "checked_out": checked_out, "worktree": worktree},
            "running on %s: %s in worktree" % (self.name, os.path.basename(argv[0])),
            self.source, cwd=worktree))
        if job_id in self.cancelled:
            # The cancel arrived in the same batch as the dispatch. Honour it immediately
            # rather than one tick later; the child has existed for microseconds.
            self.cancel_running(job_id)
        return True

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
        detail = ""
        for key in ("probe", "credential"):
            if payload.get(key):
                detail = ": %s" % payload[key]
                break
        record = {"outcome": "refused", "reason": reason, "exit_code": None,
                  "job_id": job_id}
        record.update(extra or {})
        try:
            claim.write_done(job_id, record)
        except OSError as exc:
            self.log("could not record the refusal of %s: %s" % (job_id, exc))
        self.emit(events.job_event(
            "job-refused", job_id, payload,
            "refused by %s: %s%s" % (self.name, reason, detail), self.source, cwd=""))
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
            "cancelled on %s: %s" % (self.name, reason), self.source, cwd=""))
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
        try:
            claim.write_done(job_id, record)
        except OSError as exc:
            self.log("could not record the failure of %s: %s" % (job_id, exc))
        payload = dict(record)
        payload["job_id"] = job_id
        message = "failed on %s: %s" % (self.name, reason)
        if detail:
            message += " (%s)" % _one_line(detail)
        self.emit(events.job_event("job-failed", job_id, payload, message, self.source,
                                   cwd=worktree))
        self.running.pop(job_id, None)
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
        try:
            claim.write_done(job_id, record)
        except OSError as exc:
            self.log("could not record the success of %s: %s" % (job_id, exc))
        payload = dict(record)
        payload["job_id"] = job_id
        self.emit(events.job_event(
            "job-done", job_id, payload,
            "done on %s in %ss: %s" % (self.name, duration_s, artifact or "(no artifact)"),
            self.source, cwd=worktree))
        self.running.pop(job_id, None)
        return True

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

            # Adopted: no Popen, so identity is the only liveness test there is.
            if proc.alive(entry.get("pid"), entry.get("pid_start")):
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
            try:
                claim.write_done(job_id, record)
            except OSError:
                pass
            payload = dict(record)
            payload["job_id"] = job_id
            self.emit(events.job_event(
                "job-cancelled", job_id, payload,
                "cancelled on %s after %ss" % (self.name, age), self.source, cwd=worktree))
            self.running.pop(job_id, None)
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
        """
        payload = ev.get("job") or {}
        job_id = str(payload.get("job_id") or "")
        if not job_id:
            return False
        self.cancelled.add(job_id)
        if job_id in self.running:
            self.cancel_running(job_id)
            return True
        # Not ours, or not started yet. Remembered, not answered: a cancel for a job this
        # machine never held is not this machine's event to emit, and `handle_queued` checks
        # `self.cancelled` so an intent that arrived in the same batch as its dispatch still
        # takes effect.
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
        3. **has this request already been satisfied?** — the replay guard, before anything is
           created, in the position `claim.has_done`/`has_claim` occupies for a job.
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

        ok, failed = self._probe_fn(payload.get("requires") or [])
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
        detail = ""
        for key in ("probe", "credential"):
            if payload.get(key):
                detail = ": %s" % payload[key]
                break
        self.emit(events.session_event(
            "session-refused", self.name, name, payload,
            "session %s refused by %s: %s%s" % (name, self.name, reason, detail),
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
            job_id = outcome.get("job_id")
            evidence = dict(outcome.get("evidence") or {})
            job_spec = self._spec_for(job_id)
            worktree = evidence.get("worktree") or claim.worktree_path(job_id)
            if outcome.get("outcome") == "adopted":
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
                }
                self.log("adopted %s (pid %s): %s"
                         % (job_id, evidence.get("pid"), evidence.get("reason")))
                continue
            started = evidence.get("started_at") or ids.now()
            self.fail(job_id, job_spec, "process gone at reconciliation",
                      str(evidence.get("reason") or ""), worktree=worktree,
                      evidence={"pid": evidence.get("pid"),
                                "pid_start": evidence.get("pid_start"),
                                "pid_source": evidence.get("pid_source"),
                                "observed_start": evidence.get("observed_pid_start") or ""},
                      duration_s=max(0, ids.now() - int(started)))
        return outcomes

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
        """The daemon. Reconcile, announce, serve, then tick until stopped."""
        self.reconcile()
        self.refresh_addresses(force=True)
        if serve_http:
            self.serve()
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
