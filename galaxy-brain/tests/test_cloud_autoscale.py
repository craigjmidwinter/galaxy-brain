"""The autoscaler's plan (galaxybrain/cloud/autoscale.py): one test per rule, a property test over random states, and a planted fault per rule.

Every test asks `plan` a question with a fake clock (`now` is a number) and the in-memory fake's static price table; nothing is started, nothing is read from disk.
The planted faults rewrite one line of the module (in memory, never on disk), load the result as a separate module, and run that rule's tests against it: each
must fail, so a test that could not see its rule broken would be caught here.
"""
import builtins
import copy
import os
import random
import socket
import subprocess
import time
import types
import unittest

from galaxybrain.cloud import autoscale
from galaxybrain.cloud.config import CONFIG, ConfigError, load_config
from galaxybrain.cloud.fake import FakeProvider

NOW = 100000.0
HOUR = 3600

TYPE_LABELS = {
    "t.tiny": {"os": "linux"},
    "t.small": {"os": "linux", "docker": "true"},
    "t.large": {"os": "linux", "docker": "true", "gpu": "true"},
}


def config(**auto):
    block = {"scale_out_after_s": 60, "idle_teardown_s": 600, "max_launch_per_pass": 2, "min_nodes": 0, "ttl_hours": 2, "type_labels": TYPE_LABELS}
    block.update(auto)
    return {"provider": "aws", "region": "us-east-1", "cap_usd": 1.0, "window_hours": 24, "max_instances": 4, "max_ttl_hours": 4,
            "allowed_types": ["t.tiny", "t.small", "t.large"], "owner_tag": "gb=testbox", "image": "ami-0", "repo_url": "https://example.invalid/r.git",
            "ref": "0" * 40, "autoscale": block}


class Base(unittest.TestCase):
    A = autoscale                    # the module under test; a planted fault swaps it

    def setUp(self):
        self.provider = FakeProvider()
        self.cfg = config()

    def state(self, jobs=(), nodes=(), committed=0.0, owned=None, killed=False):
        A = self.A
        if owned is None:
            owned = sum(1 for n in nodes if n.owned)
        return A.State(jobs, nodes, committed, owned, killed, self.provider.price)

    def job(self, jid, waited, **needs):
        return self.A.Job(jid, needs, NOW - waited)

    def node(self, name, owned=True, state="live", in_flight=0, idle=None, **labels):
        return self.A.Node(name, labels, owned, state, in_flight, None if idle is None else NOW - idle)

    def plan(self, st, cfg=None):
        return self.A.plan(st, cfg or self.cfg, NOW)

    def kinds(self, steps, kind):
        return [s for s in steps if type(s).__name__ == kind]


class Rule1LaunchOnlyForUnmetWork(Base):

    def test_a_job_that_has_not_waited_scale_out_after_s_starts_nothing(self):
        self.assertEqual([], self.plan(self.state([self.job("j1", 59, os="linux")])))
        self.assertEqual(1, len(self.kinds(self.plan(self.state([self.job("j1", 60, os="linux")])), "Launch")))

    def test_no_launch_when_a_live_node_can_run_it_even_a_busy_one(self):
        busy = self.node("n1", owned=False, in_flight=1, os="linux", docker="true")
        self.assertEqual([], self.kinds(self.plan(self.state([self.job("j1", 900, os="linux")], [busy])), "Launch"))

    def test_a_node_that_cannot_run_it_does_not_count(self):
        wrong = self.node("n1", owned=False, idle=5, os="linux")
        steps = self.plan(self.state([self.job("j1", 900, os="linux", docker="true")], [wrong]))
        self.assertEqual(["t.small"], [s.type for s in self.kinds(steps, "Launch")])

    def test_no_second_launch_while_the_first_machine_has_not_joined(self):
        booting = self.node("cloud-1", owned=True, state="pending", os="linux")
        self.assertEqual([], self.kinds(self.plan(self.state([self.job("j1", 900, os="linux")], [booting])), "Launch"))


class Rule2OnePerSetBoundedPerPass(Base):

    def test_jobs_with_the_same_needs_share_one_launch(self):
        jobs = [self.job("j%d" % i, 900, os="linux") for i in range(5)]
        launches = self.kinds(self.plan(self.state(jobs)), "Launch")
        self.assertEqual(1, len(launches))
        self.assertIn("j0, j1, j2, j3, j4", launches[0].reason)

    def test_at_most_max_launch_per_pass_and_the_oldest_set_first(self):
        jobs = [self.job("a", 100, os="linux"), self.job("b", 300, os="linux", docker="true"), self.job("c", 200, os="linux", docker="true", gpu="true")]
        steps = self.plan(self.state(jobs), config(max_launch_per_pass=2))
        self.assertEqual(["t.small", "t.large"], [s.type for s in self.kinds(steps, "Launch")])
        blocked = self.kinds(steps, "Blocked")
        self.assertEqual(1, len(blocked))
        self.assertIn("max_launch_per_pass", blocked[0].reason)
        self.assertIn("os=linux (waiting: a)", blocked[0].reason)


class Rule3CheapestFittingType(Base):

    def test_the_cheapest_allowed_type_whose_labels_fit(self):
        steps = self.plan(self.state([self.job("j1", 900, os="linux")]))
        self.assertEqual("t.tiny", steps[0].type)
        self.assertEqual(TYPE_LABELS["t.tiny"], steps[0].labels)
        steps = self.plan(self.state([self.job("j1", 900, docker="true")]))
        self.assertEqual("t.small", steps[0].type)

    def test_priced_by_the_providers_price_and_nothing_else_is_called(self):
        self.plan(self.state([self.job("j1", 900, os="linux")]))
        self.assertEqual({"price"}, {c[0] for c in self.provider.calls})
        self.provider = FakeProvider(prices={"t.tiny": 0.50, "t.small": 0.02, "t.large": 0.10})
        self.assertEqual("t.small", self.plan(self.state([self.job("j1", 900, os="linux")]))[0].type)

    def test_a_type_outside_allowed_types_is_never_chosen(self):
        cfg = config()
        cfg["allowed_types"] = ["t.small", "t.large"]
        self.assertEqual("t.small", self.plan(self.state([self.job("j1", 900, os="linux")]), cfg)[0].type)

    def test_no_fitting_type_or_no_price_is_blocked(self):
        steps = self.plan(self.state([self.job("j1", 900, arch="arm64")]))
        self.assertEqual(1, len(steps))
        self.assertIn("no allowed type", steps[0].reason)
        self.provider = FakeProvider(prices={"t.large": 0.10})
        steps = self.plan(self.state([self.job("j1", 900, os="linux")]))
        self.assertEqual(["t.large"], [s.type for s in self.kinds(steps, "Launch")])
        self.provider = FakeProvider(prices={})
        self.assertIn("no price", self.plan(self.state([self.job("j1", 900, os="linux")]))[0].reason)

    def test_a_node_selector_is_blocked_not_launched(self):
        steps = self.plan(self.state([self.job("j1", 900, node="box-7")]))
        self.assertEqual(["Blocked"], [type(s).__name__ for s in steps])


class Rule4GovernorInsideThePlan(Base):

    def test_the_cap_counts_committed_and_this_passes_earlier_launches(self):
        cfg = config(ttl_hours=2, max_launch_per_pass=3)
        cfg["cap_usd"] = 0.06                    # t.small for 2h reserves $0.04, t.tiny $0.02
        jobs = [self.job("a", 300, docker="true"), self.job("b", 200, os="linux"), self.job("c", 100, os="linux", docker="true")]
        steps = self.plan(self.state(jobs), cfg)              # c alone ($0.04) fits the cap; after a and b ($0.06) it does not
        self.assertEqual(["t.small", "t.tiny"], [s.type for s in self.kinds(steps, "Launch")])
        self.assertIn("cap", self.kinds(steps, "Blocked")[0].reason)
        steps = self.plan(self.state(jobs, committed=0.03), cfg)
        self.assertEqual(["t.tiny"], [s.type for s in self.kinds(steps, "Launch")])

    def test_exactly_the_cap_is_allowed(self):
        cfg = config(ttl_hours=2)
        cfg["cap_usd"] = 0.04
        self.assertEqual(1, len(self.kinds(self.plan(self.state([self.job("a", 300, docker="true")]), cfg), "Launch")))

    def test_max_instances_counts_owned_machines_and_earlier_launches(self):
        cfg = config(max_launch_per_pass=5)
        cfg["max_instances"] = 3
        jobs = [self.job("a", 300, docker="true"), self.job("b", 200, gpu="true"), self.job("c", 100, os="linux")]
        steps = self.plan(self.state(jobs, owned=1), cfg)
        self.assertEqual(2, len(self.kinds(steps, "Launch")))
        self.assertIn("max_instances", self.kinds(steps, "Blocked")[0].reason)
        self.assertEqual([], self.kinds(self.plan(self.state(jobs, owned=3), cfg), "Launch"))

    def test_a_ttl_over_the_ceiling_is_blocked(self):
        cfg = config(ttl_hours=5)
        steps = self.plan(self.state([self.job("a", 300, os="linux")]), cfg)
        self.assertEqual(["Blocked"], [type(s).__name__ for s in steps])
        self.assertIn("max_ttl_hours", steps[0].reason)


class Rule5Teardown(Base):

    def test_only_a_cloud_owned_node_idle_at_least_idle_teardown_s(self):
        nodes = [self.node("c-young", idle=599, os="linux"), self.node("c-old", idle=600, os="linux"), self.node("hand", owned=False, idle=99999, os="linux")]
        self.assertEqual(["c-old"], [s.node for s in self.kinds(self.plan(self.state([], nodes)), "Teardown")])

    def test_never_a_node_with_work_in_flight(self):
        nodes = [self.node("c1", in_flight=1, idle=99999, os="linux")]
        self.assertEqual([], self.plan(self.state([], nodes)))

    def test_never_a_pending_machine(self):
        self.assertEqual([], self.plan(self.state([], [self.node("c1", state="pending", idle=99999)])))

    def test_min_nodes_are_kept_and_the_longest_idle_goes_first(self):
        nodes = [self.node("c1", idle=700), self.node("c2", idle=9000), self.node("c3", idle=800), self.node("hand", owned=False, idle=9000)]
        steps = self.plan(self.state([], nodes), config(min_nodes=1))
        self.assertEqual(["c2", "c3"], [s.node for s in steps])
        self.assertEqual([], self.plan(self.state([], nodes), config(min_nodes=3)))


class Rule6KillSwitch(Base):

    def test_no_launches_and_every_owned_node_is_torn_down(self):
        nodes = [self.node("c-busy", in_flight=2), self.node("c-boot", state="pending"), self.node("c-idle", idle=1), self.node("hand", owned=False, idle=99999)]
        steps = self.plan(self.state([self.job("j1", 900, gpu="true")], nodes, killed=True), config(min_nodes=5))
        self.assertEqual([], self.kinds(steps, "Launch"))
        self.assertEqual(["c-boot", "c-busy", "c-idle"], [s.node for s in self.kinds(steps, "Teardown")])
        self.assertIn("kill switch", self.kinds(steps, "Blocked")[0].reason)


class Rule7NoFlapping(Base):

    def test_an_idle_node_that_could_run_waiting_work_is_kept(self):
        nodes = [self.node("c1", idle=9000, os="linux")]
        self.assertEqual([], self.plan(self.state([self.job("j1", 1, os="linux")], nodes)))

    def test_passes_settle_a_launch_is_not_repeated_and_not_undone(self):
        jobs = [self.job("j1", 900, os="linux", docker="true")]
        nodes = []
        first = self.plan(self.state(jobs, nodes))
        self.assertEqual(1, len(self.kinds(first, "Launch")))
        nodes = nodes + [self.node("cloud-1", state="pending", **first[0].labels)]
        self.assertEqual([], self.plan(self.state(jobs, nodes)))
        nodes = [self.node("cloud-1", idle=0, **first[0].labels)]      # joined, the job is about to be claimed
        self.assertEqual([], self.plan(self.state(jobs, nodes)))
        nodes = [self.node("cloud-1", in_flight=1, **first[0].labels)]
        self.assertEqual([], self.plan(self.state([], nodes)))


class Rule8TtlSizedToTheWork(Base):
    """A machine started for work lives as long as that work can run (each job's timeout plus the boot margin), never ttl_hours by default: the Governor
    reserves a machine's whole TTL, so four half-hour shards on two-hour machines would hit the cap while spending cents."""

    def shard(self, jid, ttl_s, **needs):
        return self.A.Job(jid, needs, NOW - 300, ttl_s)

    def test_a_non_positive_ttl_is_no_ttl(self):
        # Bosun N1: a negative ttl_s used to survive (int(-5) is truthy) and only failed later, for a misleading reason
        self.assertEqual([None, None, None, 60], [self.shard("j", t).ttl_s for t in (-5, 0, None, 60)])

    def test_job_from_spec_is_the_timeout_plus_the_boot_margin(self):
        A = self.A
        job = A.job_from_spec({"job_id": "j1", "selectors": {"os": "linux"}, "timeout_s": 1500}, NOW)
        self.assertEqual((1500 + A.BOOT_MARGIN_S, {"os": "linux"}), (job.ttl_s, job.needs))
        for bad in (None, 0, -5, "1500", True):
            self.assertIsNone(A.job_from_spec({"job_id": "j", "timeout_s": bad}, NOW).ttl_s, bad)

    def test_a_launch_lives_as_long_as_its_jobs_need(self):
        jobs = [self.shard("s%d" % i, 1800 if i < 4 else 1500, os="linux") for i in range(1, 5)]
        launches = self.kinds(self.plan(self.state(jobs)), "Launch")
        self.assertEqual([("t.tiny", 1800)], [(s.type, s.ttl_s) for s in launches])     # one set, one machine, the longest shard's TTL

    def test_one_job_that_does_not_say_gets_the_whole_ttl_hours(self):
        jobs = [self.shard("s1", 1800, os="linux"), self.job("plain", 300, os="linux")]
        self.assertEqual([2 * HOUR], [s.ttl_s for s in self.kinds(self.plan(self.state(jobs)), "Launch")])

    def test_never_longer_than_ttl_hours(self):
        launches = self.kinds(self.plan(self.state([self.shard("s1", 10 * HOUR, os="linux")])), "Launch")
        self.assertEqual([2 * HOUR], [s.ttl_s for s in launches])

    def test_four_shards_fit_the_cap_on_the_fake_provider_where_the_long_ttl_does_not(self):
        """Four shards needing four machine types, on the fake provider through the Governor. At 30 minutes they reserve $0.075 of a $0.10 cap and all
        four start; at ttl_hours (2 h) the same four would reserve $0.30, so the plan blocks some and the Governor refuses the rest."""
        from galaxybrain.cloud.budget import Budget, Governor
        from galaxybrain.cloud.provider import CapExceeded, Spec
        cfg = config(max_launch_per_pass=4)
        cfg["cap_usd"] = 0.10
        needs = [{"os": "linux"}, {"docker": "true"}, {"gpu": "true"}, {"os": "linux", "docker": "true"}]

        def run(ttl_s):
            provider = FakeProvider(clock=lambda: NOW)
            gov = Governor(provider, Budget(cfg["cap_usd"], cfg["max_ttl_hours"] * HOUR, cfg["max_instances"], cfg["allowed_types"]), lambda: NOW)
            self.provider = provider
            jobs = [self.A.Job("s%d" % i, n, NOW - 300, ttl_s) for i, n in enumerate(needs, 1)]
            steps = self.A.plan(self.state(jobs), cfg, NOW)
            started, refused = [], []
            for launch in self.kinds(steps, "Launch"):
                try:
                    started.append(gov.create(Spec(launch.type, cfg["region"], cfg["image"], launch.ttl_s, labels=dict(launch.labels))))
                except CapExceeded as exc:
                    refused.append(str(exc))
            return started, refused, self.kinds(steps, "Blocked"), gov.committed_usd()

        started, refused, blocked, committed = run(1800)
        self.assertEqual((4, [], []), (len(started), refused, blocked))
        self.assertAlmostEqual(0.075, committed)
        started, refused, blocked, committed = run(None)          # the jobs do not say: ttl_hours, the long default
        self.assertLess(len(started), 4)
        self.assertTrue(blocked or refused, "the long TTL must hit the cap")
        self.assertLessEqual(committed, cfg["cap_usd"] + 1e-9)


class ConfigBlock(Base):

    def check(self, cfg):
        return self.A.check_config(cfg)

    def test_every_field_is_required(self):
        self.assertEqual([], self.check(config()))
        for key in self.A.AUTOSCALE_KEYS:
            cfg = config()
            del cfg["autoscale"][key]
            self.assertEqual(["autoscale needs %r (there are no built-in values)" % key], self.check(cfg))

    def test_bad_values_are_named(self):
        for auto, word in (({"extra": 1}, "unknown keys"), ({"scale_out_after_s": -1}, "scale_out_after_s"), ({"max_launch_per_pass": 0}, "max_launch_per_pass"),
                           ({"min_nodes": True}, "min_nodes"), ({"ttl_hours": 5}, "over max_ttl_hours"), ({"type_labels": {"t.huge": {}}}, "not in allowed_types"),
                           ({"type_labels": {"t.tiny": {"node": "x"}}}, "may not set"), ({"type_labels": {}}, "non-empty")):
            self.assertIn(word, " ".join(self.check(config(**auto))), auto)

    def test_load_config_refuses_a_bad_block_and_accepts_none(self):
        import json
        import tempfile
        d = tempfile.mkdtemp()
        path = os.path.join(d, CONFIG)
        cfg = config()

        def write(c):
            with open(path, "w") as f:
                json.dump(c, f)
            os.chmod(path, 0o600)

        try:
            write(cfg)
            self.assertIn("autoscale", load_config(d)[0])
            del cfg["autoscale"]["min_nodes"]
            write(cfg)
            with self.assertRaises(ConfigError) as ctx:
                load_config(d)
            self.assertIn("'min_nodes'", str(ctx.exception))
            del cfg["autoscale"]
            write(cfg)
            self.assertNotIn("autoscale", load_config(d)[0])
        finally:
            os.unlink(path)
            os.rmdir(d)


class Purity(Base):

    def test_no_io_no_clock_no_mutation_same_answer(self):
        jobs = [self.job("a", 900, os="linux"), self.job("b", 900, gpu="true")]
        nodes = [self.node("c1", idle=9000, docker="true"), self.node("c2", in_flight=1)]
        st = self.state(jobs, nodes, committed=0.1)
        before = copy.deepcopy([(j.id, j.needs, j.waiting_since) for j in jobs] + [(n.name, n.labels, n.idle_since, n.in_flight) for n in nodes])

        def refuse(*a, **k):
            raise AssertionError("plan did I/O or read a clock")

        saved = (builtins.open, time.time, time.monotonic, socket.socket, subprocess.Popen, os.listdir)
        builtins.open = time.time = time.monotonic = socket.socket = subprocess.Popen = os.listdir = refuse
        try:
            one, two = self.plan(st), self.plan(st)
        finally:
            builtins.open, time.time, time.monotonic, socket.socket, subprocess.Popen, os.listdir = saved
        self.assertEqual(one, two)
        self.assertTrue(one)
        after = [(j.id, j.needs, j.waiting_since) for j in jobs] + [(n.name, n.labels, n.idle_since, n.in_flight) for n in nodes]
        self.assertEqual(before, after)


class Property(Base):
    """Random states, every rule checked on every plan. Seeded, so a failure is reproducible from its seed."""

    LABELS = [{}, {"os": "linux"}, {"docker": "true"}, {"os": "linux", "docker": "true"}, {"gpu": "true"}, {"arch": "arm64"}]

    def random_case(self, rng):
        A = self.A
        jobs = [A.Job("j%d" % i, rng.choice(self.LABELS), NOW - rng.choice([0, 30, 59, 60, 61, 500, 5000])) for i in range(rng.randint(0, 6))]
        nodes = []
        for i in range(rng.randint(0, 6)):
            owned = rng.random() < 0.7
            st = rng.choice([A.LIVE, A.LIVE, A.PENDING])
            busy = rng.random() < 0.3
            labels = dict(rng.choice(self.LABELS))
            labels.setdefault("os", "linux")
            nodes.append(A.Node("n%d" % i, labels, owned, st, 1 if busy else 0, None if busy else NOW - rng.choice([0, 599, 600, 601, 9000])))
        cfg = config(scale_out_after_s=60, idle_teardown_s=600, max_launch_per_pass=rng.randint(1, 3), min_nodes=rng.randint(0, 3), ttl_hours=rng.choice([1, 2, 5]))
        cfg["cap_usd"] = rng.choice([0.01, 0.05, 0.2, 5.0])
        cfg["max_instances"] = rng.randint(1, 8)
        owned_count = sum(1 for n in nodes if n.owned) + rng.randint(0, 2)
        st = A.State(jobs, nodes, rng.choice([0.0, 0.03, 0.15]), owned_count, rng.random() < 0.15, self.provider.price)
        return st, cfg

    def check(self, st, cfg, steps, seed):
        A, block = self.A, cfg["autoscale"]
        msg = "seed %d: %r" % (seed, steps)
        launches = self.kinds(steps, "Launch")
        teardowns = self.kinds(steps, "Teardown")
        by_name = {n.name: n for n in st.nodes}
        self.assertEqual(len(steps), len(launches) + len(teardowns) + len(self.kinds(steps, "Blocked")), msg)
        self.assertEqual(len(teardowns), len({t.node for t in teardowns}), msg)
        for t in teardowns:
            self.assertTrue(by_name[t.node].owned, msg)                                           # never a hand-added machine
        if st.killed:
            self.assertEqual([], launches, msg)
            self.assertEqual(sorted(n.name for n in st.nodes if n.owned), sorted(t.node for t in teardowns), msg)
            return
        ttl_s = int(block["ttl_hours"] * HOUR)
        self.assertLessEqual(len(launches), block["max_launch_per_pass"], msg)
        self.assertLessEqual(st.owned_count + len(launches), max(cfg["max_instances"], st.owned_count), msg)
        cost = sum(self.provider.price(autoscale.Spec(s.type, "r", "i", ttl_s)) * ttl_s / HOUR for s in launches)
        if launches:
            self.assertLessEqual(st.committed_usd + cost, cfg["cap_usd"] + 1e-9, msg)
            self.assertLessEqual(ttl_s, cfg["max_ttl_hours"] * HOUR, msg)
        serving = [n for n in st.nodes if n.state == A.LIVE or (n.owned and n.state == A.PENDING)]
        unmet = [j for j in st.jobs if NOW - j.waiting_since >= block["scale_out_after_s"]
                 and not any(autoscale.matches(j.needs, n.labels, name=n.name) for n in serving)]
        for s in launches:
            fits = [j for j in unmet if autoscale.matches(j.needs, s.labels)]
            self.assertTrue(fits, msg)                                                              # only for unmet, waited-long-enough work
            prices = [self.provider.price(autoscale.Spec(t, "r", "i", ttl_s)) for t in cfg["allowed_types"]
                      if t in block["type_labels"] and autoscale.matches(fits[0].needs, block["type_labels"][t])]
            self.assertEqual(min(prices), self.provider.price(autoscale.Spec(s.type, "r", "i", ttl_s)), msg)
        self.assertEqual(len(launches), len({tuple(sorted(s.reason.split(":")[0].split(" (")[0].split(","))) for s in launches}), msg)
        for t in teardowns:
            n = by_name[t.node]
            self.assertEqual(A.LIVE, n.state, msg)
            self.assertEqual(0, n.in_flight, msg)
            self.assertGreaterEqual(NOW - n.idle_since, block["idle_teardown_s"], msg)
            self.assertFalse(any(autoscale.matches(j.needs, n.labels, name=n.name) for j in st.jobs), msg)     # no flapping
        owned_live = sum(1 for n in st.nodes if n.owned and n.state == A.LIVE)
        self.assertGreaterEqual(owned_live - len(teardowns), min(owned_live, block["min_nodes"]), msg)

    def test_every_rule_holds_on_random_states(self):
        for seed in range(400):
            rng = random.Random(seed)
            st, cfg = self.random_case(rng)
            steps = self.A.plan(st, cfg, NOW)
            self.check(st, cfg, steps, seed)
            self.assertEqual(steps, self.A.plan(st, cfg, NOW), "seed %d: not deterministic" % seed)


#: (rule, the line as it is, the line with the fault planted, the tests that must then fail)
FAULTS = [
    ("1: launch before scale_out_after_s", 'if now - j.waiting_since < block["scale_out_after_s"]:', 'if False:',
     [(Rule1LaunchOnlyForUnmetWork, "test_a_job_that_has_not_waited_scale_out_after_s_starts_nothing")]),
    ("1: a live node that can run it is ignored", 'if any(matches(j.needs, n.labels, name=n.name) for n in could_serve):', 'if False:',
     [(Rule1LaunchOnlyForUnmetWork, "test_no_launch_when_a_live_node_can_run_it_even_a_busy_one")]),
    ("1: a busy node does not count", 'could_serve = [n for n in state.nodes if n.state == LIVE or (n.owned and n.state == PENDING)]',
     'could_serve = [n for n in state.nodes if (n.state == LIVE and not n.in_flight) or (n.owned and n.state == PENDING)]',
     [(Rule1LaunchOnlyForUnmetWork, "test_no_launch_when_a_live_node_can_run_it_even_a_busy_one")]),
    ("7: a machine still booting does not count", 'could_serve = [n for n in state.nodes if n.state == LIVE or (n.owned and n.state == PENDING)]',
     'could_serve = [n for n in state.nodes if n.state == LIVE]',
     [(Rule1LaunchOnlyForUnmetWork, "test_no_second_launch_while_the_first_machine_has_not_joined"), (Rule7NoFlapping, "test_passes_settle_a_launch_is_not_repeated_and_not_undone")]),
    ("2: one launch per job, not per set", 'k = _key(j.needs)', 'k = (j.id,)',
     [(Rule2OnePerSetBoundedPerPass, "test_jobs_with_the_same_needs_share_one_launch")]),
    ("2: no per-pass limit", 'if launched >= block["max_launch_per_pass"]:', 'if False:',
     [(Rule2OnePerSetBoundedPerPass, "test_at_most_max_launch_per_pass_and_the_oldest_set_first")]),
    ("3: the dearest type", 'if best is None or (usd, t) < best:', 'if best is None or (usd, t) > best:',
     [(Rule3CheapestFittingType, "test_the_cheapest_allowed_type_whose_labels_fit"), (Property, "test_every_rule_holds_on_random_states")]),
    ("3: a type outside allowed_types", 'for t in cfg["allowed_types"]:', 'for t in sorted(types):',
     [(Rule3CheapestFittingType, "test_a_type_outside_allowed_types_is_never_chosen")]),
    ("4: the cap is not checked", 'if state.committed_usd + reserved + need > config["cap_usd"] + 1e-9:', 'if False:',
     [(Rule4GovernorInsideThePlan, "test_the_cap_counts_committed_and_this_passes_earlier_launches"), (Property, "test_every_rule_holds_on_random_states")]),
    ("4: earlier launches are not reserved", 'launched, reserved = launched + 1, reserved + need', 'launched, reserved = launched + 1, reserved',
     [(Rule4GovernorInsideThePlan, "test_the_cap_counts_committed_and_this_passes_earlier_launches")]),
    ("4: max_instances is not checked", 'if state.owned_count + launched >= config["max_instances"]:', 'if False:',
     [(Rule4GovernorInsideThePlan, "test_max_instances_counts_owned_machines_and_earlier_launches")]),
    ("4: the TTL ceiling is not checked", 'if block_ttl_s > int(config["max_ttl_hours"] * 3600):', 'if False:',
     [(Rule4GovernorInsideThePlan, "test_a_ttl_over_the_ceiling_is_blocked")]),
    ("5: idle time is not checked", 'if n.in_flight or n.idle_since is None or now - n.idle_since < block["idle_teardown_s"]:', 'if n.in_flight or n.idle_since is None:',
     [(Rule5Teardown, "test_only_a_cloud_owned_node_idle_at_least_idle_teardown_s")]),
    ("5: a node with work in flight is torn down", 'if n.in_flight or n.idle_since is None or now - n.idle_since < block["idle_teardown_s"]:',
     'if now - (n.idle_since or 0) < block["idle_teardown_s"]:',
     [(Rule5Teardown, "test_never_a_node_with_work_in_flight")]),
    ("5: a hand-added machine is torn down", 'owned_live = [n for n in state.nodes if n.owned and n.state == LIVE]', 'owned_live = [n for n in state.nodes if n.state == LIVE]',
     [(Rule5Teardown, "test_only_a_cloud_owned_node_idle_at_least_idle_teardown_s"), (Property, "test_every_rule_holds_on_random_states")]),
    ("5: min_nodes is not kept", 'can_stop = max(0, len(owned_live) - keep)', 'can_stop = len(owned_live)',
     [(Rule5Teardown, "test_min_nodes_are_kept_and_the_longest_idle_goes_first")]),
    ("6: the kill switch is ignored", 'if state.killed:', 'if False:',
     [(Rule6KillSwitch, "test_no_launches_and_every_owned_node_is_torn_down"), (Property, "test_every_rule_holds_on_random_states")]),
    ("6: the kill switch takes a hand-added machine", 'for n in sorted((n for n in state.nodes if n.owned), key=lambda n: n.name):',
     'for n in sorted(state.nodes, key=lambda n: n.name):',
     [(Rule6KillSwitch, "test_no_launches_and_every_owned_node_is_torn_down")]),
    ("7: an idle node that could run waiting work is torn down", 'continue                                             # work it could run is waiting',
     'pass                                             # work it could run is waiting',
     [(Rule7NoFlapping, "test_an_idle_node_that_could_run_waiting_work_is_kept")]),
    ("8: the jobs' TTL is ignored", 'ttl_s = min(block_ttl_s, max(ttls)) if all(ttls) else block_ttl_s   # rule 8', 'ttl_s = block_ttl_s',
     [(Rule8TtlSizedToTheWork, "test_a_launch_lives_as_long_as_its_jobs_need"),
      (Rule8TtlSizedToTheWork, "test_four_shards_fit_the_cap_on_the_fake_provider_where_the_long_ttl_does_not")]),
    ("8: one job's TTL decides for the set", 'ttl_s = min(block_ttl_s, max(ttls)) if all(ttls) else block_ttl_s   # rule 8',
     'ttl_s = min(block_ttl_s, max(t for t in ttls if t)) if any(ttls) else block_ttl_s   # rule 8',
     [(Rule8TtlSizedToTheWork, "test_one_job_that_does_not_say_gets_the_whole_ttl_hours")]),
    ("config: a missing field is allowed", 'bad.append("autoscale needs %r (there are no built-in values)" % key)', 'pass',
     [(ConfigBlock, "test_every_field_is_required")]),
]


class PlantedFaults(unittest.TestCase):

    def mutant(self, old, new):
        with open(autoscale.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(1, src.count(old), "the fault's line is not in autoscale.py exactly once: %r" % old)
        mod = types.ModuleType("galaxybrain.cloud._autoscale_planted")
        mod.__package__ = "galaxybrain.cloud"
        mod.__file__ = autoscale.__file__
        exec(compile(src.replace(old, new), autoscale.__file__ + " (planted fault)", "exec"), mod.__dict__)
        return mod

    def test_each_planted_fault_fails_its_rules_tests(self):
        for rule, old, new, tests in FAULTS:
            mod = self.mutant(old, new)
            for cls, name in tests:
                planted = type("Planted" + cls.__name__, (cls,), {"A": mod})
                result = unittest.TestResult()
                planted(name).run(result)
                self.assertFalse(result.wasSuccessful(), "rule %s: %s.%s still passes with the fault planted" % (rule, cls.__name__, name))

    def test_the_unmutated_module_passes_the_same_tests(self):
        for rule, old, new, tests in FAULTS:
            for cls, name in tests:
                result = unittest.TestResult()
                cls(name).run(result)
                self.assertTrue(result.wasSuccessful(), "%s.%s: %s" % (cls.__name__, name, result.failures + result.errors))


if __name__ == "__main__":
    unittest.main()
