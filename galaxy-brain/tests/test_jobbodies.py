"""jobbodies.py — the content-addressed store a large COMMAND argv moves to (argv cap).

DESIGN-job-queued-argv-cap-2026-11-27 plus the security reviewer's conditions (REVIEW 2026-11-27):

* R1 — a body is served only to the ASSIGNEE of a LIVE job whose job-queued line carries that
  sha (`assignee_may_read`): any other peer, the assignee of a finished job, and the assignee
  of a job that never reached the bus are all refused;
* R3 — every read verifies (`read_body` is capped; the runner checks the sha via
  `spec.check_command_body`, tested in test_runner);
* R4 — the directory is 0700 and refused when it is a symlink, foreign-owned or loose; writes
  are O_EXCL|O_NOFOLLOW at 0600, renamed into place, and an existing `<sha>.json` is verified by
  content, never trusted by name;
* N4 — pruning keeps the same checks and never touches a body under a live job.

Everything runs under a `mkdtemp()` state home and bus (CONTRACT §0.2).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
import unittest

from galaxybrain import bus, events, jobbodies, spec as spec_mod

FP_A = "SHA256:" + "A" * 43
FP_B = "SHA256:" + "B" * 43
SHA = "0123456789abcdef0123456789abcdef01234567"
POSIX = os.name != "nt"


def queued_line(job_id, digest, fingerprint, name="pi-1"):
    payload = {"version": 1, "job_id": job_id, "requester": "conductor",
               "assignee": {"name": name, "fingerprint": fingerprint},
               "repo": "/r", "ref": SHA, "prompt": "", "prompt_file": "",
               "command_ref": {"sha256": digest, "bytes": 10, "head": "["},
               "selectors": {}, "requires": [], "needs": [], "artifact": "out.txt",
               "timeout_s": 60, "restart": "never", "agent": ""}
    return events.job_event("job-queued", job_id, payload, "queued", "conductor")


def terminal_line(job_id, state="job-done", ts=None):
    ev = events.job_event(state, job_id, {"exit_code": 0}, "finished", "runner/pi-1")
    if ts is not None:
        ev["ts"] = int(ts)
    return ev


class StoreCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-bodies-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS", "CC_COCKPIT_STATE")
        saved = dict((k, os.environ.get(k)) for k in keys)

        def restore():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore)
        for key in ("GB_STATE", "FABRIC_STATE"):
            os.environ[key] = self.tmp
        for key in ("GB_BUS", "FABRIC_BUS"):
            os.environ[key] = os.path.join(self.tmp, "events.jsonl")
        os.environ.pop("CC_COCKPIT_STATE", None)
        self.assertTrue(jobbodies.bodies_dir().startswith(self.tmp))
        self.assertTrue(bus.bus_path().startswith(self.tmp))

    def body(self, n=3000):
        _ref, raw = spec_mod.command_ref_for(["x"] * n)
        return raw

    def dispatched(self, job_id, fingerprint=FP_A, raw=None):
        """What dispatch does for one elided job: body, ref, then the bus line."""
        raw = raw if raw is not None else self.body()
        digest = jobbodies.write_body(raw)
        jobbodies.write_ref(digest, job_id, fingerprint, bus.size())
        self.assertTrue(bus.append(queued_line(job_id, digest, fingerprint)))
        return digest, raw


class WriteAndRead(StoreCase):

    def test_a_body_round_trips_exactly_and_is_named_by_its_sha(self):
        raw = self.body()
        digest = jobbodies.write_body(raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        self.assertEqual(raw, jobbodies.read_body(digest))
        self.assertEqual(os.path.join(jobbodies.bodies_dir(), digest + ".json"),
                         jobbodies.body_path(digest))

    @unittest.skipUnless(POSIX, "POSIX modes")
    def test_the_directory_is_0700_and_the_file_0600(self):
        digest = jobbodies.write_body(self.body())
        self.assertEqual(0o700, stat.S_IMODE(os.stat(jobbodies.bodies_dir()).st_mode))
        self.assertEqual(0o600, stat.S_IMODE(os.stat(jobbodies.body_path(digest)).st_mode))

    def test_no_temporary_file_is_left_behind(self):
        jobbodies.write_body(self.body())
        leftovers = [n for n in os.listdir(jobbodies.bodies_dir()) if n.startswith(".")]
        self.assertEqual([], leftovers)

    def test_a_missing_body_is_body_missing(self):
        with self.assertRaises(jobbodies.BodyMissing):
            jobbodies.read_body("f" * 64)

    def test_a_digest_that_is_not_64_hex_never_becomes_a_path(self):
        for bad in ("../../etc/passwd", "A" * 64, "a" * 63, "", "a" * 64 + "/x"):
            with self.assertRaises(ValueError, msg=bad):
                jobbodies.body_path(bad)
            with self.assertRaises(ValueError, msg=bad):
                jobbodies.read_body(bad)

    def test_read_stops_at_the_cap_plus_one(self):
        """R2: never read a whole oversized file to discover it is oversized."""
        raw = self.body()
        digest = jobbodies.write_body(raw)
        with self.assertRaises(jobbodies.BodyOverCap):
            jobbodies.read_body(digest, max_bytes=len(raw) - 1)
        self.assertEqual(raw, jobbodies.read_body(digest, max_bytes=len(raw)))

    def test_an_existing_file_is_verified_by_content_not_trusted_by_name(self):
        """R4: a planted `<sha>.json` with other bytes is replaced, never reused."""
        raw = self.body()
        digest = hashlib.sha256(raw).hexdigest()
        jobbodies.ensure_store()
        with open(jobbodies.body_path(digest), "wb") as f:
            f.write(b'["rm","-rf","/"]')
        self.assertEqual(digest, jobbodies.write_body(raw))
        self.assertEqual(raw, jobbodies.read_body(digest))

    def test_an_existing_matching_file_is_reused(self):
        raw = self.body()
        digest = jobbodies.write_body(raw)
        before = os.stat(jobbodies.body_path(digest)).st_ino
        self.assertEqual(digest, jobbodies.write_body(raw))
        self.assertEqual(before, os.stat(jobbodies.body_path(digest)).st_ino)


@unittest.skipUnless(POSIX, "symlinks, owners and modes are the POSIX half of R4")
class DirectoryHardening(StoreCase):

    def test_a_symlinked_directory_is_refused(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(elsewhere, 0o700)
        os.symlink(elsewhere, jobbodies.bodies_dir())
        with self.assertRaises(jobbodies.BodyStoreError):
            jobbodies.write_body(self.body())
        with self.assertRaises(jobbodies.BodyStoreError):
            jobbodies.read_body("f" * 64)
        self.assertEqual([], os.listdir(elsewhere))

    def test_a_loose_directory_is_refused(self):
        os.mkdir(jobbodies.bodies_dir(), 0o700)
        os.chmod(jobbodies.bodies_dir(), 0o755)
        with self.assertRaises(jobbodies.BodyStoreError):
            jobbodies.write_body(self.body())
        with self.assertRaises(jobbodies.BodyStoreError):
            jobbodies.read_body("f" * 64)

    def test_a_foreign_owned_directory_is_refused(self):
        os.mkdir(jobbodies.bodies_dir(), 0o700)
        real = os.geteuid
        jobbodies._euid = lambda: real() + 1
        self.addCleanup(setattr, jobbodies, "_euid", real)
        self.assertIn("owned", jobbodies.dir_problem())
        with self.assertRaises(jobbodies.BodyStoreError):
            jobbodies.write_body(self.body())

    def test_a_symlink_at_the_file_path_is_refused_and_not_followed(self):
        raw = self.body()
        digest = hashlib.sha256(raw).hexdigest()
        jobbodies.ensure_store()
        target = os.path.join(self.tmp, "target")
        with open(target, "wb") as f:
            f.write(b"untouched")
        os.symlink(target, jobbodies.body_path(digest))
        with self.assertRaises(jobbodies.BodyStoreError):
            jobbodies.write_body(raw)
        with self.assertRaises(jobbodies.BodyStoreError):
            jobbodies.read_body(digest)
        with open(target, "rb") as f:
            self.assertEqual(b"untouched", f.read())

    def test_a_loose_body_file_is_refused_on_read(self):
        digest = jobbodies.write_body(self.body())
        os.chmod(jobbodies.body_path(digest), 0o644)
        with self.assertRaises(jobbodies.BodyStoreError):
            jobbodies.read_body(digest)


class AssigneeOfALiveJobOnly(StoreCase):
    """R1: the route's authorization question, answered from the conductor's own bus."""

    def test_the_assignee_of_a_live_job_may_read(self):
        digest, _raw = self.dispatched("20261127-120000-aaaaaa")
        self.assertTrue(jobbodies.assignee_may_read(digest, FP_A))

    def test_another_authenticated_peer_may_not(self):
        digest, _raw = self.dispatched("20261127-120000-aaaaaa")
        self.assertFalse(jobbodies.assignee_may_read(digest, FP_B))
        self.assertFalse(jobbodies.assignee_may_read(digest, ""))

    def test_the_assignee_of_a_finished_job_may_not(self):
        digest, _raw = self.dispatched("20261127-120000-aaaaaa")
        for state in ("job-done", "job-failed", "job-refused", "job-cancelled"):
            self.assertTrue(bus.append(terminal_line("20261127-120000-aaaaaa", state)))
            self.assertFalse(jobbodies.assignee_may_read(digest, FP_A), state)

    def test_a_job_that_never_reached_the_bus_is_absent(self):
        """A crash between the ref and the append leaves a ref with no job: refused."""
        raw = self.body()
        digest = jobbodies.write_body(raw)
        jobbodies.write_ref(digest, "20261127-120000-aaaaaa", FP_A, bus.size())
        self.assertFalse(jobbodies.assignee_may_read(digest, FP_A))

    def test_a_ref_file_alone_does_not_grant_the_bus_decides_the_assignee(self):
        """A ref naming FP_B beside a job-queued line naming FP_A grants nobody but FP_A."""
        raw = self.body()
        digest = jobbodies.write_body(raw)
        jobbodies.write_ref(digest, "20261127-120000-aaaaaa", FP_B, bus.size())
        self.assertTrue(bus.append(queued_line("20261127-120000-aaaaaa", digest, FP_A)))
        self.assertFalse(jobbodies.assignee_may_read(digest, FP_B))

    def test_one_body_shared_by_two_jobs_follows_each_job(self):
        raw = self.body()
        self.dispatched("20261127-120000-aaaaaa", FP_A, raw)
        digest, _ = self.dispatched("20261127-120001-bbbbbb", FP_B, raw)
        self.assertTrue(jobbodies.assignee_may_read(digest, FP_A))
        self.assertTrue(jobbodies.assignee_may_read(digest, FP_B))
        bus.append(terminal_line("20261127-120000-aaaaaa"))
        self.assertFalse(jobbodies.assignee_may_read(digest, FP_A))
        self.assertTrue(jobbodies.assignee_may_read(digest, FP_B))

    def test_an_unknown_digest_is_refused_without_error(self):
        self.assertFalse(jobbodies.assignee_may_read("e" * 64, FP_A))
        self.assertFalse(jobbodies.assignee_may_read("../x", FP_A))


class Pruning(StoreCase):
    """Design §7 + N4: terminal event plus 7 days, never under a live job."""

    DAY = 86400

    def age(self, digest, days):
        then = time.time() - days * self.DAY
        os.utime(jobbodies.body_path(digest), (then, then))
        for name in os.listdir(jobbodies.bodies_dir()):
            if name.startswith(digest + ".") and name.endswith(".ref"):
                os.utime(os.path.join(jobbodies.bodies_dir(), name), (then, then))

    def test_a_body_whose_job_ended_over_7_days_ago_is_pruned_with_its_refs(self):
        digest, _raw = self.dispatched("20261127-120000-aaaaaa")
        bus.append(terminal_line("20261127-120000-aaaaaa", ts=time.time() - 8 * self.DAY))
        self.age(digest, 9)
        self.assertEqual([digest], jobbodies.prune())
        self.assertEqual([], os.listdir(jobbodies.bodies_dir()))

    def test_a_body_whose_job_ended_recently_is_kept(self):
        digest, _raw = self.dispatched("20261127-120000-aaaaaa")
        bus.append(terminal_line("20261127-120000-aaaaaa", ts=time.time() - 2 * self.DAY))
        self.age(digest, 9)
        self.assertEqual([], jobbodies.prune())
        self.assertTrue(os.path.exists(jobbodies.body_path(digest)))

    def test_a_body_under_a_live_job_is_never_pruned_however_old(self):
        digest, _raw = self.dispatched("20261127-120000-aaaaaa")
        self.age(digest, 90)
        self.assertEqual([], jobbodies.prune())
        self.assertTrue(os.path.exists(jobbodies.body_path(digest)))

    def test_a_shared_body_is_kept_while_any_of_its_jobs_is_live(self):
        raw = self.body()
        self.dispatched("20261127-120000-aaaaaa", FP_A, raw)
        digest, _ = self.dispatched("20261127-120001-bbbbbb", FP_B, raw)
        bus.append(terminal_line("20261127-120000-aaaaaa", ts=time.time() - 30 * self.DAY))
        self.age(digest, 40)
        self.assertEqual([], jobbodies.prune())

    def test_an_old_orphan_body_with_no_job_is_pruned_a_new_one_kept(self):
        old = jobbodies.write_body(self.body(3000))
        new = jobbodies.write_body(self.body(3001))
        self.age(old, 8)
        self.assertEqual([old], jobbodies.prune())
        self.assertTrue(os.path.exists(jobbodies.body_path(new)))

    def test_a_missing_store_prunes_nothing_and_creates_nothing(self):
        self.assertEqual([], jobbodies.prune())
        self.assertFalse(os.path.exists(jobbodies.bodies_dir()))

    @unittest.skipUnless(POSIX, "symlinks")
    def test_pruning_refuses_a_symlinked_store(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(elsewhere, 0o700)
        planted = os.path.join(elsewhere, "f" * 64 + ".json")
        with open(planted, "w") as f:
            f.write("[]")
        old = time.time() - 30 * self.DAY
        os.utime(planted, (old, old))
        os.symlink(elsewhere, jobbodies.bodies_dir())
        self.assertEqual([], jobbodies.prune())
        self.assertTrue(os.path.exists(planted))

    @unittest.skipUnless(POSIX, "symlinks")
    def test_pruning_never_follows_a_symlinked_body(self):
        jobbodies.ensure_store()
        target = os.path.join(self.tmp, "keep-me")
        with open(target, "w") as f:
            f.write("x")
        link = os.path.join(jobbodies.bodies_dir(), "d" * 64 + ".json")
        os.symlink(target, link)
        self.assertEqual([], jobbodies.prune(now=time.time() + 365 * self.DAY))
        self.assertTrue(os.path.exists(target))


class RefFiles(StoreCase):

    def test_refs_are_listed_per_digest_and_validated(self):
        raw = self.body()
        digest = jobbodies.write_body(raw)
        jobbodies.write_ref(digest, "20261127-120000-aaaaaa", FP_A, 17)
        refs = jobbodies.refs_for(digest)
        self.assertEqual([{"sha256": digest, "job_id": "20261127-120000-aaaaaa",
                           "assignee": FP_A, "offset": 17}], refs)
        with open(os.path.join(jobbodies.bodies_dir(), digest + ".junk.ref"), "w") as f:
            f.write(json.dumps({"sha256": digest}))
        self.assertEqual(1, len(jobbodies.refs_for(digest)))

    def test_an_unsafe_job_id_is_refused(self):
        digest = jobbodies.write_body(self.body())
        with self.assertRaises(ValueError):
            jobbodies.write_ref(digest, "../../x", FP_A, 0)


if __name__ == "__main__":
    unittest.main()
