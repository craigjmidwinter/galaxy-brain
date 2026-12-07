"""The inventory, selector matching, and the pre-claim probes.

Two mechanisms live here, and the reason they are separate is the whole point of the module.

**Labels are coarse claims a human verified** (D-20). `state_home()/runners` is the
*authoritative* inventory — one line per machine, `<fingerprint> <name> <k=v,k=v>` — and it is
operator-edited from the out-of-band announce bundle. A runner's self-report never overrides it,
because a machine asserting its own labels is a machine that can place jobs on itself. The
vocabulary stays small on purpose (`os=`, `docker=`, `gpu=`, `premiere=`): the moment labels
try to describe installed software, the file becomes a package manifest that must be
re-verified by hand on every machine forever, and it will be wrong within a week.

**Probes are questions asked of the machine, now** (PROPOSALS §2.4). Measured 2026-08-17:
host-a satisfies every coarse selector a chess job would carry (`os=linux`) and has no
`stockfish`, no `node` on PATH, and python 3.8.10. Selector-only placement therefore *passes*
and then fails eight minutes into the run. `requires:` closes that gap by running each probe
via `/bin/sh -c` **before the claim** — a failure is `job-refused` naming the probe, and it
costs nothing because no worktree and no credentials exist yet (CONTRACT §6).

**The probe interpreter is per-platform, and that is a vocabulary difference, not a detail**
(CONTRACT §17.2). There is no `/bin/sh` on native win32, so until now `Popen` raised `OSError`
there and *every* job carrying `requires:` was refused on a Windows runner — safe and useless.
The win32 branch runs `cmd /c <probe>`; see `WINDOWS_SHELL` for why `cmd` and not PowerShell,
and note the consequence a spec author cannot be shielded from: `command -v stockfish` is not
a thing `cmd` can run, so a job that must be placeable on both a Linux and a Windows runner
carries probes written for both or carries none.

Everything that reads a human-edited file here is written to survive that file: a malformed
line is skipped, never a crash. The operator edits `runners` at 3am beside `admitted-peers`, and a
daemon that dies on a stray tab takes the fleet's visibility with it.
"""
from __future__ import annotations

import os
import subprocess

from . import proc
from . import state_home

#: Default per-probe ceiling. `command -v stockfish` is milliseconds; ten seconds is
#: generous for the pathological case (a probe that touches a cold network mount) while
#: keeping the whole pre-claim check bounded and far below any job's `timeout_s`.
DEFAULT_PROBE_TIMEOUT_S = 10

SHELL = "/bin/sh"
SHELL_FLAG = "-c"

#: **`cmd.exe /c`, chosen explicitly (CONTRACT §17.2 requires the choice be documented, not
#: silent).** Four reasons, in the order they mattered:
#:
#: 1. *It is always there.* `cmd.exe` ships with every Windows install and every Windows
#:    container base image. `powershell.exe` is absent from some Nano/Core images and
#:    `pwsh.exe` is a separate install; a probe interpreter that might not exist reintroduces
#:    exactly the bug this branch fixes — every `requires:` job refused for the wrong reason.
#: 2. *Exit codes mean what we need them to mean.* A probe is satisfied iff it exits 0.
#:    `cmd /c where stockfish` exits 0/1 cleanly. PowerShell's native-command exit story is
#:    muddier: a failing native command leaves `$LASTEXITCODE` set but PowerShell itself still
#:    exits 0 unless the script says otherwise, so every probe would need a `; exit
#:    $LASTEXITCODE` tail welded onto it — i.e. the fabric rewriting the human's probe text,
#:    which is how a probe stops meaning what it says.
#: 3. *Startup cost.* `cmd` starts in single-digit milliseconds; `powershell -NoProfile` costs
#:    hundreds. Probes run before every claim, in series, per job.
#: 4. *The escape hatch is one word wide.* A probe that genuinely needs PowerShell writes it:
#:    `powershell -NoProfile -Command "..."`. Choosing PowerShell as the default would give no
#:    equally easy way back to `cmd`'s exit semantics.
WINDOWS_SHELL = "cmd.exe"
WINDOWS_SHELL_FLAG = "/c"


def inventory_path(path=None):
    """`state_home()/runners` unless overridden.

    Beside `admitted-peers` and in the same human-readable register, because they are edited
    in the same sitting: admitting a peer and recording what that peer is are one act (C-6).
    """
    return path if path else os.path.join(state_home(), "runners")


def parse_labels(text):
    """`"os=linux,docker=true"` -> `{"os": "linux", "docker": "true"}`.

    Two deliberate refusals:

    * A bare segment with no `=` is **skipped, not read as true**. `gpu` silently meaning
      `gpu=true` would let a typo grant a capability, and placement decisions are made from
      this dict.
    * A repeated key keeps the FIRST value. Appending to a line must not be able to quietly
      widen what a machine claims to be.

    Values are kept verbatim (only stripped): matching is exact string equality, so
    normalizing case here would make `matches()` lie about what the file says.
    """
    labels = {}
    if not isinstance(text, str):
        return labels
    for segment in text.split(","):
        segment = segment.strip()
        if not segment or "=" not in segment:
            continue
        key, _, value = segment.partition("=")
        key = key.strip()
        value = value.strip()
        if not key or not value:
            continue
        if key not in labels:
            labels[key] = value
    return labels


def format_labels(labels):
    """The inverse of `parse_labels`, sorted so a rewritten line is stable in git/diffs."""
    if not isinstance(labels, dict):
        return ""
    return ",".join("%s=%s" % (k, labels[k]) for k in sorted(labels))


def read_inventory(path=None):
    """`{fingerprint: {"name": str, "labels": dict}}` from the `runners` file.

    Format per line: `<fingerprint> <name> [<k=v,k=v>]`. `#` comments and blank lines are
    ignored. The labels field is optional — a machine with no labels is a machine that only
    ever runs selector-free jobs, which is honest and occasionally what you want.

    A line with fewer than two fields is skipped rather than half-read: a fingerprint with no
    name cannot be reported to a human, and D-20's whole point is that this file is something
    a human verified. A duplicate fingerprint keeps the FIRST entry, for the same reason
    `parse_labels` does — an appended line must not silently re-label an admitted machine.

    A missing file is `{}`, not an error: that is the state of every machine before the operator
    admits anything, and `placement.choose` turning it into `job-unassigned` is the correct
    behaviour (D-20), not an exception in a dispatch path.
    """
    inventory = {}
    try:
        with open(inventory_path(path), "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return inventory
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split(None, 2)
        if len(fields) < 2:
            continue
        fingerprint, name = fields[0], fields[1]
        labels = parse_labels(fields[2]) if len(fields) > 2 else {}
        if fingerprint in inventory:
            continue
        inventory[fingerprint] = {"name": name, "labels": labels}
    return inventory


#: Label keys that carry CONNECTIVITY, not capability, and therefore may never satisfy a
#: selector. The `runners` inventory has no address column (D-20 is
#: `<fingerprint> <name> <k=v,k=v>`), so federation reads a peer's address out of these keys on
#: the same line — one inventory rather than a second file that could disagree with the first.
#:
#: But a label is documented as describing a machine "coarsely and stably" (docs/CONCEPTS.md),
#: and an address is neither: it changes with DHCP, with roaming, with a tailnet coming up. So
#: `matches()` treats these as ABSENT on the label side, which makes a selector like
#: `host=192.0.2.33` fail to match anything and the job land as `job-unassigned` with a
#: reason — recorded, never silently pinned to an address somebody typed once.
#:
#: Failing closed here rather than refusing in `spec.validate` is deliberate: it needs no change
#: to the spec schema while a builder is concurrently editing the dispatch path, and D-20 already
#: guarantees an unplaceable job is recorded rather than dropped.
CONNECTION_KEYS = ("host", "addr", "address", "url", "port")


#: The ONE selector key a runner satisfies without any label: `node=<name>` matches the runner by the name the operator admitted
#: it under (the second column of the `runners` inventory), so a job can be aimed at one machine without hand-writing a label
#: for it. It is a name, not an address: `host=` and the other CONNECTION_KEYS still never match.
NODE_KEY = "node"


def matches(selectors, labels, name=None):
    """True only when **every** selector matches exactly (D-20). `name` is the runner's admitted name: with it, `node=<name>`
    is satisfied by the name itself (the built-in selector), with no `node` label needed; a hand-set `node` label still
    matches as before.

    `{"os": "linux", "docker": "true"}` does not run on a machine that satisfies only `os`.
    A missing label is a mismatch, never a wildcard: absence of a claim is not a claim, and
    the failure mode of the other choice is a docker job landing on the machine that has no
    docker precisely because nobody wrote the label down.

    No selectors matches anything. That is intended and safe *only* because D-20 also
    requires the conductor to name an assignee and to validate it — an empty selector set
    means "I do not care where", not "run everywhere".
    """
    if not isinstance(selectors, dict):
        return False
    if not isinstance(labels, dict):
        return False
    for key, want in selectors.items():
        if key == NODE_KEY and name is not None and str(name).strip() == str(want).strip():
            continue                                    # the built-in: the runner's own admitted name
        have = None if key in CONNECTION_KEYS else labels.get(key)
        if have is None:
            return False
        if str(have).strip() != str(want).strip():
            return False
    return True


def unmatched(selectors, labels, name=None):
    """The selectors that failed, as `[(key, wanted, got_or_None)]`. `name` is the runner's admitted name, which satisfies
    `node=<name>` (see `matches`).

    Placement needs to *say why* a machine was rejected, not merely that it was: a refusal
    that names the selector and the label it found is fixable without ssh'ing anywhere.
    """
    bad = []
    if not isinstance(selectors, dict):
        return bad
    labels = labels if isinstance(labels, dict) else {}
    for key in sorted(selectors.keys()):
        want = selectors[key]
        if key == NODE_KEY and name is not None and str(name).strip() == str(want).strip():
            continue
        have = labels.get(key)
        if have is None or str(have).strip() != str(want).strip():
            bad.append((key, want, have))
    return bad


def probe_argv(probe, platform=None):
    """The argv that runs one probe, per platform.

    Spelled out rather than `shell=True` so the interpreter is pinned and visible: `shell=True`
    would silently be `/bin/sh` on POSIX and `%COMSPEC%` on win32, and `%COMSPEC%` is a
    user-settable environment variable — a probe interpreter an untrusted environment can
    choose is not a pinned interpreter.
    """
    if proc.is_windows(platform):
        return [WINDOWS_SHELL, WINDOWS_SHELL_FLAG, probe]
    return [SHELL, SHELL_FLAG, probe]


def _kill_group(popen, platform=None, tree_kill_fn=None):
    """Kill the probe's whole process group/tree, not just the interpreter we spawned.

    The probe runs in its own group (`proc.group_spawn_kwargs`), so a `command -v foo | grep
    bar` that hangs leaves children the shell's own death would not reap. A leaked process on
    a runner outlives the job that made it and is invisible in every event we emit.

    POSIX gets `killpg(-9)`. win32 has no `os.killpg` — it is *absent*, so calling it there
    raises AttributeError rather than OSError — and `Popen.kill()` there is `TerminateProcess`,
    which kills one process while a piped probe has several (§17.1). So win32 gets
    `taskkill /T /F`, the same stage-2 mechanism the runner uses to cancel a job, from the same
    implementation in `proc.py`.

    Note the asymmetry with cancellation: a probe gets NO graceful stage. A CTRL_BREAK courtesy
    exists so an agent can flush the log that is its only record; a probe's output is discarded
    unread by design (see `run_probes`), so there is nothing for it to flush and nothing a grace
    period would buy but latency before every claim.
    """
    if proc.is_windows(platform):
        kill_tree = tree_kill_fn or proc.taskkill_tree
        kill_tree(popen.pid)
        return
    try:
        os.killpg(os.getpgid(popen.pid), 9)
    except OSError:
        try:
            popen.kill()
        except OSError:
            pass


def run_probes(requires, timeout_s=DEFAULT_PROBE_TIMEOUT_S, platform=None,
               popen_factory=None, tree_kill_fn=None):
    """`(ok, failed_probe_or_None)` — run each `requires` entry, all must exit 0.

    Runs **before the claim** (PROPOSALS §2.4), so a machine that lacks a binary refuses the
    job instead of discovering it mid-run. `timeout_s` is **per probe**: the point is to fail
    fast, and a shared budget would make the last probe's verdict depend on the previous
    probes' latency. A timeout counts as a failure — a probe that cannot answer in ten
    seconds has not established anything.

    The interpreter is pinned per platform by `probe_argv`: `/bin/sh -c` on POSIX, `cmd /c` on
    win32 (§17.2 — see `WINDOWS_SHELL` for why `cmd`). Before that branch existed, `Popen`
    raised `OSError` on win32 for want of `/bin/sh` and every probe "honestly failed", which
    meant every job carrying `requires:` was refused on a Windows runner. The OSError branch
    stays as the last line of defence — a machine with no interpreter at all still refuses
    rather than pretending the requirement was checked.

    **All three streams go to /dev/null.** Nothing a probe prints is captured, logged, or
    returned — `env | grep TOKEN` is a legal probe, and the only thing this function is
    allowed to reveal is *which command failed*, never what it said (CONTRACT §0.5). This is
    unchanged on win32: `set` prints the whole environment there just as readily.

    `platform`, `popen_factory` and `tree_kill_fn` are injection seams, not options. There is
    no `cmd.exe` on the machine this was written on, so the win32 branch is reachable only by
    a test that names the platform and hands over a fake process; the alternative is shipping
    an interpreter choice nobody has executed.
    """
    if not requires:
        return True, None
    if not isinstance(requires, (list, tuple)):
        return False, str(requires)
    try:
        limit = max(1, int(timeout_s))
    except (TypeError, ValueError):
        limit = DEFAULT_PROBE_TIMEOUT_S
    for probe in requires:
        if not isinstance(probe, str) or not probe.strip():
            # An unvalidated list reached us. Refusing is right: an entry we cannot run is
            # not a requirement we can claim to have checked.
            return False, str(probe)
        if not _probe_ok(probe, limit, platform=platform, popen_factory=popen_factory,
                         tree_kill_fn=tree_kill_fn):
            return False, probe
    return True, None


def _probe_ok(probe, limit, platform=None, popen_factory=None, tree_kill_fn=None):
    """One probe: True only on a clean exit 0 inside `limit` seconds."""
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    # POSIX: start_new_session. win32: CREATE_NEW_PROCESS_GROUP. One definition, in proc.py,
    # so the probe path and the job path cannot drift into disagreeing about what a group is.
    kwargs.update(proc.group_spawn_kwargs(platform))
    factory = popen_factory or subprocess.Popen
    try:
        popen = factory(probe_argv(probe, platform), **kwargs)
    except OSError:
        # No interpreter, or fork failed. Unanswerable, therefore unsatisfied.
        return False
    try:
        code = popen.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        _kill_group(popen, platform=platform, tree_kill_fn=tree_kill_fn)
        try:
            popen.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return False
    return code == 0
