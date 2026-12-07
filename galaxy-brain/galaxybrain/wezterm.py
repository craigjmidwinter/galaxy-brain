"""Native Windows session substrate backed by WezTerm's mux server.

This module deliberately exposes no input operation.  Galaxy Brain's runner-side
session API is read-only; guarded typing belongs to Brainstem.  Keeping the
WezTerm process mechanics here lets ``sessions.py`` preserve that boundary while
supporting attachable sessions on Windows.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid


CLI_TIMEOUT_S = 10
WORKSPACE_PREFIX = "gb-"


class WezTermError(Exception):
    pass


def path():
    """The configured or discovered ``wezterm`` executable, or ``""``."""
    explicit = os.environ.get("GB_WEZTERM") or os.environ.get("FABRIC_WEZTERM")
    if explicit:
        return explicit if os.path.isfile(explicit) else ""
    found = shutil.which("wezterm") or shutil.which("wezterm.exe")
    if found:
        return found
    if os.name == "nt":
        roots = [os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")]
        relatives = [os.path.join("WezTerm", "wezterm.exe"),
                     os.path.join("Programs", "WezTerm", "wezterm.exe")]
        for root in roots:
            if not root:
                continue
            for rel in relatives:
                candidate = os.path.join(root, rel)
                if os.path.isfile(candidate):
                    return candidate
    return ""


def available():
    return bool(path())


def _run(argv, timeout=CLI_TIMEOUT_S):
    exe = path()
    if not exe:
        raise WezTermError(
            "WezTerm is not installed or GB_WEZTERM/FABRIC_WEZTERM does not name "
            "wezterm.exe")
    try:
        proc = subprocess.run(
            [exe] + list(argv), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except OSError as exc:
        raise WezTermError("could not execute %r: %s" % (exe, exc))
    except subprocess.SubprocessError:
        raise WezTermError("WezTerm did not answer within %ss" % timeout)
    return (proc.returncode, proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"))


def _cli(args, timeout=CLI_TIMEOUT_S):
    # --prefer-mux makes sessions independent of a GUI window.  Auto-start is
    # retained: on a clean login the first session starts the background mux.
    return _run(["cli", "--prefer-mux"] + list(args), timeout=timeout)


def panes():
    code, out, err = _cli(["list", "--format", "json"])
    if code != 0:
        raise WezTermError("WezTerm could not list panes: %s" %
                           (err.strip() or "exit %d" % code))
    try:
        rows = json.loads(out or "[]")
    except ValueError as exc:
        raise WezTermError("WezTerm returned malformed pane JSON: %s" % exc)
    return [row for row in rows if isinstance(row, dict)]


def workspace_prefix(name):
    return "%s%s-" % (WORKSPACE_PREFIX, name)


#: Length of the hex token `create()` appends to the prefix.
WORKSPACE_TOKEN_HEX = 12


def owns_workspace(name, workspace):
    """Whether ``workspace`` is one `create()` would have minted for ``name``.

    An exact shape — ``gb-<name>-<12 hex>`` — and not a prefix test. Session names may
    contain '-', so a prefix test makes every session whose name extends another's a
    squatter in the shorter name's namespace: `gb-conductor-yolo-453737991c07` starts with
    `gb-conductor-`, and with the plain prefix test `create("conductor")` refused for as
    long as `conductor-yolo` was alive (host-b, 2026-09-15 21:53, supervisor retrying
    every ten seconds).
    """
    pattern = r"^%s[0-9a-f]{%d}$" % (re.escape(workspace_prefix(name)), WORKSPACE_TOKEN_HEX)
    return re.match(pattern, str(workspace or "")) is not None


def find_for_name(name):
    """Every pane in the reserved workspace namespace for ``name``."""
    return [row for row in panes() if owns_workspace(name, row.get("workspace"))]


def probe(identity):
    """The live pane matching a complete recorded identity, or ``None``."""
    if not isinstance(identity, dict):
        return None
    pane_id = str(identity.get("pane_id") or "")
    workspace = str(identity.get("workspace") or "")
    window_id = str(identity.get("window_id") or "")
    if not pane_id or not workspace:
        return None
    for row in panes():
        if (str(row.get("pane_id")) == pane_id and
                str(row.get("workspace") or "") == workspace and
                (not window_id or str(row.get("window_id")) == window_id)):
            return row
    return None


def create(name, cwd="", command=(), stale_workspace=""):
    """Spawn a detached mux window and return its non-recyclable identity.

    ``stale_workspace`` names a workspace the fabric itself created for the previous
    session under this name, whose recorded pane is gone. Panes still living there are
    not a reason to refuse: they are never touched, and the new session gets a fresh
    workspace beside them. The caller (`sessions.create`) is what establishes that the
    workspace really is the fabric's own; this function only honours the exclusion.
    """
    existing = [row for row in find_for_name(name)
                if str(row.get("workspace") or "") != stale_workspace]
    if existing:
        raise WezTermError(
            "refusing to reuse WezTerm workspace for %r: %d reserved pane(s) already "
            "exist" % (name, len(existing)))
    workspace = workspace_prefix(name) + uuid.uuid4().hex[:WORKSPACE_TOKEN_HEX]
    argv = ["spawn", "--new-window", "--workspace", workspace]
    if cwd:
        argv += ["--cwd", os.path.expanduser(cwd)]
    if command:
        argv += ["--"] + list(command)
    code, out, err = _cli(argv)
    if code != 0:
        raise WezTermError("WezTerm refused to create %r: %s" %
                           (name, err.strip() or "exit %d" % code))
    pane_id = out.strip().splitlines()[-1].strip() if out.strip() else ""
    if not pane_id:
        raise WezTermError("WezTerm created %r but returned no pane id" % name)
    deadline = time.time() + 2.0
    while time.time() < deadline:
        for row in panes():
            if (str(row.get("pane_id")) == pane_id and
                    str(row.get("workspace") or "") == workspace):
                return {"pane_id": pane_id,
                        "window_id": str(row.get("window_id")),
                        "workspace": workspace}
        time.sleep(0.05)
    raise WezTermError("WezTerm returned pane %s for %r but did not list it" %
                       (pane_id, name))


def capture(identity, escapes=True):
    row = probe(identity)
    if row is None:
        return ""
    argv = ["get-text", "--pane-id", str(row["pane_id"])]
    if escapes:
        argv.append("--escapes")
    code, out, err = _cli(argv)
    if code != 0:
        raise WezTermError("WezTerm could not capture pane %s: %s" %
                           (row["pane_id"], err.strip() or "exit %d" % code))
    return out


def kill(identity):
    """Kill only the pane whose full recorded identity still matches."""
    row = probe(identity)
    if row is None:
        return False
    code, _out, err = _cli(["kill-pane", "--pane-id", str(row["pane_id"])])
    if code != 0 and probe(identity) is not None:
        raise WezTermError("WezTerm would not kill pane %s: %s" %
                           (row["pane_id"], err.strip() or "exit %d" % code))
    return True

