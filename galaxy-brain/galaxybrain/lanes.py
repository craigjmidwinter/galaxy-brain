"""Lane state and holds: the lane events, and the fold everything else reads.

A lane is `<project>/<name>`. Its state is a fold of the `lane-*` lines on this machine's bus
(EPIC-lanes, design decision 5):

    requested -> seeding -> running -> reaping -> reaped, with side exits failed:<step>

WHO MAY SAY WHAT. Every `lane-*` kind except `lane-observed` is the conductor's, so a line that
arrived through a mirror (it carries `origin`) is ignored. The lines a node writes about a lane
(`lane-observed`, `project-opened`, and the two take-down markers below) count only when they come
from the lane's own node; any other machine's are ignored.

`last_step` is how far an unfinished take-down got, so `gb lane down` can resume:

    down-requested  `lane-down-requested`
    session-ended   gb's `session-ended` for the session `<project>--<name>` on the lane's node
    evicted         gb's `project-evicted` (not a dry run) for the lane's project and name on its
                    node, or `lane-reaped` with `evicted` true

The last two count only after `down-requested`, while the state is `reaping` or `failed:<step>`:
a session also ends, and a copy is also evicted, during a `lane up` and its rollback. A new
`lane-requested`, a `lane-up` and a `lane-held` clear `last_step`. A `lane-held` returns a
`running` or `reaping` lane to `running`; in any other state it only sets `rule`.

The builders write nothing; the caller appends. `fold` never raises.
"""
from __future__ import annotations

import re
import secrets
import time

from . import bus, events

#: A runner re-emits `lane-observed` at least this often.
HEARTBEAT_S = 900
#: An observation older than this means unobserved or unobservable.
STALE_S = 2700

LANE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}/[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
HOLD_ID_RE = re.compile(r"^h-[0-9a-f]{8}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

HOLD_REASONS = ("review", "protect", "ask", "template-revoked", "operator", "other")
UP_FAILED_STEPS = ("policy", "open", "repo-config", "session", "clearance", "key")
DOWN_FAILED_STEPS = ("session-end", "evict")
LIVE_STATES = ("requested", "seeding", "running", "reaping")
#: The states that take a place on a node (what `lanepolicy.choose` counts).
OCCUPYING_STATES = ("requested", "seeding", "running")
SOURCE = "gb-lane"

#: The `lane-requested` payload fields a record carries.
REQUEST_FIELDS = ("node", "role", "push", "isolation", "template", "spec_sha8", "ttl_until",
                  "idle_reap_s", "on_merged", "worktree_owner", "by", "clearance_id", "req_id")

#: `read` parses only the lines holding one of these.
_PREFILTERS = (b'"lane-', b'"project-opened"', b'"project-evicted"', b'"session-ended"')


def lane_id(project, name):
    return "%s/%s" % (project, name)


def session_name(project, name):
    """The gb session a lane runs in."""
    return "%s--%s" % (project, name)


def new_hold_id():
    return "h-" + secrets.token_hex(4)


# ----- builders ---------------------------------------------------------------

def _split(lane):
    if not isinstance(lane, str) or not LANE_ID_RE.fullmatch(lane):
        raise ValueError("not a lane id: %r" % (lane,))
    return lane.split("/", 1)


def _one_of(what, value, allowed):
    if value not in allowed:
        raise ValueError("not a %s: %r" % (what, value))


def _event(state, lane, payload, source=SOURCE):
    project, name = _split(lane)
    body = dict(payload, lane=lane)
    return events.lane_event(state, project, name, body, "%s %s" % (state, lane), source)


def requested_event(lane, *, node, role, push, isolation, template, spec_sha8, ttl_until,
                    idle_reap_s, on_merged, worktree_owner, by, req_id, clearance_id=""):
    project, name = _split(lane)
    return _event("lane-requested", lane, {
        "project": project, "name": name, "node": node, "role": role, "push": push,
        "isolation": isolation, "template": template, "spec_sha8": spec_sha8,
        "ttl_until": ttl_until, "idle_reap_s": idle_reap_s, "on_merged": on_merged,
        "worktree_owner": worktree_owner, "by": by, "clearance_id": clearance_id,
        "req_id": req_id})


def up_event(lane, *, node, session, path, sha, req_id):
    return _event("lane-up", lane, {"node": node, "session": session, "path": path, "sha": sha,
                                    "req_id": req_id})


def up_failed_event(lane, *, node, step, rule, req_id):
    _one_of("up step", step, UP_FAILED_STEPS)
    return _event("lane-up-failed", lane, {"node": node, "step": step, "rule": rule,
                                           "req_id": req_id})


def hold_event(lane, *, by, reason, until=0, hold_id=None):
    """`until` is epoch seconds, 0 for no expiry. The id is `ev["lane"]["hold_id"]`."""
    _one_of("hold reason", reason, HOLD_REASONS)
    hold_id = hold_id or new_hold_id()
    if not HOLD_ID_RE.fullmatch(hold_id):
        raise ValueError("not a hold id: %r" % (hold_id,))
    return _event("lane-hold", lane, {"hold_id": hold_id, "by": by, "reason": reason,
                                      "until": int(until)})


def unhold_event(lane, *, hold_id, by):
    return _event("lane-unhold", lane, {"hold_id": hold_id, "by": by})


def down_requested_event(lane, *, by, reason):
    if not isinstance(reason, str) or not _SLUG_RE.fullmatch(reason):
        raise ValueError("not a reason slug: %r" % (reason,))
    return _event("lane-down-requested", lane, {"by": by, "reason": reason})


def held_event(lane, *, rule):
    return _event("lane-held", lane, {"rule": rule})


def reaped_event(lane, *, node, freed_bytes, evicted, req_id):
    return _event("lane-reaped", lane, {"node": node, "freed_bytes": freed_bytes,
                                        "evicted": bool(evicted), "req_id": req_id})


def down_failed_event(lane, *, step, rule, req_id):
    _one_of("down step", step, DOWN_FAILED_STEPS)
    return _event("lane-down-failed", lane, {"step": step, "rule": rule, "req_id": req_id})


def observed_event(lane, *, node, rules, session_live, last_commit_ts, stream_mtime, bytes):
    """Written by the lane's runner, so the source is `runner/<node>`."""
    return _event("lane-observed", lane, {
        "node": node, "rules": list(rules), "session_live": bool(session_live),
        "last_commit_ts": last_commit_ts, "stream_mtime": stream_mtime, "bytes": bytes},
        source=events.runner_subject(node))


def drift_event(lane, *, drift_class):
    return _event("lane-drift", lane, {"class": drift_class})


# ----- the fold ---------------------------------------------------------------

def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _mirrored(ev):
    return "origin" in ev or "origin_offset" in ev


def _from_node(ev, node, local_name):
    """True when a node's line is the lane's own node's: by `origin` when mirrored, else by
    `local_name`, the runner the local line names."""
    if not node:
        return False
    return (ev.get("origin") if _mirrored(ev) else local_name) == node


def _source_runner(ev):
    source = ev.get("source")
    if isinstance(source, str) and source.startswith("runner/"):
        return source[len("runner/"):]
    return None


def _new_record(lane, payload, ts):
    project, name = lane.split("/", 1)
    record = {"lane": lane, "project": project, "name": name}
    for key in REQUEST_FIELDS:
        record[key] = payload.get(key)
    if not isinstance(record["node"], str):
        record["node"] = ""
    record.update(state="requested", since=ts, step="", rule="", session=session_name(project, name),
                  path="", sha="", holds=[], observed=None, last_step=None, up_ts=0)
    return record


def _move(record, state, ts, step="", rule=""):
    record.update(state=state, since=ts, step=step, rule=rule)


def _text(value):
    return value if isinstance(value, str) else ""


def _lane_line(records, ev, state):
    payload = ev.get("lane")
    if not isinstance(payload, dict):
        return
    lane = payload.get("lane")
    if not isinstance(lane, str) or not LANE_ID_RE.fullmatch(lane):
        return
    ts = _int(ev.get("ts"))
    record = records.get(lane)

    if state == "lane-observed":
        if record is None or not _from_node(ev, record["node"], _source_runner(ev)):
            return
        if record["observed"] is None or ts >= record["observed"]["ts"]:
            record["observed"] = dict(payload, ts=ts)
        return
    if _mirrored(ev):
        return
    if state == "lane-requested":
        new = _new_record(lane, payload, ts)
        if record is not None:
            new["holds"] = record["holds"]          # a re-request never drops a hold
        records[lane] = new
        return
    if record is None:
        return

    if state == "lane-up":
        _move(record, "running", ts)
        record.update(last_step=None, up_ts=ts)
        for key in ("session", "path", "sha"):
            if _text(payload.get(key)):
                record[key] = payload[key]
    elif state in ("lane-up-failed", "lane-down-failed"):
        # A refused re-`up` fails at `policy` before it writes a `lane-requested`: its line has
        # its own req_id and says nothing about the run this record is.
        if state == "lane-up-failed" and payload.get("req_id") != record["req_id"]:
            return
        step = _text(payload.get("step")) or "unknown"
        _move(record, "failed:" + step, ts, step=step, rule=_text(payload.get("rule")))
    elif state == "lane-hold":
        hold_id = payload.get("hold_id")
        if not isinstance(hold_id, str) or not HOLD_ID_RE.fullmatch(hold_id):
            return
        reason = payload.get("reason")
        # An unreadable reason or expiry still holds: a hold errs toward keeping the lane.
        record["holds"] = [h for h in record["holds"] if h["hold_id"] != hold_id] + [{
            "hold_id": hold_id, "by": _text(payload.get("by")),
            "reason": reason if reason in HOLD_REASONS else "other",
            "until": max(0, _int(payload.get("until"))), "ts": ts}]
    elif state == "lane-unhold":
        record["holds"] = [h for h in record["holds"] if h["hold_id"] != payload.get("hold_id")]
    elif state == "lane-down-requested":
        _move(record, "reaping", ts)
        record["last_step"] = "down-requested"
    elif state == "lane-held":
        if record["state"] in ("running", "reaping"):
            _move(record, "running", ts, rule=_text(payload.get("rule")))
            record["last_step"] = None
        else:                                        # a failed lane does not start running
            record["rule"] = _text(payload.get("rule"))
    elif state == "lane-reaped":
        _move(record, "reaped", ts)
        if payload.get("evicted") is True:
            record["last_step"] = "evicted"


def _taking_down(record):
    return record["last_step"] is not None and (
        record["state"] == "reaping" or record["state"].startswith("failed:"))


def _project_line(records, ev, state):
    payload = ev.get("proj")
    if not isinstance(payload, dict) or payload.get("dry"):
        return
    project, name = payload.get("id"), payload.get("name")
    if not isinstance(project, str) or not isinstance(name, str):
        return
    record = records.get(lane_id(project, name))
    if record is None:
        return
    # A local line was written on this machine, by this machine's own runner or conductor.
    if _mirrored(ev) and not _from_node(ev, record["node"], None):
        return
    if state == "project-opened":
        if record["state"] == "requested":
            _move(record, "seeding", _int(ev.get("ts")))
    elif _taking_down(record):
        record["last_step"] = "evicted"


def _session_line(records, ev):
    payload = ev.get("sess")
    if not isinstance(payload, dict):
        return
    for record in records.values():
        if (payload.get("name") == record["session"] and _taking_down(record)
                and record["last_step"] != "evicted"
                and _from_node(ev, record["node"], payload.get("runner"))):
            record["last_step"] = "session-ended"


def _live_holds(holds, now):
    return [h for h in holds if h["until"] == 0 or h["until"] > now]


def fold(lines, now=None):
    """`{lane: record}` from bus lines (str, bytes or parsed dicts) in bus order.

    A record has `lane`, `project`, `name`, the REQUEST_FIELDS, `state`, `since`, `step`, `rule`,
    `session`, `path`, `sha`, `holds` (live at `now`: `{hold_id, by, reason, until, ts}`),
    `observed` (the newest `lane-observed` payload plus `ts`, or None), `last_step` and `up_ts`
    (the time of the `lane-up`, 0 before it; unlike `since` no later state change moves it). Only
    a `lane-requested` creates a record; a `lane-up-failed` counts only with that line's `req_id`.
    A line that cannot be used is skipped.
    """
    records = {}
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        ev = line if isinstance(line, dict) else bus.parse(line)
        if ev is None:
            continue
        state = ev.get("state")
        if not isinstance(state, str):
            continue
        if state in events.LANE_STATES:
            _lane_line(records, ev, state)
        elif state in ("project-opened", "project-evicted"):
            _project_line(records, ev, state)
        elif state == "session-ended":
            _session_line(records, ev)
    now = time.time() if now is None else now
    for record in records.values():
        record["holds"] = _live_holds(record["holds"], now)
    return records


def read(bus_path=None, now=None):
    """`fold` over the bus file, streamed. No bus file is no lanes; any other OSError is raised,
    so that an unreadable bus is never mistaken for one with no holds."""
    try:
        f = open(bus_path or bus.bus_path(), "rb")
    except FileNotFoundError:
        return {}
    with f:
        return fold((line for line in f if any(p in line for p in _PREFILTERS)), now=now)


# ----- questions about records ------------------------------------------------

def blockers(record, now, open_asks=()):
    """Why this lane may not be taken down: `hold:<reason>` per live hold, then `ask`."""
    codes = ["hold:%s" % h["reason"] for h in _live_holds(record.get("holds") or [], now)]
    if open_asks:
        codes.append("ask")
    return codes


def observed_since_up(record):
    """The record's observation if it was taken after the lane-up, else None. One from before
    (or from the same second) may predate the session, so it says nothing about it."""
    observed, up_ts = record.get("observed"), record.get("up_ts")
    return observed if observed and up_ts and observed["ts"] > up_ts else None


def ttl_expired(record, now):
    until = _int(record.get("ttl_until"))
    return until > 0 and now >= until


def live(folded):
    """The lanes in LIVE_STATES."""
    return {lane: r for lane, r in folded.items() if r["state"] in LIVE_STATES}


def counts_by_node(folded):
    """`{node: n}` over the lanes in OCCUPYING_STATES, for `lanepolicy.choose`'s `live_counts`."""
    counts = {}
    for record in folded.values():
        if record["state"] in OCCUPYING_STATES and record["node"]:
            counts[record["node"]] = counts.get(record["node"], 0) + 1
    return counts
