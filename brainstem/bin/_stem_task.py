"""The work ledger and leases: one pure fold over `task-*` and `lease-*` bus lines (fleet RFC S6).

RFC: the fleet operating-model RFC v1.3, sections 4.3, 4.4, 4.6 and 10 (Q3: one pure module
shared by stemd and the CLI). Acceptance: the S6 ledger-and-leases spec, with its Amendment 1.
The wire schema is v0, frozen in the S6 ledger plan, section 1.

THE STORE IS THE BUS, as for asks: a task's state is a fold, never a field anybody edits. There is
no second database and no Overview table (R3). This module has no clock and does no I/O, except
`TaskTail.read`, which reads the bus through the one `C.BusTail`, and `relay_table`, which reads
the operator's lease-relay table (below). `now` is an argument to the
derived views only, so two readers of the same bytes always agree (the digest proves it).

SINGLE WRITER (E-4). A task's home host is in its id, `T-<host>-YYYYMMDD-xxxxxx`, and moves only
when the receiver of a hand-off claims it. A line whose federation `origin` (or, for a local line,
this host's runner name) is not the current home is REJECTED: the record is unchanged and the line
is counted in `rejected` with its byte offset, so the conductor host reports it once
(`task-rejected`) instead of dropping it.
"""
import copy
import hashlib
import json
import os
import re
import stat
import sys

import _stem as C

V = 0
TASK_MARK, LEASE_MARK, ASK_RESOLVED_MARK = '"task-', '"lease-', '"ask-resolved"'
_MARKS_B = (TASK_MARK.encode(), LEASE_MARK.encode(), ASK_RESOLVED_MARK.encode())

OPENED, MOVED, BEAT, BLOCKED, UNBLOCKED = ("task-opened", "task-moved", "task-beat",
                                           "task-blocked", "task-unblocked")
HANDOFF, CLAIMED, NUDGED, LATE, REJECTED = ("task-handoff", "task-claimed", "task-nudged",
                                            "task-late", "task-rejected")
TASK_KINDS = (OPENED, MOVED, BEAT, BLOCKED, UNBLOCKED, HANDOFF, CLAIMED, NUDGED, LATE, REJECTED)
L_WANTED, L_TAKEN, L_RELEASED, L_OVERDUE = ("lease-wanted", "lease-taken", "lease-released",
                                            "lease-overdue")
LEASE_KINDS = (L_WANTED, L_TAKEN, L_RELEASED, L_OVERDUE)

STATES = ("todo", "doing", "waiting", "done", "dropped")
OPEN_STATES = ("todo", "doing", "waiting")
CLOCKED = ("doing", "waiting")
FINAL = ("done", "dropped")
NEXT = {"todo": ("doing", "waiting", "done", "dropped"),
        "doing": ("waiting", "done", "dropped", "todo"),
        "waiting": ("doing", "done", "dropped", "todo")}
BLOCKER_KINDS = ("ask", "gate", "handoff", "lease", "external")
STOPS_NUDGES = ("ask", "gate", "handoff", "lease")     # RFC 4.4: these are woken, not polled
LATE_REASONS = ("missed-beat", "overdue", "nudge-refused", "idle-after-nudge")
LATE_TO = {1: "owner", 2: "steward", 3: "conductor"}
MAX_OPEN_PER_OWNER = 5
MIN_BEAT = 900
TITLE_MAX, NEXT_MAX, NOTE_MAX, REF_MAX = 200, 300, 300, 120

# Who may write what. Advisory on a shared uid (RFC 4.2), like every scope here, but a line from
# anyone else is still counted rather than folded.
CLI_SOURCE, SWEEP_SOURCE, STEMD_SOURCE, BOX_SOURCE = "stem-task", "stem-sweep", "stemd", "fleet-box"
ENFORCER_SOURCES = (SWEEP_SOURCE, STEMD_SOURCE)
WRITERS = {OPENED: (CLI_SOURCE,), MOVED: (CLI_SOURCE,), BEAT: (CLI_SOURCE,),
           BLOCKED: (CLI_SOURCE,), UNBLOCKED: (CLI_SOURCE,) + ENFORCER_SOURCES,
           HANDOFF: (CLI_SOURCE,), CLAIMED: (CLI_SOURCE,), NUDGED: ENFORCER_SOURCES,
           LATE: ENFORCER_SOURCES, REJECTED: ENFORCER_SOURCES}
# Amendment 1: the box is the lease arbiter and the first writer; its relay host puts the line on
# the bus, so a lease line's origin must be the box's relay host. OQ-7: more boxes.
#
# THE RELAY TABLE IS OPERATOR CONFIG, not code: `$CC_COCKPIT_STATE/lease-relays`, one
# `<box> <relay-host>` per line (`#` comments; the first line for a box wins). It is a trust
# table, so, like gb's `runners`, it counts only when it is a regular file owned by this user
# with no group or other write bit; otherwise it is empty. Absent or empty means no box is
# trusted: every lease line is rejected `unknown-box` (counted and reported once, as any
# rejection), and tasks without leases work as before. Re-read when the file changes, so a
# running stemd picks up an edit without a restart.
RELAY_FILE = "lease-relays"
RELAY_OVERRIDE = None                # selftests set a table here; never set in production
_relay_cache = [None, {}]
# The frozen v0 fixture (fixtures/s6/ledger-v0.jsonl) was recorded against this table; the
# selftests install it with RELAY_OVERRIDE. It is test data, not a default.
FIXTURE_RELAY = {"farm-b": "host-a", "farm-c": "host-a"}

HOST_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
ID_RE = re.compile(r"T-([a-z0-9][a-z0-9-]{0,39})-([0-9]{8})-([0-9a-f]{6})\Z")
OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
BOX_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
MODE_RE = re.compile(r"(exclusive|shared:([1-9][0-9]{0,2}))\Z")
ASK_REF_RE = re.compile(r"[0-9]{8}-[0-9a-f]{6}\Z")
LEASE_ID_RE = re.compile(r"L-[a-z0-9][a-z0-9-]{0,39}-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4,8}\Z")   # the gate's shape
# Lease rung names: "holder" is rung 1 (the gate's), "operator" is rung 2 (this host's). A v0
# line wrote rung 2 under one fleet's old name for it; it is still READ as rung 2, never written.
LEASE_RUNG = {1: 1, 2: 2, "holder": 1, "operator": 2, "bosun": 2}
LEASE_RUNG2 = "operator"


def _unsafe(path, why):
    """An unsafe table trusts nothing, and says why once per change of the file (the cache
    key), so an operator seeing unknown-box is told the table itself was refused."""
    sys.stderr.write("stem-task: %s ignored (%s); no lease box is trusted\n" % (path, why))
    return {}


def _read_relays(path):
    """{box: relay host} from an operator-owned lease-relays file; {} when it is unsafe."""
    # O_NONBLOCK (N3): a FIFO at the path cannot hold the open; fstat then refuses it
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        return _unsafe(path, "cannot open: %s" % (e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return _unsafe(path, "not a regular file")
        import _stem_winacl as WACL           # mode bits on POSIX, the ACL on Windows (R18 at 60dac51)
        why = WACL.trust_problem(st, path)
        if why:
            return _unsafe(path, why)
        try:
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
                fd = None
                text = f.read(65536 + 1)
        except OSError:
            return _unsafe(path, "unreadable")
    finally:
        if fd is not None:
            os.close(fd)
    if len(text) > 65536 or st.st_size > 65536:   # BYTES too (text mode counts characters); a cut last line could be a valid PREFIX of a name: refuse, never parse part
        return _unsafe(path, "over 64 KiB; refused")
    out = {}
    for line in text.splitlines():
        bits = line.split("#", 1)[0].split()
        if len(bits) == 2 and BOX_RE.match(bits[0]) and HOST_RE.match(bits[1]):
            out.setdefault(bits[0], bits[1])
    return out


def relay_table(home=None):
    """The lease relay table: RELAY_OVERRIDE in selftests, else the operator's file."""
    if RELAY_OVERRIDE is not None:
        return RELAY_OVERRIDE
    path = os.path.join(home or C.state_home(), RELAY_FILE)
    try:
        st = os.lstat(path)
    except OSError:
        return {}
    key = (path, st.st_ino, st.st_mtime_ns, st.st_size, st.st_mode, st.st_uid)
    if _relay_cache[0] != key:
        _relay_cache[0], _relay_cache[1] = key, _read_relays(path)
    return _relay_cache[1]


def _int(v):
    return v if type(v) is int and v >= 0 else None


def _text(v, cap):
    return v if isinstance(v, str) and v.strip() and len(v) <= cap and "\n" not in v \
        and "\r" not in v else None


def _project_ok(p):
    import _stem_request as R
    return isinstance(p, str) and bool(R.PROJECT_RE.match(p))


def id_host(tid):
    m = ID_RE.match(tid) if isinstance(tid, str) else None
    return m.group(1) if m else None


def new_id(host, now):
    import secrets
    import time
    return "T-%s-%s-%s" % (host, time.strftime("%Y%m%d", time.gmtime(int(now))), secrets.token_hex(3))


def valid_blocker(b):
    if not isinstance(b, dict) or b.get("kind") not in BLOCKER_KINDS:
        return False
    ref = b.get("ref")
    if b["kind"] == "ask":
        return isinstance(ref, str) and bool(ASK_REF_RE.match(ref))
    if b["kind"] == "lease":
        return isinstance(ref, str) and bool(BOX_RE.match(ref))
    return ref is None or _text(ref, REF_MAX) is not None


# --- event constructors: the only shape stem-task and the enforcer write ---------------------

_PHRASE = {OPENED: "opened", MOVED: "moved to %(to)s", BEAT: "beat", BLOCKED: "blocked on %(bk)s",
           UNBLOCKED: "unblocked", HANDOFF: "handed off to %(to_host)s", CLAIMED: "claimed by %(host)s",
           NUDGED: "nudged (delivered: %(delivered)s)", LATE: "late, rung %(rung)s (%(reason)s)",
           REJECTED: "line at %(line_offset)s rejected (%(reason)s)"}


def task_event(kind, now, project, payload, source=CLI_SOURCE):
    """One bus line: the base keys, a fixed phrase with ids only, and the `task` payload."""
    p = dict(payload)
    fill = dict(p, bk=(p.get("blocker") or {}).get("kind", "?"))
    return {"ts": int(now), "session": project or "", "window": "", "state": kind,
            "msg": ("task %s " % p.get("id", "?") + _PHRASE[kind] % fill)[:400],
            "cwd": "", "ntype": "", "source": source, "last_msg": "", "task": p}


def lease_event(kind, now, payload, source=BOX_SOURCE):
    """The gate's own shape (the gate's emit()): `session` is the holder when it has one."""
    p = dict(payload)
    return {"ts": int(now), "session": p.get("holder") or "", "window": "", "state": kind,
            "msg": ("lease %s on %s: %s" % (p.get("task", "?"), p.get("box", "?"), kind))[:400],
            "cwd": "", "ntype": "", "source": source, "last_msg": "", "lease": p}


def relevant(line):
    """Can this bus line matter to the fold? A bytes or str prefilter, before any json.loads."""
    if isinstance(line, bytes):
        return any(m in line for m in _MARKS_B)
    return TASK_MARK in line or LEASE_MARK in line or ASK_RESOLVED_MARK in line


# --- the fold ---------------------------------------------------------------------------------

def empty():
    return {"v": V, "tasks": {}, "leases": {}, "wanted": {}, "rejected": [], "reported": [],
            "findings": {}, "asks_resolved": [], "lease_seq": {}, "lines": 0}


def _reject(out, off, tid, kind, reason):
    out["rejected"].append({"offset": off, "id": tid if isinstance(tid, str) else "",
                            "kind": kind, "reason": reason})


def _open_count(out, home, owner):
    return sum(1 for r in out["tasks"].values()
               if r["home"] == home and r["owner"] == owner and r["state"] in OPEN_STATES)


def _clock_ok(state, due, beat_every, blocker):
    if state not in CLOCKED:
        return True
    if due is None and beat_every is None:
        return False
    if state == "waiting" and due is None and not blocker:
        return False                                   # A7: waiting needs a blocker or a due
    return True


def fold(items, out=None, self_host=""):
    """The ledger folded over bus lines in file order. `items` are lines (str or bytes) or
    `(offset, line)` pairs; pass `out` to continue a fold. `self_host` is this host's runner
    name, the origin of a line that carries none (A3)."""
    out = empty() if out is None else out
    resolved = set(out["asks_resolved"])
    for item in items:
        off, line = item if isinstance(item, tuple) else (None, item)
        if not relevant(line):
            continue
        ev = C.parse_event(line.decode("utf-8", "replace") if isinstance(line, bytes) else line)
        if not ev:
            continue
        st = ev.get("state")
        if st == C.ASK_RESOLVED:
            aid = (ev.get("ask") or {}).get("id") if isinstance(ev.get("ask"), dict) else None
            if C.advisory_dismissal(ev.get("ask")):
                continue                 # an unsigned "dismissed" closes nothing (card dismiss)
            if isinstance(aid, str) and aid not in resolved:
                resolved.add(aid)
                out["asks_resolved"].append(aid)
            continue
        if st in TASK_KINDS:
            out["lines"] += 1
            _fold_task(out, ev, off, self_host)
        elif st in LEASE_KINDS:
            out["lines"] += 1
            _fold_lease(out, ev, off, self_host)
    return out


def _fold_task(out, ev, off, self_host):
    st, p = ev["state"], ev.get("task")
    if st == REJECTED and isinstance(p, dict) and ev.get("source") in WRITERS[REJECTED]:
        # About another line, written by the conductor host whatever the task's home (and the
        # offending line's id may be malformed): it changes no record and only marks that line
        # as reported.
        lo = _int(p.get("line_offset"))
        if lo is not None and lo not in out["reported"]:
            out["reported"].append(lo)
        return
    if not isinstance(p, dict) or not isinstance(p.get("id"), str) or not ID_RE.match(p["id"]):
        _reject(out, off, p.get("id") if isinstance(p, dict) else None, st, "malformed")
        return
    tid = p["id"]
    if ev.get("source") not in WRITERS[st]:
        _reject(out, off, tid, st, "source-not-allowed")
        return
    ts = _int(ev.get("ts")) or 0
    origin = ev.get("origin") if isinstance(ev.get("origin"), str) and ev.get("origin") else self_host
    rec = out["tasks"].get(tid)
    if st == OPENED:
        if rec is not None:
            _reject(out, off, tid, st, "duplicate-id")
            return
        home = id_host(tid)
        title, nxt, owner = _text(p.get("title"), TITLE_MAX), _text(p.get("next"), NEXT_MAX), p.get("owner")
        if origin != home:
            _reject(out, off, tid, st, "origin-mismatch")
            return
        if not (title and isinstance(owner, str) and OWNER_RE.match(owner) and _project_ok(p.get("project"))):
            _reject(out, off, tid, st, "malformed")
            return
        if not nxt:
            _reject(out, off, tid, st, "next-required")
            return
        if _open_count(out, home, owner) >= MAX_OPEN_PER_OWNER:
            _reject(out, off, tid, st, "limit")
            return
        steward = p.get("steward") if isinstance(p.get("steward"), str) and OWNER_RE.match(p["steward"]) else ""
        links = [x for x in (p.get("links") or []) if _text(x, REF_MAX)][:8] \
            if isinstance(p.get("links"), list) else []
        out["tasks"][tid] = {"id": tid, "home": home, "title": title, "owner": owner,
                             "project": p["project"], "kind": _text(p.get("kind"), 40) or "",
                             "steward": steward, "links": links, "state": "todo", "next": nxt,
                             "due": None, "beat_every": None, "beat_at": ts, "blocker": None,
                             "handoff": None, "late": 0, "late_at": None, "late_reason": "",
                             "nudged": False, "opened": ts, "changed": ts}
        return
    if rec is None:
        _reject(out, off, tid, st, "unknown-task")
        return
    # R-e: the receiver claims; everything else must come from the current home (R-a)
    if st == CLAIMED:
        h = rec["handoff"]
        if not h or p.get("host") != h["to_host"] or origin != h["to_host"]:
            _reject(out, off, tid, st, "origin-mismatch" if h else "no-handoff")
            return
        if rec["state"] in FINAL:
            _reject(out, off, tid, st, "bad-transition")
            return
        rec["home"], rec["owner"], rec["handoff"] = h["to_host"], h["to_owner"], None
        if rec["blocker"] and rec["blocker"]["kind"] == "handoff":
            rec["blocker"] = None
        _touch(rec, ts, clear=True)
        return
    if origin != rec["home"]:
        _reject(out, off, tid, st, "origin-mismatch")
        return
    if rec["state"] in FINAL and st in (MOVED, BEAT, BLOCKED, HANDOFF):
        _reject(out, off, tid, st, "bad-transition")             # done/dropped absorb (ASK_RANK)
        return
    if st == MOVED:
        to = p.get("to")
        if to not in STATES or to not in NEXT.get(rec["state"], ()):
            _reject(out, off, tid, st, "bad-transition")
            return
        due, every = _int(p.get("due")), _int(p.get("beat_every"))
        if every is not None and every < MIN_BEAT:
            _reject(out, off, tid, st, "beat-too-short")
            return
        blocker = p.get("blocker") if "blocker" in p else rec["blocker"]
        if blocker is not None and not valid_blocker(blocker):
            _reject(out, off, tid, st, "malformed")
            return
        if to in CLOCKED and due is None and every is None:     # a re-entry keeps the old clock
            due, every = rec["due"], rec["beat_every"]
        if not _clock_ok(to, due, every, blocker):
            _reject(out, off, tid, st, "clock-required")
            return
        rec["state"] = to
        rec["due"], rec["beat_every"] = (due, every) if to in CLOCKED else (None, None)
        rec["blocker"] = None if to in FINAL else blocker
        _touch(rec, ts, clear=True)
    elif st == BEAT:
        nxt = _text(p.get("next"), NEXT_MAX)
        if not nxt:
            _reject(out, off, tid, st, "next-required")
            return
        rec["next"] = nxt
        if _int(p.get("due")) is not None:
            rec["due"] = p["due"]
        _touch(rec, ts, clear=True)
    elif st == BLOCKED:
        if not valid_blocker(p.get("blocker")):
            _reject(out, off, tid, st, "malformed")
            return
        rec["blocker"] = {"kind": p["blocker"]["kind"], "ref": p["blocker"].get("ref")}
        rec["changed"] = ts
    elif st == UNBLOCKED:
        if rec["blocker"] is None:
            return                                   # an echo of an unblock already folded
        rec["blocker"] = None
        _touch(rec, ts, clear=True)
    elif st == HANDOFF:
        to_host, to_owner = p.get("to_host"), p.get("to_owner")
        if not (isinstance(to_host, str) and HOST_RE.match(to_host) and isinstance(to_owner, str)
                and OWNER_RE.match(to_owner)):
            _reject(out, off, tid, st, "malformed")
            return
        rec["handoff"] = {"to_host": to_host, "to_owner": to_owner, "at": ts}
        rec["changed"] = ts
    elif st == NUDGED:
        if rec["state"] not in FINAL:
            rec["nudged"] = True
            rec["changed"] = ts
    elif st == LATE:
        rung = p.get("rung")
        if rung not in (1, 2, 3) or p.get("reason") not in LATE_REASONS:
            _reject(out, off, tid, st, "malformed")
            return
        if rec["state"] in FINAL or rung <= rec["late"]:
            return                                   # a late echo: ignored, as ASK_RANK does
        rec["late"], rec["late_at"], rec["late_reason"] = rung, ts, p["reason"]


def _touch(rec, ts, clear):
    rec["changed"] = ts
    if clear:                                        # a beat or a move ends a lateness episode
        rec["beat_at"], rec["late"], rec["late_at"], rec["late_reason"] = ts, 0, None, ""
        rec["nudged"] = False


def _fold_lease(out, ev, off, self_host):
    st, p = ev["state"], ev.get("lease")
    if not isinstance(p, dict) or not isinstance(p.get("box"), str) or not BOX_RE.match(p["box"]) \
            or not isinstance(p.get("task"), str) or not ID_RE.match(p["task"]):
        _reject(out, off, p.get("task") if isinstance(p, dict) else None, st, "malformed")
        return
    box, tid = p["box"], p["task"]
    if ev.get("source") != BOX_SOURCE and not (st == L_OVERDUE and ev.get("source") in ENFORCER_SOURCES):
        # the box writes every lease line; the conductor host's sweep writes only the second
        # overdue rung (review finding D3: the gate has no clock of its own)
        _reject(out, off, tid, st, "source-not-allowed")
        return
    origin = ev.get("origin") if isinstance(ev.get("origin"), str) and ev.get("origin") else self_host
    relay = relay_table()
    if relay.get(box) is None:
        _reject(out, off, tid, st, "unknown-box")
        return
    if origin != relay[box]:
        _reject(out, off, tid, st, "origin-mismatch")
        return
    seq = _int(p.get("seq"))
    if seq is not None:                              # the relay may repeat a line: (box, seq) once
        seen = out["lease_seq"].setdefault(box, [])
        if seq in seen:
            return
        seen.append(seq)
    ts = _int(ev.get("ts")) or 0
    held = out["leases"].setdefault(box, {})
    wanted = out["wanted"].setdefault(box, {})
    if st == L_WANTED:
        if tid not in held:
            wanted[tid] = _int(p.get("since")) or ts
    elif st == L_TAKEN:
        mode, until, holder = p.get("mode"), _int(p.get("until")), p.get("holder")
        if not (isinstance(mode, str) and MODE_RE.match(mode) and until is not None
                and isinstance(holder, str) and OWNER_RE.match(holder)):
            _reject(out, off, tid, st, "malformed")
            return
        lid = p.get("id")
        others = [h for t, h in held.items() if t != tid and h["until"] > ts
                  and not (lid is not None and h.get("id") == lid)]
        if others and (mode == "exclusive" or any(h["mode"] == "exclusive" for h in others)
                       or (mode.startswith("shared:") and len(others) >= int(mode.split(":")[1]))):
            # The box arbitrates and its line stands; that the fold disagrees is a finding.
            out["findings"]["lease-conflict"] = out["findings"].get("lease-conflict", 0) + 1
        if lid is not None and not (isinstance(lid, str) and LEASE_ID_RE.match(lid)):
            _reject(out, off, tid, st, "malformed")
            return
        prev = held.get(tid)
        if lid is not None:
            # A renew re-emits lease-taken with the SAME lease id (review finding D2): it REPLACES that
            # holder wherever it sits, never adds a second one.
            for t2 in [t2 for t2, h in held.items() if h.get("id") == lid]:
                prev = held.pop(t2)
        held[tid] = {"task": tid, "id": lid or "", "mode": mode, "holder": holder, "until": until,
                     "renews": _int(p.get("renews")) or 0,
                     "taken": prev["taken"] if prev and (lid is None or prev.get("id") == lid) else ts,
                     "overdue": 0}
        wanted.pop(tid, None)
    elif st == L_RELEASED:
        held.pop(tid, None)
        wanted.pop(tid, None)
    elif st == L_OVERDUE:
        rung = LEASE_RUNG.get(p.get("rung"), 1) if not isinstance(p.get("rung"), bool) else 1
        if tid in held:
            held[tid]["overdue"] = max(held[tid]["overdue"], rung)


# --- derived views (`now` is an argument here and only here) ----------------------------------

def digest(f):
    return hashlib.sha256(json.dumps(f, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def clock_at(rec):
    """When this task's clock runs out, or None (not clocked)."""
    if rec["state"] not in CLOCKED:
        return None
    if rec["due"] is not None:
        return rec["due"]
    if rec["beat_every"] is not None:
        return rec["beat_at"] + rec["beat_every"]
    return None


def blocked(rec):
    """True when a blocker stops nudges and the clock (RFC 4.4; OQ-3)."""
    b = rec.get("blocker")
    return bool(b) and b["kind"] in STOPS_NUDGES


def live_leases(f, box, now):
    return {t: h for t, h in (f["leases"].get(box) or {}).items() if h["until"] > now}


def lease_live(f, box, task, now, mode=None):
    h = live_leases(f, box, now).get(task)
    return bool(h) and (mode is None or h["mode"] == mode)


def doing_owners(f, host):
    """{owner} on `host` holding a `doing` task: RFC 4.1's idle-stuck input for S1/S2 (OQ-4)."""
    return {r["owner"] for r in f["tasks"].values() if r["home"] == host and r["state"] == "doing"}


# The reviewer's OQ-4 ruling: an `idle` stuck is the ladder's to handle for a session holding a doing
# task; every other stuck (a dialog above all) still pages.
LADDER_COVERS_STUCK = ("idle",)


def stuck_suppressed(f, host, session, stuck):
    """True when S2/S3 must NOT page `session` on `host` for a `stuck` of this kind, because the
    ledger's ladder covers it (OQ-4, accepted on 95d0266). Pure: the fold, two names and a kind.
    Only an `idle` stuck on a session holding a `doing` task homed on `host` is suppressed."""
    return stuck in LADDER_COVERS_STUCK and session in doing_owners(f, host)


# Amendment 2: a task blocked (ask, gate, handoff, lease) with no line changing it for 7 days
# renders `stale-blocked` in `list --late`. Rendering only: no line, no wake.
STALE_BLOCKED_AFTER = 7 * 86400


def stale_blocked(rec, now):
    return rec["state"] in OPEN_STATES and blocked(rec) and now - rec["changed"] >= STALE_BLOCKED_AFTER


def unreported(f):
    return [r for r in f["rejected"] if r["offset"] is not None and r["offset"] not in f["reported"]]


def would_reject(f, ev, self_host):
    """The reason folding `ev` into `f` would be refused, or None. `f` is not changed."""
    g = copy.deepcopy(f)
    n = len(g["rejected"])
    fold([json.dumps(ev)], g, self_host)
    return g["rejected"][n]["reason"] if len(g["rejected"]) > n else None


class TaskTail(object):
    """The fold kept current over one bus by one `C.BusTail`, rebuilt from byte 0 on any reset
    (a new inode, a shrink, a changed head or tail: BusTail's rules). `folds` counts the full
    rebuilds. Q3/A1: its own BusTail instance; stemd's TaskIndex is this class."""

    def __init__(self, self_host):
        self.self_host = self_host
        self.tail = C.BusTail()
        self.fold = empty()
        self.folds = 0

    def _reset(self):
        self.fold = empty()
        self.folds += 1

    def read(self, path, extra=None):
        """Fold every complete line appended since the last read. `extra(offset, line)` sees
        every line too (the enforcer reads stemd's send verdicts through it)."""
        batch = []

        def on_line(line):
            off = self.tail.offset - len(line)
            if relevant(line):
                batch.append((off, line))
            if extra is not None:
                extra(off, line)
        reset = self.tail.read(path, on_line, self._reset)
        fold(batch, self.fold, self.self_host)
        return reset

    def dump(self):
        t = self.tail
        return {"path": t.path, "ino": t.ino, "offset": t.offset, "head": t.head.hex(),
                "tail": t.tail, "fold": self.fold, "folds": self.folds}

    @classmethod
    def load(cls, d, self_host):
        x = cls(self_host)
        if isinstance(d, dict) and d.get("path") and isinstance(d.get("fold"), dict) \
                and d["fold"].get("v") == V:
            x.tail.path, x.tail.ino, x.tail.offset = d["path"], d.get("ino"), int(d.get("offset") or 0)
            x.tail.head, x.tail.tail = bytes.fromhex(d.get("head") or ""), d.get("tail") or ""
            x.fold, x.folds = d["fold"], int(d.get("folds") or 0)
        return x



# --- the enforcer (rung 1 on the home host; rungs 2 and 3 on the conductor host) --------------
#
# ONE TABLE of timings, placeholders until the steward's Q4 ruling (spec A9), overridable in tests.
LADDER = {"grace": 300, "nudge_wait": 600, "rung2_after": 1800, "rung3_after": 3600,
          "lease_steward_after": 1800}
NUDGE_TEXT = ("stem-task: %s missed its clock. End the lap with: stem-task beat %s --next "
              "'<the next action>' (or block it, or finish it).")
WAKE_TEXT = "stem-task: the blocker on %s is cleared; pick it up (stem-task show %s)."
# Amendment 2 / OQ-5: rung 2 is ONE send to the steward named on task-opened, through the same
# queue (and the same gate refusals) as the rung-1 nudge. Fixed text, the task id only.
STEWARD_TEXT = "stem-task: %s is late (rung 2) and its owner has not answered. stem-task show %s"
# stemd's verdicts on a queued message that mean it was not typed (stemd TERMINAL minus `sent`).
# send-stuck is not here: stemd may still deliver it, so it waits out nudge_wait.
NUDGE_REFUSED = ("send-refused", "send-superseded", "send-lost", "send-unsubmitted", "send-cancelled")
REPORTS_PER_PASS = 10


def enforce(f, now, host, ladder=None, nudger=None, classes=None, pending=None):
    """(events, pending, unenforced) for one pass. `f` is NOT changed: decisions are made on a
    copy into which every emitted line is folded at once, so each rung fires once per episode.

    `nudger(session, text)` queues one message through stemd's send path and returns its queue
    id (`mid`), or None when stemd refused it. It carries the rung-1 nudge to the owner, the one
    wake when a blocker clears, and the rung-2 send to the steward (Amendment 2), each once per
    episode and never retried. Without a nudger (stem-sweep, which never types: its rule 2), all
    three are skipped, a missed clock goes straight to rung 1, and rung 2 is the quiet line alone. `classes` maps a local tmux
    session to its footer class (C.classify), consulted only with a nudger. `pending` is
    {task id: {mid, at, episode, outcome?}}, carried between passes; `outcome` is stemd's verdict
    for `mid` read off the bus."""
    lad = dict(LADDER, **(ladder or {}))
    g = copy.deepcopy(f)
    pending = {k: dict(v) for k, v in (pending or {}).items()}
    classes = classes if classes is not None else {}
    events = []

    def emit(ev):
        fold([json.dumps(ev)], g, host)
        events.append(ev)

    def late(rec, rung, reason):
        emit(task_event(LATE, now, rec["project"], {"id": rec["id"], "rung": rung, "reason": reason,
                                                    "to": LATE_TO[rung]}, SWEEP_SOURCE))

    def nudged(rec, delivered, **kw):
        emit(task_event(NUDGED, now, rec["project"], dict({"id": rec["id"], "delivered": delivered}, **kw),
                        SWEEP_SOURCE))
    unenforced = 0
    for tid in sorted(g["tasks"]):
        rec = g["tasks"][tid]
        if rec["state"] not in OPEN_STATES:
            pending.pop(tid, None)
            continue
        if rec["home"] != host:
            unenforced += 1                       # A6: its own host enforces it (S8)
            continue
        b = rec["blocker"]
        if b and ((b["kind"] == "ask" and b["ref"] in g["asks_resolved"])
                  or (b["kind"] == "lease" and lease_live(g, b["ref"], tid, now))):
            # RFC 4.4: blocked work is woken, not polled; its resolution sends ONE fixed wake
            emit(task_event(UNBLOCKED, now, rec["project"], {"id": tid, "ref": b["ref"], "wake": True},
                            SWEEP_SOURCE))
            if nudger is not None and classes.get(rec["owner"]) is not None:
                nudger(rec["owner"], WAKE_TEXT % (tid, tid))
            pending.pop(tid, None)
            continue
        if blocked(rec):
            continue
        clk = clock_at(rec)
        if clk is None:
            continue
        p = pending.get(tid)
        if p is not None and p.get("episode") != rec["beat_at"]:
            pending.pop(tid)                      # a beat or a move since: a new episode
            p = None
        missed = "overdue" if rec["due"] is not None else "missed-beat"
        if rec["late"] == 0:
            if now < clk + lad["grace"]:
                continue
            if p is not None:
                out = p.get("outcome")
                if out == "sent" and not rec["nudged"]:
                    nudged(rec, True, mid=p["mid"])
                if out in NUDGE_REFUSED:
                    nudged(rec, False, refusal=out, mid=p["mid"])
                    late(rec, 1, "nudge-refused")             # E-2: never retried
                    pending.pop(tid)
                elif now >= p["at"] + lad["nudge_wait"]:
                    if not rec["nudged"]:
                        nudged(rec, False, refusal="unconfirmed", mid=p["mid"])
                        late(rec, 1, "nudge-refused")
                    else:
                        late(rec, 1, "idle-after-nudge" if classes.get(rec["owner"]) == "prompt-idle"
                             else missed)
                    pending.pop(tid)
            elif rec["state"] == "doing" and nudger is not None and not rec["nudged"]:
                cls = classes.get(rec["owner"])
                if cls is None:
                    late(rec, 1, missed)                          # no such session here
                elif cls == "prompt-idle":
                    mid = nudger(rec["owner"], NUDGE_TEXT % (tid, tid))
                    if mid:
                        pending[tid] = {"mid": mid, "at": int(now), "episode": rec["beat_at"]}
                    else:
                        nudged(rec, False, refusal="enqueue-refused")
                        late(rec, 1, "nudge-refused")
                else:                                             # dialog, working, dead, ...
                    nudged(rec, False, refusal=cls)
                    late(rec, 1, "nudge-refused")
            elif rec["nudged"]:
                # nudged in an earlier pass whose pending entry is gone (state lost)
                if now >= rec["changed"] + lad["nudge_wait"]:
                    late(rec, 1, missed)
            else:
                late(rec, 1, missed)
        elif rec["late"] == 1 and now >= rec["late_at"] + lad["rung2_after"]:
            late(rec, 2, rec["late_reason"] or missed)
            if nudger is not None and rec["steward"]:
                nudger(rec["steward"], STEWARD_TEXT % (tid, tid))     # once: the line just folded
        elif rec["late"] == 2 and now >= rec["late_at"] + lad["rung3_after"]:
            late(rec, 3, rec["late_reason"] or missed)
    # Review finding D3: the gate flags rung `holder` once; the next rung (the operator, wire
    # value "operator"; v0 wrote a fleet name) is this host's, for the boxes it relays, once per lease
    relay = relay_table()
    for box in sorted(g["leases"]):
        if relay.get(box) != host:
            continue
        for tid, h in sorted(g["leases"][box].items()):
            if h["overdue"] == 1 and now >= h["until"] + lad["lease_steward_after"]:
                lp = {"box": box, "task": tid, "rung": LEASE_RUNG2, "to": LEASE_RUNG2, "until": h["until"]}
                if h.get("id"):
                    lp["id"] = h["id"]
                emit(lease_event(L_OVERDUE, now, lp, SWEEP_SOURCE))
    # E-4: each rejected line is reported once, as a counted finding (A4)
    for r in unreported(g)[:REPORTS_PER_PASS]:
        proj = (g["tasks"].get(r["id"]) or {}).get("project", "")
        emit(task_event(REJECTED, now, proj, {"id": r["id"] or "?", "reason": r["reason"],
                                             "line_offset": r["offset"], "kind": r["kind"]}, SWEEP_SOURCE))
    return events, pending, unenforced

# --- the v0 fixture bus (the spec's day-1 deliverable; the lease gate is developed against it) --
# Its host, session and steward names are frozen in fixtures/s6/ledger-v0.jsonl, which the
# selftest checks byte for byte against fixture_text(); "host-a" here is just the fixture's
# conductor host name.

FIXTURE_HOST = "host-a"
FIXTURE_T0 = 1795780800                    # 2026-11-29T00:00:00Z


def fixture_events():
    """[(event, expect)] for fixtures/s6/ledger-v0.jsonl, in bus order. `expect` is None for a line
    the fold accepts, or the reason it rejects it. Every line is built by the constructors above,
    so the fixture cannot drift from the schema without `stem-task --selftest` failing."""
    T, H = FIXTURE_T0, FIXTURE_HOST
    A, B, C2, D, E = ("T-host-a-20261129-a0000%d" % i for i in range(1, 6))
    L = "T-laptop-20261129-b00001"
    out = []

    def t(kind, dt, payload, expect=None, source=CLI_SOURCE, origin=None, project="brainstem"):
        ev = task_event(kind, T + dt, project, payload, source)
        if origin:
            ev["origin"] = origin
        out.append((ev, expect))

    def lz(kind, dt, payload, expect=None, origin=None, source=BOX_SOURCE):
        ev = lease_event(kind, T + dt, payload, source)
        if origin:
            ev["origin"] = origin
        out.append((ev, expect))
    # probe 1: open, start with a 15 min beat, beat, done
    t(OPENED, 0, {"id": A, "title": "wire the ledger fold", "owner": "brainstem", "project": "brainstem",
                  "next": "write the fold", "kind": "code", "steward": "maple-oss-session"})
    t(MOVED, 10, {"id": A, "to": "doing", "beat_every": 900})
    t(BEAT, 600, {"id": A, "next": "write the CLI"})
    t(MOVED, 1200, {"id": A, "to": "done"})
    # probe 3: a mirrored beat for a FIXTURE_HOST task from a third host is refused, counted
    t(BEAT, 1300, {"id": A, "next": "forged"}, "origin-mismatch", origin="winbox")
    # probe 3 / R-a at birth (review finding on 95d0266): a FIXTURE_HOST task opened by a second
    # host is refused
    t(OPENED, 1305, {"id": "T-host-a-20261129-a0000f", "title": "opened elsewhere", "owner": "brainstem",
                     "project": "brainstem", "next": "x"}, "origin-mismatch", origin="laptop")
    # probe 14: done absorbs
    t(MOVED, 1310, {"id": A, "to": "doing", "beat_every": 900}, "bad-transition")
    # probe 8: forced late; nudge refused (dialog, probe 12), rungs 1, 2, 3, then a beat clears
    t(OPENED, 2000, {"id": B, "title": "loop lap", "owner": "orchard", "project": "orchard",
                     "next": "lap 4", "steward": "steward-a"}, project="orchard")
    t(MOVED, 2010, {"id": B, "to": "doing", "beat_every": 900}, project="orchard")
    t(NUDGED, 3300, {"id": B, "delivered": False, "refusal": "dialog"}, source=SWEEP_SOURCE, project="orchard")
    t(LATE, 3300, {"id": B, "rung": 1, "reason": "nudge-refused", "to": "owner"}, source=SWEEP_SOURCE,
      project="orchard")
    t(LATE, 5100, {"id": B, "rung": 2, "reason": "nudge-refused", "to": "steward"}, source=SWEEP_SOURCE,
      project="orchard")
    t(LATE, 8700, {"id": B, "rung": 3, "reason": "nudge-refused", "to": "conductor"}, source=SWEEP_SOURCE,
      project="orchard")
    t(BEAT, 9000, {"id": B, "next": "lap 5"}, project="orchard")
    # a delivered nudge, then idle after it
    t(NUDGED, 10500, {"id": B, "delivered": True, "mid": "q.7"}, source=SWEEP_SOURCE, project="orchard")
    t(LATE, 11100, {"id": B, "rung": 1, "reason": "idle-after-nudge", "to": "owner"}, source=SWEEP_SOURCE,
      project="orchard")
    # a task-late from a lane (not the enforcer) is refused
    t(LATE, 11200, {"id": B, "rung": 3, "reason": "missed-beat", "to": "conductor"}, "source-not-allowed",
      project="orchard")
    # probe 11: blocked on an ask: no nudge; the ask resolved; one wake
    t(OPENED, 12000, {"id": C2, "title": "ship after Zed picks", "owner": "brainstem", "project": "brainstem",
                      "next": "wait for the card"})
    t(MOVED, 12010, {"id": C2, "to": "waiting", "beat_every": 900,
                     "blocker": {"kind": "ask", "ref": "20261129-c0ffee"}})
    out.append((C.ask_event("20261129-c0ffee", C.ASK_RESOLVED, "brainstem", now=T + 14000), None))
    t(UNBLOCKED, 14100, {"id": C2, "ref": "20261129-c0ffee", "wake": True}, source=SWEEP_SOURCE)
    t(MOVED, 14200, {"id": C2, "to": "doing"})
    # probe 7: hand-off; the second host cannot write before it claims; after, FIXTURE_HOST cannot
    t(OPENED, 15000, {"id": D, "title": "pilot on the laptop", "owner": "brainstem", "project": "orchard",
                      "next": "hand to the laptop"}, project="orchard")
    t(HANDOFF, 15010, {"id": D, "to_host": "laptop", "to_owner": "orchard"}, project="orchard")
    t(BEAT, 15020, {"id": D, "next": "early"}, "origin-mismatch", origin="laptop", project="orchard")
    t(CLAIMED, 15030, {"id": D, "host": "laptop"}, origin="laptop", project="orchard")
    t(BEAT, 15040, {"id": D, "next": "home again"}, "origin-mismatch", project="orchard")
    t(MOVED, 15050, {"id": D, "to": "doing", "beat_every": 1800}, origin="laptop", project="orchard")
    # a task homed on the second host, mirrored: accepted, folded, not enforced here (A6)
    t(OPENED, 15100, {"id": L, "title": "laptop work", "owner": "orchard", "project": "orchard",
                      "next": "go"}, origin="laptop", project="orchard")
    # probe 13: beat under 15 min refused; a 6th open task for one owner refused
    t(MOVED, 16000, {"id": E, "to": "doing", "beat_every": 600}, "unknown-task")
    t(OPENED, 16010, {"id": E, "title": "too short", "owner": "brainstem", "project": "brainstem", "next": "x"})
    t(MOVED, 16020, {"id": E, "to": "doing", "beat_every": 600}, "beat-too-short")
    for i in range(3):
        t(OPENED, 16100 + i, {"id": "T-host-a-20261129-a1000%d" % i, "title": "filler %d" % i,
                              "owner": "brainstem", "project": "brainstem", "next": "x"})
    t(OPENED, 16200, {"id": "T-host-a-20261129-a10009", "title": "the sixth", "owner": "brainstem",
                      "project": "brainstem", "next": "x"}, "limit")
    t(OPENED, 16300, {"id": "T-host-a-20261129-a20001", "title": "no next", "owner": "carol",
                      "project": "brainstem", "next": ""}, "next-required")
    # probes 9, 10, 16 (leases, Amendment 1): exclusive on farm-c, contention, renews, release, shared:2
    L1, L2 = "L-farm-c-20261129T053320Z-0a01", "L-farm-c-20261129T065140Z-0a02"
    lz(L_TAKEN, 20000, {"box": "farm-c", "mode": "exclusive", "task": B, "holder": "willow-dev",
                        "until": T + 22400, "id": L1, "seq": 1})
    lz(L_WANTED, 20010, {"box": "farm-c", "task": D, "mode": "exclusive", "since": T + 20010, "seq": 2})
    lz(L_TAKEN, 21000, {"box": "farm-c", "mode": "exclusive", "task": B, "holder": "willow-dev",
                        "until": T + 23400, "id": L1, "renews": 1, "seq": 3})
    lz(L_TAKEN, 21000, {"box": "farm-c", "mode": "exclusive", "task": B, "holder": "willow-dev",
                        "until": T + 23400, "id": L1, "renews": 1, "seq": 3})          # a relay repeat: skipped
    lz(L_TAKEN, 22000, {"box": "farm-c", "mode": "exclusive", "task": B, "holder": "willow-dev",
                        "until": T + 24400, "id": L1, "renews": 2, "seq": 4})
    lz(L_OVERDUE, 24500, {"box": "farm-c", "task": B, "rung": "holder", "to": "willow-dev", "id": L1,
                          "until": T + 24400, "overdue_secs": 100, "seq": 5})
    lz(L_RELEASED, 24600, {"box": "farm-c", "task": B, "id": L1, "reason": "released", "held_secs": 4600,
                           "seq": 6})
    lz(L_TAKEN, 24700, {"box": "farm-c", "mode": "exclusive", "task": D, "holder": "willow-dev",
                        "until": T + 27100, "id": L2, "waited_secs": 4690, "seq": 7})
    lz(L_TAKEN, 25000, {"box": "farm-b", "mode": "shared:2", "task": A, "holder": "brainstem",
                        "until": T + 28600, "seq": 1})
    lz(L_TAKEN, 25010, {"box": "farm-b", "mode": "shared:2", "task": C2, "holder": "brainstem",
                        "until": T + 28600, "seq": 2})
    # lease lines from the wrong relay, the wrong writer, an unknown box: refused
    lz(L_TAKEN, 25100, {"box": "farm-b", "mode": "exclusive", "task": E, "holder": "x", "until": T + 26000},
       "origin-mismatch", origin="laptop")
    lz(L_TAKEN, 25110, {"box": "farm-b", "mode": "exclusive", "task": E, "holder": "x", "until": T + 26000},
       "source-not-allowed", source=CLI_SOURCE)
    lz(L_TAKEN, 25120, {"box": "fleet-node", "mode": "exclusive", "task": E, "holder": "x",
                        "until": T + 26000}, "unknown-box")
    # the enforcer's report of the third host's line (its offset is filled in when written)
    return out


def fixture_text():
    """The fixture's bytes. A task-rejected line for the first rejected line is appended last,
    with that line's real byte offset, so the reported set is exercised too."""
    lines, off, first_bad = [], 0, None
    for ev, expect in fixture_events():
        s = json.dumps(ev, ensure_ascii=False) + "\n"
        if expect and first_bad is None:
            first_bad = (off, ev["task"]["id"] if "task" in ev else ev["lease"]["task"], ev["state"], expect)
        lines.append(s)
        off += len(s.encode("utf-8"))
    o, tid, kind, reason = first_bad
    lines.append(json.dumps(task_event(REJECTED, FIXTURE_T0 + 30000, "brainstem",
                                       {"id": tid, "reason": reason, "line_offset": o, "kind": kind},
                                       SWEEP_SOURCE), ensure_ascii=False) + "\n")
    return "".join(lines)
