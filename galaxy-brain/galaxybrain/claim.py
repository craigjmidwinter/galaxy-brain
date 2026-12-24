"""At-most-one attempt, on disk — the claim record, the done record, reconciliation.

The whole safety property of the fabric reduces to one filesystem primitive: a claim is
created with `O_CREAT|O_EXCL|O_WRONLY`, so exactly one attempt can ever win it. Everything
else follows from that.

* **`claim()` returning False is not an error, it is the mechanism** (D-10, PROPOSALS §1.3).
  A replayed cursor, a second daemon, a duplicated dispatch — each finds the claim already
  there, starts nothing, and carries on. Read first, act, ack last. Nothing here ever
  truncates or overwrites an existing claim, because that byte-for-byte record is the only
  evidence of who is running the job and how to identify their process.
* **The claim carries `(pid, pid_start)`, not a pid** (see `proc.py`). Pids recycle; the
  pair does not.
* **`write_done()` happens BEFORE the result event is appended to the bus** (CONTRACT §4.3),
  so the bus is never the only record of an outcome. A crash between the two loses an event,
  not the fact — and reconciliation skips the job because the done record exists.
* **`reconcile()` reads and returns; it never writes and never touches the bus.** Emission
  belongs to the runner daemon (wave 2): one component decides outcomes, one component
  publishes them. Keeping this module free of bus writes is what lets a human, a test, or a
  future `fabric` CLI ask "what is the state of the claims?" with zero side effects.

Layout is CONTRACT §2: `jobs/<job_id>.claim`, `.done`, `.log`, and the worktree at
`jobs/<job_id>/` — the job_id in every path so an outside `ps` can bind a process to a
posted spec (D-18).

ONE ORDERING PROBLEM THE CONTRACT DOES NOT RESOLVE, and how it is handled here.
The claim must be created *before* the child is spawned — a daemon that spawns first and
claims second has already made an attempt by the time it loses the race, so two daemons
would produce two attempts and the O_EXCL would be decoration. But the claim record is
specified to carry `pid` and `pid_start`, which do not exist until after the spawn, and an
existing claim is never rewritten. The two requirements cannot both hold in one file write.

Resolved without touching the claim's immutability: the winner — and only the winner can
reach this code — records the child's identity in a sidecar `<job_id>.child`, also O_EXCL,
immediately after `proc.spawn_to_file` returns. `reconcile()` reads the claim first and falls
back to the sidecar, reporting which source it used. A crash in the window between the two
leaves a claim with no verifiable identity, which reconciliation reports as failed and says
why — the correct outcome, because a child nobody can identify must never be adopted and
must never be retried. **This sidecar is an addition, not a contract signature; the
conductor should bless it or rule otherwise before wave 2 depends on it.**
"""
from __future__ import annotations

import errno
import json
import os
import re
import tempfile

from . import ensure_jobs_dir, jobs_dir
from . import proc as _proc
from .ids import now

# The fields PROPOSALS §1.3 fixes for the claim record. Recorded here as documentation and
# as the checklist `claim_problems` reads; a claim missing pid_start is a claim that can
# never be verified, so it is worth naming loudly at write time rather than at 3am.
CLAIM_FIELDS = ("job_id", "pid", "pid_start", "started_at", "worktree", "assignee",
                "spec_sha256")

# A job_id becomes a filename, and job ids arrive off the bus. Anything that could escape
# jobs_dir() is refused rather than sanitized: silently rewriting an attacker-supplied path
# into a "safe" one produces a claim under a name nobody can find again. Deliberately looser
# than ids.JOB_ID_RE so tests and hand-made ids work, but never permissive about separators.
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _safe_job_id(job_id):
    if not isinstance(job_id, str) or not _SAFE_ID.match(job_id) or ".." in job_id:
        raise ValueError("unsafe job_id: %r" % (job_id,))
    return job_id


# Every path below is pure computation: `jobs_dir()` no longer creates (CONTRACT §16.27),
# so `claim_path(id)` on a machine with no `~/.fabric` answers the question without
# provisioning the machine as a side effect. The three writers in this module —
# `claim()`, `record_child()`, `write_done()` — call `ensure_jobs_dir()` themselves.


def claim_path(job_id):
    return os.path.join(jobs_dir(), _safe_job_id(job_id) + ".claim")


def done_path(job_id):
    return os.path.join(jobs_dir(), _safe_job_id(job_id) + ".done")


def child_path(job_id):
    """The child-identity sidecar — see the ordering problem in the module docstring."""
    return os.path.join(jobs_dir(), _safe_job_id(job_id) + ".child")


def log_path(job_id):
    """Where `proc.spawn_to_file` must be pointed for this job (CONTRACT §2, §4.3)."""
    return os.path.join(jobs_dir(), _safe_job_id(job_id) + ".log")


def measure_file(path):
    """`(size, state)` for a file, keeping missing, unreadable and empty distinct.

    `state` is "measured" (size is an int, 0 included), "absent" (no such file; size None) or
    "unreadable" (any other OSError; size None). A 0 is only ever a measured zero: an absent
    log and an empty one used to both read 0 (katra 2026-09-28, log-bytes-conflates).
    """
    try:
        return os.path.getsize(path), "measured"
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None, "absent"
        return None, "unreadable"


def worktree_path(job_id):
    """The job's worktree directory — contains the job_id, per D-18."""
    return os.path.join(jobs_dir(), _safe_job_id(job_id))


def _acl_applies():
    """True where the claim, child and done records get the win32 owner-only ACL. A function, not
    an inline `os.name` test, so a POSIX test can drive the ACL-helper call paths with a fake."""
    return os.name == "nt"


def claim_problems(record):
    """Human-readable problems with a claim record; [] if it is complete.

    Advisory, not enforced by `claim()`: the claim must be creatable in the narrow window
    between "we decided to run this" and "we know the child's pid", and refusing to record
    an incomplete claim would mean running a job with no claim at all — strictly worse.
    """
    problems = []
    if not isinstance(record, dict):
        return ["claim record is not an object"]
    for field in CLAIM_FIELDS:
        if field not in record:
            problems.append("missing %s" % field)
    if not record.get("pid_start"):
        problems.append("pid_start is empty: record it here, or in the child sidecar via "
                        "record_child(), or this claim can never be verified alive")
    return problems


def claim(job_id, record):
    """Create `jobs/<job_id>.claim` exclusively. True if we won it, False if it existed.

    `O_CREAT|O_EXCL|O_WRONLY` — the exclusive create IS the at-most-once guarantee, and it
    is the kernel's, not ours. False means somebody already holds this job: the caller must
    start nothing, which is exactly what makes cursor replay and a duplicate daemon harmless
    (D-10). It is not an error and must not be logged as one.

    Any other OSError is raised. A full disk at claim time must never be mistaken for
    "already claimed", because that mistake is a job that is quietly never run and never
    recorded.

    Written 0600 with the payload fsynced before the fd closes: the claim's whole job is to
    still be there after the power fails.

    The `jobs/` directory is created HERE and not in `claim_path()` (CONTRACT §16.27): this
    is a genuine write, so it may provision; a reader asking where the claim would live may
    not. The `ensure_jobs_dir()` call must come before the `O_EXCL` open, or the very first
    claim on a fresh machine fails with ENOENT instead of winning. It comes *after* the path
    is computed, though, so an unsafe job_id is refused without creating anything.
    """
    path = claim_path(job_id)
    ensure_jobs_dir()
    body = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            return False
        raise
    if _acl_applies() and not _proc.restrict_windows_acl(path):
        os.close(fd)
        try:
            os.unlink(path)
        except OSError:
            pass
        raise OSError("could not protect Windows claim ACL" + _proc.acl_error_detail())
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    return True


class ChildRecordUnprotected(OSError):
    """`record_child` could not make the child record owner-only (the win32 ACL step failed).

    Its own type so the runner can tell "the job's files are not protected" (fail closed: kill
    the child's tree and fail the job) from any other OSError by type rather than by message.
    """


def record_child(job_id, pid, pid_start, extra=None):
    """Record the spawned child's `(pid, pid_start)`. True if recorded, False if it existed.

    Called by the claim's winner immediately after `proc.spawn_to_file` returns, when the
    claim record could not carry the identity because the child did not exist yet (see the
    module docstring). O_EXCL again, for the same reason and with the same meaning: a second
    child record for one job_id would mean a second attempt, so it is refused rather than
    merged. False here is a bug worth an alarm, not a benign duplicate.

    Creates `jobs/` for the same reason `claim()` does (CONTRACT §16.27) — in practice the
    claim already made it, but a writer that depends on another writer having run first is a
    latent ENOENT, and this one runs at the least forgiving moment there is: the child is
    already spawned.
    """
    path = child_path(job_id)
    ensure_jobs_dir()
    record = {"pid": pid, "pid_start": pid_start, "recorded_at": now()}
    if extra:
        record.update(extra)
    body = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            return False
        raise
    if _acl_applies() and not _proc.restrict_windows_acl(path):
        os.close(fd)
        try:
            os.unlink(path)
        except OSError:
            pass
        raise ChildRecordUnprotected("could not protect Windows child-record ACL"
                                     + _proc.acl_error_detail())
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    return True


def _read_json_line(path):
    """A dict from a one-line JSON file; {} for missing, empty, or malformed.

    Never raises. These files are read by reconciliation, which runs at daemon start when
    something has already gone wrong; a reader that dies on a truncated record takes the
    fabric's only view of its own state with it.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            body = f.read().strip()
    except OSError:
        return {}
    if not body:
        return {}
    try:
        obj = json.loads(body)
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def read_claim(job_id):
    """The claim record, or {} if there is no readable claim."""
    return _read_json_line(claim_path(job_id))


def read_done(job_id):
    """The terminal record, or {} if the job has not finished."""
    return _read_json_line(done_path(job_id))


def read_child(job_id):
    """The child-identity sidecar, or {} if the child was never recorded."""
    return _read_json_line(child_path(job_id))


def has_claim(job_id):
    return os.path.exists(claim_path(job_id))


def has_done(job_id):
    return os.path.exists(done_path(job_id))


def write_done(job_id, record):
    """Record the terminal outcome. **Call this before appending the result event.**

    Ordering is the point (CONTRACT §4.3): if the process dies between the two, the outcome
    is still on disk and reconciliation leaves the job alone. Do it the other way round and
    a crash leaves a bus event with no local record — and a claim with no done, which
    reconciliation would then re-decide, inventing a second outcome for a finished job.

    temp file + fsync + `os.replace`, so a done record is either the old content or the new
    one and never a half-written line, and so calling it twice is safe (the failure branch
    of reconciliation and a late-arriving wait status can race).

    Creates `jobs/` (CONTRACT §16.27). A refusal writes a done record with no claim before
    it (§16.23), so this is genuinely the first thing to touch `jobs/` on a machine whose
    first ever job is refused — `mkstemp` into a directory that does not exist would turn
    that refusal into a crash.
    """
    path = done_path(job_id)
    ensure_jobs_dir()
    parent = os.path.dirname(path) or "."
    record = dict(record or {})
    record.setdefault("job_id", job_id)
    record.setdefault("ended_at", now())
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".done-")
    try:
        if _acl_applies() and not _proc.restrict_windows_acl(tmp):
            raise OSError("could not protect temporary Windows done-record ACL"
                          + _proc.acl_error_detail())
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        if _acl_applies() and not _proc.restrict_windows_acl(path):
            raise OSError("could not protect Windows done-record ACL" + _proc.acl_error_detail())
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def claim_ids():
    """Every job_id with a claim record, sorted. Job ids sort chronologically (ids.py).

    Names that are not safe job ids are skipped rather than returned: reconciliation runs at
    daemon start, and one stray file a human dropped in `jobs/` must not be able to abort the
    pass that decides the fate of every real claim.
    """
    out = []
    try:
        names = os.listdir(jobs_dir())
    except OSError:
        return out
    for name in sorted(names):
        if not name.endswith(".claim"):
            continue
        job_id = name[:-len(".claim")]
        if _SAFE_ID.match(job_id) and ".." not in job_id:
            out.append(job_id)
    return out


def reconcile(alive_fn=None):
    """Decide, for every claim with no done record, whether it was adopted or failed.

    Returns `[{"job_id", "outcome": "adopted"|"unknown"|"failed", "evidence": {...}}]` and **writes
    nothing** — not a done record, not a bus event. The runner daemon owns emission
    (CONTRACT §4.3); this function is safe to call from a test, a CLI, or twice in a row.

    * alive and matching → **adopted**. The child was reparented to init by the restart and
      is no longer waitable, so the daemon follows it by polling `(pid, pid_start)` and
      reading the log `spawn_to_file` gave it, then emits exactly one result (D-10).
    * otherwise → **failed**, citing the recorded pid and pid_start as evidence, plus the
      start-time actually observed now. That last field is what distinguishes "the process
      is gone" from "that pid belongs to something else now", which is the difference
      between a crash and a pid reuse and the two want different human responses.

    A claim with a done record is skipped entirely: the outcome is already recorded, and
    re-deciding it would manufacture a second outcome for a finished job.
    """
    outcomes = []
    for job_id in claim_ids():
        outcome = reconcile_one(job_id, alive_fn=alive_fn)
        if outcome is not None:
            outcomes.append(outcome)
    return outcomes


def reconcile_one(job_id, alive_fn=None):
    """`reconcile()` for ONE claim: the adopted/failed outcome, or None if it has a done record.

    The same decision, the same evidence and the same no-writes rule as the startup pass. The
    runner also calls it for a claim it meets AFTER startup with nothing running for it (a
    replayed `job-queued`, or a cancel), so an orphaned claim is decided in place instead of
    waiting for the next daemon restart (fix/runner-orphan-after-spawn).
    """
    if has_done(job_id):
        return None
    record = read_claim(job_id)
    pid = record.get("pid")
    want_start = record.get("pid_start") or ""
    source = "claim"
    if not want_start:
        # The claim was created before the child existed (module docstring); the winner
        # recorded the identity in the sidecar. Falling back is what lets a claim-first
        # runner still be reconciled instead of always reading as unverifiable.
        child = read_child(job_id)
        if child.get("pid_start"):
            pid = child.get("pid")
            want_start = child.get("pid_start") or ""
            source = "child"
    evidence = {
        "pid": pid,
        "pid_start": want_start,
        "pid_source": source,
        "started_at": record.get("started_at"),
        "worktree": record.get("worktree"),
        "assignee": record.get("assignee"),
        "spec_sha256": record.get("spec_sha256"),
        "claim": claim_path(job_id),
        "log": log_path(job_id),
    }
    if source == "child":
        evidence["child"] = child_path(job_id)
    if alive_fn is not None:                     # an injected two-valued probe (tests)
        state = _proc.PID_ALIVE if alive_fn(pid, want_start) else _proc.PID_GONE
    elif not want_start:
        state = _proc.PID_GONE                   # nothing to verify against: the old answer
    else:
        state = _proc.alive_state(pid, want_start)
    if state == _proc.PID_ALIVE:
        evidence["reason"] = "pid and start-time still match the claim"
        return {"job_id": job_id, "outcome": "adopted", "evidence": evidence}
    if state == _proc.PID_UNKNOWN:
        # A TIMEOUT OR ERROR IS NOT A DEATH. The process could not be checked (on win32 a
        # PowerShell/WMI timeout, an access-denied pid): the job is kept and watched, never
        # failed on that, and decided when an answer is definitive.
        evidence["reason"] = ("pid %s could not be checked (no definitive answer): kept and "
                              "watched, not failed" % (pid,))
        return {"job_id": job_id, "outcome": "unknown", "evidence": evidence}
    evidence["observed_pid_start"] = _observed_start(pid)
    if not want_start:
        evidence["reason"] = "claim recorded no pid_start, so it can never be verified"
    elif evidence["observed_pid_start"]:
        evidence["reason"] = ("pid %s exists but started at a different time: it is a "
                             "different process (pid reuse)" % (pid,))
    else:
        evidence["reason"] = "pid %s is gone" % (pid,)
    return {"job_id": job_id, "outcome": "failed", "evidence": evidence}


def _observed_start(pid):
    """What the OS says about that pid right now, for the evidence field. Never raises."""
    try:
        return _proc.pid_start(pid)
    except Exception:  # pragma: no cover - evidence gathering must not break reconciliation
        return ""
