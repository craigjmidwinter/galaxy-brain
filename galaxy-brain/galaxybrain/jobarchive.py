"""Archive finished job records out of the live `jobs/` directory, reversibly.

WHY. Every job leaves records in `jobs/` forever (CONTRACT §2: `.claim`, `.done`, `.child`,
`.log`, and the runner's `.spec`). A runner with a long history pays for that on every scan:
a Windows runner with 4,117 jobs took 8 to 87 s to answer `/api/jobs` (2026-12-01). Paging
fixed the route's cost; this keeps the live directory the size of recent work.

LAYOUT: `<state home>/jobs-archive/`, a SIBLING of `jobs/`, flat, the same file names
(`<job_id>.claim`, `.done`, ...), plus `jobs-archive/manifest.jsonl`. The sibling is the
location an operator already used by hand on a Windows runner (3,252 jobs moved there on
2026-12-01, with his own move list and undo script beside them), so the fallback read finds
those records with no migration. It is also the right place on its merits:

  * it sits next to `jobs/` under the same state home, so in any normal install it is the same
    filesystem and every move is one `os.rename` (atomic per file; never copy-and-delete);
  * it is outside `jobs/`, so no scanner of `jobs/` (`api.job_ids`, `claim.claim_ids`,
    reconciliation) can see archived jobs, whatever names they match;
  * other files there (a hand-written move list, an undo script) are left alone: only names
    that are a job's records are ever moved back (`_group`).

RULES.

  * **Records move, never a delete.** Nothing here unlinks a record. (The WORKTREE directory
    is the one thing removed; see the next rule.)
  * **Only finished jobs.** A job is eligible only if it has a done record (any outcome:
    done, failed, refused, cancelled) older than the cutoff. A claim without a done record is
    running; a job with no claim and no done is not on this runner yet. Neither is touched.
    Worktree DIRECTORIES (`jobs/<id>/`) are never MOVED: one may be a git worktree another
    repository points at. They are REMOVED (`worktree.teardown`: `git worktree remove`, then
    the directory, then `prune`), because nothing else ever does: the runner tears one down
    only when a start fails, so a finished job's checkout stayed on the runner forever.
    The removal is the last step, after the records have moved, and is refused (the
    worktree stays, named with its reason in `worktree_left_reasons`) when
      - `--keep-worktrees` was given;
      - a child may still be running: the `.child` sidecar (or the claim) names a pid whose
        start time still matches, or the sidecar exists and cannot be read (unverifiable
        is not dead);
      - the path is not a plain directory directly under `jobs/` (a symlink or junction,
        or one that resolves outside it): nothing is ever removed through a link;
      - a SESSION may be using it: a session record whose `cwd` is the worktree or below
        it, and whose liveness is true or UNKNOWN (tmux cannot be asked). Unknown is not
        dead, for the same reason an unreadable `.child` is not. The session's cwd is the
        one RECORDED when it started (`sessions.list_sessions`), not where its shell is now;
        a jobs-only install has no sessions module and no session list, so only the other
        refusals apply there;
      - the repo is unknown (no readable `.spec`): git's own record could not be pruned.
    A pid is kept unless it is shown to be gone: a recorded pid with no start time, or one
    whose start time cannot be read while the OS still shows the pid, keeps the worktree.
    On Windows the OS is asked through `proc.pid_state`: only a definitive "no such process" is
    gone, and a timeout or error keeps the worktree.
    A removal that did not finish is reported (`worktree_failed`) and the records stay
    archived.
  * **Atomic per job.** Files move one by one, the done record last; if any move fails, the
    ones already moved are renamed back, in reverse, and the job is reported failed. A
    destination that already exists is never overwritten: the job is skipped.
  * **Reversible for the records, NOT for the worktree.** `unarchive` puts the records back;
    a worktree removed by `archive` is gone (`--keep-worktrees` is the way to keep it).
    One manifest line per job and operation:
    `{"op": "archive"|"unarchive", "job_id", "files": [names], "at": epoch, "ended_at", "outcome"}`.
    `unarchive` reads the archive directory itself, not only the manifest, so files a human
    moved into `archive/` by hand come back too.
  * **Off by default.** It runs when someone types `gb jobs archive`, or once a day when the
    operator started gbd with `--jobs-keep-days N` (`housekeeping`, LN-14).
  * **Unattended means never forced (`safe_worktrees=True`).** The daemon's daily run passes
    it. Then, before a job's records move, its worktree is checked (`worktree.removal_blocker`):
    a worktree that is locked, dirty (any change, untracked or IGNORED file) or that cannot be
    checked keeps the WHOLE job where it is, records and worktree, reported in `held` with
    its code (`locked`, `dirty`, `unchecked`). The removal is a plain `git worktree remove`
    (`worktree.remove_plain`): no `--force`, no deleting the directory, no `prune`, and a
    refusal is reported in `worktree_failed` with code `remove_refused` and never retried.
    The check runs a second time right before the removal (after the records moved); a
    blocker then means no removal at all, reported in `worktree_failed` with code `changed`.
    The operator's `gb jobs archive` keeps the forcing `worktree.teardown`.
"""
from __future__ import annotations

import json
import os

from . import claim, ensure_dir, jobs_dir, state_home
from . import proc
from . import worktree as worktree_mod
from .ids import JOB_ID_RE, now

ARCHIVE_DIRNAME = "jobs-archive"
MANIFEST_NAME = "manifest.jsonl"
DAY_S = 86400

#: The record files CONTRACT §2 (and the runner's `.spec`) give a job. A file with one of these
#: suffixes is a job's for any safe id; a file with any other suffix only when its id is a real
#: job id (`ids.JOB_ID_RE`), so `MOVE-LIST.tsv` or `UNDO-archive.ps1` beside the records is
#: never taken for a job called `MOVE-LIST`.
RECORD_SUFFIXES = ("claim", "done", "child", "spec", "log")

#: The rename the moves go through. A seam: the atomicity tests replace it with one that
#: fails on the Nth call.
_rename = os.rename

#: Seams: the liveness probe and the teardown, so the tests need neither a process nor git.
_start_of = proc.pid_start        # a pid's current start time; "" = gone OR unreadable (POSIX path)
_state_of = proc.pid_state        # (alive|gone|unknown, start): the Windows path


def _is_windows():
    return os.name == "nt"


def _pid_exists(pid):
    """True unless the OS says there is no such process.

    WINDOWS ASKS `proc.pid_state` (fix/runner-orphan-after-spawn, 2026-12-10). This used to
    answer True for every pid on Windows ("it cannot say"), so a dead child never counted as
    gone and `gb jobs archive` kept every finished worktree. `os.kill(pid, 0)` is no answer
    there (it is GenerateConsoleCtrlEvent(CTRL_C_EVENT) on Windows; see
    observed._process_alive). `proc.pid_state` is: kernel32 says definitively when there is no
    such process. Only that DEFINITIVE answer is "gone"; a timeout or error is UNKNOWN, which
    for deletion counts as existing. POSIX is unchanged.
    """
    if _is_windows():
        try:
            return _state_of(pid)[0] != proc.PID_GONE
        except Exception:                                 # noqa: BLE001 - pid_state never raises; a fake might
            return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (OSError, ValueError, OverflowError):
        return True                    # EPERM: exists, not ours. Anything odd: assume yes.
    return True
_teardown = worktree_mod.teardown
#: Seams for the unattended mode: the check and the non-forcing removal.
_blocker = worktree_mod.removal_blocker
_remove_plain = worktree_mod.remove_plain

#: The code a non-forcing removal that git refused is reported with (`worktree_failed`).
REMOVE_REFUSED = "remove_refused"
#: The code for a worktree the second check (run again right before the removal, after the
#: records moved) found locked, dirty or uncheckable: no removal is attempted (`worktree_failed`,
#: the reason names the blocker's own code and detail).
REMOVE_CHANGED = "changed"


def _inside(path, root, mod=os.path):
    """True if `path` is `root` or below it, compared the way `mod` compares paths.

    `mod` is `ntpath` for a Windows runner's `C:\\state\\gb\\jobs\\<id>`: separators and
    case do not matter there, and the test drives it with real Windows-shaped strings.
    """
    path = mod.normcase(mod.normpath(path))
    root = mod.normcase(mod.normpath(root))
    return path == root or path.startswith(root.rstrip("\\/") + mod.sep)


def _list_sessions():
    """The runner's session records; [] on a jobs-only install that has no sessions module."""
    try:
        from . import sessions
    except ImportError:
        return []
    return sessions.list_sessions()


#: Seam, like `_alive`: the tests hand it records instead of starting tmux.
_sessions = _list_sessions


def _session_uses(path):
    """`"session NAME"` when a live-or-unknown session's cwd is `path` or below, else None."""
    root = os.path.realpath(path)
    for rec in _sessions():
        cwd = rec.get("cwd")
        if not isinstance(cwd, str) or not cwd or rec.get("live") is False:
            continue
        if _inside(os.path.realpath(os.path.expanduser(cwd)), root):
            return "session %s is running there" % (rec.get("name") or "?")
    return None


def _may_run(rec):
    """A reason when the process `rec` (a child or claim record) names may still be running.

    FOR DELETION AN UNVERIFIABLE PROCESS IS A LIVE ONE. `proc.alive` answers False for an empty
    recorded start and for a start time it could not read (a Windows PowerShell failure or
    timeout gives ""), which is the right answer for "may I adopt this child" and the wrong one
    for "may I delete its directory". So, on POSIX: a pid with no recorded start time is kept
    while the OS shows it; a pid whose current start time cannot be read is kept while the OS
    still shows the pid; only a pid that is gone, or readable with a DIFFERENT start time
    (recycled), lets the worktree go.

    On Windows the question goes to `proc.pid_state`, three-valued: GONE (kernel32 says no such
    process) lets it go; ALIVE with the recorded start time keeps it, with a different start time
    (a reused pid) lets it go, with no recorded start time keeps it; UNKNOWN (a PowerShell/WMI
    timeout or any error) KEEPS it.
    """
    pid = rec.get("pid")
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    want = proc.normalize_start(rec.get("pid_start"))
    if _is_windows():
        try:
            state, now_start = _state_of(pid)
        except Exception:                                 # noqa: BLE001
            state, now_start = proc.PID_UNKNOWN, ""
        if state == proc.PID_GONE:
            return None
        if state != proc.PID_ALIVE:
            return ("pid %s could not be checked (a timeout or error), so it cannot be shown to be "
                    "gone" % pid)
        if not want:
            return "pid %s is recorded without a start time and that pid is running" % pid
        if proc.normalize_start(now_start) == want:
            return "pid %s is still running" % pid
        return None                                       # a reused pid: a different process
    if not want:
        if _pid_exists(pid):
            return "pid %s is recorded without a start time, so it cannot be shown to be gone" % pid
        return None
    try:
        now_start = proc.normalize_start(_start_of(pid))
    except Exception:
        now_start = ""
    if now_start == want:
        return "pid %s is still running" % pid
    if not now_start and _pid_exists(pid):
        return "pid %s exists but its start time cannot be read, so it cannot be shown to be gone" % pid
    return None


def _child_may_run(job_id, live):
    """A reason string when a child of `job_id` may still be running, else None."""
    path = os.path.join(live, job_id + ".child")
    record = claim._read_json_line(path)
    if os.path.lexists(path) and not record:
        return "the .child record is unreadable, so the child cannot be shown to be gone"
    for what, rec in (("child", record),
                      ("claim", claim._read_json_line(os.path.join(live, job_id + ".claim")))):
        why = _may_run(rec)
        if why:
            return "%s %s" % (what, why)
    return None


def _worktree_plan(job_id, live, keep):
    """`(path, repo, None)` when the job's worktree may be removed, `(path, repo, reason)`
    when it must stay, and `(None, "", None)` when there is none."""
    path = os.path.join(live, job_id)
    if not os.path.lexists(path):
        return None, "", None
    spec = claim._read_json_line(os.path.join(live, job_id + ".spec"))
    repo = spec.get("repo") if isinstance(spec.get("repo"), str) else ""
    if keep:
        return path, repo, "--keep-worktrees"
    if os.path.islink(path) or not os.path.isdir(path) or not _inside(
            os.path.realpath(path), os.path.realpath(live)) or \
            os.path.realpath(path) == os.path.realpath(live):
        return path, repo, "not a plain directory under jobs/ (a link, or outside it)"
    if not repo:
        # Without the repo, `git worktree remove` and `prune` cannot run, and git would keep
        # an administrative record of a directory that is gone. Keep it rather than half-clean.
        return path, repo, "the repo is unknown (no readable .spec), so git's record could not be pruned"
    return path, repo, _child_may_run(job_id, live) or _session_uses(path)


def archive_dir():
    """`<state home>/jobs-archive` — computed, never created (CONTRACT §16.27)."""
    return os.path.join(state_home(), ARCHIVE_DIRNAME)


def manifest_path():
    return os.path.join(archive_dir(), MANIFEST_NAME)


def parse_age(text):
    """`7d`, `12h`, `30m`, `90s` or a bare number of days, to seconds. ValueError otherwise."""
    text = str(text).strip().lower()
    units = {"d": DAY_S, "h": 3600, "m": 60, "s": 1}
    unit = DAY_S
    if text and text[-1] in units:
        unit = units[text[-1]]
        text = text[:-1]
    value = float(text)
    if value < 0:
        raise ValueError("age must not be negative")
    return int(value * unit)


def _group(directory):
    """`{job_id: [file names]}` for every job record FILE in `directory`.

    A name is `<job_id>.<suffix>` split at the last dot; it counts when the suffix is a
    `RECORD_SUFFIXES` one and the id is safe, or the id is a real job id whatever the suffix.
    Dot-first temp files, the manifest, directories and anything else are not a job's files.
    """
    groups = {}
    try:
        names = os.listdir(directory)
    except OSError:
        return groups
    for name in names:
        if name.startswith(".") or name == MANIFEST_NAME or "." not in name:
            continue
        job_id, suffix = name.rsplit(".", 1)
        if not job_id or not claim._SAFE_ID.match(job_id) or ".." in job_id:
            continue
        if suffix not in RECORD_SUFFIXES and not JOB_ID_RE.match(job_id):
            continue
        if not os.path.isfile(os.path.join(directory, name)):
            continue
        groups.setdefault(job_id, []).append(name)
    return groups


def _ordered(job_id, names):
    """Move order: everything else first, the done record LAST, so a reader that lists the
    live directory mid-move still sees a finished job until its last file is gone."""
    done = job_id + ".done"
    return sorted(n for n in names if n != done) + ([done] if done in names else [])


def _move_job(job_id, names, src, dst):
    """Rename `names` from `src` to `dst`, all or none. Returns None or an error string."""
    for name in names:
        if os.path.lexists(os.path.join(dst, name)):
            return "%s already exists in %s" % (name, dst)
    moved = []
    for name in _ordered(job_id, names):
        try:
            _rename(os.path.join(src, name), os.path.join(dst, name))
        except OSError as exc:
            problems = []
            for back in reversed(moved):
                try:
                    os.rename(os.path.join(dst, back), os.path.join(src, back))
                except OSError as exc2:
                    problems.append("%s (%s)" % (back, type(exc2).__name__))
            msg = "moving %s failed (%s); rolled back %d file(s)" % (
                name, type(exc).__name__, len(moved) - len(problems))
            if problems:
                msg += "; COULD NOT ROLL BACK, left in %s: %s" % (dst, ", ".join(problems))
            return msg
        moved.append(name)
    return None


def _append_manifest(line):
    with open(manifest_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(line, sort_keys=True, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _ended_at(job_id, base):
    done = claim._read_json_line(os.path.join(base, job_id + ".done"))
    ended = done.get("ended_at")
    if isinstance(ended, (int, float)) and not isinstance(ended, bool):
        return int(ended), done
    try:
        return int(os.path.getmtime(os.path.join(base, job_id + ".done"))), done
    except OSError:
        return None, done


def archive(older_than_s, dry_run=False, when=None, keep_worktrees=False, safe_worktrees=False):
    """Move every finished job whose done record is older than `older_than_s` into the archive.

    Returns `{"archived": [job_id], "would_archive": [job_id], "skipped": [{job_id, reason}],
    "failed": [{job_id, reason}], "too_recent": int, "unfinished": int,
    "worktree_left": [job_id], "worktree_left_reasons": [{job_id, reason}],
    "worktree_removed": [job_id], "would_remove_worktree": [job_id],
    "worktree_failed": [{job_id, reason}], "archive_dir": str, "dry_run": bool}`.
    `dry_run` reads and reports, and moves, removes and creates nothing. `keep_worktrees`
    archives the records and leaves every worktree (the escape, `--keep-worktrees`).

    `safe_worktrees` is the unattended mode (housekeeping): a job whose worktree would be
    removed is first checked, and one that is `locked`, `dirty` or `unchecked` is not archived
    at all; it is listed in `"held": [{job_id, code, reason}]`. The removal is
    `worktree.remove_plain`, never `teardown`. The check runs again right before it; a blocker
    then is a `worktree_failed` entry with `"code": "changed"` and no removal. A removal git
    refuses is a `worktree_failed` entry with `"code": "remove_refused"`. Either way the
    directory stays; every `worktree_failed` entry in this mode also carries `"path"`.
    """
    when = now() if when is None else when
    cutoff = when - int(older_than_s)
    live = jobs_dir()
    dst = archive_dir()
    report = {"archived": [], "would_archive": [], "skipped": [], "failed": [],
              "too_recent": 0, "unfinished": 0, "worktree_left": [], "worktree_left_reasons": [],
              "worktree_removed": [], "would_remove_worktree": [], "worktree_failed": [],
              "held": [], "archive_dir": dst, "dry_run": bool(dry_run)}
    groups = _group(live)
    for job_id in sorted(groups):
        names = groups[job_id]
        if job_id + ".done" not in names:
            report["unfinished"] += 1
            continue
        ended, done = _ended_at(job_id, live)
        if ended is None or ended > cutoff:
            report["too_recent"] += 1
            continue
        wt, repo, keep_reason = _worktree_plan(job_id, live, keep_worktrees)   # read BEFORE the move: .spec moves
        if safe_worktrees and wt is not None and keep_reason is None:
            code, why = _check(repo, wt)
            if code:
                report["held"].append({"job_id": job_id, "code": code, "reason": why})
                continue
        if wt is not None and keep_reason is not None:
            report["worktree_left"].append(job_id)
            report["worktree_left_reasons"].append({"job_id": job_id, "reason": keep_reason})
        if dry_run:
            report["would_archive"].append(job_id)
            if wt is not None and keep_reason is None:
                report["would_remove_worktree"].append(job_id)
            continue
        ensure_dir(dst)
        error = _move_job(job_id, names, live, dst)
        if error is None:
            try:
                _append_manifest({"op": "archive", "job_id": job_id, "files": sorted(names),
                                  "at": when, "ended_at": ended,
                                  "outcome": done.get("outcome")})
            except OSError as exc:
                # No manifest line, no move: put the job back so the record stays complete.
                back = _move_job(job_id, names, dst, live)
                error = "manifest write failed (%s)%s" % (
                    type(exc).__name__, "" if back is None else "; " + back)
        if error is None:
            report["archived"].append(job_id)
            if wt is not None and keep_reason is None:
                if safe_worktrees:
                    _remove_worktree_plain(job_id, wt, repo, report)
                else:
                    _remove_worktree(job_id, wt, repo, report)
        elif error.endswith("exists in %s" % dst):
            report["skipped"].append({"job_id": job_id, "reason": error})
        else:
            report["failed"].append({"job_id": job_id, "reason": error})
    return report


def _remove_worktree(job_id, path, repo, report):
    try:
        _teardown(repo, path)
    except Exception as exc:                      # teardown is meant not to raise; be sure
        report["worktree_failed"].append({"job_id": job_id, "reason": type(exc).__name__})
        return
    if os.path.lexists(path):
        report["worktree_failed"].append({"job_id": job_id, "reason": "directory still present after teardown"})
    else:
        report["worktree_removed"].append(job_id)


def _check(repo, path):
    """`_blocker(repo, path)`, never raising and always answering with a code in `BLOCK_CODES`."""
    try:
        code, why = _blocker(repo, path)
    except Exception as exc:                      # noqa: BLE001 - the check is meant not to raise
        return worktree_mod.BLOCK_UNCHECKED, "the check raised %s" % type(exc).__name__
    if code and code not in worktree_mod.BLOCK_CODES:
        code = worktree_mod.BLOCK_UNCHECKED
    return code, why


def _remove_worktree_plain(job_id, path, repo, report):
    """The unattended removal: checked once more, then one plain `git worktree remove`.

    A blocker found now (something changed since the first check) means no removal at all
    (`changed`); a refusal by git leaves the directory too (`remove_refused`).
    """
    code, why = _check(repo, path)
    if code:
        report["worktree_failed"].append({"job_id": job_id, "code": REMOVE_CHANGED, "path": path,
                                          "reason": "%s: %s" % (code, why)})
        return
    try:
        ok, why = _remove_plain(repo, path)
    except Exception as exc:                      # noqa: BLE001 - remove_plain is meant not to raise
        ok, why = False, "the removal raised %s" % type(exc).__name__
    if ok and not os.path.lexists(path):
        report["worktree_removed"].append(job_id)
    else:
        report["worktree_failed"].append({"job_id": job_id, "code": REMOVE_REFUSED, "path": path,
                                          "reason": why or "directory still present after git worktree remove"})


def unarchive(job_ids=None, dry_run=False, when=None):
    """Move archived jobs back into `jobs/`. `job_ids=None` means every archived job.

    Read from the archive directory's files, not only the manifest. A job with any file
    already in the live directory is skipped rather than overwritten.
    """
    when = now() if when is None else when
    src = archive_dir()
    live = jobs_dir()
    groups = _group(src)
    report = {"unarchived": [], "would_unarchive": [], "skipped": [], "failed": [],
              "missing": [], "dry_run": bool(dry_run)}
    wanted = sorted(groups) if job_ids is None else list(job_ids)
    for job_id in wanted:
        claim._safe_job_id(job_id)
        names = groups.get(job_id)
        if not names:
            report["missing"].append(job_id)
            continue
        if dry_run:
            report["would_unarchive"].append(job_id)
            continue
        error = _move_job(job_id, names, src, live)
        if error is None:
            try:
                _append_manifest({"op": "unarchive", "job_id": job_id,
                                  "files": sorted(names), "at": when})
            except OSError:
                pass        # the move is the fact; the files are back where every reader looks
            report["unarchived"].append(job_id)
        elif "already exists" in error:
            report["skipped"].append({"job_id": job_id, "reason": error})
        else:
            report["failed"].append({"job_id": job_id, "reason": error})
    return report


def archived_base(job_id):
    """`archive_dir()` if any record of `job_id` is there, else None. Raises ValueError on an
    unsafe id, like every other path helper."""
    job_id = claim._safe_job_id(job_id)
    base = archive_dir()
    for suffix in (".done", ".claim", ".spec", ".child", ".log"):
        if os.path.exists(os.path.join(base, job_id + suffix)):
            return base
    return None
