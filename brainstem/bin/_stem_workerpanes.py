"""The fix B adapter: fleet-worker VM panes into the session record (fleet RFC S1).

RFC: the fleet operating model RFC of 2026-11-27, draft 3,
sections 4.1 and 6 (the fix B ruling). It is the VMs' interim collector until
they are gb runners (S10), then it retires per VM. Pure: no ssh, no clock, no
bus. stem-sweep runs the read-only poller, hands its records here with the
saved state and the placement fold, and appends the events this returns.

THE WIRE FORMAT (v0) is worker-panes-poll's, one record per tmux pane:
  {vm, session, session_created, window, pane, pane_id, pane_pid, cmd, dead,
   claude, activity_ts, lines, lines_esc, harness?}
`lines` is `capture-pane -p -S -30`, stemd's classification capture. `claude`
is whether an agent process sits under pane_pid in /proc (W-1): `cmd` never
decides liveness. A VM it could not read is {vm, unreachable: true}, plus `backoff: true`
when the poller did not try it at all this pass. When the
poller marks completeness ({vm, complete: true|false}), only complete VMs'
panes count, and the rest are unreachable for the pass (review P-2).

A VM NOT READ is ONE quiet line, never one per pane (2026-12-23). Its records go unknown in the
saved state at the first failed pass, clocks frozen, and the bus gets one `host-not-read` for
the host; the first pass that reads it again restores each record's class in the state and
writes one `host-read-again`, and a pane whose class really changed meanwhile gets its own
`session-state` as usual. Neither wakes. `host-unreachable` wakes, once per episode, after
UNREACHABLE_PAGE_AFTER failed passes of which UNREACHABLE_TRIES really tried the host. The
thresholded hosts (S7, below) keep their per-pane lines.

PRE-CLASSIFIED RECORDS (fleet RFC S7, the Windows runners). The watcher job on a
runner runs _stem_classify itself and sends ids, enums and times only, so its
record has no `lines`: {vm, session, session_created, window, pane_id, pane_pid,
dead, claude (the job's `agent`), harness, cls, classifier_sha, agent_scope, why,
activity_ts}. step() takes it only when `classifier_sha` is one the caller allows
(`allowed_shas`); a record pinned to any other classifier is refused, counted in
the returned state's `refused`, and its host's pass is partial. from_win_panes()
turns fleet-bridge's bridge/win-panes.json into these records plus three per-host
marks: {vm, gated: true} (fleet-bridge held the post back: a quiet host-idle; the
gate reads gb's session list, which says nothing about liveness (SPEC Delta 1, item
5), so no record moves, nothing pages, and nothing goes `gone` on its word),
{vm, watch_stale: true, why} (the runner answered, but its WATCH is stale, its
job ended, or the pass could not be trusted: a PARTIAL pass, which keeps every
class and never counts toward `dead`; 15 min of them raise one watcher-down) and
{vm, unreachable: true, since, connects} (the runner API failing since `since`,
`connects` failures in a row; layered, per review Q2: records go unknown at
thresholds[vm]["unknown_after"] consecutive failed connects, clocks frozen from the
first failure, and host-unreachable pages once, thresholds[vm]["page_after_s"] after
the first failure, instead of after UNREACHABLE_PAGE_AFTER passes). A placed loop
read `unknown (attached)` for 60 min raises a quiet, owner-only
session-unobservable (probe 22).

ATTRIBUTION comes from the poller's host (its ssh target) plus the
placement fold, never from a pane (the review's condition 3). Events carry ids,
classes, ages and fixed phrases only: never pane text.
"""
import os
import re

import _stem as C
import _stem_liveness as L

SOURCE = C.WORKER_PANES_SOURCE           # "adapter:worker-panes"; C's quiet rule pins it
UNREACHABLE_PAGE_AFTER = 3              # failed passes in a row (RFC 4.1, the review's thresholds)
# ... of which at least this many must be passes in which the host was TRIED. A poller that
# marks a pass `backoff: true` did not try the host at all (stem-door-call: an ssh exit 255
# holds the host off for 900 s, three sweep passes), so one failed ssh is ONE try, not the
# three failed passes that used to page it. A poller that never marks backoff: every pass is a try.
UNREACHABLE_TRIES = 2
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
PANE_ID_RE = re.compile(r"%[0-9]{1,6}\Z")
VM_RE = re.compile(r"[a-z0-9-]{1,40}\Z")
HARNESSES = ("claude", "codex")
# S7: the Windows watcher's fold
WIN_SOURCE = "adapter:win-watch"
# THE WINDOWS HOSTS THIS MACHINE SERVES are CONFIG, and the default is EMPTY: S7 widens nothing
# (SPEC probe 6), so a record for any host not listed is refused and counted, and with nothing
# listed every host is "not served". A built-in list would be one fleet's hostnames shipped as an
# allow list to everyone else. Say them in $STEM_WIN_HOSTS (names separated by commas or spaces) or
# in `<state>/win-hosts` (one per line, # comments); examples/our-fleet/win-hosts is one fleet's.
WIN_HOSTS_ENV = "STEM_WIN_HOSTS"
WIN_HOSTS_FILE = "win-hosts"


def win_hosts(home=None):
    """The configured Windows hosts, as a tuple of valid names, in order, without repeats. Read at
    every call, so a changed file or variable takes effect at the next pass."""
    raw = os.environ.get(WIN_HOSTS_ENV)
    if raw is None:
        try:
            with open(os.path.join(home or C.state_home(), WIN_HOSTS_FILE), encoding="utf-8") as f:
                raw = f.read()
        except (OSError, UnicodeError):
            raw = ""
    names = []
    for tok in re.split(r"[,\s]+", "\n".join(line.split("#", 1)[0] for line in raw.splitlines())):
        if tok and NAME_RE.match(tok) and tok not in names:
            names.append(tok)
    return tuple(names)


CLASSIFIER_CLASSES = ("dialog", "working", "dead", "never-started", "prompt-idle", "unknown")
WATCHER_DOWN_AFTER = 900               # partial passes this long raise watcher-down (Delta 2 Q5)
CONNECT_EVERY = 60                     # fleet-bridge's pass: one runner-API connect a minute
CONNECT_SLACK = 2                      # R2: connects allowed beyond one a minute since `since`
CONNECTS_MAX = 100000                  # R2: a count above this is garbled, whatever the clock says
WATCH_FRESH = 150                      # a WATCH older than this at fleet-bridge's pass is stale
BRIDGE_STALE = 5 * 60 + 60             # win-panes.json older than one pass + 60 s: nothing is fresh
SHA_RE = re.compile(r"[0-9a-f]{64}\Z")    # the FULL classifier sha (SPEC-RFC-S7 Delta 3, probe 1)


def _name(s):
    return s if isinstance(s, str) and NAME_RE.match(s) else "?"


def _int(v):
    return v if type(v) is int and v >= 0 else None


def _activity(v):
    """tmux's window_activity, or None. The poller sends 0 when tmux reported
    nothing (review H2 probe), and 0 would read as "quiet since 1970"."""
    v = _int(v)
    return v if v else None


def _pre_classified(rec):
    return isinstance(rec, dict) and "lines" not in rec and "cls" in rec


def valid(rec, allowed_shas=()):
    """A pane record: raw (`lines`, S1) or pre-classified (`cls` from the classifier's
    enum, pinned to a classifier sha in `allowed_shas`, S7)."""
    if not (isinstance(rec, dict) and isinstance(rec.get("vm"), str) and bool(VM_RE.match(rec["vm"]))
            and isinstance(rec.get("pane_id"), str) and bool(PANE_ID_RE.match(rec["pane_id"]))):
        return False
    if isinstance(rec.get("lines"), list):
        return True
    return (_pre_classified(rec) and rec.get("cls") in CLASSIFIER_CLASSES
            and isinstance(rec.get("classifier_sha"), str) and rec["classifier_sha"] in set(allowed_shas))


def record_id(rec):
    """The RFC's session id: <host>/<tmux session>/<pane_id>@<session_created>.
    A recreated session of the same name is a new record (W-3)."""
    return "%s/%s/%s@%s" % (rec["vm"], _name(rec.get("session")), rec["pane_id"],
                            _int(rec.get("session_created")))


def harness_of(rec):
    h = rec.get("harness")
    if h in HARNESSES:
        return h
    return "claude" if rec.get("claude") is True else "unknown"


def classify(rec):
    if rec.get("dead") is True or rec.get("claude") is not True:
        return "dead"
    if not isinstance(rec.get("lines"), list):        # pre-classified on the host (S7)
        if rec.get("why") == "attached":
            return "unknown"                          # never captured: a measurement limit
        cls = L.from_classifier(rec.get("cls"))
        if cls == "dead" and rec.get("agent_scope") == "session":
            # the agent could only be attributed to the session (panes share pane_pid):
            # a shell pane beside it is not a dead agent (design 5, 10 Q3)
            return "unknown"
        return cls
    lines = [l for l in rec["lines"] if isinstance(l, str)]
    h = harness_of(rec)
    return L.from_classifier(C.classify(lines, "codex" if h == "codex" else "claude").state)


def _liveness(st, now, prev=None, **extra):
    out = {"id": st["id"], "host": st["host"], "session": st["session"], "project": st["project"],
           "harness": st["harness"], "state": st["cls"], "since": st["since"],
           "observed_at": int(now), "source": st.get("src", SOURCE)}
    if prev is not None:
        out["prev"] = prev
    out.update(extra)
    return out


def _event(now, kind, project, msg, liveness):
    return {"ts": int(now), "session": project or "", "window": "", "state": kind,
            "msg": msg[:400], "cwd": "", "ntype": "", "source": liveness.get("source", SOURCE),
            "last_msg": "",
            "liveness": liveness}


def _where(st):
    return "%s:%s %s" % (st["host"], st["session"], st["id"].rsplit("/", 1)[-1])


def _maybe_flag(st, cls, place, now, events, stale_for=None):
    """Raise the next session-stuck for this record when its episode is due."""
    reason = L.stuck_reason(cls, place, working_still_for=stale_for)
    start = st["since"] if reason != "working-stale" else st.get("act_since")
    age = L.next_flag(st, reason, start, now)        # the shared episode and backoff
    if age is None:
        return
    events.append(_event(now, L.KIND_STUCK, st["project"], "session %s stuck %d min (%s)"
                         % (_where(st), age // 60, L.STUCK_WHAT[reason]),
                         _liveness(st, now, stuck=reason, age_s=age, flag=st["flags"],
                                   last_flag=st["flags"] == L.FLAGS_PER_EPISODE)))


def _maybe_unobservable(st, rec, cls, place, now, events):
    """Probe 22 (SPEC-RFC-S7 Delta 3): a placed loop that has read `unknown (attached)` for
    UNOBSERVABLE_AFTER continuously raises a quiet, owner-only session-unobservable, on
    the stuck backoff; it never feeds session-stuck. Any other reading ends the episode."""
    if not (cls == "unknown" and rec.get("why") == "attached" and place
            and place.get("kind") == "loop"):
        for k in ("unobs_since", "unobs_flags", "unobs_last"):
            st.pop(k, None)
        return
    since = st.setdefault("unobs_since", int(now))
    flags = st.get("unobs_flags", 0)
    last = st.get("unobs_last")
    age = int(now) - since
    if L.flag_due(age, flags, L.UNOBSERVABLE_AFTER, None if last is None else int(now) - last):
        st["unobs_flags"], st["unobs_last"] = flags + 1, int(now)
        events.append(_event(now, L.KIND_UNOBSERVABLE, st["project"], "session %s has been attached, "
                             "so unobserved, for %d min" % (_where(st), age // 60),
                             _liveness(st, now, age_s=age, flag=flags + 1,
                                       last_flag=flags + 1 == L.FLAGS_PER_EPISODE)))


def step(records, state, now, placements=None, thresholds=None, allowed_shas=(), source=SOURCE):
    """(events, state) for one pass. `placements` is L.fold_placements()'s
    {(host, session): placement}; `state` the saved dict (or {}).

    S7 (pre-classified records, all optional, S1's raw path unchanged without them):
    `thresholds` {host: {"unknown_after": N, "page_after_s": S}} (review Q2, layered:
    5 and 1800 for the Windows runners): that host's records go unknown only once its
    runner API has failed N consecutive connects, and host-unreachable pages once per
    episode S seconds after the first failure, instead of unknown at once and a page
    after UNREACHABLE_PAGE_AFTER passes. The count is the record's `connects`, or, if
    fleet-bridge gave none, one per CONNECT_EVERY seconds since the first failure.
    Clocks are frozen from that first failure (`since`, never earlier than the last pass
    that read the host) however the episode ends. `allowed_shas` are the
    classifier pins a pre-classified record may carry; `source` names the adapter.
    The returned state's `refused` counts this pass's refusals ({reason: n})."""
    placements = placements or {}
    thresholds = thresholds or {}
    state = state or {}
    recs = {k: dict(v) for k, v in (state.get("recs") or {}).items()}
    down = dict(state.get("down") or {})
    partial_ep = dict(state.get("partial") or {})
    first = not state.get("baselined")
    events = []
    refused = {}
    reachable, complete_marks, unreachable = set(), {}, set()
    partial, fail_since, fail_count, gated = {}, {}, {}, set()
    held_off = set()                             # the poller did not try these hosts this pass
    read_at = dict(state.get("read_at") or {})   # thresholded hosts: the last pass that read each
    for rec in records or []:
        if not isinstance(rec, dict) or not isinstance(rec.get("vm"), str) or not VM_RE.match(rec["vm"]):
            continue
        if rec.get("unreachable") is True:
            unreachable.add(rec["vm"])
            if rec.get("backoff") is True:
                held_off.add(rec["vm"])
            if type(rec.get("since")) is int and 0 < rec["since"] <= now:
                fail_since[rec["vm"]] = rec["since"]
            if "connects" in rec:
                if type(rec.get("since")) is int and _connects_ok(rec["connects"], rec["since"], now):
                    fail_count[rec["vm"]] = rec["connects"]
                else:
                    refused["bad-connect-fails"] = refused.get("bad-connect-fails", 0) + 1
        elif rec.get("watch_stale") is True:
            partial.setdefault(rec["vm"], rec.get("why") if isinstance(rec.get("why"), str)
                               and NAME_RE.match(rec["why"]) else "watch-stale")
        elif rec.get("gated") is True:
            gated.add(rec["vm"])                            # a quiet host-idle (design 3)
        elif isinstance(rec.get("complete"), bool):
            complete_marks[rec["vm"]] = rec["complete"]
        elif valid(rec, allowed_shas):
            reachable.add(rec["vm"])
        elif _pre_classified(rec):
            # pinned to a classifier we did not allow: counted, and the host's
            # pass is partial, so its panes are neither trusted nor read as gone
            refused["classifier-sha"] = refused.get("classifier-sha", 0) + 1
            partial.setdefault(rec["vm"], "classifier-sha")
    # a partial or gated pass (S7): the host is neither read nor dark; every class is kept
    for vm in gated - set(partial):
        reachable.discard(vm)
        unreachable.discard(vm)
        complete_marks.pop(vm, None)
        for st in recs.values():             # not a full pass: it breaks a run toward `dead`
            if st["host"] == vm:
                st["dead_seen"] = 0
    for vm in partial:
        reachable.discard(vm)
        unreachable.discard(vm)
        complete_marks.pop(vm, None)
    if complete_marks:                       # P-2: only complete VMs count this pass
        for vm in list(reachable):
            if complete_marks.get(vm) is not True:
                reachable.discard(vm)
                unreachable.add(vm)
        # R-6 (review): a VM read completely with ZERO panes is reachable too. A
        # crashed tmux server takes every session with it; without this, its
        # loops never go `gone` and the one stall that matters most is silent.
        reachable |= {vm for vm, ok in complete_marks.items() if ok is True}
        unreachable |= {vm for vm, ok in complete_marks.items() if not ok}
    unreachable -= reachable
    # An outage (R-2, RFC 4.1's thresholds). S1's VMs: clocks freeze and records go
    # unknown at the FIRST failed pass, and host-unreachable pages only at
    # UNREACHABLE_PAGE_AFTER failed passes in a row (15 min), so a single dropped ssh never
    # wakes anyone. A thresholded host (S7's runners; Q2, layered, review): records go unknown
    # only at thresholds[vm]["unknown_after"] consecutive failed connects, and the page waits
    # until thresholds[vm]["page_after_s"] after the first failure; clocks are frozen from
    # that first failure either way, so a blip that never reached `unknown` still does not
    # count the dark minutes toward stuck.
    for vm in sorted(unreachable):
        th = thresholds.get(vm)
        d = down.get(vm)
        if not isinstance(d, dict):
            d = down[vm] = {"since": int(now), "fails": 0, "paged": False, "unknown": False}
        d["fails"] += 1
        # an episode saved before `tries` existed counted every pass as a try
        d["tries"] = d.get("tries", d["fails"] - 1) + (0 if vm in held_off else 1)
        if vm in fail_since:
            # never earlier than the last pass that READ this host: that pass's clocks are true
            fs = max(fail_since[vm], int(read_at.get(vm) or 0))
            d["fail_since"] = min(fs, d.get("fail_since") or fs)
        first_fail = min(d.get("fail_since", d["since"]), d["since"])
        if th:
            if vm in fail_count:
                connects = fail_count[vm]
            else:
                connects = (int(now) - first_fail) // CONNECT_EVERY + 1
            d["connects"] = max(connects, d.get("connects", 0))
            go_unknown = d["connects"] >= th["unknown_after"]
            due = int(now) - first_fail >= th["page_after_s"]
        else:
            go_unknown = True
            due = d["fails"] >= UNREACHABLE_PAGE_AFTER and d["tries"] >= UNREACHABLE_TRIES
        if go_unknown and d.get("unknown", True) is not True:      # a pre-S7 state was unknown at once
            d["unknown"] = True
            # S1's VMs: ONE quiet host-not-read for the host, never a line per pane (2026-12-23).
            # `quiet` is saved so the end of THIS episode is one line too; an episode opened by
            # older code wrote per-pane lines and is closed per pane, as it was opened.
            quiet = not th
            if quiet:
                d["quiet"] = True
            n = 0
            for st in recs.values():
                if st["host"] == vm and st["cls"] != "unknown":
                    prev = st["cls"]
                    st["frozen_cls"], st["cls"] = prev, "unknown"
                    n += 1
                    if not quiet:
                        events.append(_event(now, L.KIND_STATE, st["project"], "session %s: %s -> unknown "
                                             "(host not read)" % (_where(st), prev), _liveness(st, now, prev)))
            if quiet:
                events.append(_event(now, L.KIND_NOT_READ, "",
                                     "worker VM %s could not be read; its %d pane record(s) are unknown "
                                     "until it is" % (vm, n),
                                     {"host": vm, "source": source, "observed_at": int(now),
                                      "fails": d["fails"], "tries": d["tries"], "records": n}))
        if due and not d["paged"]:
            d["paged"] = True
            if th:
                age = int(now) - first_fail
                events.append(_event(now, L.KIND_UNREACHABLE, "",
                                     "runner %s's API has failed for %d min (%d connects in a row); "
                                     "its sessions are unknown" % (vm, age // 60, d["connects"]),
                                     {"host": vm, "source": source, "observed_at": int(now),
                                      "fails": d["fails"], "connects": d["connects"], "age_s": age}))
            else:
                events.append(_event(now, L.KIND_UNREACHABLE, "",
                                     "worker VM %s could not be read for %d passes; its sessions are unknown"
                                     % (vm, d["fails"]),
                                     {"host": vm, "source": source, "observed_at": int(now),
                                      "fails": d["fails"], "tries": d["tries"]}))
    # watcher-down (S7): partial passes for WATCHER_DOWN_AFTER, once per episode;
    # the first fresh read ends the episode
    for vm, why in sorted(partial.items()):
        p = partial_ep.get(vm)
        if not isinstance(p, dict):
            p = partial_ep[vm] = {"since": int(now), "told": False}
        p["why"] = why
        for st in recs.values():             # `dead` needs 2 FULL passes in a row: a partial one breaks the run
            if st["host"] == vm:
                st["dead_seen"] = 0
        if int(now) - p["since"] >= WATCHER_DOWN_AFTER and not p["told"]:
            p["told"] = True
            age = int(now) - p["since"]
            events.append(_event(now, L.KIND_WATCHER_DOWN, "",
                                 "the watcher job on %s has given no usable WATCH for %d min (%s); "
                                 "its sessions keep their last class" % (vm, age // 60, why),
                                 {"host": vm, "source": source, "observed_at": int(now),
                                  "why": why, "age_s": age}))
    for vm in list(partial_ep):
        if vm in reachable:
            partial_ep.pop(vm)
    # AN ANSWER ENDS AN OUTAGE, not only a full read (the security review N1 on c6611200): a host that
    # answers with a gated or partial pass is not dark, and a `down` entry that outlived its
    # outage hides an answering host's sessions from the session index after 6 h. Its
    # clocks resume and its records leave `unknown` for the class they had; a partial pass
    # still reads nothing as gone (above), and a later failure opens a new episode.
    answered = reachable | gated | set(partial)
    for vm in list(down):
        if vm in answered:
            d = down.pop(vm)
            gap = int(now) - (min(d.get("fail_since", d["since"]), d["since"]) if isinstance(d, dict)
                              else int(d))
            # an episode that went unknown with ONE host-not-read ends with ONE host-read-again: the
            # bus never heard the panes go unknown, so each record's class comes back in the state
            # only, and a pane whose class changed while dark is reported by the read below
            quiet = isinstance(d, dict) and d.get("quiet") is True
            restored = 0
            for st in recs.values():         # clocks were frozen while the host was dark
                if st["host"] == vm:
                    st["since"] += gap
                    if st.get("act_since") is not None:
                        st["act_since"] += gap
                    back = st.pop("frozen_cls", None)
                    if back is not None and st["cls"] == "unknown":
                        st["cls"] = back
                        restored += 1
                        if quiet:
                            continue
                        # R-1: the record leaves `unknown` on the bus too, not only here,
                        # or every fold keeps the session unknown until its next change
                        events.append(_event(now, L.KIND_STATE, st["project"], "session %s: unknown "
                                             "-> %s (host %s again)" % (_where(st), back,
                                                                       "read" if vm in reachable
                                                                       else "answering"),
                                             _liveness(st, now, "unknown")))
            if quiet:
                events.append(_event(now, L.KIND_READ_AGAIN, "",
                                     "worker VM %s %s again after %d failed pass(es); %d pane record(s) "
                                     "back to their last class" % (vm, "read" if vm in reachable
                                                                   else "answering", d["fails"], restored),
                                     {"host": vm, "source": source, "observed_at": int(now),
                                      "fails": d["fails"], "tries": d.get("tries", d["fails"]),
                                      "age_s": max(0, gap), "records": restored}))
    seen, live_names = set(), set()
    for rec in records or []:
        if not valid(rec, allowed_shas) or rec["vm"] not in reachable:
            continue
        rid = record_id(rec)
        seen.add(rid)
        raw, act = classify(rec), _activity(rec.get("activity_ts"))
        host, ses = rec["vm"], _name(rec.get("session"))
        place = placements.get((host, rec.get("session")))
        live_names.add((host, rec.get("session")))
        st = recs.get(rid)
        # R-4: `dead` needs no agent on DEAD_PASSES passes in a row (review). One
        # pass with no agent keeps the class it had (a new pane reads unknown).
        seen_dead = ((st or {}).get("dead_seen", 0) + 1) if raw == "dead" else 0
        if raw == "dead" and seen_dead < L.DEAD_PASSES:
            cls = st["cls"] if st is not None else "unknown"
        else:
            cls = raw
        if st is None:
            # An activity time is evidence only when it is AFTER the session's creation. psmux
            # can report a window_activity that stays at session_created for the session's life,
            # and a record with no session_created cannot be checked: such an `act` neither
            # backdates `since` nor seeds the working-stale clock (both start now).
            created = _int(rec.get("session_created"))
            trusted = act is not None and created is not None and act > created
            since = int(now)
            if cls in ("idle", "dialog") and trusted and act < now:
                since = act                  # tmux's activity proves it has been quiet longer
            st = recs[rid] = {"id": rid, "host": host, "session": ses,
                              "project": place["project"] if place else "",
                              "harness": harness_of(rec), "cls": cls, "since": since,
                              "flags": 0, "reason": None, "act": act,
                              "act_since": min(act, int(now)) if trusted else int(now),
                              "unowned_told": False, "sess_raw": rec.get("session"),
                              "dead_seen": seen_dead}
            if source != SOURCE:
                st["src"] = source
            if not first:
                events.append(_event(now, L.KIND_STATE, st["project"], "session %s is %s (new)"
                                     % (_where(st), cls), _liveness(st, now, "new")))
        else:
            if place and st["project"] != place["project"]:
                st["project"] = place["project"]
            if st["cls"] != cls:
                prev = st["cls"]
                # a class change starts the working-stale clock again too: the quiet before it
                # (an idle hour, then a new turn) is not "working with no output"
                st.update(cls=cls, since=int(now), flags=0, reason=None, act_since=int(now))
                events.append(_event(now, L.KIND_STATE, st["project"], "session %s: %s -> %s"
                                     % (_where(st), prev, cls), _liveness(st, now, prev)))
            if act is not None and act != st.get("act"):
                st["act"], st["act_since"] = act, int(now)
            st["dead_seen"] = seen_dead
        if not place and not st["unowned_told"] and cls != "dead":
            st["unowned_told"] = True
            events.append(_event(now, L.KIND_UNOWNED, "", "session %s has no placement: place it "
                                 "with its project" % _where(st), _liveness(st, now)))
        still = int(now) - st["act_since"] if st.get("act_since") is not None else None
        stale_for = still if (cls == "working" and still is not None
                              and still >= L.STUCK_AFTER["working-stale"]) else None
        _maybe_flag(st, cls, place, now, events, stale_for)
        _maybe_unobservable(st, rec, cls, place, now, events)
    for rid in [r for r, st in recs.items() if r not in seen and st["host"] in reachable]:
        st = recs[rid]
        key = (st["host"], st.get("sess_raw", st["session"]))
        place = placements.get(key)
        if st["cls"] != "gone":
            prev, st["cls"] = st["cls"], "gone"
            events.append(_event(now, L.KIND_STATE, st["project"], "session %s is gone" % _where(st),
                                 _liveness(st, now, prev)))
            st.update(since=int(now), flags=0, reason=None, last_flag_at=None)
        # R-4: a gone LOOP is kept and pages after 5 min, unless it was unplaced
        # first (no placement then), or the same session is back under a new
        # instance, or its episode is spent. Anything else is dropped.
        if key in live_names or L.stuck_reason("gone", place) is None:
            recs.pop(rid)
            continue
        _maybe_flag(st, "gone", place, now, events)
        if st["flags"] >= L.FLAGS_PER_EPISODE:
            recs.pop(rid)
    out = {"recs": recs, "down": down,
           "baselined": bool(state.get("baselined") or reachable or down)}
    if thresholds:
        read_at.update({vm: int(now) for vm in reachable if vm in thresholds})
        out["read_at"] = read_at
    if partial_ep or partial:
        out["partial"] = partial_ep
    if refused:
        out["refused"] = refused
    return events, out


# --- S7: fleet-bridge's bridge/win-panes.json into step() records -----------------
#
# THE FILE (written atomically by fleet-bridge on its every-minute pass, design 7):
#   {"v": 1, "at": <fleet-bridge pass time>,
#    "hosts": {"<WATCH_RUNNERS key>": {"fetched_ok_at": int|null, "connect_fails_since": int|null,
#              "connect_fails": int (consecutive failed runner-API connects; optional; R2: an
#                               int in 0..min(CONNECTS_MAX, minutes since connect_fails_since + 2),
#                               else counted bad-connect-fails and ignored),
#              "watch_at": int|null, "job_state": "running"|"ended"|..., "gated": str|null,
#              "watch": <the job's last WATCH v1 object, validated by fleet-bridge>|null}}}
# The host is the KEY, never the payload (RFC 4.1, the review's condition 3); a payload that
# names a different host is counted. Everything is validated again here as untrusted.

WATCH_PANE_KEYS = ("session", "session_created", "window", "pane_id", "pane_pid", "dead", "agent",
                   "agent_depth", "agent_scope", "harness", "cls", "why", "activity_ts")
WATCH_KEYS = ("v", "at", "classifier_sha", "tmux", "complete", "panes")
WHY_VALUES = ("attached", "capture-failed", "no-agent", "", None)


def _connects_ok(k, since, now):
    """A connect count fleet-bridge could truly have reached since `since` (R2)."""
    return (type(k) is int and 0 <= k <= CONNECTS_MAX
            and k <= max(0, int(now) - since) // CONNECT_EVERY + CONNECT_SLACK)


def _win_pane(host, p, sha):
    """One WATCH pane as a pre-classified step() record, or None."""
    if not isinstance(p, dict) or set(p) - set(WATCH_PANE_KEYS) - {"host"}:
        return None
    ok = (isinstance(p.get("session"), str) and NAME_RE.match(p["session"])
          and type(p.get("session_created")) is int and p["session_created"] > 0
          and type(p.get("window")) is int and p["window"] >= 0
          and isinstance(p.get("pane_id"), str) and PANE_ID_RE.match(p["pane_id"])
          and type(p.get("pane_pid")) is int and p["pane_pid"] > 0
          and p.get("dead") in (True, False, None) and type(p.get("agent")) is bool
          and (p.get("agent_depth") is None or (type(p["agent_depth"]) is int and 0 <= p["agent_depth"] <= 3))
          and p.get("agent_scope") in ("pane", "session")
          and p.get("harness") in ("claude", "codex", "unknown")
          and p.get("cls") in CLASSIFIER_CLASSES and p.get("why") in WHY_VALUES
          and (p.get("activity_ts") is None or (type(p["activity_ts"]) is int and p["activity_ts"] >= 0)))
    if not ok:
        return None
    return {"vm": host, "session": p["session"], "session_created": p["session_created"],
            "window": p["window"], "pane_id": p["pane_id"], "pane_pid": p["pane_pid"],
            "dead": p["dead"], "claude": p["agent"], "harness": p["harness"], "cls": p["cls"],
            "classifier_sha": sha, "agent_scope": p["agent_scope"], "why": p["why"],
            "activity_ts": p["activity_ts"]}


def from_win_panes(doc, now, allowed_shas=(), served=None):
    """(records, counts) for step(): pure. `counts` {reason: n} is never silent; the
    sweep prints it. Each host gets exactly one of: its panes plus {complete: true} (a
    fresh, complete, allowed WATCH), {gated} (a held-back post: host-idle), {unreachable,
    since} (connects failing), or {watch_stale, why} (a partial pass)."""
    served = win_hosts() if served is None else served
    counts = {}

    def count(why, n=1):
        counts[why] = counts.get(why, 0) + n
    if not isinstance(doc, dict) or doc.get("v") != 1 or not isinstance(doc.get("hosts"), dict):
        count("malformed-file")
        return [], counts
    at = doc.get("at") if type(doc.get("at")) is int else None
    bridge_stale = at is None or now - at > BRIDGE_STALE or at > now + 60
    allowed = set(allowed_shas)
    out = []
    for host, h in sorted(doc["hosts"].items()):
        if not (isinstance(host, str) and VM_RE.match(host)) or not isinstance(h, dict):
            count("malformed-host")
            continue
        if host not in served:
            count("host-not-served")
            continue
        if bridge_stale:
            out.append({"vm": host, "watch_stale": True, "why": "bridge-stale"})
            continue
        w = h.get("watch")
        wat = h.get("watch_at") if type(h.get("watch_at")) is int else (
            w.get("at") if isinstance(w, dict) and type(w.get("at")) is int else None)
        fresh = (isinstance(w, dict) and h.get("job_state") == "running" and wat is not None
                 and at - wat <= WATCH_FRESH)
        if fresh:
            sha = w.get("classifier_sha")
            if (w.get("v") != 1 or set(w) - set(WATCH_KEYS) - {"host"} or not isinstance(w.get("panes"), list)
                    or type(w.get("complete")) is not bool):
                count("malformed-watch")
                out.append({"vm": host, "watch_stale": True, "why": "malformed-watch"})
                continue
            if "host" in w and w["host"] != host:
                count("host-mismatch")              # probe 15: the key wins, and it is counted
            if not (isinstance(sha, str) and SHA_RE.match(sha) and sha in allowed):
                count("classifier-sha")
                out.append({"vm": host, "watch_stale": True, "why": "classifier-sha"})
                continue
            if not w["complete"]:
                # the runner answered but could not read every session: keep every class
                out.append({"vm": host, "watch_stale": True, "why": "incomplete"})
                continue
            for p in w["panes"]:
                if isinstance(p, dict) and "host" in p and p["host"] != host:
                    count("host-mismatch")
                r = _win_pane(host, p, sha)
                if r is None:
                    count("bad-pane")
                else:
                    out.append(r)
            out.append({"vm": host, "complete": True})
            continue
        if isinstance(h.get("gated"), str) and h["gated"]:
            out.append({"vm": host, "gated": True})
            continue
        cf = h.get("connect_fails_since") if type(h.get("connect_fails_since")) is int else None
        ok_at = h.get("fetched_ok_at") if type(h.get("fetched_ok_at")) is int else None
        if cf is not None and (ok_at is None or ok_at < cf):
            r = {"vm": host, "unreachable": True, "since": cf}
            k = h.get("connect_fails")
            if k is not None:
                # R2: consecutive failed connects, bounded by what fleet-bridge could have
                # made since `since`; anything else is malformed, counted, never trusted
                if _connects_ok(k, cf, now):
                    r["connects"] = k
                else:
                    count("bad-connect-fails")
            out.append(r)
            continue
        if h.get("job_state") not in (None, "running"):
            why = "job-ended"
        else:
            why = "watch-stale" if isinstance(w, dict) else "no-watch"
        out.append({"vm": host, "watch_stale": True, "why": why})
    return out, counts


# --- selftest (run by stem-sweep --selftest) ------------------------------------

def selftest(fixtures_dir):
    """Asserts; returns the number of checks. Pane text comes from stemd's own
    captured fixtures, so the classes are the classifier's, not invented."""
    import json
    import os
    n = [0]

    def check(cond, what):
        n[0] += 1
        assert cond, what

    def fx(name):
        with open(os.path.join(fixtures_dir, "panes", name), encoding="utf-8") as f:
            return f.read().split("\n")
    IDLE, DIALOG, WORK = (fx("prompt-idle-orchard.txt"), fx("dialog-trust-folder.txt"),
                          fx("working-tool-call.txt"))
    SECRET = "SECRET-PANE-TEXT-7f3a"

    def rec(lines, vm="farm-a", session="demo-L3", pane_id="%3", created=1795700000,
            claude=True, dead=False, activity=None, cmd="bash"):
        r = {"vm": vm, "session": session, "session_created": created, "window": "@1", "pane": "0",
             "pane_id": pane_id, "pane_pid": 4100, "cmd": cmd, "dead": dead, "claude": claude,
             "lines": ["note %s" % SECRET] + lines, "lines_esc": []}
        if activity is not None:
            r["activity_ts"] = activity
        return r
    LOOP = {("farm-a", "demo-L3"): {"host": "farm-a", "session": "demo-L3",
                                                "project": "orchard", "logical": "orchard/demo-L3",
                                                "kind": "loop"}}
    INTER = {k: dict(v, kind="interactive") for k, v in LOOP.items()}

    def kinds(evs):
        return [e["state"] for e in evs]

    def KIND_UNOWNED_ABSENT(evs):
        return L.KIND_UNOWNED not in kinds(evs)

    def stuck(evs):
        return [e for e in evs if e["state"] == L.KIND_STUCK]
    T = 1_900_000_000

    # classes: stemd's classifier; W-1 (bash in front, claude below); dead from the process walk
    check(classify(rec(IDLE)) == "idle" and classify(rec(WORK)) == "working", "classes")
    check(classify(rec(DIALOG)) == "dialog", "dialog")
    check(classify(rec(IDLE, claude=False)) == "dead" and classify(rec(IDLE, dead=True)) == "dead", "dead")
    check(classify(rec(IDLE, claude="yes")) == "dead", "claude must be exactly true")
    check(record_id(rec(IDLE)) == "farm-a/demo-L3/%3@1795700000", "the RFC's id")
    check(harness_of(rec(IDLE)) == "claude" and harness_of(dict(rec(IDLE), harness="codex")) == "codex",
          "harness")

    # the first pass is a silent baseline; a transition is quiet, under the placed project
    evs, st = step([rec(WORK)], {}, T, LOOP)
    check(evs == [] and st["baselined"], "first pass: silent baseline")
    evs, st = step([rec(IDLE)], st, T + 300, LOOP)
    check(kinds(evs) == [L.KIND_STATE] and evs[0]["session"] == "orchard", evs)
    lv = evs[0]["liveness"]
    check(lv["state"] == "idle" and lv["prev"] == "working" and lv["host"] == "farm-a"
          and lv["harness"] == "claude" and lv["source"] == SOURCE, lv)
    check(C.quiet_info(evs[0]) == "session-state" and not L.wakes(evs[0]), "a transition is quiet")
    # idle on a LOOP placement: stuck at 15 min, then 30 m, 2 h, 8 h, then nothing
    evs, st = step([rec(IDLE)], st, T + 300 + 899, LOOP)
    check(evs == [], "not before 15 min")
    evs, st = step([rec(IDLE)], st, T + 300 + 900, LOOP)
    check(kinds(evs) == [L.KIND_STUCK] and evs[0]["msg"] ==
          "session farm-a:demo-L3 %3@1795700000 stuck 15 min (idle)", evs)
    check(L.wakes(evs[0]) and C.event_noise(evs[0]) is None and C.quiet_info(evs[0]) == "", "wakes")
    fired = [T + 1200]
    for t in range(T + 1500, T + 20 * 3600, 300):
        e, st = step([rec(IDLE)], st, t, LOOP)
        fired += [t for _ in stuck(e)]
    gaps = [b - a for a, b in zip(fired, fired[1:])]
    check(len(fired) == 4 and gaps == [1800, 7200, 28800], (len(fired), gaps))
    # idle on an INTERACTIVE placement: silent; a dialog: stuck, whatever the kind (R2)
    evs, st = step([rec(IDLE, pane_id="%4")], {"baselined": True}, T, INTER)
    evs, st = step([rec(IDLE, pane_id="%4")], st, T + 3600, INTER)
    check(not stuck(evs), "a finished interactive pane stays silent")
    evs, st = step([rec(DIALOG, pane_id="%4")], st, T + 3700, INTER)
    evs, st = step([rec(DIALOG, pane_id="%4")], st, T + 3700 + 900, INTER)
    check(len(stuck(evs)) == 1 and "(on a dialog)" in evs[-1]["msg"], evs)
    # personal (the operator's own sessions, Q6): a dialog is recorded, never stuck
    PERS = {k: dict(v, kind="personal") for k, v in LOOP.items()}
    evs, st = step([rec(DIALOG, pane_id="%6")], {"baselined": True}, T, PERS)
    evs, st = step([rec(DIALOG, pane_id="%6")], st, T + 3600, PERS)
    check(not stuck(evs) and KIND_UNOWNED_ABSENT(evs), "a personal session never pages")
    # working-stale: no activity for 60 min goes to the owner only, never wakes
    evs, st = step([rec(WORK, pane_id="%5", activity=T)], {"baselined": True}, T, LOOP)
    evs, st = step([rec(WORK, pane_id="%5", activity=T)], st, T + 3599, LOOP)
    check(not stuck(evs), "not before 60 min")
    evs, st = step([rec(WORK, pane_id="%5", activity=T)], st, T + 3600, LOOP)
    check(len(stuck(evs)) == 1 and evs[0]["liveness"]["stuck"] == "working-stale"
          and not L.wakes(evs[0]) and C.quiet_info(evs[0]) == "working-stale", evs)
    evs, st = step([rec(WORK, pane_id="%5", activity=T + 3650)], st, T + 3700, LOOP)
    evs, st = step([rec(WORK, pane_id="%5", activity=T + 3650)], st, T + 3800, LOOP)
    check(not stuck(evs), "new output starts the clock again")
    # AN ACTIVITY TIME THAT IS NOT AFTER session_created IS NO EVIDENCE (psmux's window_activity can
    # stay at session_created for the session's life). At first sight it neither backdates `since`
    # nor seeds the working-stale clock: no 712-minute page for a session first seen just now.
    OLD = T - 712 * 60
    Q = dict(pane_id="%40", created=OLD, activity=OLD)
    QID = record_id(rec(IDLE, **Q))
    evs, st = step([rec(IDLE, **Q)], {}, T, LOOP)
    check(not stuck(evs) and st["recs"][QID]["since"] == T and st["recs"][QID]["act_since"] == T,
          "an act at session_created does not backdate")
    evs, st = step([rec(WORK, **Q)], st, T + 60, LOOP)
    check(not stuck(evs) and st["recs"][QID]["act_since"] == T + 60,
          "no working-stale on the first working pass")
    # ... and none on later laps while the activity time keeps moving (the capture changes)
    late = []
    for t in range(T + 120, T + 2 * 3600 + 1, 60):
        e, st = step([rec(WORK, pane_id="%40", created=OLD, activity=t - 60)], st, t, LOOP)
        late += stuck(e)
    check(late == [], "a working session whose capture keeps changing is never working-stale")
    # the genuine case stays: still working, nothing new for the threshold: flagged, once
    fired = []
    for t in range(T + 2 * 3600 + 60, T + 3 * 3600 + 61, 60):
        e, st = step([rec(WORK, pane_id="%40", created=OLD, activity=T + 2 * 3600 - 60)], st, t, LOOP)
        fired += [t for x in stuck(e) if x["liveness"]["stuck"] == "working-stale"]
    check(fired == [T + 3 * 3600], fired)
    # a class change starts the working-stale clock again: an old activity, then a new turn
    R = dict(pane_id="%41", activity=T)
    RID = record_id(rec(WORK, **R))
    evs, st = step([rec(WORK, **R)], {"baselined": True}, T, LOOP)
    evs, st = step([rec(IDLE, **R)], st, T + 3000, LOOP)
    evs, st = step([rec(WORK, **R)], st, T + 3500, LOOP)
    check(st["recs"][RID]["act_since"] == T + 3500, "a class change resets act_since")
    evs, st = step([rec(WORK, **R)], st, T + 3600, LOOP)
    check(not stuck(evs), "an hour after the old activity, 100 s into this turn: not working-stale")
    evs, st = step([rec(WORK, **R)], st, T + 3500 + 3600, LOOP)
    check([x["liveness"]["stuck"] for x in stuck(evs)] == ["working-stale"], "an hour into it: flagged")
    # a record with no session_created cannot be checked, so its act does not backdate either ...
    evs, st = step([rec(IDLE, pane_id="%42", created=None, activity=T - 3600)], {}, T, LOOP)
    check(evs == [], "no session_created: the act is not trusted")
    # ... while an act AFTER session_created still proves an idle session has been quiet longer
    evs, st = step([rec(IDLE, pane_id="%42", created=T - 7200, activity=T - 3600)], {}, T, LOOP)
    check(kinds(evs) == [L.KIND_STUCK] and evs[0]["liveness"]["age_s"] == 3600, evs)
    # unplaced: session-unowned once, which wakes; never stuck without a placement
    evs, st = step([rec(DIALOG, session="scratch", pane_id="%9")], {"baselined": True}, T, {})
    check(kinds(evs) == [L.KIND_STATE, L.KIND_UNOWNED] and L.wakes(evs[1]), evs)
    evs, st = step([rec(DIALOG, session="scratch", pane_id="%9")], st, T + 3600, {})
    check(evs == [], "told once, and no stuck without a placement")
    # W-3: the same name recreated is a new record; the old one is gone
    evs, st = step([rec(IDLE)], {"baselined": True}, T, LOOP)
    evs, st = step([rec(IDLE, created=1795800000)], st, T + 300, LOOP)
    check(sorted(e["liveness"]["state"] for e in evs) == ["gone", "idle"], evs)
    # an outage: records unknown (in the state) and clocks frozen from the FIRST failed pass,
    # with ONE quiet host-not-read for the host, never a line per pane (2026-12-23);
    # host-unreachable pages only at the 3rd failed pass in a row (R-2), and once
    DOWN = {"vm": "farm-a", "unreachable": True}
    evs, st = step([rec(IDLE)], {"baselined": True}, T, LOOP)
    evs, st = step([rec(IDLE)], st, T + 600, LOOP)
    evs, st = step([DOWN], st, T + 700, LOOP)
    check(kinds(evs) == [L.KIND_NOT_READ] and not L.wakes(evs[0])
          and C.quiet_info(evs[0]) == L.KIND_NOT_READ and C.event_noise(evs[0]) is None
          and evs[0]["liveness"] == {"host": "farm-a", "source": SOURCE, "observed_at": T + 700,
                                     "fails": 1, "tries": 1, "records": 1}
          and evs[0]["msg"] == "worker VM farm-a could not be read; its 1 pane record(s) are unknown until it is"
          and list(st["recs"].values())[0]["cls"] == "unknown", "pass 1 down: one quiet line, records unknown")
    evs, st = step([DOWN], st, T + 1000, LOOP)
    check(evs == [], "pass 2 down: nothing")
    evs, st = step([DOWN], st, T + 1300, LOOP)
    check(kinds(evs) == [L.KIND_UNREACHABLE] and L.wakes(evs[0]) and evs[0]["liveness"]["fails"] == 3
          and evs[0]["liveness"]["tries"] == 3 and C.quiet_info(evs[0]) == "", evs)
    evs, st = step([DOWN], st, T + 4000, LOOP)
    check(evs == [], "paged once per episode, and no stuck while dark")
    # back: ONE quiet host-read-again; the record's class comes back in the state with no line,
    # since the bus never heard it go unknown; and the dark time did not count
    evs, st = step([rec(IDLE)], st, T + 4000 + 100, LOOP)
    check(kinds(evs) == [L.KIND_READ_AGAIN] and not L.wakes(evs[0])
          and C.quiet_info(evs[0]) == L.KIND_READ_AGAIN and evs[0]["liveness"]["records"] == 1
          and evs[0]["liveness"]["fails"] == 4 and evs[0]["liveness"]["age_s"] == 3400
          and list(st["recs"].values())[0]["cls"] == "idle" and st["down"] == {}, evs)
    evs, st = step([rec(IDLE)], st, T + 4000 + 300, LOOP)
    check(len(stuck(evs)) == 1, "700 s before + 200 s after = 15 min of real idle")
    # one dropped pass never pages, and recovers the record: two quiet lines, nothing per pane
    evs, st = step([rec(IDLE, pane_id="%7")], {"baselined": True}, T, LOOP)
    evs, st = step([DOWN], st, T + 300, LOOP)
    evs2, st = step([rec(IDLE, pane_id="%7")], st, T + 600, LOOP)
    check(kinds(evs) == [L.KIND_NOT_READ] and kinds(evs2) == [L.KIND_READ_AGAIN]
          and list(st["recs"].values())[0]["cls"] == "idle", evs + evs2)
    # MANY PANES, ONE LINE EACH WAY (the steward's report: 11-17 lines a beat). Back, a pane whose
    # class really changed while dark gets its own session-state, and only that pane
    many = [rec(IDLE, pane_id="%%%d" % (60 + i)) for i in range(17)]
    evs, st = step(many, {"baselined": True}, T, LOOP)
    evs, st = step([DOWN], st, T + 300, LOOP)
    check(kinds(evs) == [L.KIND_NOT_READ] and evs[0]["liveness"]["records"] == 17
          and all(v["cls"] == "unknown" for v in st["recs"].values()), evs)
    evs, st = step([DOWN], st, T + 600, LOOP)
    check(evs == [], "still down: nothing")
    later = [rec(WORK if i == 3 else IDLE, pane_id="%%%d" % (60 + i)) for i in range(17)]
    evs, st = step(later, st, T + 900, LOOP)
    check(kinds(evs) == [L.KIND_READ_AGAIN, L.KIND_STATE] and evs[0]["liveness"]["records"] == 17
          and evs[1]["liveness"]["prev"] == "idle" and evs[1]["liveness"]["state"] == "working"
          and evs[1]["liveness"]["id"].split("/")[2].startswith("%63"), evs)
    # A POLLER'S BACKOFF PASS IS NOT A TRY: one failed ssh holds the host off for three passes
    # (stem-door-call), which used to page it. Two real tries must fail before the page.
    HELD = {"vm": "farm-a", "unreachable": True, "backoff": True}
    evs, st = step([rec(IDLE, pane_id="%70")], {"baselined": True}, T, LOOP)
    fired = []
    for t, r in ((T + 300, DOWN), (T + 600, HELD), (T + 900, HELD), (T + 1200, HELD)):
        e, st = step([r], st, t, LOOP)
        fired += [(t, x["state"]) for x in e]
    check(fired == [(T + 300, L.KIND_NOT_READ)] and st["down"]["farm-a"]["tries"] == 1
          and st["down"]["farm-a"]["fails"] == 4, (fired, st["down"]))
    e, st = step([DOWN], st, T + 1500, LOOP)
    check(kinds(e) == [L.KIND_UNREACHABLE] and e[0]["liveness"]["tries"] == 2 and L.wakes(e[0]), e)
    # ... and one failed ssh, held off, then read: no page at all
    evs, st = step([rec(IDLE, pane_id="%71")], {"baselined": True}, T, LOOP)
    seen = []
    for t, r in ((T + 300, DOWN), (T + 600, HELD), (T + 900, HELD), (T + 1200, rec(IDLE, pane_id="%71"))):
        e, st = step([r], st, t, LOOP)
        seen += kinds(e)
    check(seen == [L.KIND_NOT_READ, L.KIND_READ_AGAIN], seen)
    # AN EPISODE OPENED BY OLDER CODE (a line per pane, no `quiet` saved) closes per pane, as before
    evs, st = step([rec(IDLE, pane_id="%72")], {"baselined": True}, T, LOOP)
    old = dict(st, down={"farm-a": {"since": T + 300, "fails": 1, "paged": False, "unknown": True}})
    old["recs"] = {k: dict(v, cls="unknown", frozen_cls="idle") for k, v in st["recs"].items()}
    evs, st = step([rec(IDLE, pane_id="%72")], old, T + 600, LOOP)
    check(kinds(evs) == [L.KIND_STATE] and evs[0]["liveness"]["prev"] == "unknown"
          and evs[0]["liveness"]["state"] == "idle", evs)
    # the quiet rule is exact: the adapter's own source, no origin, a host and a failed-pass count
    nr = step([DOWN], step([rec(IDLE, pane_id="%73")], {"baselined": True}, T, LOOP)[1], T + 300, LOOP)[0][0]
    for bad in (dict(nr, origin="peer-a"), dict(nr, origin=""), dict(nr, source="adapter:win-watch"),
                dict(nr, source="stemd"), dict(nr, liveness=None), dict(nr, liveness={"host": "farm-a"}),
                dict(nr, liveness=dict(nr["liveness"], fails=True)),
                dict(nr, liveness=dict(nr["liveness"], fails=0)),
                dict(nr, liveness=dict(nr["liveness"], host="")),
                dict(nr, msg="decision needed: farm-a")):
        check(C.quiet_info(bad) == "", ("not quiet", bad))
    # P-2: a VM marked incomplete counts as a failed pass; three in a row page
    st = {"baselined": True}
    for i in range(3):
        evs, st = step([rec(IDLE), {"vm": "farm-a", "complete": False}], st, T + 300 * i, LOOP)
    check(kinds(evs) == [L.KIND_UNREACHABLE], evs)
    # H2: the backoff counts from the LAST flag. An old dialog seen for the first time
    # (an install) fires ONE flag, then waits 30 min; never a flag per pass.
    fired = []
    st = {}
    for i in range(12):
        e, st = step([rec(DIALOG, pane_id="%11", activity=T - 9 * 3600)], st, T + 300 * i, LOOP)
        fired += [T + 300 * i for _ in stuck(e)]
    check(fired == [T, T + 1800], fired)
    # ... and the sweep itself down for hours: one flag on return, not three
    e, st = step([rec(DIALOG, pane_id="%11", activity=T - 9 * 3600)], st, T + 12 * 3600, LOOP)
    e2, st = step([rec(DIALOG, pane_id="%11", activity=T - 9 * 3600)], st, T + 12 * 3600 + 300, LOOP)
    check(len(stuck(e)) == 1 and not stuck(e2), (e, e2))
    # activity_ts 0 (tmux reported nothing) is not "quiet since 1970"
    e, st = step([rec(DIALOG, pane_id="%12", activity=0)], {"baselined": True}, T, LOOP)
    check(not stuck(e), "activity 0 is no evidence of an old dialog")
    # R-4: dead needs no agent on 2 passes in a row; then a dead LOOP pages after 5 min
    D = {"vm": "farm-a", "unreachable": True}
    evs, st = step([rec(IDLE, pane_id="%21")], {"baselined": True}, T, LOOP)
    evs, st = step([rec(IDLE, pane_id="%21", claude=False)], st, T + 300, LOOP)
    check(evs == [], "one pass with no agent: not dead yet")
    evs, st = step([rec(IDLE, pane_id="%21", claude=False)], st, T + 600, LOOP)
    check([e["liveness"]["state"] for e in evs] == ["dead"], evs)
    evs, st = step([rec(IDLE, pane_id="%21", claude=False)], st, T + 600 + 299, LOOP)
    check(not stuck(evs), "not before 5 min")
    evs, st = step([rec(IDLE, pane_id="%21", claude=False)], st, T + 900, LOOP)
    check(len(stuck(evs)) == 1 and evs[0]["liveness"]["stuck"] == "dead" and L.wakes(evs[0]), evs)
    # an unreachable pass between two no-agent passes does not count toward dead
    evs, st = step([rec(IDLE, pane_id="%22")], {"baselined": True}, T, LOOP)
    evs, st = step([rec(IDLE, pane_id="%22", claude=False)], st, T + 300, LOOP)
    evs, st = step([D], st, T + 600, LOOP)
    evs, st = step([rec(IDLE, pane_id="%22")], st, T + 900, LOOP)
    check("dead" not in [e["liveness"].get("state") for e in evs], evs)
    # a dead INTERACTIVE pane never pages
    evs, st = step([rec(IDLE, pane_id="%23", claude=False)], {"baselined": True}, T, INTER)
    for t in (T + 300, T + 3600):
        evs, st = step([rec(IDLE, pane_id="%23", claude=False)], st, t, INTER)
    check(not stuck(evs), "a dead interactive pane is a transition only")
    # a GONE loop pages after 5 min, backs off, and is dropped when its episode is spent
    evs, st = step([rec(IDLE, pane_id="%24")], {"baselined": True}, T, LOOP)
    other = rec(WORK, session="other", pane_id="%25")
    evs, st = step([other], st, T + 300, LOOP)
    check([e["liveness"]["state"] for e in evs if e["state"] == L.KIND_STATE
           and e["liveness"]["session"] == "demo-L3"] == ["gone"], evs)
    fired = []
    for t in range(T + 600, T + 20 * 3600, 300):
        e, st = step([other], st, t, LOOP)
        fired += [t for x in stuck(e) if x["liveness"]["stuck"] == "gone"]
    check([b - a for a, b in zip(fired, fired[1:])] == [1800, 7200, 28800] and fired[0] == T + 600, fired)
    check(not any(v["cls"] == "gone" for v in st["recs"].values()), "dropped after its last flag")
    # ... unless it was unplaced first: no placement, no page, record dropped
    evs, st = step([rec(IDLE, pane_id="%26")], {"baselined": True}, T, LOOP)
    evs, st = step([other], st, T + 300, {})
    evs, st = step([other], st, T + 900, {})
    check(not [e for e in evs if e["state"] == L.KIND_STUCK and e["liveness"]["stuck"] == "gone"], evs)
    # a gone INTERACTIVE pane is dropped at once
    evs, st = step([rec(IDLE, pane_id="%27")], {"baselined": True}, T, INTER)
    evs, st = step([other], st, T + 300, INTER)
    check("farm-a/demo-L3/%27@1795700000" not in st["recs"], "interactive gone: dropped")
    # R-6: tmux crashed: the VM answers complete with ZERO panes; the loop goes gone and pages
    evs, st = step([rec(IDLE, pane_id="%28"), {"vm": "farm-a", "complete": True}],
                   {"baselined": True}, T, LOOP)
    evs, st = step([{"vm": "farm-a", "complete": True}], st, T + 300, LOOP)
    check([e["liveness"]["state"] for e in evs if e["state"] == L.KIND_STATE] == ["gone"]
          and L.KIND_UNREACHABLE not in kinds(evs), evs)
    evs, st = step([{"vm": "farm-a", "complete": True}], st, T + 600, LOOP)
    check(len(stuck(evs)) == 1 and evs[0]["liveness"]["stuck"] == "gone", evs)
    # ... but complete:false with zero panes is still a failed pass, never gone
    evs, st = step([rec(IDLE, pane_id="%29"), {"vm": "farm-a", "complete": True}],
                   {"baselined": True}, T, LOOP)
    evs, st = step([{"vm": "farm-a", "complete": False}], st, T + 300, LOOP)
    check("gone" not in [e["liveness"].get("state") for e in evs], evs)
    # the fold: session-unplaced removes the placement, from a known writer only
    HERE, K = ("farm-a", "falcon"), ("farm-a", "demo-L3")
    a = json.dumps(L.placed_event(T, "farm-a", "demo-L3", "orchard", "loop", "stem-place"))
    up = json.dumps(L.unplaced_event(T + 5, "farm-a", "demo-L3", "stem-place"))
    check(K not in L.fold_placements([a, up], local_hosts=HERE), "unplaced: no placement")
    bad_up = json.loads(up)
    bad_up["source"] = "some-lane"
    ref = {}
    check(K in L.fold_placements([a, json.dumps(bad_up)], local_hosts=HERE, refused=ref)
          and ref == {"source-not-allowed": 1}, "a forged unplace never silences a loop")
    # H5: an unplace mirrored from another host, or for a host this adapter doesn't
    # serve, is refused like a placement, and the loop keeps paging
    mir_up = json.loads(up)
    mir_up["origin"] = "laptop"
    ref = {}
    pl5 = L.fold_placements([a, json.dumps(mir_up)], local_hosts=HERE, refused=ref)
    check(K in pl5 and ref == {"mirrored-for-another-host": 1}, (pl5, ref))
    far_up = json.dumps(L.unplaced_event(T + 5, "elsewhere", "demo-L3", "stem-place"))
    ref = {}
    far_pl = json.dumps(L.placed_event(T, "elsewhere", "demo-L3", "orchard", "loop", "stem-place"))
    check(L.fold_placements([a, far_up], local_hosts=HERE, refused=ref) == {K: pl5[K]}
          and ref == {"local-for-unserved-host": 1}, ref)
    assert far_pl  # (a placement for that host would be refused the same way)
    evs, st = step([rec(DIALOG, pane_id="%31")], {"baselined": True}, T, pl5)
    evs, st = step([rec(DIALOG, pane_id="%31")], st, T + 900, pl5)
    check(len(stuck(evs)) == 1, "a mirrored unplace does not silence a dialog")
    # activity proves a new pane has been idle longer
    evs, st = step([rec(IDLE, activity=T - 3600)], {}, T, LOOP)
    check(kinds(evs) == [L.KIND_STUCK] and evs[0]["liveness"]["age_s"] == 3600, evs)
    # no pane text, ever; an odd session name is masked; malformed records are skipped
    evs, st = step([rec(IDLE, session="chess<cast>")], {"baselined": True}, T, {})
    blob = json.dumps(evs)
    check(SECRET not in blob and "<cast>" not in blob, blob[:200])
    evs, st = step([None, {}, {"vm": "farm-a", "pane_id": "3", "lines": []},
                    {"vm": "FW 1", "pane_id": "%1", "lines": []}, {"vm": "x", "unreachable": "yes"}], {}, T)
    check(evs == [], "malformed records are skipped")
    # placements fold from the bus; the later line wins; a bad line is skipped
    HERE = ("farm-a", "falcon")
    K = ("farm-a", "demo-L3")
    a = json.dumps(L.placed_event(T, "farm-a", "demo-L3", "orchard", "loop", "stem-place"))
    b = json.dumps(L.placed_event(T + 1, "farm-a", "demo-L3", "harbor", "interactive", "stem-place"))
    pl = L.fold_placements([a, "not json", b.encode()], local_hosts=HERE)
    check(pl[K]["project"] == "harbor" and pl[K]["kind"] == "interactive", pl)
    check(L.fold_placements([a.replace('"loop"', '"weird"')], local_hosts=HERE)[K]["kind"]
          == "interactive", "an unknown kind is interactive: it never makes idle page")
    # R-3: a mirrored line counts only for its own host; a local one only for a served host
    ref = {}
    ev = json.loads(b)
    ev["origin"] = "laptop"
    pl = L.fold_placements([a, json.dumps(ev)], local_hosts=HERE, refused=ref)
    check(pl[K]["project"] == "orchard" and ref == {"mirrored-for-another-host": 1}, (pl, ref))
    lap = json.loads(json.dumps(L.placed_event(T, "laptop", "cc-x", "orchard", "interactive", "stem-place")))
    lap["origin"] = "laptop"
    check(("laptop", "cc-x") in L.fold_placements([json.dumps(lap)], local_hosts=HERE), "a peer's own host")
    ref = {}
    check(L.fold_placements([json.dumps(L.placed_event(T, "elsewhere", "s", "p", "loop", "stem-place"))],
                            local_hosts=HERE, refused=ref) == {} and ref == {"local-for-unserved-host": 1},
          "a local line for a host this adapter doesn't serve")
    # H3: a forged project, an odd session or an unknown writer never folds
    ref = {}
    bad_proj = json.loads(a)
    bad_proj["place"]["project"] = "conductor\nINJ"
    bad_src = json.loads(a)
    bad_src["source"] = "some-lane"
    bad_ses = json.loads(a)
    bad_ses["place"]["session"] = "x y"
    check(L.fold_placements([json.dumps(bad_proj), json.dumps(bad_ses), json.dumps(bad_src)],
                            local_hosts=HERE, refused=ref) == {}
          and ref == {"malformed-placement": 2, "source-not-allowed": 1}, ref)
    # R-5: personal is never self-declared; off the personal list the line is dropped and counted,
    # so the loop placement before it stands
    ref = {}
    selfp = json.dumps(L.placed_event(T, "farm-a", "demo-L3", "orchard", "personal", "stem-place"))
    pl = L.fold_placements([a, selfp], local_hosts=HERE, refused=ref)
    check(pl[K]["kind"] == "loop" and ref == {"personal-not-on-list": 1}, (pl, ref))
    pl_ok = L.fold_placements([selfp], local_hosts=HERE, personal_ok=[K])
    check(pl_ok[K]["kind"] == "personal", "on the personal list: personal")
    # ... and a loop that placed itself "personal" still pages when idle
    evs, st = step([rec(IDLE, pane_id="%8")], {"baselined": True}, T, pl)
    evs, st = step([rec(IDLE, pane_id="%8")], st, T + 900, pl)
    check(len(stuck(evs)) == 1, "a refused personal placement does not silence an idle loop")
    return n[0]


def selftest_win():
    """The S7 path (pre-classified records from the Windows watcher, folded on fabric).
    Asserts; returns the number of checks. Kept apart from selftest() so S1's own count
    stays what S1's reviews pinned."""
    import json
    n = [0]

    def check(cond, what):
        n[0] += 1
        assert cond, what
    SHA, BAD = "0123456789ab" * 5 + "cdef", "ba9876543210" * 5 + "fedc"
    OK = (SHA,)
    T = 1_900_000_000
    H = "host-a"
    os.environ[WIN_HOSTS_ENV] = "host-a winbox"      # the configured hosts: there is no built-in list
    # Q2, layered (review): unknown after 5 consecutive failed connects, clocks frozen from the
    # FIRST failure; host-unreachable to review once per episode at 30 min
    TH = {H: {"unknown_after": 5, "page_after_s": 1800}}

    def pre(cls, session="loop-a", pane_id="%3", agent=True, dead=False, scope="pane", why=None,
            harness="claude", sha=SHA, created=1795700000, activity=None):
        return {"vm": H, "session": session, "session_created": created, "window": 0,
                "pane_id": pane_id, "pane_pid": 4100, "dead": dead, "claude": agent,
                "harness": harness, "cls": cls, "classifier_sha": sha, "agent_scope": scope,
                "why": why, "activity_ts": activity}
    DONE = {"vm": H, "complete": True}
    LOOP = {(H, "loop-a"): {"host": H, "session": "loop-a", "project": "orchard",
                            "logical": "orchard/loop-a", "kind": "loop"}}

    def kinds(evs):
        return [e["state"] for e in evs]

    def states(evs):
        return [e["liveness"]["state"] for e in evs if e["state"] == L.KIND_STATE]

    def run(recs, st, t, pl=LOOP):
        return step(recs, st, t, pl, thresholds=TH, allowed_shas=OK, source=WIN_SOURCE)

    # classify(): the host's class, after the agent check; the attached and session-scope rules
    check(classify(pre("prompt-idle")) == "idle" and classify(pre("working")) == "working"
          and classify(pre("dialog")) == "dialog", "the host's class is used")
    check(classify(pre("working", agent=False)) == "dead" and classify(pre("idle", dead=True)) == "dead",
          "no agent in the walk: dead, never working (probe 19)")
    check(classify(pre("unknown", why="attached")) == "unknown", "attached: unknown")
    check(classify(pre("never-started", scope="session")) == "unknown"
          and classify(pre("never-started")) == "dead", "a session-scoped agent never makes a shell pane dead")
    check(valid(pre("working"), OK) and not valid(pre("working"), ()) and not valid(pre("working", sha=BAD), OK)
          and not valid(pre("bogus"), OK), "valid: an allowed sha and a classifier class only")
    check(not valid(pre("working")) and valid({"vm": H, "pane_id": "%1", "lines": []}),
          "S1's raw records stay valid without a sha")

    # a transition, under the win adapter's source
    evs, st = run([pre("working"), DONE], {}, T)
    check(evs == [] and st["baselined"], "first pass: silent baseline")
    evs, st = run([pre("prompt-idle"), DONE], st, T + 300)
    check(states(evs) == ["idle"] and evs[0]["source"] == WIN_SOURCE
          and evs[0]["liveness"]["source"] == WIN_SOURCE and C.quiet_info(evs[0]) == "session-state", evs)
    # probe 13: a dialog on a placed session past 15 min is stuck
    evs, st = run([pre("dialog"), DONE], st, T + 600)
    evs, st = run([pre("dialog"), DONE], st, T + 1500)
    check([e["liveness"]["stuck"] for e in evs if e["state"] == L.KIND_STUCK] == ["dialog"]
          and L.wakes(evs[-1]), evs)

    # an unknown sha: refused, counted, a partial pass (classes kept, nothing gone)
    evs, st = run([pre("working"), DONE], {"baselined": True}, T)
    evs, st = run([pre("prompt-idle", sha=BAD), DONE], st, T + 300)
    check(evs == [] and st["refused"] == {"classifier-sha": 1}
          and list(st["recs"].values())[0]["cls"] == "working", (evs, st))

    # Q2, layered: a blip of fewer than 5 failed connects changes no class and pages nobody;
    # at 5 the records go unknown (quiet); host-unreachable pages once, 30 min after the first
    # failure, never before and never twice in one episode
    F0 = T + 250                         # the first failed connect, as fleet-bridge saw it

    def down(k, since=F0):
        return {"vm": H, "unreachable": True, "since": since, "connects": k}

    def rec0(st):
        return list(st["recs"].values())[0]
    evs, st = run([pre("dialog"), DONE], {"baselined": True}, T)
    fired = []
    for t, k in ((T + 300, 1), (T + 480, 4)):
        e, st = run([down(k)], st, t)
        fired += [(t, x["state"]) for x in e]
    check(fired == [] and rec0(st)["cls"] == "dialog", "fewer than 5 failed connects: no class moves, no page")
    e, st = run([down(5)], st, T + 540)
    check(states(e) == ["unknown"] and L.KIND_UNREACHABLE not in kinds(e) and not any(L.wakes(x) for x in e),
          "5 failed connects: unknown, quietly")
    fired = []
    for t, k in ((T + 840, 10), (F0 + 1799, 30), (F0 + 1800, 31), (F0 + 2100, 36), (T + 6 * 3600, 355)):
        e, st = run([down(k)], st, t)
        fired += [(t, x["state"]) for x in e]
    check(fired == [(F0 + 1800, L.KIND_UNREACHABLE)], fired)
    # the page goes to the reviewer's queue and wakes; it carries ints, never pane text
    e, st2 = run([down(5)], {"baselined": True, "recs": st["recs"]}, F0 + 1800)
    pg = [x for x in e if x["state"] == L.KIND_UNREACHABLE]
    check(pg and L.wakes(pg[0]) and pg[0]["liveness"]["age_s"] == 1800 and pg[0]["liveness"]["connects"] == 5, pg)
    # clocks frozen from the FIRST failure, not from the pass that noticed it: back after
    # 6 h, the dialog has been a dialog for the 250 s it had before the runner went dark
    R = T + 6 * 3600 + 300
    e, st = run([pre("dialog"), DONE], st, R)
    check(states(e) == ["dialog"] and rec0(st)["since"] == R - 250 and st["down"] == {}, (e, rec0(st)))
    # a blip: 3 failed connects, then a fresh WATCH: no event at all, and the clock still
    # did not run while the runner was dark
    evs, st = run([pre("dialog"), DONE], {"baselined": True}, T)
    e1, st = run([down(3)], st, T + 300)
    e2, st = run([pre("dialog"), DONE], st, T + 600)
    check(e1 == [] and e2 == [] and rec0(st)["since"] == T + 350 and rec0(st)["cls"] == "dialog",
          (e1, e2, rec0(st)))
    # ...a first-failure time from before the fold last read the host is not believed
    evs, st = run([pre("dialog"), DONE], {"baselined": True}, T)
    e1, st = run([down(1, since=T - 900)], st, T + 300)
    e2, st = run([pre("dialog"), DONE], st, T + 600)
    check(rec0(st)["since"] == T + 600, rec0(st))
    # ...and with no count from fleet-bridge, one connect a minute since `since`
    evs, st = run([pre("dialog"), DONE], {"baselined": True}, T)
    e1, st = run([{"vm": H, "unreachable": True, "since": F0}], st, T + 300)
    e2, st = run([{"vm": H, "unreachable": True, "since": F0}], st, T + 600)
    e3, st = run([{"vm": H, "unreachable": True, "since": F0}], st, F0 + 1800)
    check(e1 == [] and states(e2) == ["unknown"] and L.KIND_UNREACHABLE not in kinds(e2)
          and kinds(e3) == [L.KIND_UNREACHABLE], (e1, e2, e3))
    # N1 (the security review on c6611200): an outage ends at the host's first ANSWER, not only its first
    # full read. a Windows host sat in `down` from 11-29 while answering partial passes from 12-01,
    # and the session index drops a host 6 h down. A flap: down, then a stale WATCH (partial)
    # clears it and the record leaves unknown; down again opens a NEW episode; then a gated
    # pass clears that too. Nothing is read as gone on either answer.
    kept = st                            # probe 11 below continues from this episode
    for answer in ({"vm": H, "watch_stale": True, "why": "watch-stale"}, {"vm": H, "gated": True}):
        evs, st = run([pre("dialog"), DONE], {"baselined": True}, T)
        e1, st = run([down(5, since=T + 100)], st, T + 300)
        check(states(e1) == ["unknown"] and H in st["down"], (answer, e1, st["down"]))
        e2, st = run([answer], st, T + 900)
        check(st["down"] == {} and rec0(st)["cls"] == "dialog" and states(e2) == ["dialog"]
              and "answering" in e2[0]["msg"] and rec0(st)["since"] == T + 800, (answer, e2, rec0(st)))
        e3, st = run([down(5, since=T + 1000)], st, T + 1200)
        check(st["down"][H]["since"] == T + 1200 and st["down"][H]["fail_since"] == T + 1000
              and states(e3) == ["unknown"], (answer, st["down"]))
        e4, st = run([answer], st, T + 1500)
        check(st["down"] == {} and len(st["recs"]) == 1 and rec0(st)["cls"] == "dialog", (answer, e4, st))
    st = kept
    # probe 11: the first fresh WATCH ends the episode with no burst
    evs, st = run([pre("dialog"), DONE], st, T + 6 * 3600)
    check(states(evs) == ["dialog"] and not [e for e in evs if e["state"] == L.KIND_STUCK]
          and st["down"] == {}, evs)
    # probe 9: a silent runner holding a placed dialog: one page, 0 stuck/dead/gone while dark
    evs, st = run([pre("dialog"), DONE], {"baselined": True}, T)
    allev = []
    for t in range(T + 300, T + 12 * 3600, 300):
        e, st = run([{"vm": H, "unreachable": True, "since": T + 299}], st, t)
        allev += e
    check(kinds(allev).count(L.KIND_UNREACHABLE) == 1 and L.KIND_STUCK not in kinds(allev)
          and not set(states(allev)) & {"dead", "gone"}, kinds(allev))

    # watcher-down: 15 min of partial passes, once; the first fresh read ends it
    STALE = {"vm": H, "watch_stale": True, "why": "watch-stale"}
    evs, st = run([pre("working"), DONE], {"baselined": True}, T)
    fired = []
    for t in range(T + 300, T + 3 * 3600, 300):
        e, st = run([STALE], st, t)
        fired += [(t, x["state"]) for x in e]
    check(fired == [(T + 1200, L.KIND_WATCHER_DOWN)], fired)
    e, st = run([STALE], {"baselined": True}, T)
    e, st = run([STALE], st, T + 900)
    check(kinds(e) == [L.KIND_WATCHER_DOWN] and L.wakes(e[0]) and e[0]["liveness"]["why"] == "watch-stale"
          and C.quiet_info(e[0]) == "" and C.event_noise(e[0]) is None, e)
    e, st = run([pre("working"), DONE], st, T + 1000)
    check("partial" not in st or st["partial"] == {}, "a fresh read ends the episode")
    e, st = run([STALE], st, T + 1100)
    e, st = run([STALE], st, T + 2000)
    check(kinds(e) == [L.KIND_WATCHER_DOWN], "a new episode raises again")
    # a partial pass keeps every class and never counts toward dead (probe 12)
    evs, st = run([pre("prompt-idle", pane_id="%5"), DONE], {"baselined": True}, T)
    evs, st = run([pre("prompt-idle", pane_id="%5", agent=False), DONE], st, T + 300)
    evs2, st = run([STALE], st, T + 600)
    evs3, st = run([pre("prompt-idle", pane_id="%5", agent=False), DONE], st, T + 900)
    check(evs == [] and evs2 == [] and "dead" not in states(evs3), (evs, evs2, evs3))
    evs4, st = run([pre("prompt-idle", pane_id="%5", agent=False), DONE], st, T + 1200)
    check(states(evs4) == ["dead"], "two full passes with no agent: dead")
    # gated is a quiet host-idle: no page, no watcher-down, and a placed loop is not made
    # gone on the word of gb's session list
    evs, st = run([pre("working", pane_id="%6"), DONE], {}, T)
    for t in range(T + 300, T + 3 * 3600, 300):
        e, st = run([{"vm": H, "gated": True}], st, t)
        evs += e
    check(evs == [] and list(st["recs"].values())[0]["cls"] == "working", evs)
    evs, st = run([{"vm": H, "gated": True}], {"baselined": True}, T, {})
    for t in range(T + 300, T + 3 * 3600, 300):
        e, st = run([{"vm": H, "gated": True}], st, t, {})
        evs += e
    check(evs == [] and st["down"] == {}, evs)
    # agent_scope session: a shell pane beside the agent is never dead
    evs, st = run([pre("never-started", pane_id="%7", scope="session"), DONE], {"baselined": True}, T)
    for t in (T + 300, T + 600, T + 900):
        e, st = run([pre("never-started", pane_id="%7", scope="session"), DONE], st, t)
        evs += e
    check("dead" not in states(evs) and L.KIND_STUCK not in kinds(evs), evs)
    # probe 22: a placed loop attached for 60 min: one quiet owner-only session-unobservable,
    # then the stuck backoff; never stuck; a capture again ends the episode
    att = pre("unknown", pane_id="%9", why="attached")
    evs, st = run([att, DONE], {"baselined": True}, T)
    allev = []
    for t in range(T + 300, T + 3 * 3600 + 1, 300):
        e, st = run([att, DONE], st, t)
        allev += [(t, x) for x in e]
    check([(t - T, x["state"]) for t, x in allev] == [(3600, L.KIND_UNOBSERVABLE), (5400, L.KIND_UNOBSERVABLE)]
          and all(C.quiet_info(x) == "session-unobservable" and not L.wakes(x)
                  and x["session"] == "orchard" for _t, x in allev), allev)
    e, st = run([pre("prompt-idle", pane_id="%9"), DONE], st, T + 3 * 3600 + 300)
    e, st = run([att, DONE], st, T + 3 * 3600 + 600)
    e2, st = run([att, DONE], st, T + 3 * 3600 + 600 + 3500)
    check(L.KIND_UNOBSERVABLE not in kinds(e + e2), "a capture again ends the episode")
    e, st = run([pre("unknown", pane_id="%9", why="attached", session="errand-b")], {"baselined": True}, T)
    e, st = run([pre("unknown", pane_id="%9", why="attached", session="errand-b"), DONE], st, T + 7200,
                {(H, "errand-b"): {"host": H, "session": "errand-b", "project": "x", "logical": "x/e",
                                   "kind": "errand"}})
    check(L.KIND_UNOBSERVABLE not in kinds(e), "only a loop")

    # probe 14: codex keeps its harness
    evs, st = run([pre("working", pane_id="%8", harness="codex"), DONE], {"baselined": True}, T)
    check(evs[0]["liveness"]["harness"] == "codex", evs)

    # from_win_panes(): the file into records, the host from the key
    def wp(**k):
        p = {"session": "loop-a", "session_created": 1795700000, "window": 0, "pane_id": "%3",
             "pane_pid": 4100, "dead": False, "agent": True, "agent_depth": 2, "agent_scope": "pane",
             "harness": "claude", "cls": "prompt-idle", "why": None, "activity_ts": T - 5}
        p.update(k)
        return p

    def doc(watch=None, at=T, **h):
        base = {"fetched_ok_at": at, "connect_fails_since": None, "watch_at": at - 30,
                "job_state": "running", "gated": None,
                "watch": watch if watch is not None else {"v": 1, "at": at - 30, "classifier_sha": SHA,
                                                          "tmux": "psmux 3.3.8", "complete": True,
                                                          "panes": [wp()]}}
        base.update(h)
        return {"v": 1, "at": at, "hosts": {H: base}}
    recs, cnt = from_win_panes(doc(), T + 10, OK)
    check(len(recs) == 2 and recs[0]["vm"] == H and recs[0]["claude"] is True and recs[0]["cls"] == "prompt-idle"
          and recs[1] == DONE and cnt == {} and valid(recs[0], OK) and classify(recs[0]) == "idle", (recs, cnt))
    r, c = from_win_panes(doc(watch_at=T - 151), T + 10, OK)
    check(r == [{"vm": H, "watch_stale": True, "why": "watch-stale"}], r)
    r, c = from_win_panes(doc(job_state="ended"), T + 10, OK)
    check(r == [{"vm": H, "watch_stale": True, "why": "job-ended"}], r)
    r, c = from_win_panes(doc(watch_at=T - 900, connect_fails_since=T - 400, fetched_ok_at=T - 900), T + 10, OK)
    check(r == [{"vm": H, "unreachable": True, "since": T - 400}], r)
    r, c = from_win_panes(doc(watch_at=T - 900, connect_fails_since=T - 400, fetched_ok_at=T - 900,
                              connect_fails=7), T + 10, OK)
    check(r == [{"vm": H, "unreachable": True, "since": T - 400, "connects": 7}], r)
    # R2 (review): connect_fails is bounded. Negative, non-int, bool, float, string, or more
    # connects than fleet-bridge could have made since `since` (one a minute, plus slack), or
    # over CONNECTS_MAX: malformed, counted, and never trusted (the count falls back to time)
    for bad in (-1, "5", 5.0, True, None, [5], 10 ** 9, CONNECTS_MAX + 1,
                (T + 10 - (T - 400)) // CONNECT_EVERY + CONNECT_SLACK + 1):
        r, c = from_win_panes(doc(watch_at=T - 900, connect_fails_since=T - 400, fetched_ok_at=T - 900,
                                  connect_fails=bad), T + 10, OK)
        check(r == [{"vm": H, "unreachable": True, "since": T - 400}]
              and c == ({} if bad is None else {"bad-connect-fails": 1}), (bad, r, c))
    top = (T + 10 - (T - 400)) // CONNECT_EVERY + CONNECT_SLACK
    r, c = from_win_panes(doc(watch_at=T - 900, connect_fails_since=T - 400, fetched_ok_at=T - 900,
                              connect_fails=top), T + 10, OK)
    check(r[0].get("connects") == top and c == {}, "the bound itself is trusted")
    # the fixed cap holds even when `since` is so old the clock would allow anything
    r, c = from_win_panes(doc(watch_at=T - 900, connect_fails_since=1, fetched_ok_at=None,
                              connect_fails=CONNECTS_MAX + 1), T + 10, OK)
    check("connects" not in r[0] and c == {"bad-connect-fails": 1}, (r, c))
    r, c = from_win_panes(doc(watch_at=T - 900, connect_fails_since=1, fetched_ok_at=None,
                              connect_fails=CONNECTS_MAX), T + 10, OK)
    check(r[0]["connects"] == CONNECTS_MAX and c == {}, (r, c))
    # ...and step() clamps a count it is handed directly: a garbled count on the first failed
    # pass neither turns a record unknown nor pages
    evs, st = run([pre("dialog"), DONE], {"baselined": True}, T)
    for k in (10 ** 9, 31, -4, "999"):
        e, st0 = run([{"vm": H, "unreachable": True, "since": T + 290, "connects": k}], st, T + 300)
        check(e == [] and list(st0["recs"].values())[0]["cls"] == "dialog", (k, e))
    r, c = from_win_panes(doc(watch_at=T - 900, job_state="ended", gated="no-gb-sessions"), T + 10, OK)
    check(r == [{"vm": H, "gated": True}], r)
    r, c = from_win_panes(doc(), T + BRIDGE_STALE + 1, OK)
    check(r == [{"vm": H, "watch_stale": True, "why": "bridge-stale"}], "a stale file: nothing is fresh")
    r, c = from_win_panes(doc(), T + 10, ("ffffffffffff",))
    check(r == [{"vm": H, "watch_stale": True, "why": "classifier-sha"}] and c == {"classifier-sha": 1}, (r, c))
    d = doc()
    d["hosts"][H]["watch"]["complete"] = False
    r, c = from_win_panes(d, T + 10, OK)
    check(r == [{"vm": H, "watch_stale": True, "why": "incomplete"}], r)
    d = doc()
    d["hosts"][H]["watch"]["panes"] = [wp(host="winbox"), wp(pane_id="3"), wp(lines=["SECRET-x"]),
                                       wp(cls="working; rm"), wp(session="a b"), wp(session_created=None)]
    r, c = from_win_panes(d, T + 10, OK)
    check(len(r) == 2 and r[0]["vm"] == H and c == {"host-mismatch": 1, "bad-pane": 5}
          and "SECRET" not in json.dumps(r), (r, c))
    check(from_win_panes({"v": 2}, T, OK) == ([], {"malformed-file": 1})
          and from_win_panes({"v": 1, "at": T, "hosts": {"Bad Host": {}}}, T, OK)[1] == {"malformed-host": 1},
          "a malformed file or host is counted")
    d = doc()
    d["hosts"]["farm-a"] = d["hosts"][H]
    r, c = from_win_panes(d, T + 10, OK)
    check(c == {"host-not-served": 1} and all(x["vm"] == H for x in r), "probe 6: no other host")
    # end to end: file -> records -> step: a fresh idle pane, then the runner goes quiet
    recs, _ = from_win_panes(doc(), T + 10, OK)
    evs, st = run(recs, {}, T + 10)
    recs, _ = from_win_panes(doc(watch=dict(doc()["hosts"][H]["watch"], panes=[wp(cls="dialog")]), at=T + 300),
                             T + 310, OK)
    evs, st = run(recs, st, T + 310)
    check(states(evs) == ["dialog"] and evs[0]["liveness"]["host"] == H, evs)
    # THE FALSE 700-MINUTE PAGE (psmux). The watcher's activity_ts is None while window_activity
    # sits at session_created and no capture change is known, then the time the capture last
    # changed. File -> records -> step: nothing backdated, no working-stale on the first working
    # pass, none while the capture keeps changing.
    OLD = T - 712 * 60

    def wdoc(at, **k):
        return doc(watch={"v": 1, "at": at - 30, "classifier_sha": SHA, "tmux": "psmux 3.3.8",
                          "complete": True, "panes": [wp(session_created=OLD, pane_id="%7", **k)]}, at=at)
    recs, c = from_win_panes(wdoc(T, activity_ts=None), T + 10, OK)
    WID = record_id(recs[0])
    check(c == {} and recs[0]["activity_ts"] is None and valid(recs[0], OK), (recs, c))
    evs, st = run(recs, {}, T + 10)
    check(evs == [] and st["recs"][WID]["since"] == T + 10 and st["recs"][WID]["act"] is None
          and st["recs"][WID]["act_since"] == T + 10, "activity_ts None: nothing is backdated")
    recs, _ = from_win_panes(wdoc(T + 60, cls="working", activity_ts=None), T + 70, OK)
    seen, st = run(recs, st, T + 70)
    for t in range(T + 120, T + 2 * 3600 + 1, 60):
        recs, _ = from_win_panes(wdoc(t, cls="working", activity_ts=t - 30), t + 10, OK)
        e, st = run(recs, st, t + 10)
        seen += e
    check(states(seen) == ["working"] and L.KIND_STUCK not in kinds(seen), seen)
    # the same session from a watcher that still sends window_activity (== session_created): the
    # fold alone does not backdate it, and its first working pass is not stale ...
    recs, _ = from_win_panes(wdoc(T, activity_ts=OLD), T + 10, OK)
    evs, st = run(recs, {}, T + 10)
    recs, _ = from_win_panes(wdoc(T + 60, cls="working", activity_ts=OLD), T + 70, OK)
    e2, st = run(recs, st, T + 70)
    check(L.KIND_STUCK not in kinds(evs + e2) and st["recs"][WID]["act_since"] == T + 70, (evs, e2))
    # ... and working with nothing new for the threshold is still flagged, once
    fired = []
    for t in range(T + 120, T + 3721, 60):
        recs, _ = from_win_panes(wdoc(t, cls="working", activity_ts=OLD), t + 10, OK)
        e, st = run(recs, st, t + 10)
        fired += [t + 10 for x in e if x["state"] == L.KIND_STUCK
                  and x["liveness"]["stuck"] == "working-stale"]
    check(fired == [T + 70 + 3600], fired)
    return n[0]
