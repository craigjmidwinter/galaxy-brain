"""`gb jobs archive` / `unarchive` (galaxybrain/jobarchive.py) and gbd's fallback read.

The rules under test: moves only; finished jobs only (a running claim and an unclaimed spec
are never touched); atomic per job, rolled back on a failed rename; one manifest line per
job; reversible by id or --all; `/api/jobs` lists the live directory only while
`/api/jobs/<id>` and its `/log` still resolve an archived id.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

from galaxybrain import api, jobarchive, jobs_dir, proc, worktree
from tests.test_api import ApiTestCase, raw_request

#: The real probe, captured before any test stubs it (the Windows-liveness tests drive it).
REAL_PID_EXISTS = jobarchive._pid_exists

HERE = os.path.dirname(os.path.abspath(__file__))
GB = os.path.join(os.path.dirname(HERE), "bin", "gb")

OLD = 1_700_000_000                  # ended long before NOW
NOW = OLD + 30 * jobarchive.DAY_S
DONE_OLD = "20231114-000000-d0d0d0"
FAIL_OLD = "20231114-000100-fa11ed"
CANC_OLD = "20231114-000200-cacace"
DONE_NEW = "20231213-000000-11e111"
RUNNING = "20231114-000300-face00"
UNCLAIMED = "20231114-000400-5bec00"


def write(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        f.write((json.dumps(obj) if not isinstance(obj, str) else obj) + "\n")


#: The argv prefix of the unattended removal.
REMOVE = list(worktree.PINNED) + ["worktree", "remove"]


class Archive(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.live = jobs_dir()
        os.makedirs(self.live, exist_ok=True)
        for job_id, outcome, ended in ((DONE_OLD, "done", OLD), (FAIL_OLD, "failed", OLD),
                                       (CANC_OLD, "cancelled", OLD),
                                       (DONE_NEW, "done", NOW - 60)):
            self.job(job_id, done={"job_id": job_id, "outcome": outcome, "ended_at": ended})
        self.job(RUNNING)                                    # a claim and no done: running
        write(os.path.join(self.live, UNCLAIMED + ".spec"), {"job_id": UNCLAIMED})
        self.probe()                              # by default no pid exists on this fake OS

    def job(self, job_id, done=None):
        write(os.path.join(self.live, job_id + ".claim"), {"job_id": job_id, "pid": None})
        write(os.path.join(self.live, job_id + ".child"), {"pid": 7, "pid_start": "1"})
        write(os.path.join(self.live, job_id + ".spec"), {"job_id": job_id})
        write(os.path.join(self.live, job_id + ".log"), "log of " + job_id)
        if done is not None:
            write(os.path.join(self.live, job_id + ".done"), done)

    def names(self, directory, job_id):
        try:
            return sorted(n for n in os.listdir(directory) if n.startswith(job_id + "."))
        except OSError:
            return []

    def manifest(self):
        with open(jobarchive.manifest_path(), encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    FILES = [".child", ".claim", ".done", ".log", ".spec"]

    def test_parse_age(self):
        self.assertEqual(7 * 86400, jobarchive.parse_age("7d"))
        self.assertEqual(7 * 86400, jobarchive.parse_age("7"))
        self.assertEqual(43200, jobarchive.parse_age("12h"))
        self.assertEqual(90, jobarchive.parse_age("90s"))
        for bad in ("", "x", "-1d", "7w"):
            with self.assertRaises(ValueError):
                jobarchive.parse_age(bad)

    def test_dry_run_reports_and_moves_and_creates_nothing(self):
        before = sorted(os.listdir(self.live))
        report = jobarchive.archive(7 * 86400, dry_run=True, when=NOW)
        self.assertEqual(sorted([DONE_OLD, FAIL_OLD, CANC_OLD]), report["would_archive"])
        self.assertEqual([], report["archived"])
        self.assertEqual(before, sorted(os.listdir(self.live)))
        self.assertFalse(os.path.exists(jobarchive.archive_dir()))

    def test_move_takes_every_file_of_finished_old_jobs_and_writes_the_manifest(self):
        report = jobarchive.archive(7 * 86400, when=NOW)
        moved = sorted([DONE_OLD, FAIL_OLD, CANC_OLD])
        self.assertEqual(moved, report["archived"])
        self.assertEqual([], report["failed"])
        self.assertEqual(1, report["too_recent"])
        self.assertEqual(2, report["unfinished"])
        arch = jobarchive.archive_dir()
        for job_id in moved:
            self.assertEqual([], self.names(self.live, job_id))
            self.assertEqual([job_id + s for s in self.FILES], self.names(arch, job_id))
        lines = self.manifest()
        self.assertEqual(moved, [l["job_id"] for l in lines])
        self.assertEqual({"archive"}, {l["op"] for l in lines})
        self.assertEqual([DONE_OLD + s for s in self.FILES],
                         [l for l in lines if l["job_id"] == DONE_OLD][0]["files"])
        self.assertEqual("failed", [l for l in lines if l["job_id"] == FAIL_OLD][0]["outcome"])

    def test_never_a_running_or_unclaimed_job_whatever_the_age(self):
        report = jobarchive.archive(0, when=NOW + 10 ** 9)
        self.assertNotIn(RUNNING, report["archived"])
        self.assertNotIn(UNCLAIMED, report["archived"])
        self.assertEqual([RUNNING + s for s in (".child", ".claim", ".log", ".spec")],
                         self.names(self.live, RUNNING))
        self.assertEqual([UNCLAIMED + ".spec"], self.names(self.live, UNCLAIMED))

    def wt(self, job_id, repo="/no/such/repo"):
        path = os.path.join(self.live, job_id)
        os.makedirs(path)
        write(os.path.join(path, "file-in-worktree.txt"), "x")
        if repo:
            write(os.path.join(self.live, job_id + ".spec"), {"job_id": job_id, "repo": repo})
        return path

    def probe(self, starts=None, exists=()):
        """Stub what the OS says: `starts` {pid: start text} (absent = ""), `exists` pids."""
        starts = starts or {}
        olds = (jobarchive._start_of, jobarchive._pid_exists)
        jobarchive._start_of = lambda pid: starts.get(pid, "")
        jobarchive._pid_exists = lambda pid: pid in exists or pid in starts
        self.addCleanup(lambda: setattr(jobarchive, "_start_of", olds[0]))
        self.addCleanup(lambda: setattr(jobarchive, "_pid_exists", olds[1]))

    def test_a_finished_jobs_worktree_is_removed_after_its_records_move(self):
        wt = self.wt(DONE_OLD, repo="/some/repo")
        calls = []
        old = jobarchive._teardown
        jobarchive._teardown = lambda repo, path: (calls.append((repo, path)),
                                                   old("", path))
        self.addCleanup(setattr, jobarchive, "_teardown", old)
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["archived"])
        self.assertEqual([DONE_OLD], report["worktree_removed"])
        self.assertEqual([], report["worktree_left"])
        self.assertEqual([("/some/repo", wt)], calls)       # the repo came from the .spec
        self.assertFalse(os.path.exists(wt))
        self.assertEqual([], self.names(self.live, DONE_OLD))

    def test_keep_worktrees_archives_the_records_and_leaves_the_directory(self):
        wt = self.wt(DONE_OLD)
        report = jobarchive.archive(7 * 86400, when=NOW, keep_worktrees=True)
        self.assertIn(DONE_OLD, report["archived"])
        self.assertEqual([DONE_OLD], report["worktree_left"])
        self.assertEqual("--keep-worktrees", report["worktree_left_reasons"][0]["reason"])
        self.assertEqual([], report["worktree_removed"])
        self.assertTrue(os.path.isfile(os.path.join(wt, "file-in-worktree.txt")))

    def test_dry_run_names_the_worktree_it_would_remove_and_removes_nothing(self):
        wt = self.wt(DONE_OLD)
        report = jobarchive.archive(7 * 86400, dry_run=True, when=NOW)
        self.assertEqual([DONE_OLD], report["would_remove_worktree"])
        self.assertEqual([], report["worktree_removed"])
        self.assertTrue(os.path.isdir(wt))

    def test_a_worktree_is_kept_while_the_child_may_run(self):
        # .child names a live pid (the probe is stubbed): records move, the worktree stays.
        wt = self.wt(DONE_OLD)
        self.probe({7: "1"})
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["archived"])
        self.assertEqual([], report["worktree_removed"])
        self.assertIn("still running", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isdir(wt))

    def test_a_live_pid_in_the_claim_also_keeps_the_worktree(self):
        wt = self.wt(DONE_OLD)
        write(os.path.join(self.live, DONE_OLD + ".claim"),
              {"job_id": DONE_OLD, "pid": 9, "pid_start": "2"})
        self.probe({9: "2"})
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual([DONE_OLD], report["worktree_left"])
        self.assertTrue(os.path.isdir(wt))

    # ----- Windows liveness (fix/runner-orphan-after-spawn): proc.pid_start decides -----

    def windows(self, starts, unknown=()):
        """Windows, with the REAL `_pid_exists` and a fake `proc.pid_state`: a pid in `starts` is
        ALIVE with that start, one in `unknown` could not be checked (a timeout), any other GONE."""
        olds = (jobarchive._is_windows, jobarchive._state_of, jobarchive._pid_exists)
        jobarchive._is_windows = lambda: True

        def state(pid):
            if pid in unknown:
                return proc.PID_UNKNOWN, ""
            if pid in starts:
                return proc.PID_ALIVE, starts[pid]
            return proc.PID_GONE, ""
        jobarchive._state_of = state
        jobarchive._pid_exists = REAL_PID_EXISTS
        self.addCleanup(lambda: (setattr(jobarchive, "_is_windows", olds[0]),
                                 setattr(jobarchive, "_state_of", olds[1]),
                                 setattr(jobarchive, "_pid_exists", olds[2])))

    def test_windows_a_timeout_keeps_the_worktree(self):
        """A PowerShell/WMI timeout or error is UNKNOWN, never gone: the worktree stays."""
        wt = self.wt(DONE_OLD)
        self.windows({}, unknown={7})
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual([DONE_OLD], report["worktree_left"], report)
        self.assertIn("could not be checked", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isdir(wt))

    def test_windows_a_timeout_with_no_recorded_start_also_keeps_it(self):
        wt = self.wt(DONE_OLD)
        write(os.path.join(self.live, DONE_OLD + ".child"), {"pid": 7})
        self.windows({}, unknown={7})
        self.assertEqual([DONE_OLD], jobarchive.archive(7 * 86400, when=NOW)["worktree_left"])
        self.assertTrue(os.path.isdir(wt))

    def test_windows_a_dead_child_lets_the_worktree_go(self):
        wt = self.wt(DONE_OLD)
        self.windows({})                                   # kernel32: no such process
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual([DONE_OLD], report["worktree_removed"], report)
        self.assertFalse(os.path.exists(wt))

    def test_windows_a_live_child_with_its_start_time_is_kept(self):
        wt = self.wt(DONE_OLD)
        self.windows({7: "1"})
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual([DONE_OLD], report["worktree_left"])
        self.assertIn("still running", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isdir(wt))

    def test_windows_a_reused_pid_with_another_start_time_lets_it_go(self):
        wt = self.wt(DONE_OLD)
        self.windows({7: "99"})
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual([DONE_OLD], report["worktree_removed"], report)
        self.assertFalse(os.path.exists(wt))

    def test_windows_no_recorded_start_and_a_gone_pid_lets_it_go(self):
        wt = self.wt(DONE_OLD)
        write(os.path.join(self.live, DONE_OLD + ".child"), {"pid": 7})
        self.windows({})
        self.assertEqual([DONE_OLD], jobarchive.archive(7 * 86400, when=NOW)["worktree_removed"])
        self.assertFalse(os.path.exists(wt))

    def test_windows_no_recorded_start_and_a_visible_pid_is_kept(self):
        wt = self.wt(DONE_OLD)
        write(os.path.join(self.live, DONE_OLD + ".child"), {"pid": 7})
        self.windows({7: "5"})
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual([DONE_OLD], report["worktree_left"])
        self.assertTrue(os.path.isdir(wt))

    @unittest.skipIf(os.name == "nt", "the POSIX probe")
    def test_posix_a_really_exited_child_is_gone(self):
        """The POSIX path, unchanged, against a real exited (and reaped) process."""
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        wt = self.wt(DONE_OLD)
        write(os.path.join(self.live, DONE_OLD + ".child"), {"pid": child.pid, "pid_start": "1"})
        olds = (jobarchive._start_of, jobarchive._pid_exists)
        jobarchive._start_of = proc.pid_start
        jobarchive._pid_exists = REAL_PID_EXISTS
        self.addCleanup(lambda: (setattr(jobarchive, "_start_of", olds[0]),
                                 setattr(jobarchive, "_pid_exists", olds[1])))
        self.assertFalse(jobarchive._is_windows())
        self.assertFalse(jobarchive._pid_exists(child.pid))
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual([DONE_OLD], report["worktree_removed"], report)
        self.assertFalse(os.path.exists(wt))

    def sessions(self, *recs):
        old = jobarchive._sessions
        jobarchive._sessions = lambda: list(recs)
        self.addCleanup(setattr, jobarchive, "_sessions", old)

    def test_a_worktree_a_running_session_uses_is_kept(self):
        wt = self.wt(DONE_OLD)
        os.makedirs(os.path.join(wt, "sub"))
        self.sessions({"name": "s1", "cwd": os.path.join(wt, "sub"), "live": True})
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["archived"])
        self.assertEqual([], report["worktree_removed"])
        self.assertIn("session s1", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isdir(wt))

    def test_a_session_whose_liveness_is_unknown_also_keeps_it(self):
        wt = self.wt(DONE_OLD)
        self.sessions({"name": "s2", "cwd": wt, "live": None})
        jobarchive.archive(7 * 86400, when=NOW)
        self.assertTrue(os.path.isdir(wt))

    def test_an_ended_session_or_another_directory_does_not_keep_it(self):
        wt = self.wt(DONE_OLD)
        other = self.wt(FAIL_OLD)
        self.sessions({"name": "gone", "cwd": wt, "live": False},
                      {"name": "elsewhere", "cwd": other + "-sibling", "live": True},
                      {"name": "nocwd", "cwd": "", "live": True})
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["worktree_removed"])
        self.assertFalse(os.path.exists(wt))

    def test_a_live_pid_whose_start_time_cannot_be_read_keeps_the_worktree(self):
        # The probe answers "" for a pid the OS still shows: proc.alive would say False
        # (Windows PowerShell failure or timeout does exactly this). For deletion: KEEP.
        wt = self.wt(DONE_OLD)
        self.probe(exists=(7,))
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["archived"])
        self.assertEqual([], report["worktree_removed"])
        self.assertIn("cannot be read", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isdir(wt))

    def test_a_probe_that_raises_is_treated_as_unreadable(self):
        wt = self.wt(DONE_OLD)
        self.probe(exists=(7,))
        def boom(pid):
            raise OSError("powershell timed out")
        jobarchive._start_of = boom
        jobarchive.archive(7 * 86400, when=NOW)
        self.assertTrue(os.path.isdir(wt))

    def test_a_pid_recorded_without_a_start_time_keeps_it_while_the_pid_exists(self):
        wt = self.wt(DONE_OLD)
        write(os.path.join(self.live, DONE_OLD + ".child"), {"pid": 7, "pid_start": ""})
        self.probe(exists=(7,))
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn("without a start time", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isdir(wt))

    def test_a_gone_pid_and_a_recycled_pid_do_not_keep_it(self):
        gone = self.wt(DONE_OLD)                       # pid 7 does not exist at all
        recycled = self.wt(FAIL_OLD)
        write(os.path.join(self.live, FAIL_OLD + ".child"), {"pid": 8, "pid_start": "old"})
        self.probe({8: "a different start"})          # readable and different: recycled
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual(sorted([DONE_OLD, FAIL_OLD]), sorted(report["worktree_removed"]))
        self.assertFalse(os.path.exists(gone) or os.path.exists(recycled))

    def test_a_missing_spec_keeps_the_worktree_because_git_cannot_be_pruned(self):
        wt = self.wt(DONE_OLD, repo="")
        os.unlink(os.path.join(self.live, DONE_OLD + ".spec"))
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["archived"])
        self.assertIn("repo is unknown", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isdir(wt))

    def test_an_unreadable_child_record_is_not_proof_the_child_is_gone(self):
        wt = self.wt(DONE_OLD)
        write(os.path.join(self.live, DONE_OLD + ".child"), "{not json")
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["archived"])
        self.assertIn("unreadable", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isdir(wt))

    def test_a_job_that_never_spawned_has_no_child_and_its_worktree_goes(self):
        wt = self.wt(FAIL_OLD)
        os.unlink(os.path.join(self.live, FAIL_OLD + ".child"))
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(FAIL_OLD, report["worktree_removed"])
        self.assertFalse(os.path.exists(wt))

    def test_a_running_or_too_recent_jobs_worktree_is_never_touched(self):
        run, new = self.wt(RUNNING), self.wt(DONE_NEW)
        jobarchive.archive(7 * 86400, when=NOW)
        self.assertTrue(os.path.isdir(run) and os.path.isdir(new))

    @unittest.skipIf(os.name == "nt", "needs an unprivileged symlink")
    def test_a_symlinked_worktree_is_never_followed(self):
        victim = os.path.join(os.path.dirname(self.live), "victim")
        os.makedirs(victim)
        write(os.path.join(victim, "precious"), "keep")
        os.symlink(victim, os.path.join(self.live, DONE_OLD))
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["archived"])
        self.assertEqual([], report["worktree_removed"])
        self.assertIn("not a plain directory", report["worktree_left_reasons"][0]["reason"])
        self.assertTrue(os.path.isfile(os.path.join(victim, "precious")))

    def test_a_teardown_that_leaves_the_directory_is_reported_not_claimed(self):
        self.wt(DONE_OLD)
        old = jobarchive._teardown
        jobarchive._teardown = lambda repo, path: None
        self.addCleanup(setattr, jobarchive, "_teardown", old)
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertIn(DONE_OLD, report["archived"])          # records stay archived
        self.assertEqual([], report["worktree_removed"])
        self.assertEqual(DONE_OLD, report["worktree_failed"][0]["job_id"])

    def test_inside_compares_windows_paths_the_windows_way(self):
        import ntpath
        root = "C:\\gbstate\\jobs"
        ok = lambda p: jobarchive._inside(p, root, ntpath)
        self.assertTrue(ok("C:\\gbstate\\jobs\\20231114-000000-d0d0d0"))
        self.assertTrue(ok("c:/gbstate/JOBS/20231114-000000-d0d0d0"))     # case, slashes
        self.assertTrue(ok("C:\\gbstate\\jobs"))
        self.assertFalse(ok("C:\\gbstate\\jobs-archive\\x"))      # sibling prefix
        self.assertFalse(ok("D:\\gbstate\\jobs\\x"))              # other drive
        self.assertFalse(ok("C:\\gbstate\\jobs\\..\\..\\x"))      # dot-dot
        self.assertFalse(ok("\\\\server\\share\\jobs\\x"))                  # UNC elsewhere

    def test_the_cli_has_the_escape_and_reports_the_worktrees(self):
        wt = self.wt(DONE_OLD)
        env = dict(os.environ, **{k: os.environ[k] for k in os.environ if k.startswith("GB_")})
        out = subprocess.run([sys.executable, GB, "jobs", "archive", "--older-than", "1d",
                              "--keep-worktrees", "--json"], capture_output=True, text=True,
                             env=env)
        self.assertEqual(0, out.returncode, out.stderr)
        self.assertEqual([DONE_OLD], json.loads(out.stdout)["worktree_left"])
        self.assertTrue(os.path.isdir(wt))

    def test_the_archive_is_a_sibling_of_jobs(self):
        self.assertEqual(os.path.join(os.path.dirname(self.live), "jobs-archive"),
                         jobarchive.archive_dir())

    def test_hand_moved_records_resolve_and_foreign_files_are_never_moved(self):
        """An operator moved records into jobs-archive/ by hand, with a move list and an undo
        script beside them. The fallback finds the records with no migration; archive and
        unarchive --all work around his two files and never move them."""
        arch = jobarchive.archive_dir()
        os.makedirs(arch)
        for suffix in self.FILES:
            os.rename(os.path.join(self.live, CANC_OLD + suffix),
                      os.path.join(arch, CANC_OLD + suffix))
        write(os.path.join(arch, "MOVE-LIST-20261201.tsv"), "job\tfile")
        write(os.path.join(arch, "UNDO-jobs-archive.ps1"), "# undo")
        payload = api.job_payload(CANC_OLD)
        self.assertTrue(payload["archived"])
        self.assertEqual("cancelled", payload["state"])
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual(sorted([DONE_OLD, FAIL_OLD]), report["archived"])
        back = jobarchive.unarchive(None, when=NOW)
        self.assertEqual(sorted([CANC_OLD, DONE_OLD, FAIL_OLD]), back["unarchived"])
        self.assertEqual(sorted(["MOVE-LIST-20261201.tsv", "UNDO-jobs-archive.ps1",
                                 jobarchive.MANIFEST_NAME]), sorted(os.listdir(arch)))

    def test_unarchive_one_and_all_restores_the_files_and_logs_it(self):
        jobarchive.archive(7 * 86400, when=NOW)
        report = jobarchive.unarchive([FAIL_OLD], when=NOW)
        self.assertEqual([FAIL_OLD], report["unarchived"])
        self.assertEqual([FAIL_OLD + s for s in self.FILES], self.names(self.live, FAIL_OLD))
        report = jobarchive.unarchive(None, when=NOW)
        self.assertEqual(sorted([DONE_OLD, CANC_OLD]), report["unarchived"])
        for job_id in (DONE_OLD, CANC_OLD):
            self.assertEqual(5, len(self.names(self.live, job_id)))
            self.assertEqual([], self.names(jobarchive.archive_dir(), job_id))
        self.assertEqual(3, sum(1 for l in self.manifest() if l["op"] == "unarchive"))
        self.assertEqual(sorted([DONE_NEW, CANC_OLD, FAIL_OLD, DONE_OLD, RUNNING], reverse=True),
                         [r["job_id"] for r in api.jobs_payload()["jobs"]])
        self.assertEqual(["NOPE-1"], jobarchive.unarchive(["NOPE-1"])["missing"])

    def test_unarchive_never_overwrites_a_live_file(self):
        jobarchive.archive(7 * 86400, when=NOW)
        write(os.path.join(self.live, DONE_OLD + ".log"), "a new log")
        report = jobarchive.unarchive([DONE_OLD], when=NOW)
        self.assertEqual(DONE_OLD, report["skipped"][0]["job_id"])
        with open(os.path.join(self.live, DONE_OLD + ".log"), encoding="utf-8") as f:
            self.assertEqual("a new log\n", f.read())
        self.assertEqual(5, len(self.names(jobarchive.archive_dir(), DONE_OLD)))

    def test_a_failed_rename_puts_back_what_moved(self):
        real = jobarchive._rename
        calls = []

        def third_fails(src, dst):
            calls.append(src)
            if len(calls) == 3:
                raise PermissionError(13, "in use", src)
            return real(src, dst)
        jobarchive._rename = third_fails
        try:
            report = jobarchive.archive(7 * 86400, when=NOW)
        finally:
            jobarchive._rename = real
        failed = report["failed"][0]
        self.assertIn("rolled back 2 file(s)", failed["reason"])
        self.assertNotIn("COULD NOT", failed["reason"])
        self.assertEqual([failed["job_id"] + s for s in self.FILES],
                         self.names(self.live, failed["job_id"]))
        self.assertEqual([], self.names(jobarchive.archive_dir(), failed["job_id"]))
        self.assertNotIn(failed["job_id"], [l["job_id"] for l in self.manifest()])
        self.assertEqual(2, len(report["archived"]), "the other jobs still move")

    def test_the_done_record_moves_last(self):
        real = jobarchive._rename
        order = []

        def record(src, dst):
            order.append(os.path.basename(src))
            return real(src, dst)
        jobarchive._rename = record
        try:
            jobarchive.archive(7 * 86400, when=NOW)
        finally:
            jobarchive._rename = real
        first = [n for n in order if n.startswith(DONE_OLD)]
        self.assertEqual(DONE_OLD + ".done", first[-1])

    def test_listing_excludes_archived_but_the_id_and_log_still_resolve(self):
        jobarchive.archive(7 * 86400, when=NOW)
        ids = [r["job_id"] for r in api.jobs_payload()["jobs"]]
        self.assertEqual(sorted([DONE_NEW, RUNNING], reverse=True), ids)
        payload = api.job_payload(FAIL_OLD)
        self.assertTrue(payload["archived"])
        self.assertEqual("failed", payload["state"])
        self.assertEqual({"job_id": FAIL_OLD}, payload["spec"])
        self.assertEqual("measured", payload["log"]["state"])
        self.assertFalse(api.job_payload(DONE_NEW)["archived"])
        self.assertIsNone(api.job_payload("20990101-000000-000000"))
        _ctx, host, port = self.start()
        status, _h, body = raw_request(host, port, "GET", "/api/jobs/" + FAIL_OLD)
        self.assertEqual(200, status)
        self.assertTrue(json.loads(body)["archived"])
        status, _h, body = raw_request(host, port, "GET", "/api/jobs/%s/log" % FAIL_OLD)
        self.assertEqual(200, status)
        self.assertIn(("log of " + FAIL_OLD).encode(), body if isinstance(body, bytes)
                      else body.encode())
        status, _h, body = raw_request(host, port, "GET", "/api/jobs?limit=10")
        self.assertEqual(2, json.loads(body)["total"])

    def test_cli_archive_dry_run_then_unarchive_all(self):
        env = dict(os.environ)
        env["HOME"] = self.tmp
        # --older-than 0: everything finished qualifies; RUNNING and UNCLAIMED still stay.
        dry = subprocess.run([sys.executable, GB, "jobs", "archive", "--older-than", "0",
                              "--dry-run", "--json"], env=env, capture_output=True, text=True)
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertEqual(4, len(json.loads(dry.stdout)["would_archive"]))
        self.assertFalse(os.path.exists(jobarchive.archive_dir()))
        run = subprocess.run([sys.executable, GB, "jobs", "archive", "--older-than", "0"],
                             env=env, capture_output=True, text=True)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("archived 4 job(s)", run.stdout)
        self.assertEqual([RUNNING], api.job_ids())
        back = subprocess.run([sys.executable, GB, "jobs", "unarchive", "--all"],
                              env=env, capture_output=True, text=True)
        self.assertEqual(0, back.returncode, back.stderr)
        self.assertIn("unarchived 4 job(s)", back.stdout)
        self.assertEqual(5, len(api.job_ids()))
        bad = subprocess.run([sys.executable, GB, "jobs", "archive", "--older-than", "soon"],
                             env=env, capture_output=True, text=True)
        self.assertEqual(2, bad.returncode)



class SafeArchive(ApiTestCase):
    """`archive(safe_worktrees=True)`, the mode the daemon's daily housekeeping uses (LN-14).

    Real git repos and real worktrees. Never forced: a clean worktree goes with a plain
    `git worktree remove`, and a locked, dirty (tracked change, untracked or ignored file) or
    uncheckable one keeps the whole job, records and worktree, reported with its code.
    """

    JOB = DONE_OLD

    def setUp(self):
        super().setUp()
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        self.live = jobs_dir()
        os.makedirs(self.live, exist_ok=True)
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        self.env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=os.path.join(home, ".config"),
                        GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        env = mock.patch.dict(os.environ, {"HOME": home, "XDG_CONFIG_HOME": self.env["XDG_CONFIG_HOME"],
                                           "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.git(self.repo, "init", "-q")
        with open(os.path.join(self.repo, ".gitignore"), "w") as f:
            f.write("*.ignored\n")
        with open(os.path.join(self.repo, "one.txt"), "w") as f:
            f.write("one\n")
        self.git(self.repo, "add", ".gitignore", "one.txt")
        self.git(self.repo, "commit", "-q", "-m", "first")
        sha = self.git(self.repo, "rev-parse", "HEAD")
        self.wt = os.path.join(self.live, self.JOB)
        worktree.create(self.repo, sha, self.wt)
        for name, obj in ((".claim", {"job_id": self.JOB, "pid": None}),
                          (".spec", {"job_id": self.JOB, "repo": self.repo}),
                          (".log", "log"),
                          (".done", {"job_id": self.JOB, "outcome": "done", "ended_at": OLD})):
            write(os.path.join(self.live, self.JOB + name), obj)
        for attr, value in (("_sessions", lambda: []),
                            ("_teardown", self._no_teardown)):
            self.addCleanup(setattr, jobarchive, attr, getattr(jobarchive, attr))
            setattr(jobarchive, attr, value)
        # Every git argv the worktree module runs, recorded on the way through.
        self.argvs = []
        real = worktree._git
        self.addCleanup(setattr, worktree, "_git", real)

        def recording(args, *a, **kw):
            self.argvs.append(list(args))
            return real(args, *a, **kw)
        worktree._git = recording

    def _no_teardown(self, repo, path):
        raise AssertionError("the forcing teardown ran in safe mode: %s" % path)

    def git(self, cwd, *args):
        proc = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", "user.name=Example",
             "-c", "user.email=test@example.com", "-c", "init.defaultBranch=main", "-C", cwd]
            + list(args), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(0, proc.returncode, proc.stderr.decode("utf-8", "replace"))
        return proc.stdout.decode("utf-8", "replace").strip()

    def records(self, directory):
        try:
            return sorted(n for n in os.listdir(directory) if n.startswith(self.JOB + "."))
        except OSError:
            return []

    def put(self, name, text="x\n"):
        with open(os.path.join(self.wt, name), "w") as f:
            f.write(text)

    def run_safe(self, **kw):
        return jobarchive.archive(7 * 86400, when=NOW, safe_worktrees=True, **kw)

    def assert_held(self, report, code):
        self.assertEqual([self.JOB], [h["job_id"] for h in report["held"]])
        self.assertEqual(code, report["held"][0]["code"])
        self.assertIn(code, worktree.BLOCK_CODES)
        self.assertEqual([], report["archived"])
        self.assertEqual([], report["worktree_removed"])
        self.assertTrue(os.path.isdir(self.wt))
        self.assertEqual(4, len(self.records(self.live)), "the job's records stay live")
        self.assertEqual([], self.records(jobarchive.archive_dir()))
        self.assertFalse([a for a in self.argvs if a[:len(REMOVE)] == REMOVE])

    def assert_never_forced(self):
        for argv in self.argvs:
            self.assertNotIn("--force", argv)
            self.assertNotIn("-f", argv)
            self.assertNotIn("prune", argv)

    def test_a_clean_worktree_is_removed_with_a_plain_remove(self):
        report = self.run_safe()
        self.assertEqual([self.JOB], report["archived"])
        self.assertEqual([self.JOB], report["worktree_removed"])
        self.assertEqual([], report["held"])
        self.assertFalse(os.path.exists(self.wt))
        self.assertIn(REMOVE + [self.wt], self.argvs)
        for argv in self.argvs:
            self.assertEqual(list(worktree.PINNED), argv[:len(worktree.PINNED)])
        self.assert_never_forced()
        self.assertEqual(4, len(self.records(jobarchive.archive_dir())))
        self.assertNotIn(self.wt, self.git(self.repo, "worktree", "list"))

    def test_a_tracked_change_holds_the_job(self):
        self.put("one.txt", "changed\n")
        self.assert_held(self.run_safe(), "dirty")
        self.assert_never_forced()

    def test_an_untracked_file_holds_the_job(self):
        self.put("new.txt")
        self.assert_held(self.run_safe(), "dirty")

    def test_an_ignored_file_holds_the_job(self):
        # A plain `git worktree remove` would delete it, so it counts as dirty.
        self.put("build.ignored")
        self.assert_held(self.run_safe(), "dirty")
        self.assertTrue(os.path.exists(os.path.join(self.wt, "build.ignored")))

    def test_a_locked_worktree_holds_the_job(self):
        self.git(self.repo, "worktree", "lock", "--reason", "an operator is looking", self.wt)
        self.assert_held(self.run_safe(), "locked")
        self.assert_never_forced()

    def test_a_git_that_fails_holds_the_job_unchecked(self):
        worktree._git = lambda args, *a, **kw: (self.argvs.append(list(args)) or (128, "", "fatal: broken"))
        self.assert_held(self.run_safe(), "unchecked")

    def test_a_git_that_times_out_holds_the_job_unchecked(self):
        worktree._git = lambda args, *a, **kw: (self.argvs.append(list(args)) or (124, "", "git did not finish"))
        self.assert_held(self.run_safe(), "unchecked")

    def test_a_missing_repo_holds_the_job_unchecked(self):
        write(os.path.join(self.live, self.JOB + ".spec"),
              {"job_id": self.JOB, "repo": os.path.join(self.tmp, "gone")})
        self.assert_held(self.run_safe(), "unchecked")

    def test_a_dry_run_reports_the_hold_too(self):
        self.put("new.txt")
        report = self.run_safe(dry_run=True)
        self.assertEqual("dirty", report["held"][0]["code"])
        self.assertEqual([], report["would_archive"])

    def hidden_edit(self, flag):
        """A tracked edit `git status` cannot see; a plain remove would delete it."""
        self.git(self.wt, "update-index", flag, "one.txt")
        self.put("one.txt", "the only copy of this edit\n")
        self.assertEqual("", self.git(self.wt, "status", "--porcelain", "--ignored", "--untracked-files=all"))

    def test_an_assume_unchanged_edit_holds_the_job_and_survives(self):
        self.hidden_edit("--assume-unchanged")
        self.assert_held(self.run_safe(), "dirty")
        with open(os.path.join(self.wt, "one.txt")) as f:
            self.assertEqual("the only copy of this edit\n", f.read())
        self.assert_never_forced()

    def test_a_skip_worktree_edit_holds_the_job(self):
        self.hidden_edit("--skip-worktree")
        self.assert_held(self.run_safe(), "dirty")
        with open(os.path.join(self.wt, "one.txt")) as f:
            self.assertEqual("the only copy of this edit\n", f.read())

    def test_an_ls_files_failure_holds_the_job_unchecked(self):
        real = worktree._git

        def fake(args, *a, **kw):
            self.argvs.append(list(args))
            return (128, "", "fatal: broken") if args[len(worktree.PINNED)] == "ls-files" else real(args, *a, **kw)
        worktree._git = fake
        self.assert_held(self.run_safe(), "unchecked")

    def test_a_change_after_the_first_check_is_caught_by_the_second_and_nothing_is_removed(self):
        # Records move between the checks; something writes into the worktree there.
        old = jobarchive._blocker
        self.addCleanup(setattr, jobarchive, "_blocker", old)
        calls = []

        def clean_then_late_write(repo, path):
            calls.append(path)
            answer = old(repo, path)
            if len(calls) == 1:
                self.put("late.ignored")      # ignored: a plain remove would delete it without asking
            return answer
        jobarchive._blocker = clean_then_late_write
        report = self.run_safe()
        self.assertEqual(2, len(calls), "checked before the move and again before the removal")
        self.assertEqual([self.JOB], report["archived"])
        self.assertEqual([], report["worktree_removed"])
        self.assertEqual([{"job_id": self.JOB, "code": jobarchive.REMOVE_CHANGED, "path": self.wt,
                           "reason": report["worktree_failed"][0]["reason"]}], report["worktree_failed"])
        self.assertTrue(report["worktree_failed"][0]["reason"].startswith("dirty: "))
        self.assertTrue(os.path.exists(os.path.join(self.wt, "late.ignored")))
        self.assertFalse([a for a in self.argvs if a[:len(REMOVE)] == REMOVE], "no removal attempted")
        self.assertEqual(4, len(self.records(jobarchive.archive_dir())))
        self.assert_never_forced()

    def test_a_second_check_that_raises_or_answers_oddly_removes_nothing(self):
        # `_remove_worktree_plain` is the step after the move: its own check is the second one.
        old = jobarchive._blocker
        self.addCleanup(setattr, jobarchive, "_blocker", old)

        def raising(repo, path):
            raise RuntimeError("boom")
        for blocker in (raising, lambda repo, path: ("weird", "?")):
            jobarchive._blocker = blocker
            report = {"worktree_failed": [], "worktree_removed": []}
            jobarchive._remove_worktree_plain(self.JOB, self.wt, self.repo, report)
            self.assertEqual([], report["worktree_removed"])
            self.assertEqual(jobarchive.REMOVE_CHANGED, report["worktree_failed"][0]["code"])
            self.assertTrue(report["worktree_failed"][0]["reason"].startswith("unchecked: "))
            self.assertTrue(os.path.isdir(self.wt))
        self.assertFalse([a for a in self.argvs if a[:len(REMOVE)] == REMOVE])

    def test_a_remove_git_refuses_leaves_the_directory_and_is_reported(self):
        # Both checks passed, then a change appeared before the removal: git refuses, and that is final.
        old = jobarchive._blocker
        self.addCleanup(setattr, jobarchive, "_blocker", old)
        calls = []

        def check_then_dirty(repo, path):
            calls.append(path)
            answer = old(repo, path)
            if len(calls) == 2:
                self.put("late.txt")
            return answer
        jobarchive._blocker = check_then_dirty
        report = self.run_safe()
        self.assertEqual(self.wt, report["worktree_failed"][0]["path"])
        self.assertEqual([self.JOB], report["archived"])
        self.assertEqual([], report["worktree_removed"])
        self.assertEqual([self.JOB], [f["job_id"] for f in report["worktree_failed"]])
        self.assertEqual(jobarchive.REMOVE_REFUSED, report["worktree_failed"][0]["code"])
        self.assertTrue(os.path.exists(os.path.join(self.wt, "late.txt")))
        self.assertEqual(1, len([a for a in self.argvs if a[:len(REMOVE)] == REMOVE]),
                         "one plain attempt, never retried")
        self.assert_never_forced()

    def test_the_operator_mode_is_unchanged_and_still_uses_teardown(self):
        calls = []
        jobarchive._teardown = lambda repo, path: calls.append((repo, path))
        self.put("new.txt")
        report = jobarchive.archive(7 * 86400, when=NOW)
        self.assertEqual([(self.repo, self.wt)], calls)
        self.assertEqual([], report["held"])
        self.assertEqual([self.JOB], report["archived"])


def _code_without_docstring(fn):
    """The source of `fn` less its docstring, cut by position: from Python 3.13 on `__doc__` is dedented,
    so removing its text from the source finds nothing."""
    import ast
    import inspect
    src = inspect.getsource(fn)
    first = ast.parse(src).body[0].body[0]
    lines = src.splitlines(True)
    if isinstance(first, ast.Expr) and isinstance(getattr(first.value, "value", None), str):
        del lines[first.lineno - 1:first.end_lineno]
    return "".join(lines)


class SafePathHasNoForce(unittest.TestCase):
    """The unattended path's code (docstrings aside) names no force flag, no rmtree, no prune."""

    def test_no_force_in_the_unattended_path(self):
        import inspect
        from galaxybrain import housekeeping
        sources = [inspect.getsource(housekeeping)]
        for fn in (worktree.removal_blocker, worktree.remove_plain, jobarchive._remove_worktree_plain,
                   jobarchive._check):
            sources.append(_code_without_docstring(fn))
        for text in sources:
            for word in ("--force", "rmtree", "teardown(", '"prune"', '"-f"'):
                self.assertNotIn(word, text)

    def test_archive_safe_branch_only_reaches_the_plain_removal(self):
        # The body of `archive` itself: forcing words nowhere, and the branch `safe_worktrees`
        # takes for the removal calls only `_remove_worktree_plain`.
        body = _code_without_docstring(jobarchive.archive)
        for word in ("--force", "rmtree", "teardown(", '"prune"', '"-f"'):
            self.assertNotIn(word, body)
        head, sep, rest = body.partition("                if safe_worktrees:\n")
        self.assertTrue(sep, "the removal branch is where this test expects it")
        safe, sep, _unsafe = rest.partition("                else:\n")
        self.assertTrue(sep)
        self.assertEqual(["_remove_worktree_plain(job_id, wt, repo, report)"],
                         [line.strip() for line in safe.splitlines() if line.strip()])


if __name__ == "__main__":
    unittest.main()
