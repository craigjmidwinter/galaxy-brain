"""A disk floor for job claims and daily job-archive housekeeping on a runner (LN-14).

Both are off until the operator turns them on:

* `disk-floor` — a file under the state home, bytes. While the state home's volume has less free than
  this, the runner refuses new jobs (`job-refused`, reason `disk-floor`, `retryable`) before anything is
  claimed. It can only refuse work, never remove any.
* `gbd --jobs-keep-days N` — a start flag, an integer N >= 1, absent = off. Once per 24 h the runner
  archives jobs finished more than N days ago (`jobarchive.archive(safe_worktrees=True)`).

WHY A FLAG AND NOT A FILE. Archiving removes worktrees, so the switch that turns it on is kept out of
the places a lane writes as part of its work. The state home is writable by anything running as this
user, a lane agent included, so the switch is not under it and not in any file gb reads: it is the
daemon's argv, which the operator's service unit sets. A change to that unit (which a process running as
the same user could still make) takes effect only when the daemon restarts. A `<state home>/jobs-keep-days`
file (the first version of LN-14) is not read at all: a stale one does nothing.

NEVER FORCED. The daily run is unattended, so it removes a worktree only with a plain `git worktree
remove`: no force flag, no deleting a directory by hand, no prune. A job whose worktree is locked, dirty
(any change, untracked or ignored file) or cannot be checked is skipped whole, records and worktree, and
reported (`held`, codes `locked`, `dirty`, `unchecked`). Dirty includes a tracked file flagged
assume-unchanged or skip-worktree and a sparse checkout, whose edits `git status` does not show. The check
runs again right before the removal; a blocker then leaves the directory (`worktree_failed`, code
`changed`), and so does a removal git still refuses (code `remove_refused`). Each such line names the job
id and the worktree path. See `jobarchive` and `worktree.removal_blocker`.

The time of the last run is kept in `<state home>/jobs-archive-last`, not only in memory, so a daemon that
restarts often still archives at most once per 24 h. That stamp can only delay a run, never start one. The
in-memory copy on the runner covers a state home where that file cannot be written.
"""
from __future__ import annotations

import os
import re
import time

from . import jobarchive, state_home

FLOOR_FILE = "disk-floor"
STAMP_FILE = "jobs-archive-last"
DAY_S = 86400
#: How many held jobs one log line names before it only counts the rest.
MAX_NAMED = 20

_DIGITS = re.compile(r"[0-9]{1,18}\Z")


def _read_int(path):
    """The non-negative integer the file at `path` holds, or None (absent, unreadable, anything else)."""
    try:
        with open(path, encoding="ascii") as f:
            text = f.read(64).strip()
    except (OSError, ValueError):
        return None
    return int(text) if _DIGITS.match(text) else None


def floor_bytes(state=None):
    """The floor in `<state>/disk-floor`, in bytes; 0 (off) when there is none to read."""
    return _read_int(os.path.join(state or state_home(), FLOOR_FILE)) or 0


def claim_refusal(state_home, disk_free):
    """`"disk-floor"` when a floor is set and `disk_free(state_home)` is below it, else `""`.

    Free space that cannot be read (`disk_free` answers None) refuses nothing.
    """
    floor = floor_bytes(state_home)
    if not floor:
        return ""
    free = disk_free(state_home)
    return "disk-floor" if free is not None and free < floor else ""


def keep_days(runner):
    """The runner's `--jobs-keep-days`: an int >= 1, or None (off). Never read from a file."""
    days = getattr(runner, "jobs_keep_days", None)
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        return None
    return days


def tick(runner, now=None):
    """Archive old finished jobs, at most once per 24 h, never forcing a worktree. Never raises out of
    the archive."""
    days = keep_days(runner)
    if not days:
        return
    home = state_home()
    now = time.time() if now is None else now
    stamp = os.path.join(home, STAMP_FILE)
    for last in (getattr(runner, "_housekeeping_last", None), _read_int(stamp)):
        # Distance, not difference: a stamp from a clock that was far ahead must not stop housekeeping.
        if last is not None and abs(now - last) < DAY_S:
            return
    # Stamped BEFORE the run, so an archive that raises is tried again tomorrow and not on every poll.
    runner._housekeeping_last = now
    try:
        with open(stamp, "w", encoding="ascii") as f:
            f.write("%d\n" % int(now))
    except OSError as exc:
        runner.log("could not record the housekeeping run: %s" % type(exc).__name__)
    try:
        report = jobarchive.archive(older_than_s=days * DAY_S, safe_worktrees=True)
        runner.log("housekeeping archived %d job(s) older than %d day(s)" % (len(report.get("archived") or []), days))
        # Reported, one line each, and left alone: the operator decides what happens to them.
        for what, key in (("held, records and worktree left", "held"),
                          ("archived, worktree not removed", "worktree_failed")):
            entries = report.get(key) or []
            if entries:
                runner.log("housekeeping %s: %s" % (what, ", ".join(
                    "%s (%s)%s" % (e.get("job_id"), e.get("code"), " at %s" % e["path"] if e.get("path") else "")
                    for e in entries[:MAX_NAMED])
                    + (" and %d more" % (len(entries) - MAX_NAMED) if len(entries) > MAX_NAMED else "")))
    except Exception as exc:                      # noqa: BLE001 - housekeeping never takes the daemon down
        runner.log("housekeeping archive failed: %s" % type(exc).__name__)
