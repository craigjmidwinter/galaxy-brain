"""The host's own session record (fleet RFC 4.1, step S2): stemd's survey -> `session-state`.

Pure: no clock, no bus, no tmux. stemd calls `HostRecords.step(agents, now)` after each survey
with the records it already keeps (`Fleet.agents()`: session, window, pane class, harness,
viewer, pane_pid, created), and appends whatever events come back. Classification is NOT done
here: it is stemd's, from the one classifier module (_stem_classify), as everywhere else.

WHAT IS EMITTED. One `session-state` line per CLASS TRANSITION of an agent pane, in the frozen
E-1 schema (`_stem_liveness.state_liveness`). It is quiet information (QUIET_LIVENESS) and wakes
nobody. Its `project` comes from the placement fold, never from the pane.

LOCAL PAGING (fleet RFC S3, E-3's cut-over). With `paging=True` and the host's placement fold,
the record also raises the 4.1 stuck rule, from `_stem_liveness` and nothing copied: dialog past
15 min on any placed session except `personal`; idle past 15 min on a `loop`; dead or gone on a
`loop` after 5 min (gone unless a session-unplaced came first); working-stale (stemd's own
`stalled` held 60 min) to the owner only, quiet; each episode backs off 30 m, 2 h, 8 h, then
stops. And `session-unowned` once per instance for a live, unplaced agent session. Paging reads
only CONFIRMED classes, so the hold above protects it too, and `dead` is two surveys and 30 s
of no agent before it counts (the review's two-pass rule).

THE HOST SEED (S3). `seed_plan` names the one-time `session-placed` lines (source
`sweep:seed-host`, Amendment 4) for this host's own sessions: the Conductor as project
`conductor`; a session on the personal list as `personal` (the list wins over a project);
a session as the project of its own name only when the name passes PROJECT_RE, it has an
agent pane, and it is a KNOWN project (~/workspace/<name>, or the monorepo's .stem/projects).
Anything else is left unplaced (the seed ruling, Option A with guards). stemd
turns paging on only after the seed's lines are on the bus, so the first paging pass raises no
`session-unowned` for a seeded session.

ANTI-FLAP. A new class must be seen on HOLD_SURVEYS consecutive surveys AND for HOLD_S seconds
before it is emitted. `since` is when it first appeared, not when it was confirmed. A pane that
flaps working -> stalled -> working inside the hold emits nothing (113 retractions paid for
this on `stalled`/`recovered`).

ONE ASYMMETRY (brainstem's ruling, H3): a move INTO a class in FAST_IN (`dialog`) needs only the
HOLD_SURVEYS surveys, with no HOLD_S floor. A pane stopped on a permission prompt is the thing a
person is waiting for, and measured (OPERATOR-KEYSTROKES.md) the 30 s floor made another machine
learn of it after a median 32 s. The surveys still guard it: one dialog frame between working
frames emits nothing. Every other move in (dead, idle, working, gone) and every move OUT of
`dialog` keeps both rules, so a dialog that flickers away and back inside 30 s stays one episode.
`since` is still when the class first appeared, so the stuck page (STUCK_AFTER dialog = 900 s)
counts from the first sighting, exactly as before.

FIRST SIGHTING IS A BASELINE. The first step after stemd starts records every pane silently: a
restart is not news about the sessions. A pane that appears later is emitted once the hold
passes, with prev "new". A pane that leaves is emitted as `gone` once it has been absent for
the same hold.

Class mapping: stemd's `stalled` is `working` (its frozen activity is working-stale's business,
not a class); `never-started` is `dead`; everything else through `_stem_liveness.from_classifier`.
Viewer panes (clients of another session's pane) and rows with no agent window carry no verdict
of their own and are not recorded.
"""
import os
import re

import _stem_liveness as L

SOURCE = "stemd"
AGENT_COMMS = ("claude", "codex")
WALK_CAP = 200                    # processes visited per pane, as worker-panes-poll


def _ps_children():
    """{ppid: [(pid, comm)]} from one `ps` call: the walk's source where there is no /proc
    (macOS, the laptop; review S2 fix item). None when ps cannot be run."""
    import subprocess
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    kids = {}
    for line in out.decode("utf-8", "replace").splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append((int(parts[0]),
                                                       os.path.basename(parts[2].strip())))
    return kids


def agent_under(pid, proc="/proc", ps=None):
    """The agent found under pane_pid: "claude" or "codex" when such a process is pane_pid
    itself or a DESCENDANT of it, False when the walk finds none, None when it could not
    look (bad pid, or neither /proc nor ps). Breadth-first, cap WALK_CAP processes.
    /proc/<pid>/task/*/children where /proc exists, the same walk as the
    worker-panes poll, so a VM and a host agree on `dead` (RFC W-1: never the foreground
    command); otherwise one `ps -A -o pid=,ppid=,comm=` snapshot (macOS). The comm also
    names the harness, so a record never guesses it (review: unknown harness -> unknown)."""
    try:
        root = int(pid)
    except (TypeError, ValueError):
        return None
    if os.path.isdir(proc):
        def comm(x):
            try:
                with open(os.path.join(proc, str(x), "comm"), encoding="utf-8",
                          errors="replace") as f:
                    return f.read().strip()
            except OSError:
                return ""

        def children(x):
            base = os.path.join(proc, str(x), "task")
            out = []
            try:
                tasks = os.listdir(base)
            except OSError:
                return out
            for t in tasks:
                try:
                    with open(os.path.join(base, t, "children"), encoding="utf-8") as f:
                        out += [int(c) for c in f.read().split() if c.isdigit()]
                except OSError:
                    pass
            return out
    else:
        kids = ps() if ps is not None else _ps_children()
        if kids is None:
            return None
        names = {c: n for lst in kids.values() for c, n in lst}

        def comm(x):
            return names.get(x, "")

        def children(x):
            return [c for c, _ in kids.get(x, [])]
    queue, seen = [root], 0
    while queue and seen < WALK_CAP:
        nxt = []
        for x in queue:
            seen += 1
            c = comm(x)
            if c in AGENT_COMMS:
                return c
            nxt += children(x)
        queue = nxt
    return False


HOLD_SURVEYS = 2
HOLD_S = 30
FAST_IN = frozenset(("dialog",))     # classes that skip the HOLD_S floor on the way IN
SEED_SOURCE = L.SEED_HOST_SOURCE
# stem-home's pane label (bin/stem-home ROLE): `conductor` is the Conductor's chat.
CONDUCTOR_ROLE = "conductor"
CONDUCTOR = "conductor"
# WHY a session was seeded (the seed ruling, Option A with guards). Fixed strings:
# `stem-place --list-seed` prints them, so the install note can say why each one was chosen.
WHY_CONDUCTOR = "conductor"
WHY_PERSONAL = "personal-list"
WHY_WORKSPACE = "known-by-workspace-dir"
WHY_STEM_PROJECTS = "known-by-.stem/projects"
# A KNOWN PROJECT is a directory ~/workspace/<name>, or a layer the monorepo declares in its
# committed `.stem/projects` (one path per line; _stem_scope.declared_layers reads it, with
# its refusals). Measured 2026-11-27: brainstem's own repo has no .stem/projects; the
# monorepo ~/workspace/galaxy-brain declares galaxy-brain, brainstem and minds-eye.
WORKSPACE = os.path.expanduser("~/workspace")
STEM_PROJECTS_REPOS = (os.path.join(WORKSPACE, "galaxy-brain"),)


def _declared(repos):
    import _stem_scope as S
    out = set()
    for root in repos or ():
        for layer in S.declared_layers(root)[0]:
            if "/" not in layer:          # a nested layer path is never a session name
                out.add(layer)
    return out


def known_projects(workspace=None, repos=None):
    """known(name) -> the WHY_* a name is a known project for, or None. The name must already
    pass PROJECT_RE, so `<workspace>/<name>` can never leave the workspace. `.stem/projects`
    is read once per call of this function, not per name."""
    workspace = WORKSPACE if workspace is None else workspace
    declared = _declared(STEM_PROJECTS_REPOS if repos is None else repos)

    def known(name):
        if not L._project_ok(name):
            return None
        if os.path.isdir(os.path.join(workspace, name)):
            return WHY_WORKSPACE
        if name in declared:
            return WHY_STEM_PROJECTS
        return None
    return known


def attribute(session, cc_role, host, personal_ok=(), known=None, has_agent=True,
              conductor=CONDUCTOR):
    """(project, kind, why) the host seed places this session with, or None to leave it
    unplaced. The ruling, in order:
    - the Conductor (by name, or by its stem-home label) is project `conductor`, interactive;
    - a session on the personal list is `personal` and NEVER a project: the list wins;
    - a session seeds as the project of its own name, interactive, only when ALL hold: the
      name passes _stem_request.PROJECT_RE (\\Z-anchored, fullmatch); it has an agent pane
      (`has_agent`: an agent process under its pane); and it is a KNOWN project (`known`);
    - anything else stays unplaced (and is told once as session-unowned)."""
    if not isinstance(session, str) or not L._NAME_RE.match(session):
        return None
    if cc_role == CONDUCTOR_ROLE or session == conductor:
        return ("conductor", "interactive", WHY_CONDUCTOR)
    if (host, session) in set(personal_ok):
        return ("personal", "personal", WHY_PERSONAL)
    if not L._project_ok(session) or not has_agent or known is None:
        return None
    why = known(session)
    return (session, "interactive", why) if why else None


def seed_plan(agents, host, placements, seeded, personal_ok=(), now=0, known=None,
              agent_check=None):
    """[(name, session-placed event, why)] for live agent sessions the seed has never placed
    and the fold does not already place. `seeded` holds the session names already seeded.
    `known` defaults to known_projects() (the real dirs); `agent_check` to agent_under (the
    process tree), so a pane with no agent under it never seeds as a project.
    `stem-place --list-seed` prints exactly this list, so what it shows is what is written."""
    out, seen = [], set()
    known = known_projects() if known is None else known
    agent_check = agent_under if agent_check is None else agent_check
    for a in agents or ():
        ses = a.get("session")
        if a.get("viewer") or a.get("pane") in (None, "", "-") or ses in seen:
            continue
        seen.add(ses)
        if ses in seeded or (host, ses) in placements:
            continue
        has_agent = agent_check(a.get("pane_pid")) in AGENT_COMMS
        got = attribute(ses, a.get("cc_role") or "", host, personal_ok, known, has_agent)
        if got is None:
            continue
        out.append((ses, L.placed_event(now, host, ses, got[0], got[1], SEED_SOURCE), got[2]))
    return out


def record_class(pane):
    if pane == "stalled":
        return "working"
    return L.from_classifier(pane)


def _key(rec):
    """(session, pane_id, created) or None when the row cannot be keyed."""
    ses = rec.get("session") or ""
    pane = rec.get("pane_id") or rec.get("window") or ""
    created = str(rec.get("created") or "")
    if not ses or not str(pane).startswith("%") or not created.isdigit():
        return None
    return (ses, pane, created)


class HostRecords(object):
    def __init__(self, host, agent_check=agent_under, told=()):
        self.host = host
        # DEAD IS CONFIRMED BY THE PROCESS TREE (review S2 point 2): a candidate `dead`
        # (never-started, or a fatal footer) is checked for an agent under pane_pid; with
        # one there it is `idle` (a fatal line, composer back) or `unknown` (no footer we
        # know), never dead. The 2-survey hold makes it two passes.
        self.agent_check = agent_check
        self.recs = {}          # key -> {"cls","since","harness","pid","pend", episode fields}
        self.gone = {}          # key -> a gone LOOP still paging (RFC v1.3, R-4)
        self.told = set(told)   # instance ids already told session-unowned (once per instance)
        self.started = False
        self.last_pass = None

    def _harness(self, rec):
        """The harness the PROCESS TREE shows (claude/codex), never a default: unknown
        when no agent is found or the walk could not look (review S2 fix item)."""
        if self.agent_check is None:
            return "unknown"
        found = self.agent_check(rec.get("pid"))
        return found if found in AGENT_COMMS else "unknown"

    def iid(self, key):
        return "%s/%s/%s@%s" % ((self.host,) + tuple(key))

    def _lv(self, now, key, rec, prev, project):
        ses, pane, created = key
        return L.state_liveness(now, host=self.host, session=ses, pane_id=pane,
                                pane_pid=rec.get("pid") or "", created=created, project=project,
                                harness=self._harness(rec), state=rec["cls"],
                                prev=prev, since=rec["since"], source=SOURCE)

    def _event(self, now, key, rec, prev, project=""):
        ses, pane, created = key
        return L.state_event(now, ses, "session %s:%s %s@%s: %s -> %s"
                             % (self.host, ses, pane, created, prev, rec["cls"]),
                             self._lv(now, key, rec, prev, project), SOURCE)

    def _page(self, now, key, rec, place, stale_for, events, doing=False):
        """The stuck rule for one confirmed record; mutates rec's episode fields."""
        reason = L.stuck_reason(rec["cls"], place, doing=doing, working_still_for=stale_for)
        start = rec["since"] if reason != "working-stale" else int(now) - int(stale_for)
        age = L.next_flag(rec, reason, start, now)
        if age is None:
            return
        ses, pane, created = key
        lv = self._lv(now, key, rec, rec["cls"], place["project"])
        lv.update(stuck=reason, age_s=age, flag=rec["flags"],
                  last_flag=rec["flags"] == L.FLAGS_PER_EPISODE)
        events.append(L.liveness_event(
            now, L.KIND_STUCK, place["project"], "session %s:%s %s@%s stuck %d min (%s)"
            % (self.host, ses, pane, created, age // 60, L.STUCK_WHAT[reason]), lv, SOURCE))

    def step(self, agents, now, placements=None, paging=False, doing=()):
        """Events for this survey. The caller appends them in order and calls `commit()`
        only once every append succeeded; until then the tracker's view does not move, so a
        failed append is retried on the next survey. `placements` is the host's
        L.fold_placements() result; `paging` turns the stuck rule and session-unowned on.
        `doing` names the sessions holding an S6 `doing` task: their idle stuck is
        suppressed (the review's OQ-4), their dialog still pages."""
        now = int(now)
        placements = placements or {}
        seen, events, staged, raw = set(), [], {}, {}
        for a in agents or ():
            if a.get("viewer") or a.get("pane") in (None, "", "-"):
                continue
            key = _key(a)
            if key is None:
                continue
            seen.add(key)
            raw[key] = (a.get("pane"), a.get("quiet_for"))
            cls = record_class(a.get("pane"))
            if cls == "dead" and self.agent_check is not None:
                alive = self.agent_check(a.get("pane_pid"))
                if alive:
                    cls = "idle" if a.get("pane") == "dead" else "unknown"
            cur = self.recs.get(key)
            if not self.started:
                staged[key] = {"cls": cls, "since": now, "harness": a.get("harness"),
                               "pid": a.get("pane_pid"), "pend": None}
                continue
            if cur is None:
                cur = {"cls": None, "since": now, "harness": a.get("harness"),
                       "pid": a.get("pane_pid"), "pend": None}
            new = dict(cur, harness=a.get("harness") or cur.get("harness"),
                       pid=a.get("pane_pid") or cur.get("pid"))
            if cls == cur["cls"]:
                new["pend"] = None
            else:
                pend = cur.get("pend")
                if not pend or pend["cls"] != cls:
                    pend = {"cls": cls, "first": now, "n": 0}
                pend = dict(pend, n=pend["n"] + 1)
                new["pend"] = pend
                if pend["n"] >= HOLD_SURVEYS and (cls in FAST_IN or now - pend["first"] >= HOLD_S):
                    prev = cur["cls"] or "new"
                    new.update(cls=cls, since=pend["first"], pend=None,
                               reason=None, flags=0, last_flag_at=None)   # a new episode
                    place = placements.get((self.host, key[0]))
                    events.append(self._event(now, key, new, prev,
                                              place["project"] if place else ""))
            staged[key] = new
        live_sessions = {k[0] for k in seen}
        gone = {k: dict(v) for k, v in self.gone.items() if k not in seen}
        if self.started:
            for key, cur in self.recs.items():
                if key in seen:
                    continue
                pend = cur.get("pend")
                if not pend or pend["cls"] != "gone":
                    pend = {"cls": "gone", "first": now, "n": 0}
                pend = dict(pend, n=pend["n"] + 1)
                if pend["n"] >= HOLD_SURVEYS and now - pend["first"] >= HOLD_S:
                    rec = dict(cur, cls="gone", since=pend["first"], pend=None,
                               reason=None, flags=0, last_flag_at=None)
                    place = placements.get((self.host, key[0]))
                    if cur["cls"] is not None:
                        events.append(self._event(now, key, rec, cur["cls"],
                                                  place["project"] if place else ""))
                    if paging and L.stuck_reason("gone", place) is not None:
                        gone[key] = rec              # a gone loop keeps paging (R-4)
                    continue                         # dropped from the live record
                staged[key] = dict(cur, pend=pend)
        told = set(self.told)
        if paging and self.started:
            for key in sorted(staged):
                rec = staged[key]
                if rec["cls"] is None:
                    continue                         # not confirmed yet
                place = placements.get((self.host, key[0]))
                if not place:
                    rec["reason"] = None
                    iid = self.iid(key)
                    if iid not in told and rec["cls"] not in ("dead", "gone"):
                        told.add(iid)
                        ses, pane, created = key
                        events.append(L.liveness_event(
                            now, L.KIND_UNOWNED, "", "session %s:%s %s@%s has no placement: place "
                            "it with its project (stem-place)" % (self.host, ses, pane, created),
                            self._lv(now, key, rec, rec["cls"], ""), SOURCE))
                    continue
                pane_raw, quiet = raw.get(key, (None, None))
                stale_for = quiet if (rec["cls"] == "working" and pane_raw == "stalled"
                                      and isinstance(quiet, (int, float))
                                      and quiet >= L.STUCK_AFTER["working-stale"]) else None
                self._page(now, key, rec, place, stale_for, events, doing=key[0] in doing)
            for key in sorted(gone):
                rec = gone[key]
                place = placements.get((self.host, key[0]))
                # dropped when the session is back under a new instance, when it was
                # unplaced (a deliberate stop), or when its episode is spent
                if key[0] in live_sessions or L.stuck_reason("gone", place) is None:
                    gone.pop(key)
                    continue
                self._page(now, key, rec, place, None, events)
                if rec.get("flags", 0) >= L.FLAGS_PER_EPISODE:
                    gone.pop(key)
        elif not paging:
            gone = {}
        live_ids = {self.iid(k) for k in staged}
        self._staged = (staged, gone, told & live_ids)
        return events

    def commit(self):
        if hasattr(self, "_staged"):
            self.recs, self.gone, self.told = self._staged
        self.started = True


def host_pass_event(now, hr):
    """One quiet `host-pass` line: ids and counts only (host, how many panes are on the
    record, the classifier's pin), never pane text."""
    import _stem_classify
    lv = {"host": hr.host, "records": len(hr.recs), "classifier": _stem_classify.classifier_sha(full=True),
          "observed_at": int(now), "source": SOURCE}
    return {"ts": int(now), "session": "", "window": "", "state": "host-pass",
            "msg": "host %s: %d pane(s) on the record" % (hr.host, len(hr.recs)), "cwd": "",
            "ntype": "", "source": SOURCE, "last_msg": "", "liveness": lv}


def _no_agent(pid):
    return False                      # selftests never walk the real process table


def selftest():
    import json
    failures = []

    def check(cond, what):
        if not cond:
            failures.append(what)

    def row(ses="alpha", pane="working", pid="100", created="1700000000", pid_=None, **kw):
        r = {"session": ses, "window": kw.pop("window", "%3"), "pane": pane, "harness": "claude",
             "viewer": False, "pane_pid": pid, "created": created}
        r.update(kw)
        return r

    hr = HostRecords("falcon", agent_check=_no_agent)
    t = 1000
    evs = hr.step([row(), row("beta", "prompt-idle", window="%5")], t); hr.commit()
    check(evs == [], ("baseline must be silent", evs))
    # a transition: 2 surveys AND 30 s
    evs = hr.step([row(pane="prompt-idle")], t + 2); hr.commit()
    check(evs == [], ("one survey is not enough", evs))
    evs = hr.step([row(pane="prompt-idle")], t + 4); hr.commit()
    check(evs == [], ("2 surveys but 4 s is not enough", evs))
    evs = hr.step([row(pane="prompt-idle")], t + 33); hr.commit()
    check([(e["session"], e["liveness"]["state"]) for e in evs] == [("alpha", "idle"), ("beta", "gone")],
          ("transition after the hold, and beta (absent since t+2) gone", evs))
    if evs:
        e = evs[0]
        lv = e["liveness"]
        check(e["state"] == L.KIND_STATE and e["source"] == SOURCE and e["session"] == "alpha", e)
        check(set(lv) == set(L.STATE_KEYS), ("frozen E-1 key set", sorted(lv)))
        check(lv["state"] == "idle" and lv["prev"] == "working" and lv["since"] == t + 2, lv)
        check(lv["id"] == "falcon/alpha/%3@1700000000" and lv["instance"] == "%3:100:1700000000", lv)
        check(lv["host"] == "falcon" and lv["project"] == "", lv)
        check(not L.wakes(e), "session-state must be quiet")
        json.dumps(e)
    check(set(k[0] for k in hr.recs) == {"alpha"}, ("beta left the record", hr.recs))
    # flap inside the hold emits nothing: working, stalled(=working), idle for 10 s, working
    hr2 = HostRecords("falcon", agent_check=_no_agent)
    hr2.step([row()], 0); hr2.commit()
    out = []
    for i, p in enumerate(["stalled", "prompt-idle", "prompt-idle", "working", "working"]):
        out += hr2.step([row(pane=p)], 2 * (i + 1)); hr2.commit()
    check(out == [], ("flap emits nothing", out))
    # never-started is dead; viewers and '-' rows are not recorded
    hr3 = HostRecords("falcon", agent_check=_no_agent)
    hr3.step([row(), row("v", "working", window="%9", viewer=True), row("x", "-", window="%8")], 0)
    hr3.commit()
    check(set(k[0] for k in hr3.recs) == {"alpha"}, hr3.recs)
    evs = []
    for s in (2, 40):
        evs += hr3.step([row(pane="never-started")], s); hr3.commit()
    check([e["liveness"]["state"] for e in evs] == ["dead"], evs)
    # a new pane after the baseline: prev "new"; an unkeyable row is skipped
    evs = []
    for s in (50, 90):
        evs += hr3.step([row(pane="never-started"), row("gamma", "dialog", window="%4"),
                         row("bad", "dialog", window="@2")], s); hr3.commit()
    check([(e["session"], e["liveness"]["prev"], e["liveness"]["state"]) for e in evs]
          == [("gamma", "new", "dialog")], evs)
    # gone after the hold
    evs = []
    for s in (100, 140):
        evs += hr3.step([row("gamma", "dialog", window="%4")], s); hr3.commit()
    check([(e["session"], e["liveness"]["state"], e["liveness"]["prev"]) for e in evs]
          == [("alpha", "gone", "dead")], evs)
    check(all(k[0] != "alpha" for k in hr3.recs), "a gone pane leaves the record")
    # a failed append: no commit, so the same transition comes back next survey
    hr4 = HostRecords("falcon", agent_check=_no_agent)
    hr4.step([row()], 0); hr4.commit()
    hr4.step([row(pane="dialog")], 2); hr4.commit()
    first = hr4.step([row(pane="dialog")], 40)          # NOT committed
    again = hr4.step([row(pane="dialog")], 42); hr4.commit()
    check(len(first) == 1 and len(again) == 1 and again[0]["liveness"]["since"] == 2,
          (first, again))
    # an instance change (new created) is a new record; the old one goes
    hr5 = HostRecords("falcon", agent_check=_no_agent)
    hr5.step([row()], 0); hr5.commit()
    evs = []
    for s in (2, 40):
        evs += hr5.step([row(created="1700000500")], s); hr5.commit()
    check(sorted((e["liveness"]["id"], e["liveness"]["state"]) for e in evs)
          == [("falcon/alpha/%3@1700000000", "gone"), ("falcon/alpha/%3@1700000500", "working")],
          evs)
    # DEAD NEEDS NO AGENT UNDER pane_pid (the review's point 2), on a fake /proc
    import tempfile
    import shutil
    d = tempfile.mkdtemp(prefix="hostrec-proc-")
    try:
        def proc(pid, comm, children=()):
            os.makedirs(os.path.join(d, str(pid), "task", str(pid)))
            with open(os.path.join(d, str(pid), "comm"), "w") as f:
                f.write(comm + "\n")
            with open(os.path.join(d, str(pid), "task", str(pid), "children"), "w") as f:
                f.write(" ".join(str(c) for c in children))
        proc(100, "zsh", [101])
        proc(101, "node", [102])
        proc(102, "claude")
        proc(200, "zsh")
        check(agent_under(100, d) == "claude", "claude two levels down is found")
        # NO /proc (macOS, the laptop): one ps snapshot, the same answers
        fake_ps = lambda: {1: [(100, "zsh"), (200, "zsh"), (300, "bash")], 100: [(101, "node")],
                           101: [(102, "claude")], 300: [(301, "codex")]}
        nop = os.path.join(d, "no-proc")
        check(agent_under(100, nop, ps=fake_ps) == "claude", "ps walk finds claude 2 deep")
        check(agent_under(300, nop, ps=fake_ps) == "codex", "ps walk names codex")
        check(agent_under(200, nop, ps=fake_ps) is False, "ps walk: a shell has no agent")
        check(agent_under(200, nop, ps=lambda: None) is None, "no proc and no ps: None")
        check(agent_under(200, d) is False, "a bare shell has no agent")
        check(agent_under("x", d) is None, "a bad pid: None, keep the classifier's verdict")
        hr6 = HostRecords("falcon", agent_check=lambda pid: agent_under(pid, d))
        hr6.step([row(pid="100"), row("s", "working", pid="200", window="%6")], 0); hr6.commit()
        evs = []
        for s in (2, 40):
            evs += hr6.step([row(pane="dead", pid="100"),
                             row("s", "never-started", pid="200", window="%6")], s); hr6.commit()
        check(sorted((e["session"], e["liveness"]["state"]) for e in evs)
              == [("alpha", "idle"), ("s", "dead")], ("fatal footer + live agent is idle; "
                                                       "a shell with no agent is dead", evs))
        check(sorted((e["session"], e["liveness"]["harness"]) for e in evs)
              == [("alpha", "claude"), ("s", "unknown")],
              ("harness from the process tree, unknown when no agent", evs))
    finally:
        shutil.rmtree(d, ignore_errors=True)
    # C1 (review): NO FREE TEXT in a session-state line: the msg is the fixed template over
    # ids/enums, and every liveness value is an id, an enum or an int.
    tmpl = re.compile(r"^session [a-z0-9-]+:[A-Za-z0-9._-]+ %\d+@\d+: [a-z-]+ -> [a-z-]+$")
    for e in evs:
        check(tmpl.match(e["msg"]) is not None, ("msg is the template only", e["msg"]))
        check(set(e) == {"ts", "session", "window", "state", "msg", "cwd", "ntype", "source",
                         "last_msg", "liveness"} and e["last_msg"] == "" and e["cwd"] == "",
              ("no other field carries text", e))
        for k, v in e["liveness"].items():
            check(isinstance(v, int) or (isinstance(v, str) and re.match(r"^[A-Za-z0-9._%@:/-]*$", v)),
                  ("liveness %s is an id/enum/int" % k, v))
    # H3 ASYMMETRIC HOLD (brainstem's ruling): INTO dialog is HOLD_SURVEYS surveys with no HOLD_S
    # floor; every other move, and every move OUT of dialog, keeps both.
    hr6 = HostRecords("falcon", agent_check=_no_agent)
    hr6.step([row()], 0); hr6.commit()
    evs = hr6.step([row(pane="dialog")], 2); hr6.commit()
    check(evs == [], ("(a) one dialog survey is not enough", evs))
    evs = hr6.step([row(pane="dialog")], 5); hr6.commit()
    check([(e["liveness"]["prev"], e["liveness"]["state"], e["liveness"]["since"]) for e in evs]
          == [("working", "dialog", 2)], ("(a) dialog in 2 surveys 3 s apart emits, since = first sighting", evs))
    hr7 = HostRecords("falcon", agent_check=_no_agent)
    hr7.step([row()], 0); hr7.commit()
    out = []
    for t, p in ((2, "dialog"), (4, "working"), (6, "working"), (8, "working"), (100, "working")):
        out += hr7.step([row(pane=p)], t); hr7.commit()
    check(out == [] and [r["cls"] for r in hr7.recs.values()] == ["working"],
          ("(b) one dialog frame between working frames emits nothing", out))
    hr8 = HostRecords("falcon", agent_check=_no_agent)
    hr8.step([row()], 0); hr8.commit()
    out = []
    for t, p in ((2, "dialog"), (4, "dialog"), (6, "working"), (8, "working"), (10, "dialog"),
                 (12, "dialog"), (14, "dialog"), (60, "dialog")):
        out += hr8.step([row(pane=p)], t); hr8.commit()
    check([(e["liveness"]["prev"], e["liveness"]["state"]) for e in out] == [("working", "dialog")]
          and [r["cls"] for r in hr8.recs.values()] == ["dialog"],
          ("(c) dialog -> working -> dialog inside 30 s emits once: OUT keeps the 30 s hold", out))
    # the OUT hold, directly: working for 2 surveys but under 30 s does not leave dialog; at 30 s it does
    hr9 = HostRecords("falcon", agent_check=_no_agent)
    hr9.step([row(pane="dialog")], 0); hr9.commit()
    out = []
    for t in (2, 4, 6, 8):
        out += hr9.step([row(pane="dialog")], t); hr9.commit()
    hr9.step([row(pane="working")], 10); hr9.commit()
    out = hr9.step([row(pane="working")], 12); hr9.commit()
    check(out == [], ("(c2) leaving dialog after 2 surveys but 2 s: still held", out))
    out = hr9.step([row(pane="working")], 41); hr9.commit()
    check([(e["liveness"]["prev"], e["liveness"]["state"]) for e in out] == [("dialog", "working")],
          ("(c2) leaving dialog after 30 s emits", out))
    # every other move IN keeps the floor: idle in 2 surveys 3 s apart does not emit
    hr10 = HostRecords("falcon", agent_check=_no_agent)
    hr10.step([row()], 0); hr10.commit()
    out = hr10.step([row(pane="prompt-idle")], 2) + hr10.step([row(pane="prompt-idle")], 5)
    check(out == [], ("idle in 2 surveys 3 s apart is not emitted (the floor stays)", out))
    check(FAST_IN == frozenset(("dialog",)), ("only dialog is fast", FAST_IN))
    paging_selftest(check, row)
    if failures:
        for f in failures:
            print("FAIL", f)
        raise SystemExit(1)
    return "hostrecords: selftest ok"


def paging_selftest(check, row):
    """S3: the host seed and local paging (fleet RFC 4.1; PLAN-rfc-s3 sections 2 and 3)."""
    import json
    import _stem as C
    H = "falcon"
    # --- attribution and the seed (the review's ruling: Option A, with guards) ----------
    import tempfile
    tmp = tempfile.mkdtemp(prefix="hostrecords-seed-")
    try:
        ws = os.path.join(tmp, "workspace")
        mono = os.path.join(ws, "galaxy-brain")
        for d in ("orchard", "Bad_Dir", "galaxy-brain/.stem"):
            os.makedirs(os.path.join(ws, d))
        with open(os.path.join(mono, ".stem", "projects"), "w") as f:
            f.write("# layers\nminds-eye\nnested/layer\n../escape\n")
        known = known_projects(ws, (mono,))
        check(known("orchard") == WHY_WORKSPACE and known("galaxy-brain") == WHY_WORKSPACE,
              "a ~/workspace/<name> directory is known")
        check(known("minds-eye") == WHY_STEM_PROJECTS, "a layer the monorepo declares is known")
        check(known("stray") is None and known("layer") is None and known("escape") is None,
              "an unknown name, a nested layer's leaf and a refused line are not known")
        check(known("Bad_Dir") is None and known("orchard\n") is None
              and known("..") is None, "PROJECT_RE first: a bad name is never looked up")
        no_mono = known_projects(ws, (os.path.join(tmp, "nowhere"),))
        check(no_mono("minds-eye") is None and no_mono("orchard") == WHY_WORKSPACE,
              "no .stem/projects: only the workspace rule")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    kn = {"orchard": WHY_WORKSPACE, "minds-eye": WHY_STEM_PROJECTS}.get
    check(attribute("conductor", "", H) == ("conductor", "interactive", WHY_CONDUCTOR),
          "the Conductor by name")
    check(attribute("perch", "conductor", H) == ("conductor", "interactive", WHY_CONDUCTOR),
          "or by its label")
    check(attribute("orchard", "", H, known=kn) == ("orchard", "interactive", WHY_WORKSPACE),
          "a known name seeds as its own project, label or not")
    check(attribute("minds-eye", "", H, known=kn) == ("minds-eye", "interactive",
                                                       WHY_STEM_PROJECTS), "known by .stem/projects")
    check(attribute("stray", "main", H, known=kn) is None,
          "an unknown name stays unplaced, even with a project label")
    check(attribute("orchard", "", H, known=kn, has_agent=False) is None,
          "no agent pane: not seeded as a project")
    check(attribute("Harbor", "", H, known=lambda n: WHY_WORKSPACE) is None
          and attribute("or.chard", "", H, known=lambda n: WHY_WORKSPACE) is None,
          "PROJECT_RE refuses a bad name, whatever `known` says")
    check(attribute("zed-sh", "", H, {(H, "zed-sh")}) == ("personal", "personal", WHY_PERSONAL),
          "personal only when on the personal list")
    check(attribute("orchard", "", H, {(H, "orchard")}, known=kn)
          == ("personal", "personal", WHY_PERSONAL), "the personal list WINS over a known project")
    check(attribute("zed-sh", "", "laptop", {(H, "zed-sh")}, known=kn) is None,
          "the list is per host")
    check(SEED_SOURCE in L.PLACEMENT_SOURCES and SEED_SOURCE == "sweep:seed-host",
          "the seed's source is one the fold admits (a rename cannot disable it)")
    agents = [row("conductor", "prompt-idle", window="%4", cc_role="conductor"),
              row("orchard", "working", window="%5"),
              row("clerk-one", "prompt-idle", window="%6"),
              row("zed-sh", "prompt-idle", window="%7"),
              row("minds-eye", "never-started", window="%9", pid="999"),
              row("orchard-v", "working", window="%8", viewer=True)]
    plist = {(H, "zed-sh")}
    ag = (lambda pid: None if str(pid) == "999" else "claude")
    plan = seed_plan(agents, H, {}, set(), plist, now=5, known=kn, agent_check=ag)
    check([(n, e["place"]["project"], e["place"]["kind"], e["source"], w) for n, e, w in plan]
          == [("conductor", "conductor", "interactive", SEED_SOURCE, WHY_CONDUCTOR),
              ("orchard", "orchard", "interactive", SEED_SOURCE, WHY_WORKSPACE),
              ("zed-sh", "personal", "personal", SEED_SOURCE, WHY_PERSONAL)], plan)
    pl = L.fold_placements([json.dumps(e) for _, e, _w in plan], personal_ok=plist,
                           local_hosts={H})
    check(sorted(pl) == [(H, "conductor"), (H, "orchard"), (H, "zed-sh")], pl)
    check(seed_plan(agents, H, {}, {"conductor", "orchard", "zed-sh"}, plist, 6, kn, ag) == [],
          "once only: a seeded name is never seeded again")
    check(seed_plan(agents, H, pl, set(), plist, 6, kn, ag) == [], "nor one the fold already places")
    ref = {}
    L.fold_placements([json.dumps(e) for _, e, _w in plan], personal_ok=(), local_hosts={H},
                      refused=ref)
    check(ref == {"personal-not-on-list": 1}, ("the fold re-checks personal on read", ref))
    ref = {}
    bad = L.placed_event(1, H, "x", "conductor\n", "loop", "stem-place")
    check(L.fold_placements([json.dumps(bad)], local_hosts={H}, refused=ref) == {}
          and ref == {"malformed-placement": 1}, ("review A10: a trailing newline is refused", ref))
    # --- paging -------------------------------------------------------------------
    def place(kind, ses="alpha", proj="alpha"):
        return {(H, ses): {"host": H, "session": ses, "project": proj, "kind": kind,
                           "logical": "%s/%s" % (proj, ses)}}

    def run(hr, rows_at, t0, t1, every=10, placements=None, paging=True):
        out = []
        for t in range(t0, t1 + 1, every):
            out += hr.step(rows_at(t), t, placements, paging); hr.commit()
        return out

    def stuck(evs):
        return [(e["ts"], e["liveness"]["stuck"], e["liveness"]["flag"]) for e in evs
                if e["state"] == L.KIND_STUCK]

    def fresh(rows, placements, paging=True):
        hr = HostRecords(H)
        hr.step(rows, 0, placements, paging); hr.commit()
        return hr
    # dialog on an interactive placement: stuck at 15 min, then 30 m, 2 h, 8 h, then stops
    hr = fresh([row()], place("interactive"))
    evs = run(hr, lambda t: [row(pane="dialog")], 10, 40000, placements=place("interactive"))
    st = stuck(evs)
    check([x[1:] for x in st] == [("dialog", 1), ("dialog", 2), ("dialog", 3), ("dialog", 4)], st)
    check([x[0] for x in st] == [910, 910 + 1800, 910 + 1800 + 7200, 910 + 1800 + 7200 + 28800], st)
    e = [x for x in evs if x["state"] == L.KIND_STUCK][0]
    check(e["session"] == "alpha" and e["source"] == SOURCE and L.wakes(e) and
          C.quiet_info(e) == "" and C.event_noise(e) is None, ("a dialog stuck flag wakes", e))
    check(e["msg"] == "session falcon:alpha %3@1700000000 stuck 15 min (on a dialog)", e["msg"])
    check(e["liveness"]["project"] == "alpha" and e["liveness"]["last_flag"] is False, e)
    trans = [x for x in evs if x["state"] == L.KIND_STATE]
    check(len(trans) == 1 and trans[0]["liveness"]["project"] == "alpha",
          "the transition carries the placed project")
    # (d) H3: entering dialog early does not move the stuck page. The dialog is first seen at t=3 and
    # emitted at t=6 (2 surveys, no floor); the page counts from the FIRST sighting (STUCK_AFTER dialog
    # 900 s), so it is due at 903, not at 906 (the emit time).
    hr = fresh([row()], place("interactive"))
    evs = run(hr, lambda t: [row(pane="dialog")], 3, 2000, every=3, placements=place("interactive"))
    st = stuck(evs)
    tr = [x for x in evs if x["state"] == L.KIND_STATE]
    check(len(tr) == 1 and tr[0]["ts"] == 6 and tr[0]["liveness"]["since"] == 3,
          ("(d) the dialog transition is emitted at the second survey", [(x["ts"], x["liveness"]["since"]) for x in tr]))
    check(st == [(903, "dialog", 1)], ("(d) the stuck page time is unchanged: 900 s from the first sighting", st))
    # idle: loops only; an interactive pane that finished stays silent
    hr = fresh([row()], place("interactive"))
    check(stuck(run(hr, lambda t: [row(pane="prompt-idle")], 10, 3000,
                    placements=place("interactive"))) == [], "an idle interactive pane is silent")
    hr = fresh([row()], place("loop"))
    st = stuck(run(hr, lambda t: [row(pane="prompt-idle")], 10, 3000, placements=place("loop")))
    check(st == [(910, "idle", 1), (2710, "idle", 2)], ("an idle loop pages at 15 min, then 30 m", st))
    # personal never pages, whatever it sits on
    hr = fresh([row()], place("personal"))
    evs = run(hr, lambda t: [row(pane="dialog")], 10, 5000, placements=place("personal"))
    check(stuck(evs) == [] and not [x for x in evs if x["state"] == L.KIND_UNOWNED],
          "personal: recorded, never stuck, never unowned")
    # dead on a loop: 5 min after the (two-survey, 30 s) confirmed class; not on interactive
    hr = fresh([row()], place("loop"))
    st = stuck(run(hr, lambda t: [row(pane="never-started")], 10, 1000, placements=place("loop")))
    check(st == [(310, "dead", 1)], ("a dead loop pages after 5 min", st))
    hr = fresh([row()], place("interactive"))
    check(stuck(run(hr, lambda t: [row(pane="never-started")], 10, 1000,
                    placements=place("interactive"))) == [], "a dead interactive pane does not")
    hr = fresh([row()], place("loop"))       # one survey with no agent never pages
    check(stuck(run(hr, lambda t: [row(pane="never-started" if t == 20 else "prompt-idle")],
                    10, 60, placements=place("loop"))) == [], "a one-survey blip is not dead")
    # gone on a loop: pages after 5 min; an unplace first is a deliberate stop
    hr = fresh([row()], place("loop"))
    evs = run(hr, lambda t: [row()] if t < 100 else [], 10, 2500, placements=place("loop"))
    st = stuck(evs)
    check(st and st[0][1:] == ("gone", 1) and st[0][0] == 100 + 300, ("a gone loop pages", st))
    hr = fresh([row()], place("loop"))
    evs = run(hr, lambda t: [row()] if t < 100 else [], 10, 200, placements=place("loop"))
    evs += run(hr, lambda t: [], 210, 2500, placements={})          # unplaced, then gone
    check(stuck(evs) == [] and hr.gone == {}, "an unplaced loop's exit never pages")
    hr = fresh([row()], place("loop"))
    evs = run(hr, lambda t: [row()] if t < 100 else ([] if t < 200 else [row(created="1700000900")]),
              10, 2500, placements=place("loop"))
    check(stuck(evs) == [] and hr.gone == {}, "back under a new instance: not gone")
    # working-stale: stemd's own `stalled` held 60 min, owner only and quiet
    hr = fresh([row()], place("interactive"))
    evs = run(hr, lambda t: [row(pane="stalled", quiet_for=t)], 10, 3700,
              placements=place("interactive"))
    st = [x for x in evs if x["state"] == L.KIND_STUCK]
    check(len(st) == 1 and st[0]["liveness"]["stuck"] == "working-stale" and st[0]["ts"] == 3600
          and not L.wakes(st[0]) and C.quiet_info(st[0]) == "working-stale", st)
    check(stuck(run(fresh([row()], place("interactive")), lambda t: [row(quiet_for=t)], 10, 3700,
                    placements=place("interactive"))) == [],
          "a working pane stemd does not call stalled is never working-stale")
    # session-unowned: once per instance, only for a live agent, only while paging
    hr = fresh([row(), row("beta", window="%5")], place("loop"))
    evs = run(hr, lambda t: [row(), row("beta", window="%5")], 10, 600, placements=place("loop"))
    un = [x for x in evs if x["state"] == L.KIND_UNOWNED]
    check(len(un) == 1 and un[0]["msg"] == "session falcon:beta %5@1700000000 has no placement: "
          "place it with its project (stem-place)" and L.wakes(un[0]) and un[0]["session"] == "", un)
    evs = run(hr, lambda t: [row(), row("beta", window="%5", created="1700000700")], 610, 700,
              placements=place("loop"))
    check(len([x for x in evs if x["state"] == L.KIND_UNOWNED]) == 1, "a new instance is told again")
    hr2 = HostRecords(H, told=hr.told)        # a stemd restart keeps the told set
    hr2.step([row(), row("beta", window="%5", created="1700000700")], 800, place("loop"), True)
    hr2.commit()
    check(not [x for x in run(hr2, lambda t: [row(), row("beta", window="%5", created="1700000700")],
                              810, 900, placements=place("loop")) if x["state"] == L.KIND_UNOWNED],
          "told survives a restart")
    hr = fresh([row(pane="never-started")], {})
    check(not [x for x in run(hr, lambda t: [row(pane="never-started")], 10, 100, placements={})
               if x["state"] == L.KIND_UNOWNED], "a dead pane is not an unowned live session")
    hr = fresh([row()], {}, paging=False)
    evs = run(hr, lambda t: [row(pane="dialog")], 10, 5000, placements={}, paging=False)
    check([x["state"] for x in evs] == [L.KIND_STATE], "paging off: the record only (S2)")
    # the first paging pass after the seed raises no unowned for seeded sessions
    hr = HostRecords(H)
    rows0 = [row("conductor", window="%4", cc_role="conductor"), row("orchard", window="%5")]
    hr.step(rows0, 0, {}, False); hr.commit()
    plan = seed_plan(rows0, H, {}, set(), (), 10, kn, lambda pid: "claude")
    pl = L.fold_placements([json.dumps(e) for _, e, _w in plan], local_hosts={H})
    evs = run(hr, lambda t: rows0, 10, 100, placements=pl)
    check(evs == [], ("seeded sessions are not unowned on the first pass", evs))
    # a failed append: the uncommitted page comes back next survey, counted once
    hr = fresh([row()], place("interactive"))
    run(hr, lambda t: [row(pane="dialog")], 10, 900, placements=place("interactive"))
    first = hr.step([row(pane="dialog")], 910, place("interactive"), True)       # NOT committed
    again = hr.step([row(pane="dialog")], 920, place("interactive"), True); hr.commit()
    check(stuck(first) == [(910, "dialog", 1)] and stuck(again) == [(920, "dialog", 1)],
          (first, again))
    # OQ-4 (review): a session holding a `doing` task has its idle stuck suppressed; the
    # task's ladder covers it. Its dialog still pages.
    hr = fresh([row()], place("loop"))
    evs = []
    for t in range(10, 3000, 10):
        evs += hr.step([row(pane="prompt-idle")], t, place("loop"), True, doing={"alpha"})
        hr.commit()
    check(stuck(evs) == [], ("an idle loop holding a doing task is not idle-stuck", stuck(evs)))
    hr = fresh([row()], place("interactive"))
    evs = []
    for t in range(10, 1000, 10):
        evs += hr.step([row(pane="dialog")], t, place("interactive"), True, doing={"alpha"})
        hr.commit()
    check(stuck(evs) == [(910, "dialog", 1)], ("a doing task never hides a dialog", stuck(evs)))
    check(L.stuck_reason("idle", {"kind": "loop"}, doing=True) is None
          and L.stuck_reason("idle", {"kind": "interactive"}, doing=True) is None
          and L.stuck_reason("idle", {"kind": "loop"}) == "idle", "OQ-4 in the one rule")
    # PLACEMENT IS ADVISORY ROUTING (review): a forged stem-place `personal` line for a loop
    # off the list is refused BY THE FOLD, the loop placement stands, and it still pages
    loop_line = L.placed_event(1, H, "alpha", "alpha", "loop", "sweep:seed-host")
    forged = L.placed_event(2, H, "alpha", "alpha", "personal", "stem-place")
    ref, ch = {}, []
    pl = L.fold_placements([json.dumps(loop_line), json.dumps(forged)], personal_ok=(),
                           local_hosts={H}, refused=ref, changes=ch)
    check(ref == {"personal-not-on-list": 1} and pl[(H, "alpha")]["kind"] == "loop" and ch == [],
          ("a forged personal line is refused by the fold, whoever wrote it", ref, pl, ch))
    hr = fresh([row()], pl)
    check(stuck(run(hr, lambda t: [row(pane="prompt-idle")], 10, 1000, placements=pl))
          == [(910, "idle", 1)], "the loop still pages when idle (review probe 10)")
    # PROBE 12: a change of project or kind, or an unplace, is reported for ANY writer;
    # a first placement and a same-values re-place are not
    other = dict(L.placed_event(3, H, "alpha", "harbor", "loop", "stem-place"))
    other["place"]["by"] = "conductor"
    rekind = L.placed_event(4, H, "alpha", "harbor", "interactive", "sweep:seed-host")
    same = L.placed_event(5, H, "alpha", "harbor", "interactive", "stem-place")
    gone_ = L.unplaced_event(6, H, "alpha", "stem-place")
    ch = []
    L.fold_placements([json.dumps(x) for x in (loop_line, other, rekind, same, gone_)],
                      local_hosts={H}, changes=ch)
    check([(c["from"], c["to"], c["source"], c["by"]) for c in ch] == [
        ({"project": "alpha", "kind": "loop"}, {"project": "harbor", "kind": "loop"},
         "stem-place", "conductor"),
        ({"project": "harbor", "kind": "loop"}, {"project": "harbor", "kind": "interactive"},
         "sweep:seed-host", ""),
        ({"project": "harbor", "kind": "interactive"}, None, "stem-place", "stem-place")], ch)
    ev = L.changed_event(7, ch[0], SOURCE)
    check(ev["state"] == "session-placement-changed" and C.quiet_info(ev) == "placement-changed"
          and ev["msg"] == "falcon:alpha placement alpha/loop -> harbor/loop "
          "(by conductor via stem-place)" and ev["place_change"]["host"] == H, ev)
    check(C.quiet_info(dict(ev, place_change=None)) == "", "no payload: not quiet")
    # A10 at the source: PROJECT_RE itself anchors with \Z
    import _stem_request as R
    check(R.PROJECT_RE.match("conductor\n") is None and R.PROJECT_RE.match("conductor"),
          "PROJECT_RE refuses a trailing newline")
