"""Tests for galaxybrain.placement — eligibility, assignee validation, and the recorded absence.

FABRIC_STATE is a mkdtemp in every test (CONTRACT §0.2). Nothing here appends to the bus —
`unassigned_event` returns an event and the dispatcher appends it — but FABRIC_BUS is pointed
at the tmpdir as well, so an accidental append could not reach the operator's live cockpit.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from galaxybrain import events, placement
from galaxybrain.spec import JobSpec

SHA = "0123456789abcdef0123456789abcdef01234567"
JOB_ID = "20260817-120000-abc123"

FP_RELAY = "SHA256:AAAAHOSTXAAAA"
FP_MAC = "SHA256:BBBBMAC"
FP_WIN = "SHA256:CCCCWIN"


def inventory():
    """The phase-1 fleet shape from D-20, plus the docker VM that does not exist yet."""
    return {
        FP_RELAY: {"name": "relay", "labels": {"os": "linux"}},
        FP_MAC: {"name": "mac", "labels": {"os": "darwin", "premiere": "true"}},
        FP_WIN: {"name": "winbox", "labels": {"os": "windows"}},
    }


def job(**over):
    fields = {
        "job_id": JOB_ID,
        "requester": "conductor",
        "assignee": {"name": "relay", "fingerprint": FP_RELAY},
        "repo": "/tmp/disposable.git",
        "ref": SHA,
        "prompt": "do the thing",
        "selectors": {"os": "linux"},
        "requires": [],
        "needs": [],
        "artifact": "out/result.json",
        "timeout_s": 600,
        "restart": "never",
    }
    fields.update(over)
    return JobSpec(**fields)


class PlacementTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-placement-")
        self._saved = {k: os.environ.get(k) for k in ("FABRIC_STATE", "FABRIC_BUS")}
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestChoose(PlacementTestCase):

    def test_single_selector(self):
        eligible = placement.choose({"os": "linux"}, inventory())
        self.assertEqual([fp for fp, _ in eligible], [FP_RELAY])

    def test_partial_match_is_excluded(self):
        # relay satisfies os=linux and claims no docker label.
        self.assertEqual(placement.choose({"os": "linux", "docker": "true"}, inventory()), [])

    def test_multi_selector_match(self):
        eligible = placement.choose({"os": "darwin", "premiere": "true"}, inventory())
        self.assertEqual([fp for fp, _ in eligible], [FP_MAC])

    def test_no_selectors_yields_the_whole_fleet_in_name_order(self):
        eligible = placement.choose({}, inventory())
        self.assertEqual([entry["name"] for _, entry in eligible],
                         ["mac", "relay", "winbox"])

    def test_empty_inventory(self):
        self.assertEqual(placement.choose({"os": "linux"}, {}), [])

    def test_garbage_inventory(self):
        self.assertEqual(placement.choose({"os": "linux"}, None), [])
        self.assertEqual(placement.choose({"os": "linux"}, {FP_MAC: "not a dict"}), [])

    def test_order_is_deterministic_regardless_of_insertion_order(self):
        inv = inventory()
        reversed_inv = {}
        for fp in reversed(list(inv.keys())):
            reversed_inv[fp] = inv[fp]
        self.assertEqual(placement.choose({}, inv), placement.choose({}, reversed_inv))

    def test_returns_the_entry_alongside_the_fingerprint(self):
        (fp, entry), = placement.choose({"os": "linux"}, inventory())
        self.assertEqual(fp, FP_RELAY)
        self.assertEqual(entry["name"], "relay")
        self.assertEqual(entry["labels"], {"os": "linux"})


class TestValidateAssignee(PlacementTestCase):

    def test_valid(self):
        self.assertEqual(placement.validate_assignee(job(), inventory()), [])

    def test_accepts_a_raw_dict_spec(self):
        self.assertEqual(placement.validate_assignee(job().to_dict(), inventory()), [])

    def test_unknown_fingerprint(self):
        spec = job(assignee={"name": "relay", "fingerprint": "SHA256:NOTADMITTED"})
        problems = placement.validate_assignee(spec, inventory())
        self.assertEqual(len(problems), 1)
        self.assertIn("not in the authoritative inventory", problems[0])

    def test_empty_inventory_refuses(self):
        problems = placement.validate_assignee(job(), {})
        self.assertTrue(problems)
        self.assertIn("not in the authoritative inventory", problems[0])

    def test_name_mismatch(self):
        spec = job(assignee={"name": "spacesead", "fingerprint": FP_RELAY})
        problems = placement.validate_assignee(spec, inventory())
        self.assertIn("assignee name mismatch", "\n".join(problems))

    def test_assignee_violating_its_own_selectors(self):
        # The conductor named mac for a linux job: caught at placement, not eight minutes in.
        spec = job(assignee={"name": "mac", "fingerprint": FP_MAC},
                   selectors={"os": "linux"})
        problems = placement.validate_assignee(spec, inventory())
        self.assertEqual(len(problems), 1)
        self.assertIn("does not satisfy selector os=linux", problems[0])
        self.assertIn("os=darwin", problems[0])

    def test_assignee_missing_a_label_entirely(self):
        spec = job(selectors={"os": "linux", "docker": "true"})
        problems = placement.validate_assignee(spec, inventory())
        joined = "\n".join(problems)
        self.assertIn("does not satisfy selector docker=true", joined)
        self.assertIn("claims no docker label", joined)

    def test_every_failing_selector_is_reported(self):
        spec = job(assignee={"name": "winbox", "fingerprint": FP_WIN},
                   selectors={"os": "linux", "docker": "true", "gpu": "true"})
        problems = placement.validate_assignee(spec, inventory())
        self.assertEqual(len(problems), 3)

    def test_missing_assignee(self):
        spec = job(assignee=None)
        problems = placement.validate_assignee(spec, inventory())
        self.assertIn("assignee.fingerprint is missing", "\n".join(problems))

    def test_missing_name(self):
        spec = job(assignee={"fingerprint": FP_RELAY})
        problems = placement.validate_assignee(spec, inventory())
        self.assertIn("assignee.name is missing", "\n".join(problems))

    def test_selectorless_spec_with_a_real_assignee_is_placeable(self):
        self.assertEqual(placement.validate_assignee(job(selectors={}), inventory()), [])


class TestBuiltInNodeSelector(PlacementTestCase):
    """`node=<name>` is built in: it picks the runner ADMITTED under that name, with no label written."""

    def names(self, selectors, inv=None):
        return [e["name"] for _fp, e in placement.choose(selectors, inventory() if inv is None else inv)]

    def test_node_picks_exactly_that_runner_with_no_label(self):
        for name in ("relay", "mac", "winbox"):
            self.assertEqual([name], self.names({"node": name}), name)

    def test_node_still_needs_every_other_selector(self):
        self.assertEqual(["mac"], self.names({"node": "mac", "os": "darwin"}))
        self.assertEqual([], self.names({"node": "mac", "os": "linux"}), "node does not override the other labels")

    def test_a_node_label_on_another_runner_cannot_widen_it(self):
        inv = inventory()
        inv[FP_WIN]["labels"] = {"os": "windows", "node": "mac"}      # a stray hand-set label naming another machine
        self.assertEqual(["mac"], self.names({"node": "mac"}, inv), "the name decides, exactly that runner")

    def test_a_hand_set_node_label_still_works_where_no_runner_bears_the_name(self):
        inv = inventory()
        inv[FP_WIN]["labels"] = {"os": "windows", "node": "rack5"}
        self.assertEqual(["winbox"], self.names({"node": "rack5"}, inv), "older fleets keep working")

    def test_unknown_name_matches_nothing_and_is_named(self):
        self.assertEqual([], self.names({"node": "nope"}))
        self.assertEqual("nope", placement.unknown_node({"node": "nope"}, inventory()))
        self.assertIsNone(placement.unknown_node({"node": "mac"}, inventory()), "a real name is not unknown")
        self.assertIsNone(placement.unknown_node({"os": "linux"}, inventory()), "no node selector, nothing to say")
        inv = inventory()
        inv[FP_WIN]["labels"] = {"node": "rack5"}
        self.assertIsNone(placement.unknown_node({"node": "rack5"}, inv), "a label answers to it too")

    def test_host_stays_a_connection_key(self):
        inv = inventory()
        inv[FP_MAC]["labels"] = {"os": "darwin", "host": "192.0.2.10"}
        self.assertEqual([], self.names({"host": "mac"}, inv), "a name is not a host")
        self.assertEqual([], self.names({"host": "192.0.2.10"}, inv), "an address never satisfies a selector")
        self.assertEqual([], self.names({"addr": "mac"}, inv))

    def test_the_name_is_compared_whole_and_exactly(self):
        for want in ("Mac", "ma", "mac ", "mac2", ""):
            self.assertEqual([] if want.strip() != "mac" else ["mac"], self.names({"node": want}), repr(want))

    def test_assignee_validation_honours_the_built_in(self):
        spec = job(selectors={"node": "relay"})
        self.assertEqual([], placement.validate_assignee(spec, inventory()))
        bad = job(selectors={"node": "mac"})
        problems = placement.validate_assignee(bad, inventory())
        self.assertTrue(problems and any("node=mac" in p for p in problems), problems)


class TestUnassignedEvent(PlacementTestCase):

    def test_is_a_well_formed_job_event(self):
        ev = placement.unassigned_event(job(selectors={"os": "linux", "docker": "true"}),
                                        "no runner satisfies docker=true")
        self.assertEqual(events.validate(ev), [])
        self.assertEqual(ev["state"], "job-unassigned")
        self.assertEqual(ev["session"], "job/%s" % JOB_ID)
        self.assertEqual(ev["source"], placement.SOURCE)
        self.assertEqual(ev["source"], "conductor")
        self.assertEqual(ev["cwd"], "")
        self.assertIsInstance(ev["ts"], int)

    def test_state_is_terminal(self):
        ev = placement.unassigned_event(job(), "nothing eligible")
        self.assertIn(ev["state"], events.TERMINAL_JOB_STATES)

    def test_payload_explains_itself(self):
        spec = job(selectors={"os": "linux", "docker": "true"})
        ev = placement.unassigned_event(spec, "no runner satisfies docker=true")
        payload = ev["job"]
        self.assertEqual(payload["job_id"], JOB_ID)
        self.assertEqual(payload["reason"], "no runner satisfies docker=true")
        self.assertEqual(payload["selectors"], {"os": "linux", "docker": "true"})
        self.assertEqual(payload["requester"], "conductor")
        self.assertEqual(payload["ref"], SHA)
        self.assertEqual(payload["assignee"]["name"], "relay")

    def test_payload_carries_no_prompt(self):
        ev = placement.unassigned_event(job(prompt="secret-ish long prompt"), "none")
        self.assertNotIn("prompt", ev["job"])
        self.assertNotIn("prompt_file", ev["job"])

    def test_msg_is_one_human_line_with_the_selectors(self):
        ev = placement.unassigned_event(job(selectors={"os": "linux", "docker": "true"}),
                                        "no eligible runner")
        self.assertNotIn("\n", ev["msg"])
        self.assertIn("no eligible runner", ev["msg"])
        self.assertIn("docker=true,os=linux", ev["msg"])

    def test_multiline_reason_is_collapsed(self):
        ev = placement.unassigned_event(job(), "line one\nline two\r\nline three")
        self.assertNotIn("\n", ev["msg"])
        self.assertNotIn("\n", ev["job"]["reason"])
        self.assertIn("line one", ev["job"]["reason"])

    def test_empty_reason_still_says_something(self):
        ev = placement.unassigned_event(job(), "")
        self.assertEqual(ev["job"]["reason"], "no eligible runner")

    def test_selectorless_spec_renders_none(self):
        ev = placement.unassigned_event(job(selectors={}), "inventory is empty")
        self.assertIn("(none)", ev["msg"])

    def test_accepts_a_raw_dict_spec(self):
        ev = placement.unassigned_event(job().to_dict(), "nothing eligible")
        self.assertEqual(events.validate(ev), [])
        self.assertEqual(ev["job"]["job_id"], JOB_ID)

    def test_payload_is_a_copy_not_a_live_reference(self):
        spec = job(selectors={"os": "linux"})
        ev = placement.unassigned_event(spec, "none")
        spec.selectors["os"] = "darwin"
        self.assertEqual(ev["job"]["selectors"], {"os": "linux"})

    def test_the_absence_is_recordable_end_to_end(self):
        # D-20: no eligible runner is RECORDED, never silently dropped. Prove the event this
        # module returns actually survives a bus append+read, into the tmpdir bus only.
        from galaxybrain import bus
        spec = job(selectors={"os": "plan9"})
        self.assertEqual(placement.choose(spec.selectors, inventory()), [])
        ev = placement.unassigned_event(spec, "no runner claims os=plan9")
        self.assertTrue(bus.append(ev))
        self.assertTrue(bus.bus_path().startswith(self.tmp))
        text, offset = bus.read_from(0)
        self.assertGreater(offset, 0)
        back = bus.parse(text.splitlines()[0])
        self.assertEqual(back["state"], "job-unassigned")
        self.assertEqual(back["job"]["reason"], "no runner claims os=plan9")


if __name__ == "__main__":
    unittest.main()
