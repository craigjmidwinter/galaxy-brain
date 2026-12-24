"""worktree.py — D-14's standing law, against a disposable repo created for the test.

The repo lives inside the `mkdtemp()` and is thrown away with it (CONTRACT §0 rule 2, and
PLAN T6.2's "disposable git repository created for the test — local, no creds").

Two environment details are not optional and are worth naming, because a test that fails on
one machine and passes on another teaches nobody anything:

* `GIT_AUTHOR_*`/`GIT_COMMITTER_*` plus `HOME` inside the tmpdir, so the commit works on a
  machine with no configured git identity and never reads the operator's global config;
* `-c commit.gpgsign=false`, because commit signing is enabled globally here with a hardware
  key that is usually not plugged in — an unguarded `git commit` in a test would just fail.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from galaxybrain import evict, claim, worktree

HAVE_GIT = shutil.which("git") is not None

JOB_ID = "20260817-133000-c0ffee"


@unittest.skipUnless(HAVE_GIT, "git is not installed")
class WorktreeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-worktree-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # BOTH spellings saved and restored. setUp sets both because `GB_*` wins; a tearDown
        # that restored only the legacy one left `GB_STATE` pointing at the directory it had
        # just deleted, for every later test in the process.
        self._saved = os.environ.get("FABRIC_STATE")
        self._saved_gb = os.environ.get("GB_STATE")
        self.addCleanup(self._restore)
        os.environ["GB_STATE"] = os.path.join(self.tmp, "state")
        os.environ["FABRIC_STATE"] = os.path.join(self.tmp, "state")

        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.env = dict(os.environ)
        self.env.update({
            "HOME": self.home,              # never read the operator's global git config
            "XDG_CONFIG_HOME": os.path.join(self.home, ".config"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Fabric Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Fabric Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "LC_ALL": "C",
        })
        self.git("init", "-q")
        self.first = self.commit("one.txt", "first\n", "first commit")
        self.second = self.commit("two.txt", "second\n", "second commit")
        self.assertNotEqual(self.first, self.second)

    def _restore(self):
        for key, value in (("FABRIC_STATE", self._saved), ("GB_STATE", self._saved_gb)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def git(self, *args):
        proc = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
             "-c", "user.name=Fabric Test", "-c", "user.email=test@example.invalid",
             "-c", "init.defaultBranch=main", "-C", self.repo] + list(args),
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(proc.returncode, 0,
                         "git %s failed: %s" % (" ".join(args),
                                                proc.stderr.decode("utf-8", "replace")))
        return proc.stdout.decode("utf-8", "replace").strip()

    def commit(self, name, body, message):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as f:
            f.write(body)
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


class TestCreate(WorktreeTestCase):
    def test_checkout_sha_equals_the_requested_ref(self):
        path = claim.worktree_path(JOB_ID)
        sha = worktree.create(self.repo, self.second, path)
        self.assertEqual(sha, self.second)
        self.assertTrue(os.path.isfile(os.path.join(path, "two.txt")))

    def test_an_older_commit_is_checked_out_exactly(self):
        # Not the tip: this is what makes "checked-out commit == spec ref" a measurement
        # rather than a tautology (D-18, and why spec.ref must be a 40-hex sha).
        path = claim.worktree_path(JOB_ID)
        sha = worktree.create(self.repo, self.first, path)
        self.assertEqual(sha, self.first)
        self.assertTrue(os.path.isfile(os.path.join(path, "one.txt")))
        self.assertFalse(os.path.exists(os.path.join(path, "two.txt")))

    def test_the_worktree_path_contains_the_job_id(self):
        path = claim.worktree_path(JOB_ID)
        self.assertIn(JOB_ID, path)
        worktree.create(self.repo, self.second, path)
        # D-18: an outside `ps` binds a process to a posted spec through this cwd.
        self.assertIn(JOB_ID, os.path.realpath(path))

    def test_head_is_detached_so_the_job_owns_no_branch(self):
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        proc = subprocess.run(["git", "-C", path, "symbolic-ref", "-q", "HEAD"],
                              env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE)
        self.assertNotEqual(proc.returncode, 0, "a job worktree must be detached (D-14)")

    def test_nested_parent_directories_are_created(self):
        path = os.path.join(self.tmp, "state", "jobs", "deep", JOB_ID)
        self.assertEqual(worktree.create(self.repo, self.second, path), self.second)

    def test_a_bad_ref_raises(self):
        path = claim.worktree_path(JOB_ID)
        self.assertRaises(worktree.WorktreeError, worktree.create,
                          self.repo, "0" * 40, path)

    def test_an_empty_ref_raises(self):
        self.assertRaises(worktree.WorktreeError, worktree.create,
                          self.repo, "", claim.worktree_path(JOB_ID))

    def test_a_missing_repo_raises(self):
        self.assertRaises(worktree.WorktreeError, worktree.create,
                          os.path.join(self.tmp, "nope"), self.second,
                          claim.worktree_path(JOB_ID))

    def test_an_existing_non_empty_path_is_refused(self):
        path = claim.worktree_path(JOB_ID)
        os.makedirs(path)
        with open(os.path.join(path, "leftover"), "w", encoding="utf-8") as f:
            f.write("from a previous attempt\n")
        self.assertRaises(worktree.WorktreeError, worktree.create,
                          self.repo, self.second, path)

    def test_an_existing_empty_path_is_fine(self):
        path = claim.worktree_path(JOB_ID)
        os.makedirs(path)
        self.assertEqual(worktree.create(self.repo, self.second, path), self.second)

    def test_the_same_path_can_be_recreated_after_teardown(self):
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        worktree.teardown(self.repo, path)
        self.assertEqual(worktree.create(self.repo, self.first, path), self.first)

    def test_recreate_after_a_bare_rmtree_still_works(self):
        # The 3am case: somebody deleted the directory without telling git. `create` prunes
        # first, so the stale administrative entry does not block the next job.
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        shutil.rmtree(path)
        self.assertEqual(worktree.create(self.repo, self.second, path), self.second)


class TestVerify(WorktreeTestCase):
    def test_verify_true_for_the_checked_out_sha(self):
        path = claim.worktree_path(JOB_ID)
        sha = worktree.create(self.repo, self.second, path)
        self.assertTrue(worktree.verify(path, sha))

    def test_verify_false_for_another_commit(self):
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        self.assertFalse(worktree.verify(path, self.first))

    def test_verify_rejects_an_abbreviated_sha(self):
        # An abbreviation-tolerant compare would let a 7-char prefix satisfy D-18's chain.
        path = claim.worktree_path(JOB_ID)
        sha = worktree.create(self.repo, self.second, path)
        self.assertFalse(worktree.verify(path, sha[:12]))

    def test_verify_accepts_uppercase_and_surrounding_whitespace(self):
        path = claim.worktree_path(JOB_ID)
        sha = worktree.create(self.repo, self.second, path)
        self.assertTrue(worktree.verify(path, "  " + sha.upper() + "\n"))

    def test_verify_false_for_a_path_that_is_not_a_worktree(self):
        self.assertFalse(worktree.verify(self.tmp, "0" * 40))
        self.assertFalse(worktree.verify(os.path.join(self.tmp, "missing"), "0" * 40))

    def test_verify_false_for_empty_want(self):
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        self.assertFalse(worktree.verify(path, ""))
        self.assertFalse(worktree.verify(path, None))


class TestTeardown(WorktreeTestCase):
    def test_teardown_removes_the_directory(self):
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        worktree.teardown(self.repo, path)
        self.assertFalse(os.path.exists(path))

    def test_teardown_is_idempotent(self):
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        worktree.teardown(self.repo, path)
        worktree.teardown(self.repo, path)      # must not raise
        self.assertFalse(os.path.exists(path))

    def test_teardown_on_a_path_that_was_never_created(self):
        worktree.teardown(self.repo, claim.worktree_path(JOB_ID))

    def test_teardown_with_a_missing_repo(self):
        worktree.teardown(os.path.join(self.tmp, "nope"),
                          claim.worktree_path(JOB_ID))

    def test_teardown_with_no_path_does_nothing(self):
        worktree.teardown(self.repo, "")
        worktree.teardown(self.repo, None)

    def test_teardown_removes_a_dirty_worktree(self):
        # Jobs leave build output behind; teardown is --force for that reason.
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        with open(os.path.join(path, "two.txt"), "a", encoding="utf-8") as f:
            f.write("uncommitted job output\n")
        with open(os.path.join(path, "untracked"), "w", encoding="utf-8") as f:
            f.write("more\n")
        worktree.teardown(self.repo, path)
        self.assertFalse(os.path.exists(path))

    def test_teardown_leaves_the_source_repo_intact(self):
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        worktree.teardown(self.repo, path)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.second)
        self.assertTrue(os.path.isfile(os.path.join(self.repo, "two.txt")))


class TestHeadSha(WorktreeTestCase):
    def test_head_sha_of_the_repo_itself(self):
        self.assertEqual(worktree.head_sha(self.repo), self.second)

    def test_head_sha_of_a_non_repo_is_empty(self):
        self.assertEqual(worktree.head_sha(os.path.join(self.tmp, "home")), "")

    def test_head_sha_of_a_missing_path_is_empty(self):
        self.assertEqual(worktree.head_sha(os.path.join(self.tmp, "missing")), "")



class TestUnattendedRemoval(WorktreeTestCase):
    """`removal_blocker` and `remove_plain`: the never-forcing pair housekeeping uses (LN-14)."""

    def make(self):
        path = claim.worktree_path(JOB_ID)
        worktree.create(self.repo, self.second, path)
        return path

    def test_a_clean_worktree_has_no_blocker_and_goes(self):
        path = self.make()
        self.assertEqual(("", ""), worktree.removal_blocker(self.repo, path))
        self.assertEqual((True, ""), worktree.remove_plain(self.repo, path))
        self.assertFalse(os.path.exists(path))

    def test_a_directory_git_does_not_list_is_unchecked(self):
        path = claim.worktree_path(JOB_ID)
        os.makedirs(path)
        self.assertEqual("unchecked", worktree.removal_blocker(self.repo, path)[0])

    def test_no_repo_or_no_path_is_unchecked(self):
        path = self.make()
        self.assertEqual("unchecked", worktree.removal_blocker(os.path.join(self.tmp, "nope"), path)[0])
        self.assertEqual("unchecked", worktree.removal_blocker(self.repo, "")[0])
        self.assertEqual("unchecked", worktree.removal_blocker(self.repo, os.path.join(self.tmp, "gone"))[0])

    def test_remove_plain_refuses_a_dirty_worktree_and_leaves_it(self):
        path = self.make()
        with open(os.path.join(path, "untracked"), "w", encoding="utf-8") as f:
            f.write("job output\n")
        self.assertEqual("dirty", worktree.removal_blocker(self.repo, path)[0])
        ok, why = worktree.remove_plain(self.repo, path)
        self.assertFalse(ok)
        self.assertIn("refused", why)
        self.assertTrue(os.path.exists(os.path.join(path, "untracked")))

    def wt_git(self, path, *args):
        proc = subprocess.run(["git", "-C", path] + list(args), env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(0, proc.returncode, proc.stderr.decode("utf-8", "replace"))
        return proc.stdout.decode("utf-8", "replace").strip()

    def edit_hidden(self, flag):
        """A tracked edit `git status` cannot see, because the file carries `flag`."""
        path = self.make()
        self.wt_git(path, "update-index", flag, "one.txt")
        with open(os.path.join(path, "one.txt"), "w", encoding="utf-8") as f:
            f.write("the only copy of this edit\n")
        self.assertEqual("", self.wt_git(path, "status", "--porcelain", "--ignored", "--untracked-files=all"),
                         "the premise: status does not show the edit")
        return path

    def test_an_assume_unchanged_edit_is_dirty_and_survives(self):
        path = self.edit_hidden("--assume-unchanged")
        code, why = worktree.removal_blocker(self.repo, path)
        self.assertEqual("dirty", code)
        self.assertIn("1 tracked file(s)", why)
        with open(os.path.join(path, "one.txt"), encoding="utf-8") as f:
            self.assertEqual("the only copy of this edit\n", f.read())

    def test_a_skip_worktree_edit_is_dirty(self):
        path = self.edit_hidden("--skip-worktree")
        self.assertEqual("dirty", worktree.removal_blocker(self.repo, path)[0])

    def test_a_sparse_checkout_is_dirty(self):
        path = self.make()
        self.wt_git(path, "config", "core.sparseCheckout", "true")
        code, why = worktree.removal_blocker(self.repo, path)
        self.assertEqual("dirty", code)
        self.assertIn("sparse", why)

    def _failing(self, first_word, code):
        real = worktree._git
        self.addCleanup(setattr, worktree, "_git", real)

        def fake(args, *a, **kw):
            if args[len(worktree.PINNED):][:1] == [first_word]:
                return code, "", "fatal: broken"
            return real(args, *a, **kw)
        worktree._git = fake

    def test_an_ls_files_failure_is_unchecked(self):
        path = self.make()
        self._failing("ls-files", 128)
        code, why = worktree.removal_blocker(self.repo, path)
        self.assertEqual("unchecked", code)
        self.assertIn("ls-files", why)

    def test_a_config_failure_is_unchecked(self):
        path = self.make()
        self._failing("config", 128)
        self.assertEqual("unchecked", worktree.removal_blocker(self.repo, path)[0])

    def test_the_pinned_options_are_evicts_and_lead_every_git_call(self):
        self.assertEqual(evict._PINNED, worktree.PINNED)
        path = self.make()
        real = worktree._git
        self.addCleanup(setattr, worktree, "_git", real)
        argvs = []

        def recording(args, *a, **kw):
            argvs.append(list(args))
            return real(args, *a, **kw)
        worktree._git = recording
        self.assertEqual(("", ""), worktree.removal_blocker(self.repo, path))
        self.assertEqual((True, ""), worktree.remove_plain(self.repo, path))
        for argv in argvs:
            self.assertEqual(list(worktree.PINNED), argv[:len(worktree.PINNED)])
        self.assertEqual(["worktree", "rev-parse", "status", "config", "ls-files", "worktree"],
                         [argv[len(worktree.PINNED)] for argv in argvs])

    @unittest.skipIf(os.name == "nt", "the planted programs are shell scripts")
    def test_the_worktrees_own_config_runs_nothing(self):
        path = self.make()
        marker = os.path.join(self.tmp, "ran")
        hooks = os.path.join(self.tmp, "hooks")
        os.makedirs(hooks)
        for script in (os.path.join(self.tmp, "monitor"), os.path.join(hooks, "post-index-change")):
            with open(script, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho ran >> '%s'\n" % marker)
            os.chmod(script, 0o700)
        self.git("config", "extensions.worktreeConfig", "true")
        self.wt_git(path, "config", "--worktree", "core.fsmonitor", os.path.join(self.tmp, "monitor"))
        self.wt_git(path, "config", "--worktree", "core.hooksPath", hooks)

        def stale_index():
            os.utime(os.path.join(path, "one.txt"), (1, 1))     # status must rewrite the index

        stale_index()
        self.wt_git(path, "status", "--porcelain")
        self.assertTrue(os.path.exists(marker), "the premise: unpinned git runs the planted program")
        os.remove(marker)
        stale_index()
        self.assertEqual(("", ""), worktree.removal_blocker(self.repo, path))
        self.assertFalse(os.path.exists(marker))
        self.assertEqual((True, ""), worktree.remove_plain(self.repo, path))
        self.assertFalse(os.path.exists(marker))


if __name__ == "__main__":
    unittest.main()
