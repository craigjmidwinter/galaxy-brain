"""The deploy-key ledger: one `key-*` bus line per transition, folded back into records.

    requested -> added -> in-use -> revoke-pending -> revoked | revoke-failed

The ledger is written on the conductor only. Lines carry ids, names, fingerprints and titles,
never key text. A line carrying `origin` was mirrored from a peer and is ignored: a peer cannot
write this ledger.

REPLAY. Every line carries `seq`: 0 for `key-requested`, then one more for each transition. The
fold applies a line only when it is the next step for its key: the transition from the current
state is allowed AND `seq` is the current record's `seq + 1` (`requested`: the key is unknown).
Anything else is ignored, so a line that appears twice, or an old line appended again after later
ones, changes nothing. The from-state alone would not do: revoke-pending and revoke-failed form a
cycle, so an old line of either can look like a legal next step.

WRITERS. Two writers that fold the same state would produce the same `seq`, and the fold would
drop the second line after its caller had been told it succeeded. So `request` and `transition`
hold `<bus>.keys.lock` across read, validate and append. It is not the bus lock: bus.append takes
that one itself and it is not reentrant (the order is always keys lock, then bus lock). A caller
that injects `append` or `fold_now` gets no lock and owns serialization.

The ledger's `lane` is `<project>/<name>`. A key title uses the lane's session name,
`<project>--<name>`, because the key-admin door's title pattern has no `/`. So that no two lanes
share a session name, neither part may contain `--`, the project may not end in `-` and the name
may not start with `-`.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading

from . import bus
from . import events

STATES = ("requested", "added", "in-use", "revoke-pending", "revoked", "revoke-failed")

TRANSITIONS = frozenset((
    ("requested", "added"),
    ("requested", "revoked"),
    ("added", "in-use"),
    ("added", "revoke-pending"),
    ("in-use", "revoke-pending"),
    ("revoke-pending", "revoked"),
    ("revoke-pending", "revoke-failed"),
    ("revoke-failed", "revoke-pending"),
))

#: States in which the forge holds, or may still hold, the key.
LIVE_STATES = ("added", "in-use", "revoke-pending", "revoke-failed")

SOURCE = "gb-keys"

# The node, template and session-name bounds are those of the door's title pattern (KA-05).
_KEY_ID = re.compile(r"k-[0-9a-f]{12}")
#: `owner/name`: each part starts with a letter or digit (so never `.`, `..`, `-x` or `.git`) and is
#: at most 100 characters; 140 in all. It reaches the door's argv.
REPO = re.compile(r"(?=[^\n]{1,140}\Z)"
                  r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_NODE = re.compile(r"[a-z0-9-]{1,40}")
_TEMPLATE = re.compile(r"[a-z0-9-]{1,32}")
_SESSION_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_LANE = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+")
_SPEC_SHA8 = re.compile(r"[0-9a-f]{8}")
_FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
_BY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@/-]{0,127}")

_REQUEST_FIELDS = ("key_id", "repo", "node", "lane", "template", "spec_sha8", "title", "write")
_ADDED_FIELDS = ("fingerprint", "forge_id")

_LOCK_TIMEOUT_S = 10.0
_thread_lock = threading.Lock()


class LedgerError(Exception):
    """A refused ledger operation. `code` is closed: bad-transition, bad-field, lock-failed,
    append-failed."""

    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code


def _matches(rx, value):
    return isinstance(value, str) and rx.fullmatch(value) is not None


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def title_for(session_name, node, template, spec_sha8):
    """The forge title of a lane's key. `session_name` is `<project>--<name>`."""
    for rx, value in ((_SESSION_NAME, session_name), (_NODE, node), (_TEMPLATE, template),
                      (_SPEC_SHA8, spec_sha8)):
        if not _matches(rx, value):
            raise LedgerError("bad-field")
    return "lane:%s@%s tmpl:%s spec:%s" % (session_name, node, template, spec_sha8)


def _title_of(record):
    lane = record.get("lane")
    if not _matches(_LANE, lane):
        raise LedgerError("bad-field")
    project, name = lane.split("/")
    # `a--b/c` and `a/b--c` (also `a-/b` and `a/-b`) would share a session name.
    if "--" in project or "--" in name or project.endswith("-") or name.startswith("-"):
        raise LedgerError("bad-field")
    return title_for(project + "--" + name, record.get("node"), record.get("template"),
                     record.get("spec_sha8"))


def _check_request(record):
    if not (_matches(_KEY_ID, record.get("key_id")) and _matches(REPO, record.get("repo"))
            and isinstance(record.get("write"), bool) and _matches(_BY, record.get("by"))
            and record.get("title") == _title_of(record)):
        raise LedgerError("bad-field")


def _check_added(fields):
    forge_id = fields.get("forge_id")
    if not (_matches(_FINGERPRINT, fields.get("fingerprint")) and _is_int(forge_id)
            and forge_id > 0):
        raise LedgerError("bad-field")


@contextlib.contextmanager
def _writer_lock():
    """Exclude every other ledger writer of this bus, threads and processes. Never proceeds
    unlocked: a lock that cannot be had is LedgerError("lock-failed")."""
    path = bus.bus_path() + ".keys.lock"
    if not _thread_lock.acquire(timeout=_LOCK_TIMEOUT_S):
        raise LedgerError("lock-failed")
    fd = None
    try:
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            bus._os_lock(fd, True, _LOCK_TIMEOUT_S)
        except (OSError, bus.BusLockTimeout):
            raise LedgerError("lock-failed")
        try:
            yield
        finally:
            bus._os_unlock(fd)
    finally:
        if fd is not None:
            os.close(fd)
        _thread_lock.release()


def _emit(record, state, append):
    """Append the line for `record` entering `state`; the record as the fold will hold it."""
    ev = events.key_event("key-" + state, record["key_id"], record,
                          "key %s %s" % (record["key_id"], state), SOURCE)
    if not (append or bus.append)(ev):
        raise LedgerError("append-failed")
    out = dict(record)
    out["state"] = state
    out["since"] = ev["ts"]
    return out


def request(repo, node, lane, template, spec_sha8, by, write=False, append=None):
    """Record a new key request (`key-requested`) and return its record. An injected `append`
    is called without the writer lock."""
    record = {"key_id": "k-" + os.urandom(6).hex(), "repo": repo, "node": node, "lane": lane,
              "template": template, "spec_sha8": spec_sha8, "write": write, "by": by, "seq": 0}
    record["title"] = _title_of(record)
    _check_request(record)
    if append is not None:
        return _emit(record, "requested", append)
    with _writer_lock():
        return _emit(record, "requested", None)


def transition(key_id, to, by, fold_now=None, append=None, **fields):
    """Move `key_id` to `to` and return the new record. `added` takes `fingerprint` and
    `forge_id`; no other transition takes fields. `fold_now` is a fold() result; None reads the
    bus. Nothing is appended when this raises LedgerError.

    With neither `fold_now` nor `append`, the writer lock is held from the read to the append, so
    of two racing writers the second sees the first's line. A caller that injects either one owns
    serialization: a stale `fold_now` can append a line the fold will ignore."""
    if fold_now is not None or append is not None:
        return _transition(key_id, to, by, fold_now, append, fields)
    with _writer_lock():
        return _transition(key_id, to, by, None, None, fields)


def _transition(key_id, to, by, fold_now, append, fields):
    folded = read() if fold_now is None else fold_now
    current = folded.get(key_id)
    if current is None or (current["state"], to) not in TRANSITIONS:
        raise LedgerError("bad-transition")
    if not _matches(_BY, by) or set(fields) != set(_ADDED_FIELDS if to == "added" else ()):
        raise LedgerError("bad-field")
    if to == "added":
        _check_added(fields)
    record = {k: v for k, v in current.items() if k not in ("state", "since")}
    record.update(fields)
    record["by"] = by
    record["seq"] = current["seq"] + 1
    return _emit(record, to, append)


def _apply(folded, line):
    """Apply one bus line to `folded`, or leave it untouched."""
    ev = line if isinstance(line, dict) else json.loads(line)
    if not isinstance(ev, dict) or "origin" in ev:
        return
    state, payload, ts = ev.get("state"), ev.get("key"), ev.get("ts")
    if not (isinstance(state, str) and state.startswith("key-") and isinstance(payload, dict)
            and _is_int(ts)):
        return
    state = state[len("key-"):]
    key_id, seq = payload.get("key_id"), payload.get("seq")
    if state not in STATES or not _matches(_KEY_ID, key_id) or not _is_int(seq):
        return
    if ev.get("session") != events.key_subject(key_id):
        return
    current = folded.get(key_id)
    if state == "requested":
        if current is not None or seq != 0:
            return
        _check_request(payload)
        record = {k: payload[k] for k in _REQUEST_FIELDS}
    else:
        if (current is None or (current["state"], state) not in TRANSITIONS
                or seq != current["seq"] + 1 or not _matches(_BY, payload.get("by"))):
            return
        record = dict(current)
        if state == "added":
            _check_added(payload)
            record.update((k, payload[k]) for k in _ADDED_FIELDS)
    record.update(by=payload["by"], seq=seq, state=state, since=ts)
    folded[key_id] = record


def fold(lines):
    """{key_id: record with `state` and `since`} from bus lines (str, bytes or dict), in bus
    order. Pure and total: a line it cannot use is ignored."""
    folded = {}
    for line in lines:
        try:
            _apply(folded, line)
        except Exception:  # noqa: BLE001 - one bad line must not take the ledger down
            continue
    return folded


def read(bus_path=None):
    """fold() of this machine's bus, streamed. A missing bus is an empty ledger; any other read
    failure raises OSError, so an unreadable bus is never mistaken for no keys."""
    try:
        with open(bus_path or bus.bus_path(), "rb") as f:
            return fold(line for line in f if b'"key-' in line)
    except FileNotFoundError:
        return {}


def by_template(folded, template):
    return {k: r for k, r in folded.items() if r["template"] == template}


def by_lane(folded, lane):
    return {k: r for k, r in folded.items() if r["lane"] == lane}


def live(folded):
    return {k: r for k, r in folded.items() if r["state"] in LIVE_STATES}
