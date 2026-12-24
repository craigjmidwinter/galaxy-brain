"""LN-14: the disk floor on job claims and the daily job-archive housekeeping."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from galaxybrain import claim, events, federation, housekeeping, jobarchive
from tests.test_runner import RunnerTestCase

DAY = housekeeping.DAY_S


def _write(home, name, text):
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, name), "w") as f:
        f.write(text)


class FloorTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="gb-floor-")
        self.addCleanup(shutil.rmtree, self.home, True)

    def test_no_file_means_no_floor_and_no_refusal(self):
        self.assertEqual(0, housekeeping.floor_bytes(self.home))
        self.assertEqual("", housekeeping.claim_refusal(self.home, lambda _p: 0))

    def test_a_file_that_is_not_an_integer_is_off(self):
        for text in ("", "lots", "1.5", "-5", "10G"):
            _write(self.home, "disk-floor", text)
            self.assertEqual(0, housekeeping.floor_bytes(self.home), text)

    def test_refuses_only_below_the_floor(self):
        _write(self.home, "disk-floor", "1000\n")
        self.assertEqual(1000, housekeeping.floor_bytes(self.home))
        self.assertEqual("disk-floor", housekeeping.claim_refusal(self.home, lambda _p: 999))
        self.assertEqual("", housekeeping.claim_refusal(self.home, lambda _p: 1000))
        self.assertEqual("", housekeeping.claim_refusal(self.home, lambda _p: None))


class RunnerFloorTest(RunnerTestCase):
    def dispatch(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        self.queue(spec)
        daemon = self.make_runner()
        return daemon, spec["job_id"]

    def test_a_floor_above_free_space_refuses_before_any_claim(self):
        daemon, job_id = self.dispatch()
        _write(os.environ["FABRIC_STATE"], "disk-floor", str(10 ** 17))
        with mock.patch.object(claim, "claim", wraps=claim.claim) as claimed:
            daemon.tick()
        claimed.assert_not_called()
        self.assertFalse(os.path.exists(claim.claim_path(job_id)))
        self.assertFalse(os.path.exists(claim.worktree_path(job_id)))
        refused = [e for e in self.bus_events() if e.get("state") == "job-refused"]
        self.assertEqual(1, len(refused))
        job = refused[0]["job"]
        self.assertEqual(("disk-floor", True), (job["reason"], job["retryable"]))
        self.assertEqual(refused[0]["msg"], federation.foreign_line(refused[0])["msg"])
        self.assertIn("disk-floor", events.MSG_REASONS)

    def test_without_a_floor_file_the_job_is_not_refused(self):
        daemon, job_id = self.dispatch()
        with mock.patch.object(claim, "claim", wraps=claim.claim) as claimed:
            daemon.tick()
        claimed.assert_called_once()
        self.assertEqual([], [e for e in self.bus_events() if e.get("state") == "job-refused"])
        self.drain(daemon, job_id)


class Daemon(object):
    def __init__(self, keep=None):
        self.lines = []
        self.jobs_keep_days = keep

    def log(self, line):
        self.lines.append(line)


class TickTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="gb-keep-")
        self.addCleanup(shutil.rmtree, self.home, True)
        env = mock.patch.dict(os.environ, {"GB_STATE": self.home, "GB_BUS": os.path.join(self.home, "bus.jsonl")})
        env.start()
        self.addCleanup(env.stop)
        patch = mock.patch.object(jobarchive, "archive", return_value={"archived": ["a", "b"]})
        self.archive = patch.start()
        self.addCleanup(patch.stop)

    def test_nothing_happens_without_the_flag(self):
        housekeeping.tick(Daemon(), now=10 * DAY)
        self.archive.assert_not_called()
        self.assertEqual([], os.listdir(self.home))

    def test_a_state_home_file_does_not_start_archiving(self):
        # The first LN-14 read `<state>/jobs-keep-days`, which a lane could write. Not any more.
        _write(self.home, "jobs-keep-days", "1\n")
        daemon = Daemon()
        housekeeping.tick(daemon, now=10 * DAY)
        self.archive.assert_not_called()
        self.assertEqual([], daemon.lines)
        self.assertEqual(["jobs-keep-days"], os.listdir(self.home))

    def test_a_file_does_not_change_the_flag_either(self):
        _write(self.home, "jobs-keep-days", "1")
        housekeeping.tick(Daemon(keep=30), now=10 * DAY)
        self.archive.assert_called_once_with(older_than_s=30 * DAY, safe_worktrees=True)

    def test_keep_days_below_one_or_not_an_integer_does_nothing(self):
        for value in (0, -1, 1.5, "7", True, None):
            housekeeping.tick(Daemon(keep=value), now=10 * DAY)
        self.archive.assert_not_called()

    def test_once_per_day_and_across_a_restart_and_always_safe(self):
        daemon = Daemon(keep=7)
        housekeeping.tick(daemon, now=10 * DAY)
        housekeeping.tick(daemon, now=10 * DAY + DAY - 1)
        housekeeping.tick(Daemon(keep=7), now=10 * DAY + 60)   # a restarted daemon reads the stamp
        self.archive.assert_called_once_with(older_than_s=7 * DAY, safe_worktrees=True)
        self.assertEqual(1, len(daemon.lines))
        self.assertIn("archived 2 job(s)", daemon.lines[0])
        housekeeping.tick(daemon, now=11 * DAY)
        self.assertEqual(2, self.archive.call_count)

    def test_held_and_unremoved_worktrees_are_logged_by_job_and_code(self):
        self.archive.return_value = {
            "archived": ["c"],
            "held": [{"job_id": "a", "code": "dirty"}, {"job_id": "b", "code": "locked"}],
            "worktree_failed": [{"job_id": "c", "code": "remove_refused", "path": "/s/jobs/c"},
                                {"job_id": "d", "code": "changed", "path": "/s/jobs/d"}]}
        daemon = Daemon(keep=7)
        housekeeping.tick(daemon, now=10 * DAY)
        self.assertEqual(3, len(daemon.lines))
        self.assertIn("a (dirty), b (locked)", daemon.lines[1])
        self.assertIn("c (remove_refused) at /s/jobs/c, d (changed) at /s/jobs/d", daemon.lines[2])

    def test_an_unwritable_stamp_still_runs_once(self):
        os.mkdir(os.path.join(self.home, "jobs-archive-last"))
        daemon = Daemon(keep=7)
        housekeeping.tick(daemon, now=10 * DAY)
        housekeeping.tick(daemon, now=10 * DAY + 1)
        self.assertEqual(1, self.archive.call_count)

    def test_a_stamp_far_in_the_future_does_not_stop_housekeeping(self):
        _write(self.home, "jobs-archive-last", str(1000 * DAY))
        housekeeping.tick(Daemon(keep=7), now=10 * DAY)
        self.assertEqual(1, self.archive.call_count)

    def test_a_raising_archive_is_logged_and_not_retried_at_once(self):
        self.archive.side_effect = RuntimeError("boom")
        daemon = Daemon(keep=1)
        housekeeping.tick(daemon, now=10 * DAY)
        housekeeping.tick(daemon, now=10 * DAY + 1)
        self.assertEqual(1, self.archive.call_count)
        self.assertEqual(["housekeeping archive failed: RuntimeError"], daemon.lines)


class RunnerKeepDaysTest(RunnerTestCase):
    """The switch is the Runner's `jobs_keep_days`, which only gbd's argv sets."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(jobarchive, "archive", return_value={"archived": []})
        self.archive = patch.start()
        self.addCleanup(patch.stop)

    def test_a_runner_without_the_flag_ignores_a_state_home_file(self):
        _write(os.environ["FABRIC_STATE"], "jobs-keep-days", "1")
        self.make_runner().tick()
        self.archive.assert_not_called()

    def test_a_runner_with_the_flag_archives_in_safe_mode(self):
        daemon = self.make_runner(jobs_keep_days=3)
        self.assertEqual(3, daemon.jobs_keep_days)
        daemon.tick()
        self.archive.assert_called_once_with(older_than_s=3 * DAY, safe_worktrees=True)


def _load_gbd():
    import importlib.machinery
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "gbd")
    loader = importlib.machinery.SourceFileLoader("gbd_under_test", path)
    spec = importlib.util.spec_from_loader("gbd_under_test", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return path, module


class GbdFlagTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="gb-keepflag-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.env = {}
        for key in ("GB_STATE", "FABRIC_STATE", "CC_COCKPIT_STATE"):
            self.env[key] = os.path.join(self.home, "state")
        for key in ("GB_BUS", "FABRIC_BUS"):
            self.env[key] = os.path.join(self.home, "bus.jsonl")
        patch = mock.patch.dict(os.environ, self.env)
        patch.start()
        self.addCleanup(patch.stop)
        self.path, self.gbd = _load_gbd()

    def test_absent_is_off(self):
        self.assertIsNone(self.gbd.build_parser().parse_args([]).jobs_keep_days)

    def test_a_whole_number_of_days_is_accepted(self):
        self.assertEqual(14, self.gbd.build_parser().parse_args(["--jobs-keep-days", "14"]).jobs_keep_days)

    def test_zero_or_junk_is_a_usage_error(self):
        import subprocess
        import sys
        for bad in ("0", "-1", "1.5", "week", "", " 7x", "\u0661"):
            proc = subprocess.run([sys.executable, self.path, "--jobs-keep-days", bad],
                                  env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=60)
            self.assertEqual(2, proc.returncode, bad)
            self.assertIn(b"--jobs-keep-days", proc.stderr)

    def test_the_flag_reaches_the_runner(self):
        made = {}

        class FakeRunner(object):
            name, bind = "host-a", ""

            def __init__(self, **kwargs):
                made.update(kwargs)

            def run_once(self):
                return {}
        with mock.patch.object(self.gbd.runner_mod, "Runner", FakeRunner), \
                mock.patch.object(self.gbd.federation, "mirror_all", return_value={}), \
                mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            code = self.gbd.main(["--once", "--no-mirror", "--jobs-keep-days", "5"])
        self.assertEqual(0, code)
        self.assertEqual(5, made["jobs_keep_days"])

if __name__ == "__main__":
    unittest.main()
