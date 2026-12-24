"""`gb lane down` (LN-06): the only way a lane is taken down, and it never overrides a safety check.

Gate G2: every removal goes through `galaxybrain/evict.py` on the lane's node (a signed
`project-evict-requested`). A copy that evict refuses stays where it is.

    run(lane, deps, ...)  ->  a result, or `{"refused": code, "detail": text}`

Only a lane that is `running`, `reaping` or `failed:<step>` is accepted. A lane that owns its
worktree is refused (`team-live`) while another lane naming it as `worktree_owner` is live or `failed:<step>`: their
sessions run in its copy, which the dry check cannot tell from its own. (`REFUSALS`, exit 2.)

1. holds: a live hold appends `lane-held` (`hold:<reason>`) and stops. `--override-hold` with a
   pin id passes exactly one hold, and the pin id is recorded in `lane-down-requested`. Holds are
   read again before `lane-down-requested` and before the evict, so one set meanwhile counts.
2. dry check (only a lane that owns its worktree): a dry evict while the session still runs. Any
   code but `session-live` appends `lane-held` and stops; the session has not been touched.
3. `lane-down-requested`.
4. session end: skipped when the lane's node already said `session-ended` for this session
   since the `lane-up`, or (only a lane that owns its worktree) a fresh observation from that
   node, taken after the `lane-up`, says no session is live. Otherwise
   a signed `session-end-requested`. `session-ended` carries no `req_id`, so success is that
   line for the session on the node, past the bus offset taken before the request; failure is
   `session-end-refused` with the request's `req_id`. `no-record` is success only when the bus
   shows the session ended, or that `lane up` failed before any session could start.
5. evict (only a lane that owns its worktree). An absent copy is answered `project-evicted` with
   no sha and no bytes; that is recorded as `evicted` false.
6. `lane-reaped`.

A lane in `reaping` (a command that died part-way) resumes after its `last_step`: after
`down-requested` at step 4, after `session-ended` at step 5, after `evicted` at step 6. A
`failed:<step>` lane runs every step.
"""
from __future__ import annotations

import re
import time

from . import bus, laneup, lanes, projectops, sessionend

#: Refusal codes (nothing appended; the CLI exits 2).
REFUSALS = ("unknown-lane", "state", "team-live")
PIN_RE = re.compile(r"^[0-9]{8}-[0-9a-f]{6}$")
REASON_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_RULE_RE = re.compile(r"^[a-z][a-z0-9-]{0,47}$")
END_REASON = "lane-down"
DEFAULT_WAIT_S = 180

#: `lane-up-failed` at these steps (and `session` with these rules) means no session started.
_NO_SESSION_STEPS = ("open", "repo-config")
_NO_SESSION_RULES = ("refused", "unassigned", "bad-request")


def _code(value, default):
    return value if isinstance(value, str) and _RULE_RE.match(value) else default


def _session_line(ev, session, node):
    """True when a session line is about `session` and was written by `node`."""
    sess = ev.get("sess")
    if not isinstance(sess, dict) or sess.get("name") != session or sess.get("runner") != node:
        return False
    return not ("origin" in ev or "origin_offset" in ev) or ev.get("origin") == node


def history(lines, lane, session, node):
    """What the bus says about the lane's session, in bus order: `"ended"` (the newest thing is
    its `session-ended`), `"never-started"` (the newest `lane up` failed before a session could
    start) or `""` (it may be running)."""
    ended = never = False
    for line in lines:
        ev = line if isinstance(line, dict) else bus.parse(line)
        if ev is None:
            continue
        state = ev.get("state")
        if state in ("lane-requested", "lane-up", "lane-up-failed"):
            payload = ev.get("lane")
            if "origin" in ev or "origin_offset" in ev or not isinstance(payload, dict) \
                    or payload.get("lane") != lane:
                continue
            # A refused `lane up` started nothing and says nothing about an earlier session.
            if state == "lane-up-failed" and payload.get("step") == "policy":
                continue
            if state == "lane-requested":
                never = False
            elif state == "lane-up":
                ended = never = False
            elif payload.get("step") in _NO_SESSION_STEPS or (
                    payload.get("step") == "session"
                    and payload.get("rule") in _NO_SESSION_RULES):
                never = True
            else:                       # no answer: the session may still start
                ended = False
        elif state == "session-started" and _session_line(ev, session, node):
            ended = never = False
        elif state == "session-ended" and _session_line(ev, session, node):
            ended = True
    return "ended" if ended else "never-started" if never else ""


def read_history(lane, session, node, bus_path=None):
    """`history` over the bus file. An unreadable bus raises OSError."""
    wanted = (b'"lane-', b'"session-started"', b'"session-ended"')
    try:
        f = open(bus_path or bus.bus_path(), "rb")
    except FileNotFoundError:
        return ""
    with f:
        return history((line.decode("utf-8", "replace") for line in f
                        if any(w in line for w in wanted)), lane, session, node)


def end_answer(ev, session, node, req_id):
    """`"ended"`, `"refused"` or None: whether `ev` answers this end request."""
    if not isinstance(ev, dict) or not _session_line(ev, session, node):
        return None
    if ev.get("state") == "session-ended":
        return "ended"
    if ev.get("state") == sessionend.REFUSED_STATE and ev["sess"].get("req_id") == req_id:
        return "refused"
    return None


def wait_end(session, node, req_id, mark, timeout_s, poll_s=2.0, sleep=time.sleep, read=None,
             now=time.time):
    """The first answer to this end request on the bus past `mark`, or None at the timeout.
    The bus is read at least once."""
    read = bus.read_from if read is None else read
    offset = mark
    deadline = now() + timeout_s
    while True:
        text, offset = read(offset)
        for _raw, ev in bus.iter_events(text):
            if end_answer(ev, session, node, req_id):
                return ev
        left = deadline - now()
        if left <= 0:
            return None
        sleep(min(poll_s, left))


def default_deps():
    from . import buswait
    return {
        "read_lanes": lambda: lanes.read(),
        "request_evict": projectops.request_evict,
        "request_end": sessionend.request_end,
        "wait_for": buswait.wait_for,
        "wait_end": wait_end,
        "session_history": read_history,
        "bus_mark": bus.size,
        "append": laneup._append,
        "now": lambda: int(time.time()),
        "new_req_id": projectops.new_req_id,
    }


class _Stop(Exception):
    """A step ended the run; the result already says how."""


def _refusal(code, detail):
    return {"refused": code, "detail": detail}


def run(lane, deps, by="conductor", reason="requested", override_hold="", pin="",
        wait_s=DEFAULT_WAIT_S):
    """Take `lane` down. Returns a refusal, or a result dict: `exit` (0 reaped, 1 held or
    failed), `lane`, `node`, `outcome` (`reaped`, `held`, `failed`), `step`, `rule`,
    `freed_bytes`, `evicted`, `req_id`, `appended` (the states appended, in order)."""
    merged = default_deps()
    merged.update(deps or {})
    deps = merged
    folded = deps["read_lanes"]()
    record = folded.get(lane)
    if record is None:
        return _refusal("unknown-lane", "no such lane: %s" % lane)
    state = record["state"]
    if state not in ("running", "reaping") and not state.startswith("failed:"):
        return _refusal("state", "%s is %s; only a running, reaping or failed lane can be taken "
                        "down" % (lane, state))

    project, name, node = record["project"], record["name"], record["node"]
    session = record["session"]
    owns = record.get("worktree_owner") == "self"
    if owns:
        # `worktree_owner` is the owner's bare name, in the same project (as `laneup` reads it).
        # A failed team lane counts too: its session may still run.
        team = sorted(other for other, r in folded.items()
                      if other != lane and r["project"] == project
                      and r.get("worktree_owner") == name
                      and (r["state"] in lanes.LIVE_STATES or r["state"].startswith("failed:")))
        if team:
            return _refusal("team-live", "team lanes use the copy of %s: %s"
                            % (lane, ", ".join(team)))
    # Read before anything is appended: `lane-down-requested` resets it.
    resume = record.get("last_step") if state == "reaping" else None
    req_id = deps["new_req_id"]()
    result = {"exit": 0, "lane": lane, "node": node, "outcome": "reaped", "step": "",
              "rule": "", "freed_bytes": 0, "evicted": False, "req_id": req_id, "appended": []}

    def append(ev):
        deps["append"](ev)
        result["appended"].append(ev["state"])

    def held(rule):
        append(lanes.held_event(lane, rule=rule))
        result.update(exit=1, outcome="held", rule=rule)
        raise _Stop()

    def failed(step, rule):
        append(lanes.down_failed_event(lane, step=step, rule=rule, req_id=req_id))
        result.update(exit=1, outcome="failed", step=step, rule=rule)
        raise _Stop()

    overridden = []

    def check_holds(current):
        now = deps["now"]()
        codes = lanes.blockers(current, now)
        if not codes:
            return
        live = [h["hold_id"] for h in current["holds"]
                if h["until"] == 0 or h["until"] > now]
        if live == [override_hold] and PIN_RE.fullmatch(pin or ""):
            overridden.append(override_hold)
            return
        held(codes[0])

    def ask_evict(dry):
        """The node's answer to an evict request: `(payload, state)`, or `(None, rule)`."""
        try:
            sent = deps["request_evict"](project, name, node, dry=dry)
        except projectops.ProjectOpsError as exc:
            return None, _code(exc.code, "not-requested")
        states = ("project-evict-refused",) if dry else ("project-evicted",
                                                         "project-evict-refused")
        answer = deps["wait_for"](states, sent["proj"]["req_id"], wait_s)
        if answer is None:
            return None, "no-answer"
        if not laneup._from_node(answer, node) or not isinstance(answer.get("proj"), dict):
            return None, "bad-answer"
        return answer["proj"], answer["state"]

    def dry_check():
        proj, got = ask_evict(True)
        if proj is None:
            held(got)
        if proj.get("rule") != projectops.DRY_RUN:
            held(_code(proj.get("rule"), "refused"))
        rules = proj.get("rules")
        if not isinstance(rules, list):
            held("bad-answer")
        found = [r for r in rules if r != "session-live"]
        if found:
            held(_code(found[0], "refused"))

    def end_session():
        past = deps["session_history"](lane, session, node)
        if past == "ended":
            return
        # A look from before lane-up may predate the session. The fold keeps observations from
        # the lane's own node only.
        seen = lanes.observed_since_up(record)
        # Only for a lane that owns its copy: a team session runs in the owner's, so a look at a
        # directory named after the team lane says nothing about it.
        if owns and seen and seen.get("session_live") is False \
                and deps["now"]() - seen["ts"] < lanes.STALE_S:
            return
        mark = deps["bus_mark"]()
        try:
            sent = deps["request_end"](session, node, END_REASON)
        except sessionend.SessionEndError as exc:
            failed("session-end", _code(exc.code, "not-requested"))
        answer = deps["wait_end"](session, node, sent["sess"]["req_id"], mark, wait_s)
        if answer is None:
            failed("session-end", "no-answer")
        if answer.get("state") == "session-ended":
            return
        rule = _code((answer.get("sess") or {}).get("rule"), "refused")
        if rule == sessionend.RULE_NO_RECORD and (
                past == "never-started"
                or deps["session_history"](lane, session, node) == "ended"):
            return
        failed("session-end", rule)

    def evict():
        proj, got = ask_evict(False)
        if proj is None:
            failed("evict", got)
        if got != "project-evicted":
            failed("evict", _code(proj.get("rule"), "refused"))
        freed = proj.get("freed_bytes")
        freed = freed if isinstance(freed, int) and not isinstance(freed, bool) else 0
        # An absent copy is "evicted" with no sha and nothing freed: nothing was removed.
        result.update(freed_bytes=freed, evicted=bool(proj.get("sha")) or freed > 0)

    try:
        check_holds(record)
        if owns and resume is None:
            dry_check()
            check_holds(deps["read_lanes"]().get(lane, record))
        if resume is None or overridden:
            append(lanes.down_requested_event(
                lane, by=by, reason="override-%s" % pin if overridden else reason))
        if resume not in ("session-ended", "evicted"):
            end_session()
        if owns:
            if resume == "evicted":
                result["evicted"] = True
            else:
                check_holds(deps["read_lanes"]().get(lane, record))
                evict()
        append(lanes.reaped_event(lane, node=node, freed_bytes=result["freed_bytes"],
                                  evicted=result["evicted"], req_id=req_id))
    except _Stop:
        pass
    return result
