"""The project registry and the lifecycle fold.

A registration is a pinned copy of the project's `.fabric.yml` under `<state>/projects/<id>/`
on the conductor, with a `record.json` holding its sha256. Everything downstream reads the
pinned copy, never the repo's live file; a changed file takes effect at the next `register`.

A project's lifecycle state is a fold over the `project-state-changed` lines on this bus. A
project with no such line is `active`. Moving from a state that does not place work to one that
does needs a `project-wake` clearance (`clearance.py`); reducing activity needs none.

This is a cooperative interlock: a process running as this user can write both the pinned
copy and the bus.

No free text goes on the bus: `msg` is a fixed template and `by` is reduced to a slug.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time

from . import bus, clearance, ensure_dir, events, federation, proc, projectfile, state_home

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")

BUILTIN = {
    "active": {"places": True, "reaps_idle": False, "evicts": False, "quiet": False},
    "dormant": {"places": False, "reaps_idle": True, "evicts": False, "quiet": True},
    "archived": {"places": False, "reaps_idle": True, "evicts": True, "quiet": True},
}
DEFAULT_STATE_NAME = "active"

REASONS = ("bad-id", "bad-file", "unknown-project", "unknown-state", "already", "needs-grant",
           "not-conductor")

#: Repo-level agent configuration an operator can acknowledge at registration.
REPO_CONFIG_NAMES = (".codex", ".claude", "AGENTS.md", ".mcp.json")

WAKE_CAPABILITY = "project-wake"
SOURCE = "gb-project"
SHA_MISMATCH = "pinned file changed on disk (sha mismatch)"

_PINNED_NAME = "fabric.yml"
_RECORD_NAME = "record.json"
_STATE_MARK = b'"project-state-changed"'
_STATE_NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
_MAX_BY_LEN = 64


class ProjectRefused(Exception):
    """A refused registry or lifecycle request; `reason` is one of `REASONS`."""

    def __init__(self, reason, message=""):
        Exception.__init__(self, message or reason)
        self.reason = reason


def _valid_id(pid):
    return isinstance(pid, str) and ID_RE.fullmatch(pid) is not None


def _who(by):
    return re.sub(r"[^A-Za-z0-9._@:-]", "-", str(by))[:_MAX_BY_LEN]


def projects_dir(state=None):
    return os.path.join(state or state_home(), "projects")


def _write_private(path, data):
    """Atomic 0600 write of `data` (bytes): temp + fsync + rename, as
    `runner.write_json_private` does."""
    parent = os.path.dirname(path)
    ensure_dir(parent)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".project-")
    try:
        fchmod = getattr(os, "fchmod", None)     # absent on win32
        if os.name == "nt":
            if not proc.restrict_windows_acl(tmp):
                os.close(fd)
                raise OSError("could not protect temporary Windows project file ACL")
        elif fchmod is not None:
            fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        if os.name == "nt":
            if not proc.restrict_windows_acl(path):
                raise OSError("could not protect Windows project file ACL")
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _append(ev):
    if not bus.append(ev):
        raise OSError("could not append %s to the bus" % ev.get("state"))


def register(path, by, state=None, now=None, repo_config_ack=()):
    """Pin the project file at `path` and announce it. Returns the record.

    Raises `ProjectRefused` (nothing written), or OSError when a file or the bus cannot be
    written.
    """
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        # The same universal newlines `projectfile.load` applies, over the bytes we will pin.
        text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProjectRefused("bad-file", "cannot read %s: %s" % (path, exc))
    pf = projectfile.loads(text, path=path)
    if not pf.ok:
        raise ProjectRefused("bad-file", "; ".join(pf.problems))
    pid = pf.project
    if not _valid_id(pid):
        raise ProjectRefused("bad-id", "project id must match %s, got %r" % (ID_RE.pattern, pid))
    ack = list(repo_config_ack)
    for entry in ack:
        if entry not in REPO_CONFIG_NAMES:
            raise ProjectRefused("bad-file", "repo_config_ack entries must be one of %s, got %r"
                                 % (", ".join(REPO_CONFIG_NAMES), entry))
    if not federation.is_conductor():
        raise ProjectRefused("not-conductor", "projects are registered on the conductor only")

    record = {
        "id": pid,
        "remote": pf.remote,
        "file_sha256": hashlib.sha256(data).hexdigest(),
        "source_path": os.path.abspath(path),
        "registered_at": int(time.time() if now is None else now),
        "registered_by": _who(by),
        "repo_config_ack": sorted(set(ack)),
    }
    home = os.path.join(projects_dir(state), pid)
    ensure_dir(projects_dir(state))
    # The file first: a crash between the two leaves a sha mismatch, which `get` reports.
    _write_private(os.path.join(home, _PINNED_NAME), data)
    _write_private(os.path.join(home, _RECORD_NAME),
                   (json.dumps(record, sort_keys=True) + "\n").encode("utf-8"))

    ev = events.project_event(
        "project-registered", pid,
        {"id": pid, "file_sha256": record["file_sha256"], "by": record["registered_by"],
         "remote": record["remote"]},
        "project %s: registered" % pid, SOURCE)
    ev["ts"] = record["registered_at"]
    _append(ev)
    return record


def _read_record(pid, state=None):
    try:
        with open(os.path.join(projects_dir(state), pid, _RECORD_NAME), "rb") as handle:
            record = json.loads(handle.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("id") != pid \
            or not isinstance(record.get("file_sha256"), str):
        return None
    return record


def get(pid, state=None):
    """`(record, ProjectFile)` for a registered project, or None.

    The ProjectFile is parsed from the pinned copy. When that copy is missing or no longer
    hashes to the record, the ProjectFile carries the problem `SHA_MISMATCH`.
    """
    if not _valid_id(pid):
        return None
    record = _read_record(pid, state)
    if record is None:
        return None
    path = os.path.join(projects_dir(state), pid, _PINNED_NAME)
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return record, projectfile.ProjectFile(project=pid, problems=[SHA_MISMATCH], path=path)
    text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    pf = projectfile.loads(text, path=path)
    if hashlib.sha256(data).hexdigest() != record["file_sha256"]:
        pf.problems.append(SHA_MISMATCH)
    return record, pf


def list_all(state=None):
    """Every readable registration record, sorted by id."""
    try:
        names = os.listdir(projects_dir(state))
    except OSError:
        return []
    records = (_read_record(name, state) for name in sorted(names) if _valid_id(name))
    return [record for record in records if record is not None]


def fold_states(lines):
    """`{pid: {"state", "since", "by"}}` from bus lines (str or bytes). Pure and total.

    The last line in bus order wins: the conductor is the only writer, and a clock that
    steps back must not undo a later transition. A line with a top-level `origin` key was
    mirrored from another machine and never sets state.
    """
    out = {}
    for line in lines:
        try:
            raw = line if isinstance(line, bytes) else line.encode("utf-8", "replace")
            if _STATE_MARK not in raw:
                continue
            ev = json.loads(raw.decode("utf-8"))
        except (AttributeError, ValueError, RecursionError):
            continue
        if not isinstance(ev, dict) or "origin" in ev \
                or ev.get("state") != "project-state-changed":
            continue
        payload = ev.get("proj")
        if not isinstance(payload, dict):
            continue
        pid, to, since = payload.get("id"), payload.get("to"), ev.get("ts")
        if not _valid_id(pid) or not isinstance(to, str) or not _STATE_NAME_RE.fullmatch(to) \
                or type(since) is not int:
            continue
        by = payload.get("by")
        out[pid] = {"state": to, "since": since, "by": by if isinstance(by, str) else ""}
    return out


def read_states(bus_path=None):
    """`fold_states` over the bus, streamed. {} when there is no bus to read."""
    try:
        with open(bus_path or bus.bus_path(), "rb") as handle:
            return fold_states(line for line in handle if _STATE_MARK in line)
    except FileNotFoundError:
        return {}


def effects(state_name, pf):
    """The four booleans of `state_name`: built in, else declared by the pinned file.

    A ProjectFile with problems declares no custom states, so a pinned file edited on disk
    cannot redefine one. Raises `ProjectRefused("unknown-state")`.
    """
    row = BUILTIN.get(state_name)
    if row is None and pf is not None and pf.ok:
        row = pf.lifecycle.get("states", {}).get(state_name)
    if row is None:
        raise ProjectRefused("unknown-state", "unknown lifecycle state %r" % (state_name,))
    return dict(row)


def set_state(pid, to, by, reason="", now=None, find_clearance=None):
    """Move project `pid` to state `to`; returns the appended event.

    `reason` is accepted for the caller's use and never put on the bus. Raises
    `ProjectRefused`; OSError when the bus cannot be read or written, or a clearance cannot
    be claimed.
    """
    found = get(pid)
    if found is None:
        raise ProjectRefused("unknown-project", "no registered project %r" % (pid,))
    pf = found[1]
    wanted = effects(to, pf)
    current = read_states().get(pid, {}).get("state", DEFAULT_STATE_NAME)
    if current == to:
        raise ProjectRefused("already", "project %s is already %s" % (pid, to))
    if not federation.is_conductor():
        raise ProjectRefused("not-conductor", "state is set on the conductor only")

    try:
        places_now = effects(current, pf)["places"]
    except ProjectRefused:
        places_now = False      # a state the file no longer declares: waking it needs a grant
    clearance_id = ""
    if wanted["places"] and not places_now:
        if find_clearance is None:
            cleared = clearance.find(WAKE_CAPABILITY, pid, now=now)
        else:
            cleared = find_clearance(WAKE_CAPABILITY, pid)
        # claim() before the append, so one clearance wakes at most once.
        if not cleared or not clearance.claim(cleared.get("id")):
            raise ProjectRefused("needs-grant", "%s -> %s needs a %s clearance for %s"
                                 % (current, to, WAKE_CAPABILITY, pid))
        clearance_id = cleared["id"]

    ev = events.project_event(
        "project-state-changed", pid,
        {"id": pid, "from": current, "to": to, "by": _who(by), "clearance_id": clearance_id},
        "project %s: %s -> %s" % (pid, current, to), SOURCE)
    if now is not None:
        ev["ts"] = int(now)
    _append(ev)
    return ev
