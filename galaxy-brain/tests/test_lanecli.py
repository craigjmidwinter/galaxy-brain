"""galaxybrain/lanecli.py: `gb lane hold | unhold | holds | list | show`."""
import calendar
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import bus, lanecli, lanes  # noqa: E402

LANE = "proj/alpha"
OTHER = "proj/beta"
NOW = 1798000000  # 2026-12-23T04:26:40Z


def requested(lane, ttl_until=NOW + 3600):
    return lanes.requested_event(
        lane, node="n1", role="dev", push="none", isolation="none", template="",
        spec_sha8="0123abcd", ttl_until=ttl_until, idle_reap_s=3600, on_merged="keep",
        worktree_owner="self", by="op", req_id="r-000000000001")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bus = os.path.join(tmp.name, "events.jsonl")
        env = mock.patch.dict(os.environ, {
            "GB_STATE": tmp.name, "GB_BUS": self.bus,
            "FABRIC_STATE": tmp.name, "FABRIC_BUS": self.bus})
        env.start()
        self.addCleanup(env.stop)
        self.conductor = self.patch("is_conductor", True)
        self.clock = self.patch("now", NOW)
        self.seed(requested(LANE), requested(OTHER))

    def patch(self, name, value):
        patcher = mock.patch.object(lanecli, name, return_value=value)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def seed(self, *evs):
        for ev in evs:
            self.assertTrue(bus.append(ev))

    def size(self):
        return os.path.getsize(self.bus)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = lanecli.main(list(argv), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, err), (0, ""))
        return out

    def refused(self, *argv):
        before = self.size()
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(self.size(), before)
        return err

    def hold(self, lane=LANE, *extra):
        out = self.ok("hold", lane, "--by", "bosun", "--reason", "review", *extra)
        self.assertRegex(out, r"^\[hold:h-[0-9a-f]{8}\]\n$")
        return out[len("[hold:"):-2]


class HoldTest(Base):
    def test_hold_list_unhold(self):
        hold_id = self.hold()
        table = self.ok("list").splitlines()
        self.assertEqual(table[0].split(),
                         ["LANE", "STATE", "NODE", "SINCE", "HOLDS", "TTL", "RULE"])
        row = table[1].split()
        self.assertEqual((row[0], row[1], row[2], row[4]), (LANE, "requested", "n1", "review"))
        self.assertIn(hold_id, self.ok("holds"))
        self.ok("unhold", LANE, hold_id, "--by", "bosun")
        self.assertEqual(json.loads(self.ok("holds", "--json")), [])
        self.assertEqual(self.ok("holds"), "no live holds\n")
        self.assertIn("no live hold", self.refused("unhold", LANE, hold_id, "--by", "bosun"))

    def test_unknown_and_malformed_lane(self):
        for lane in ("proj/nope", "nope", LANE + "\n"):
            self.refused("hold", lane, "--by", "bosun", "--reason", "review")
        self.refused("unhold", "proj/nope", "h-00000000", "--by", "bosun")

    def test_lane_that_is_not_live(self):
        self.seed(lanes.reaped_event(LANE, node="n1", freed_bytes=0, evicted=True,
                                     req_id="r-000000000002"))
        self.assertIn("not live", self.refused("hold", LANE, "--by", "bosun",
                                               "--reason", "review"))

    def test_a_failed_lane_can_be_held(self):
        self.seed(lanes.down_failed_event(LANE, step="session-end", rule="no-answer",
                                          req_id="r-000000000002"))
        hold_id = self.hold()
        self.assertIn(hold_id, self.ok("holds"))
        self.assertIn("state: failed:session-end\n", self.ok("show", LANE))

    def test_no_free_text(self):
        for by in ("two words", "", "a\n", "x" * 65):
            self.refused("hold", LANE, "--by", by, "--reason", "review")
            self.refused("unhold", LANE, "h-00000000", "--by", by)
        self.assertIn("invalid choice",
                      self.refused("hold", LANE, "--by", "bosun", "--reason", "because"))

    def test_not_the_conductor(self):
        hold_id = self.hold()
        self.conductor.return_value = False
        for argv in (("hold", LANE, "--by", "bosun", "--reason", "review"),
                     ("unhold", LANE, hold_id, "--by", "bosun")):
            self.assertEqual(self.refused(*argv), "gb lane: run this on the conductor\n")
        self.assertIn(hold_id, self.ok("holds"))

    def test_until_is_the_end_of_that_utc_day(self):
        self.hold(LANE, "--until", "2026-12-23")
        (held,) = json.loads(self.ok("holds", "--json"))
        self.assertEqual(held["until"], 1798070400)  # 2026-12-24T00:00:00Z
        self.clock.return_value = 1798070400
        self.assertEqual(json.loads(self.ok("holds", "--json")), [])
        self.refused("unhold", LANE, held["hold_id"], "--by", "bosun")

    def test_bad_until(self):
        for until in ("2026-12-22", "2026-13-01", "2027-1-5", "tomorrow"):
            self.refused("hold", LANE, "--by", "bosun", "--reason", "review", "--until", until)

    def test_holds_soonest_expiry_first(self):
        forever = self.hold()
        late = self.hold(OTHER, "--until", "2027-02-01")
        soon = self.hold(LANE, "--until", "2027-01-01")
        got = [h["hold_id"] for h in json.loads(self.ok("holds", "--json"))]
        self.assertEqual(got, [soon, late, forever])

    def test_failed_append_is_not_reported_as_a_hold(self):
        with mock.patch.object(bus, "append", return_value=False):
            code, out, err = self.run_cli("hold", LANE, "--by", "bosun", "--reason", "review")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("could not append", err)


class ReadTest(Base):
    def test_list_hides_lanes_that_are_not_live_without_all(self):
        self.seed(lanes.reaped_event(OTHER, node="n1", freed_bytes=0, evicted=True,
                                     req_id="r-000000000002"))
        self.assertEqual([r["lane"] for r in json.loads(self.ok("list", "--json"))], [LANE])
        self.assertEqual([r["lane"] for r in json.loads(self.ok("list", "--all", "--json"))],
                         [LANE, OTHER])

    def test_show(self):
        hold_id = self.hold()
        record = json.loads(self.ok("show", LANE, "--json"))
        self.assertEqual((record["lane"], record["state"]), (LANE, "requested"))
        self.assertEqual(record["holds"][0]["hold_id"], hold_id)
        text = self.ok("show", LANE)
        self.assertIn("state: requested\n", text)
        self.assertIn(hold_id, text)

    def test_show_unknown_lane(self):
        self.assertIn("no such lane", self.refused("show", "proj/nope"))

    def test_reads_work_off_the_conductor(self):
        self.conductor.return_value = False
        for argv in (("list",), ("holds",), ("show", LANE)):
            self.ok(*argv)

    def test_unreadable_bus_is_not_an_empty_one(self):
        with mock.patch.object(lanes, "read", side_effect=PermissionError("denied")):
            code, out, err = self.run_cli("holds")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("denied", err)

    def test_usage(self):
        self.assertEqual(self.run_cli()[0], 2)
        code, out, _ = self.run_cli("--help")
        self.assertEqual(code, 0)
        self.assertIn("gb lane", out)


GAMMA = "proj/gamma"
PROTECT_FILE = """\
# protect list, one lane per line
n1:proj--alpha until 2027-01-15  # keep this one secret-reason
proj--nope  # no such lane
proj--gamma until 2026-12-01  # already over
"""


class ImportProtectTest(Base):
    def setUp(self):
        super().setUp()
        self.seed(requested(GAMMA))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = os.path.join(tmp.name, "protect.txt")
        with open(self.file, "w", encoding="utf-8") as fh:
            fh.write(PROTECT_FILE)

    def protect_holds(self, lane):
        folded = lanes.read(self.bus, now=NOW)
        return [h for h in folded[lane]["holds"] if h["reason"] == "protect"]

    def test_import_holds_the_match_only(self):
        out = self.ok("import-protect", self.file, "--by", "bosun")
        self.assertIn("unmatched: proj--nope  # no such lane\n", out)
        self.assertIn("expired: proj--gamma until 2026-12-01  # already over\n", out)
        self.assertIn("imported 1 hold(s)\n", out)
        self.assertNotIn("secret-reason", out)
        holds = self.protect_holds(LANE)
        self.assertEqual(len(holds), 1)
        self.assertEqual(holds[0]["by"], "bosun")
        self.assertEqual(holds[0]["until"], calendar.timegm(time.strptime("2027-01-16", "%Y-%m-%d")))
        self.assertEqual(self.protect_holds(GAMMA), [])
        self.assertEqual(self.protect_holds(OTHER), [])

    def test_a_date_holds_through_its_day(self):
        # NOW is 2026-12-23T04:26:40Z: a line dated today is live until the next UTC day starts.
        path = os.path.join(os.path.dirname(self.file), "today.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("n1:proj--beta until 2026-12-23\nn1:proj--alpha until 2026-12-22\n")
        out = self.ok("import-protect", path, "--by", "bosun")
        self.assertIn("expired: n1:proj--alpha until 2026-12-22\n", out)
        self.assertIn("imported 1 hold(s)\n", out)
        holds = self.protect_holds(OTHER)
        self.assertEqual(len(holds), 1)
        self.assertEqual(holds[0]["until"], calendar.timegm(time.strptime("2026-12-24", "%Y-%m-%d")))
        self.assertEqual(self.protect_holds(LANE), [])

    def test_reason_is_never_on_the_bus(self):
        self.ok("import-protect", self.file, "--by", "bosun")
        with open(self.bus, encoding="utf-8") as fh:
            self.assertNotIn("secret-reason", fh.read())

    def test_dry_run_appends_nothing(self):
        before = self.size()
        out = self.ok("import-protect", self.file, "--by", "bosun", "--dry-run")
        self.assertEqual(self.size(), before)
        self.assertIn("would hold %s" % LANE, out)
        self.assertIn("dry run: would import 1 hold(s); nothing appended\n", out)
        self.assertEqual(self.protect_holds(LANE), [])

    def test_existing_protect_hold_is_not_duplicated(self):
        self.ok("hold", LANE, "--by", "bosun", "--reason", "protect")
        before = self.size()
        out = self.ok("import-protect", self.file, "--by", "bosun")
        self.assertEqual(self.size(), before)
        self.assertIn("already protected: %s\n" % LANE, out)
        self.assertIn("imported 0 hold(s)\n", out)
        self.assertEqual(len(self.protect_holds(LANE)), 1)

    def test_import_is_conductor_only(self):
        self.conductor.return_value = False
        before = self.size()
        code, out, err = self.run_cli("import-protect", self.file, "--by", "bosun")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("conductor", err)
        self.assertEqual(self.size(), before)

    def test_record_prints_every_field(self):
        self.ok("hold", LANE, "--by", "bosun", "--reason", "review")
        out = self.ok("record", LANE)
        for line in ("lane: proj/alpha\n", "project: proj\n", "node: n1\n",
                     "session: proj--alpha\n", "role: dev\n", "push: none\n",
                     "spec sha8: 0123abcd\n", "state: requested\n",
                     "ttl: 2026-12-23\n", "take down: gb lane down proj/alpha\n",
                     "last observation: -\n"):
            self.assertIn(line, out)
        self.assertRegex(out, r"placed at: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\n")
        self.assertRegex(out, r"hold: h-[0-9a-f]{8} review by bosun until -\n")

    def test_record_writes_nothing(self):
        before = self.size()
        self.ok("record", LANE)
        self.assertEqual(self.size(), before)

    def test_record_unknown_lane_exits_2(self):
        self.assertIn("no such lane", self.refused("record", "proj/nope"))

class InventoryTest(Base):
    """`gb lane inventory`. No project is registered, so both seeded lanes are `undeclared`."""

    def drift_events(self):
        with open(self.bus, encoding="utf-8") as handle:
            events = [json.loads(line) for line in handle]
        return sorted((e["lane"]["lane"], e["lane"]["class"])
                      for e in events if e.get("state") == "lane-drift")

    def test_table_shows_drift(self):
        before = self.size()
        table = self.ok("inventory").splitlines()
        self.assertEqual(table[0].split(),
                         ["LANE", "STATE", "NODE", "PROJECT-STATE", "HOLDS", "DRIFT"])
        self.assertEqual(table[1].split(),
                         [LANE, "requested", "n1", "active", "-", "undeclared"])
        self.assertEqual(len(table), 3)
        self.assertEqual(self.size(), before)

    def test_json_has_the_rows(self):
        rows = json.loads(self.ok("inventory", "--json"))
        self.assertEqual([r["lane"] for r in rows], [LANE, OTHER])
        self.assertEqual(rows[0]["drift"], ["undeclared"])
        self.assertIs(rows[0]["declared"], False)

    def test_emit_twice_appends_once(self):
        self.ok("inventory", "--emit")
        self.assertEqual(self.drift_events(), [(LANE, "undeclared"), (OTHER, "undeclared")])
        before = self.size()
        self.ok("inventory", "--emit")
        self.assertEqual(self.size(), before)

    def test_a_cleared_class_fires_again(self):
        def expired():
            return self.drift_events().count((LANE, "ttl-expired"))
        for at, count in ((NOW + 7200, 1), (NOW, 1), (NOW + 7200, 2)):
            self.clock.return_value = at
            self.ok("inventory", "--emit")
            self.assertEqual(expired(), count)

    def test_read_failure_exits_2(self):
        with mock.patch.object(lanes, "read", side_effect=OSError("boom")):
            self.assertIn("boom", self.refused("inventory"))

    def test_emit_is_conductor_only(self):
        self.conductor.return_value = False
        self.assertIn("conductor", self.refused("inventory", "--emit"))
        self.ok("inventory")


if __name__ == "__main__":
    unittest.main()
