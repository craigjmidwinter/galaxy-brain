"""Job bodies — where a large COMMAND argv lives once it is moved off the bus.

DESIGN-job-queued-argv-cap-2026-11-27. A COMMAND job whose argv is over
`spec.ARGV_INLINE_MAX` rides `job-queued` as `command_ref` ({sha256, bytes, head}); the argv
itself is stored here, on the conductor, as `<state>/job-bodies/<sha256>.json`, BEFORE the line
is appended — so a crash between the two leaves an orphan body and no job, never a job without
a body. A runner on this machine reads the file; a remote runner fetches it over
`GET /api/job-bodies/<digest>`. Either way the runner verifies the sha and the byte count
(`spec.check_command_body`) on every read, local included (security review R3).

THE STORE IS HARDENED BECAUSE THE RUNNER EXECUTES WHAT IS IN IT (security review R4). The directory is
0700 and is refused — for writing, reading and pruning alike — when it is a symlink, owned by
someone else, or group/other-accessible. Files are written with O_CREAT|O_EXCL|O_NOFOLLOW at
0600, fsynced, renamed into place, and the directory is fsynced. An existing `<sha>.json` is
verified by content before it is reused; the name is never trusted. The sha check on the
runner would catch a swapped file anyway; these checks stop a same-box writer from planting one
in the first place and from steering a write through a symlink.

WHO MAY READ A BODY (security review R1). Only the ASSIGNEE of a job that is still LIVE — a job-queued
line carrying this sha, naming that peer's fingerprint, with no terminal event after it.
`assignee_may_read` answers that from the conductor's own bus, starting at the byte offset
recorded in a small `<sha>.<job_id>.ref` file written beside the body at dispatch, so the scan
covers what was appended since that job rather than the whole history. The ref file is only a
hint about WHERE to look: the authorization comes from the job-queued line on the bus itself.

RETENTION (design §7, N4). `prune` deletes a body once every job that referenced it has had a
terminal event for 7 days, or — for a body no job-queued line ever named (the crash orphan) —
once it is 7 days old. A body under a live job is never pruned. Pruning runs on the conductor's
runner daemon tick (`Runner.maybe_prune_job_bodies`), with the same directory checks.

NO BODY BYTES ARE EVER LOGGED (N1): every message here names a sha prefix and a length.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time

from . import bus, ensure_dir, state_home
from . import events
from .ids import is_job_id
from .spec import JOB_BODY_MAX_BYTES, SHA256_RE

DIRNAME = "job-bodies"
BODY_SUFFIX = ".json"
REF_SUFFIX = ".ref"

#: How long a body outlives its job's terminal event (design §7).
RETAIN_S = 7 * 86400

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_POSIX = os.name != "nt"
_REF_RE = re.compile(r"^([0-9a-f]{64})\.([0-9A-Za-z_-]+)\.ref$")
_TERMINAL = set(events.TERMINAL_JOB_STATES)


class BodyStoreError(Exception):
    """The store cannot be trusted (a symlink, a foreign owner, a loose mode) or written."""


class BodyMissing(BodyStoreError):
    """No body under that sha."""


class BodyOverCap(BodyStoreError):
    """A body file larger than the cap. Detected after reading at most cap+1 bytes."""


def _euid():
    """The effective uid, behind a seam so the foreign-owner refusal is testable."""
    return os.geteuid()


def bodies_dir():
    """`<state>/job-bodies` — computed, never created (CONTRACT §16.27)."""
    return os.path.join(state_home(), DIRNAME)


def body_path(digest):
    """The file for a sha. Raises ValueError for anything that is not 64 lowercase hex —
    the only shape ever turned into a filename, which is the path-traversal guard."""
    if not isinstance(digest, str) or not SHA256_RE.match(digest):
        raise ValueError("not a job-body sha256")
    return os.path.join(bodies_dir(), digest + BODY_SUFFIX)


def short(digest):
    """A sha prefix for messages (N1: messages carry a prefix and a length, never bytes)."""
    return str(digest or "")[:12]


def dir_problem(path=None):
    """Why the store directory cannot be used, or "" when it can. "missing" when absent."""
    path = path or bodies_dir()
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError as exc:
        return "unreadable (%s)" % type(exc).__name__
    if stat.S_ISLNK(st.st_mode):
        return "%s is a symlink" % path
    if not stat.S_ISDIR(st.st_mode):
        return "%s is not a directory" % path
    if _POSIX:
        if st.st_uid != _euid():
            return "%s is owned by uid %d, not this user" % (path, st.st_uid)
        if stat.S_IMODE(st.st_mode) & 0o077:
            return "%s has mode %o; it must be 0700" % (path, stat.S_IMODE(st.st_mode))
    return ""


def _checked_dir():
    problem = dir_problem()
    if problem == "missing":
        raise BodyMissing("no job-body store")
    if problem:
        raise BodyStoreError("refusing the job-body store: %s" % problem)
    return bodies_dir()


def ensure_store():
    """Create the store 0700 if absent, then refuse it unless it passes `dir_problem`."""
    path = bodies_dir()
    if dir_problem(path) == "missing":
        ensure_dir(state_home())
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        except OSError as exc:
            raise BodyStoreError("cannot create the job-body store: %s" % exc)
        if _POSIX:
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
        elif not _restrict_acl(path):
            raise BodyStoreError("could not protect the job-body store's Windows ACL")
    problem = dir_problem(path)
    if problem:
        raise BodyStoreError("refusing the job-body store: %s" % problem)
    return path


def _restrict_acl(path):
    try:
        from . import proc
        return proc.restrict_windows_acl(path)
    except Exception:                                  # noqa: BLE001
        return False


def _fsync_dir(path):
    if not _POSIX:
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_private(path, data):
    """O_CREAT|O_EXCL|O_NOFOLLOW tmp at 0600, fsync, rename over `path`, fsync the directory."""
    parent = os.path.dirname(path)
    tmp = os.path.join(parent, ".tmp-%s-%d-%s" % (os.path.basename(path)[:12], os.getpid(),
                                                  os.urandom(4).hex()))
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW | _O_BINARY
    try:
        fd = os.open(tmp, flags, 0o600)
    except OSError as exc:
        raise BodyStoreError("cannot create a temporary job-body file: %s" % type(exc).__name__)
    try:
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        if not _POSIX and not _restrict_acl(tmp):
            raise BodyStoreError("could not protect a job-body file's Windows ACL")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(parent)


def _read_nofollow(path, max_bytes):
    """At most `max_bytes` of a regular, private, own-user file. Never follows a symlink."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise BodyMissing("no such job body")
    if stat.S_ISLNK(st.st_mode):
        raise BodyStoreError("refusing a symlinked job body")
    try:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_BINARY)
    except FileNotFoundError:
        raise BodyMissing("no such job body")
    except OSError as exc:
        raise BodyStoreError("cannot open a job body: %s" % type(exc).__name__)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise BodyStoreError("a job body is not a regular file")
        if _POSIX and (st.st_uid != _euid() or stat.S_IMODE(st.st_mode) & 0o077):
            raise BodyStoreError("refusing a job body that is foreign-owned or not 0600")
        chunks = []
        remaining = max_bytes + 1
        while remaining > 0:
            block = os.read(fd, min(65536, remaining))
            if not block:
                break
            chunks.append(block)
            remaining -= len(block)
    finally:
        os.close(fd)
    return b"".join(chunks)


def read_body(digest, max_bytes=JOB_BODY_MAX_BYTES):
    """The stored bytes for a sha. Reads at most `max_bytes + 1` and refuses past the cap.

    This proves nothing about the CONTENT — `spec.check_command_body` does, on every read
    (security review R3). Raises ValueError (not a sha), BodyMissing, BodyOverCap or BodyStoreError.
    """
    path = body_path(digest)
    _checked_dir()
    raw = _read_nofollow(path, max_bytes)
    if len(raw) > max_bytes:
        raise BodyOverCap("job body %s is over the %d-byte cap" % (short(digest), max_bytes))
    return raw


def write_body(raw):
    """Store `raw` under its sha256 and return the sha. Reuses a file only if its bytes match."""
    raw = bytes(raw)
    if len(raw) > JOB_BODY_MAX_BYTES:
        raise BodyOverCap("a %d-byte job body is over the %d-byte cap"
                          % (len(raw), JOB_BODY_MAX_BYTES))
    digest = hashlib.sha256(raw).hexdigest()
    path = body_path(digest)
    ensure_store()
    if os.path.lexists(path):
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            raise BodyStoreError("refusing a symlink planted at job body %s" % short(digest))
        try:
            existing = _read_nofollow(path, JOB_BODY_MAX_BYTES)
        except BodyStoreError:
            existing = None
        if existing is not None and hashlib.sha256(existing).hexdigest() == digest:
            return digest
        # Wrong bytes under this name: replace them atomically rather than trust the name.
    _write_private(path, raw)
    return digest


def ref_path(digest, job_id):
    body_path(digest)                                   # the sha guard
    if not isinstance(job_id, str) or not is_job_id(job_id):
        raise ValueError("not a job id")
    return os.path.join(bodies_dir(), "%s.%s%s" % (digest, job_id, REF_SUFFIX))


def write_ref(digest, job_id, assignee_fingerprint, offset):
    """Record that `job_id` (assigned to that fingerprint) uses this body, and the bus offset
    its job-queued line will start at. A HINT for `assignee_may_read` and `prune`, never a grant."""
    path = ref_path(digest, job_id)
    ensure_store()
    record = {"sha256": digest, "job_id": job_id,
              "assignee": str(assignee_fingerprint or ""), "offset": int(max(0, offset))}
    _write_private(path, (json.dumps(record, sort_keys=True) + "\n").encode("utf-8"))
    return path


def refs_for(digest):
    """Every well-formed ref for a sha. Malformed or mismatched ref files are skipped."""
    out = []
    try:
        directory = _checked_dir()
        names = sorted(os.listdir(directory))
    except (BodyStoreError, OSError):
        return out
    for name in names:
        m = _REF_RE.match(name)
        if not m or m.group(1) != digest or not is_job_id(m.group(2)):
            continue
        try:
            raw = _read_nofollow(os.path.join(directory, name), 4096)
            record = json.loads(raw.decode("utf-8"))
        except (BodyStoreError, OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("sha256") != digest \
                or record.get("job_id") != m.group(2):
            continue
        offset = record.get("offset")
        if isinstance(offset, bool) or not isinstance(offset, int):
            continue
        out.append({"sha256": digest, "job_id": m.group(2),
                    "assignee": str(record.get("assignee") or ""), "offset": offset})
    return out


def scan_jobs(job_ids, start, path=None):
    """`{job_id: {"queued": job payload|None, "terminal_ts": int|None}}` from the bus.

    Reads forward from byte `start` (the earliest ref offset) line by line, parsing only the
    lines that mention one of the ids. The bus is append-only, so a job's lines are all at or
    after the offset recorded just before its job-queued append.
    """
    wanted = dict((jid, {"queued": None, "terminal_ts": None}) for jid in job_ids)
    if not wanted:
        return wanted
    needles = [jid.encode("utf-8") for jid in wanted]
    path = path or bus.bus_path()
    try:
        size = os.path.getsize(path)
        f = open(path, "rb")
    except OSError:
        return wanted
    with f:
        if 0 <= start <= size:
            f.seek(start)
        for line in f:
            if not any(n in line for n in needles):
                continue
            try:
                ev = json.loads(line.decode("utf-8"))
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            job = ev.get("job")
            if not isinstance(job, dict):
                continue
            jid = job.get("job_id")
            if jid not in wanted:
                continue
            state = ev.get("state")
            slot = wanted[jid]
            if state == "job-queued" and slot["queued"] is None and not ev.get("origin"):
                slot["queued"] = job
            elif state in _TERMINAL and events.is_terminal_job_event(ev):   # not a forgery notice (N5)
                ts = ev.get("ts")
                ts = ts if isinstance(ts, int) and not isinstance(ts, bool) else 0
                if slot["terminal_ts"] is None or ts < slot["terminal_ts"]:
                    slot["terminal_ts"] = ts
    return wanted


def _queued_names(job, digest):
    """The assignee fingerprint of a job-queued payload that carries `digest`, else ""."""
    if not isinstance(job, dict):
        return ""
    ref = job.get("command_ref")
    if not isinstance(ref, dict) or ref.get("sha256") != digest:
        return ""
    assignee = job.get("assignee")
    return str(assignee.get("fingerprint") or "") if isinstance(assignee, dict) else ""


def assignee_may_read(digest, fingerprint, path=None):
    """True only when `fingerprint` is the assignee of a LIVE job carrying `digest` (security review R1)."""
    if not fingerprint or not isinstance(digest, str) or not SHA256_RE.match(digest):
        return False
    refs = [r for r in refs_for(digest) if r["assignee"] == fingerprint]
    if not refs:
        return False
    found = scan_jobs([r["job_id"] for r in refs], min(r["offset"] for r in refs), path)
    for slot in found.values():
        if slot["terminal_ts"] is None and _queued_names(slot["queued"], digest) == fingerprint:
            return True
    return False


def prune(now=None, retain_s=RETAIN_S, path=None):
    """Delete bodies (and their refs) whose jobs all ended `retain_s` ago. Returns the shas.

    Refuses an untrusted store outright (N4), never follows a symlink, and never deletes a body
    any job still holds: a job with a job-queued line and no terminal event keeps its body
    however old it is. A body no job-queued line ever named is an orphan and goes once it is
    `retain_s` old.
    """
    now = time.time() if now is None else now
    problem = dir_problem()
    if problem:
        return []
    directory = bodies_dir()
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    candidates = []
    for name in names:
        if not name.endswith(BODY_SUFFIX):
            continue
        digest = name[:-len(BODY_SUFFIX)]
        if not SHA256_RE.match(digest):
            continue
        try:
            st = os.lstat(os.path.join(directory, name))
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue                                    # a symlink is never followed or removed
        if now - st.st_mtime < retain_s:
            continue
        candidates.append(digest)
    if not candidates:
        return []
    refs = dict((d, refs_for(d)) for d in candidates)
    every = [r for rs in refs.values() for r in rs]
    found = scan_jobs([r["job_id"] for r in every],
                      min([r["offset"] for r in every] or [0]), path) if every else {}
    removed = []
    for digest in candidates:
        keep = False
        for ref in refs[digest]:
            slot = found.get(ref["job_id"]) or {}
            if slot.get("queued") is not None:
                ended = slot.get("terminal_ts")
                if ended is None or now - ended < retain_s:
                    keep = True
                    break
        if keep:
            continue
        for ref in refs[digest]:
            try:
                os.unlink(ref_path(digest, ref["job_id"]))
            except OSError:
                pass
        try:
            os.unlink(os.path.join(directory, digest + BODY_SUFFIX))
            removed.append(digest)
        except OSError:
            pass
    return sorted(removed)
