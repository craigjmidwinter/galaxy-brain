"""Lane policy loading, the placement chooser and TTL capping (galaxybrain/lanepolicy.py)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from galaxybrain import lanepolicy, redirect_state, restore_env  # noqa: E402

EXAMPLE = os.path.join(ROOT, "examples", "lane-policy.example.json")
NOW = 1800000000.0
MEM = 1 << 30
DISK = 8 << 30
ROLE = {"worker_class": "agent", "priority": "commercial"}
INTERNAL = {"worker_class": "agent", "priority": "internal"}


def example():
    with open(EXAMPLE, "r", encoding="utf-8") as f:
        return json.load(f)


def policy(**nodes):
    out = example()
    out["nodes"] = nodes
    return out


def inventory(*names):
    return dict(("fp-%s" % n, {"name": n, "labels": {"lane-class": "agent"}}) for n in names)


def healthy(mem=4 * MEM, disk=4 * DISK, ts=NOW):
    return {"mem_available_bytes": mem, "disk_free_bytes": disk, "ts": ts}


def choose(names=("a",), pol=None, health=None, live=None, role=ROLE, node=None, now=NOW):
    if health is None:
        health = dict((n, healthy()) for n in names)
    return lanepolicy.choose({}, role, policy() if pol is None else pol, inventory(*names),
                             health, live or {}, now, node=node)


class _State(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(restore_env, redirect_state(self.tmp))
        self.path = os.path.join(self.tmp, lanepolicy.POLICY_FILE)

    def write(self, content, mode=0o600):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        os.chmod(self.path, mode)


class Load(_State):
    def test_example_loads_clean(self):
        shutil.copyfile(EXAMPLE, self.path)
        os.chmod(self.path, 0o600)
        self.assertEqual(lanepolicy.load(), (example(), []))
        self.assertEqual(lanepolicy.load(self.tmp), (example(), []))

    def test_absent(self):
        self.assertEqual(lanepolicy.load(), (None, ["policy-absent"]))

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_unsafe_mode(self):
        for mode in (0o644, 0o660, 0o400, 0o700):
            self.write(example(), mode)
            self.assertEqual(lanepolicy.load(), (None, ["policy-unsafe"]), oct(mode))
            os.chmod(self.path, 0o600)

    @unittest.skipIf(os.name == "nt", "POSIX owner")
    def test_foreign_owner(self):
        self.write(example())
        with mock.patch("os.geteuid", return_value=os.geteuid() + 1):
            self.assertEqual(lanepolicy.load(), (None, ["policy-unsafe"]))

    @unittest.skipIf(os.name == "nt", "symlinks and FIFOs")
    def test_not_a_regular_file(self):
        target = os.path.join(self.tmp, "real.json")
        shutil.copyfile(EXAMPLE, target)
        os.chmod(target, 0o600)
        os.symlink(target, self.path)
        self.assertEqual(lanepolicy.load(), (None, ["policy-unsafe"]))
        os.unlink(self.path)
        os.mkfifo(self.path, 0o600)
        self.assertEqual(lanepolicy.load(), (None, ["policy-unsafe"]))

    def test_never_raises(self):
        for text in ("", "{", "[" * 100000, "\x00"):
            self.write(text)
            self.assertEqual(lanepolicy.load(), (None, ["policy-not-json"]))
        self.write(" " * (lanepolicy.MAX_POLICY_BYTES + 1))
        self.assertEqual(lanepolicy.load(), (None, ["policy-too-large"]))
        for value in ([], 1, "x", None, {}):
            self.write(json.dumps(value))
            got, problems = lanepolicy.load()
            self.assertIsNone(got)
            self.assertTrue(problems)

    def test_unknown_keys_and_bad_values_are_problems(self):
        window = ("nodes", "fleet-worker-1", "windows", 0)
        agent = ("classes", "agent")
        cases = [((), "extra", 1), (agent, "extra", 1), (agent + ("floors",), "extra", 1),
                 (("nodes", "laptop"), "extra", 1), (window, "extra", 1),
                 (("reserve",), "extra", 1), (("defaults",), "extra", 1),
                 ((), "version", 2), ((), "version", True), ((), "classes", []),
                 ((), "nodes", []), ((), "reserve", 1), ((), "defaults", None),
                 (agent, "select", {"a": 1}), (agent, "isolation", "docker"),
                 (agent, "isolation", []), (agent, "permission_mode", "bypass"),
                 (agent, "may_run", ["Not A Slug"]), (agent, "max_lanes", -1),
                 (agent, "max_lanes", True), (agent + ("floors",), "disk_free_bytes", "8G"),
                 (("nodes", "laptop"), "never", "yes"), (("nodes", "laptop"), "windows", {}),
                 (window, "from", "tomorrow"), (window, "until", 5),
                 (window, "reason", "free text"), (("reserve",), "commercial", 1.5),
                 (("defaults",), "ttl", "14w")]
        for path, key, value in cases:
            pol = example()
            target = pol
            for step in path:
                target = target[step]
            target[key] = value
            self.write(pol)
            got, problems = lanepolicy.load()
            self.assertIsNone(got, (path, key, value))
            self.assertEqual(len(problems), 1, (path, key, value, problems))

    def test_accept_edits_is_refused(self):
        pol = example()
        pol["classes"]["agent"]["permission_mode"] = "acceptEdits"
        self.write(pol)
        self.assertEqual(lanepolicy.load(),
                         (None, ["classes.agent.permission_mode: not one of default, auto"]))

    def test_missing_required_key(self):
        pol = example()
        del pol["classes"]["agent"]["floors"]
        self.write(pol)
        self.assertEqual(lanepolicy.load(), (None, ["classes.agent: missing key 'floors'"]))


class Durations(unittest.TestCase):
    def test_duration_s(self):
        self.assertEqual(lanepolicy.duration_s("24h"), 86400)
        self.assertEqual(lanepolicy.duration_s("14d"), 14 * 86400)
        for bad in ("", "0h", "1w", "1.5h", "-1d", "d", "1d\n", None, 5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                lanepolicy.duration_s(bad)

    def test_effective_ttl_default_request_and_cap(self):
        day = 86400
        self.assertEqual(lanepolicy.effective_ttl({}, example()), (14 * day, day))
        self.assertEqual(lanepolicy.effective_ttl({"ttl": "2d", "idle_reap": "1h"}, example()),
                         (2 * day, 3600))
        self.assertEqual(lanepolicy.effective_ttl({"ttl": "90d", "idle_reap": "99d"}, example()),
                         (30 * day, 30 * day))
        self.assertEqual(lanepolicy.effective_ttl({"ttl": None}, example()), (14 * day, day))


class Choose(unittest.TestCase):
    def assertRefused(self, result, reason, nodes):
        self.assertEqual(result, (None, {"reason": reason, "nodes": nodes}))

    def test_chosen(self):
        self.assertEqual(choose(), ("a", None))

    def test_no_policy_no_class_no_match(self):
        self.assertRefused(lanepolicy.choose({}, ROLE, None, {}, {}, {}, NOW), "no-policy", {})
        for role in ({}, {"worker_class": "gpu"}):
            self.assertRefused(choose(role=role), "no-class", {})
        self.assertRefused(choose(names=()), "no-node-matches", {})

    def test_never(self):
        self.assertRefused(choose(pol=policy(a={"never": True})), "never", {"a": "never"})

    def test_window_closed(self):
        window = {"from": "2027-01-15T08:00:00Z", "until": "2027-01-15T09:00:00Z",
                  "reason": "release"}       # NOW is 2027-01-15T08:00:00Z
        pol = policy(a={"windows": [window]})
        self.assertRefused(choose(pol=pol), "window-closed", {"a": "window-closed"})
        for now in (NOW - 1, NOW + 3600):
            self.assertEqual(choose(pol=pol, now=now, health={"a": healthy(ts=now)}), ("a", None))

    def test_stale_health(self):
        for health in ({}, {"a": healthy(ts=NOW - 601)}, {"a": {"mem_available_bytes": MEM}}):
            self.assertRefused(choose(health=health), "stale-health", {"a": "stale-health"})
        self.assertEqual(choose(health={"a": healthy(ts=NOW - 600)}), ("a", None))

    def test_below_floor(self):
        for health in (healthy(mem=MEM - 1), healthy(disk=DISK - 1), healthy(mem=None),
                       healthy(disk=None)):
            self.assertRefused(choose(health={"a": health}), "below-floor", {"a": "below-floor"})
        self.assertEqual(choose(health={"a": healthy(mem=MEM, disk=DISK)}), ("a", None))

    def test_full_uses_the_smaller_cap(self):
        self.assertRefused(choose(live={"a": 4}), "full", {"a": "full"})
        self.assertRefused(choose(pol=policy(a={"max_lanes": 2}), live={"a": 2}),
                           "full", {"a": "full"})
        self.assertRefused(choose(pol=policy(a={"max_lanes": 9}), live={"a": 4}),
                           "full", {"a": "full"})

    def test_reserve_keeps_the_last_slot_for_commercial(self):
        self.assertRefused(choose(role=INTERNAL, live={"a": 3}), "reserved", {"a": "reserved"})
        self.assertEqual(choose(role=INTERNAL, live={"a": 2}), ("a", None))
        self.assertEqual(choose(role=ROLE, live={"a": 3}), ("a", None))

    def test_codes_are_tested_in_order(self):
        window = {"from": "2000-01-01T00:00:00Z", "until": "2100-01-01T00:00:00Z", "reason": "x"}
        bad = {"a": healthy(mem=0, ts=0)}
        full = {"a": 9}
        both = policy(a={"never": True, "windows": [window]})
        self.assertEqual(choose(pol=both, health=bad, live=full)[1]["reason"], "never")
        closed = policy(a={"windows": [window]})
        self.assertEqual(choose(pol=closed, health=bad, live=full)[1]["reason"], "window-closed")
        self.assertEqual(choose(health=bad, live=full)[1]["reason"], "stale-health")
        self.assertEqual(choose(health={"a": healthy(mem=0)}, live=full)[1]["reason"],
                         "below-floor")
        self.assertEqual(choose(role=INTERNAL, live=full)[1]["reason"], "full")

    def test_reason_is_the_most_frequent_code(self):
        self.assertRefused(choose(names=("a", "b", "c"), pol=policy(a={"never": True}),
                                  live={"b": 4, "c": 4}),
                           "full", {"a": "never", "b": "full", "c": "full"})

    def test_reason_tie_goes_to_the_earlier_code(self):
        self.assertRefused(choose(names=("a", "b"), pol=policy(b={"never": True}),
                                  live={"a": 4}),
                           "never", {"a": "full", "b": "never"})

    def test_ranking(self):
        def pick(a, b, live=None):
            return choose(names=("a", "b"), health={"a": a, "b": b}, live=live)[0]
        self.assertEqual(pick(healthy(mem=2 * MEM, disk=9 * DISK), healthy(mem=3 * MEM)), "b")
        self.assertEqual(pick(healthy(), healthy(disk=5 * DISK), {"b": 3}), "b")
        self.assertEqual(pick(healthy(), healthy(), {"a": 1}), "b")
        self.assertEqual(pick(healthy(), healthy()), "a")

    def test_selector_limits_candidates(self):
        inv = inventory("b")
        inv["fp-a"] = {"name": "a", "labels": {}}
        got = lanepolicy.choose({}, ROLE, policy(), inv, {"a": healthy(), "b": healthy()},
                                {}, NOW)
        self.assertEqual(got, ("b", None))

    def test_node_pins(self):
        self.assertEqual(choose(names=("a", "b"), node="b"), ("b", None))
        self.assertRefused(choose(names=("a", "b"), node="b", live={"b": 4}),
                           "full", {"b": "full"})
        self.assertRefused(choose(names=("a",), node="zz"), "no-node-matches", {})


if __name__ == "__main__":
    unittest.main()
