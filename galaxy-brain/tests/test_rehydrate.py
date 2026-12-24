"""`galaxybrain.rehydrate`: clone or refresh a working copy, and refuse to disturb one.

The "remote" is a real local bare repo. The remote rule refuses a plain path or `file://`, so
the tests hand `open_copy` an https URL and have git rewrite it to the bare repo with
`url.<base>.insteadOf`, passed through `git_env`. Nothing leaves the machine.
"""
from __future__ import annotations

import ast
import errno
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import rehydrate  # noqa: E402

REMOTE = "https://example.invalid/demo.git"


class Base(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bare = os.path.join(self.tmp, "bare.git")
        self.seed = os.path.join(self.tmp, "seed")
        self.env = {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "url.%s.insteadOf" % self.bare,
            "GIT_CONFIG_VALUE_0": REMOTE,
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }
        self.git(self.tmp, "init", "-q", "--bare", self.bare)
        self.git(self.bare, "symbolic-ref", "HEAD", "refs/heads/main")
        self.git(self.tmp, "init", "-q", self.seed)
        self.git(self.seed, "symbolic-ref", "HEAD", "refs/heads/main")
        self.first = self.commit("a.txt", "one\n")
        self.git(self.seed, "checkout", "-q", "-b", "side")
        self.side = self.commit("side.txt", "side\n")
        self.git(self.seed, "checkout", "-q", "main")
        self.state = os.path.join(self.tmp, "state")
        self.path = rehydrate.work_path("demo", "_main", self.state)

    def git(self, cwd, *args):
        return subprocess.check_output(
            ["git"] + list(args), cwd=cwd, env=dict(os.environ, **self.env),
            stderr=subprocess.PIPE).decode("utf-8").strip()

    def commit(self, name, text):
        with open(os.path.join(self.seed, name), "w") as fh:
            fh.write(text)
        self.git(self.seed, "add", name)
        self.git(self.seed, "commit", "-q", "-m", name)
        branch = self.git(self.seed, "symbolic-ref", "--short", "HEAD")
        self.git(self.seed, "push", "-q", self.bare, branch)
        return self.git(self.seed, "rev-parse", "HEAD")

    def open(self, ref="HEAD", path=None, **kw):
        kw.setdefault("git_env", self.env)
        return rehydrate.open_copy(REMOTE, ref, path or self.path, **kw)

    def refused(self, code, *args, **kw):
        with self.assertRaises(rehydrate.RehydrateError) as caught:
            self.open(*args, **kw)
        self.assertEqual(code, caught.exception.code, str(caught.exception))

    def head(self):
        return self.git(self.path, "rev-parse", "HEAD")

    def current_branch(self):
        return self.git(self.path, "rev-parse", "--abbrev-ref", "HEAD")


class FreshCloneTest(Base):

    def test_at_head(self):
        got = self.open("HEAD")
        self.assertEqual({"sha": self.first, "created": True, "branch": ""}, got)
        self.assertEqual(self.first, self.head())
        self.assertEqual("HEAD", self.current_branch())

    def test_at_a_branch(self):
        got = self.open("side", branch="lane-1")
        self.assertEqual({"sha": self.side, "created": True, "branch": "lane-1"}, got)
        self.assertEqual(self.side, self.head())
        self.assertEqual("lane-1", self.current_branch())

    def test_at_a_sha(self):
        self.commit("b.txt", "two\n")
        self.assertEqual(self.first, self.open(self.first)["sha"])
        self.assertEqual(self.first, self.head())

    def test_no_tags_are_fetched(self):
        self.git(self.seed, "tag", "v1")
        self.git(self.seed, "push", "-q", self.bare, "v1")
        self.open()
        self.assertEqual("", self.git(self.path, "tag"))

    def test_missing_parents_are_created_0700(self):
        self.open()
        parent = os.path.dirname(self.path)
        for directory in (parent, os.path.dirname(parent), self.state):
            if os.name != "nt":
                self.assertEqual(0o700, stat.S_IMODE(os.stat(directory).st_mode), directory)
            else:
                # A mode means nothing there and `rehydrate` sets no ACL: the runner does
                # (test_projectops, test_the_work_root_of_an_opened_copy_is_private).
                self.assertTrue(os.path.isdir(directory), directory)
                inside = os.path.join(os.path.normcase(os.path.realpath(self.state)), "")
                self.assertTrue(os.path.join(os.path.normcase(os.path.realpath(directory)), "")
                                .startswith(inside), directory)

    def test_an_inherited_git_dir_is_ignored(self):
        os.environ["GIT_DIR"] = os.path.join(self.tmp, "elsewhere")
        self.addCleanup(os.environ.pop, "GIT_DIR", None)
        got = rehydrate.open_copy(REMOTE, "HEAD", self.path, git_env=self.env)
        del os.environ["GIT_DIR"]
        self.assertEqual(self.first, got["sha"])


class ReopenTest(Base):

    def test_advances_after_a_new_upstream_commit(self):
        self.open("main", branch="work")
        newer = self.commit("b.txt", "two\n")
        got = self.open("main", branch="work")
        self.assertEqual({"sha": newer, "created": False, "branch": "work"}, got)
        self.assertEqual(newer, self.head())

    def test_head_follows_a_changed_default_branch(self):
        self.open("HEAD")
        self.git(self.bare, "symbolic-ref", "HEAD", "refs/heads/side")
        self.assertEqual(self.side, self.open("HEAD")["sha"])

    def test_a_branch_deleted_upstream_is_bad_ref(self):
        self.open("side")
        self.git(self.bare, "update-ref", "-d", "refs/heads/side")
        self.refused("bad-ref", "side")
        self.assertTrue(os.path.isdir(self.path))

    def _assert_refused_and_untouched(self, name, text):
        self.commit("b.txt", "two\n")
        with open(os.path.join(self.path, name), "w") as fh:
            fh.write(text)
        self.refused("exists-dirty", "main")
        self.assertEqual(self.first, self.head())
        with open(os.path.join(self.path, name)) as fh:
            self.assertEqual(text, fh.read())
        # Refused before the fetch: the new upstream commit has not arrived.
        self.assertEqual(self.first, self.git(self.path, "rev-parse", "origin/main"))

    def test_a_dirty_copy_is_refused_and_untouched(self):
        self.open("main")
        self._assert_refused_and_untouched("a.txt", "local edit\n")

    def test_an_untracked_file_is_refused_and_untouched(self):
        self.open("main")
        self._assert_refused_and_untouched("new.txt", "local only\n")

    def test_another_origin_is_refused(self):
        self.open()
        self.git(self.path, "config", "remote.origin.url", "https://example.invalid/other.git")
        self.refused("exists-dirty")

    def test_a_directory_that_is_not_a_work_tree_is_refused_and_kept(self):
        os.makedirs(self.path)
        self.refused("exists-dirty")
        self.assertTrue(os.path.isdir(self.path))

    def test_a_directory_inside_an_enclosing_repo_is_refused(self):
        inner = os.path.join(self.seed, "inner")
        os.mkdir(inner)
        self.git(self.seed, "config", "remote.origin.url", REMOTE)
        self.refused("exists-dirty", path=inner)

    def test_a_file_at_the_path_is_refused_and_kept(self):
        os.makedirs(os.path.dirname(self.path))
        open(self.path, "w").close()
        self.refused("exists-dirty")
        self.assertTrue(os.path.isfile(self.path))

    def test_an_unreachable_remote_is_fetch_failed(self):
        self.open()
        os.rename(self.bare, self.bare + ".gone")
        self.refused("fetch-failed")
        self.assertEqual(self.first, self.head())


class UnpushedCommitsTest(Base):

    def local_commit(self):
        with open(os.path.join(self.path, "local.txt"), "w") as fh:
            fh.write("only here\n")
        self.git(self.path, "add", "local.txt")
        self.git(self.path, "commit", "-q", "-m", "local")
        return self.head()

    def assert_intact(self, sha, ref):
        self.assertEqual(sha, self.git(self.path, "rev-parse", ref))
        self.assertEqual(sha, self.head())
        with open(os.path.join(self.path, "local.txt")) as fh:
            self.assertEqual("only here\n", fh.read())
        # Refused before the fetch.
        self.assertEqual(self.first, self.git(self.path, "rev-parse", "origin/main"))

    def test_a_branch_with_an_unpushed_commit_is_refused(self):
        self.open("main", branch="work")
        sha = self.local_commit()
        self.commit("b.txt", "two\n")
        self.refused("exists-dirty", "main", branch="work")
        self.assert_intact(sha, "refs/heads/work")

    def test_a_detached_unpushed_commit_is_refused(self):
        self.open("main")
        sha = self.local_commit()
        self.commit("b.txt", "two\n")
        for branch in ("", "work"):
            self.refused("exists-dirty", "main", branch=branch)
            self.assert_intact(sha, "HEAD")
            self.assertEqual("HEAD", self.current_branch())

    def test_an_unpushed_commit_on_another_branch_does_not_block(self):
        self.open("main", branch="work")
        sha = self.local_commit()
        newer = self.commit("b.txt", "two\n")
        self.assertEqual(newer, self.open("main", branch="other")["sha"])
        self.assertEqual(sha, self.git(self.path, "rev-parse", "work"))

    def test_a_pushed_branch_advances(self):
        self.open("main", branch="work")
        self.local_commit()
        self.git(self.path, "push", "-q", "origin", "work")
        newer = self.commit("b.txt", "two\n")
        self.assertEqual(newer, self.open("main", branch="work")["sha"])
        self.assertEqual(newer, self.head())


class FailureLeavesNothingTest(Base):

    def test_bad_ref(self):
        for ref in ("nope", "0" * 40, "main~1", "a..b", "-x", "", "--upload-pack=x"):
            self.refused("bad-ref", ref)
            self.assertFalse(os.path.exists(self.path), ref)

    def test_clone_failed(self):
        os.rename(self.bare, self.bare + ".gone")
        self.refused("clone-failed")
        self.assertFalse(os.path.exists(self.path))

    def test_checkout_failed(self):
        for branch in ("bad..name", "-x", "a b"):
            self.refused("checkout-failed", "main", branch=branch)
            self.assertFalse(os.path.exists(self.path), branch)

    def test_remote_outside_the_rule_is_refused_before_git(self):
        for remote in ("-oProxyCommand=x", "--upload-pack=x", self.bare,
                       "file://" + self.bare, "http://example.invalid/x", "ext::sh -c id",
                       REMOTE + "\n", "", None):
            with self.assertRaises(rehydrate.RehydrateError) as caught:
                rehydrate.open_copy(remote, "HEAD", self.path, git_env=self.env)
            self.assertEqual("clone-failed", caught.exception.code, repr(remote))
        self.assertFalse(os.path.exists(self.state))

    def test_a_remote_with_credentials_is_refused_before_git(self):
        for remote in ("https://s3cret@example.invalid/x.git",
                       "https://user:s3cret@example.invalid/x.git",
                       "ssh://user:s3cret@example.invalid/x.git"):
            with mock.patch.object(rehydrate, "_git", side_effect=AssertionError("tripwire")):
                with self.assertRaises(rehydrate.RehydrateError) as caught:
                    rehydrate.open_copy(remote, "HEAD", self.path, git_env=self.env)
            self.assertEqual("clone-failed", caught.exception.code)
            self.assertNotIn("s3cret", str(caught.exception))
        self.assertFalse(os.path.exists(self.state))

    def test_a_remote_with_query_fragment_or_control_is_refused_before_git(self):
        for remote in ("https://h/x.git?access_token=SECRET", "https://h/x.git#frag",
                    "ssh://h/x.git?t=SECRET", "https://h/x\x1b]0;pwn\x07.git", "https://h\u00e9.example/x.git"):
            with mock.patch.object(rehydrate, "_git", side_effect=AssertionError("tripwire")):
                with self.assertRaises(rehydrate.RehydrateError) as caught:
                    rehydrate.open_copy(remote, "HEAD", self.path, git_env=self.env)
            self.assertEqual("clone-failed", caught.exception.code, repr(remote))
            self.assertNotIn("SECRET", str(caught.exception))
        self.assertFalse(os.path.exists(self.state))


class WindowsFixTest(Base):
    """WN-14, with `os.name` forced to "nt" (or the Windows path rules faked) on any system."""

    def test_every_call_in_the_copy_trusts_it(self):
        real_run, argvs = subprocess.run, []

        def run(argv, **kw):
            argvs.append((argv, kw.get("cwd")))
            return real_run(argv, **kw)

        with mock.patch.object(rehydrate.subprocess, "run", run), mock.patch.object(os, "name", "nt"):
            self.open("main", branch="work")
            self.open("main", branch="work")
        trusted = "safe.directory=" + os.path.realpath(self.path).replace("\\", "/")
        inside = [argv for argv, cwd in argvs if cwd]
        self.assertTrue(inside)
        for argv in inside:
            self.assertEqual(["git", "-c", trusted], argv[:3], argv)

    def test_a_failed_clone_with_read_only_objects_is_removed(self):
        real_unlink = os.unlink

        def unlink(path, *args, **kw):
            st = os.stat(path, dir_fd=kw.get("dir_fd"), follow_symlinks=False)
            if not st.st_mode & stat.S_IWUSR:
                raise PermissionError(13, "read-only", path)
            return real_unlink(path, *args, **kw)

        with mock.patch.object(os, "unlink", unlink), mock.patch.object(os, "name", "nt"):
            self.refused("bad-ref", "nope")
        self.assertFalse(os.path.exists(self.path))

    def test_confinement_compares_case_folded(self):
        real = os.path.realpath

        def realpath(path):
            # The two answers differ only in case, as Windows can give them.
            return real(path).upper() if path.endswith("lane") else real(path)

        with mock.patch.object(os.path, "realpath", realpath), \
                mock.patch.object(os.path, "normcase", str.lower):
            self.assertTrue(rehydrate.work_path("demo", "lane", self.state).endswith("lane"))


class WorkPathTest(unittest.TestCase):

    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, ignore_errors=True)

    def test_layout(self):
        root = os.path.join(self.state, "projects-work")
        self.assertEqual(root, rehydrate.work_root(self.state))
        self.assertEqual(os.path.join(root, "demo", "_main"),
                         rehydrate.work_path("demo", "_main", self.state))
        self.assertEqual(os.path.join(root, "Demo_1", "lane-2"),
                         rehydrate.work_path("Demo_1", "lane-2", self.state))

    def test_refusals(self):
        for bad in ("..", ".", "/", "a/b", "", "-x", "_x", "a\n", "a" * 65, None):
            with self.assertRaises(ValueError):
                rehydrate.work_path(bad, "lane", self.state)
            with self.assertRaises(ValueError):
                rehydrate.work_path("demo", bad, self.state)
        with self.assertRaises(ValueError):
            rehydrate.work_path("_main", "lane", self.state)

    def require_symlinks(self):
        """Skip when this account may not create symlinks; any other failure is a failure."""
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch, ignore_errors=True)
        link = os.path.join(scratch, "probe")
        try:
            os.symlink(self.state, link)
        except OSError as e:
            if getattr(e, "winerror", None) == 1314 or e.errno == errno.EPERM:
                self.skipTest("this account cannot create symlinks")
            raise
        os.remove(link)

    def test_a_symlink_out_of_the_root_is_refused(self):
        self.require_symlinks()
        root = rehydrate.work_root(self.state)
        os.makedirs(root)
        os.symlink(tempfile.gettempdir(), os.path.join(root, "demo"))
        with self.assertRaises(ValueError):
            rehydrate.work_path("demo", "lane", self.state)


class StandaloneTest(unittest.TestCase):

    def test_imports_nothing_from_galaxybrain_and_loads_by_path(self):
        source = rehydrate.__file__
        with open(source) as fh:
            tree = ast.parse(fh.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertEqual(0, node.level)
                self.assertFalse(node.module.startswith("galaxybrain"))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("galaxybrain"))
        spec = importlib.util.spec_from_file_location("rehydrate_by_path", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(os.path.join("s", "projects-work"), module.work_root("s"))


if __name__ == "__main__":
    unittest.main()
