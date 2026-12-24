"""Which lanes are idle: the pure half of `stem-lane report`.

Report only. Nothing here or in `stem-lane` closes, ends, types into or removes anything.

A lane's row is one record of gb's lane fold (galaxy-brain/galaxybrain/lanes.py `fold`), read as
`fab lanes --json`. Activity is the newest of real work signals: the runner's observed stream
mtime and last commit, and `working`/`done` lines on the bus. Never placement time, never a
sweep's own lines. What cannot be measured is never a candidate.
"""
import json

# Copied from galaxy-brain/galaxybrain/lanes.py (STALE_S), which brainstem may not import: an
# observation older than this means unobserved or unobservable. A runner re-observes every 900 s.
STALE_S = 2700

WORK_STATES = ("working", "done")
#: Writers whose `working`/`done` lines say nothing about the session's own work.
NOT_WORK_SOURCES = ("stem-place", "stem-project", "stem-status", "stem-lane", "gb-lane")


def _ts(value):
    """A positive epoch number as int, else 0."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 1e12:
        return int(value)
    return 0


def session_of(row):
    """The lane's gb session: the row's `session`, else `<project>--<name>`."""
    s = row.get("session")
    if isinstance(s, str) and s:
        return s
    return "%s--%s" % (row.get("project"), row.get("name"))


def bus_work_times(lines):
    """{session: newest ts} of the bus lines (str or bytes) that are a session's own work.
    Streamed; mirrored lines count."""
    out = {}
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        if '"working"' not in line and '"done"' not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("state") not in WORK_STATES:
            continue
        source = ev.get("source")
        source = source if isinstance(source, str) else ""
        if source.startswith("sweep") or source in NOT_WORK_SOURCES:
            continue
        session, ts = ev.get("session"), _ts(ev.get("ts"))
        if isinstance(session, str) and session and ts > out.get(session, 0):
            out[session] = ts
    return out


def activity(row, bus_times, now):
    """(ts, sources) of the lane's newest work signal, or (None, "unobservable")."""
    obs = row.get("observed")
    if not isinstance(obs, dict) or not _ts(obs.get("ts")) or now - _ts(obs.get("ts")) > STALE_S:
        return None, "unobservable"
    signals = {"stream": _ts(obs.get("stream_mtime")), "commit": _ts(obs.get("last_commit_ts")),
               "bus": _ts(bus_times.get(session_of(row)))}
    newest = max(signals.values())
    if not newest:                 # a fresh observation that measured no work is not "idle forever"
        return None, "unobservable"
    return newest, [k for k, v in signals.items() if v == newest]


def held(row, now):
    """True on any live hold. A hold that cannot be read holds."""
    holds = row.get("holds")
    if holds is None:
        return False
    if not isinstance(holds, list):
        return True
    for h in holds:
        until = h.get("until") if isinstance(h, dict) else None
        if not isinstance(until, (int, float)) or until == 0 or until > now:
            return True
    return False


def verdict(row, activity_ts, now, open_ask_sessions, projects):
    """(candidate, skip code); the first hit wins and "" means candidate.

    `open_ask_sessions` is the set of names that have an open ask: sessions and project ids.
    `projects` is the project-state fold. It is accepted and changes nothing: a project's state
    never shortens the idle window.
    """
    if row.get("state") != "running":
        return False, "not-running"
    if held(row, now):
        return False, "hold"
    if session_of(row) in open_ask_sessions or row.get("project") in open_ask_sessions:
        return False, "ask"
    if activity_ts is None:
        return False, "unobservable"
    window = _ts(row.get("idle_reap_s"))
    if not window or now - activity_ts < window:      # no readable window: never idle
        return False, "active"
    rules = (row.get("observed") or {}).get("rules")
    if not isinstance(rules, list):
        return False, "unsafe:unreadable"
    if rules:
        return False, "unsafe:%s" % rules[0]
    return True, ""
