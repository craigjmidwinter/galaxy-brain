"""_stem_sessions — which sessions EXIST, kept as a local index the bus maintains.

The jump-list (`eye pick`, the cockpit) used to learn what exists by asking each
runner, live, every time: an ssh round trip or a 2.5 s HTTP fetch per runner on
the hot path. A runner on another subnet that stalls then both slows the whole
list and drops every one of its sessions from it. Existence is a thing the bus
already says — `session-started` / `session-ended` / `session-refused`, mirrored
from every runner with `origin` — so this folds those into a small file on THIS
machine and the hot path is a file read.

  fold_lines(index, lines, ...)   bus events -> index   (pure; no clock, no I/O)
  refresh(path=None)              incremental fold by byte cursor, persisted
  reconcile(index, answers, now)  correct drift from a runner's own live list
  rows(index, ...)                the stable view consumers read
  fold_focus(lines, current)      the newest `focus` line -> index["focus"] (in refresh's pass)

THE INDEX NEVER ASSERTS DEATH. A session that died without emitting
`session-ended` looks identical to a live one on the bus, and no event will ever
arrive to say otherwise. So `live` is three-valued:

  believed          the bus says started and nothing since says otherwise
  confirmed         a runner's own listing (or tmux, for this machine) had it
  unconfirmed-gone  believed, but a reachable runner's listing did not have it

and `ended` / `refused` are the bus's own word. `unconfirmed-gone` is the repair
for crash-without-end: the consumer drops it from a jump list, the row stays so
the claim stays visible. An UNREACHABLE runner changes nothing — a closed lid is
not evidence of anything.

WHICH BUS. Only the CONDUCTOR mirrors peers' events (CONTRACT §16.28); a runner's
local bus holds its own sessions and nothing else, so folding it alone would show
the laptop just the laptop. A machine with a `conductor.json` is a runner, and
for it the fleet's bus is the conductor's `/api/bus` — a read-only authenticated
LAN GET, folded into the same index through a persisted byte cursor. No
`conductor.json` means this IS the conductor (or has no fabric): the local bus
is the whole fleet and nothing is fetched. Either way a reader never waits on
the network beyond one short, bounded sync.

THIS MACHINE'S OWN SESSIONS ARE NOT ON ANY BUS AS SESSIONS. A cockpit session
here (the conductor, a steward) was made by `stem-open`, not gbd: it never emits
`session-started`, and its events carry a bare name and no `origin`, so neither
rule above can fold it. The conductor's jump list showed every peer and none of
its own sessions until a reconcile happened to run (2026-10-21). So every
refresh also lists THIS machine's tmux, a local exec with no network in it,
and folds that listing as this runner's own word (`fold_local`).

SESSIONS NO RUNNER LISTS: THE ADAPTERS' PANES. The fleet-worker VMs are not runners (no
gbd), and a Windows runner's plain psmux sessions are not gb sessions, so neither ever says
`session-started`. stem-sweep's adapters read their panes instead (_stem_workerpanes:
`adapter:worker-panes` for the VMs, `adapter:win-watch` for the Windows runners) and put a
`session-state` line on the bus at every class transition. Those lines carry `session` = the
PROJECT (often ""), no `origin` and no `fsession/` id; the host and the tmux session are only
inside `liveness`. So the two rules above folded none of them and `eye pick` and the cockpit
never listed a VM session (2026-11-30). `_fold_observed` folds them by `liveness` into rows
whose `source` is `observed`, one per host/session, live while any pane instance of it reads
an agent class. Because the adapter speaks on transitions only (and not at all on its first
pass), a refresh on the machine that runs the adapters also folds their state files
(`fold_observed_state`): the adapters' own current view, read, never written. Neither touches
the bus. A host the adapter has marked `down` is the one exception to "unreachable changes
nothing": its records fold at the outage's start, and past OBS_DOWN_AGE (6 h) its rows go
unconfirmed-gone, because a stopped VM's last read was re-confirmed by every file write. Attribution is _stem_records' rule: an adapter line counts for the host it names only
when it is local (the adapter runs here) or mirrored from that same host.

Reconcile (asking each runner what is live) never runs for a reader: stemd runs it
on a timer, and `stem-sessions --reconcile` runs it by hand.
"""
import json
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402
import _stem_fedbearer as FB  # noqa: E402
import _stem_records as R  # noqa: E402

SCHEMA = "sessions-index/1"
TAIL = 8 * 1024 * 1024            # most bus bytes one refresh folds (the bus was 326 MB, 2026-10-21)
ACTIVITY_WINDOW = 86400           # a session known only by what it said: keep a day
HEAD = 4096                       # bytes hashed to notice the bus was replaced

LIFE = {"session-started": "started", "session-ended": "ended", "session-refused": "refused"}
# Events about a session that say nothing about what it is doing (mirrors stemd's
# FED_NOT_STATE) — they must not make a plain tmux session "recently active".
# stemd's echoes of its own typing come from C.OUTBOUND_ECHO, so a new one
# (send-recheck, 2026-11-05) cannot be missed here (a reviewer's N1 on 95212b8).
NOT_ACTIVITY = (("session-attached", "session-detached") + C.OUTBOUND_ECHO
                + ("keyboard", "pressed", "upload", "channel-projection",
                   "runner-health", "runner-online", "runner-offline", "sweep-tick"))


# THE ADAPTERS' PANES (see the module docstring). The sources are _stem_records'; the state
# files are stem-sweep's WORKER_PANES_STATE and WIN_PANES_STATE, under the state home.
OBSERVED = "observed"                       # a row's `source`: an adapter read its pane
OBS_KINDS = ("session-state", "session-stuck", "session-unowned", "session-unobservable")
OBS_LIVE = ("idle", "working", "dialog", "unknown")    # an agent was in the pane at the last read
OBS_CLASSES = OBS_LIVE + ("dead", "gone")
OBS_STATE_FILES = ("worker-panes.json", "win-panes-state.json")
OBS_STATE_MAX = 2 * 1024 * 1024             # bytes: a bigger file is not the adapter's
OBS_KEEP = 16                               # pane instances remembered per host/session
OBS_FRESH = 120                             # s: a win host read this close to the file's write
OBS_DOWN_AGE = 6 * 3600                     # s: a host the adapter has had `down` this long drops out
_OBS_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
_OBS_INST = re.compile(r"[A-Za-z0-9._%@/-]{1,200}\Z")


def index_path():
    return os.path.join(C.state_home(), "sessions-index.json")


def empty():
    return {"schema": SCHEMA, "offset": 0, "head": "", "at": 0, "reconciled_at": 0,
            "self": "", "sessions": {},
            "remote_offset": 0, "remote_at": 0, "remote_from": "",
            # PROJECT LIFECYCLE (project snooze), folded beside the sessions so
            # `stem-sessions --json` can say which are snoozed without a bus
            # scan. None until the one full lifecycle scan has run (see refresh).
            "projects": None, "projects_at": -1,
            # LAST TURN per THIS machine's session name (fold_turns), for /api/fleet's
            # `last_turn`. None until its one full scan has run, as `projects`.
            "turns": None, "turns_at": -1,
            # THE FOCUS (fold_focus): the newest `focus` line on THIS machine's bus as
            # {session, ts, source}, or None when none has been folded. An added key, so the
            # schema string does not change; /api/focus serves it (eye-contract/1, SC-05).
            "focus": None}


def _split(session):
    """('runner', 'name') for `fsession/<runner>/<name>`, else None."""
    parts = (session or "").split("/")
    if len(parts) == 3 and parts[0] == "fsession" and parts[1] and parts[2]:
        return parts[1], parts[2]
    return None


def _row(runner, name):
    return {"id": "%s/%s" % (runner, name), "name": name, "runner": runner,
            "state": "", "live": "believed", "ts": 0, "kind": "", "project": "",
            "source": "bus", "confirmed_ts": 0}


def fold_lines(index, lines):
    """Apply bus lines to `index` in place. Total: junk lines are skipped.

    TOTAL MEANS WELL-FORMED JSON WITH THE WRONG TYPES TOO (a review of
    c1a91fb). parse_event returns any dict, and `{"state":"x","ts":"abc"}`
    raised here, outside refresh's error handling: save never ran, the cursor
    never moved, and every pass re-read a growing span — any writer of the bus
    could pin it. One bad line now costs that line and nothing else."""
    sessions = index["sessions"]
    for line in lines:
        try:
            _fold_one(sessions, line)
        except (TypeError, ValueError, AttributeError, KeyError):
            continue
    if index.get("projects") is not None:
        import _stem_project as P
        P.fold_projects(lines, index["projects"])   # total: a junk line folds nothing
    return index


# WHAT COUNTS AS A TURN. A hook's own turn-state line (cc-flag.sh / stem-hook: done, working,
# idle, needs_me), or stemd's host record moving a pane between agent classes (`session-state`,
# source stemd: working, idle, dialog). Never tmux's window activity: any repaint resets that.
TURN_HOOK = ("done", "working", "idle", "needs_me")
TURN_CLASSES = ("working", "idle", "dialog")
_TURN_MARK = re.compile(rb'"state": "(done|working|idle|needs_me|session-state)"')


def fold_turns(lines, out=None):
    """{session name: ts of its newest turn line} over bus lines (str or bytes), THIS
    machine's only: a line carrying `origin` was mirrored from a peer and is skipped.
    Newest wins. Pure and total: a line that does not parse folds nothing."""
    out = {} if out is None else out
    for ln in lines:
        if isinstance(ln, bytes):
            if not _TURN_MARK.search(ln):
                continue
            ln = ln.decode("utf-8", "replace")
        elif '"state"' not in ln:
            continue
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("origin"):
            continue
        st, ses, ts = ev.get("state"), ev.get("session"), ev.get("ts")
        if st == "session-state":
            lv = ev.get("liveness")
            if ev.get("source") != "stemd" or not isinstance(lv, dict) \
                    or lv.get("state") not in TURN_CLASSES:
                continue
        elif st not in TURN_HOOK:
            continue
        if not isinstance(ses, str) or not ses or "/" in ses \
                or isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        if int(ts) > out.get(ses, 0):
            out[ses] = int(ts)
    return out


def _focus_value(v):
    """`v` as a focus ({session: non-empty str, ts: int, source: str}), or None when it is not one."""
    if not isinstance(v, dict):
        return None
    ses, ts, src = v.get("session"), v.get("ts"), v.get("source")
    if not isinstance(ses, str) or not ses or isinstance(ts, bool) or not isinstance(ts, int) \
            or not isinstance(src, str):
        return None
    return {"session": ses, "ts": ts, "source": src}


def focus_of(index):
    """The index's focus as a fresh {session, ts, source}, or None (stemd's /api/focus)."""
    return _focus_value(index.get("focus"))


def fold_focus(lines, current=None):
    """The newest `focus` line in `lines` (str or bytes) as {session, ts, source}, or `current`
    when no line is newer. Pure and total: a line that does not parse, or whose session is not a
    non-empty string, whose ts is not a number or whose source is not a string, folds nothing.

    THIS machine's only, as fold_turns: a line carrying `origin` was mirrored from a peer, and a
    peer's mirror pane is not this machine's focus. A line older than `current` never undoes it
    (a replayed tail). A focus naming a session that has since ended is still the focus: what
    to do with it is the reader's call. Written by stem-focus and cockpit-focus; read here only,
    never from the `focus` file they also write."""
    current = _focus_value(current)
    for ln in lines:
        if isinstance(ln, bytes):
            if b'"focus"' not in ln:
                continue
            ln = ln.decode("utf-8", "replace")
        elif '"focus"' not in ln:
            continue
        ev = C.parse_event(ln)
        if ev is None or ev.get("state") != "focus" or ev.get("origin"):
            continue
        ses, ts, src = ev.get("session"), ev.get("ts"), ev.get("source", "")
        if not isinstance(ses, str) or not ses or isinstance(ts, bool) \
                or not isinstance(ts, (int, float)) or not isinstance(src, str):
            continue
        if current is not None and int(ts) < current["ts"]:
            continue
        current = {"session": ses, "ts": int(ts), "source": src}
    return current


def selftest_focus():
    """fold_focus and its place in refresh() (SC-05): no line gives None; two give the newer; a
    focus naming a session that later ended is still returned; a malformed line is skipped; a
    mirrored line is not this machine's; an older line never undoes a newer one; and refresh()
    carries the focus across passes and into document(). Raises AssertionError."""
    import shutil

    def fl(ts, ses, src="stem-focus", **kw):
        return json.dumps(dict({"ts": ts, "session": ses, "state": "focus", "source": src}, **kw))
    assert fold_focus([]) is None
    assert fold_focus(['{"ts": 1, "session": "a", "state": "working"}']) is None
    got = fold_focus([fl(100, "alpha"), fl(200, "beta", "cockpit-focus")])
    assert got == {"session": "beta", "ts": 200, "source": "cockpit-focus"}, got
    assert fold_focus([fl(200, "beta"), fl(100, "alpha")])["session"] == "beta", "an older line never wins"
    ended = json.dumps({"ts": 300, "session": "fsession/host-b/beta", "state": "session-ended"})
    assert fold_focus([fl(200, "beta"), ended])["session"] == "beta", "an ended session stays the focus"
    for bad in ("not json", '{"state": "focus"', fl(400, ""), fl(400, 7), fl("400", "x"),
                fl(True, "x"), fl(400, "x", src=9), json.dumps(["focus"]), fl(400, None)):
        assert fold_focus([fl(200, "beta"), bad])["session"] == "beta", bad
    assert fold_focus([fl(200, "beta"), fl(500, "peer", origin="host-b")])["session"] == "beta", \
        "a mirrored focus is a peer's, not this machine's"
    assert fold_focus([fl(250.7, "gamma").encode()]) == {"session": "gamma", "ts": 250, "source": "stem-focus"}
    assert fold_focus([json.dumps({"ts": 9, "session": "s", "state": "focus"})])["source"] == ""
    assert fold_focus([], {"session": "x", "ts": "1", "source": ""}) is None, "a malformed stored focus is none"
    tmp = tempfile.mkdtemp(prefix="stem-sessions-focus-")
    try:
        ev, idx = os.path.join(tmp, "events.jsonl"), os.path.join(tmp, "idx.json")
        with open(ev, "w", encoding="utf-8", newline="") as f:
            f.write('{"ts": 1, "session": "a", "state": "working"}\n')
        i = refresh(idx, events=ev)
        assert i["focus"] is None and document(i)["focus"] is None, "no focus line gives null"
        with open(ev, "a", encoding="utf-8", newline="") as f:
            f.write(fl(100, "alpha") + "\n" + fl(200, "beta") + "\n")
        i = refresh(idx, events=ev)
        assert i["focus"] == {"session": "beta", "ts": 200, "source": "stem-focus"}, i["focus"]
        with open(ev, "a", encoding="utf-8", newline="") as f:
            f.write('{"ts": 5, "session": "a", "state": "working"}\n')
        i = refresh(idx, events=ev)
        assert load(idx)["focus"]["session"] == "beta", "the focus survives a pass with no focus line"
        assert document(i)["focus"] == {"session": "beta", "ts": 200, "source": "stem-focus"}
        assert document(i)["schema"] == SCHEMA == "sessions-index/1", "an added key, not a new schema"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read_turns(path=None, limit=None):
    """fold_turns() over the whole bus, streamed, to byte `limit`, as read_projects."""
    out = {}
    pos = 0
    try:
        with open(path or C.events_path(), "rb") as f:
            for ln in f:
                pos += len(ln)
                if limit is not None and pos > limit:
                    break
                if _TURN_MARK.search(ln):
                    fold_turns((ln,), out)
    except OSError:
        pass
    return out


def _fold_one(sessions, line):
    if '"state"' not in line:
        return
    ev = C.parse_event(line)
    if ev is None:
        return
    for field in ("state", "session", "origin"):
        if ev.get(field) is not None and not isinstance(ev.get(field), str):
            return
    raw_ts = ev.get("ts") or 0
    if isinstance(raw_ts, bool) or not isinstance(raw_ts, (int, float)):
        return
    state, ts = ev.get("state") or "", int(raw_ts)
    if state in OBS_KINDS and ev.get("source") in R.ADAPTER_SOURCES:
        _fold_observed(sessions, ev, ts)
        return
    sp = _split(ev.get("session"))
    if sp and state in LIFE:
        runner, name = sp
        row = sessions.setdefault("%s/%s" % (runner, name), _row(runner, name))
        if ts < row["ts"]:
            return                          # a replayed/older line must not undo a newer one
        row["ts"], row["state"] = ts, LIFE[state]
        sess = ev.get("sess") if isinstance(ev.get("sess"), dict) else {}
        if sess.get("kind"):
            row["kind"] = str(sess["kind"])
        labels = sess.get("labels") if isinstance(sess.get("labels"), dict) else {}
        if labels.get("project"):
            row["project"] = str(labels["project"])
        # `started` is a claim to be checked; `ended`/`refused` are the bus's own word.
        row["live"] = "believed" if state == "session-started" else LIFE[state]
        if state != "session-started":
            row["confirmed_ts"] = 0
        return
    # A plain tmux session on another runner: gbd never created it, so it has
    # no lifecycle on the bus. It exists only as "something there spoke lately".
    origin, sess_name = ev.get("origin") or "", ev.get("session") or ""
    if (not sp and origin and sess_name and "/" not in sess_name
            and state and state not in NOT_ACTIVITY):
        key = "%s/%s" % (origin, sess_name)
        row = sessions.get(key)
        if row is None:
            row = sessions.setdefault(key, _row(origin, sess_name))
            row["source"] = "activity"
            row["state"] = state
        if row["source"] == "activity" and ts >= row["ts"]:
            row["ts"], row["state"] = ts, state


def _fold_observed(sessions, ev, ts):
    """One adapter line (`adapter:worker-panes` / `adapter:win-watch`) into its host/session row.
    Total: a line that does not validate folds nothing. Ids, names and classes only."""
    lv = ev.get("liveness")
    if not isinstance(lv, dict):
        return
    host, inst = lv.get("host"), lv.get("id")
    origin = ev.get("origin") or ""
    if origin and origin != host:
        return                              # a mirrored line counts only for its own host
    name = lv.get("session")
    _observe(sessions, host, name, inst, lv.get("state"), ts,
             harness=lv.get("harness"), project=lv.get("project"))


def _observe(sessions, host, name, inst, cls, ts, harness="", project=""):
    """Record pane instance `inst` of host/name as class `cls` at `ts`, then settle the row."""
    if not (isinstance(host, str) and _OBS_NAME.match(host) and isinstance(name, str)
            and _OBS_NAME.match(name) and isinstance(inst, str) and _OBS_INST.match(inst)
            and cls in OBS_CLASSES):
        return False
    key = "%s/%s" % (host, name)
    row = sessions.get(key)
    if row is None:
        row = sessions[key] = _row(host, name)
        row["source"] = OBSERVED
    elif row["source"] == "activity":
        row["source"] = OBSERVED            # an adapter's read outranks "it spoke lately"
    obs = row.get("obs") if isinstance(row.get("obs"), dict) else {}
    cur = obs.get(inst)
    if isinstance(cur, list) and len(cur) == 2 and isinstance(cur[1], int) and cur[1] > ts:
        return False                        # an older line arriving late never wins
    if cur == [cls, ts]:
        return False
    obs[inst] = [cls, ts]
    if len(obs) > OBS_KEEP:
        for old in sorted(obs, key=lambda k: obs[k][1])[:len(obs) - OBS_KEEP]:
            obs.pop(old)
    row["obs"] = obs
    if harness in ("claude", "codex"):
        row["harness"] = harness
    if isinstance(project, str) and project and _OBS_NAME.match(project):
        row["project"] = project
    _settle_observed(row)
    return True


def _settle_observed(row):
    """`observed` (the newest live instance's class), and for an `observed` row its `live`,
    `state` and `ts`: confirmed while any instance reads an agent class, unconfirmed-gone
    when the panes are there but no agent is (dead), ended when every instance is gone.
    A row the bus's lifecycle owns (`source` bus) keeps its own `live`: the class rides along."""
    obs = [v for v in (row.get("obs") or {}).values() if isinstance(v, list) and len(v) == 2]
    if not obs:
        return
    live = [(t, c) for c, t in obs if c in OBS_LIVE]
    if live:
        row["observed"], live_word = max(live)[1], "confirmed"
    elif any(c == "dead" for c, _t in obs):
        row["observed"], live_word = "dead", "unconfirmed-gone"
    else:
        row["observed"], live_word = "gone", "ended"
    if row["source"] == OBSERVED:
        row["live"], row["state"] = live_word, row["observed"]
        row["ts"] = max(row["ts"], max(t for _c, t in obs))
        row["confirmed_ts"] = row["ts"] if live_word == "confirmed" else 0


def fold_observed_state(index, home=None):
    """Fold the adapters' own state files (stem-sweep's, under the state home) into `index`:
    every record they hold, at the file's mtime, and for each host the file says was READ on
    its last pass, every pane instance of that host it no longer holds is gone. Read only;
    absent, oversized or unreadable files fold nothing. True when a row changed."""
    home = home or C.state_home()
    sessions, changed = index["sessions"], False
    for fname in OBS_STATE_FILES:
        path = os.path.join(home, fname)
        try:
            st = os.stat(path)
            if st.st_size > OBS_STATE_MAX:
                continue
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict) or not isinstance(doc.get("recs"), dict):
            continue
        mt = int(st.st_mtime)
        read = set(h for h in (doc.get("served") or []) if isinstance(h, str))
        for h, at in ((doc.get("read_at") or {}).items()
                      if isinstance(doc.get("read_at"), dict) else ()):
            if isinstance(at, int) and at >= mt - OBS_FRESH:
                read.add(h)
        down = doc.get("down") if isinstance(doc.get("down"), dict) else {}
        read -= set(down)
        dark = {h: _down_since(d) for h, d in down.items()}
        held = {}
        for rid, rec in doc["recs"].items():
            if not isinstance(rec, dict):
                continue
            host, name = rec.get("host"), rec.get("sess_raw") or rec.get("session")
            held.setdefault(host, set()).add(rid)
            # A DOWN HOST'S RECORDS are what the adapter last READ, before the outage: fold them
            # at that time, never at the file's write, or every pass re-confirms a stopped VM.
            at = min(mt, dark[host]) if dark.get(host) else mt
            changed |= bool(_observe(sessions, host, name, rid, rec.get("cls"), at,
                                     harness=rec.get("harness"), project=rec.get("project")))
        # AND ONE DOWN LONG ENOUGH DROPS OUT. The adapter's own `down` is measured (every pass
        # since failed), not a guess from silence, so past OBS_DOWN_AGE its confirmed rows become
        # unconfirmed-gone: off the jump list, still listed with --gone. Its next good read
        # folds a newer time and confirms them again.
        for row in sessions.values():
            since = dark.get(row["runner"])
            if since and mt - since >= OBS_DOWN_AGE and row["source"] == OBSERVED \
                    and row["live"] == "confirmed":
                row["live"], row["confirmed_ts"] = "unconfirmed-gone", 0
                changed = True
        for row in sessions.values():
            if row["runner"] not in read or not isinstance(row.get("obs"), dict):
                continue
            for inst, (cls, t) in list(row["obs"].items()):
                if inst not in held.get(row["runner"], ()) and cls != "gone" and t <= mt:
                    changed |= bool(_observe(sessions, row["runner"], row["name"], inst,
                                             "gone", mt))
    return changed


def _down_since(d):
    """When an adapter's `down` entry says its host was last read: the earlier of its
    `since` and `fail_since`, or a bare int (the older shape); 0 when it says neither."""
    if isinstance(d, dict):
        ts = [t for t in (d.get("since"), d.get("fail_since")) if isinstance(t, int) and t > 0]
        return min(ts) if ts else 0
    return d if isinstance(d, int) and not isinstance(d, bool) and d > 0 else 0


# The bus descriptor refresh() keeps between calls (C.KeptFd: re-opened only when the path names
# another file). Every file it hands out reads from its own position, so callers may share it.
_BUS_FD = C.KeptFd()


def _head_sig(f):
    import hashlib
    f.seek(0)
    return hashlib.sha1(f.read(HEAD)).hexdigest()


def refresh(path=None, tail=TAIL, events=None):
    """The index, brought up to the end of the bus. Persisted; cheap when idle.

    The cursor is a byte offset. If the bus got SHORTER or its head changed
    (`bus-rewritten`), the old offset means nothing: fold again from the tail
    rather than trust it — rows already believed stay, they cost nothing."""
    path = path or index_path()
    index = load(path)
    events = events or C.events_path()
    try:
        size = os.path.getsize(events)
        with _BUS_FD.open(events) as f:
            sig = _head_sig(f)
            start, cold = index["offset"], False
            # A STALE CURSOR IS CAPPED LIKE A COLD ONE (a reviewer's review of
            # c1a91fb): `tail` bounded only the cold start, so a cursor left
            # hundreds of MB behind was read whole — the laptop channel
            # projector's incident, in a stemd thread. Lifecycle lines in the
            # skipped gap are what reconcile repairs, exactly as sync_remote.
            if (size < start or (index["head"] and sig != index["head"]) or start == 0
                    or size - start > tail):
                start, cold = max(0, size - tail), True
            f.seek(start)
            raw = f.read(size - start)
    except OSError:
        return index
    # ONE FULL LIFECYCLE SCAN, on a cold start and once for an index written
    # before `projects` existed. The cold fold reads only `tail` bytes, and a
    # snooze is a state that lasts for days, so the tail alone would forget it.
    # Streamed, lifecycle lines only (_stem_project.read_projects): about 12 s on
    # a 360 MB bus, and never again while the cursor holds.
    # AN OLDER WRITER (a pin before this one, a rollback) advances `offset` and
    # carries `projects` along untouched, so `projects_at` records the offset the
    # lifecycle fold is current to; any other value means it is stale: rescan.
    if cold or index.get("projects") is None or index.get("projects_at") != index["offset"]:
        import _stem_project as P
        # TO `size`, the end this refresh fixed above, not the bus's current end
        # (a reviewer on aa8090c): a line appended during the scan is past the offset
        # this pass records, and folding it now would put the lifecycle state
        # ahead of its own offset, then have the tail re-apply older lines over it.
        index["projects"] = P.read_projects(events, limit=size)
    # THE SAME FOR TURNS, on its own guard: a turn older than the tail still orders the rail.
    if cold or index.get("turns") is None or index.get("turns_at") != index["offset"]:
        index["turns"] = read_turns(events, limit=size)
    skip = 0
    if cold and start:
        nl = raw.find(b"\n")                    # we landed mid-line: drop the fragment
        skip = nl + 1 if nl >= 0 else len(raw)
    body = raw[skip:]
    end = body.rfind(b"\n") + 1                 # never fold (or step over) a half-written line
    lines = C.split_bus(body[:end].decode("utf-8", "replace"))
    fold_lines(index, lines)
    # Turns fold here and not in fold_lines: sync_remote folds the CONDUCTOR's bus through
    # fold_lines, and its origin-less lines are its own sessions, never this machine's.
    fold_turns(lines, index["turns"])
    # THE FOCUS, from the same lines in the same pass (no second scan, and never the `focus`
    # file), and here rather than in fold_lines for the reason turns are: the conductor's
    # origin-less lines that sync_remote folds are its own focus, not this machine's. A cold
    # fold reads only `tail` bytes, so a focus set longer ago than that is not recovered there;
    # the stored one is kept, and an index built cold from nothing says null until the next one.
    index["focus"] = fold_focus(lines, index.get("focus"))
    # `skip` counted, as sync_remote does: without it a cold start mid-file left
    # the cursor short by the dropped fragment, and the next pass re-read it.
    index["offset"], index["head"], index["at"] = start + skip + end, sig, int(time.time())
    index["projects_at"] = index["turns_at"] = index["offset"]
    save(index, path)
    return index


def load_strict(path=None):
    """The index as load() reads it, but RAISING where load() quietly returns empty(): OSError
    when the file is missing or unreadable, ValueError when it is not JSON or not a
    sessions-index/1 index. For a reader that must say "cannot look" rather than "nothing
    there" (stemd's /api/sessions-index and /api/focus: a 503, never an empty list). Reads only."""
    with open(path or index_path(), encoding="utf-8") as f:
        idx = json.load(f)
    if not isinstance(idx, dict) or idx.get("schema") != SCHEMA or not isinstance(idx.get("sessions"), dict):
        raise ValueError("not a %s index" % SCHEMA)
    return dict(empty(), **idx)


def survey_panes(rows):
    """{session name: pane class} out of survey rows (C.survey's, or stemd's fleet rows, which
    carry the same `pane`): what document()'s `panes` takes. A row with no class, or `-`, is left
    out. One rule for `stem-sessions --json` and stemd's /api/sessions-index."""
    return {r["session"]: r["pane"] for r in rows
            if r.get("session") and r.get("pane") and r["pane"] != "-"}


def load(path=None):
    try:
        with open(path or index_path(), encoding="utf-8") as f:
            idx = json.load(f)
        if idx.get("schema") == SCHEMA and isinstance(idx.get("sessions"), dict):
            return dict(empty(), **idx)
    except (OSError, ValueError):
        pass
    return empty()


def save(index, path=None):
    path = path or index_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".sessions-index.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(index, f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)              # never leave a half-written temp file behind
        except OSError:
            pass
        raise


def reconcile(index, answers, now=None):
    """Correct the index from live listings. `answers` is {runner: [names] | None}.

    None means the runner could not be asked: its rows are left exactly as they
    were. A listed name is `confirmed` (and added if the bus never told us — a
    session that started while this machine was offline). A believed row the
    runner did not list becomes `unconfirmed-gone`; an `ended`/`refused` row is
    only revived by a listing, because the runner's own word on what is running
    outranks a bus line that may predate a restart."""
    now = int(now if now is not None else time.time())
    for runner, names in answers.items():
        if names is not None:
            _apply_listing(index["sessions"], runner, names, now)
    index["reconciled_at"] = now
    return index


def _apply_listing(sessions, runner, names, now):
    live = set(names)
    for name in live:
        row = sessions.setdefault("%s/%s" % (runner, name), _row(runner, name))
        row.update(live="confirmed", confirmed_ts=now, state="started")
    for row in sessions.values():
        # An activity row is never demoted for being MISSING from a listing that would not
        # have it (gbd lists gb sessions, not plain tmux) — but one a listing CONFIRMED is
        # demoted when that listing drops it. A runner folds its own sessions' mirrored lines
        # back as activity rows and fold_local confirms them, so without this a session that
        # ended stayed `confirmed` for ACTIVITY_WINDOW, in every confirmed-only jump list (B1).
        # An OBSERVED row is the adapter's word, not this listing's: gbd does not list a VM's
        # sessions or a Windows runner's plain psmux ones, so missing from it proves nothing.
        if row["runner"] == runner and row["name"] not in live and row["source"] != OBSERVED and (
                (row["live"] in ("believed", "confirmed") and row["source"] == "bus")
                or row["live"] == "confirmed"):
            row["live"] = "unconfirmed-gone"


def self_name():
    """This machine's runner name: `<state>/runner-name`, the file stemd's
    fed_self_name reads, else the short hostname (no fabric, no name file)."""
    try:
        with open(os.path.join(C.state_home(), "runner-name"), encoding="utf-8") as f:
            name = f.read().strip()
    except OSError:
        name = ""
    if not name:
        import socket
        name = socket.gethostname().split(".")[0]
    return name


def fold_local(index, names, me, now=None):
    """Fold THIS machine's own listing (`names`, its tmux sessions) in as runner `me`.

    The same correction reconcile makes for one runner, without claiming a fleet
    reconcile happened: `reconciled_at` is left alone. None (no tmux server, no
    tmux) changes nothing, exactly like an unreachable runner."""
    if not me or names is None:
        return index
    _apply_listing(index["sessions"], me, names,
                   int(now if now is not None else time.time()))
    index["self"] = me
    return index


def rows(index, now=None, include_gone=False, include_ended=False):
    """The stable consumer view, newest first. Plain dicts, nothing derived on read."""
    now = int(now if now is not None else time.time())
    out = []
    for row in index["sessions"].values():
        if row["source"] == "activity" and now - row["ts"] > ACTIVITY_WINDOW:
            continue
        if row["live"] in ("ended", "refused") and not include_ended:
            continue
        if row["live"] == "unconfirmed-gone" and not include_gone:
            continue
        r = {k: row[k] for k in ("id", "name", "runner", "state", "live", "ts",
                                  "kind", "project", "source")}
        # ADDITIVE: the adapter's class and harness for a row it read, "" for any other
        r["observed"], r["harness"] = row.get("observed", ""), row.get("harness", "")
        out.append(r)
    out.sort(key=lambda r: (-r["ts"], r["id"]))
    return out


def snoozed_map(index, home=None):
    """{session name: {"project", "since"}} for every session that belongs to a
    snoozed project: the project id, the sessions its snooze event recorded, and
    its registry members where this machine has the registry (the conductor does)."""
    projects = index.get("projects") or {}
    asleep = {pid: rec for pid, rec in projects.items() if rec.get("state") == "snoozed"}
    if not asleep:
        return {}
    try:
        import _stem_project as P
        reg = P.registry(home)
    except Exception:  # noqa: BLE001 - a missing registry narrows the list, never breaks it
        reg = {}
    out = {}
    for pid in sorted(asleep):
        rec = asleep[pid]
        names = {pid}
        for s in rec.get("sessions") or ():
            if isinstance(s, dict) and isinstance(s.get("name"), str):
                names.add(s["name"])
        names.update((reg.get(pid) or {}).get("members") or ())
        for n in names:
            out.setdefault(n, {"project": pid, "since": rec.get("since")})
    return out


def snoozed_names(index, home=None):
    """Every session name that belongs to a snoozed project, sorted (snoozed_map's keys)."""
    return sorted(snoozed_map(index, home))


def document(index, home=None, panes=None, **kw):
    """sessions-index/1, plus `snoozed`: the names a picker hides by default
    (project snooze; eye pick's fast path reads this, not `fab`).

    Every row carries `pane`, an ADDITIVE field of sessions-index/1: the classifier's class for
    the session's agent pane (prompt-idle, working, dialog, stalled, never-started, ...), from
    `panes` ({session name: class}, what `stem-status --no-daemon` reads from tmux), for the
    sessions of THIS machine; "" for any session this machine cannot read (a remote runner's,
    or when no `panes` map was given). A reader that does not know the field ignores it."""
    doc = {"schema": SCHEMA, "at": index.get("at", 0),
           "reconciled_at": index.get("reconciled_at", 0), "self": index.get("self", ""),
           "sessions": rows(index, **kw), "snoozed": snoozed_names(index, home=home),
           # ADDITIVE (SC-05): this machine's focus, {session, ts, source} or null (fold_focus)
           "focus": _focus_value(index.get("focus"))}
    panes = panes or {}
    mine = index.get("self", "")
    for r in doc["sessions"]:
        r["pane"] = panes.get(r["name"], "") if (not mine or r["runner"] == mine) \
            else r.get("observed", "")
    return doc


def listed_names(payload):
    """Live session names out of a gbd `/api/sessions` payload; None if it is not one.

    Ended gb sessions are history, not fleet — the same rule the cockpit's federation
    view applies — so only `live` ones count as the runner vouching for a session."""
    if not isinstance(payload, dict) or not isinstance(payload.get("sessions"), list):
        return None
    return [s["name"] for s in payload["sessions"]
            if isinstance(s, dict) and s.get("name") and s.get("live")]


def gather(runners, fetch, timeout=3.0, self_name="", local=None):
    """{runner: [live names] | None}, asking every runner at once.

    `fetch(runner, path)` is stemd's fed_fetch: (payload, error). The machine
    this runs on is answered by `local` (its tmux session names), because it is
    not in its own runner list and a session of ours that died would otherwise
    stay `believed` forever. A runner that does not answer in `timeout` is None."""
    import threading
    answers = {}

    def one(r):
        try:
            payload, _err = fetch(r, "/api/sessions")
        except Exception:                       # a probe must never take the daemon down
            payload = None
        answers[r["name"]] = listed_names(payload)

    threads = [threading.Thread(target=one, args=(r,), daemon=True) for r in runners]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
    out = {r["name"]: answers.get(r["name"]) for r in runners}
    if self_name and local is not None:
        out[self_name] = list(local)
    return out


def local_tmux_names():
    rc, out = C.tmux(["list-sessions", "-F", "#{session_name}"], timeout=3)
    return [n.strip() for n in out.splitlines() if n.strip()] if rc == 0 else None


def run_reconcile(fetch, runners, self_name, path=None):
    """refresh + reconcile + persist: what stemd's timer and `--reconcile` both do."""
    index = refresh_all(path, force=True)
    index["self"] = self_name or index.get("self", "")
    local = local_tmux_names() if self_name else None
    reconcile(index, gather(runners, fetch, self_name=self_name, local=local))
    save(index, path)
    return index


# ----- the runner path: the conductor's bus, over HTTP ---------------------------

REMOTE_TIMEOUT = 1.5              # a reader-path sync must not hold a popup open
REMOTE_MAX = 16 * 1024 * 1024     # most bytes one sync will read
REMOTE_STALE = 20                 # a reader syncs inline only if the last sync is older
OFFSET_HEADER = "X-Fabric-Bus-Offset"


def gb_state():
    return os.environ.get("GB_STATE") or os.path.expanduser("~/.fabric")


def conductor_path(state=None):
    """Where `conductor.json` is — galaxybrain's `transport.conductor_path`, restated.

    Brainstem is a separate package and a machine may have it without galaxybrain on
    the import path, so this cannot simply import. It mirrors the rule exactly
    (`$GB_CONDUCTOR` / `$FABRIC_CONDUCTOR` override, else `<state>/conductor.json`,
    CONTRACT §16.22) rather than inventing a second one."""
    explicit = os.environ.get("GB_CONDUCTOR") or os.environ.get("FABRIC_CONDUCTOR")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    return os.path.join(state or gb_state(), "conductor.json")


def is_conductor(state=None):
    """True when this machine is the conductor (§16.28: no `conductor.json`).

    Uses `galaxybrain.federation.is_conductor` itself whenever it can be imported, so
    the two can never disagree about which machine this is; falls back to the same
    presence test when it cannot. An explicit `state` (tests) always takes the
    fallback, since galaxybrain's function reads the machine's real one."""
    if state is None:
        try:
            from galaxybrain import federation
            return bool(federation.is_conductor())
        except Exception:
            pass
    return not os.path.exists(conductor_path(state))


def conductor_address(state=None):
    """{host, port} of the conductor when this machine is a RUNNER, else None.
    Reads `conductor.json` for the address only; the token is not kept."""
    if is_conductor(state):
        return None
    state = state or gb_state()
    try:
        with open(conductor_path(state), encoding="utf-8") as f:
            rec = json.load(f)
        host, port = str(rec.get("host") or "").strip(), int(rec.get("port") or 8787)
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return {"host": host, "port": port} if host else None


def conductor_record(state=None):
    """{host, port, token} when this machine is a RUNNER of some conductor, else None.

    Presence of `conductor.json` is the role test (§16.28 — the one federation and
    preflight use), so a machine is never guessed to be a runner from anything else.
    Whether the token may be SENT there is not decided here: conductor_route()
    decides it from the conductor's line in `runners` (OSS blocker #4)."""
    addr = conductor_address(state)
    if addr is None:
        return None
    state = state or gb_state()
    try:
        with open(conductor_path(state), encoding="utf-8") as f:
            rec = json.load(f)
        fp = str(rec.get("fingerprint") or "").strip()
        rec_token = str(rec.get("token") or "").strip()
    except (OSError, ValueError, AttributeError, TypeError):
        fp, rec_token = "", ""

    def shared():
        # the legacy-era token: the record's own, else the shared `token`. Read only when
        # outbound_token falls back to it, which it does only while gb's legacy switch is on.
        if rec_token:
            return rec_token
        try:
            with open(os.path.join(state, "token"), encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    # #4b: this runner's per-node credential for the conductor (peer-creds/<its fingerprint>, the
    # secret gbd presents when it mirrors). The shared token only under the explicit opt-in
    # `legacy-token=1` on the conductor's own runners line (the line conductor_route matches by host).
    legacy = False
    _st, _d, peers = FB.read_runners(os.path.join(state, "runners"))
    for p in peers:
        lab = p["labels"]
        if _same_host(lab.get("host") or lab.get("addr") or lab.get("address") or "", addr["host"]):
            legacy = FB.legacy_opt_in(lab)
            break
    token, _kind, _why = FB.outbound_token(fp, shared, state, legacy=legacy)
    return dict(addr, token=token) if token else None


def _same_host(a, b):
    la, lb = FB.ip_literal(a), FB.ip_literal(b)
    if la is not None or lb is not None:
        return la is not None and la == lb
    return bool(a) and a.lower() == (b or "").lower()


def conductor_route(rec, state=None):
    """The bearer route for path B: the conductor's line in THIS runner's `runners`
    (next to conductor.json), matched by `host=`. No matching line is `not-listed`;
    a line without a `bearer=` label is `not-granted`, and a `paused=` line is `paused`
    (with or without one). Nothing is connected here."""
    state = state or gb_state()
    status, _detail, peers = FB.read_runners(os.path.join(state, "runners"))
    for p in peers:
        lab = p["labels"]
        if _same_host(lab.get("host") or lab.get("addr") or lab.get("address") or "",
                      rec["host"]):
            return FB.bearer_route(p["name"], rec["host"], rec["port"], lab.get(FB.LABEL),
                                   status == "ok", paused=FB.is_paused(lab))
    r = FB.bearer_route("conductor", rec["host"], rec["port"], None)
    r["reason"] = "not-listed"
    return r


# Path B's withheld line. stemd sets both (its own limiter and its bus writer);
# a reader (`stem-sessions`) leaves them None and writes nothing. LAST_FAIL is
# the last fetch-time refusal, for /api/health, cleared by a sync that answers.
WITHHELD = None
EMIT = None
LAST_FAIL = {"reason": ""}


def _withheld(name, reason, got=None):
    if WITHHELD is not None and EMIT is not None and WITHHELD.due(name, reason):
        EMIT(FB.withheld_event(name, reason, got))


def conductor_state(state=None):
    """None on the conductor; else "pinned", "downgraded", "tailnet" or "withheld:<reason>"."""
    addr = conductor_address(state)
    if addr is None:
        return None
    route = conductor_route(addr, state)
    if route["mode"] == "withheld":
        return "withheld:%s" % route["reason"]
    if LAST_FAIL["reason"]:
        return "withheld:%s" % LAST_FAIL["reason"]
    return {"pin": "pinned", FB.TAILNET_HTTP: "tailnet"}.get(route["mode"], "downgraded")


def sync_remote(index, rec, tail=TAIL, timeout=REMOTE_TIMEOUT, get=None, now=None):
    """Fold the conductor's bus (past our cursor) into `index`. True if it answered.

    Cursor rules, each of which exists because a wrong offset here silently replays
    the whole 300 MB bus:
      * the first sync asks the server how big the bus is (/api/health) and starts
        `tail` bytes from the end — never from 0;
      * the server RESETS to 0 when asked for an offset past its end, and says so in
        X-Fabric-Bus-Offset; a served offset that is not the one asked for means the
        bus was replaced, so the body is thrown away unread and the cursor restarts
        from the new tail next time;
      * a body is cut at the last newline, and at the first one when we landed
        mid-line, so a half-written record is never folded or stepped over;
      * a cursor more than `tail` behind jumps to the tail — lifecycle events in the
        gap are lost, which reconcile repairs (`believed` rows are checked).
    Failure of any kind returns False and leaves the index as it was.

    The bearer goes only through FB.bearer_open on the route conductor_route()
    granted: no redirect, no proxy, no DNS for lan-http or tailnet-http, pin
    checked (and for tailnet-http the local address) before any request byte.
    `get` is the seam tests replace; with no route and no `get` nothing is fetched."""
    route = rec.get("route")
    if get is None:
        if not route or route["mode"] == "withheld":
            return False
        base = route["url"]

        def get(url, token, timeout):
            return FB.bearer_open(route, url[len(base):], token, timeout,
                                  accept="application/x-ndjson")
    else:
        base = route["url"] if route and route.get("url") else \
            "http://%s:%d" % (rec["host"], rec["port"])
    now = int(now if now is not None else time.time())
    try:
        h = get(base + "/api/health", rec["token"], timeout)
        try:
            size = int(json.loads(h.read(1 << 20).decode("utf-8", "replace"))["bus"]["size"])
        finally:
            h.close()
        start, cold = index["remote_offset"], False
        if start <= 0 or start > size or size - start > tail:
            start, cold = max(0, size - tail), True
        if start < size:
            r = get("%s/api/bus?from=%d" % (base, start), rec["token"], timeout)
            try:
                served = r.headers.get(OFFSET_HEADER)
                if served is not None and int(served) != start:
                    index["remote_offset"] = 0          # replaced under us: restart from the tail
                    return False
                raw = r.read(REMOTE_MAX + 1)
            finally:
                r.close()
            if len(raw) > REMOTE_MAX:
                index["remote_offset"] = 0
                return False
            skip = 0
            if cold and start:                      # landed mid-line: drop up to the first newline
                nl = raw.find(b"\n")
                skip = nl + 1 if nl >= 0 else len(raw)
            body = raw[skip:]
            end = body.rfind(b"\n") + 1
            fold_lines(index, C.split_bus(body[:end].decode("utf-8", "replace")))
            index["remote_offset"] = start + skip + end
        else:
            index["remote_offset"] = start
        index["remote_at"] = now
        if route:
            LAST_FAIL["reason"] = ""
            if WITHHELD is not None:
                WITHHELD.clear(route["name"])
        return True
    except FB.BearerRefused as e:                   # tls-failed, pin-mismatch, redirect
        LAST_FAIL["reason"] = e.reason
        _withheld(route["name"] if route else "conductor", e.reason, e.got)
        return False
    except Exception:                               # unreachable, 401, bad JSON: keep what we have
        return False


def sync(index, force=False, now=None, **kw):
    """Bring a RUNNER's index up to the conductor's bus; a conductor does nothing here."""
    rec = conductor_record()
    if rec is None:
        return False
    now = int(now if now is not None else time.time())
    if not force and now - index.get("remote_at", 0) < REMOTE_STALE:
        return True
    route = conductor_route(rec)
    if route["mode"] == "withheld":                 # no bearer, so no connection at all
        _withheld(route["name"], route["reason"])
        return False
    return sync_remote(index, dict(rec, route=route), now=now, **kw)


def refresh_all(path=None, force=False, **kw):
    """The reader entry point: local bus, then (on a runner) the conductor's, then
    this machine's own tmux — persisted."""
    index = refresh(path)
    synced = sync(index, force=force, **kw)
    names = local_tmux_names()
    fold_local(index, names, self_name())
    observed = fold_observed_state(index)
    if synced or names is not None or observed:
        save(index, path)
    return index
