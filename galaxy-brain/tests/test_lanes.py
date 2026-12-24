"""galaxybrain/lanes.py: the lane events and their fold."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import bus, events, lanes  # noqa: E402

LANE = "proj/alpha"
NOW = 1_000_000


def requested(lane=LANE, node="n1", **kw):
    args = dict(node=node, role="dev", push="none", isolation="none", template="",
                spec_sha8="0123abcd", ttl_until=NOW + 100, idle_reap_s=3600, on_merged="keep",
                worktree_owner="self", by="op", req_id="r-000000000001")
    args.update(kw)
    return lanes.requested_event(lane, **args)


def up(lane=LANE):
    return lanes.up_event(lane, node="n1", session="proj--alpha", path="/w/proj/alpha",
                          sha="a" * 40, req_id="r-000000000001")


def down():
    return lanes.down_requested_event(LANE, by="op", reason="requested")


def observed(node="n1", ts=NOW, origin=None, **kw):
    args = dict(node=node, rules=[], session_live=True, last_commit_ts=1, stream_mtime=2,
                bytes=3)
    args.update(kw)
    ev = lanes.observed_event(LANE, **args)
    ev["ts"] = ts
    return mirrored(ev, origin) if origin else ev


def mirrored(ev, origin):
    return dict(ev, origin=origin, origin_offset=0)


def opened(origin=None, **kw):
    ev = events.project_event("project-opened", "proj", dict({"name": "alpha"}, **kw), "",
                              "runner/n1")
    return mirrored(ev, origin) if origin else ev


def evicted(origin="n1", **kw):
    ev = events.project_event("project-evicted", "proj", dict({"name": "alpha"}, **kw), "",
                              "runner/n1")
    return mirrored(ev, origin)


def ended(runner="n1", origin="n1", name="proj--alpha"):
    ev = events.session_event("session-ended", runner, name, {}, "", "runner/" + runner)
    return mirrored(ev, origin) if origin else ev


def rec(lines, now=NOW):
    return lanes.fold([json.dumps(e) for e in lines], now=now)[LANE]


class Builders(unittest.TestCase):
    def test_every_constructed_event_validates(self):
        built = [
            requested(), up(),
            lanes.up_failed_event(LANE, node="n1", step="open", rule="no-answer", req_id="r"),
            lanes.hold_event(LANE, by="op", reason="review"),
            lanes.unhold_event(LANE, hold_id="h-00000000", by="op"), down(),
            lanes.held_event(LANE, rule="dirty"),
            lanes.reaped_event(LANE, node="n1", freed_bytes=1, evicted=True, req_id="r"),
            lanes.down_failed_event(LANE, step="evict", rule="dirty", req_id="r"),
            observed(), lanes.drift_event(LANE, drift_class="unobserved"),
        ]
        self.assertEqual({e["state"] for e in built}, set(events.LANE_STATES))
        for ev in built:
            self.assertEqual(events.validate(ev), [], ev["state"])
            self.assertEqual(ev["session"], "lane/proj/alpha")
            self.assertEqual(ev["lane"]["lane"], LANE)
            self.assertEqual(ev["source"],
                             "runner/n1" if ev["state"] == "lane-observed" else "gb-lane")

    def test_refusals(self):
        for bad in ("Proj/a", "proj/a\n", "proj", "proj/a/b", None):
            with self.assertRaises(ValueError):
                lanes.held_event(bad, rule="x")
        with self.assertRaises(ValueError):
            lanes.hold_event(LANE, by="op", reason="because")
        with self.assertRaises(ValueError):
            lanes.up_failed_event(LANE, node="n1", step="evict", rule="x", req_id="r")
        with self.assertRaises(ValueError):
            lanes.down_failed_event(LANE, step="open", rule="x", req_id="r")
        with self.assertRaises(ValueError):
            lanes.down_requested_event(LANE, by="op", reason="free text")

    def test_names(self):
        self.assertEqual(lanes.lane_id("proj", "alpha"), LANE)
        self.assertEqual(lanes.session_name("proj", "alpha"), "proj--alpha")
        self.assertRegex(lanes.new_hold_id(), lanes.HOLD_ID_RE)
        self.assertEqual((lanes.HEARTBEAT_S, lanes.STALE_S), (900, 2700))


class Machine(unittest.TestCase):
    def test_full_walk(self):
        lines = [requested()]
        r = rec(lines)
        self.assertEqual((r["state"], r["node"], r["req_id"], r["clearance_id"], r["session"]),
                         ("requested", "n1", "r-000000000001", "", "proj--alpha"))
        lines.append(opened(origin="n1"))
        self.assertEqual(rec(lines)["state"], "seeding")
        lines.append(up())
        r = rec(lines)
        self.assertEqual((r["state"], r["path"], r["sha"]), ("running", "/w/proj/alpha", "a" * 40))
        lines.append(down())
        r = rec(lines)
        self.assertEqual((r["state"], r["last_step"]), ("reaping", "down-requested"))
        lines.append(ended())
        self.assertEqual(rec(lines)["last_step"], "session-ended")
        lines.append(evicted())
        self.assertEqual(rec(lines)["last_step"], "evicted")
        lines.append(lanes.reaped_event(LANE, node="n1", freed_bytes=9, evicted=True, req_id="r"))
        r = rec(lines)
        self.assertEqual((r["state"], r["last_step"]), ("reaped", "evicted"))
        lines.append(requested(node="n2"))
        r = rec(lines)
        self.assertEqual((r["state"], r["node"], r["last_step"], r["path"]),
                         ("requested", "n2", None, ""))

    def test_up_ts_is_the_lane_up_time_and_stays(self):
        lines = [dict(requested(), ts=NOW - 30)]
        self.assertEqual(rec(lines)["up_ts"], 0)
        lines.append(dict(up(), ts=NOW - 20))
        lines.append(observed(ts=NOW - 20))
        self.assertIsNone(lanes.observed_since_up(rec(lines)))      # the same second
        lines.append(observed(ts=NOW - 15))
        lines.append(dict(down(), ts=NOW - 10))
        lines.append(dict(lanes.held_event(LANE, rule="unpushed"), ts=NOW - 5))
        r = rec(lines)
        self.assertEqual((r["since"], r["up_ts"]), (NOW - 5, NOW - 20))
        self.assertEqual(lanes.observed_since_up(r)["ts"], NOW - 15)
        self.assertEqual(rec(lines + [requested()])["up_ts"], 0)

    def test_failed(self):
        r = rec([requested(), lanes.up_failed_event(
            LANE, node="n1", step="repo-config", rule="unacknowledged",
            req_id="r-000000000001")])
        self.assertEqual((r["state"], r["step"], r["rule"]),
                         ("failed:repo-config", "repo-config", "unacknowledged"))
        r = rec([requested(), up(), down(), lanes.down_failed_event(
            LANE, step="session-end", rule="no-answer", req_id="r"), ended()])
        self.assertEqual((r["state"], r["last_step"]), ("failed:session-end", "session-ended"))

    def test_a_refused_re_up_leaves_a_reaped_lane_reaped(self):
        gone = [requested(), up(), lanes.reaped_event(
            LANE, node="n1", freed_bytes=0, evicted=True, req_id="r")]
        refused = lanes.up_failed_event(LANE, node="", step="policy", rule="no-policy",
                                        req_id="r-000000000009")
        r = rec(gone + [refused])
        self.assertEqual((r["state"], r["step"], r["rule"]), ("reaped", "", ""))

    def test_held_leaves_it_running(self):
        r = rec([requested(), up(), down(), lanes.held_event(LANE, rule="unpushed")])
        self.assertEqual((r["state"], r["rule"], r["last_step"]), ("running", "unpushed", None))

    def test_held_does_not_revive_a_failed_lane(self):
        lines = [requested(), up(), down(), lanes.down_failed_event(
            LANE, step="evict", rule="dirty", req_id="r"),
            lanes.held_event(LANE, rule="hold:review")]
        r = rec(lines)
        self.assertEqual((r["state"], r["step"], r["rule"]),
                         ("failed:evict", "evict", "hold:review"))
        self.assertEqual(lanes.counts_by_node({LANE: r}), {})

    def test_markers_need_a_take_down_and_the_lanes_node(self):
        up_lines = [requested(), up()]
        self.assertIsNone(rec(up_lines + [ended(), evicted()])["last_step"])
        down_lines = up_lines + [down()]
        for line in (ended(origin="n2", runner="n2"), ended(runner="n1", origin="n2"),
                     ended(runner="n2", origin=None), ended(name="proj--beta"),
                     evicted(origin="n2"), evicted(dry=True)):
            self.assertEqual(rec(down_lines + [line])["last_step"], "down-requested", line)
        self.assertEqual(rec(down_lines + [ended(origin=None)])["last_step"], "session-ended")

    def test_project_opened_from_another_node_or_lane(self):
        for line in (opened(origin="n2"), opened(name="beta")):
            self.assertEqual(rec([requested(), line])["state"], "requested")
        self.assertEqual(rec([requested(), up(), opened()])["state"], "running")


class Trust(unittest.TestCase):
    def test_mirrored_conductor_kinds_ignored(self):
        self.assertEqual(lanes.fold([mirrored(requested(), "n1")]), {})
        r = rec([requested(), up(), mirrored(down(), "n1"),
                 mirrored(lanes.hold_event(LANE, by="x", reason="other"), "n1"),
                 {**up(), "state": "lane-reaped", "origin_offset": 3}])
        self.assertEqual((r["state"], r["holds"]), ("running", []))

    def test_observed_only_from_the_lanes_node(self):
        base = [requested(), up()]
        self.assertEqual(rec(base + [observed(origin="n1")])["observed"]["ts"], NOW)
        self.assertEqual(rec(base + [observed()])["observed"]["bytes"], 3)   # local line
        for line in (observed(origin="n2"), observed(node="n2"),
                     # a peer cannot borrow the node's name in `source` or payload
                     mirrored(observed(), "n2")):
            self.assertIsNone(rec(base + [line])["observed"], line)

    def test_newest_observation_wins_by_ts(self):
        r = rec([requested(), observed(ts=NOW, bytes=1), observed(ts=NOW - 5, bytes=2)])
        self.assertEqual(r["observed"]["bytes"], 1)


class Holds(unittest.TestCase):
    def test_hold_then_unhold(self):
        hold = lanes.hold_event(LANE, by="op", reason="review")
        hold_id = hold["lane"]["hold_id"]
        r = rec([requested(), up(), hold])
        self.assertEqual([h["hold_id"] for h in r["holds"]], [hold_id])
        self.assertEqual(lanes.blockers(r, NOW), ["hold:review"])
        self.assertEqual(lanes.blockers(r, NOW, ["a1"]), ["hold:review", "ask"])
        r = rec([requested(), up(), hold, lanes.unhold_event(LANE, hold_id=hold_id, by="op")])
        self.assertEqual((r["holds"], lanes.blockers(r, NOW)), ([], []))

    def test_expired_hold_is_not_live(self):
        lines = [requested(), lanes.hold_event(LANE, by="op", reason="ask", until=NOW + 10)]
        self.assertEqual(len(rec(lines)["holds"]), 1)
        self.assertEqual(rec(lines, now=NOW + 10)["holds"], [])
        self.assertEqual(lanes.blockers(rec(lines), NOW + 11), [])

    def test_hold_survives_a_new_request_and_an_odd_payload_still_holds(self):
        odd = lanes.hold_event(LANE, by="op", reason="ask")
        odd["lane"].update(reason="??", until="soon")
        r = rec([requested(), odd, requested()])
        self.assertEqual([(h["reason"], h["until"]) for h in r["holds"]], [("other", 0)])


class Questions(unittest.TestCase):
    def test_live_counts_and_ttl(self):
        folded = lanes.fold([requested("proj/a"), requested("proj/b"), requested("proj/c", "n2"),
                             lanes.down_requested_event("proj/b", by="op", reason="requested"),
                             lanes.reaped_event("proj/c", node="n2", freed_bytes=0,
                                                evicted=False, req_id="r")])
        self.assertEqual(sorted(lanes.live(folded)), ["proj/a", "proj/b"])
        self.assertEqual(lanes.counts_by_node(folded), {"n1": 1})
        self.assertFalse(lanes.ttl_expired(folded["proj/a"], NOW))
        self.assertTrue(lanes.ttl_expired(folded["proj/a"], NOW + 100))
        self.assertFalse(lanes.ttl_expired({"ttl_until": None}, NOW))

    def test_bad_lines_are_skipped(self):
        bad = ["", "nonsense", b"\xff\xfe", "[1]", '{"state": ["x"]}',
               '{"state": "lane-requested"}', '{"state": "lane-requested", "lane": {"lane": 5}}',
               '{"state": "project-opened", "proj": {"id": [], "name": {}}}',
               '{"state": "session-ended", "sess": "x"}', {"state": "lane-up", "lane": {}}]
        self.assertEqual(lanes.fold(bad), {})
        junk = {"state": "lane-up-failed", "lane": {"lane": LANE, "step": [], "rule": {},
                                                    "req_id": "r-000000000001"}, "ts": "x"}
        self.assertEqual(rec([requested(), junk])["state"], "failed:unknown")


class Read(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "bus.jsonl")
        env = mock.patch.dict(os.environ, {"GB_STATE": tmp.name, "FABRIC_STATE": tmp.name,
                                           "GB_BUS": self.path, "FABRIC_BUS": self.path})
        env.start()
        self.addCleanup(env.stop)

    def test_no_bus_is_no_lanes(self):
        self.assertEqual(lanes.read(), {})

    def test_reads_through_the_prefilters(self):
        for ev in (requested(), opened(origin="n1")):
            self.assertTrue(bus.append(ev))
        self.assertEqual(lanes.read(now=NOW)[LANE]["state"], "seeding")
        for ev in (up(), down(), ended(), evicted()):
            self.assertTrue(bus.append(ev))
        self.assertEqual(lanes.read(self.path, now=NOW)[LANE]["last_step"], "evicted")


if __name__ == "__main__":
    unittest.main()
