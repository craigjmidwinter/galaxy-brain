"""Evict safety checks: may this working copy be deleted without losing work?

The threat is deleting work that exists nowhere else. The enforcement point is this
module, on the node that holds the copy, and it has no force path: anything it cannot
prove safe, including anything it could not find out, is a problem and nothing is removed.

A commit is kept elsewhere only if an origin tracking ref contains it. That is the proof
for a detached HEAD and for a local branch without an origin upstream; a branch with an
origin upstream must be contained in that upstream.

The copy's own .git/config and refs are not trusted: whoever works in the copy can write
them. Before origin is asked, its configured URL must be a single remote one (no local path,
no `file://`), and the repository's configuration must not rewrite URLs or replace the
transport; otherwise the only code is `origin-untrusted`. The URL's form says nothing about which
repository it is, so a caller that knows where the copy was opened from passes it as
`expected_remote`, and any other URL is `origin-untrusted` too. The fetch names its own refspec,
and a symbolic ref under refs/remotes/origin/ proves nothing. The environment the runner
runs in (including global, system and GIT_CONFIG_* configuration) is trusted.

Standard library only, and no import from the rest of this package, so that a root-owned
copy of this file can be loaded by path. Every path is an argument.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess

#: The closed set of problem codes. `check` returns them in this order.
CHECKS = ("not-a-worktree", "dirty", "untracked", "stash", "unpushed", "no-upstream",
          "detached-unreachable", "session-live", "git-failed",
          "ignored-present", "submodule", "linked-worktrees", "origin-untrusted")

#: Ignored entries that can be rebuilt, matched against the first path segment only.
IGNORED_OK = ("node_modules/", "__pycache__/", ".venv/", "venv/", "build/", "dist/",
              ".pytest_cache/", ".mypy_cache/")

#: Inherited variables that would point git at a repository other than the one at `cwd`.
_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
              "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE")

# Only this remote is fetched, so only its tracking refs say anything about the present.
_ORIGIN_REFS = "refs/remotes/origin/"
_REFSPEC = "+refs/heads/*:" + _ORIGIN_REFS + "*"

# The project remote rule. The copies in projectfile, rehydrate and projectops must agree.
_REMOTE_RE = re.compile(r'''git@[A-Za-z0-9.-]+:[A-Za-z0-9._/-]+|(?:ssh|https)://[!"$->@-~]+''')

#: Settings that change where, or through what, origin is reached. Refused when they come
#: from the repository itself.
_REDIRECTING_KEYS = (r"^(url\.|core\.(sshcommand|gitproxy)$|remote\.origin\.(vcs|uploadpack|proxy)$"
                     r"|http\..*(proxy|sslverify|sslcainfo|sslcapath|curloptresolve)$)")
_TRUSTED_SCOPES = ("system", "global", "command")

#: Keep the copy's hooks, monitor, replace refs and grafts from changing what git reports.
_PINNED = ("-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false",
           "-c", "core.commitGraph=false")


def _safe_args(cwd):
    """Windows only: git refuses a repository owned by another principal. Trust exactly this
    path, for this one call; no config file is edited."""
    if os.name != "nt" or not cwd:
        return []
    return ["-c", "safe.directory=" + os.path.realpath(cwd).replace("\\", "/")]


def _same_path(path):
    """A path in the form two paths are compared in (case and separators fold on Windows)."""
    return os.path.normcase(os.path.realpath(path))


def _git(args, cwd, timeout_s=60):
    """Run git and return (rc, stdout, stderr). A git that cannot run is rc 127, not a raise."""
    # The runner's environment is trusted (GIT_CONFIG_COUNT/KEY/VALUE pass through); the
    # copy's .git/config is not.
    env = dict(os.environ)
    for name in _REDIRECTS:
        env.pop(name, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_GRAFT_FILE"] = os.devnull
    try:
        done = subprocess.run(["git"] + _safe_args(cwd) + list(_PINNED) + list(args), cwd=cwd, env=env,
                              timeout=timeout_s,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True,
                              errors="surrogateescape")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return 127, "", str(exc)
    return done.returncode, done.stdout, done.stderr


def _is_worktree_root(path):
    """True only for the top directory of a work tree: a subdirectory is not a copy."""
    rc, out, _ = _git(["rev-parse", "--is-inside-work-tree"], path)
    if rc != 0 or out.strip() != "true":
        return False
    rc, out, _ = _git(["rev-parse", "--show-toplevel"], path)
    return rc == 0 and _same_path(out.rstrip("\n")) == _same_path(path)


def _git_dirs(path):
    """(git dir, common git dir) as real paths, or None if git could not say."""
    found = []
    for flag in ("--git-dir", "--git-common-dir"):
        rc, out, _ = _git(["rev-parse", flag], path)
        if rc != 0:
            return None
        found.append(_same_path(os.path.join(path, out.rstrip("\n"))))
    return found[0], found[1]


def _origin_problem(path, expected_remote=None):
    """The code that says origin cannot be asked about this copy, or None."""
    rc, out, _ = _git(["config", "-z", "--get-all", "remote.origin.url"], path)
    if rc not in (0, 1):
        return "git-failed"
    urls = out.split("\0")[:-1]
    if len(urls) != 1 or not _REMOTE_RE.fullmatch(urls[0]):
        return "origin-untrusted"
    if expected_remote is not None and urls[0] != expected_remote:
        return "origin-untrusted"
    # Not `--local`: that would miss included files and the per-worktree config.
    rc, out, _ = _git(["config", "-z", "--show-scope", "--includes", "--name-only",
                       "--get-regexp", _REDIRECTING_KEYS], path)
    if rc not in (0, 1):
        return "git-failed"
    if any(scope not in _TRUSTED_SCOPES for scope in out.split("\0")[:-1:2]):
        return "origin-untrusted"
    return None


def _origin_contains(path, commit):
    """True if some origin tracking ref contains `commit`; None if git could not say."""
    rc, out, _ = _git(["for-each-ref", "--contains=" + commit,
                       "--format=%(refname)%09%(symref)", _ORIGIN_REFS], path)
    if rc != 0:
        return None
    # A fetch does not prune a symbolic ref, so it may point at a local branch.
    return any(line.endswith("\t") for line in out.splitlines())


def _check_branches(path, problems):
    """`unpushed`: the tip is not in the branch's origin upstream. `no-upstream`: the branch
    has no origin upstream and no origin ref contains its tip."""
    rc, out, _ = _git(["for-each-ref",
                       "--format=%(refname:short)%09%(upstream)%09%(objectname)",
                       "refs/heads"], path)
    if rc != 0:
        problems.add("git-failed")
        return
    for line in out.splitlines():
        fields = line.split("\t")
        if len(fields) != 3:
            problems.add("git-failed")
            continue
        _, upstream, tip = fields
        # A local branch or an unfetched remote as upstream proves nothing about origin.
        # Nor does a symbolic ref: `symbolic-ref -q` returns 1 only for an ordinary one.
        if (not upstream.startswith(_ORIGIN_REFS)
                or _git(["symbolic-ref", "-q", upstream], path)[0] != 1):
            held = _origin_contains(path, tip)
            if held is None:
                problems.add("git-failed")
            elif not held:
                problems.add("no-upstream")
        elif _git(["merge-base", "--is-ancestor", tip, upstream], path)[0] != 0:
            problems.add("unpushed")


def _check_detached(path, problems):
    rc, _, _ = _git(["symbolic-ref", "-q", "HEAD"], path)
    if rc == 0:
        return
    if rc != 1:
        problems.add("git-failed")
        return
    held = _origin_contains(path, "HEAD")
    if held is None:
        problems.add("git-failed")
    elif not held:
        problems.add("detached-unreachable")


def _check_ignored(path, problems):
    rc, out, _ = _git(["ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                       "--directory"], path)
    if rc != 0:
        problems.add("git-failed")
        return
    for entry in out.split("\0"):
        head, slash, _ = entry.partition("/")
        if entry and head + slash not in IGNORED_OK:
            problems.add("ignored-present")


def _check_submodules(path, problems, fetch):
    rc, out, _ = _git(["submodule", "status", "--recursive"], path)
    if rc != 0:
        problems.add("git-failed")
        return
    if any(line[:1] in ("+", "-", "U") for line in out.splitlines()):
        problems.add("submodule")
    # The paths come from the index: the status lines do not quote a path with spaces.
    rc, out, _ = _git(["ls-files", "-z", "--stage"], path)
    if rc != 0:
        problems.add("git-failed")
        return
    for entry in out.split("\0"):
        if not entry.startswith("160000 "):
            continue
        sub = os.path.join(path, entry.partition("\t")[2])
        # An uninitialised submodule has no .git and was reported by its "-" line.
        # Nested submodules are reached by the recursion.
        if os.path.exists(os.path.join(sub, ".git")) and check(sub, fetch=fetch):
            problems.add("submodule")


def _check_worktrees(path, problems):
    rc, out, _ = _git(["worktree", "list", "--porcelain"], path)
    dirs = _git_dirs(path)
    if rc != 0 or dirs is None:
        problems.add("git-failed")
        return
    count = sum(1 for line in out.splitlines() if line.startswith("worktree "))
    if count > 1 and dirs[0] == dirs[1]:
        problems.add("linked-worktrees")


def check(path, session_live=None, fetch=True, expected_remote=None):
    """Return the problem codes that make the copy at `path` unsafe to delete; [] is safe.

    `fetch=False` skips asking origin and judges by the last fetch. It is for periodic
    observation only; nothing is removed on the strength of it. With `expected_remote`, the one
    configured origin URL must equal it exactly; None checks the URL's form only.
    """
    if not _is_worktree_root(path):
        return ["not-a-worktree"]
    refused = _origin_problem(path, expected_remote)
    if refused:
        return [refused]
    if fetch and _git(["fetch", "--prune", "--no-tags", "origin", _REFSPEC], path,
                      timeout_s=60)[0] != 0:
        return ["git-failed"]

    problems = set()
    for code, args in (
            ("dirty", ["status", "--porcelain=v1", "--untracked-files=no"]),
            ("untracked", ["ls-files", "--others", "--exclude-standard"]),
            ("stash", ["stash", "list"])):
        rc, out, _ = _git(args, path)
        if rc != 0:
            problems.add("git-failed")
        elif out.strip():
            problems.add(code)
    _check_branches(path, problems)
    _check_detached(path, problems)
    _check_ignored(path, problems)
    _check_submodules(path, problems, fetch)
    _check_worktrees(path, problems)
    if session_live is not None:
        try:
            live = session_live()
        except Exception:
            live = True  # not knowing is not the same as nobody being there
        if live:
            problems.add("session-live")
    return [code for code in CHECKS if code in problems]


def _out(args, path):
    rc, out, _ = _git(args, path)
    if rc != 0:
        raise RuntimeError("git %s failed" % args[0])
    return out.rstrip("\n")


def stamp(path):
    """What is needed to bring this copy back: origin, branch, HEAD and every branch tip.

    Raises RuntimeError if git cannot answer.
    """
    rc, branch, _ = _git(["symbolic-ref", "-q", "--short", "HEAD"], path)
    if rc not in (0, 1):
        raise RuntimeError("git symbolic-ref failed")
    listing = _out(["for-each-ref", "--format=%(refname:short)%09%(objectname)",
                    "refs/heads"], path)
    return {
        "remote": _out(["remote", "get-url", "origin"], path),
        "branch": branch.rstrip("\n") if rc == 0 else "",
        "sha": _out(["rev-parse", "HEAD"], path),
        "branches": dict(line.split("\t", 1) for line in listing.splitlines()),
    }


def _size(path):
    total = 0
    for root, dirs, files in os.walk(path):
        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
        for name in files + links:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass  # vanished while being measured; the figure is informational
    return total


def _clear_readonly(func, path, exc_info):
    """`rmtree` onerror: Windows will not delete a read-only file (git's packs and objects
    are). Clear the attribute and retry that one removal once; anything else still raises."""
    if func not in (os.unlink, os.remove, os.rmdir) or os.path.islink(path):
        raise exc_info[1]
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _remove(path):
    dirs = _git_dirs(path)
    if dirs is None:
        raise RuntimeError("git rev-parse failed")
    git_dir, common = dirs
    if git_dir == common:
        # On POSIX a chmod to S_IWRITE would strip a directory's mode, so no handler there.
        shutil.rmtree(path, onerror=_clear_readonly if os.name == "nt" else None)
        return
    # git's own refusals (locked, changed since the check) are left standing.
    rc, _, _ = _git(_safe_args(path) + ["--git-dir", common, "worktree", "remove",
                                         os.path.abspath(path)], os.path.dirname(common))
    if rc != 0:
        raise RuntimeError("git worktree remove failed")


def evict(path, session_live=None, remove=None, expected_remote=None):
    """Delete the copy at `path` if, and only if, `check` finds no problem.

    `remove(path)` does the deleting and signals failure by raising.
    """
    result = {"evicted": False, "problems": [], "stamp": None, "freed_bytes": 0}
    result["problems"] = check(path, session_live=session_live, fetch=True,
                               expected_remote=expected_remote)
    if result["problems"]:
        return result
    try:
        taken = stamp(path)
        size = _size(path)
        (remove or _remove)(path)
    except Exception:
        result["problems"] = ["git-failed"]
        return result
    result.update(evicted=True, stamp=taken, freed_bytes=size)
    return result
