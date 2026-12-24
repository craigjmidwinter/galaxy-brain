"""The bus: append-only JSONL, byte-offset cursors, one writer per machine (itself).

Read federation (PLAN D-12) rests on three properties of this file and nothing else:
every machine appends only to its OWN bus; a reader's position is a byte offset into that
file; and the file outlives every daemon. There is no broker, no shared-write file, and no
second notion of position to drift out of sync.

The semantics of `read_from` are copied deliberately from `cockpitd`'s function of the same
name (read 2026-08-17), including its truncation and half-written-line rules, so that a
fabric reader and a cockpit reader of the same file cannot disagree about where they are.
One difference is called out at `read_from`: silently resetting to 0 on shrink is right for
a local UI reader and WRONG for a mirror, so federation must detect the shrink instead.
"""
from __future__ import annotations

import binascii
import contextlib
import json
import math
import os
import tempfile
import threading
import time

try:
    import fcntl  # POSIX advisory locks
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:
    import msvcrt  # Windows byte-range locks
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

from . import DEFAULT_STATE, state_home
from . import events

#: The largest single event written as one record. A bus event is normally well under 1 KB; a
#: record this large is a bug or an attack, never legitimate traffic. An oversize record is
#: REJECTED — replaced with a bounded `bus-record-oversize` notice — rather than written, because
#: (a) it would blow a bounded reader's per-chunk budget and (b) a record too large for one atomic
#: write is exactly what a concurrent non-locking writer (the cockpit's own hooks) can tear.
MAX_RECORD_BYTES = 256 * 1024

#: A bounded read asks for at least this many bytes, so a well-formed bus (every record
#: <= MAX_RECORD_BYTES) always yields at least one complete line and a reader can never stall on a
#: window that holds no newline. A smaller `max_bytes` is clamped up to this floor.
MIN_READ_BYTES = MAX_RECORD_BYTES

#: How long an append (or a committed-size snapshot) waits for the bus lock before giving up. A
#: lock we cannot get in time turns into a False return, never a crash — a failed append is a
#: reason to skip whatever it would have triggered, never to take the daemon down.
_LOCK_TIMEOUT_S = 10.0

#: `flock`/`msvcrt.locking` are per-open-file-description, so two THREADS in one process that
#: share nothing still need an in-process gate. This is it; the OS lock is layered on top for
#: cross-PROCESS exclusion among Galaxy Brain's own writers.
_process_lock = threading.Lock()


class BusLockTimeout(Exception):
    """The bus lock could not be acquired within the timeout. Callers turn this into a soft
    failure (append returns False), never a crash."""


def _lock_file_path(bus):
    """A DEDICATED lock file beside the bus — never the bus file itself, so the advisory lock
    outlives every open/close of the bus and a reader taking a shared lock never truncates it."""
    return bus + ".lock"


def _os_lock(fd, exclusive, timeout):
    """Take the OS advisory lock, BOUNDED — a stuck holder must not hang the daemon forever.
    Non-blocking acquire in a `time.monotonic()` retry loop; `BusLockTimeout` at the deadline."""
    deadline = time.monotonic() + timeout
    if fcntl is not None:
        flag = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
        while True:
            try:
                fcntl.flock(fd, flag)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise BusLockTimeout("bus OS lock not acquired in %.1fs" % timeout)
                time.sleep(0.005)
    elif msvcrt is not None:
        # msvcrt has no shared mode; a brief exclusive lock is correct for our short critical
        # sections (append, or snapshot-the-committed-size) and Windows is first-class here.
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise BusLockTimeout("bus OS lock not acquired in %.1fs" % timeout)
                time.sleep(0.005)


def _os_unlock(fd):
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    elif msvcrt is not None:
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextlib.contextmanager
def bus_lock(exclusive=True, timeout=_LOCK_TIMEOUT_S, bus=None):
    """Hold the bus lock across a critical section — an append, or a reader snapshotting the
    committed EOF. Process-local `threading.Lock` first, then an OS advisory lock on `<bus>.lock`.

    Bounded by `timeout`: raises `BusLockTimeout` if the in-process lock cannot be taken in time.
    Degrades to the threading lock alone where neither `fcntl` nor `msvcrt` exists. **The guarantee
    binds only writers that call through here** — the cockpit's own hooks live in another repo and
    append directly, so until they are pointed at this path the exclusion is partial (documented).
    """
    if bus is None:
        bus = bus_path()
    if not _process_lock.acquire(timeout=timeout):
        raise BusLockTimeout("bus lock (in-process) not acquired in %.1fs" % timeout)
    fd = None
    try:
        try:
            parent = os.path.dirname(bus)
            if parent:
                os.makedirs(parent, exist_ok=True)
            fd = os.open(_lock_file_path(bus), os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            fd = None  # no lock file possible; the threading lock still serializes this process
        if fd is not None:
            _os_lock(fd, exclusive, timeout)
        yield
    finally:
        if fd is not None:
            _os_unlock(fd)
            try:
                os.close(fd)
            except OSError:
                pass
        _process_lock.release()


def bus_path():
    """Where this machine's bus lives.

    Resolution order, and the reason for it: an explicit override first; then the cockpit's
    own bus when this machine has a cockpit, because README's plan is a job queue on **the
    existing bus** and landing job events there means the cockpit renders them with zero new
    plumbing; then this package's own file, which is what a bare runner like host-a uses
    and what read federation then mirrors from.

    `GB_BUS` takes precedence over `FABRIC_BUS`; the latter is accepted as a fallback.

    FIXED FOR A PROCESS'S LIFE (Windows rows 10/15; brainstem's design, 2026-11-29). Whether the
    cockpit directory exists is read ONCE per environment, at the first call, and remembered,
    keyed by (GB_BUS, FABRIC_BUS, GB_STATE, FABRIC_STATE, CC_COCKPIT_STATE, HOME, USERPROFILE). A daemon
    started before ~/.cockpit existed used to move to the cockpit's bus mid-life, the moment
    anything created that directory, and /api/bus offsets and the bus's identity are per file.
    The order above is unchanged. A changed environment is a new key, so tests and tools that
    set GB_BUS or GB_STATE per call still get what they set. A RESTART after ~/.cockpit appears
    picks the cockpit's bus; preflight's bus-split check names the file left behind.
    """
    key = tuple(os.environ.get(k) for k in _BUS_PATH_KEY)
    hit = _BUS_PATH_MEMO.get(key)
    if hit is not None:
        return hit
    path = _resolve_bus_path()
    _BUS_PATH_MEMO[key] = path
    return path


#: The environment bus_path() is a function of; see its docstring.
_BUS_PATH_KEY = ("GB_BUS", "FABRIC_BUS", "GB_STATE", "FABRIC_STATE", "CC_COCKPIT_STATE", "HOME",
                 "USERPROFILE")             # Windows' expanduser reads USERPROFILE, not HOME
_BUS_PATH_MEMO = {}


def _resolve_bus_path():
    """bus_path()'s resolution, read fresh from the environment and the filesystem."""
    explicit = os.environ.get("GB_BUS") or os.environ.get("FABRIC_BUS")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    # A CUSTOM state dir isolates the bus with it. The ~/.cockpit convenience fallback below is
    # for the DEFAULT state dir only: the conductor sets FABRIC_STATE=~/.fabric (the default) and
    # legitimately wants the cockpit's shared bus. But when GB_STATE/FABRIC_STATE points somewhere
    # ELSE — a test sandbox, a scratch install — that is an explicit isolation choice, and falling
    # back to the maintainer's live ~/.cockpit here is the footgun that wrote 9 phantom runner
    # events into it (measured 2026-08-21, an ergonomics-pass test that set GB_STATE but not
    # GB_BUS). So a non-default state dir keeps its bus inside itself, cockpit skipped.
    home = state_home()
    if os.path.realpath(home) != os.path.realpath(os.path.expanduser(DEFAULT_STATE)):
        return os.path.join(home, "events.jsonl")
    cockpit_state = os.environ.get("CC_COCKPIT_STATE")
    candidates = []
    if cockpit_state:
        candidates.append(os.path.expanduser(cockpit_state))
    candidates.append(os.path.expanduser("~/.cockpit"))
    for d in candidates:
        if os.path.isdir(d):
            return os.path.join(os.path.abspath(d), "events.jsonl")
    return os.path.join(home, "events.jsonl")


def size():
    try:
        return os.path.getsize(bus_path())
    except OSError:
        return 0


# ----- capacity ---------------------------------------------------------------
#
# THE POLICY EXISTS BECAUSE ROTATION IS FORBIDDEN. The bus is append-only and nothing here
# truncates, rotates or compacts it — that is a design rule, not an unimplemented feature, and
# it means the file grows forever. A growth model with no threshold and no action is just an
# observation, so this names both.
#
# The numbers are anchored to something measured rather than chosen for roundness: the
# maintainer's own production bus grows ~1.19 MB/day for a single operator (~434 MB/year,
# recorded in READINESS-REPORT.md gap #4).
#
#   WARN at 1 GiB   — roughly 2.4 years at the measured rate, so an operator on the normal
#                     growth curve should never see it, and one who does still has years of
#                     headroom before the hard line. A warning nobody has time to act on is
#                     a warning nobody acts on.
#   HARD at 4 GiB   — a real boundary rather than a scaled guess: it is the FAT32 per-file
#                     limit and the point where 32-bit offset assumptions in ordinary tools
#                     start being wrong. Reaching it at the measured rate would take ~9 years,
#                     so arriving here means growth is NOT the measured shape and a human
#                     needs to look at why, not just archive and move on.
#
# LOCAL FILESYSTEM ONLY. Both thresholds assume the bus is on a local disk. The lock is
# `flock`/`msvcrt` on a sidecar, and neither is reliable over NFS or SMB — a bus on a network
# share has no working mutual exclusion, so its real capacity limit is "do not", regardless of
# these numbers.
#
# SINGLE OPERATOR is the scope. The measured rate is one person's fleet. These thresholds say
# nothing about a multi-tenant deployment, which this project does not claim to support.
BUS_WARN_BYTES = 1024 * 1024 * 1024
BUS_HARD_BYTES = 4 * 1024 * 1024 * 1024

CAPACITY_OK = "ok"
CAPACITY_WARN = "warn"
CAPACITY_HARD = "hard"


def capacity_status(nbytes=None):
    """`(status, message)` for a bus of `nbytes` — pure, so a caller can ask about any number.

    Separated from any reporting surface on purpose: `preflight` renders it, the docs quote
    the same thresholds, and a test can walk the boundaries without a filesystem.
    """
    if nbytes is None:
        nbytes = size()
    try:
        nbytes = int(nbytes)
    except (TypeError, ValueError):
        nbytes = 0
    if nbytes >= BUS_HARD_BYTES:
        return CAPACITY_HARD, (
            "%s — at or past the %s hard line. Rotation is forbidden by design, so the action "
            "is the SEALED ARCHIVE procedure in docs/TASKS.md: stop the writers, move the bus "
            "aside under its generation, start a fresh one. The generation is what makes that "
            "archive visible to every mirror instead of silent."
            % (human_bytes(nbytes), human_bytes(BUS_HARD_BYTES)))
    if nbytes >= BUS_WARN_BYTES:
        return CAPACITY_WARN, (
            "%s — past the %s warning line, hard line at %s. Plan a sealed archive "
            "(docs/TASKS.md); there is no rotation and nothing will do it for you."
            % (human_bytes(nbytes), human_bytes(BUS_WARN_BYTES),
               human_bytes(BUS_HARD_BYTES)))
    return CAPACITY_OK, "%s (warn at %s, hard at %s)" % (
        human_bytes(nbytes), human_bytes(BUS_WARN_BYTES), human_bytes(BUS_HARD_BYTES))


def human_bytes(nbytes):
    """Bytes as a short human string. Binary units, because the thresholds are binary.

    FLOORED to one decimal, never rounded. Rounding let a size just BELOW a threshold render
    as the threshold — 1 GiB minus one byte printed as "1024.0 MiB", and the hard line minus
    one byte printed as "4.0 GiB ... hard line at 4.0 GiB", which reads as "you are over"
    when you are not. A capacity report whose own numbers look self-contradictory is worse
    than no report.
    """
    try:
        nbytes = float(nbytes)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(nbytes) < 1024.0 or unit == "GiB":
            if unit == "B":
                return "%d B" % int(nbytes)
            return "%.1f %s" % (math.floor(nbytes * 10.0) / 10.0, unit)
        nbytes /= 1024.0
    return "%.1f GiB" % nbytes


def _oversize_notice(ev, nbytes):
    """A small, bounded event replacing one too large to write. Keeps ts/session/source so the
    fold still attributes it; drops the oversize payload, which is the whole point."""
    notice = {}
    orig = None
    if isinstance(ev, dict):
        for k in ("ts", "session", "window", "source"):
            v = ev.get(k)
            if isinstance(v, (str, int, float)):
                notice[k] = v
        orig = ev.get("state")
    notice["state"] = "bus-record-oversize"
    notice["msg"] = ("an event of %d bytes exceeded MAX_RECORD_BYTES=%d and was dropped; only "
                     "this notice was written (original state: %s)"
                     % (nbytes, MAX_RECORD_BYTES, orig if isinstance(orig, str) else "unknown"))
    return notice


def _write_all(fd, data):
    """`os.write` may write fewer bytes than asked; loop until every byte is out. Safe against
    other Galaxy Brain writers because the caller holds the exclusive bus lock across the loop."""
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def append(ev, stamp=True):
    """Append one event durably. Returns True on success, False on any failure — never raises.

    SCHEMA MARKER. Every line this machine writes gets top-level `"schema": 1`
    (`events.stamp`, STABILITY.md "Event schema"). `stamp=False` is for ONE caller, the
    federation mirror: a mirrored line is another machine's line copied verbatim, and stamping
    it would claim a schema its writer never stated (a reader takes the missing key as 1).

    DURABILITY (readiness gaps #3/#4, a maintainer's ruling 2026-08-21). The record is encoded to
    UTF-8 bytes, bounded by `MAX_RECORD_BYTES` (an oversize record is replaced with a small
    `bus-record-oversize` notice, never written torn), then written under the EXCLUSIVE bus lock to
    a binary `O_APPEND` descriptor with an `os.write` loop and an `os.fsync` **before the lock is
    released** — so any bytes a reader can see are already on disk. POSIX `O_APPEND` makes each
    `write()` atomic but not a multi-`write()` record, and Windows `_O_APPEND` is seek-then-write
    with no append atomicity at all (CPython #86772); the lock is what makes the loop safe against
    Galaxy Brain's own concurrent writers. It does NOT bind the cockpit's hooks — another repo,
    appending directly — which is the documented residual until they are pointed at this path.

    A full disk, a lock timeout, or an unencodable event is a reason to skip whatever the event
    would have triggered, never to crash: the caller checks the return value and carries on.
    """
    if stamp:
        ev = events.stamp(ev)   # the schema marker rides every line we write
    try:
        data = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
    except (TypeError, ValueError):
        return False
    if len(data) > MAX_RECORD_BYTES:
        try:
            # the notice is OURS, never the mirrored writer's, so it is always stamped
            data = (json.dumps(events.stamp(_oversize_notice(ev, len(data))), ensure_ascii=False)
                    + "\n").encode("utf-8")
        except (TypeError, ValueError):
            return False
    path = bus_path()
    try:
        with bus_lock(exclusive=True, bus=path):
            # Checked INSIDE the lock and BEFORE the O_CREAT that would make it true:
            # this is the only moment a writer can tell "I am creating this bus" from
            # "I am appending to it", and that distinction is the whole value of a
            # generation. One `exists` against an `fsync` is noise.
            if not os.path.exists(path):
                _mint_generation(path)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                _write_all(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
        return True
    except (OSError, BusLockTimeout):
        return False


#: The bus's GENERATION: an identity for *this* bus file, minted when the file is created and
#: unchanged for its life. It lives in a SIDECAR rather than as a line in the bus, because
#: every offset in `federation` is a byte count into the bus and a header line would move byte
#: 0 for every consumer that already holds a cursor.
#:
#: WHY IT EXISTS. `federation.mirror_once` detects a rotated origin two ways: the far end
#: states an offset below the one we asked for, or the origin is smaller than when we last
#: looked. Both are size arguments, and both miss the same case — a bus DELETED, RECREATED and
#: REGROWN PAST ITS OLD SIZE between two polls. Nothing shrank, so nothing trips; the new lines
#: then collide with `origin_offset <= last` and are skipped as duplicates, and the origin's
#: entire future vanishes in silence. That is the exact loss CONTRACT §16.3 exists to prevent,
#: reached through a timing window instead of a shrink.
#:
#: A generation separates the two cases a size check conflates: a DIFFERENT generation means
#: the file was recreated (whatever the sizes say), and a SAME generation with a smaller file
#: means an integrity problem with the file we have been reading all along.
GENERATION_BYTES = 16


def generation_path(bus=None):
    """`<bus>.generation` — computed, never created (CONTRACT §16.27)."""
    if bus is None:
        bus = bus_path()
    return bus + ".generation"


def _mint_generation(bus):
    """Write a fresh generation for `bus`. Caller MUST hold the exclusive bus lock.

    temp-file-plus-rename and 0600, for `write_cursor`'s reasons: a half-written generation
    read by a peer would be a *different* generation, which reads as a rotation that never
    happened — a false alarm that stops a healthy mirror is as bad as a missed real one.
    """
    path = generation_path(bus)
    value = binascii.hexlify(os.urandom(GENERATION_BYTES)).decode("ascii")
    parent = os.path.dirname(os.path.abspath(path)) or "."
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError:
        pass
    try:
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".generation-")
    except OSError:
        # Same posture as `append`: a generation we could not persist is a reason to carry on
        # without one, never to lose the event that was being written.
        return ""
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return value
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return ""


def read_generation(bus=None, mint_if_absent=True):
    """This bus's generation, or `""` if there is none and none could be minted.

    `mint_if_absent` covers the upgrade case: a bus predating this field has no sidecar, and
    the first reader to notice mints one under the lock. That generation is NOT a claim the
    file was just created — it is the point from which recreation becomes detectable, which is
    all it can honestly be for a file whose history predates the field.
    """
    if bus is None:
        bus = bus_path()
    path = generation_path(bus)
    existing = _read_generation_file(path)
    if existing or not mint_if_absent:
        return existing
    try:
        with bus_lock(exclusive=True, bus=bus):
            # Re-read inside the lock: another process may have minted while we waited, and
            # two different generations for one file is worse than no generation at all.
            return _read_generation_file(path) or _mint_generation(bus)
    except (OSError, BusLockTimeout):
        return ""


def _read_generation_file(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def committed_size(bus=None):
    """The bus size counting only durably-committed bytes — snapshotted under the bus lock, so it
    never includes a write another Galaxy Brain process issued but has not yet fsync'd. Reads use
    this as their EOF. A lock timeout falls back to a plain `getsize`: a read is never fatal, and
    the uncovered window is only the microseconds between a peer's `write` and its `fsync`."""
    if bus is None:
        bus = bus_path()
    try:
        with bus_lock(exclusive=False, timeout=1.0, bus=bus):
            return os.path.getsize(bus)
    except (OSError, BusLockTimeout):
        try:
            return os.path.getsize(bus)
        except OSError:
            return 0


def read_from(offset, max_bytes=None):
    """(text, new_offset) for everything past `offset`, up to the committed EOF.

    A half-written trailing line is left for the next call rather than consumed in pieces —
    the writer is another process appending as we read. An offset past EOF resets to 0 and
    replays, which is correct for a UI reader recovering from a rotated file.

    `max_bytes` bounds the chunk (see `read_bytes_from`); `None` reads to the committed EOF. This
    delegates to `read_bytes_from` and decodes, so the two can never disagree about `new_offset` —
    the offset is counted in RAW bytes there, because decoding with `errors="replace"` turns one
    non-UTF-8 byte into U+FFFD (three bytes) and length-over-the-decoded-copy would drift the
    cursor for the life of the file. JSONL from `json.dumps` is always valid UTF-8, so that is
    latent rather than live, but a cursor that can silently desync on one corrupt byte is not a
    cursor.

    A MIRROR MUST NOT USE the offset-past-EOF reset blindly. Replaying a rotated source re-presents
    byte offsets that were already mirrored under different content, so federation records the
    origin's size (and, going forward, its generation) alongside its cursor and treats a shrink as
    `federation-reset` rather than guessing (PROPOSALS §3.2). This function keeps the permissive
    behaviour because local readers need it; the strictness belongs to the caller that needs it.
    """
    raw, new_offset = read_bytes_from(offset, max_bytes)
    return raw.decode("utf-8", "replace"), new_offset


def read_bytes_from(offset, max_bytes=None):
    """(raw_bytes, new_offset) — everything past `offset` up to the committed EOF, never decoded.

    This exists because anything that REPLICATES the bus must move raw bytes; `read_from` decodes
    for a caller's convenience and that is lossy for a mirror. Reads only to `committed_size()`
    (fsync'd bytes, snapshotted under the bus lock) so a reader never records a cursor for bytes a
    peer wrote but has not yet made durable.

    `max_bytes` (BOUNDED READS — readiness gap #4): read at most this many bytes past `offset`,
    still trimmed to the last complete line. A value below `MIN_READ_BYTES` is clamped up to it so
    a well-formed bus (every record <= `MAX_RECORD_BYTES`) always yields at least one whole line
    and a caller looping cannot stall on a newline-free window. `None` reads to the committed EOF
    (the historical behaviour). Detect "more remains" with `new_offset < committed_size()`.
    """
    bus = bus_path()
    total = committed_size(bus)
    if offset > total:
        offset = 0
    want = None if max_bytes is None else max(int(max_bytes), MIN_READ_BYTES)
    try:
        with open(bus, "rb") as f:
            f.seek(offset)
            raw = f.read() if want is None else f.read(want)
    except OSError:
        return b"", offset
    # Never surface bytes past the committed EOF, even if the file grew after the snapshot.
    keep = total - offset
    raw = raw[:keep] if keep > 0 else b""
    cut = raw.rfind(b"\n")
    raw = raw[:cut + 1] if cut >= 0 else b""
    return raw, offset + len(raw)


def parse(line):
    """A dict for a well-formed event line, else None.

    Never a crash: a malformed line is the writer's problem, and a reader that dies on one
    bad byte takes the whole fabric's visibility with it.
    """
    try:
        obj = json.loads(line)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def split_lines(text, keepends=False):
    """Bus text as lines, split on "\\n" and NOTHING ELSE (brainstem's `_stem.split_bus`, the same rule).

    `str.splitlines()` also breaks on U+2028, U+2029, U+0085, \\x0b, \\x0c and \\x1c-\\x1e, and the bus is written with
    ensure_ascii=False, so any of those can sit raw inside a JSON string: one event became two unparseable halves and was
    dropped without a word. Same shape as splitlines() otherwise: no final empty element, and `keepends` keeps each "\\n"."""
    parts = text.split("\n")
    tail = parts.pop()
    if keepends:
        parts = [p + "\n" for p in parts]
    if tail:
        parts.append(tail)
    return parts


def iter_events(text):
    """Yield (raw_line, event_dict_or_None) for each non-blank line of a read_from() chunk."""
    for raw in split_lines(text):
        if raw.strip():
            yield raw, parse(raw)


# ----- cursors ---------------------------------------------------------------
#
# Every cursor file here belongs to the fabric. THE FABRIC NEVER WRITES
# ~/.cockpit/events.cursor: that is the conductor's own file, and cockpitd deliberately never
# writes it either. Sharing a cursor between two consumers is how one of them silently stops
# seeing events.
#
# The record is JSON so federation can store the origin's size in the SAME atomic write as
# the offset (PROPOSALS §3.2 needs them to move together, or a crash between two writes
# invents a shrink that never happened). A bare integer is still accepted on read, because a
# hand-edited cursor is a thing a human does at 3am.


def read_cursor(path):
    """(offset, extra_dict). Missing, empty, or unparseable reads as (0, {})."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            body = f.read().strip()
    except OSError:
        return 0, {}
    if not body:
        return 0, {}
    try:
        obj = json.loads(body)
    except ValueError:
        try:
            return max(0, int(body)), {}
        except ValueError:
            return 0, {}
    if isinstance(obj, dict):
        extra = dict(obj)
        offset = extra.pop("offset", 0)
        try:
            return max(0, int(offset)), extra
        except (TypeError, ValueError):
            return 0, extra
    try:
        return max(0, int(obj)), {}
    except (TypeError, ValueError):
        return 0, {}


def write_cursor(path, offset, extra=None):
    """Atomically record a position. temp file + rename, never a truncating rewrite.

    A crash mid-write must leave the OLD cursor intact, because re-reading events is free
    (readers dedupe) and skipping them is not.
    """
    record = {"offset": int(offset)}
    if extra:
        record.update(extra)
    parent = os.path.dirname(os.path.abspath(path)) or "."
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".cursor-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
