"""galaxybrain/lanedown.py and `gb lane down`, with fake node answers."""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import events, lanecli, lanedown, lanes, projectops, sessionend  # noqa: E402

LANE = "proj/alpha"
SESSION = "proj--alpha"
NOW = 1_000_000
END_REQ = "r-0000000000e1"
PIN = "20261222-abc123"
HOLD = "h-00000001"
NOBODY = object()


def requested(owner="self"):
    return lanes.requested_event(
        LANE, node="n1", role="dev", push="none", isolation="none", template="",
        spec_sha8="0123abcd", ttl_until=NOW + 100, idle_reap_s=3600, on_merged="keep",
        worktree_owner=owner, by="op", req_id="r-000000000001")


def up(ts=NOW - 100):
    ev = lanes.up_event(LANE, node="n1", session=SESSION, path="/w/proj/alpha", sha="a" * 40,
                        req_id="r-000000000001")
    return dict(ev, ts=ts)


def up_failed(step="session", rule="no-answer"):
    return lanes.up_failed_event(LANE, node="n1", step=step, rule=rule, req_id="r-000000000001")


def down():
    return lanes.down_requested_event(LANE, by="op", reason="requested")


def hold(hold_id=HOLD, reason="review"):
    return lanes.hold_event(LANE, by="op", reason=reason, hold_id=hold_id)


def session_line(state="session-ended", node="n1", origin=NOBODY, **payload):
    ev = events.session_event(state, node, SESSION, payload, "", "runner/" + node)
    return dict(ev, origin=node if origin is NOBODY else origin, origin_offset=0)


def observed(live=False, ts=NOW - 10, node="n1"):
    ev = lanes.observed_event(LANE, node=node, rules=[], session_live=live, last_commit_ts=1,
                              stream_mtime=2, bytes=3)
    return dict(ev, ts=ts)


def answer(state, node="n1", **payload):
    return events.project_event(state, "proj", dict({"name": "alpha"}, **payload), "",
                                "runner/" + node)


def dry(*rules):
    return answer("project-evict-refused", rule="dry-run", rules=list(rules), dry=True)


def evicted(freed=42, sha="a" * 40):
    return answer("project-evicted", freed_bytes=freed, sha=sha)


class Fakes(object):
    def __init__(self, lines=None):
        self.lines = [requested(), up()] if lines is None else list(lines)
        self.dry = dry("session-live")
        self.evict = evicted()
        self.end = session_line()
        self.asked = []             # ("dry"|"evict"|"end", ...) in order
        self.on_dry = None

    def request_evict(self, project, name, assignee, inventory=None, dry=False):
        self.asked.append(("dry" if dry else "evict", project, name, assignee))
        return {"proj": {"req_id": "r-dry" if dry else "r-evict"}}

    def request_end(self, name, node, reason="requested", inventory=None):
        self.asked.append(("end", name, node, reason))
        return {"sess": {"req_id": END_REQ}}

    def wait_for(self, states, req_id, timeout_s):
        if req_id == "r-dry":
            if self.on_dry:
                self.on_dry()
            return self.dry
        return self.evict

    def wait_end(self, session, node, req_id, mark, timeout_s):
        return self.end

    def kinds(self):
        return [a[0] for a in self.asked]

    def deps(self):
        return {
            "read_lanes": lambda: lanes.fold(self.lines, now=NOW),
            "append": self.lines.append,
            "now": lambda: NOW,
            "new_req_id": lambda: "r-0000000000dd",
            "request_evict": self.request_evict,
            "request_end": self.request_end,
            "wait_for": self.wait_for,
            "wait_end": self.wait_end,
            "session_history": lambda lane, s, n: lanedown.history(self.lines, lane, s, n),
            "bus_mark": lambda: 0,
        }


def go(fakes, **kw):
    return lanedown.run(LANE, fakes.deps(), **kw)


def record(fakes):
    return lanes.fold(fakes.lines, now=NOW)[LANE]


class Base(unittest.TestCase):
    def reaped(self, fakes, result, evicted=True, freed=42):
        self.assertEqual((result["exit"], result["outcome"]), (0, "reaped"), result)
        last = fakes.lines[-1]
        self.assertEqual(last["state"], "lane-reaped")
        self.assertEqual((last["lane"]["evicted"], last["lane"]["freed_bytes"],
                          last["lane"]["node"]), (evicted, freed, "n1"))
        self.assertEqual(record(fakes)["state"], "reaped")

    def held(self, fakes, result, rule):
        self.assertEqual((result["exit"], result["outcome"], result["rule"]), (1, "held", rule))
        self.assertEqual(fakes.lines[-1]["state"], "lane-held")
        self.assertEqual(fakes.lines[-1]["lane"]["rule"], rule)

    def failed(self, fakes, result, step, rule):
        self.assertEqual((result["exit"], result["step"], result["rule"]), (1, step, rule))
        self.assertEqual(record(fakes)["state"], "failed:" + step)
        self.assertEqual(record(fakes)["rule"], rule)


class Happy(Base):
    def test_order_and_events(self):
        fakes = Fakes()
        result = go(fakes, by="bosun", reason="done")
        self.reaped(fakes, result)
        self.assertEqual(result["appended"], ["lane-down-requested", "lane-reaped"])
        self.assertEqual(fakes.asked, [
            ("dry", "proj", "alpha", "n1"), ("end", SESSION, "n1", "lane-down"),
            ("evict", "proj", "alpha", "n1")])
        self.assertEqual(fakes.lines[2]["lane"]["reason"], "done")
        self.assertEqual(fakes.lines[2]["lane"]["by"], "bosun")

    def test_team_lane_is_never_evicted(self):
        fakes = Fakes([requested(owner="lead"), up()])
        self.reaped(fakes, go(fakes), evicted=False, freed=0)
        self.assertEqual(fakes.kinds(), ["end"])

    def test_team_lane_always_sends_the_session_end(self):
        for ts in (NOW - 10, NOW - lanes.STALE_S):
            fakes = Fakes([requested(owner="lead"), up(), observed(live=False, ts=ts)])
            self.reaped(fakes, go(fakes), evicted=False, freed=0)
            self.assertEqual(fakes.kinds(), ["end"], ts)

    def test_refused_states(self):
        for lines in ([requested()], [requested(), up(), lanes.reaped_event(
                LANE, node="n1", freed_bytes=0, evicted=False, req_id="r")], []):
            fakes = Fakes(lines)
            result = go(fakes)
            self.assertIn(result["refused"], lanedown.REFUSALS)
            self.assertEqual((fakes.asked, fakes.lines), ([], lines))


def team_lines(owner="alpha", project="proj"):
    other = project + "/helper"
    return [lanes.requested_event(
        other, node="n1", role="dev", push="none", isolation="none", template="",
        spec_sha8="0123abcd", ttl_until=NOW + 100, idle_reap_s=3600, on_merged="keep",
        worktree_owner=owner, by="op", req_id="r-000000000002"),
        lanes.up_event(other, node="n1", session=project + "--helper", path="/w/proj/alpha",
                       sha="a" * 40, req_id="r-000000000002")]


class TeamLive(Base):
    def test_a_lead_with_a_live_team_lane_is_refused_and_nothing_is_sent(self):
        lead = [requested(), up()]
        for lines in (lead + team_lines(), lead + team_lines()[:1],
                      lead + [down()] + team_lines()):
            fakes = Fakes(lines)

            def tripwire(*args, **kwargs):
                self.fail("a refused take-down sent or appended something")
            deps = fakes.deps()
            deps.update(request_evict=tripwire, request_end=tripwire, append=tripwire)
            result = lanedown.run(LANE, deps)
            self.assertEqual(result["refused"], "team-live")
            self.assertIn("proj/helper", result["detail"])

    def test_a_failed_team_lane_counts(self):
        failed = lanes.down_failed_event("proj/helper", step="session-end", rule="no-answer",
                                         req_id="r")
        lines = [requested(), up()] + team_lines() + [failed]
        fakes = Fakes(lines)
        result = go(fakes)
        self.assertEqual(result["refused"], "team-live")
        self.assertIn("proj/helper", result["detail"])
        self.assertEqual((fakes.asked, fakes.lines), ([], lines))

    def test_a_lead_whose_team_lane_is_reaped_proceeds(self):
        gone = lanes.reaped_event("proj/helper", node="n1", freed_bytes=0, evicted=False,
                                  req_id="r")
        fakes = Fakes([requested(), up()] + team_lines() + [gone])
        self.reaped(fakes, go(fakes))

    def test_another_owner_or_project_does_not_count(self):
        for extra in (team_lines(owner="beta"), team_lines(project="other")):
            fakes = Fakes([requested(), up()] + extra)
            self.reaped(fakes, go(fakes))


class Holds(Base):
    def test_a_held_lane_is_not_touched(self):
        fakes = Fakes([requested(), up(), hold()])
        self.held(fakes, go(fakes), "hold:review")
        self.assertEqual(fakes.asked, [])

    def test_override_with_a_pin(self):
        fakes = Fakes([requested(), up(), hold()])
        self.reaped(fakes, go(fakes, override_hold=HOLD, pin=PIN))
        self.assertEqual(fakes.lines[3]["lane"]["reason"], "override-" + PIN)

    def test_bad_override(self):
        for kw in ({"override_hold": HOLD}, {"override_hold": HOLD, "pin": "x"},
                   {"override_hold": "h-00000009", "pin": PIN}, {"pin": PIN}):
            fakes = Fakes([requested(), up(), hold()])
            self.held(fakes, go(fakes, **kw), "hold:review")
            self.assertEqual(fakes.asked, [])

    def test_two_holds_cannot_be_overridden(self):
        fakes = Fakes([requested(), up(), hold(), hold("h-00000002", "protect")])
        self.held(fakes, go(fakes, override_hold=HOLD, pin=PIN), "hold:review")
        self.assertEqual(fakes.asked, [])

    def test_a_hold_set_during_the_dry_check_counts(self):
        fakes = Fakes()
        fakes.on_dry = lambda: fakes.lines.append(hold())
        self.held(fakes, go(fakes), "hold:review")
        self.assertEqual(fakes.kinds(), ["dry"])


class DryCheck(Base):
    def test_dirty_stops_before_the_session_ends(self):
        fakes = Fakes()
        fakes.dry = dry("dirty", "session-live", "unpushed")
        self.held(fakes, go(fakes), "dirty")
        self.assertEqual(fakes.kinds(), ["dry"])
        self.assertEqual(record(fakes)["state"], "running")

    def test_no_answer_wrong_node_and_runner_refusal(self):
        for reply, rule in ((None, "no-answer"),
                            (answer("project-evict-refused", node="n2", rule="dry-run",
                                    rules=[]), "bad-answer"),
                            (answer("project-evict-refused", rule="busy", rules=["busy"]),
                             "busy")):
            fakes = Fakes()
            fakes.dry = reply
            self.held(fakes, go(fakes), rule)
            self.assertEqual(fakes.kinds(), ["dry"])

    def test_a_failed_lane_stays_failed_when_held(self):
        fakes = Fakes([requested(), up_failed("repo-config", "unacknowledged")])
        fakes.dry = dry("untracked")
        self.held(fakes, go(fakes), "untracked")
        self.assertEqual(record(fakes)["state"], "failed:repo-config")


class SessionEnd(Base):
    def test_timeout(self):
        fakes = Fakes()
        fakes.end = None
        self.failed(fakes, go(fakes), "session-end", "no-answer")
        self.assertNotIn("evict", fakes.kinds())

    def test_refused(self):
        for rule in ("identity-mismatch", "no-record"):
            fakes = Fakes()
            fakes.end = session_line("session-end-refused", rule=rule, req_id=END_REQ)
            self.failed(fakes, go(fakes), "session-end", rule)
            self.assertNotIn("evict", fakes.kinds())

    def test_request_error(self):
        fakes = Fakes()

        def boom(*args):
            raise sessionend.SessionEndError("unsigned")
        deps = fakes.deps()
        deps["request_end"] = boom
        self.failed(fakes, lanedown.run(LANE, deps), "session-end", "unsigned")

    def test_already_ended_is_not_asked_again(self):
        fakes = Fakes([requested(), up(), session_line()])
        self.reaped(fakes, go(fakes))
        self.assertEqual(fakes.kinds(), ["dry", "evict"])

    def test_no_record_after_the_ended_line_arrived(self):
        fakes = Fakes()
        fakes.end = session_line("session-end-refused", rule="no-record", req_id=END_REQ)
        deps = fakes.deps()
        seen = iter(["", "ended"])
        deps["session_history"] = lambda *a: next(seen)
        self.reaped(fakes, lanedown.run(LANE, deps))

    def test_no_record_when_no_session_ever_started(self):
        for step, rule in (("open", "no-answer"), ("repo-config", "unacknowledged"),
                           ("session", "refused")):
            fakes = Fakes([requested(), up_failed(step, rule)])
            fakes.end = session_line("session-end-refused", rule="no-record", req_id=END_REQ)
            self.reaped(fakes, go(fakes))
        fakes = Fakes([requested(), up_failed("session", "no-answer")])
        fakes.end = session_line("session-end-refused", rule="no-record", req_id=END_REQ)
        self.failed(fakes, go(fakes), "session-end", "no-record")

    def test_a_refused_re_up_says_nothing_about_the_session(self):
        refused = lanes.up_failed_event(LANE, node="", step="policy", rule="no-policy",
                                        req_id="r-000000000009")
        failed = [requested(), up_failed("session", "no-answer")]
        no_record = session_line("session-end-refused", rule="no-record", req_id=END_REQ)

        # The session ended before the refused `up`: that still counts, so nothing is asked.
        fakes = Fakes(failed + [session_line(), refused])
        fakes.end = no_record
        self.reaped(fakes, go(fakes))
        self.assertNotIn("end", fakes.kinds())

        # No `session-ended`: the session may still start, so `no-record` is not success.
        fakes = Fakes(failed + [refused])
        fakes.end = no_record
        self.failed(fakes, go(fakes), "session-end", "no-record")
        self.assertNotIn("evict", fakes.kinds())

    def test_shortcut_needs_a_fresh_observation_from_the_lanes_node(self):
        fakes = Fakes([requested(), up(), observed()])
        self.reaped(fakes, go(fakes))
        self.assertEqual(fakes.kinds(), ["dry", "evict"])
        for seen in (observed(ts=NOW - lanes.STALE_S), observed(node="n2"),
                     observed(live=True)):
            fakes = Fakes([requested(), up(), seen])
            self.reaped(fakes, go(fakes))
            self.assertIn("end", fakes.kinds(), seen)

    def test_shortcut_needs_an_observation_taken_after_lane_up(self):
        up_ts = NOW - 100
        for ts in (up_ts - 1, up_ts):
            fakes = Fakes([requested(), up(up_ts), observed(ts=ts)])
            self.reaped(fakes, go(fakes))
            self.assertIn("end", fakes.kinds(), ts)
        fakes = Fakes([requested(), up(up_ts), observed(ts=up_ts + 1)])
        self.reaped(fakes, go(fakes))
        self.assertNotIn("end", fakes.kinds())

    def test_shortcut_keeps_the_lane_up_time_on_a_resume(self):
        # `since` is the take-down's by then; the observation is older than it, newer than lane-up.
        fakes = Fakes([requested(), up(), observed(ts=NOW - 50), dict(down(), ts=NOW - 5)])
        self.reaped(fakes, go(fakes))
        self.assertNotIn("end", fakes.kinds())

    def test_history(self):
        def past(*lines):
            return lanedown.history([json.dumps(e) for e in lines], LANE, SESSION, "n1")
        start = [requested(), up()]
        self.assertEqual(past(*start), "")
        self.assertEqual(past(*(start + [session_line()])), "ended")
        self.assertEqual(past(session_line(), *start), "")
        self.assertEqual(past(*(start + [session_line(), session_line("session-started")])), "")
        for line in (session_line(node="n2"), session_line(origin="n2")):
            self.assertEqual(past(*(start + [line])), "")
        self.assertEqual(past(requested(), up_failed("open", "refused")), "never-started")
        self.assertEqual(past(session_line(), requested(), up_failed()), "")

    def test_end_answer(self):
        ask = (SESSION, "n1", END_REQ)
        self.assertEqual(lanedown.end_answer(session_line(), *ask), "ended")
        self.assertIsNone(lanedown.end_answer(session_line(node="n2"), *ask))
        refusal = session_line("session-end-refused", rule="kill-failed", req_id=END_REQ)
        self.assertEqual(lanedown.end_answer(refusal, *ask), "refused")
        self.assertIsNone(lanedown.end_answer(refusal, SESSION, "n1", "r-000000000000"))


class Evict(Base):
    def test_refusal_after_the_session_ended(self):
        fakes = Fakes()
        fakes.evict = answer("project-evict-refused", rule="unpushed", rules=["unpushed"])
        self.failed(fakes, go(fakes), "evict", "unpushed")
        self.assertEqual(fakes.kinds(), ["dry", "end", "evict"])

    def test_no_answer_and_request_error(self):
        fakes = Fakes()
        fakes.evict = None
        self.failed(fakes, go(fakes), "evict", "no-answer")
        fakes = Fakes([requested(owner="self"), up(), down(), session_line()])

        def boom(*args, **kwargs):
            raise projectops.ProjectOpsError("unsigned")
        deps = fakes.deps()
        deps["request_evict"] = boom
        self.failed(fakes, lanedown.run(LANE, deps), "evict", "unsigned")

    def test_absent_copy_is_not_reported_as_evicted(self):
        fakes = Fakes([requested(), up_failed("repo-config", "unacknowledged")])
        fakes.dry, fakes.evict = dry(), evicted(freed=0, sha="")
        self.reaped(fakes, go(fakes), evicted=False, freed=0)


class Resume(Base):
    def test_after_down_requested_the_end_is_run_again(self):
        fakes = Fakes([requested(), up(), down()])
        result = go(fakes)
        self.reaped(fakes, result)
        self.assertEqual(fakes.kinds(), ["end", "evict"])
        self.assertEqual(result["appended"], ["lane-reaped"])

    def test_after_session_ended_it_goes_to_the_evict(self):
        fakes = Fakes([requested(), up(), down(), session_line()])
        self.assertEqual(record(fakes)["last_step"], "session-ended")
        self.reaped(fakes, go(fakes))
        self.assertEqual(fakes.kinds(), ["evict"])

    def test_after_evicted_only_the_record_is_left(self):
        gone = dict(evicted(), origin="n1", origin_offset=0)
        fakes = Fakes([requested(), up(), down(), session_line(), gone])
        self.reaped(fakes, go(fakes), freed=0)
        self.assertEqual(fakes.asked, [])

    def test_a_hold_stops_a_resume(self):
        fakes = Fakes([requested(), up(), down(), session_line(), hold()])
        self.held(fakes, go(fakes), "hold:review")
        self.assertEqual(fakes.asked, [])
        result = go(fakes, override_hold=HOLD, pin=PIN)
        self.reaped(fakes, result)
        self.assertEqual(fakes.kinds(), ["dry", "evict"])

    def test_override_on_a_resume_is_recorded(self):
        fakes = Fakes([requested(), up(), down(), session_line(), hold()])
        result = go(fakes, override_hold=HOLD, pin=PIN)
        self.reaped(fakes, result)
        self.assertEqual(fakes.kinds(), ["evict"])
        self.assertEqual(result["appended"], ["lane-down-requested", "lane-reaped"])

    def test_a_failed_take_down_runs_every_step(self):
        fakes = Fakes([requested(), up(), down(), session_line(), lanes.down_failed_event(
            LANE, step="evict", rule="no-answer", req_id="r")])
        self.reaped(fakes, go(fakes))
        self.assertEqual(fakes.kinds(), ["dry", "evict"])


class NoForce(unittest.TestCase):
    def test_the_module_has_no_way_around_evict(self):
        with open(lanedown.__file__, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("--force", text)
        self.assertNotIn("rmtree", text)


class Cli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bus = os.path.join(tmp.name, "events.jsonl")
        env = mock.patch.dict(os.environ, {"GB_STATE": tmp.name, "GB_BUS": self.bus,
                                           "FABRIC_STATE": tmp.name, "FABRIC_BUS": self.bus})
        env.start()
        self.addCleanup(env.stop)
        for name, value in (("is_conductor", True), ("now", NOW)):
            patcher = mock.patch.object(lanecli, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for ev in (requested(), up()):
            lanecli.append_event(ev)
        self.fakes = Fakes()
        real = lanecli.down_deps

        def down_deps():
            merged = real()                 # the real bus: lanes, appends, history
            fake = self.fakes.deps()
            for key in ("request_evict", "request_end", "wait_for", "wait_end",
                        "new_req_id"):
                merged[key] = fake[key]
            return merged
        patcher = mock.patch.object(lanecli, "down_deps", side_effect=down_deps)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = lanecli.main(list(argv), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_down(self):
        code, out, err = self.run_cli("down", LANE)
        self.assertEqual((code, out, err), (0, "reaped proj/alpha: freed 42 bytes\n", ""))
        code, out, err = self.run_cli("down", LANE)
        self.assertEqual(code, 2)
        self.assertIn("refused (state)", err)

    def test_an_ended_line_on_the_real_bus_is_found(self):
        lanecli.append_event(session_line())
        code, _out, _err = self.run_cli("down", LANE)
        self.assertEqual((code, self.fakes.kinds()), (0, ["dry", "evict"]))

    def test_held_exit_1(self):
        lanecli.append_event(hold())
        code, out, err = self.run_cli("down", LANE, "--json")
        self.assertEqual((code, json.loads(out)["rule"]), (1, "hold:review"))
        code, _out, err = self.run_cli("down", LANE)
        self.assertIn("is held (hold:review)", err)

    def test_bad_usage(self):
        for argv in (("down", "nope"), ("down", LANE, "--reason", "Free Text"),
                     ("down", LANE, "--wait", "0"), ("down", "proj/zeta"),
                     ("down", LANE, "--by", "a b")):
            self.assertEqual(self.run_cli(*argv)[0], 2, argv)
        with mock.patch.object(lanecli, "is_conductor", return_value=False):
            self.assertEqual(self.run_cli("down", LANE)[0], 2)
        self.assertEqual(self.fakes.asked, [])


if __name__ == "__main__":
    unittest.main()
