"""Git worktrees for jobs — standing fabric law, enforced by the runner.

D-14, pre-answering OQ8: **jobs work in worktrees; only the interactive session merges.**
The runner creates the worktree itself and a spec cannot opt out, because the failure this
prevents is already in the ledger (PLAN §4.5): a host-a job and the laptop session
writing the same git and build state, producing divergent artifacts and a day of wrong
explanations. A law that a spec could waive is not a law.

Two smaller decisions carry weight:

* **`create` returns the sha it actually checked out**, so the caller can assert it equals
  the spec's `ref` rather than assume it. D-18's job template binds "the checked-out commit
  == spec ref" into the acceptance chain, and `spec.ref` is required to be a full 40-hex
  commit precisely so that comparison proves something instead of being a tautology about a
  branch name that moved.
* **The worktree path contains the `job_id`** (`claim.worktree_path`), so a `ps` run by an
  outside observer can bind a running process to a posted spec through its cwd — without
  trusting anything the runner says about itself (D-18: "never the runner's own log").

Checkout is `--detach`. A job is ephemeral and merges nothing, so it has no business owning
a branch name; a detached HEAD also makes "which commit is this" a single unambiguous read.
"""
from __future__ import annotations

import os
import shutil
import subprocess

SHA_LEN = 40


class WorktreeError(Exception):
    """A worktree could not be created or inspected. Carries git's own stderr.

    Loud on create, because a job whose worktree half-exists must not run: it would run
    against whatever happens to be on disk, which is the two-pipeline disease D-14 exists to
    prevent. Silent on teardown — see `teardown`.
    """


def _git_env(env=None):
    """A git environment that cannot hang and cannot be surprised by locale.

    `GIT_TERMINAL_PROMPT=0` is the one that matters: a daemon-spawned git that decides to ask
    for credentials on a terminal it does not have waits forever, and a job stuck with no
    output is worse than a job that fails. `LC_ALL=C` keeps porcelain-ish stderr stable for
    the error strings a human will read.
    """
    base = dict(os.environ if env is None else env)
    base["GIT_TERMINAL_PROMPT"] = "0"
    base["LC_ALL"] = "C"
    return base


def _git(args, cwd=None, env=None, timeout_s=300):
    """Run git, return (returncode, stdout, stderr) as text. Never raises on git's exit code.

    Callers decide whether a non-zero exit is fatal, because it is fatal on create and
    expected on teardown.
    """
    try:
        proc = subprocess.run(["git"] + [str(a) for a in args],
                              cwd=cwd, env=_git_env(env),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout_s)
    except OSError as exc:
        return 127, "", "git could not be executed: %s" % (exc,)
    except subprocess.SubprocessError as exc:
        return 124, "", "git did not finish: %s" % (exc,)
    return (proc.returncode,
            proc.stdout.decode("utf-8", "replace").strip(),
            proc.stderr.decode("utf-8", "replace").strip())


def head_sha(path):
    """The commit checked out at `path`, or "" if that is not a git working tree.

    "" rather than an exception: `verify` asks this question about a path that may have been
    torn down or never created, and both are answers.
    """
    code, out, _ = _git(["rev-parse", "HEAD"], cwd=path)
    if code != 0:
        return ""
    return out.strip().lower()


def create(repo, ref, path):
    """Add a detached worktree of `repo` at `path`, checked out at `ref`. Returns the sha.

    The return value is read back with `rev-parse HEAD` inside the new worktree rather than
    echoed from the argument, so the caller's `assert sha == spec.ref` is a measurement of
    the filesystem and not of its own input.

    Refuses a path that already exists and is non-empty. Reusing a populated directory is how
    a second attempt inherits the first attempt's half-finished state — and at-most-one
    attempt (D-10) means a populated job worktree is evidence of something wrong, not a
    resource to recycle.
    """
    if not ref:
        raise WorktreeError("no ref given: D-18 requires a specific commit")
    path = os.path.abspath(path)
    repo = os.path.abspath(repo)
    if os.path.isdir(path) and os.listdir(path):
        raise WorktreeError("worktree path already exists and is not empty: %s" % path)
    if not os.path.isdir(repo):
        raise WorktreeError("repo is not a directory: %s" % repo)
    parent = os.path.dirname(path)
    if parent:
        try:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise WorktreeError("cannot create %s: %s" % (parent, exc))

    # `prune` first: a previous teardown that lost a race leaves stale administrative data
    # under .git/worktrees, and git then refuses to re-add the same path. Pruning is safe —
    # it only forgets worktrees whose directories are already gone.
    _git(["worktree", "prune"], cwd=repo)
    code, _, err = _git(["worktree", "add", "--detach", path, ref], cwd=repo)
    if code != 0:
        raise WorktreeError("git worktree add failed for %s at %s: %s" % (repo, ref, err))
    sha = head_sha(path)
    if not sha:
        raise WorktreeError("worktree at %s has no readable HEAD" % path)
    return sha


def verify(path, want_sha):
    """True if the worktree at `path` has exactly `want_sha` checked out.

    Full-sha equality only. An abbreviation-tolerant compare would let a 7-char prefix in a
    spec pass this check, and D-18's chain is only worth running if this link is exact.
    """
    if not want_sha or len(str(want_sha).strip()) != SHA_LEN:
        return False
    return head_sha(path) == str(want_sha).strip().lower()


def teardown(repo, path):
    """Remove the worktree and its directory. Safe to call twice, safe if never created.

    Idempotent and silent by design: teardown runs on the failure path, from reconciliation,
    and from a human cleaning up at 3am. Raising here would mask the original failure with a
    cleanup error, so every step is attempted and every step tolerates having already
    happened. `prune` at the end drops the administrative record even when `remove` could
    not (a corrupt or already-deleted directory), which is what makes the *next* `create` at
    the same path work.
    """
    if not path:
        return
    path = os.path.abspath(path)
    repo = os.path.abspath(repo) if repo else ""
    if repo and os.path.isdir(repo):
        _git(["worktree", "remove", "--force", path], cwd=repo)
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    if repo and os.path.isdir(repo):
        _git(["worktree", "prune"], cwd=repo)
