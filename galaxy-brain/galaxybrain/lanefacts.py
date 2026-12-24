"""Runner-side lane observation: what each working copy on this node looks like now.

`Runner.tick` calls `tick(runner)`. A pass visits every `<work_root>/<project>/<name>` but `_main`
and appends `lane-observed` for a copy whose `(rules, session_live, last_commit_ts)` changed, or
that was last reported `lanes.HEARTBEAT_S` ago. A pass starts at most once per `PASS_S`. One tick
spends at most `budget_s` on it; an unfinished pass keeps its cursor in `<GB_STATE>/lane-facts.json`
and goes on at the next tick.

A copy is looked at in a worker thread, so that one slow git cannot hold the runner's loop: a tick
that runs out of budget leaves the thread running and collects its answer on a later tick.

Observation only: `evict.check` runs with `fetch=False`, and nothing here removes anything.
`tick` never raises.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time

from . import evict, lanes, projects, rehydrate, sessions, state_home

FACTS_FILE = "lane-facts.json"
#: A new pass starts no sooner than this after the last one started.
PASS_S = 300
#: A copy's size on disk is measured again no sooner than this.
BYTES_S = 3600
BUDGET_S = 5
GIT_TIMEOUT_S = 10

_MAIN = "_main"
_CHANGE_KEYS = ("rules", "session_live", "last_commit_ts")
#: `{facts path: document}`: what was read or last written, so a disk that will not take the file
#: does not turn every tick into a new pass.
_docs = {}
#: `{facts path: (lane, thread, box)}`: the one look that outlived its tick.
_inflight = {}


def facts_path():
    return os.path.join(state_home(), FACTS_FILE)


def last_commit_ts(path):
    """The committer time of HEAD, 0 when git cannot say."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
        env.pop(name, None)
    try:
        done = subprocess.run(["git", "log", "-1", "--format=%ct"], cwd=path, env=env,
                              timeout=GIT_TIMEOUT_S, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return int(done.stdout.strip()) if done.returncode == 0 else 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def _inside(cwd, path):
    cwd, path = (os.path.normcase(os.path.realpath(p)) for p in (cwd, path))
    return cwd == path or cwd.startswith(os.path.join(path, ""))


def _records(runner_name):
    """This runner's session records that have not ended."""
    try:
        names = os.listdir(sessions.sessions_dir())
    except OSError:
        return []
    out = []
    for entry in names:
        if not entry.endswith(".json") or entry.startswith("."):
            continue
        try:
            record = sessions._read_record(entry[:-len(".json")])
        except sessions.SessionError:
            continue
        if record and record.get("runner") == runner_name and not record.get("ended_at") \
                and isinstance(record.get("cwd"), str) and record["cwd"]:
            out.append(record)
    return out


def _session_live(records, path):
    for record in records:
        if _inside(record["cwd"], path):
            found = sessions.get_session(record.get("name"))
            # `live` is None when the backend cannot be asked: not evidence the session died.
            if found is not None and found.get("live") is not False:
                return True
    return False


def _copies(state):
    """`[(lane, path)]` for every working copy on this node, sorted by lane."""
    root = rehydrate.work_root(state)
    out = []
    for project in _listdir(root):
        for name in _listdir(os.path.join(root, project)):
            lane = lanes.lane_id(project, name)
            if name == _MAIN or not lanes.LANE_ID_RE.fullmatch(lane):
                continue
            try:
                path = rehydrate.work_path(project, name, state)
            except ValueError:
                continue
            if os.path.isdir(path):
                out.append((lane, path))
    return sorted(out)


def _listdir(path):
    try:
        return os.listdir(path)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _load(path):
    if path not in _docs:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                doc = json.load(handle)
        except (OSError, ValueError):
            doc = None
        if not isinstance(doc, dict) or not isinstance(doc.get("lanes"), dict) \
                or not isinstance(doc.get("cursor"), str) \
                or not isinstance(doc.get("pass_started"), int):
            doc = {"pass_started": 0, "cursor": "", "lanes": {}}
        _docs[path] = doc
    return _docs[path]


def _save(path, doc):
    projects._write_private(path, json.dumps(doc, sort_keys=True).encode("utf-8"))


def _look(box, path, records, size, check, session_live):
    """The worker: everything about one copy that may be slow."""
    try:
        facts = {
            "rules": list(check(path, session_live=None, fetch=False)),
            "session_live": bool(session_live(path) if session_live
                                 else _session_live(records, path)),
            "last_commit_ts": last_commit_ts(path),
        }
        if size is None:
            facts["bytes"] = evict._size(path)
        box["facts"] = facts
    except Exception as exc:                    # noqa: BLE001 - reported by the tick
        box["error"] = type(exc).__name__


def tick(runner, now=None, budget_s=BUDGET_S, clock=time.monotonic, append=None, check=None,
         session_live=None):
    """One runner tick's worth of observation. `append(ev) -> bool` defaults to `runner.emit`,
    `check` to `evict.check`; `session_live(path)` replaces the session-record lookup."""
    try:
        _tick(runner, int(time.time() if now is None else now), budget_s, clock,
              append or runner.emit, check or evict.check, session_live)
    except Exception as exc:                    # noqa: BLE001 - observation never stops the runner
        try:
            runner.log("lane observation failed: %s" % type(exc).__name__)
        except Exception:                       # noqa: BLE001
            pass


def _tick(runner, now, budget_s, clock, append, check, session_live):
    started = clock()
    state = state_home()
    path = facts_path()
    doc = _load(path)
    cursor = doc["cursor"]
    # `open`, not the cursor, marks an unfinished pass: the first copy may be the slow one.
    open_pass = doc.get("open") is True
    if not open_pass and 0 <= now - doc["pass_started"] < PASS_S:
        return
    copies = _copies(state)
    if not open_pass:
        if not copies and not doc["lanes"]:
            return                              # a node without copies writes nothing
        doc["pass_started"] = now
    present = {lane for lane, _ in copies}
    for lane in [lane for lane in doc["lanes"] if lane not in present]:
        del doc["lanes"][lane]
    records = None
    finished = True
    for lane, copy in (c for c in copies if c[0] > cursor):
        remaining = budget_s - (clock() - started)
        if remaining <= 0:
            finished = False
            break
        known = doc["lanes"].get(lane) or {}
        size = known.get("bytes") if 0 <= now - known.get("bytes_at", 0) < BYTES_S else None
        job = _inflight.get(path)
        if job is not None and job[0] != lane:
            if job[1].is_alive():               # never two looks at once
                finished = False
                break
            job = None
        if job is None:
            if records is None:
                records = [] if session_live else _records(runner.name)
            box = {}
            thread = threading.Thread(target=_look, name="lanefacts", daemon=True,
                                      args=(box, copy, records, size, check, session_live))
            thread.start()
            job = _inflight[path] = (lane, thread, box)
        job[1].join(remaining)          # taken before the start: what was left
        if job[1].is_alive():
            finished = False
            break
        del _inflight[path]
        doc["cursor"] = lane
        _report(runner, doc, lane, job[2], size, now, append)
    doc["open"] = not finished
    if finished:
        doc["cursor"] = ""
    try:
        _save(path, doc)
    except OSError as exc:
        runner.log("could not write %s: %s" % (FACTS_FILE, type(exc).__name__))


def _report(runner, doc, lane, box, size, now, append):
    try:
        if "facts" not in box:
            runner.log("could not observe lane %s: %s" % (lane, box.get("error", "unknown")))
            return
        facts = dict(box["facts"])
        entry = doc["lanes"].setdefault(lane, {})
        if "bytes" in facts:
            entry.update(bytes=facts.pop("bytes"), bytes_at=now)
        elif size is not None:
            entry.setdefault("bytes", size)
        emitted = entry.get("emitted")
        if emitted is not None and 0 <= now - emitted < lanes.HEARTBEAT_S \
                and all(entry.get(key) == facts[key] for key in _CHANGE_KEYS):
            return
        project, name = lane.split("/", 1)
        stream = os.path.join(sessions.sessions_dir(),
                              lanes.session_name(project, name) + ".stream")
        try:
            stream_mtime = int(os.path.getmtime(stream))
        except OSError:
            stream_mtime = 0
        event = lanes.observed_event(lane, node=runner.name, stream_mtime=stream_mtime,
                                     bytes=entry.get("bytes", 0), **facts)
        if append(event):
            entry.update(facts, emitted=now)
    except Exception as exc:                    # noqa: BLE001 - one lane never stops the pass
        runner.log("could not report lane %s: %s" % (lane, type(exc).__name__))
