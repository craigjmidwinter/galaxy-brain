"""Tests for the Fabric TUI bus-fold model and the `fab --once/--json` CLI (wave 1).

These are the wave-1 acceptance: the fold surfaces the right resources from the frozen fixture,
the fold RULES from the handoff hold (up-if-speaking, never-seen, latest-state, sticky-error),
the k9s status mapping is right, and the `--once`/`--json` CLI renders from the same model. The
fixture (`tests/fixtures/tui/bus-sample.jsonl`) is SYNTHETIC, written deterministically by
`tools/synth_tui_bus.py` (fixed seed, no input file): a conductor's bus with 2 runners (host-a,
host-b, mirrored with origin/origin_offset), 3 jobs, 2 sessions, and cockpit hook churn the fold
must ignore. Regenerate it with that script rather than editing it by hand.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import lanes, projects
from galaxybrain.tui import busfold
from galaxybrain.tui import model
from galaxybrain.tui import screen

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "fixtures", "tui", "bus-sample.jsonl")

# The freshest event in the fixture (host-a's last heartbeat); folds are judged for staleness
# against a `now` at this instant so both runners read `up` rather than flapping stale as
# wall-clock time passes.
FIXTURE_NOW = 1773489600

HOSTA_FP = "SHA256:EXAMPLEaxampleEXAMPLEexampleEXAMPLEexample0"
HOSTB_FP = "SHA256:EXAMPLEexampleEXAMPLEexampleEXAMPLEexample0"


def read_fixture():
    with open(FIXTURE, "r", encoding="utf-8") as f:
        return f.read()


class FoldSurfaceTests(unittest.TestCase):
    """The fold surfaces exactly the runners/jobs/sessions the fixture contains."""

    def setUp(self):
        self.state = busfold.fold(read_fixture(), {}, {}, now=FIXTURE_NOW)

    def test_runners_present(self):
        self.assertEqual(set(self.state.runners), {"host-a", "host-b"})

    def test_jobs_present(self):
        self.assertEqual(set(self.state.jobs), {
            "20260314-101500-ad09bb",
            "20260314-104000-a19291",
            "20260314-110640-bfef1b",
        })

    def test_sessions_present(self):
        # Sessions are keyed by the runner/name pair so two runners cannot collide.
        self.assertEqual(set(self.state.sessions),
                         {"host-b/demo", "host-b/alpha"})

    def test_non_fabric_lines_ignored(self):
        # The fixture carries cockpit hook churn (working/done/idle); none of it becomes
        # a runner/job/session row.
        for name in self.state.runners:
            self.assertIn(name, ("host-a", "host-b"))


class FoldMetricFieldTests(unittest.TestCase):
    """The operational facts the fold now carries so the tables match k9s's density: a runner's
    load1/disk_free_bytes off the heartbeat, a job's ref/requester off the spec."""

    def test_runner_health_captures_load_and_disk(self):
        line = json.dumps({
            "ts": 1000, "session": "runner/box", "state": "runner-health",
            "fab": {"jobs_running": 1, "agent_auth": {"state": "ok"},
                    "load1": 0.42, "disk_free_bytes": 9876543210},
        })
        fr = busfold.fold(line + "\n", {}, {}, now=1000).runners["box"]
        self.assertAlmostEqual(fr.load1, 0.42)
        self.assertEqual(fr.disk_free_bytes, 9876543210)

    def test_runner_metrics_absent_are_none_not_zero(self):
        # A heartbeat with no metrics must leave them None (renders as `-`), never a fake 0.
        line = json.dumps({
            "ts": 1000, "session": "runner/bare", "state": "runner-health",
            "fab": {"jobs_running": 0, "agent_auth": {"state": "ok"}},
        })
        fr = busfold.fold(line + "\n", {}, {}, now=1000).runners["bare"]
        self.assertIsNone(fr.load1)
        self.assertIsNone(fr.disk_free_bytes)

    def test_job_captures_ref_and_requester(self):
        line = json.dumps({
            "ts": 1000, "session": "job/j9", "state": "job-running",
            "job": {"requester": "conductor", "ref": "7c8f2ad33d185ba91fb71864462af5d1ea6a20ac",
                    "assignee": {"name": "box"}},
        })
        fj = busfold.fold(line + "\n", {}, {}, now=1000).jobs["j9"]
        self.assertEqual(fj.requester, "conductor")
        self.assertEqual(fj.ref, "7c8f2ad33d185ba91fb71864462af5d1ea6a20ac")

    def test_a_forgery_notice_does_not_end_a_job_or_rename_its_assignee(self):
        """A'' review C1: the TUI folds the same notice the budget does."""
        lines = [json.dumps({"ts": 1000, "session": "job/j7", "state": "job-running",
                             "job": {"job_id": "j7", "assignee": {"name": "box"}}}),
                 json.dumps({"ts": 1001, "session": "job/j7", "state": "job-refused",
                             "job": {"job_id": "j7", "recorded": False, "signature": "unsigned",
                                     "assignee": {"name": "forger"}}})]
        fj = busfold.fold("\n".join(lines) + "\n", {}, {}, now=1001).jobs["j7"]
        self.assertEqual(("job-running", "box"), (fj.state, fj.assignee))
        self.assertEqual("ok", model._job_status(fj))

    def test_a_retryable_session_refusal_leaves_the_request_pending(self):
        """A'' review C2: seen-set-full is not a final answer; the request is still pending, not a red row."""
        lines = [json.dumps({"ts": 1000, "session": "fsession/box/s1", "state": "session-requested",
                             "sess": {"name": "s1", "runner": "box"}}),
                 json.dumps({"ts": 1001, "session": "fsession/box/s1", "state": "session-refused",
                             "sess": {"name": "s1", "runner": "box", "outcome": "refused",
                                      "signature": "seen-set-full", "retryable": True}})]
        fs = busfold.fold("\n".join(lines) + "\n", {}, {}, now=1001).sessions["box/s1"]
        self.assertEqual("session-requested", fs.state)
        self.assertFalse(fs.errored)
        self.assertEqual("warn", model._session_status(fs))
        final = json.dumps({"ts": 1002, "session": "fsession/box/s1", "state": "session-refused",
                            "sess": {"name": "s1", "runner": "box", "reason": "probe failed"}})
        fs = busfold.fold("\n".join(lines + [final]) + "\n", {}, {}, now=1002).sessions["box/s1"]
        self.assertEqual("session-refused", fs.state)
        self.assertTrue(fs.errored)

    def test_job_ref_requester_default_empty(self):
        line = json.dumps({
            "ts": 1000, "session": "job/j0", "state": "job-queued", "job": {},
        })
        fj = busfold.fold(line + "\n", {}, {}, now=1000).jobs["j0"]
        self.assertEqual(fj.ref, "")
        self.assertEqual(fj.requester, "")


class FoldRuleTests(unittest.TestCase):
    """The handoff's fold rules, each isolated."""

    def test_runner_up_if_speaking_health_only(self):
        # A runner heard ONLY via runner-health, never runner-online, is still up. Trusting
        # only the online transition would leave it reading `?` forever.
        line = json.dumps({
            "ts": 1000, "session": "runner/loner", "state": "runner-health",
            "msg": "", "fab": {"jobs_running": 0, "agent_auth": {"state": "verified-ok"}},
        })
        state = busfold.fold(line + "\n", {}, {}, now=1000)
        self.assertIn("loner", state.runners)
        self.assertEqual(state.runners["loner"].status, "up")

    def test_never_seen_not_dropped(self):
        # A machine in the inventory the bus never mentioned renders never-seen, not absent.
        inventory = {"SHA256:ghostghostghostghostghostghostghostghost":
                     {"name": "ghostrunner", "labels": {"os": "linux"}}}
        state = busfold.fold(read_fixture(), inventory, {}, now=FIXTURE_NOW)
        self.assertIn("ghostrunner", state.runners)
        self.assertEqual(state.runners["ghostrunner"].status, "never-seen")
        # It carries its inventory labels and its last_ts is 0 (no evidence).
        self.assertEqual(state.runners["ghostrunner"].labels, {"os": "linux"})
        self.assertEqual(state.runners["ghostrunner"].last_ts, 0)

    def test_never_seen_does_not_hide_real_runners(self):
        inventory = {"SHA256:ghostghostghostghostghostghostghostghost":
                     {"name": "ghostrunner", "labels": {}}}
        state = busfold.fold(read_fixture(), inventory, {}, now=FIXTURE_NOW)
        self.assertEqual(set(state.runners), {"host-a", "host-b", "ghostrunner"})

    def test_runner_offline_is_offline_when_last_word(self):
        text = "\n".join([
            json.dumps({"ts": 10, "session": "runner/r", "state": "runner-online",
                        "fab": {"bind": "127.0.0.1", "fingerprint": "SHA256:x"}}),
            json.dumps({"ts": 20, "session": "runner/r", "state": "runner-offline",
                        "fab": {}}),
        ])
        state = busfold.fold(text, {}, {}, now=25)
        self.assertEqual(state.runners["r"].status, "offline")

    def test_health_after_offline_is_up_again(self):
        # up-if-speaking: a health line after an offline means the runner came back.
        text = "\n".join([
            json.dumps({"ts": 20, "session": "runner/r", "state": "runner-offline",
                        "fab": {}}),
            json.dumps({"ts": 30, "session": "runner/r", "state": "runner-health",
                        "fab": {"jobs_running": 0}}),
        ])
        state = busfold.fold(text, {}, {}, now=35)
        self.assertEqual(state.runners["r"].status, "up")

    def test_runner_stale_when_last_seen_long_ago(self):
        text = json.dumps({"ts": 100, "session": "runner/r", "state": "runner-health",
                           "fab": {}})
        state = busfold.fold(text, {}, {}, now=100 + busfold.STALE_AFTER_S + 1)
        self.assertEqual(state.runners["r"].status, "stale")

    def test_jobs_fold_to_latest_state(self):
        jobs = busfold.fold(read_fixture(), {}, {}, now=FIXTURE_NOW).jobs
        self.assertEqual(jobs["20260314-101500-ad09bb"].state, "job-failed")
        self.assertEqual(jobs["20260314-104000-a19291"].state, "job-failed")
        self.assertEqual(jobs["20260314-110640-bfef1b"].state, "job-done")

    def test_failed_job_carries_sticky_errored(self):
        jobs = busfold.fold(read_fixture(), {}, {}, now=FIXTURE_NOW).jobs
        self.assertTrue(jobs["20260314-101500-ad09bb"].errored)
        self.assertFalse(jobs["20260314-110640-bfef1b"].errored)

    def test_runner_labels_from_inventory_are_authoritative(self):
        # A runner seen on the bus picks up its human-verified inventory labels (matched by
        # name), which override any self-report — labels.py's whole point.
        inventory = {HOSTA_FP: {"name": "host-a", "labels": {"os": "macos", "gpu": "true"}}}
        state = busfold.fold(read_fixture(), inventory, {}, now=FIXTURE_NOW)
        self.assertEqual(state.runners["host-a"].labels, {"os": "macos", "gpu": "true"})


class StatusMappingTests(unittest.TestCase):
    """The fold facts map to the right k9s row colours, and error is sticky."""

    def _rows_by_id(self, resource_name, state):
        resource = model.resource_by_name_or_alias(resource_name)
        return {row.id: row for row in resource.build(state)}

    def test_runner_status_mapping(self):
        state = busfold.fold(read_fixture(), {}, {}, now=FIXTURE_NOW)
        rows = self._rows_by_id("runners", state)
        # Both runners spoke within the stale window at FIXTURE_NOW -> ok.
        self.assertEqual(rows["host-a"].status, "ok")
        self.assertEqual(rows["host-b"].status, "ok")

    def test_never_seen_maps_to_inert(self):
        inventory = {"SHA256:ghostghostghostghostghostghostghostghost":
                     {"name": "ghostrunner", "labels": {}}}
        state = busfold.fold(read_fixture(), inventory, {}, now=FIXTURE_NOW)
        rows = self._rows_by_id("runners", state)
        self.assertEqual(rows["ghostrunner"].status, "inert")

    def test_stale_runner_maps_to_warn(self):
        text = json.dumps({"ts": 100, "session": "runner/r", "state": "runner-health",
                           "fab": {}})
        state = busfold.fold(text, {}, {}, now=100 + busfold.STALE_AFTER_S + 1)
        rows = self._rows_by_id("runners", state)
        self.assertEqual(rows["r"].status, "warn")

    def test_job_status_mapping(self):
        state = busfold.fold(read_fixture(), {}, {}, now=FIXTURE_NOW)
        rows = self._rows_by_id("jobs", state)
        self.assertEqual(rows["20260314-101500-ad09bb"].status, "error")   # failed
        self.assertEqual(rows["20260314-110640-bfef1b"].status, "ok")      # done

    def test_error_is_sticky(self):
        # A job that failed, then a later out-of-order job-running line: the LATEST state is
        # running, but the row must stay error — a healthy update never clears a known fault.
        text = "\n".join([
            json.dumps({"ts": 10, "session": "job/j1", "state": "job-queued",
                        "job": {"job_id": "j1"}}),
            json.dumps({"ts": 20, "session": "job/j1", "state": "job-failed",
                        "job": {"job_id": "j1", "outcome": "failed"}}),
            json.dumps({"ts": 30, "session": "job/j1", "state": "job-running",
                        "job": {"job_id": "j1"}}),
        ])
        state = busfold.fold(text, {}, {}, now=40)
        # Latest state folds to running...
        self.assertEqual(state.jobs["j1"].state, "job-running")
        # ...but the sticky error flag is set and the row colour stays error.
        self.assertTrue(state.jobs["j1"].errored)
        rows = self._rows_by_id("jobs", state)
        self.assertEqual(rows["j1"].status, "error")

    def test_session_refused_is_error(self):
        state = busfold.fold(read_fixture(), {}, {}, now=FIXTURE_NOW)
        rows = self._rows_by_id("sessions", state)
        self.assertEqual(rows["host-b/demo"].status, "error")     # refused
        self.assertEqual(rows["host-b/alpha"].status, "inert")    # ended

    def test_peer_admitted_mapping(self):
        admitted = {HOSTB_FP: "host-b"}
        state = busfold.fold(read_fixture(), {}, admitted, now=FIXTURE_NOW)
        rows = self._rows_by_id("peers", state)
        self.assertEqual(rows[HOSTB_FP].status, "ok")     # admitted
        self.assertEqual(rows[HOSTB_FP].cells["ADMITTED"], "yes")
        # host-a's fingerprint is seen on the bus but not admitted -> attention.
        self.assertIn(HOSTA_FP, rows)
        self.assertEqual(rows[HOSTA_FP].status, "warn")


class RegistryTests(unittest.TestCase):
    """The resource registry resolves names and aliases and exposes every resource."""

    def test_all_resources(self):
        names = [r.name for r in model.all_resources()]
        # `agents` is FIRST and therefore the landing view: `fab` opens on the conversations,
        # not the control plane.
        self.assertEqual(names, ["agents", "runners", "sessions", "jobs", "peers", "projects",
                                 "lanes"])

    def test_aliases_resolve(self):
        for alias, name in (("ru", "runners"), ("se", "sessions"),
                            ("jo", "jobs"), ("pe", "peers"),
                            ("ps", "projects"), ("pr", "projects"),
                            ("ag", "agents"), ("a", "agents")):
            self.assertEqual(model.resource_by_name_or_alias(alias).name, name)

    def test_case_and_space_tolerant(self):
        self.assertEqual(model.resource_by_name_or_alias(" Runners ").name, "runners")

    def test_unknown_resource_is_none(self):
        self.assertIsNone(model.resource_by_name_or_alias("directors"))


class CliTests(unittest.TestCase):
    """The `fab --once/--json` CLI path, exercised end-to-end via bin/fab."""

    def _run(self, *args):
        env = dict(os.environ)
        env["GB_BUS"] = FIXTURE
        env["FABRIC_BUS"] = FIXTURE
        # Point state_home at an empty dir so no real inventory/admitted files leak in.
        env["GB_STATE"] = os.path.join(REPO_ROOT, "tests", "fixtures", "tui", "_nostate")
        env["FABRIC_STATE"] = os.path.join(REPO_ROOT, "tests", "fixtures", "tui", "_nostate")
        env["PYTHONUTF8"] = "1"
        proc = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "bin", "fab")] + list(args),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, encoding="utf-8", errors="replace")
        return proc

    def test_json_jobs(self):
        proc = self._run("jobs", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["resource"], "jobs")
        ids = {row["id"]: row for row in payload["rows"]}
        self.assertEqual(set(ids), {
            "20260314-101500-ad09bb",
            "20260314-104000-a19291",
            "20260314-110640-bfef1b",
        })
        self.assertEqual(ids["20260314-110640-bfef1b"]["status"], "ok")
        self.assertEqual(ids["20260314-101500-ad09bb"]["status"], "error")
        self.assertEqual(ids["20260314-110640-bfef1b"]["cells"]["STATE"], "done")


    def test_the_json_envelope_is_the_same_contract_for_every_resource(self):
        """`fab --json` is a machine-readable surface, so its SHAPE is a contract.

        The tests around this one check values — which jobs, which status. None checked the
        envelope, and the envelope is what a script actually depends on: it keys rows by `id`,
        looks columns up by name, and trusts that a cell is a string it can print. Documented
        in `docs/CLI.md` §17a's "`fab --json` — the shape"; asserted here so the document and
        the output cannot drift apart.

        Every resource, not one: a new view that returned a different shape would be a silent
        break for anyone scripting the others.
        """
        for resource in ("runners", "jobs", "sessions", "peers", "projects"):
            proc = self._run(resource, "--json")
            self.assertEqual(proc.returncode, 0, "%s: %s" % (resource, proc.stderr))
            payload = json.loads(proc.stdout)

            # The one extension: `sessions` carries a top-level `snoozed` list (brainstem's
            # project snooze), which the jump list reads. Every other resource is unchanged.
            want = ["columns", "resource", "rows"] + (["snoozed"] if resource == "sessions" else [])
            self.assertEqual(want, sorted(payload), "%s: envelope keys changed" % resource)
            self.assertEqual(resource, payload["resource"])
            columns = payload["columns"]
            self.assertTrue(columns, "%s: no columns" % resource)
            self.assertEqual(list(columns), [c for c in columns if isinstance(c, str)],
                             "%s: a column name is not a string" % resource)

            for row in payload["rows"]:
                self.assertEqual(["cells", "fresh_ts", "id", "status"], sorted(row),
                                 "%s: row keys changed" % resource)
                self.assertIsInstance(row["id"], str)
                self.assertIsInstance(row["status"], str)
                self.assertIsInstance(row["fresh_ts"], int)
                # The property a scripter leans on hardest: look a column up by name and get
                # something printable. Not "roughly the same set" — exactly the same set.
                self.assertEqual(sorted(columns), sorted(row["cells"]),
                                 "%s: cells keys do not match columns" % resource)
                for name, value in row["cells"].items():
                    self.assertIsInstance(
                        value, str,
                        "%s: cell %r is %s, not a display string — docs/CLI.md promises "
                        "strings and `-` for empty, so a consumer that prints it would "
                        "start printing None" % (resource, name, type(value).__name__))

    def test_an_empty_resource_is_rows_and_exit_zero_not_an_error(self):
        """Absence of data is information. Inventing an error for it would be worse.

        Same posture as `gb preflight` reporting findings rather than refusing to run, and it
        is what `docs/CLI.md` §17a promises a script can rely on.
        """
        # Its OWN empty bus. The shared fixture has peers in it — the first draft of this
        # test assumed otherwise and failed, which is the assumption being caught rather than
        # a defect.
        tmp = tempfile.mkdtemp(prefix="fab-empty-")
        self.addCleanup(shutil.rmtree, tmp, True)
        empty_bus = os.path.join(tmp, "events.jsonl")
        with open(empty_bus, "w", encoding="utf-8"):
            pass
        env = dict(os.environ)
        for key in ("GB_BUS", "FABRIC_BUS"):
            env[key] = empty_bus
        for key in ("GB_STATE", "FABRIC_STATE"):
            env[key] = tmp
        proc = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "bin", "fab"), "peers", "--json"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual([], payload["rows"])
        self.assertTrue(payload["columns"], "an empty table still names its columns")

    def test_json_alias(self):
        proc = self._run("ru", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["resource"], "runners")
        self.assertEqual({r["id"] for r in payload["rows"]}, {"host-a", "host-b"})

    def test_once_text_table(self):
        proc = self._run("jobs", "--once")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        # Header first, then a line per job.
        # PIN leads every table now — the operator's own mark sits left of the fabric's facts.
        self.assertTrue(lines[0].startswith("PIN JOB"))
        self.assertIn("ASSIGNEE", lines[0])
        body = "\n".join(lines[1:])
        for job_id in ("20260314-101500-ad09bb", "20260314-110640-bfef1b"):
            self.assertIn(job_id, body)
        # No emoji / width-2 glyphs in a load-bearing table (handoff §11.4): stay ASCII.
        self.assertTrue(all(ord(ch) < 128 for ch in proc.stdout), "table must be ASCII")

    def test_no_args_launches_screen_and_refuses_non_tty(self):
        # Wave 2: bare `fab` launches the live screen on the landing view. With stdout piped
        # (not a tty) it must refuse GRACEFULLY — a clear message and a non-zero exit, never a
        # traceback.
        proc = self._run()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("interactive terminal", proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_unknown_resource_prints_usage_nonzero(self):
        proc = self._run("directors", "--once")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown resource", proc.stdout + proc.stderr)

    def test_interactive_path_launches_screen_and_refuses_non_tty(self):
        # Wave 2: no --once/--json launches the live screen on that resource. With stdout piped
        # it refuses cleanly (clear message, non-zero, no traceback) rather than crashing on a
        # curses init against a non-tty.
        proc = self._run("runners")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("interactive terminal", proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)



class CursesFreeCliTests(unittest.TestCase):
    """`fab --json` / `--once` must work where the curses module is missing (Windows without
    windows-curses). A sitecustomize stub makes `import curses` raise ImportError in the child,
    and the child runs against scratch GB_STATE / GB_BUS, never the real ones."""

    def setUp(self):
        self.scratch = tempfile.mkdtemp(prefix="fab-nocurses-")
        self.addCleanup(shutil.rmtree, self.scratch, True)
        stub = os.path.join(self.scratch, "stub")
        os.mkdir(stub)
        with open(os.path.join(stub, "sitecustomize.py"), "w", encoding="utf-8") as f:
            f.write("import sys\nsys.modules['curses'] = None  # import curses -> ImportError\n")
        self.stub = stub
        self.state = os.path.join(self.scratch, "state")
        os.mkdir(self.state)
        self.bus = os.path.join(self.scratch, "events.jsonl")
        with open(self.bus, "w", encoding="utf-8") as f:
            f.write("")

    def _run(self, *args):
        env = dict(os.environ)
        env["PYTHONPATH"] = self.stub + os.pathsep + env.get("PYTHONPATH", "")
        env["GB_STATE"] = env["FABRIC_STATE"] = self.state
        env["GB_BUS"] = env["FABRIC_BUS"] = self.bus
        env["PYTHONUTF8"] = "1"
        return subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "bin", "fab")] + list(args),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, encoding="utf-8", errors="replace")

    def test_the_stub_really_hides_curses(self):
        proc = subprocess.run(
            [sys.executable, "-c", "import curses"],
            env=dict(os.environ, PYTHONPATH=self.stub), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, universal_newlines=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("curses halted", proc.stderr)

    def test_runners_json_exits_zero_without_curses(self):
        proc = self._run("runners", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        json.loads(proc.stdout)

    def test_projects_once_exits_zero_without_curses(self):
        proc = self._run("projects", "--once")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_live_screen_without_curses_says_so_and_exits_2(self):
        # Reach run_on_fabric past the tty guard by faking a tty, with curses unimportable.
        # The screen must refuse with the one-line message, never a traceback.
        code = (
            "import sys, io\n"
            "class T(io.StringIO):\n"
            "    def isatty(self): return True\n"
            "sys.stdout = T()\n"
            "from galaxybrain.tui import screen\n"
            "rc = screen.run_on_fabric('runners')\n"
            "sys.__stdout__.write('RC=%d\\n' % rc)\n"
            "sys.exit(0 if rc == 2 else 1)\n")
        env = dict(os.environ, PYTHONPATH=self.stub + os.pathsep + REPO_ROOT)
        env["GB_STATE"] = env["FABRIC_STATE"] = self.state
        env["GB_BUS"] = env["FABRIC_BUS"] = self.bus
        proc = subprocess.run([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True,
                              encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("RC=2", proc.stdout)
        self.assertIn("fab: the live screen needs the windows-curses package; "
                      "--once and --json work without it", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)


class FingerprintCoalescingTests(unittest.TestCase):
    """One physical host is ONE row, however many names it has answered to.

    The bus is append-only, so every former name of a host lives in it forever. After the
    runner-naming fix pinned one canonical name per host, the operator's real bus held events under
    the Mac's former names as well as its current one — `My-MacBook`, `Mac` and `laptop`: one
    machine, one fingerprint, three rows, two of them tombstones reporting `offline` for
    hardware that was up. Six rows for three machines. Names are labels a host wears and change
    by design; the fingerprint is the host.
    """

    FP = "SHA256:EXAMPLEaxampleEXAMPLEexampleEXAMPLEexample0"
    OTHER_FP = "SHA256:EXAMPLEexampleEXAMPLEexampleEXAMPLEexample0"

    def _online(self, ts, name, fp, bind="192.0.2.11", labels=None):
        return json.dumps({"ts": ts, "session": "runner/%s" % name, "state": "runner-online",
                           "fab": {"fingerprint": fp, "bind": bind,
                                   "labels": labels or {"os": "darwin"}}})

    def _health(self, ts, name, **fab):
        payload = {"jobs_running": 0}
        payload.update(fab)
        return json.dumps({"ts": ts, "session": "runner/%s" % name,
                           "state": "runner-health", "fab": payload})

    def _offline(self, ts, name):
        return json.dumps({"ts": ts, "session": "runner/%s" % name,
                           "state": "runner-offline", "fab": {}})

    def _renamed_host(self):
        """One host seen under three names: two retired, one current."""
        return "\n".join([
            self._online(100, "My-MacBook", self.FP),
            self._health(110, "My-MacBook"),
            self._offline(120, "My-MacBook"),
            self._online(200, "Mac", self.FP),
            self._offline(210, "Mac"),
            self._online(300, "laptop", self.FP),
            self._health(310, "laptop", load1=6.0),
        ])

    def test_three_aliases_fold_to_one_row(self):
        state = busfold.fold(self._renamed_host(), {}, {}, now=320)
        self.assertEqual(len(state.runners), 1)

    def test_inventory_name_is_the_one_shown(self):
        # D-20 makes the inventory the human-verified record of what a machine is called, and a
        # rename is a deliberate act recorded THERE — not something inferred from whichever
        # alias spoke last.
        inventory = {self.FP: {"name": "laptop", "labels": {"os": "darwin"}}}
        state = busfold.fold(self._renamed_host(), inventory, {}, now=320)
        self.assertEqual(list(state.runners), ["laptop"])

    def test_freshest_bus_name_wins_when_not_in_the_inventory(self):
        state = busfold.fold(self._renamed_host(), {}, {}, now=320)
        self.assertEqual(list(state.runners), ["laptop"])

    def test_merged_host_is_up_though_its_old_names_went_offline(self):
        """The status question the merge exists to get right.

        Alone, `My-MacBook` and `Mac` each read `offline` — they said goodbye. `laptop` reads
        `up`. Merged, the host's last word is a heartbeat, so it is up: true, and the opposite
        of what two of the three rows claimed.
        """
        state = busfold.fold(self._renamed_host(), {}, {}, now=320)
        self.assertEqual(state.runners["laptop"].status, "up")

    def test_metrics_come_from_the_freshest_heartbeat(self):
        state = busfold.fold(self._renamed_host(), {}, {}, now=320)
        self.assertEqual(state.runners["laptop"].load1, 6.0)

    def test_metrics_are_not_mixed_across_aliases(self):
        # A load1 from one heartbeat beside a jobs_running from another would be a reading no
        # machine ever reported.
        text = "\n".join([
            self._online(100, "old", self.FP),
            self._health(110, "old", load1=1.0, jobs_running=9),
            self._online(200, "new", self.FP),
            self._health(210, "new", load1=2.0, jobs_running=3),
        ])
        state = busfold.fold(text, {}, {}, now=220)
        row = state.runners["new"]
        self.assertEqual((row.load1, row.jobs_running), (2.0, 3))

    def test_distinct_fingerprints_are_never_merged(self):
        text = "\n".join([
            self._online(100, "laptop", self.FP),
            self._online(100, "host-b", self.OTHER_FP, bind="192.0.2.13"),
        ])
        state = busfold.fold(text, {}, {}, now=110)
        self.assertEqual(set(state.runners), {"laptop", "host-b"})

    def test_runners_without_a_fingerprint_are_left_alone(self):
        """Not merging is the safe failure.

        Fingerprints ride only on `runner-online`, never on `runner-health` — measured on
        The operator's bus: 521 health events, not one carrying a fingerprint. So a machine heard only
        through heartbeats has no identity to merge on, and inventing one from a shared bind
        address would collapse two real machines behind one NAT. A duplicate row is visible and
        self-correcting; a wrongly-merged pair is neither.
        """
        text = "\n".join([self._health(100, "alpha"), self._health(100, "beta")])
        state = busfold.fold(text, {}, {}, now=110)
        self.assertEqual(set(state.runners), {"alpha", "beta"})

    def test_first_seen_is_the_oldest_across_aliases(self):
        state = busfold.fold(self._renamed_host(), {}, {}, now=320)
        self.assertEqual(state.runners["laptop"].first_ts, 100)

    def test_never_seen_survives_only_if_every_alias_was_never_seen(self):
        # One real sighting under any name means the machine exists.
        inventory = {self.FP: {"name": "laptop", "labels": {"os": "darwin"}}}
        state = busfold.fold(self._renamed_host(), inventory, {}, now=320)
        self.assertNotEqual(state.runners["laptop"].status, "never-seen")

    def test_a_lone_never_seen_machine_still_renders(self):
        inventory = {self.FP: {"name": "laptop", "labels": {"os": "darwin"}}}
        state = busfold.fold("", inventory, {}, now=320)
        self.assertEqual(state.runners["laptop"].status, "never-seen")

    def test_fold_is_stable_across_repeated_folds(self):
        # The table must not reorder or rename between two frames folded a second apart.
        a = busfold.fold(self._renamed_host(), {}, {}, now=320)
        b = busfold.fold(self._renamed_host(), {}, {}, now=321)
        self.assertEqual(list(a.runners), list(b.runners))


class ProjectsViewTests(unittest.TestCase):
    """`fab ps` — a project's live footprint, folded from the sessions `gb up` labelled.

    `gb up` tags every session it requests with `project=<name>` (`fabup.PROJECT_LABEL`), so
    a project's footprint is exactly the sessions carrying that label — read off the same bus
    fold every other table uses, with no filesystem and no network.
    """

    def setUp(self):
        # The projects builder reads the registry and the bus: never the real ones.
        self.tmp = tempfile.mkdtemp(prefix="fab-projects-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bus = os.path.join(self.tmp, "events.jsonl")
        env = mock.patch.dict(os.environ, {
            "GB_STATE": self.tmp, "FABRIC_STATE": self.tmp,
            "GB_BUS": self.bus, "FABRIC_BUS": self.bus})
        env.start()
        self.addCleanup(env.stop)
        model._REGISTRY_CACHE.clear()
        self.addCleanup(model._REGISTRY_CACHE.clear)

    def _register(self, pid, lanes=0):
        doc = {"version": 1, "project": pid, "remote": "https://example.com/x/%s.git" % pid,
               "roles": {"dev": {"instructions": "dev.md"}},
               "sessions": [{"name": "l%d" % i, "kind": "lane", "role": "dev"}
                            for i in range(lanes)]
               or [{"name": "web", "command": ["sh"]}]}
        path = os.path.join(self.tmp, pid + ".fabric.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(doc, handle)
        with mock.patch.object(projects.federation, "is_conductor", return_value=True):
            projects.register(path, "tester")

    def _sess(self, ts, runner, name, state, project, kind="pinned"):
        payload = {"kind": kind, "tmux": name, "needs": []}
        if project:
            payload["labels"] = {"project": project}
        return json.dumps({"ts": ts, "session": "fsession/%s/%s" % (runner, name),
                           "state": state, "sess": payload})

    def _fold(self, lines, now=1000):
        return busfold.fold("\n".join(lines), {}, {}, now=now)

    def _rows(self, state):
        res = model.resource_by_name_or_alias("projects")
        return dict((r.cells["PROJECT"], r) for r in res.build(state))

    def test_fab_ps_resolves_to_the_projects_resource(self):
        # `ps` is the spelling the fab-up contract names; routing it through the ordinary
        # resource machinery is what gives the CLI, --json, the palette and the screen one
        # registration instead of a special-cased verb.
        for key in ("ps", "pr", "projects"):
            self.assertEqual(model.resource_by_name_or_alias(key).name, "projects")

    def test_sessions_group_into_their_projects(self):
        state = self._fold([
            self._sess(100, "host-b", "api", "session-started", "orchard"),
            self._sess(100, "host-b", "worker", "session-started", "orchard"),
            self._sess(100, "laptop", "web", "session-started", "wayfinder"),
        ])
        rows = self._rows(state)
        self.assertEqual(sorted(rows), ["orchard", "wayfinder"])
        self.assertEqual(rows["orchard"].cells["SESSIONS"], "2")
        self.assertEqual(rows["orchard"].cells["RUNNING"], "2")

    def test_unlabelled_sessions_are_not_a_project(self):
        # They belong to the sessions table and nowhere else — inventing a project for them
        # would put a row on screen that names nothing real.
        state = self._fold([self._sess(100, "host-b", "probe", "session-started", None)])
        self.assertEqual(self._rows(state), {})
        sessions = model.resource_by_name_or_alias("sessions").build(state)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].cells["PROJECT"], "-")

    def test_ended_sessions_stay_as_corpses(self):
        """`gb down` ends a session; the append-only bus keeps the record.

        A project view that emptied itself on `down` would be claiming the work never happened.
        The row survives, reads zero running, and goes inert rather than green or red.
        """
        state = self._fold([
            self._sess(100, "laptop", "build", "session-started", "getvect"),
            self._sess(200, "laptop", "build", "session-ended", "getvect"),
        ], now=250)
        row = self._rows(state)["getvect"]
        self.assertEqual(row.cells["SESSIONS"], "1")
        self.assertEqual(row.cells["RUNNING"], "0")
        self.assertEqual(row.status, "inert")
        self.assertIn("ended", row.cells["DETAIL"])

    def test_a_refused_session_makes_the_project_an_error(self):
        state = self._fold([self._sess(100, "host-d", "ingest", "session-refused", "willow")])
        row = self._rows(state)["willow"]
        self.assertEqual(row.status, "error")
        self.assertIn("never started", row.cells["DETAIL"])

    def test_partial_teardown_counts_only_the_living(self):
        state = self._fold([
            self._sess(100, "host-b", "web", "session-started", "wayfinder"),
            self._sess(100, "laptop", "agent", "session-started", "wayfinder"),
            self._sess(200, "laptop", "agent", "session-ended", "wayfinder"),
        ], now=250)
        row = self._rows(state)["wayfinder"]
        self.assertEqual((row.cells["SESSIONS"], row.cells["RUNNING"]), ("2", "1"))
        self.assertEqual(row.status, "ok")

    def test_runners_are_listed_and_deduplicated(self):
        state = self._fold([
            self._sess(100, "host-b", "a", "session-started", "p"),
            self._sess(100, "host-b", "b", "session-started", "p"),
            self._sess(100, "laptop", "c", "session-started", "p"),
        ])
        self.assertEqual(self._rows(state)["p"].cells["RUNNERS"], "host-b,laptop")

    def test_detail_names_the_single_runner_but_counts_many(self):
        one = self._fold([self._sess(100, "host-b", "a", "session-started", "p")])
        self.assertIn("on host-b", self._rows(one)["p"].cells["DETAIL"])
        many = self._fold([
            self._sess(100, "host-b", "a", "session-started", "p"),
            self._sess(100, "laptop", "b", "session-started", "p"),
        ])
        self.assertIn("on 2 runners", self._rows(many)["p"].cells["DETAIL"])

    def test_session_labels_survive_a_later_event_that_carries_none(self):
        # `session-ended` carries no labels; it must not erase what the session WAS, or a
        # project would lose its sessions the moment they were torn down.
        state = self._fold([
            self._sess(100, "laptop", "build", "session-started", "getvect"),
            json.dumps({"ts": 200, "session": "fsession/laptop/build",
                        "state": "session-ended", "sess": {}}),
        ], now=250)
        self.assertIn("getvect", self._rows(state))

    def test_projects_drill_into_sessions_only(self):
        # A job cannot carry a project identity on the bus (the requester wall, CONTRACT §4.1),
        # so there is nothing to key jobs on and the view must not pretend otherwise.
        match_cell, children = screen.DRILL_CHILDREN["projects"]
        self.assertEqual(match_cell, "PROJECT")
        self.assertEqual([c for c, _owner in children], ["sessions"])

    def test_a_registered_project_with_no_sessions_appears(self):
        self._register("orchard", lanes=2)
        row = self._rows(self._fold([]))["orchard"]
        self.assertEqual(row.cells["REGISTERED"], "yes")
        self.assertEqual(row.cells["STATE"], "active")
        self.assertEqual(row.cells["LANES"], "2")
        self.assertEqual(row.cells["REMOTE"], "https://example.com/x/orchard.git")
        self.assertEqual((row.cells["SESSIONS"], row.cells["RUNNING"]), ("0", "0"))
        self.assertEqual((row.status, row.fresh_ts, row.cells["AGE"]), ("inert", 0, "-"))
        self.assertIn("no sessions", row.cells["DETAIL"])

    def test_the_lifecycle_state_is_shown(self):
        self._register("orchard")
        with mock.patch.object(projects.federation, "is_conductor", return_value=True):
            projects.set_state("orchard", "dormant", "tester")
        state = self._fold([self._sess(100, "host-b", "a", "session-started", "orchard")])
        row = self._rows(state)["orchard"]
        self.assertEqual(row.cells["STATE"], "dormant")
        self.assertEqual((row.cells["REGISTERED"], row.cells["SESSIONS"]), ("yes", "1"))

    def test_a_label_only_project_still_appears_unregistered(self):
        self._register("orchard")
        state = self._fold([self._sess(100, "host-b", "a", "session-started", "stray")])
        rows = self._rows(state)
        self.assertEqual(sorted(rows), ["orchard", "stray"])
        cells = rows["stray"].cells
        self.assertEqual([cells[c] for c in ("REGISTERED", "STATE", "LANES", "REMOTE")],
                         ["no", "-", "0", "-"])

    def test_registry_or_bus_failure_degrades_to_label_only_rows(self):
        self._register("orchard")
        state = self._fold([self._sess(100, "host-b", "a", "session-started", "stray")])
        for name in ("list_all", "read_states"):
            model._REGISTRY_CACHE.clear()
            with mock.patch.object(projects, name, side_effect=OSError("boom")):
                rows = self._rows(state)
            self.assertEqual(sorted(rows), ["stray"], name)
            self.assertEqual(rows["stray"].cells["REGISTERED"], "no")

    def test_the_registry_is_read_once_and_cached_for_five_seconds(self):
        state = self._fold([])
        with mock.patch.object(model.time, "monotonic", return_value=50.0), \
                mock.patch.object(projects, "list_all", return_value=[]) as listing:
            self._rows(state)
            self._rows(state)
            self.assertEqual(listing.call_count, 1)
            model.time.monotonic.return_value = 55.0
            self._rows(state)
            self.assertEqual(listing.call_count, 2)

    def test_json_row_shape_is_unchanged_and_new_values_are_string_cells(self):
        self._register("orchard", lanes=1)
        proc = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "bin", "fab"), "projects", "--json"],
            env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["columns"], [
            "PIN", "PROJECT", "STATE", "SESSIONS", "RUNNING", "LANES", "RUNNERS", "AGE",
            "REGISTERED", "REMOTE", "DETAIL"])
        (row,) = payload["rows"]
        self.assertEqual(sorted(row), ["cells", "fresh_ts", "id", "status"])
        self.assertEqual(sorted(row["cells"]), sorted(payload["columns"]))
        self.assertTrue(all(isinstance(v, str) for v in row["cells"].values()))
        self.assertEqual((row["cells"]["LANES"], row["cells"]["REGISTERED"]), ("1", "yes"))

    def test_project_label_constant_is_imported_not_hardcoded(self):
        from galaxybrain import fabup
        self.assertEqual(model.PROJECT_LABEL, fabup.PROJECT_LABEL)

class LanesResourceTest(unittest.TestCase):
    """`fab lanes`: the inventory as a table and as JSON, over a seeded temp bus."""

    COLUMNS = ["PIN", "LANE", "PROJECT", "STATE", "NODE", "ROLE", "PUSH", "HOLDS", "TTL", "DRIFT",
               "AGE"]

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bus = os.path.join(self.tmp, "events.jsonl")
        env = mock.patch.dict(os.environ, {
            "GB_STATE": self.tmp, "GB_BUS": self.bus, "FABRIC_STATE": self.tmp,
            "FABRIC_BUS": self.bus, "CC_COCKPIT_STATE": self.tmp, "PYTHONUTF8": "1"})
        env.start()
        self.addCleanup(env.stop)
        model._LANES_CACHE.clear()
        self.addCleanup(model._LANES_CACHE.clear)
        with open(self.bus, "w", encoding="utf-8") as handle:
            for number, name in enumerate(("alpha", "beta")):
                event = lanes.requested_event(
                    "proj/" + name, node="n1", role="dev", push="none", isolation="none",
                    template="", spec_sha8="0123abcd", ttl_until=0, idle_reap_s=3600,
                    on_merged="keep", worktree_owner="self", by="op",
                    req_id="r-%012d" % number)
                event["ts"] = 1000
                handle.write(json.dumps(event) + "\n")

    def _build(self):
        res = model.resource_by_name_or_alias("la")
        return res, res.build(busfold.fold("", {}, {}, now=1060))

    def test_two_lanes_make_the_table(self):
        res, rows = self._build()
        self.assertEqual((res.name, list(res.columns)), ("lanes", self.COLUMNS))
        self.assertEqual([r.id for r in rows], ["proj/alpha@n1", "proj/beta@n1"])
        cells = rows[0].cells
        self.assertEqual(sorted(cells), sorted(self.COLUMNS))
        self.assertEqual(
            [cells[c] for c in self.COLUMNS],
            ["-", "proj/alpha", "proj", "requested", "n1", "dev", "none", "-", "-", "undeclared",
             "1m"])
        self.assertEqual((rows[0].status, rows[0].fresh_ts), ("warn", 1000))

    def test_fab_la_json_carries_the_cells_and_the_whole_inventory_row(self):
        proc = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "bin", "fab"), "la", "--json"],
            env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual((payload["resource"], payload["columns"]), ("lanes", self.COLUMNS))
        self.assertEqual(len(payload["rows"]), 2)
        row = payload["rows"][0]
        self.assertEqual(sorted(row), ["cells", "fresh_ts", "id", "record", "status"])
        _res, built = self._build()
        self.assertEqual(sorted(row["record"]), sorted(built[0].record))
        for key in ("lane", "project", "name", "node", "state", "session", "holds", "observed",
                    "idle_reap_s", "ttl_until", "drift", "declared", "project_state"):
            self.assertIn(key, row["record"])
        self.assertEqual((row["record"]["holds"], row["record"]["observed"]), ([], None))

    def test_a_read_that_raises_gives_an_empty_table(self):
        for target, name in ((lanes, "read"), (projects, "list_all")):
            model._LANES_CACHE.clear()
            with mock.patch.object(target, name, side_effect=OSError("boom")):
                self.assertEqual(self._build()[1], [], name)


class RenderJsonFallbackTest(unittest.TestCase):
    """The missing-cell fallback, which the fixture-driven tests cannot reach.

    `CliTests.test_the_json_envelope_is_the_same_contract_for_every_resource` asserts that
    every cell is a display STRING. That assertion was UNEXERCISED: every row in the shared
    fixture populates every column, so `row.cells.get(col, "")` never falls back, and changing
    the serialiser to `row.cells.get(col)` — which would emit `null` — did not fail a single
    test. Recorded honestly at the time (1b46128) rather than left as "the guard passed".

    This closes it by calling `render_json` directly with a row that is missing a column, so
    the fallback runs and the promise `docs/CLI.md` §17a makes — "an absent value is `-` or
    an empty string, never `null`" — is actually tested.
    """

    def _fab(self):
        """`bin/fab` as a module. It has no `.py` suffix, so import machinery needs telling."""
        import importlib.machinery
        import importlib.util

        path = os.path.join(REPO_ROOT, "bin", "fab")
        loader = importlib.machinery.SourceFileLoader("fab_for_render_test", path)
        module = importlib.util.module_from_spec(
            importlib.util.spec_from_loader("fab_for_render_test", loader))
        loader.exec_module(module)
        return module

    def test_a_row_missing_a_column_yields_an_empty_string_not_null(self):
        fab = self._fab()
        resource = model.resource_by_name_or_alias("peers")
        self.assertIsNotNone(resource)
        columns = list(resource.columns)
        self.assertGreater(len(columns), 1, "need at least two columns to omit one")

        # Every column but the last — the last one exercises the fallback.
        omitted = columns[-1]
        cells = dict((c, "x") for c in columns[:-1])
        payload = json.loads(fab.render_json(resource, [model.Row("p1", "ok", 0, cells)]))

        row = payload["rows"][0]
        self.assertEqual(sorted(columns), sorted(row["cells"]),
                         "a row missing a cell must still carry every column")
        self.assertEqual("", row["cells"][omitted],
                         "the fallback produced %r; docs/CLI.md §17a promises a string, and a "
                         "consumer printing it would start printing None"
                         % (row["cells"][omitted],))
        for name, value in row["cells"].items():
            self.assertIsInstance(value, str, "cell %r is not a string" % name)


if __name__ == "__main__":
    unittest.main()


class ProjectSnoozeFoldTest(unittest.TestCase):
    """Brainstem's project snooze: the fold carries the snoozed projects' session names, and
    `fab sessions --json` publishes them, so the jump list can hide them (spec step 2)."""

    @staticmethod
    def _line(ts, state, pid, names=()):
        return json.dumps({"ts": ts, "session": pid, "state": state, "source": "stem-project",
                           "project": {"id": pid, "reason": "LEAK-MARKER",
                                       "sessions": [{"name": n} for n in names]}})

    def test_newest_lifecycle_event_wins_per_project(self):
        text = "\n".join([
            self._line(10, "project-snoozed", "recyclarr", ["recyclarr", "shelf"]),
            self._line(11, "project-snoozed", "scroller", ["scroller-anim"]),
            self._line(12, "project-woken", "scroller"),
            self._line(5, "project-woken", "recyclarr"),       # older: does not wake it
        ]) + "\n"
        st = busfold.fold(text, {}, {}, now=100)
        self.assertEqual(st.snoozed, frozenset({"recyclarr", "shelf"}))

    def test_nothing_snoozed_is_the_empty_set_and_old_constructors_still_work(self):
        self.assertEqual(busfold.fold("", {}, {}, now=1).snoozed, frozenset())
        self.assertEqual(busfold.FoldState({}, {}, {}, {}, frozenset(), (), 0).snoozed, frozenset())

    def test_fab_json_publishes_the_names_for_sessions_only(self):
        import importlib.machinery
        import importlib.util
        path = os.path.join(REPO_ROOT, "bin", "fab")
        loader = importlib.machinery.SourceFileLoader("fab_for_snooze", path)
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        res = model.resource_by_name_or_alias("sessions")
        doc = json.loads(mod.render_json(res, [], snoozed=frozenset({"b", "a"})))
        self.assertEqual(doc["snoozed"], ["a", "b"])
        self.assertNotIn("snoozed", json.loads(mod.render_json(res, [])))
        self.assertNotIn("LEAK-MARKER", json.dumps(doc))
