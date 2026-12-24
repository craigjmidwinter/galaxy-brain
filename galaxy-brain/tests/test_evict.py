"""Evict safety checks, against real repositories with a local bare remote."""
from __future__ import annotations

import ast
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from galaxybrain import evict, projectops, rehydrate  # noqa: E402

#: An allowed remote URL form; the environment rewrites it to the temp directory.
BASE = "https://example.invalid/"


class _Repos(unittest.TestCase):
    """A bare remote and a clean, pushed clone of it, isolated from the user's git config."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        config = os.path.join(self.tmp, "gitconfig")
        with open(config, "w") as fh:
            fh.write("[user]\n\tname = t\n\temail = t@example.invalid\n"
                     "[init]\n\tdefaultBranch = main\n"
                     "[commit]\n\tgpgsign = false\n"
                     "[protocol \"file\"]\n\tallow = always\n")
        patch = mock.patch.dict(os.environ, {
            "HOME": self.tmp, "XDG_CONFIG_HOME": self.tmp,
            "GIT_CONFIG_GLOBAL": config, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url.%s/.insteadOf" % self.tmp,
            "GIT_CONFIG_VALUE_0": BASE})
        patch.start()
        self.addCleanup(patch.stop)
        self.remote = self.make_remote("remote")
        self.url = BASE + "remote.git"
        self.copy = self.clone(self.url, "copy")

    def git(self, cwd, *args):
        return subprocess.run(["git"] + list(args), cwd=cwd, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True).stdout.strip()

    def write(self, root, name, text="x\n"):
        full = os.path.join(root, name)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(text)
        return full

    def commit(self, root, name, text="x\n"):
        self.write(root, name, text)
        self.git(root, "add", name)
        self.git(root, "commit", "-q", "-m", name)

    def make_remote(self, name):
        bare = os.path.join(self.tmp, name + ".git")
        self.git(self.tmp, "init", "-q", "--bare", bare)
        seed = self.clone(BASE + name + ".git", name + "-seed")
        self.git(seed, "checkout", "-q", "-b", "main")
        self.commit(seed, ".gitignore", ".env\nnode_modules/\n*.log\n")
        self.commit(seed, "a.txt")
        self.git(seed, "push", "-q", "-u", "origin", "main")
        return bare

    def clone(self, remote, name):
        path = os.path.join(self.tmp, name)
        self.git(self.tmp, "clone", "-q", remote, path)
        return path


class CheckTest(_Repos):
    def test_clean_and_pushed(self):
        self.assertEqual(evict.check(self.copy), [])

    def test_not_a_worktree(self):
        for path in (self.tmp, self.remote, os.path.join(self.tmp, "absent"),
                     os.path.join(self.copy, ".git")):
            self.assertEqual(evict.check(path), ["not-a-worktree"], path)

    def test_subdirectory_is_not_a_copy(self):
        os.mkdir(os.path.join(self.copy, "sub"))
        self.assertEqual(evict.check(os.path.join(self.copy, "sub")), ["not-a-worktree"])

    def test_dirty(self):
        self.write(self.copy, "a.txt", "changed\n")
        self.assertEqual(evict.check(self.copy), ["dirty"])

    def test_untracked(self):
        self.write(self.copy, "new.txt")
        self.assertEqual(evict.check(self.copy), ["untracked"])

    def test_stash(self):
        self.write(self.copy, "a.txt", "changed\n")
        self.git(self.copy, "stash", "-q")
        self.assertEqual(evict.check(self.copy), ["stash"])

    def test_unpushed(self):
        self.commit(self.copy, "b.txt")
        self.assertEqual(evict.check(self.copy), ["unpushed"])

    def side_commit(self):
        """Give the branch `side` a commit that origin does not have, then return to main."""
        self.git(self.copy, "checkout", "-q", "side")
        self.commit(self.copy, "side.txt")
        self.git(self.copy, "checkout", "-q", "main")

    def test_no_upstream(self):
        self.git(self.copy, "branch", "side")
        self.side_commit()
        self.assertEqual(evict.check(self.copy), ["no-upstream"])

    def test_local_upstream_is_no_upstream(self):
        self.git(self.copy, "branch", "--track", "side", "main")
        self.side_commit()
        self.assertEqual(evict.check(self.copy), ["no-upstream"])

    def test_no_upstream_with_tip_on_origin_is_fine(self):
        sha = self.git(self.copy, "rev-parse", "origin/main")
        self.git(self.copy, "checkout", "-q", "-b", "work", sha)
        self.assertEqual(self.git(self.copy, "for-each-ref", "--format=%(upstream)",
                                  "refs/heads/work"), "")
        self.assertEqual(evict.check(self.copy), [])
        # An ancestor of the origin tip is contained too.
        self.git(self.copy, "checkout", "-q", "main")
        self.commit(self.copy, "b.txt")
        self.git(self.copy, "push", "-q")
        self.assertEqual(evict.check(self.copy), [])

    def test_no_upstream_with_a_local_commit_is_kept(self):
        self.git(self.copy, "checkout", "-q", "-b", "work", "origin/main", "--no-track")
        self.commit(self.copy, "w.txt")
        self.assertEqual(evict.check(self.copy), ["no-upstream"])
        result = evict.evict(self.copy)
        self.assertEqual((result["evicted"], result["problems"]), (False, ["no-upstream"]))
        self.assertTrue(os.path.isfile(os.path.join(self.copy, "w.txt")))

    def test_no_upstream_after_the_origin_branch_is_deleted(self):
        self.git(self.copy, "checkout", "-q", "-b", "topic")
        self.commit(self.copy, "t.txt")
        self.git(self.copy, "push", "-q", "origin", "topic")
        self.assertEqual(evict.check(self.copy), [])
        self.git(self.remote, "update-ref", "-d", "refs/heads/topic")
        self.assertEqual(evict.check(self.copy, fetch=False), [])
        self.assertEqual(evict.check(self.copy), ["no-upstream"])

    def test_detached_reachable_is_fine(self):
        self.git(self.copy, "checkout", "-q", "--detach")
        self.assertEqual(evict.check(self.copy), [])

    def test_detached_unreachable(self):
        self.git(self.copy, "checkout", "-q", "--detach")
        self.commit(self.copy, "b.txt")
        self.assertEqual(evict.check(self.copy), ["detached-unreachable"])

    def test_session_live(self):
        self.assertEqual(evict.check(self.copy, session_live=lambda: True), ["session-live"])
        self.assertEqual(evict.check(self.copy, session_live=lambda: False), [])

    def test_session_probe_that_raises_counts_as_live(self):
        def probe():
            raise OSError("unknown")
        self.assertEqual(evict.check(self.copy, session_live=probe), ["session-live"])

    def test_remote_branch_deleted_after_last_fetch(self):
        self.git(self.copy, "checkout", "-q", "-b", "topic")
        self.commit(self.copy, "t.txt")
        self.git(self.copy, "push", "-q", "-u", "origin", "topic")
        self.assertEqual(evict.check(self.copy), [])
        self.git(self.remote, "update-ref", "-d", "refs/heads/topic")
        self.assertEqual(evict.check(self.copy, fetch=False), [])
        self.assertEqual(evict.check(self.copy), ["unpushed"])

    def test_unreachable_remote(self):
        os.rename(self.remote, self.remote + ".gone")
        self.assertEqual(evict.check(self.copy), ["git-failed"])
        self.assertEqual(evict.check(self.copy, fetch=False), [])

    def test_ignored_env_is_a_problem(self):
        self.write(self.copy, ".env", "TOKEN=1\n")
        self.assertEqual(evict.check(self.copy), ["ignored-present"])

    def test_ignored_node_modules_is_fine(self):
        self.write(self.copy, "node_modules/pkg/index.js")
        self.assertEqual(evict.check(self.copy), [])

    def test_ignored_ok_is_the_first_segment_and_a_directory(self):
        self.commit(self.copy, "web/index.js")
        self.git(self.copy, "push", "-q")
        self.write(self.copy, "web/node_modules/pkg/index.js")
        self.assertEqual(evict.check(self.copy), ["ignored-present"])

    def test_codes_are_collected_in_order(self):
        self.write(self.copy, "a.txt", "changed\n")
        self.write(self.copy, "new.txt")
        self.write(self.copy, ".env")
        got = evict.check(self.copy, session_live=lambda: True)
        self.assertEqual(got, ["dirty", "untracked", "session-live", "ignored-present"])
        self.assertTrue(set(got) <= set(evict.CHECKS))

    def test_inherited_git_dir_does_not_redirect(self):
        self.write(self.copy, "new.txt")
        other = self.clone(self.url, "other")
        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(other, ".git"),
                                          "GIT_WORK_TREE": other}):
            self.assertEqual(evict.check(self.copy), ["untracked"])


class SubmoduleTest(_Repos):
    def setUp(self):
        super().setUp()
        self.make_remote("lib")
        lib = BASE + "lib.git"
        self.git(self.copy, "submodule", "--quiet", "add", lib, "my lib")
        self.git(self.copy, "commit", "-q", "-m", "submodule")
        self.git(self.copy, "push", "-q")
        self.sub = os.path.join(self.copy, "my lib")

    def test_clean_submodule(self):
        self.assertEqual(evict.check(self.copy), [])

    def test_dirty_submodule(self):
        self.write(self.sub, "a.txt", "changed\n")
        self.assertEqual(evict.check(self.copy), ["dirty", "submodule"])

    def test_problem_only_visible_inside_the_submodule(self):
        self.write(self.sub, ".env")
        self.assertEqual(evict.check(self.copy), ["submodule"])

    def test_uninitialised_submodule(self):
        other = self.clone(self.url, "other")
        self.assertEqual(evict.check(other), ["submodule"])


class WorktreeTest(_Repos):
    def setUp(self):
        super().setUp()
        self.linked = os.path.join(self.tmp, "linked")
        self.git(self.copy, "worktree", "add", "-q", "--detach", self.linked)

    def test_main_copy_with_a_linked_worktree(self):
        self.assertEqual(evict.check(self.copy), ["linked-worktrees"])

    def test_evict_linked_worktree(self):
        self.assertEqual(evict.check(self.linked), [])
        result = evict.evict(self.linked)
        self.assertTrue(result["evicted"], result)
        self.assertFalse(os.path.exists(self.linked))
        self.assertEqual(result["stamp"]["branch"], "")
        self.assertEqual(evict.check(self.copy), [])

    def test_locked_worktree_stays(self):
        self.git(self.copy, "worktree", "lock", self.linked)
        result = evict.evict(self.linked)
        self.assertEqual((result["evicted"], result["problems"]), (False, ["git-failed"]))
        self.assertTrue(os.path.exists(os.path.join(self.linked, "a.txt")))


class EvictTest(_Repos):
    def files(self):
        return sorted(os.path.join(root, name)
                      for root, _, names in os.walk(self.copy) for name in names
                      if os.sep + ".git" not in root)

    def test_unsafe_copy_is_untouched(self):
        self.write(self.copy, "new.txt")
        self.write(self.copy, ".env")
        before = self.files()
        result = evict.evict(self.copy)
        self.assertEqual(result, {"evicted": False, "stamp": None, "freed_bytes": 0,
                                  "problems": ["untracked", "ignored-present"]})
        self.assertEqual(self.files(), before)

    def test_safe_copy_is_removed_and_stamped(self):
        tip = self.git(self.remote, "rev-parse", "refs/heads/main")
        result = evict.evict(self.copy)
        self.assertTrue(result["evicted"], result)
        self.assertEqual(result["problems"], [])
        self.assertFalse(os.path.exists(self.copy))
        self.assertGreater(result["freed_bytes"], 0)
        self.assertEqual(result["stamp"], {"remote": self.remote, "branch": "main",
                                           "sha": tip, "branches": {"main": tip}})

    def test_evict_asks_the_remote(self):
        os.rename(self.remote, self.remote + ".gone")
        self.assertEqual(evict.evict(self.copy)["problems"], ["git-failed"])
        self.assertTrue(os.path.isdir(self.copy))

    def test_failed_removal(self):
        def remove(path):
            raise OSError("busy")
        result = evict.evict(self.copy, remove=remove)
        self.assertEqual(result, {"evicted": False, "stamp": None, "freed_bytes": 0,
                                  "problems": ["git-failed"]})


class WindowsFixTest(_Repos):
    """WN-14, with `os.name` forced to "nt" (or the Windows path rules faked) on any system."""

    def test_read_only_files_are_cleared_and_removed_once(self):
        real_unlink, refused = os.unlink, []

        def unlink(path, *args, **kw):
            # As Windows does: a file with no write bit cannot be deleted.
            st = os.stat(path, dir_fd=kw.get("dir_fd"), follow_symlinks=False)
            if not st.st_mode & stat.S_IWUSR:
                refused.append(path)
                raise PermissionError(13, "read-only", path)
            return real_unlink(path, *args, **kw)

        objects = [os.path.join(r, n) for r, _, names in os.walk(os.path.join(self.copy, ".git", "objects"))
                   for n in names]
        self.assertTrue(objects)
        for name in objects:
            os.chmod(name, stat.S_IREAD)
        with mock.patch.object(os, "unlink", unlink), mock.patch.object(os, "name", "nt"):
            evict._remove(self.copy)
        self.assertTrue(refused)
        self.assertFalse(os.path.exists(self.copy))

    def test_a_retry_that_fails_again_raises(self):
        def unlink(path):
            raise PermissionError(13, "held", path)
        held = self.write(self.tmp, "held")
        with mock.patch.object(os, "unlink", unlink):
            with self.assertRaises(PermissionError):
                evict._clear_readonly(os.unlink, held, (None, OSError("first"), None))

    def test_git_argv_trusts_the_path_on_windows_only(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(evict.subprocess, "run", return_value=done) as run:
            with mock.patch.object(os, "name", "posix"):
                evict._git(["status"], self.copy)
            self.assertEqual(run.call_args[0][0], ["git"] + list(evict._PINNED) + ["status"])
            with mock.patch.object(os, "name", "nt"):
                evict._git(["status"], self.copy)
        # the real path of the copy on this host, with forward slashes (a host-independent expectation:
        # a hand-built "C:\\..." path only resolved as intended on a POSIX host)
        trusted = os.path.realpath(self.copy).replace("\\", "/")
        self.assertEqual(run.call_args[0][0],
                         ["git", "-c", "safe.directory=" + trusted] + list(evict._PINNED) + ["status"])

    def test_top_level_and_git_dirs_compare_case_folded(self):
        answers = {"--is-inside-work-tree": "true\n", "--show-toplevel": self.copy.upper() + "\n",
                   "--git-dir": self.copy.upper() + "/.GIT\n", "--git-common-dir": ".git\n"}
        with mock.patch.object(evict, "_git", lambda args, cwd: (0, answers[args[-1]], "")), \
                mock.patch.object(os.path, "normcase", str.lower):
            self.assertTrue(evict._is_worktree_root(self.copy))
            found = evict._git_dirs(self.copy)
        self.assertEqual(found[0], found[1])


class UntrustedOriginTest(_Repos):
    """Whoever works in the copy can write its config; none of it may make a commit look kept."""

    def setUp(self):
        super().setUp()
        self.git(self.copy, "checkout", "-q", "-b", "side", "--no-track")
        self.commit(self.copy, "only-here.txt")
        self.only = self.git(self.copy, "rev-parse", "HEAD")
        self.git(self.copy, "checkout", "-q", "main")
        self.assertEqual(evict.check(self.copy), ["no-upstream"])

    def assert_kept(self, problems):
        self.assertEqual(evict.check(self.copy), problems)
        result = evict.evict(self.copy)
        self.assertEqual((result["evicted"], result["problems"]), (False, problems))
        self.assertEqual(self.git(self.copy, "cat-file", "-t", self.only), "commit")

    def assert_refused(self):
        self.assert_kept(["origin-untrusted"])
        self.assertEqual(evict.check(self.copy, fetch=False), ["origin-untrusted"])

    def test_origin_is_the_copy_itself(self):
        self.git(self.copy, "remote", "set-url", "origin", self.copy)
        self.assert_refused()

    def test_origin_is_a_local_path_or_file_url(self):
        for url in (self.remote, "file://" + self.remote, "../remote.git"):
            self.git(self.copy, "remote", "set-url", "origin", url)
            self.assert_refused()

    def test_second_url_or_no_url(self):
        self.git(self.copy, "config", "--add", "remote.origin.url", self.copy)
        self.assert_refused()
        self.git(self.copy, "config", "--unset-all", "remote.origin.url")
        self.assert_refused()

    def test_local_url_rewrite(self):
        for kind in ("insteadOf", "pushInsteadOf"):
            key = "url.%s.%s" % (self.copy, kind)
            self.git(self.copy, "config", key, self.url)
            self.assert_refused()
            self.git(self.copy, "config", "--unset", key)

    def test_url_rewrite_in_an_included_file(self):
        extra = self.write(self.tmp, "extra", "[url \"%s\"]\n\tinsteadOf = %s\n"
                           % (self.copy, self.url))
        self.git(self.copy, "config", "include.path", extra)
        self.assert_refused()

    def test_local_transport_override(self):
        for key in ("core.sshCommand", "core.gitProxy", "remote.origin.vcs",
                    "remote.origin.uploadpack", "http.proxy",
                    "http.https://example.invalid/.sslVerify"):
            self.git(self.copy, "config", key, "false")
            self.assert_refused()
            self.git(self.copy, "config", "--unset", key)

    def test_narrowed_refspec_and_forged_ref(self):
        self.git(self.copy, "config", "remote.origin.fetch",
                 "+refs/heads/main:refs/remotes/origin/main")
        self.git(self.copy, "update-ref", "refs/remotes/origin/x", self.only)
        self.assertEqual(evict.check(self.copy, fetch=False), [])
        self.assert_kept(["no-upstream"])

    def test_symbolic_origin_ref_to_a_local_branch(self):
        self.git(self.copy, "symbolic-ref", "refs/remotes/origin/x", "refs/heads/side")
        self.assert_kept(["no-upstream"])
        self.git(self.copy, "config", "branch.side.remote", "origin")
        self.git(self.copy, "config", "branch.side.merge", "refs/heads/x")
        self.assert_kept(["no-upstream"])

    def test_replace_ref(self):
        tip = self.git(self.copy, "rev-parse", "origin/main")
        self.git(self.copy, "replace", "--graft", tip, self.only)
        self.assert_kept(["no-upstream"])

    def test_hook_cannot_forge_a_ref_during_the_fetch(self):
        hook = self.write(self.copy, ".git/hooks/reference-transaction",
                          "#!/bin/sh\n: > hook-ran\n")
        os.chmod(hook, 0o755)
        self.git(self.remote, "update-ref", "refs/heads/new", "refs/heads/main")
        self.assert_kept(["no-upstream"])
        self.assertFalse(os.path.exists(os.path.join(self.copy, "hook-ran")))


class ExpectedRemoteTest(_Repos):
    def test_the_expected_origin_is_fine(self):
        self.assertEqual(evict.check(self.copy, expected_remote=self.url), [])
        self.assertTrue(evict.evict(self.copy, expected_remote=self.url)["evicted"])

    def test_any_other_origin_is_refused_and_kept(self):
        # Each of these has an accepted form: only the expected remote tells them apart.
        for url in ("ssh://localhost" + self.copy, "git@localhost:copy", BASE + "other.git", self.url + "/"):
            self.git(self.copy, "remote", "set-url", "origin", url)
            for fetch in (True, False):
                self.assertEqual(evict.check(self.copy, fetch=fetch, expected_remote=self.url),
                                 ["origin-untrusted"], url)
            result = evict.evict(self.copy, expected_remote=self.url)
            self.assertEqual((result["evicted"], result["problems"]), (False, ["origin-untrusted"]))
            self.assertTrue(os.path.isfile(os.path.join(self.copy, "a.txt")))

    def test_an_empty_expectation_refuses(self):
        self.assertEqual(evict.check(self.copy, expected_remote=""), ["origin-untrusted"])

    def test_the_remote_rule_is_the_same_as_the_other_copies(self):
        self.assertEqual(evict._REMOTE_RE.pattern, projectops.REMOTE_RE.pattern)
        self.assertEqual(evict._REMOTE_RE.pattern, rehydrate._REMOTE_RE.pattern)


class SourceTest(unittest.TestCase):
    def source(self):
        with open(evict.__file__) as fh:
            return fh.read()

    def test_no_force_arguments(self):
        source = self.source()
        for flag in ("--force", "-f", "-D"):
            for quote in ("\"", "'"):
                self.assertNotIn(quote + flag + quote, source)

    def test_standard_library_only(self):
        names = []
        for node in ast.walk(ast.parse(self.source())):
            if isinstance(node, ast.Import):
                names += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                names.append(node.module)
        self.assertEqual(sorted(names), ["__future__", "os", "re", "shutil", "stat", "subprocess"])


if __name__ == "__main__":
    unittest.main()
