"""claim.py — the O_EXCL claim, the done record, and reconciliation.

Every test here runs with `FABRIC_STATE` and `FABRIC_BUS` pointed inside a `mkdtemp()`, so
nothing can reach `~/.fabric` or `~/.cockpit/events.jsonl` (CONTRACT §0 rule 2). The
`FABRIC_BUS` override does double duty: one test asserts that `reconcile()` writes no bus
file at all, because emission belongs to the runner daemon and not to this module.
"""
from __future__ import annotations

import errno
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from galaxybrain import claim, creds, ensure_jobs_dir, jobs_dir, proc
from galaxybrain.ids import now

JOB_A = "20260817-120000-aaaaaa"
JOB_B = "20260817-120500-bbbbbb"


def dead_pid():
    """A pid that really is gone: spawn a trivial child and reap it.

    Better than a made-up number — a hardcoded pid can be live on the machine running the
    test, which would turn a "pid is gone" assertion into a "pid reuse" one at random.
    """
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def record_for(job_id, pid, pid_start, worktree="/tmp/wt"):
    return {
        "job_id": job_id,
        "pid": pid,
        "pid_start": pid_start,
        "started_at": now(),
        "worktree": worktree,
        "assignee": {"name": "host-a", "fingerprint": "SHA256:test"},
        "spec_sha256": "0" * 64,
    }


class ClaimTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-claim-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = {k: os.environ.get(k) for k in ("FABRIC_STATE", "FABRIC_BUS")}
        self.addCleanup(self._restore)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")

    def _restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class TestPaths(ClaimTestCase):
    def test_every_path_lives_under_state_home_and_contains_the_job_id(self):
        for path in (claim.claim_path(JOB_A), claim.done_path(JOB_A),
                     claim.log_path(JOB_A), claim.worktree_path(JOB_A)):
            self.assertTrue(path.startswith(os.path.join(self.tmp, "jobs")), path)
            self.assertIn(JOB_A, path)

    def test_unsafe_job_ids_are_refused_not_sanitized(self):
        for bad in ("../evil", "a/b", "", ".hidden", "..", None, 7, "with space"):
            self.assertRaises(ValueError, claim.claim_path, bad)


class TestClaim(ClaimTestCase):
    def test_first_claim_wins(self):
        self.assertTrue(claim.claim(JOB_A, record_for(JOB_A, 1234, "999")))
        self.assertTrue(claim.has_claim(JOB_A))
        self.assertEqual(claim.read_claim(JOB_A)["pid"], 1234)

    def test_second_claim_returns_false_and_leaves_the_first_record_intact(self):
        first = record_for(JOB_A, 1234, "999")
        self.assertTrue(claim.claim(JOB_A, first))
        with open(claim.claim_path(JOB_A), "rb") as f:
            raw_before = f.read()

        second = record_for(JOB_A, 5678, "111")
        self.assertFalse(claim.claim(JOB_A, second),
                         "a claim that already exists is the mechanism, not an error")

        with open(claim.claim_path(JOB_A), "rb") as f:
            raw_after = f.read()
        self.assertEqual(raw_before, raw_after, "an existing claim must never be truncated "
                                                "or overwritten")
        self.assertEqual(claim.read_claim(JOB_A)["pid"], 1234)

    def test_claim_is_0600(self):
        claim.claim(JOB_A, record_for(JOB_A, 1234, "999"))
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(claim.claim_path(JOB_A)))
        else:
            self.assertEqual(stat.S_IMODE(os.stat(claim.claim_path(JOB_A)).st_mode), 0o600)

    def test_claim_is_one_json_line(self):
        claim.claim(JOB_A, record_for(JOB_A, 1234, "999"))
        with open(claim.claim_path(JOB_A), "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["job_id"], JOB_A)

    def test_claim_records_every_contract_field(self):
        claim.claim(JOB_A, record_for(JOB_A, 1234, "999"))
        got = claim.read_claim(JOB_A)
        for field in claim.CLAIM_FIELDS:
            self.assertIn(field, got)
        self.assertEqual(claim.claim_problems(got), [])

    def test_claim_problems_names_a_missing_pid_start(self):
        problems = claim.claim_problems({"job_id": JOB_A, "pid": 1})
        self.assertTrue(any("pid_start" in p for p in problems))
        self.assertTrue(any("worktree" in p for p in problems))

    def test_missing_and_malformed_claims_read_as_empty(self):
        self.assertEqual(claim.read_claim(JOB_A), {})
        claim.claim(JOB_B, record_for(JOB_B, 1, "1"))
        with open(claim.claim_path(JOB_B), "w", encoding="utf-8") as f:
            f.write("{not json at all\n")
        self.assertEqual(claim.read_claim(JOB_B), {})   # never a crash


class TestDone(ClaimTestCase):
    def test_write_done_then_read_done(self):
        claim.claim(JOB_A, record_for(JOB_A, 1234, "999"))
        claim.write_done(JOB_A, {"state": "job-done", "exit": 0})
        got = claim.read_done(JOB_A)
        self.assertEqual(got["state"], "job-done")
        self.assertEqual(got["job_id"], JOB_A)
        self.assertIn("ended_at", got)
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(claim.done_path(JOB_A)))
        else:
            self.assertEqual(stat.S_IMODE(os.stat(claim.done_path(JOB_A)).st_mode), 0o600)

    def test_write_done_is_safe_twice(self):
        claim.write_done(JOB_A, {"state": "job-failed", "exit": 1})
        claim.write_done(JOB_A, {"state": "job-done", "exit": 0})
        self.assertEqual(claim.read_done(JOB_A)["state"], "job-done")

    def test_no_done_leaves_no_temp_files_behind(self):
        claim.write_done(JOB_A, {"state": "job-done"})
        leftovers = [n for n in os.listdir(os.path.join(self.tmp, "jobs"))
                     if n.startswith(".done-")]
        self.assertEqual(leftovers, [])

    def test_done_record_exists_independently_of_the_bus(self):
        # CONTRACT §4.3: written BEFORE the result event, so the bus is never the only
        # record of an outcome.
        claim.write_done(JOB_A, {"state": "job-done"})
        self.assertTrue(os.path.exists(claim.done_path(JOB_A)))
        self.assertFalse(os.path.exists(os.environ["FABRIC_BUS"]))


class TestReconcile(ClaimTestCase):
    def test_nothing_to_reconcile(self):
        self.assertEqual(claim.reconcile(), [])

    def test_claim_with_a_done_record_is_skipped(self):
        claim.claim(JOB_A, record_for(JOB_A, 1234, "999"))
        claim.write_done(JOB_A, {"state": "job-done"})
        self.assertEqual(claim.reconcile(), [])

    def test_live_claim_is_adopted(self):
        pid = os.getpid()
        start = proc.pid_start(pid)
        claim.claim(JOB_A, record_for(JOB_A, pid, start))
        outcomes = claim.reconcile()
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["job_id"], JOB_A)
        self.assertEqual(outcomes[0]["outcome"], "adopted")
        self.assertEqual(outcomes[0]["evidence"]["pid"], pid)
        self.assertEqual(outcomes[0]["evidence"]["pid_start"], start)
        self.assertIn("log", outcomes[0]["evidence"])

    def test_dead_claim_fails_citing_the_recorded_pid_and_start(self):
        claim.claim(JOB_A, record_for(JOB_A, 4242, "8675309"))
        outcomes = claim.reconcile(alive_fn=lambda pid, want: False)
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["outcome"], "failed")
        evidence = outcomes[0]["evidence"]
        self.assertEqual(evidence["pid"], 4242)
        self.assertEqual(evidence["pid_start"], "8675309")
        self.assertEqual(evidence["worktree"], "/tmp/wt")
        self.assertEqual(evidence["spec_sha256"], "0" * 64)
        self.assertTrue(evidence["reason"])

    def test_recycled_pid_fails_and_the_evidence_says_why(self):
        # A live pid whose start-time does not match the claim: the job is dead and the
        # number belongs to somebody else. Reported failed, and the reason distinguishes
        # reuse from "the pid is gone" because the two want different human responses.
        pid = os.getpid()
        claim.claim(JOB_A, record_for(JOB_A, pid, "definitely-not-the-real-start"))
        outcomes = claim.reconcile()
        self.assertEqual(outcomes[0]["outcome"], "failed")
        evidence = outcomes[0]["evidence"]
        self.assertEqual(evidence["pid_start"], "definitely-not-the-real-start")
        self.assertEqual(evidence["observed_pid_start"], proc.pid_start(pid))
        self.assertIn("reuse", evidence["reason"])

    def test_gone_pid_reason_differs_from_reuse(self):
        gone = dead_pid()
        claim.claim(JOB_A, record_for(JOB_A, gone, "8675309"))
        outcomes = claim.reconcile()
        self.assertEqual(outcomes[0]["outcome"], "failed")
        evidence = outcomes[0]["evidence"]
        self.assertEqual(evidence["observed_pid_start"], "")
        self.assertIn("is gone", evidence["reason"])
        self.assertNotIn("reuse", evidence["reason"])

    def test_claim_without_a_pid_start_can_never_be_adopted(self):
        claim.claim(JOB_A, record_for(JOB_A, os.getpid(), ""))
        outcomes = claim.reconcile()
        self.assertEqual(outcomes[0]["outcome"], "failed")
        self.assertIn("never be verified", outcomes[0]["evidence"]["reason"])

    def test_mixed_claims_are_all_reported_in_job_id_order(self):
        pid = os.getpid()
        claim.claim(JOB_A, record_for(JOB_A, pid, proc.pid_start(pid)))
        claim.claim(JOB_B, record_for(JOB_B, 4242, "8675309"))
        outcomes = claim.reconcile(alive_fn=lambda p, w: p == pid and bool(w))
        self.assertEqual([o["job_id"] for o in outcomes], [JOB_A, JOB_B])
        self.assertEqual([o["outcome"] for o in outcomes], ["adopted", "failed"])

    def test_reconcile_writes_nothing_at_all(self):
        # Emission is the runner daemon's job (CONTRACT §4.3). This module must stay free of
        # bus writes and must not invent a done record for a claim it just judged.
        claim.claim(JOB_A, record_for(JOB_A, 4242, "8675309"))
        before = sorted(os.listdir(os.path.join(self.tmp, "jobs")))
        claim.reconcile(alive_fn=lambda pid, want: False)
        claim.reconcile(alive_fn=lambda pid, want: False)
        self.assertEqual(sorted(os.listdir(os.path.join(self.tmp, "jobs"))), before)
        self.assertFalse(os.path.exists(os.environ["FABRIC_BUS"]))
        self.assertFalse(claim.has_done(JOB_A))

    def test_a_stray_file_in_jobs_does_not_abort_the_pass(self):
        claim.claim(JOB_A, record_for(JOB_A, 4242, "8675309"))
        with open(os.path.join(self.tmp, "jobs", "not a job id.claim"), "w",
                  encoding="utf-8") as f:
            f.write("{}\n")
        outcomes = claim.reconcile(alive_fn=lambda pid, want: False)
        self.assertEqual([o["job_id"] for o in outcomes], [JOB_A])

    def test_reconcile_is_idempotent(self):
        claim.claim(JOB_A, record_for(JOB_A, 4242, "8675309"))
        first = claim.reconcile(alive_fn=lambda pid, want: False)
        second = claim.reconcile(alive_fn=lambda pid, want: False)
        self.assertEqual([o["outcome"] for o in first], [o["outcome"] for o in second])

    def test_unreadable_claim_still_reports_a_failure_rather_than_vanishing(self):
        claim.claim(JOB_A, record_for(JOB_A, 4242, "8675309"))
        with open(claim.claim_path(JOB_A), "w", encoding="utf-8") as f:
            f.write("truncated{")
        outcomes = claim.reconcile()
        self.assertEqual(outcomes[0]["outcome"], "failed")
        self.assertIsNone(outcomes[0]["evidence"]["pid"])


class TestChildSidecar(ClaimTestCase):
    """The claim-first ordering: claim before spawn, then record the child's identity.

    Claiming after the spawn would mean the loser of the race had already made an attempt,
    so the claim must come first — and then the pid it is specified to carry does not exist
    yet. See the module docstring in claim.py; this is the flagged resolution.
    """

    def test_record_child_then_reconcile_adopts_from_the_sidecar(self):
        record = record_for(JOB_A, None, "")
        record["pid"] = None
        record["pid_start"] = ""
        self.assertTrue(claim.claim(JOB_A, record))       # claim BEFORE the spawn
        pid = os.getpid()
        self.assertTrue(claim.record_child(JOB_A, pid, proc.pid_start(pid)))
        outcomes = claim.reconcile()
        self.assertEqual(outcomes[0]["outcome"], "adopted")
        self.assertEqual(outcomes[0]["evidence"]["pid"], pid)
        self.assertEqual(outcomes[0]["evidence"]["pid_source"], "child")
        self.assertEqual(outcomes[0]["evidence"]["child"], claim.child_path(JOB_A))

    def test_a_second_child_record_is_refused(self):
        claim.claim(JOB_A, record_for(JOB_A, None, ""))
        self.assertTrue(claim.record_child(JOB_A, 1234, "999"))
        self.assertFalse(claim.record_child(JOB_A, 5678, "111"),
                         "a second child for one job_id would be a second attempt")
        self.assertEqual(claim.read_child(JOB_A)["pid"], 1234)

    def test_child_record_is_0600_and_missing_reads_empty(self):
        self.assertEqual(claim.read_child(JOB_A), {})
        claim.record_child(JOB_A, 1234, "999")
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(claim.child_path(JOB_A)))
        else:
            self.assertEqual(stat.S_IMODE(os.stat(claim.child_path(JOB_A)).st_mode), 0o600)
        self.assertIn("recorded_at", claim.read_child(JOB_A))

    def test_a_crash_between_claim_and_spawn_is_reported_failed(self):
        # The window is real and this is the honest outcome: nothing identifiable ran, so
        # nothing is adopted, and at-most-once means it is never retried either.
        claim.claim(JOB_A, record_for(JOB_A, None, ""))
        outcomes = claim.reconcile()
        self.assertEqual(outcomes[0]["outcome"], "failed")
        self.assertEqual(outcomes[0]["evidence"]["pid_source"], "claim")
        self.assertIn("never be verified", outcomes[0]["evidence"]["reason"])

    def test_the_claim_still_wins_over_the_sidecar(self):
        claim.claim(JOB_A, record_for(JOB_A, 4242, "8675309"))
        claim.record_child(JOB_A, 9999, "different")
        evidence = claim.reconcile(alive_fn=lambda pid, want: False)[0]["evidence"]
        self.assertEqual(evidence["pid_source"], "claim")
        self.assertEqual(evidence["pid"], 4242)


class TestAtMostOnceEndToEnd(ClaimTestCase):
    """The property the whole module exists for, spelled out as a scenario."""

    def test_cursor_replay_starts_nothing(self):
        started = []

        def attempt(job_id):
            """What the runner does per bus line: claim first, only then spawn."""
            if not claim.claim(job_id, record_for(job_id, 1234, "999")):
                return False
            started.append(job_id)
            return True

        self.assertTrue(attempt(JOB_A))
        # Replay the same batch three times, as a crashed daemon with an un-acked cursor
        # would, plus a second daemon racing it.
        for _ in range(3):
            self.assertFalse(attempt(JOB_A))
        self.assertEqual(started, [JOB_A])

    def test_claim_spawn_reconcile_adopt_then_fail(self):
        """The D-10 chain in miniature, with a real child and a real log file."""
        self.assertTrue(claim.claim(JOB_A, record_for(JOB_A, None, "")))
        pid, start = proc.spawn_to_file(
            [sys.executable, "-c",
             "import time; print('running', flush=True); time.sleep(30)"],
            self.tmp, dict(os.environ), claim.log_path(JOB_A))
        self.assertTrue(claim.record_child(JOB_A, pid, start))
        try:
            # A daemon that restarts here finds the claim, does not re-run it, and adopts
            # the still-running child — possible only because its output is in this file and
            # never in a pipe the dead daemon held (CONTRACT §4.3).
            adopted = claim.reconcile()
            self.assertEqual(adopted[0]["outcome"], "adopted")
            self.assertEqual(adopted[0]["evidence"]["log"], claim.log_path(JOB_A))
            deadline = time.time() + 10.0
            body = ""
            while time.time() < deadline and "running" not in body:
                try:
                    with open(claim.log_path(JOB_A), "r", encoding="utf-8") as f:
                        body = f.read()
                except OSError:
                    body = ""
                if "running" not in body:
                    time.sleep(0.05)
            self.assertIn("running", body)
            self.assertFalse(claim.claim(JOB_A, record_for(JOB_A, 1, "1")))
        finally:
            os.kill(pid, 9)
            proc.spawned_popen(pid).wait()
        # Same claim, dead child: now it fails, citing the identity that was recorded.
        failed = claim.reconcile()
        self.assertEqual(failed[0]["outcome"], "failed")
        self.assertEqual(failed[0]["evidence"]["pid"], pid)
        self.assertEqual(failed[0]["evidence"]["pid_start"], start)
        # And once the outcome is written down, reconciliation leaves it alone.
        claim.write_done(JOB_A, {"state": "job-failed"})
        self.assertEqual(claim.reconcile(), [])


class OnlyEEXISTMeansSomeoneElseWonTest(unittest.TestCase):
    """A failed `O_EXCL` open is "another runner won" ONLY when the errno is EEXIST.

    This is the at-most-once primitive. `EEXIST` means a peer got there first, so the honest
    answer is False — do not run the job. Every OTHER OSError (permission denied, read-only
    filesystem, disk full, too many open files) means THIS machine could not attempt the claim
    at all, and swallowing it as False would tell a runner it lost a race it never entered.
    The job would then be claimed by nobody and sit unassigned forever, with nothing on the bus
    explaining why — the failure mode this whole module exists to make impossible.

    The re-raise was never executed by any test (`tests/unreached_raises.py`). Reachable, just
    unexercised.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-claim-errno-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS")
        self._saved = dict((k, os.environ.get(k)) for k in self.keys)
        for k in ("GB_STATE", "FABRIC_STATE"):
            os.environ[k] = self.tmp
        for k in ("GB_BUS", "FABRIC_BUS"):
            os.environ[k] = os.path.join(self.tmp, "events.jsonl")

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_a_permission_error_propagates_instead_of_looking_like_a_lost_race(self):
        if os.name == "nt":
            self.skipTest("POSIX mode bits")
        jobs = jobs_dir()
        ensure_jobs_dir()
        os.chmod(jobs, 0o500)                       # readable, not writable
        self.addCleanup(os.chmod, jobs, 0o700)
        try:
            with open(os.path.join(jobs, ".probe"), "w"):
                pass
        except OSError:
            pass
        else:
            os.unlink(os.path.join(jobs, ".probe"))
            self.skipTest("this user can write to a 0500 directory (running as root?)")

        with self.assertRaises(OSError) as caught:
            claim.claim("20260825-000000-aaaaaa", "r")
        self.assertNotEqual(errno.EEXIST, caught.exception.errno,
                            "an EEXIST here would mean the test is not exercising the branch "
                            "it claims to")

    def test_eexist_really_does_return_false(self):
        """The other side of the line, so the assertion above cannot be satisfied by refusing
        everything."""
        ensure_jobs_dir()
        job_id = "20260825-000000-bbbbbb"
        self.assertTrue(claim.claim(job_id, "r"))
        self.assertFalse(claim.claim(job_id, "other"),
                         "a second claim on one job must be a quiet False, not an exception")


if __name__ == "__main__":
    unittest.main()
