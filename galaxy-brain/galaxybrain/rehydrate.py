"""Rehydrate: put a project's working copy (back) on a node.

A working copy lives at `<state_home>/projects-work/<project>/<name>`. The path is computed
here from two slugs, never taken from a request.

Standard library only, and NOTHING from `galaxybrain`, so a root-owned copy of this file can
be loaded by path. The state home is therefore always an argument.

Reusing an existing copy requires that it is neither `dirty` nor `untracked`. Those two checks
mirror `evict.check`'s codes of the same names; they are kept local so that this module stays
import-free and loadable by path. It is also refused (`exists-dirty`) when the checkout would
leave commits that no `origin` ref holds: those on the local branch about to be reset, or on a
detached HEAD about to be moved.

NOT BUILT: re-running the project's own install hook after a rehydrate is deferred. Nothing
here runs one, and nothing here keeps a cache.

`RehydrateError.detail` may quote git's stderr. It is for the node's own log: never put it on
the bus (only `code` is a closed set).
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess

CODES = ("exists-dirty", "clone-failed", "fetch-failed", "bad-ref", "checkout-failed")

_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_MAIN_NAME = "_main"
#: Copied from projectfile's `remote` rule (PR-01); this module cannot import it.
#: URL remotes are printable ASCII without `?` or `#`: a query or fragment can carry a token.
_REMOTE_RE = re.compile(r'''git@[A-Za-z0-9.-]+:[A-Za-z0-9._/-]+|(?:ssh|https)://[!"$->@-~]+''')
_SHA_RE = re.compile(r"[0-9a-fA-F]{40}")
#: Revision syntax and characters no ref name may hold: `ref` names a ref, not an expression.
_BAD_REF_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{")
#: Inherited from a parent git process (a hook, say), these would point every call below at
#: some other repository than the one at `path`.
_REPO_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
             "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE")


class RehydrateError(Exception):
    """A working copy could not be opened. `code` is one of `CODES`."""

    def __init__(self, code, detail=""):
        Exception.__init__(self, "%s: %s" % (code, detail) if detail else code)
        self.code = code
        self.detail = detail


def work_root(state_home):
    """The directory every working copy on this node lives under."""
    if not state_home:
        raise ValueError("state_home is required")
    return os.path.join(state_home, "projects-work")


def work_path(project, name, state_home):
    """`<work_root>/<project>/<name>`, or ValueError for anything that is not two slugs."""
    if not isinstance(project, str) or not _SLUG_RE.fullmatch(project):
        raise ValueError("bad project slug: %r" % (project,))
    if not isinstance(name, str) or not (name == _MAIN_NAME or _SLUG_RE.fullmatch(name)):
        raise ValueError("bad working-copy name: %r" % (name,))
    root = work_root(state_home)
    path = os.path.join(root, project, name)
    # The slugs cannot climb out; a symlink planted below the root still could.
    if not _same_path(path).startswith(os.path.join(_same_path(root), "")):
        raise ValueError("working-copy path leaves %s: %r" % (root, path))
    return path


def _same_path(path):
    """A path in the form two paths are compared in (case and separators fold on Windows)."""
    return os.path.normcase(os.path.realpath(path))


def _safe_args(cwd):
    """Windows only: git refuses a repository owned by another principal. Trust exactly this
    path, for this one call; no config file is edited. Kept like `evict`'s: no imports."""
    if os.name != "nt" or not cwd:
        return []
    return ["-c", "safe.directory=" + os.path.realpath(cwd).replace("\\", "/")]


def _clear_readonly(func, path, exc_info):
    """`rmtree` onerror for Windows, where git's read-only objects cannot be deleted: clear
    the attribute and retry that one removal once. Errors are ignored, as the caller did."""
    if func not in (os.unlink, os.remove, os.rmdir) or os.path.islink(path):
        return
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _discard(path):
    """Best-effort removal of a clone this module made and could not finish."""
    if os.name == "nt":
        shutil.rmtree(path, onerror=_clear_readonly)
    else:
        shutil.rmtree(path, ignore_errors=True)


def _env(git_env):
    env = dict((k, v) for k, v in os.environ.items() if k not in _REPO_ENV)
    env.update(git_env or {})
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(args, cwd, env, timeout_s):
    """Run git with no shell; return (rc, stdout, stderr). Never raises on failure."""
    try:
        proc = subprocess.run(["git"] + _safe_args(cwd) + args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout_s)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return 127, "", "git did not run to completion: %s" % (type(exc).__name__,)
    return (proc.returncode,
            proc.stdout.decode("utf-8", "replace").strip(),
            proc.stderr.decode("utf-8", "replace").strip())


def _must(code, args, cwd, env, timeout_s):
    rc, out, err = _git(args, cwd, env, timeout_s)
    if rc != 0:
        raise RehydrateError(code, err[-500:])
    return out


def _local_changes(path, env, timeout_s):
    """`dirty` / `untracked`, as `evict.check` defines them. A git failure is not "clean"."""
    env = dict(env, GIT_OPTIONAL_LOCKS="0")
    found = []
    for problem, args in (
            ("dirty", ["status", "--porcelain=v1", "--untracked-files=no"]),
            ("untracked", ["ls-files", "--others", "--exclude-standard"])):
        if _must("exists-dirty", args, path, env, timeout_s):
            found.append(problem)
    return found


def _refuse_unpushed(branch, path, env, timeout_s):
    """Refuse (`exists-dirty`) if the checkout to come would strand commits found only here.

    Runs before the fetch: pruning forgets what a since-deleted remote branch held.
    """
    tips = []
    # A detached HEAD is left behind by any checkout, with or without `branch`.
    rc, _, err = _git(["symbolic-ref", "--quiet", "HEAD"], path, env, timeout_s)
    if rc == 1:
        tips.append("HEAD")
    elif rc != 0:
        raise RehydrateError("exists-dirty", err[-500:])
    if branch:
        name = "refs/heads/" + branch
        rc, _, err = _git(["rev-parse", "--verify", "--quiet", "--end-of-options", name],
                          path, env, timeout_s)
        if rc == 0:
            tips.append(name)
        elif rc != 1:
            raise RehydrateError("exists-dirty", err[-500:])
    for tip in tips:
        # The second --not switches negation off again before the tip.
        if _must("exists-dirty", ["rev-list", "--max-count=1", "--not", "--remotes=origin",
                                  "--not", "--end-of-options", tip, "--"],
                 path, env, timeout_s):
            raise RehydrateError("exists-dirty", "unpushed commits")


def _check_existing(remote, branch, path, env, timeout_s):
    """Refuse (`exists-dirty`) unless `path` is a work tree of `remote` with nothing to lose."""
    if not os.path.isdir(path):
        raise RehydrateError("exists-dirty", "path exists and is not a directory")
    # The top level, not merely inside one: an enclosing repository is not this copy.
    top = _must("exists-dirty", ["rev-parse", "--show-toplevel"], path, env, timeout_s)
    if not top or _same_path(top) != _same_path(path):
        raise RehydrateError("exists-dirty", "path is not the top of a git work tree")
    # The configured URL, not `remote get-url`, which applies insteadOf rewrites.
    rc, origin, _ = _git(["config", "--get", "remote.origin.url"], path, env, timeout_s)
    if rc != 0 or origin != remote:
        raise RehydrateError("exists-dirty", "origin is not the requested remote")
    found = _local_changes(path, env, timeout_s)
    if found:
        raise RehydrateError("exists-dirty", ", ".join(found))
    _refuse_unpushed(branch, path, env, timeout_s)


def _resolve(ref, path, env, timeout_s):
    if ref == "HEAD":
        name = "refs/remotes/origin/HEAD"
    elif _SHA_RE.fullmatch(ref):
        name = ref
    else:
        name = "refs/remotes/origin/" + ref
    return _must("bad-ref", ["rev-parse", "--verify", "--end-of-options",
                             name + "^{commit}"], path, env, timeout_s)


def _checkout(ref, path, branch, env, timeout_s):
    sha = _resolve(ref, path, env, timeout_s)
    if branch:
        _must("checkout-failed", ["check-ref-format", "refs/heads/" + branch],
              path, env, timeout_s)
        args = ["checkout", "-B", branch, sha, "--"]
    else:
        args = ["checkout", "--detach", sha, "--"]
    _must("checkout-failed", args, path, env, timeout_s)
    return sha


def _make_parent(path):
    """Create the missing directories above `path`, each 0700. Existing ones are left alone."""
    missing = []
    parent = os.path.dirname(os.path.abspath(path))
    while not os.path.isdir(parent):
        missing.append(parent)
        parent = os.path.dirname(parent)
    for directory in reversed(missing):
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            continue
        os.chmod(directory, 0o700)


def _has_credentials(remote):
    """True for userinfo in an http(s) URL, or a password in an ssh one.

    Copied in projectfile.py, rehydrate.py and projectops.py; the three copies must agree.
    """
    found = re.search(r"(?i)(https?|ssh)://([^/]*)@", remote)
    return bool(found) and (found.group(1).lower() != "ssh" or ":" in found.group(2))


def open_copy(remote, ref, path, branch="", git_env=None, timeout_s=600):
    """Clone `remote` at `path`, or bring the copy already there up to date if nothing is lost.

    `ref` is `HEAD` (the remote's default branch tip), a 40-hex sha, or a branch name on the
    remote. With `branch` that local branch is (re)set to the commit; without it HEAD is
    detached. `git_env` is merged over `os.environ`. `timeout_s` bounds each git call.

    Returns `{"sha", "created", "branch"}` or raises `RehydrateError`. A directory this call
    created is removed again if the call fails; one that was already there never is.
    """
    if (not isinstance(remote, str) or remote.startswith("-")
            or not _REMOTE_RE.fullmatch(remote) or _has_credentials(remote)):
        raise RehydrateError("clone-failed", "remote is not an accepted git URL")
    if not isinstance(ref, str) or not ref or ref.startswith("-") or _BAD_REF_RE.search(ref):
        raise RehydrateError("bad-ref", "not a ref name or sha")
    if not isinstance(branch, str) or branch.startswith("-"):
        raise RehydrateError("checkout-failed", "not a branch name")
    # git runs with cwd=path, so a relative path would be read twice.
    path = os.path.abspath(path)
    env = _env(git_env)

    try:
        _make_parent(path)
        # mkdir, not an exists() test: only the call that made the directory may remove it.
        os.mkdir(path, 0o700)
        created = True
    except FileExistsError:
        created = False
    except (OSError, ValueError) as exc:
        raise RehydrateError("clone-failed", "cannot create the directory: %s"
                             % (type(exc).__name__,))

    if not created:
        _check_existing(remote, branch, path, env, timeout_s)
        _must("fetch-failed", ["fetch", "--prune", "--", "origin"], path, env, timeout_s)
        if ref == "HEAD":
            # fetch does not follow a change of the remote's default branch.
            _must("fetch-failed", ["remote", "set-head", "--auto", "--", "origin"],
                  path, env, timeout_s)
        sha = _checkout(ref, path, branch, env, timeout_s)
        return {"sha": sha, "created": False, "branch": branch}

    done = False
    try:
        _must("clone-failed", ["clone", "--no-tags", "--", remote, path],
              None, env, timeout_s)
        sha = _checkout(ref, path, branch, env, timeout_s)
        done = True
    finally:
        if not done:
            _discard(path)
    return {"sha": sha, "created": True, "branch": branch}
