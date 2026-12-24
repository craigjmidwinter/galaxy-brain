"""`gb shard` (galaxybrain/shard.py): one suite as N command jobs, one merged line, and no test silently dropped.

The end-to-end cases run REAL runners: two `Runner` daemons in this process, each ticking in a thread against a scratch state
home and the scratch bus (the single-machine deployment, where the conductor's bus is this file), cloning a throwaway git repo
that holds a small unittest suite. Nothing is mocked between `dispatch.post` and the merged line: placement, the claim, the
worktree, the child, the artifact hash on `job-done`, and the read-back that checks it.

The faults: a dropped module (a shard ran fewer tests than it was given, and the total falls short of the unsharded count), a
failing test, an artifact whose bytes do not hash to what the runner reported, and a shard that could not be placed.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import bus, dispatch, runner as runner_mod, shard, transport  # noqa: E402
from galaxybrain.cloud import autoscale  # noqa: E402

ENV_KEYS = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS", "HOME", "GB_CONDUCTOR", "FABRIC_CONDUCTOR")
FP_A = "SHA256:SHARDAAAASHARDAAAASHARDAAAASHARDAAAASHARDA"
FP_B = "SHA256:SHARDBBBBSHARDBBBBSHARDBBBBSHARDBBBBSHARDB"

SUITE = {
    "test_alpha.py": "import unittest\nclass A(unittest.TestCase):\n" + "".join(
        "    def test_%d(self):\n        pass\n" % i for i in range(3)),
    "test_beta.py": "import unittest\nclass B(unittest.TestCase):\n" + "".join(
        "    def test_%d(self):\n        pass\n" % i for i in range(2)),
    # every shard's test process has a TMPDIR of its own, made by the wrapper
    "test_tmpdir.py": ("import os, tempfile, unittest\nclass T(unittest.TestCase):\n"
                       "    def test_private_tmpdir(self):\n"
                       "        self.assertTrue(os.path.basename(os.environ['TMPDIR']).startswith('gb-shard-'))\n"
                       "        self.assertTrue(tempfile.gettempdir().startswith(os.environ['TMPDIR']))\n"),
    "test_gamma.py": "import unittest\nclass G(unittest.TestCase):\n    def test_one(self):\n        pass\n",
}
TOTAL = 7


def git(args, cwd):
    return subprocess.run(["git"] + args, cwd=cwd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout.decode().strip()


class OwnCursorRunner(runner_mod.Runner):
    """A Runner whose position in the conductor's bus is a file of its OWN.

    The two runners below share one state home (GB_STATE is per process), and `Runner.cursor_path` is
    `state_home()/peers/<conductor>.cursor`, so two plain Runners shared ONE cursor. Each moves it past every line it
    reads, its own job or not, so a job-queued line read first by the OTHER runner was never seen by the runner it was
    for: no claim, no refusal, no log line, and the shard "did not finish within 1020s". That needs the two job-queued
    lines to land in different ticks, which slow signing under a loaded full-suite run made likely and an idle machine
    rare (measured: with 0.6 s between the posts, 3 of 3 runs lost a shard on the shared cursor, 0 of 3 on this one).
    In a real deployment every runner has its own state home, and so its own cursor; this gives each one that here."""

    def cursor_path(self):
        shared = runner_mod.Runner.cursor_path(self)
        return os.path.join(os.path.dirname(shared), "%s@%s" % (self.name, os.path.basename(shared)))


@unittest.skipIf(sys.platform == "win32", "the runner's POSIX child path; Windows has its own ratchet")
class ShardEndToEnd(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-shard-test-")
        self.saved = dict((k, os.environ.get(k)) for k in ENV_KEYS)
        state = os.path.join(self.tmp, "state")
        os.makedirs(state)
        os.environ.update(GB_STATE=state, FABRIC_STATE=state, HOME=self.tmp,
                          GB_BUS=os.path.join(state, "events.jsonl"),
                          FABRIC_BUS=os.path.join(state, "events.jsonl"))
        os.environ.pop("GB_CONDUCTOR", None)          # this state is the conductor: no conductor.json (F7)
        os.environ.pop("FABRIC_CONDUCTOR", None)
        with open(os.path.join(state, "runners"), "w", encoding="utf-8") as f:
            f.write("%s node-a os=linux\n%s node-b os=linux\n" % (FP_A, FP_B))
        self.daemons, self.threads = [], []

    def tearDown(self):
        for d in self.daemons:
            d.stop.set()
        for t in self.threads:
            t.join(10)
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def repo(self):
        repo = os.path.join(self.tmp, "repo")
        tests = os.path.join(repo, "suite", "tests")
        os.makedirs(tests)
        for name, text in SUITE.items():
            with open(os.path.join(tests, name), "w", encoding="utf-8") as f:
                f.write(text)
        git(["init", "-q"], repo)
        git(["add", "."], repo)
        git(["-c", "commit.gpgsign=false", "-c", "user.name=shard test", "-c", "user.email=shard@example.invalid",
             "commit", "-q", "-m", "suite"], repo)
        return repo, git(["rev-parse", "HEAD"], repo)

    def runners(self):
        for name, fp in (("node-a", FP_A), ("node-b", FP_B)):
            d = OwnCursorRunner(name=name, identity={"fingerprint": fp}, bind="127.0.0.1",
                                # the conductor is pinned: this state's gb identity, which signs every dispatch
                                conductor={"name": "conductor", "fingerprint": transport.ensure_identity()["fingerprint"]},
                                fetch=lambda off: bus.read_from(off))
            self.daemons.append(d)
            # one cursor per runner, or a job read first by the other runner is lost (OwnCursorRunner)
            self.assertEqual(len(self.daemons), len(set(x.cursor_path() for x in self.daemons)))

            def loop(d=d):
                while not d.stop.is_set():
                    try:
                        d.tick()
                        d.poll_children()
                    except Exception:              # a tick error must not wedge the test; the bus says what happened
                        pass
                    time.sleep(0.25)
            t = threading.Thread(target=loop, daemon=True)
            t.start()
            self.threads.append(t)

    def run_plan(self, the_plan, repo, nodes=("node-a", "node-b"), post=dispatch.post):
        return shard.execute(the_plan, repo, list(nodes), {}, 900, post, bus.read_from, 0,
                             shard.default_local_log, lambda job_id, job: "", poll_s=0.25, python=sys.executable)

    def test_two_shards_on_two_runners_add_up_to_the_unsharded_suite(self):
        repo, sha = self.repo()
        self.runners()
        the_plan = shard.plan("python:suite", 2, repo, sha)
        self.assertEqual(TOTAL, the_plan["total"])
        self.assertEqual(TOTAL, sum(s["tests"] for s in the_plan["shards"]))
        ok, line, problems, jobs = self.run_plan(the_plan, repo)
        self.assertEqual([], problems)
        self.assertTrue(ok, line)
        self.assertTrue(line.startswith("gb shard: ok, python:suite at %s: 2 shards, 7 tests (unsharded 7), 0 failures"
                                        % sha[:12]), line)
        self.assertEqual(["node-a", "node-b"], [j["node"] for j in jobs])
        queued = [ev for ev in self.events() if ev.get("state") == "job-queued"]
        self.assertEqual([900 - autoscale.BOOT_MARGIN_S] * 2, [ev["job"]["timeout_s"] for ev in queued])
        # the spec a cloud autoscaler would read asks for a machine that lives --shard-ttl, not ttl_hours
        self.assertEqual([900, 900], [autoscale.job_from_spec(ev["job"], 0).ttl_s for ev in queued])

    def test_a_dropped_module_fails_by_count(self):
        """The planted fault: a module falls out of shard 1's list after planning. Every shard still exits 0 with no failures, which a
        merge that only read exit codes would call green; the counts catch it and name the shard."""
        repo, sha = self.repo()
        self.runners()
        the_plan = shard.plan("python:suite", 2, repo, sha)
        dropped = the_plan["shards"][0]["modules"].pop()
        ok, line, problems, _jobs = self.run_plan(the_plan, repo)
        self.assertFalse(ok, line)
        self.assertTrue(line.startswith("gb shard: FAIL"), line)
        self.assertIn("0 failures, 0 errors", line)            # nothing failed: only the count can tell
        self.assertTrue(any(p.startswith("shard 1 on node-a: ran ") for p in problems), (dropped, problems))
        self.assertTrue(any("the unsharded suite has 7" in p for p in problems), problems)

    def test_a_shard_that_cannot_be_placed_withdraws_the_rest(self):
        repo, sha = self.repo()
        cancelled = []
        the_plan = shard.plan("python:suite", 2, repo, sha)
        ok, line, problems, jobs = shard.execute(
            the_plan, repo, ["node-a", "no-such-node"], {}, 900, dispatch.post, bus.read_from, 0,
            shard.default_local_log, lambda *a: "", cancel=lambda job_id, why: cancelled.append(job_id))
        self.assertFalse(ok)
        self.assertIn("not every shard could be placed", line)
        self.assertEqual([j["job_id"] for j in jobs], cancelled)
        self.assertTrue(problems and problems[0].startswith("shard 2: unassigned"), problems)

    def events(self):
        text, _ = bus.read_from(0)
        return [json.loads(raw) for raw in text.splitlines() if raw.strip()]


class ReadingAResult(unittest.TestCase):
    """A result is believed only when its bytes hash to the sha256 the runner put on the event."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-shard-read-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.line = json.dumps({"shard": 1, "of": 1, "tests": 3, "failures": 0, "errors": 0, "skipped": 0, "rc": 0},
                               sort_keys=True)
        import hashlib
        self.sha = hashlib.sha256((self.line + "\n").encode()).hexdigest()

    def event(self, worktree=""):
        return {"state": "job-done", "job": {"job_id": "20261201-120000-abcdef", "artifact": "out/shard-1.json",
                                             "artifact_sha256": self.sha, "worktree": worktree}}

    def test_from_the_worktree(self):
        os.makedirs(os.path.join(self.tmp, "out"))
        with open(os.path.join(self.tmp, "out", "shard-1.json"), "w") as f:
            f.write(self.line + "\n")
        result, source = shard.read_result(self.event(self.tmp), lambda *a: "", lambda *a: "")
        self.assertEqual((3, "worktree"), (result["tests"], source))

    def test_from_the_log_when_the_job_ran_elsewhere(self):
        log = "noise\n" + shard.MARKER + self.line + "\nmore\n"
        result, source = shard.read_result(self.event(), lambda *a: "", lambda *a: log)
        self.assertEqual((3, "runner log"), (result["tests"], source))

    def test_bytes_that_do_not_hash_are_not_believed(self):
        forged = self.line.replace('"tests": 3', '"tests": 9')
        os.makedirs(os.path.join(self.tmp, "out"))
        with open(os.path.join(self.tmp, "out", "shard-1.json"), "w") as f:
            f.write(forged + "\n")
        result, why = shard.read_result(self.event(self.tmp), lambda *a: shard.MARKER + forged + "\n",
                                        lambda *a: (_ for _ in ()).throw(OSError("unreachable")))
        self.assertIsNone(result)
        self.assertIn("no copy of the artifact hashes to %s" % self.sha[:12], why)
        self.assertIn("unreachable", why)

    def test_no_artifact(self):
        result, why = shard.read_result({"state": "job-failed", "job": {"reason": "spawn failed"}},
                                        lambda *a: "", lambda *a: "")
        self.assertIsNone(result)
        self.assertIn("spawn failed", why)


class PlanAndMerge(unittest.TestCase):

    def test_balance_places_every_module_once_largest_first(self):
        per = {"m%d" % i: c for i, c in enumerate([50, 40, 30, 20, 10, 5, 5, 1])}
        shards = shard.balance(per, 3)
        placed = sorted(m for s in shards for m in s["modules"])
        self.assertEqual(sorted(per), placed)
        self.assertEqual(sum(per.values()), sum(s["tests"] for s in shards))
        self.assertLessEqual(max(s["tests"] for s in shards) - min(s["tests"] for s in shards), 50)
        self.assertEqual(shards, shard.balance(dict(reversed(list(per.items()))), 3))     # deterministic

    def plan2(self, total=5):
        return {"suite": "s", "ref": "a" * 40, "of": 2, "total": total,
                "shards": [{"index": 1, "tests": 3, "modules": []}, {"index": 2, "tests": 2, "modules": []}]}

    def test_merge_ok_and_the_sum_check(self):
        jobs = [{"index": 1, "node": "n1"}, {"index": 2, "node": "n2"}]
        good = {1: ({"tests": 3, "rc": 0, "secs": 4}, "worktree"), 2: ({"tests": 2, "rc": 0, "skipped": 1, "secs": 9}, "log")}
        ok, line, problems = shard.merge(self.plan2(), jobs, good)
        self.assertTrue(ok, problems)
        self.assertEqual("gb shard: ok, s at aaaaaaaaaaaa: 2 shards, 5 tests (unsharded 5), 0 failures, 0 errors, "
                         "1 skipped, slowest shard 9.0s", line)
        ok, line, problems = shard.merge(self.plan2(total=6), jobs, good)       # the plan's whole is more than its parts
        self.assertFalse(ok)
        self.assertEqual(["the shards ran 5 tests, the unsharded suite has 6 (-1)"], problems)

    def test_an_unreadable_shard_is_a_failure(self):
        ok, _line, problems = shard.merge(self.plan2(), [{"index": 1, "node": "n1"}],
                                          {1: ({"tests": 3, "rc": 0}, "worktree"), 2: (None, "did not finish")})
        self.assertFalse(ok)
        self.assertIn("shard 2: did not finish", problems)

    def test_suite_names(self):
        self.assertEqual(("python", "galaxy-brain", "tests"), shard.resolve_suite("galaxy-brain"))
        self.assertEqual(("python", "pkg", "t"), shard.resolve_suite("python:pkg:t"))
        self.assertEqual(("playwright", "web", ""), shard.resolve_suite("playwright:web"))
        for bad in ("nope", "python:", "python:/abs", "python:../up", "ruby:x"):
            with self.assertRaises(shard.ShardError):
                shard.resolve_suite(bad)

    def test_shard_ttl_leaves_the_boot_margin(self):
        self.assertEqual(shard.DEFAULT_SHARD_TTL_S - autoscale.BOOT_MARGIN_S, shard.shard_timeout(shard.DEFAULT_SHARD_TTL_S))
        with self.assertRaises(shard.ShardError):
            shard.shard_timeout(autoscale.BOOT_MARGIN_S + 30)


GB = 1 << 30
NOW = 1796000000


def health_line(load1, cpus, mem, age=30, name="n"):
    return {"ts": NOW - age, "state": "runner-health",
            "fab": {"runner": name, "load1": load1, "cpus": cpus, "mem_available_bytes": mem}}


class PlacementByMeasure(unittest.TestCase):
    """Shards go where the measured load and free memory say, never to a node because it was named first. The case that
    asked for it: a node at load 21-32 on 6 cores with about 1 GB free was still being handed shards."""

    def place(self, lines, n, nodes=None, **kw):
        return shard.place(nodes or list(lines), n, lambda name: lines.get(name), now=NOW, **kw)

    def test_a_saturated_node_gets_nothing_and_the_rest_share_by_load(self):
        lines = {"node-busy": health_line(26.4, 6, 1 * GB), "node-a": health_line(0.5, 4, 8 * GB),
                 "node-b": health_line(1.0, 4, 6 * GB)}
        assignment, notes, refused = self.place(lines, 4)
        self.assertEqual(["node-a", "node-b", "node-a", "node-b"], assignment)
        self.assertEqual({"node-busy": "load 4.40 per core (over 1.00)"}, refused)
        self.assertEqual("load 0.12 per core, 8.0 GB available", notes["node-a"])

    def test_a_node_short_of_memory_is_refused_at_any_load(self):
        lines = {"node-tight": health_line(0.1, 8, 1 * GB), "node-a": health_line(2.0, 4, 4 * GB)}
        assignment, _, refused = self.place(lines, 2)
        self.assertEqual(["node-a", "node-a"], assignment)
        self.assertEqual({"node-tight": "1.0 GB available (under 1.5 GB)"}, refused)
        self.assertEqual(["node-tight", "node-tight"], self.place(lines, 2, min_free_gb=0.5)[0])

    def test_the_order_the_nodes_were_named_in_does_not_decide(self):
        lines = {"node-first": health_line(3.0, 4, 8 * GB), "node-second": health_line(0.0, 8, 8 * GB)}
        assignment, _, _ = self.place(lines, 3, nodes=["node-first", "node-second"])
        self.assertEqual(["node-second", "node-second", "node-second"], assignment)
        assignment, _, _ = self.place(lines, 8, nodes=["node-first", "node-second"])
        self.assertEqual(7, assignment.count("node-second"))      # 8 idle cores fill until they tie node-first

    def test_stale_or_missing_health_is_not_a_measurement(self):
        lines = {"node-old": health_line(0.0, 8, 8 * GB, age=3600), "node-silent": None,
                 "node-a": health_line(0.0, 2, 4 * GB)}
        assignment, _, refused = self.place(lines, 2)
        self.assertEqual(["node-a", "node-a"], assignment)
        self.assertEqual("its last runner-health is 3600s old (over 660s)", refused["node-old"])
        self.assertEqual("no runner-health line on the bus", refused["node-silent"])

    def test_no_fit_node_refuses_before_anything_is_posted_and_names_each(self):
        lines = {"node-busy": health_line(30.0, 6, 1 * GB), "node-silent": None}
        with self.assertRaises(shard.ShardError) as caught:
            self.place(lines, 2)
        self.assertEqual("no node is fit for a shard: node-busy: load 5.00 per core (over 1.00); "
                         "node-silent: no runner-health line on the bus", str(caught.exception))

    def test_a_node_that_does_not_report_memory_is_judged_on_load_and_says_so(self):
        lines = {"node-mac": health_line(0.4, 8, None)}
        assignment, notes, _ = self.place(lines, 1)
        self.assertEqual(["node-mac"], assignment)
        self.assertEqual("load 0.05 per core, memory not reported", notes["node-mac"])

    def test_an_older_runner_without_cpus_is_read_as_one_core(self):
        line = health_line(1.5, None, 8 * GB)
        _, _, refused = self.place({"node-old": line, "node-a": health_line(0.0, 2, 8 * GB)}, 1)
        self.assertEqual("load 1.50 per core (over 1.00)", refused["node-old"])


class ARealRunnersHealthLine(unittest.TestCase):
    """The measurement `place` reads is the one a real Runner writes: cpus and available memory on `runner-health`,
    read back off the bus as the whole event (its `ts` is the measurement's age)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-shard-health-")
        self.saved = dict((k, os.environ.get(k)) for k in ENV_KEYS)
        os.environ.update(GB_STATE=self.tmp, FABRIC_STATE=self.tmp, HOME=self.tmp,
                          GB_BUS=os.path.join(self.tmp, "events.jsonl"),
                          FABRIC_BUS=os.path.join(self.tmp, "events.jsonl"))

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_health_line_carries_cpus_and_memory_and_place_reads_it(self):
        d = runner_mod.Runner(name="node-h", identity={"fingerprint": FP_A}, bind="127.0.0.1",
                              conductor={"name": "conductor"}, fetch=lambda off: bus.read_from(off))
        d.health_event()
        ev = shard.bus_health("node-h")
        self.assertEqual("runner-health", ev["state"])
        self.assertEqual(os.cpu_count(), ev["fab"]["cpus"])
        if sys.platform.startswith("linux"):
            self.assertGreater(ev["fab"]["mem_available_bytes"], 0)
        assignment, notes, refused = shard.place(["node-h"], 1, shard.bus_health, max_load=1e9, min_free_gb=0)
        self.assertEqual((["node-h"], {}), (assignment, refused))
        self.assertIn("per core", notes["node-h"])

    def test_mem_available_reads_meminfo_and_none_is_not_measured(self):
        meminfo = os.path.join(self.tmp, "meminfo")
        with open(meminfo, "w") as f:
            f.write("MemTotal:        6033408 kB\nMemFree:          411220 kB\nMemAvailable:    2280000 kB\n")
        self.assertEqual(2280000 * 1024, runner_mod._mem_available(meminfo))
        self.assertIsNone(runner_mod._mem_available(os.path.join(self.tmp, "absent")))


class PythonWrapper(unittest.TestCase):
    """The wrapper's unittest path, run directly in a directory (no runner): the counts, a failing test, a private TMPDIR."""

    def run_wrapper(self, files, modules):
        tmp = tempfile.mkdtemp(prefix="gb-shard-py-")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.makedirs(os.path.join(tmp, "s", "tests"))
        for name, text in files.items():
            with open(os.path.join(tmp, "s", "tests", name), "w") as f:
                f.write(text)
        cfg = {"kind": "python", "dir": "s", "start": "tests", "modules": modules, "index": 1, "of": 1,
               "out": "out/shard-1.json"}
        proc = subprocess.run(shard_argv_here(cfg), cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with open(os.path.join(tmp, "out", "shard-1.json")) as f:
            return proc, json.loads(f.read())

    def test_a_failing_test_is_counted_and_exits_1(self):
        failing = SUITE["test_gamma.py"].replace("pass", "self.fail('planted')")
        proc, result = self.run_wrapper({"test_alpha.py": SUITE["test_alpha.py"], "test_gamma.py": failing,
                                         "test_tmpdir.py": SUITE["test_tmpdir.py"]},
                                        ["test_alpha", "test_gamma", "test_tmpdir"])
        self.assertEqual(1, proc.returncode)
        self.assertEqual((5, 1, 0, 1), (result["tests"], result["failures"], result["errors"], result["rc"]))
        ok, line, problems = shard.merge({"suite": "s", "ref": "a" * 40, "of": 1, "total": 5,
                                          "shards": [{"index": 1, "tests": 5, "modules": []}]},
                                         [{"index": 1, "node": "n"}], {1: (result, "worktree")})
        self.assertFalse(ok)
        self.assertEqual(["shard 1: exit 1", "shard 1: 1 failure(s), 0 error(s): test_gamma.G.test_one"], problems)
        self.assertIn(" 1 failures", line)

    def test_a_module_that_does_not_import_is_an_error_not_a_silence(self):
        proc, result = self.run_wrapper({"test_alpha.py": SUITE["test_alpha.py"]}, ["test_alpha", "test_missing"])
        self.assertEqual(1, proc.returncode)
        self.assertEqual((4, 1), (result["tests"], result["errors"]))


    def test_the_plan_counts_a_module_the_way_its_shard_runs_it(self):
        """Measured on the first proof: a module that imports another module's TestCase runs it AGAIN, and a module that
        imports the package from the suite's working directory only loads from there. The planner credited tests to the
        module that defines them, from inside tests/, and so planned 2492 where every shard together ran 2519."""
        tmp = tempfile.mkdtemp(prefix="gb-shard-count-")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.makedirs(os.path.join(tmp, "s", "tests"))
        os.makedirs(os.path.join(tmp, "s", "pkgx"))
        files = {"pkgx/__init__.py": "VALUE = 1\n",
                 "tests/test_base.py": "import unittest\nclass Base(unittest.TestCase):\n"
                                       "    def test_a(self):\n        pass\n    def test_b(self):\n        pass\n",
                 "tests/test_reuse.py": "import unittest\nimport pkgx\nfrom test_base import Base\n"
                                        "class Own(unittest.TestCase):\n    def test_c(self):\n"
                                        "        self.assertEqual(1, pkgx.VALUE)\n"}
        for name, text in files.items():
            with open(os.path.join(tmp, "s", name), "w") as f:
                f.write(text)
        counted = shard.count_python(os.path.join(tmp, "s"), "tests")
        self.assertEqual({"test_base": 2, "test_reuse": 3}, counted["modules"])
        self.assertEqual(5, counted["total"])
        ran = 0
        for i, module in enumerate(sorted(counted["modules"]), 1):
            cfg = {"kind": "python", "dir": "s", "start": "tests", "modules": [module], "index": i, "of": 2,
                   "out": "out/shard-%d.json" % i}
            proc = subprocess.run(shard_argv_here(cfg), cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(0, proc.returncode, proc.stderr.decode("utf-8", "replace")[-400:])
            with open(os.path.join(tmp, "out", "shard-%d.json" % i)) as f:
                result = json.loads(f.read())
            self.assertEqual(counted["modules"][module], result["tests"], module)
            ran += result["tests"]
        self.assertEqual(counted["total"], ran)


def shard_argv_here(cfg):
    return [sys.executable, "-c", shard.WRAPPER, json.dumps(cfg)]


class PlaywrightWrapper(unittest.TestCase):
    """The wrapper's Playwright path, against a stand-in for `npx playwright test` that prints the JSON reporter's stats."""

    def test_counts_come_from_the_json_reporter_and_the_shard_flag_is_passed(self):
        tmp = tempfile.mkdtemp(prefix="gb-shard-pw-")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.makedirs(os.path.join(tmp, "web"))
        fake = os.path.join(tmp, "fake_pw.py")
        with open(fake, "w") as f:
            f.write("import json, sys\nassert '--shard=2/3' in sys.argv and '--reporter=json' in sys.argv, sys.argv\n"
                    "print(json.dumps({'stats': {'expected': 4, 'unexpected': 1, 'flaky': 1, 'skipped': 2}}))\n"
                    "sys.exit(1)\n")
        cfg = {"kind": "playwright", "dir": "web", "start": "", "modules": [], "index": 2, "of": 3,
               "out": "out/shard-2.json", "argv": [sys.executable, fake]}
        proc = subprocess.run([sys.executable, "-c", shard.WRAPPER, json.dumps(cfg)], cwd=tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(1, proc.returncode, proc.stderr)
        with open(os.path.join(tmp, "out", "shard-2.json")) as f:
            result = json.loads(f.read())
        self.assertEqual((8, 1, 2, 1, 2), (result["tests"], result["failures"], result["skipped"], result["rc"], result["shard"]))
        self.assertIn(shard.MARKER, proc.stdout.decode())

    def test_the_total_comes_from_list(self):
        class Done(object):
            returncode, stdout = 0, b"  [chromium] a.spec.ts:3:1 x\nTotal: 12 tests in 3 files\n"
        self.assertEqual(12, shard.count_playwright("/nowhere", run=lambda *a, **k: Done()))



class NothingOutlivesTheWait(unittest.TestCase):
    """Bosun R3 on gb shard: a shard still queued at the deadline, or on Ctrl-C, is cancelled; only the unfinished ones."""

    def plan(self):
        return {"suite": "s", "kind": "python", "dir": "", "start": "tests", "ref": "a" * 40, "of": 2, "total": 5,
                "shards": [{"index": 1, "tests": 3, "modules": [], "artifact": "out/shard-1.json"},
                           {"index": 2, "tests": 2, "modules": [], "artifact": "out/shard-2.json"}]}

    def run_it(self, read_from, cancelled=None):
        posted, cancelled = [], ([] if cancelled is None else cancelled)

        def post(**kw):
            job_id = "20261206-000000-00000%d" % (len(posted) + 1)
            posted.append(job_id)
            return {"outcome": "queued", "job_id": job_id, "assignee": {"name": "n"}}
        now = [0.0]

        def clock():
            now[0] += 1000.0
            return now[0]
        result = shard.execute(self.plan(), "repo", ["n"], {}, 900, post, read_from, 0,
                               lambda *a: "", lambda *a: "", cancel=lambda job_id, why: cancelled.append((job_id, why)),
                               poll_s=0, clock=clock, sleep=lambda s: None)
        return posted, cancelled, result

    def test_unfinished_shards_are_cancelled_at_the_deadline_and_the_finished_one_is_not(self):
        done = json.dumps({"state": "job-failed", "job": {"job_id": "20261206-000000-000001"}}) + "\n"
        sent = [done]
        posted, cancelled, (ok, line, problems, jobs) = self.run_it(lambda off: (sent.pop() if sent else "", off + 1))
        self.assertFalse(ok)
        self.assertEqual(["20261206-000000-000002"], [c[0] for c in cancelled])
        self.assertIn("did not finish within 1020s", cancelled[0][1])

    def test_ctrl_c_cancels_every_shard_and_still_interrupts(self):
        def interrupted(off):
            raise KeyboardInterrupt
        cancelled = []
        with self.assertRaises(KeyboardInterrupt):
            self.run_it(interrupted, cancelled)
        self.assertEqual(["20261206-000000-000001", "20261206-000000-000002"], [c[0] for c in cancelled])
        self.assertEqual({"gb shard: interrupted"}, {c[1] for c in cancelled})

    def test_a_failing_bus_read_cancels_every_shard_and_still_raises(self):
        def broken(off):
            raise OSError("bus unreadable")
        cancelled = []
        with self.assertRaises(OSError):
            self.run_it(broken, cancelled)
        self.assertEqual(["20261206-000000-000001", "20261206-000000-000002"], [c[0] for c in cancelled])
        self.assertEqual({"gb shard: the wait failed (OSError)"}, {c[1] for c in cancelled})

    def test_withdraw_skips_the_finished_and_survives_a_failed_cancel(self):
        cancelled = []
        jobs = [{"job_id": "j1"}, {"job_id": "j2"}]
        shard.withdraw(jobs, {"j1": {}}, lambda job_id, why: cancelled.append(job_id), "x")
        self.assertEqual(["j2"], cancelled)
        failing = []

        def flaky(job_id, why):
            failing.append(job_id)
            raise OSError("down")
        shard.withdraw(jobs, {}, flaky, "x")                # one failed cancel does not stop the next
        self.assertEqual(["j1", "j2"], failing)


class PlanningRunsRefCodeBounded(unittest.TestCase):
    """Bosun R2 on gb shard: planning runs the ref's code here, so with a scrubbed env, a timeout, and no npm download."""

    def test_the_plan_env_carries_no_token_and_no_real_home(self):
        old = dict(os.environ)
        try:
            os.environ["GB_SHARD_TEST_TOKEN"] = "secret-value"
            os.environ["PATH"] = old.get("PATH", "/usr/bin")
            env = shard.plan_env("/scratch")
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertNotIn("GB_SHARD_TEST_TOKEN", env)
        self.assertNotIn("secret-value", " ".join(env.values()))
        self.assertEqual("/scratch", env["HOME"])
        self.assertEqual("/scratch", env["GB_STATE"])
        self.assertEqual("/scratch", env["TMPDIR"])
        self.assertEqual(os.environ.get("PATH", "/usr/bin"), env["PATH"])
        self.assertLessEqual(set(env) - {"HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP", "GB_STATE", "FABRIC_STATE",
                                         "GB_BUS", "FABRIC_BUS", "npm_config_offline"},
                             set(shard.PLAN_ENV_KEEP))

    def test_playwright_is_counted_without_install_with_a_timeout_and_the_scrubbed_env(self):
        seen = {}

        class Done(object):
            returncode, stdout = 0, b"Total: 3 tests in 1 file\n"

        def run(argv, **kw):
            seen.update(argv=argv, **kw)
            return Done()
        self.assertEqual(3, shard.count_playwright("/nowhere", run=run))
        self.assertEqual(["npx", "--no-install", "playwright", "test", "--list"], seen["argv"])
        self.assertEqual(shard.PLAN_TIMEOUT_S, seen["timeout"])
        self.assertNotEqual(os.path.expanduser("~"), seen["env"]["HOME"])

    def test_the_plan_env_is_npm_offline(self):
        self.assertEqual("true", shard.plan_env("/scratch")["npm_config_offline"])     # Bosun D

    @staticmethod
    def _pid_alive(pid):
        try:
            with open("/proc/%d/stat" % pid) as f:
                return f.read().split(") ")[-1][:1] != "Z"
        except OSError:
            try:
                os.kill(pid, 0)
            except OSError:
                return False
            return not os.path.isdir("/proc")

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX")
    def test_a_clean_exit_ends_the_group_too(self):
        """Bosun F5: the group was killed only on a timeout. A child that exits 0 and leaves a helper running
        in its group no longer leaves it behind."""
        tmp = tempfile.mkdtemp(prefix="gb-shard-f5-")
        self.addCleanup(shutil.rmtree, tmp, True)
        pidfile = os.path.join(tmp, "grandchild")
        code = ("import subprocess, sys, os\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                "open(sys.argv[1] + '.tmp', 'w').write(str(p.pid)); os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n")
        done = shard.run_bounded([sys.executable, "-c", code, pidfile], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, timeout=30)
        self.assertEqual(0, done.returncode)
        with open(pidfile) as f:
            pid = int(f.read())
        deadline = time.time() + 5
        while self._pid_alive(pid) and time.time() < deadline:
            time.sleep(0.1)
        still = self._pid_alive(pid)
        if still:
            os.kill(pid, 9)
        self.assertFalse(still, "the helper %d outlived a clean exit" % pid)

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX")
    def test_a_clean_exit_with_a_helper_on_the_pipe_returns_at_once(self):
        """Daisy B1 on d320e301: with PIPEs (as count_python uses them), a child that exits 0 and leaves a helper
        of its group holding stdout made one long communicate() sit out the whole timeout and report it as a
        timeout. Now the exit is seen within a step, the group is ended, and the result is the clean exit."""
        tmp = tempfile.mkdtemp(prefix="gb-shard-b1-")
        self.addCleanup(shutil.rmtree, tmp, True)
        pidfile = os.path.join(tmp, "helper")
        code = ("import subprocess, sys, os\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                "open(sys.argv[1] + '.tmp', 'w').write(str(p.pid)); os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
                "print('counted')\n")
        t0 = time.monotonic()
        done = shard.run_bounded([sys.executable, "-c", code, pidfile], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, timeout=20)
        took = time.monotonic() - t0
        self.assertEqual(0, done.returncode)
        self.assertIn(b"counted", done.stdout)
        self.assertLess(took, 6, "a clean exit waited %.1fs on a helper's pipe" % took)
        with open(pidfile) as f:
            pid = int(f.read())
        deadline = time.time() + 5
        while self._pid_alive(pid) and time.time() < deadline:
            time.sleep(0.1)
        still = self._pid_alive(pid)
        if still:
            os.kill(pid, 9)
        self.assertFalse(still, "the helper %d outlived the clean exit" % pid)

    @unittest.skipUnless(os.name == "posix", "sessions are POSIX")
    def test_a_timeout_returns_even_when_an_escaped_grandchild_holds_the_pipe(self):
        """Bosun F4: after the kill, communicate() read the pipes to EOF, and a grandchild in a session of its
        own (out of the group's reach) held them open: 12.6 s against a 2 s timeout, and never with a daemon."""
        tmp = tempfile.mkdtemp(prefix="gb-shard-f4-")
        self.addCleanup(shutil.rmtree, tmp, True)
        pidfile = os.path.join(tmp, "escaped")
        code = ("import subprocess, sys, os, time\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
                "open(sys.argv[1] + '.tmp', 'w').write(str(p.pid)); os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
                "time.sleep(60)\n")

        def reap():
            try:
                with open(pidfile) as f:
                    os.kill(int(f.read()), 9)
            except (OSError, ValueError):
                pass
        self.addCleanup(reap)
        t0 = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            shard.run_bounded([sys.executable, "-c", code, pidfile], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=2)
        took = time.monotonic() - t0
        self.assertTrue(os.path.exists(pidfile), "the escaped grandchild never started; the test proves nothing")
        self.assertLess(took, 6, "run_bounded waited %.1fs on a pipe an escaped grandchild holds" % took)

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX")
    def test_a_timeout_kills_the_grandchildren_too(self):
        """Daisy n2: subprocess.run's timeout killed only the child, so a test module's (or npx's) own children
        kept running. run_bounded kills the child's whole process group."""
        tmp = tempfile.mkdtemp(prefix="gb-shard-n2-")
        self.addCleanup(shutil.rmtree, tmp, True)
        pidfile = os.path.join(tmp, "grandchild")
        code = ("import subprocess, sys, time\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
                "open(sys.argv[1] + '.tmp', 'w').write(str(p.pid)); __import__('os').rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
                "time.sleep(120)\n")
        with self.assertRaises(subprocess.TimeoutExpired):
            # DEVNULL, not PIPE: with a pipe, a surviving grandchild would hold it open and hang the test
            # instead of failing it
            shard.run_bounded([sys.executable, "-c", code, pidfile], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=5)
        self.assertTrue(os.path.exists(pidfile), "the grandchild never started; the test proves nothing")
        with open(pidfile) as f:
            pid = int(f.read())

        def alive():
            try:
                with open("/proc/%d/stat" % pid) as f:
                    return f.read().split(") ")[-1][:1] != "Z"     # a zombie is dead, only not yet reaped
            except OSError:
                try:
                    os.kill(pid, 0)
                except OSError:
                    return False
                return not os.path.isdir("/proc")
        deadline = time.time() + 5
        while alive() and time.time() < deadline:
            time.sleep(0.1)
        still = alive()
        if still:
            os.kill(pid, 9)
        self.assertFalse(still, "the grandchild %d outlived the timeout" % pid)

    def test_a_hanging_count_is_a_refusal_not_a_hang(self):
        def run(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        with self.assertRaises(shard.ShardError) as caught:
            shard.count_playwright("/nowhere", run=run)
        self.assertIn("ran past", str(caught.exception))


class WaitSplitsOnNewlineOnly(unittest.TestCase):
    """Finding F6 of the #2 review (8f23ba31): `wait` used str.splitlines(), which also breaks on U+2028, U+2029, U+0085 and
    \\x1c-\\x1e; the bus is written with ensure_ascii=False, so one of those raw inside a terminal line split it in two
    unparseable halves and the job's end was never seen."""

    def test_a_terminal_line_holding_unicode_line_breaks_is_seen(self):
        import json as _json
        from galaxybrain import events as _events, shard as _shard
        state = sorted(_events.TERMINAL_JOB_STATES)[0]
        line = _json.dumps({"state": state, "job": {"job_id": "j1"}, "msg": "a\u2028b\u2029c\u0085d\x1ce"}, ensure_ascii=False)
        self.assertGreater(len(line.splitlines()), 1, "the fixture really holds a splitlines() break")
        found = _shard.wait(["j1"], lambda off: (line + "\n", off + 1), 0, deadline_s=0, sleep=lambda s: None)
        self.assertEqual(state, found["j1"]["state"])


class AForgedTerminalDoesNotEndTheWait(unittest.TestCase):
    """The security review's N5: a runner that refuses a forged job-queued names whatever job_id the forger chose, and
    the conductor's mirror copies that line in. It must not end a shard wait for a genuine job of that id."""

    J = "20261209-120000-0000aa"

    def wait(self, *events, **kw):
        sent = ["".join(json.dumps(e) + "\n" for e in events)]
        now = [0.0]

        def clock():
            now[0] += 10.0
            return now[0]
        return shard.wait([self.J], lambda off: ((sent.pop(0) if sent else ""), off + 1), 0, 25,
                          poll_s=0, clock=clock, sleep=lambda s: None, **kw)

    def test_a_refusal_from_another_origin_does_not_end_the_wait(self):
        forged = {"state": "job-refused", "job": {"job_id": self.J, "reason": "probe failed"}, "origin": "node-b"}
        self.assertEqual({}, self.wait(forged, origins={self.J: {"node-a"}}))

    def test_a_forgery_notice_never_ends_the_wait_even_from_the_assignee(self):
        notice = {"state": "job-refused", "origin": "node-a",
                  "job": {"job_id": self.J, "recorded": False, "signature": "unsigned"}}
        self.assertEqual({}, self.wait(notice, origins={self.J: {"node-a"}}))
        self.assertEqual({}, self.wait(dict(notice, origin=None)))

    def test_the_assignees_own_answer_and_a_local_one_end_it(self):
        forged = {"state": "job-refused", "job": {"job_id": self.J}, "origin": "node-b"}
        genuine = {"state": "job-done", "job": {"job_id": self.J}, "origin": "node-a"}
        got = self.wait(forged, genuine, origins={self.J: {"node-a"}})
        self.assertEqual("job-done", got[self.J]["state"])
        local = {"state": "job-failed", "job": {"job_id": self.J}}       # the conductor's own bus: no origin
        self.assertEqual("job-failed", self.wait(local, origins={self.J: {"node-a"}})[self.J]["state"])

    def test_expected_origins_are_the_assignees_peer_name_and_inventory_name(self):
        jobs = [{"job_id": self.J, "node": "node-a", "fingerprint": FP_A},
                {"job_id": "20261209-120000-0000bb", "node": "node-b", "fingerprint": FP_B}]
        peers = [{"name": "node-a-peer", "fingerprint": FP_A}, {"name": "intruder", "fingerprint": "SHA256:x"}]
        self.assertEqual({self.J: {"node-a", "node-a-peer"}, "20261209-120000-0000bb": {"node-b"}},
                         shard.expected_origins(jobs, peers))

    def test_execute_waits_only_for_the_assignees_origin(self):
        plan = {"suite": "s", "kind": "python", "dir": "", "start": "tests", "ref": "a" * 40, "of": 1, "total": 1,
                "shards": [{"index": 1, "tests": 1, "modules": [], "artifact": "out/shard-1.json"}]}

        def post(**kw):
            return {"outcome": "queued", "job_id": self.J, "assignee": {"name": "node-a", "fingerprint": FP_A}}
        forged = {"state": "job-refused", "job": {"job_id": self.J}, "origin": "node-b"}
        sent = [json.dumps(forged) + "\n"]
        now, cancelled = [0.0], []

        def clock():
            now[0] += 1000.0
            return now[0]
        ok, line, problems, _jobs = shard.execute(
            plan, "repo", ["node-a"], {}, 900, post, lambda off: ((sent.pop() if sent else ""), off + 1), 0,
            lambda *a: "", lambda *a: "", cancel=lambda job_id, why: cancelled.append(job_id), poll_s=0,
            clock=clock, sleep=lambda s: None, peers=[{"name": "node-a", "fingerprint": FP_A}])
        self.assertFalse(ok)
        self.assertEqual([self.J], cancelled, "the forged refusal ended the wait, so the shard was not withdrawn")


if __name__ == "__main__":
    unittest.main()
