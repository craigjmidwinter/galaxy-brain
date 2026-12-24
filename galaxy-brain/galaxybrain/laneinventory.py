"""Lane drift: where the lane fold, the pinned projects, the key ledger and what the runners see
disagree.

`build` is pure. A row is a lane record of `lanes.fold` plus:

    declared       the pinned project file declares a `kind: lane` session of this name
    project_state  the project's lifecycle state (`active` when no line says otherwise)
    drift          a list of CLASSES, in that order

A lane the fold does not know (a copy a runner reports, or a live key) gets a row with the same
keys: `state` is "", `since` the observation's or key's time, `node` its node, and the request
fields are None.

The fold holds observations only for lanes it knows, so `copy-no-lane` reads the raw lines:
`observations` / `read_observations` collect them.

`drift` is a report: nothing here appends or removes.
"""
from __future__ import annotations

from . import bus, keyledger, lanes, projects

CLASSES = ("running-no-session", "unobserved", "undeclared", "project-not-placing",
           "ttl-expired", "copy-no-lane", "key-no-lane", "lane-no-key")

#: Where `gb lane inventory --emit` keeps what it last saw (`new_drift`'s `current`).
DRIFT_FILE = "lane-drift.json"

#: The key states in which the forge holds, or may still hold, the key (`keyledger.LIVE_STATES`).
_LIVE_KEY_STATES = ("added", "in-use", "revoke-pending", "revoke-failed")


def observations(lines):
    """`{(lane, node): payload plus ts}`, the newest `lane-observed` of each node's copy, from bus
    lines (str, bytes or dicts). A line counts only when the node it names wrote it. Never raises."""
    out = {}
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        ev = line if isinstance(line, dict) else bus.parse(line)
        if not isinstance(ev, dict) or ev.get("state") != "lane-observed":
            continue
        payload, ts = ev.get("lane"), ev.get("ts")
        if not isinstance(payload, dict) or type(ts) is not int:
            continue
        lane, node = payload.get("lane"), payload.get("node")
        if not isinstance(lane, str) or not lanes.LANE_ID_RE.fullmatch(lane) \
                or not isinstance(node, str) or not node:
            continue
        mirrored = "origin" in ev or "origin_offset" in ev
        writer = ev.get("origin") if mirrored else ev.get("source")
        if writer != (node if mirrored else "runner/" + node):
            continue
        if (lane, node) not in out or ts >= out[lane, node]["ts"]:
            out[lane, node] = dict(payload, ts=ts)
    return out


def read_observations(bus_path=None):
    """`observations` over the bus file, streamed. No bus file is none; other OSErrors raise."""
    try:
        handle = open(bus_path or bus.bus_path(), "rb")
    except FileNotFoundError:
        return {}
    with handle:
        return observations(line for line in handle if b'"lane-observed"' in line)


def _blank(lane, node, since, observed):
    project, _, name = lane.partition("/")
    row = dict.fromkeys(lanes.REQUEST_FIELDS)
    row.update(lane=lane, project=project, name=name, node=node, state="", since=since, step="",
               rule="", session=lanes.session_name(project, name), path="", sha="", holds=[],
               observed=observed, last_step=None, up_ts=0)
    return row


def _declared(pf, name):
    return pf is not None and any(
        s.get("kind") == "lane" and s.get("name") == name for s in pf.sessions)


def _places(state_name, pf):
    try:
        return bool(projects.effects(state_name, pf).get("places"))
    except projects.ProjectRefused:
        return False                            # a state nobody can read places nothing


def _live_drift(row, has_key, pf, now):
    found = []
    observed = row["observed"]
    since = row["since"] or 0
    if row["state"] == "running":
        seen = lanes.observed_since_up(row)
        if seen and seen.get("session_live") is False:
            found.append("running-no-session")
        owns = row.get("worktree_owner") in (None, "self", row["name"])
        if owns and now - max(since, observed["ts"] if observed else 0) > lanes.STALE_S:
            found.append("unobserved")
        if row.get("push") == "branch" and not has_key:
            found.append("lane-no-key")
    if not row["declared"]:
        found.append("undeclared")
    if not _places(row["project_state"], pf):
        found.append("project-not-placing")
    if lanes.ttl_expired(row, now):
        found.append("ttl-expired")
    return found


def build(projects, states, lanes_fold, keys_fold, now, observations=None):
    """Rows sorted by `(lane, node)`.

    `projects` is `{project id: pinned ProjectFile}` (`projects.get(pid)[1]`), `states` is
    `projects.read_states()`, `lanes_fold` is `lanes.fold`/`read`, `keys_fold` is
    `keyledger.fold`/`read`, `observations` is what `observations()` returns. No argument is
    changed.
    """
    in_use = {k.get("lane") for k in keys_fold.values() if k.get("state") == "in-use"}
    rows = {}                                   # (lane, node or "" for the fold's) -> row
    found = {}                                  # the same key -> set of classes

    def row_for(lane, node, since, observed):
        record = lanes_fold.get(lane)
        if record is not None and node in (None, record["node"]):
            return (lane, "")
        key = (lane, node or "?")
        if key not in rows:
            rows[key] = _blank(lane, node or "", since, observed)
            found[key] = set()
        return key

    for lane, record in lanes_fold.items():
        rows[lane, ""] = dict(record, holds=list(record.get("holds") or []))
        found[lane, ""] = set()

    for (lane, node), observed in sorted((observations or {}).items()):
        record = lanes_fold.get(lane)
        if record is not None and record["state"] in lanes.LIVE_STATES:
            continue
        # A copy that was removed is no longer reported, so only a fresh report counts.
        if now - observed["ts"] > lanes.STALE_S:
            continue
        if record is not None and node == record["node"] and observed["ts"] < record["since"]:
            continue
        found[row_for(lane, node, observed["ts"], observed)].add("copy-no-lane")

    for _, entry in sorted(keys_fold.items()):
        lane = entry.get("lane")
        if entry.get("state") not in _LIVE_KEY_STATES or not isinstance(lane, str):
            continue
        record = lanes_fold.get(lane)
        if record is not None and record["state"] in lanes.LIVE_STATES:
            continue
        key = (lane, "") if record is not None else None
        if key is None:
            key = next((k for k in rows if k[0] == lane), None) \
                or row_for(lane, entry.get("node"), entry.get("since", 0), None)
        found[key].add("key-no-lane")

    out = []
    for key in sorted(rows):
        row = rows[key]
        pf = projects.get(row["project"])
        row["declared"] = _declared(pf, row["name"])
        row["project_state"] = (states.get(row["project"]) or {}).get("state") or "active"
        if key[1] == "" and row["state"] in lanes.LIVE_STATES:
            found[key].update(_live_drift(row, row["lane"] in in_use, pf, now))
        row["drift"] = [c for c in CLASSES if c in found[key]]
        out.append(row)
    return out


def gather(now, bus_path=None):
    """`build` over this machine's pinned projects and bus. A read that fails raises OSError."""
    path = bus_path or bus.bus_path()
    pinned = {}
    for record in projects.list_all():
        found = projects.get(record["id"])
        if found:
            pinned[record["id"]] = found[1]
    return build(pinned, projects.read_states(path), lanes.read(path, now=now),
                 keyledger.read(path), now, observations=read_observations(path))


def new_drift(rows, previous):
    """`(to_emit, current)`: the `(lane, class)` pairs of `rows` that `previous` did not hold.

    `current` is `{lane: [class, ...]}`, JSON-ready: keep it and pass it back as `previous` (None
    or {} the first time). A class that cleared drops out of it, so it can fire again. A row whose
    lane is not a lane id is left out: no event can name it.
    """
    present = {}
    for row in rows:
        if row["drift"] and lanes.LANE_ID_RE.fullmatch(row["lane"]):
            present.setdefault(row["lane"], set()).update(row["drift"])
    current = {lane: [c for c in CLASSES if c in found] for lane, found in sorted(present.items())}
    seen = previous if isinstance(previous, dict) else {}
    to_emit = [(lane, c) for lane, found in current.items() for c in found
               if c not in (seen.get(lane) or ())]
    return to_emit, current
