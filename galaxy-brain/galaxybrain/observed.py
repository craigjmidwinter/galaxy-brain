"""Observed agent-session inventory — a runner's read-only census of the agent processes on its
own node (OBSERVED SESSION INVENTORY, the operator's ergonomics pass).

WHY THIS EXISTS. `fab` only knew fabric-MANAGED sessions (`fsession/...`, the ones the fabric
created). But the Claude Code / codex sessions the operator actually lives in were started by hand, in
plain tmux the fabric has never heard of. This module is the node fact "which agent sessions are
running here", so the front half can land on ALL of them, not three placeholder rows.

FABRIC-GENERIC BY CONSTRUCTION. "agent processes on this node" is a property of the node, not of
any cockpit's vocabulary — no director, manager, or project ownership is assumed. It reads tmux
and `ps`; it never enumerates or touches a session, and it never writes to a session. A census,
not a controller.

NOT ON THE APPEND-ONLY BUS. This is pure poll STATE (it changes every poll and describes what is
true right now), so it is written to `$FABRIC_STATE/observed.json` (overwritten each poll) and
served at `GET /api/observed` — never appended per-poll to the bus, which is for facts that
happened, not state that is. The conductor merges the fleet into one file the TUI reads.

Total and read-only: tmux/ps failures degrade to fewer rows, never an exception.
"""
from __future__ import annotations

import json
import os
import re
import subprocess

from . import events as events_mod
from .ids import now

OBSERVED_FILE = "observed.json"

#: Claude Code renames its process/pane command to its own VERSION (e.g. `2.1.233`), which is
#: what `#{pane_current_command}` reports. So a version-shaped command is the claude tell.
_VERSION_RE = re.compile(r"^\d+\.\d+(\.\d+)?")
_SHELLS = frozenset(("zsh", "bash", "sh", "fish", "dash", "tcsh", "ksh", "-zsh", "-bash"))
_TMUX_TIMEOUT_S = 5

#: Win32 constants for `_process_alive`. `SYNCHRONIZE` is the least authority that can be waited
#: on, deliberately: a census asks whether a process is there and must not acquire the rights to
#: do anything to it. `WAIT_TIMEOUT` is "the handle is not signalled", i.e. still running.
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x00000102
_ERROR_ACCESS_DENIED = 5
_PANE_FMT = ("#{session_id}\t#{session_name}\t#{window_index}\t#{window_name}\t#{pane_pid}\t"
             "#{pane_current_command}\t#{pane_current_path}\t#{session_attached}")


def detect_kind(command):
    """Agent kind from a pane's current command. `unknown` is deliberately distinct from
    `shell` (the front half renders them differently)."""
    c = (command or "").strip().lstrip("-")
    if not c:
        return "unknown"
    if c == "codex":
        return "codex"
    if c == "claude" or _VERSION_RE.match(c):
        return "claude"
    if c in _SHELLS:
        return "shell"
    return "other"


def _run_tmux(socket, args):
    """`(rc, stdout)` for `tmux -L <socket> <args>`; `(1, "")` if tmux cannot be run."""
    argv = ["tmux"]
    if socket and socket != "default":
        argv += ["-L", socket]
    argv += list(args)
    try:
        proc = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=_TMUX_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def _sockets():
    """The tmux server sockets on this node. The default server plus any `-L` labels (the
    fabric's own `fabric` socket among them). A missing tmux tmpdir is simply no servers.

    THE TMPDIR IS A POSIX FACT, AND ASSUMING IT COST EVERY WINDOWS NODE ITS CENSUS.
    `/tmp/tmux-<uid>` is where tmux keeps its sockets and `os.getuid` does not exist on
    Windows, so the unconditional call this replaces raised `AttributeError` right here — which
    `Runner._write_observed`'s `except Exception` swallowed by design. The daemon stayed up, the
    module's "never an exception" promise was kept, and `observed.json` was simply never written
    on any Windows node. `fab` and `eye` then had no fleet view at all and no error to point at.
    Measured on host-b 2026-09-25, after nine days of it.

    psmux — the Windows tmux — has no such directory to enumerate; its default server is reached
    by running `tmux` with no `-L`, which is exactly what the `default` entry below means. So the
    honest answer here is the default server, plus whatever `TMUX_TMPDIR` names when the operator
    set one, and never a guess at a path that cannot exist on this platform.
    """
    tmpdir = os.environ.get("TMUX_TMPDIR")
    if not tmpdir and hasattr(os, "getuid"):
        tmpdir = "/tmp/tmux-%d" % os.getuid()
    found = []
    if tmpdir:
        try:
            for name in sorted(os.listdir(tmpdir)):
                found.append(name)
        except OSError:
            pass
    if "default" not in found:
        found.insert(0, "default")
    return found


def _process_alive(pid):
    """Is this pid still running? A read-only question, and on Windows it has to be ASKED
    differently rather than assumed.

    `os.kill(pid, 0)` is the POSIX idiom and it is wrong on Windows in both directions at once:

      * `signal.CTRL_C_EVENT` IS `0` there, so CPython routes the call to
        `GenerateConsoleCtrlEvent(CTRL_C_EVENT, pid)`. A census whose job is to never touch a
        session was delivering Ctrl-C to the agent panes it was counting — the one thing this
        module's header promises it does not do.
      * it returns SUCCESS for a pid that has already exited, so every row came back alive
        whether it was or not, and a dead session was reported as running.

    Both measured on host-b 2026-09-25. The Windows answer is a handle and a zero-timeout
    wait: still waiting means running, signalled means exited, and `ERROR_ACCESS_DENIED` means
    the pid exists but belongs to someone else — which is alive, not absent. Nothing is sent to
    anything.
    """
    try:
        pid = int(pid)
    except (ValueError, TypeError):
        return False
    # A NON-POSITIVE PID IS NOT A PROCESS, and on POSIX it is something far worse than invalid:
    # `os.kill(0, sig)` addresses the caller's whole process GROUP and `os.kill(-1, sig)` every
    # process the user may signal. Both succeed, so both reported "alive" for a pid that cannot
    # exist — and any future caller that passed a signal through this shape would have fanned it
    # out across the machine. Linux CI caught it on `-1`; Windows returned False by luck, because
    # `OpenProcess` simply fails. Rejected here, once, ahead of either branch.
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ValueError, TypeError):
            return False
    try:
        import ctypes
        # `use_last_error` so `get_last_error()` reports THIS call's error rather than whatever
        # happened last on the thread — the difference between "that pid is someone else's" and
        # "that pid is gone", which is the one distinction this branch exists to make.
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # Declared prototypes: an undeclared OpenProcess returns a C int, truncating a 64-bit HANDLE.
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
        if not handle:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            return kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _project_from_cwd(cwd, home):
    """Infer a project name from a cwd, or "" — the ~/workspace/<project> convention, else the
    basename of a path under HOME. Never a guess dressed as a fact: unknown is ""."""
    if not cwd:
        return ""
    # Pane data can describe a remote POSIX host even when the observer runs on
    # Windows.  Treat separators as data from the observed host, not this host.
    cwd_norm = str(cwd).replace("\\", "/").rstrip("/")
    home_norm = str(home).replace("\\", "/").rstrip("/")
    ws = home_norm + "/workspace/"
    if cwd_norm.startswith(ws):
        return cwd_norm[len(ws):].split("/", 1)[0]
    return ""


def _recorded_servers():
    """The per-session psmux servers the fabric's own records name (`sessions.recorded_servers`).

    On psmux each gb session runs on its own server, `-L gb-<name>`, which neither the default
    server nor a tmpdir listing reaches (psmux has no tmpdir). The record is the one place that
    says where it is, so the census reads it there rather than guessing a label. `[]` on any
    failure: a census degrades to fewer rows, never an exception.
    """
    try:
        from . import sessions as sessions_mod
        return list(sessions_mod.recorded_servers())
    except Exception:
        return []


def inventory(node, managed_socket="", list_panes=None, sockets=None, home=None,
              alive=None, recorded=None):
    """The node's observed agent sessions, one dict per tmux session, newest tmux-id first.

    Injection seams (`list_panes(socket) -> rows`, `sockets() -> labels`, `home`, `alive(pid)`,
    `recorded() -> labels`) make it testable without a tmux server. Managed sessions (those on
    `managed_socket`, the fabric's own server, or on a per-session server a session record names)
    are reported WITH `managed: true` and their `fsession` subject, so the front half can union
    them with its managed fold and drop the duplicate.
    """
    list_panes = list_panes or (lambda sock: _panes(sock))
    socket_list = list(sockets() if sockets is not None else _sockets())
    own_servers = list(recorded() if recorded is not None else _recorded_servers())
    for label in own_servers:
        if label not in socket_list:
            socket_list.append(label)
    home = home if home is not None else os.path.expanduser("~")
    alive = alive or _process_alive

    out = []
    for socket in socket_list:
        managed = ((bool(managed_socket) and socket == managed_socket) or
                   socket in own_servers)
        by_session = {}
        order = []
        for row in list_panes(socket):
            sid = row.get("session_id", "")
            if sid not in by_session:
                by_session[sid] = {"panes": [], "attached": row.get("attached", "0")}
                order.append(sid)
            by_session[sid]["panes"].append(row)
        for sid in order:
            sess = by_session[sid]
            panes = sess["panes"]
            name = panes[0].get("session_name", "")
            kinds = [detect_kind(p.get("command", "")) for p in panes]
            if "claude" in kinds:
                agent, anchor = "claude", panes[kinds.index("claude")]
            elif "codex" in kinds:
                agent, anchor = "codex", panes[kinds.index("codex")]
            elif "other" in kinds:
                agent, anchor = "other", panes[kinds.index("other")]
            elif all(k == "shell" for k in kinds):
                agent, anchor = "shell", panes[0]
            else:
                agent, anchor = "unknown", panes[0]
            pid = anchor.get("pane_pid", "")
            is_alive = alive(pid) if pid else False
            if agent in ("claude", "codex"):
                state = "running" if is_alive else "idle"
            elif agent == "shell":
                state = "idle"
            else:
                state = "running" if is_alive else "dead"
            cwd = anchor.get("cwd", "")
            windows = _dedup_windows(panes)
            out.append({
                "node": node,
                "id": "%s:%s:%s" % (node, socket, sid),
                "label": name,
                "session_name": name,
                "agent": agent,
                "state": state,
                "attached": str(sess.get("attached", "0")) not in ("", "0"),
                "project": _project_from_cwd(cwd, home),
                "cwd": cwd,
                "pid": _int(pid),
                "attach": {"socket": "" if socket == "default" else socket, "target": name},
                "windows": windows,
                "managed": managed,
                "fsession": events_mod.session_subject(node, name) if managed else "",
            })
    return out


def snapshot(node, managed_socket=""):
    """The node's observed inventory wrapped with a timestamp — the `observed.json` / GET
    `/api/observed` payload."""
    return {"node": node, "ts": now(), "sessions": inventory(node, managed_socket=managed_socket)}


def write_observed(state_home, node, managed_socket="", path=None):
    """Write this node's snapshot to `observed.json` (OVERWRITE, atomic) — pure poll state, never
    the append-only bus. Best-effort: a write error returns -1 rather than failing the daemon.
    Returns the session count written."""
    payload = snapshot(node, managed_socket=managed_socket)
    dest = path or os.path.join(state_home, OBSERVED_FILE)
    tmp = dest + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, dest)
    except OSError:
        return -1
    return len(payload["sessions"])


def read_observed(state_home, path=None):
    """The last-written snapshot, or an empty one. Never raises — the reader (the TUI) gets a
    well-shaped empty inventory when nothing has been written yet."""
    src = path or os.path.join(state_home, OBSERVED_FILE)
    try:
        with open(src, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("sessions"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"node": "", "ts": 0, "sessions": []}


def merge(snapshots):
    """Merge per-node snapshots into one fleet inventory (the conductor's `observed.json`). Rows
    are keyed by their stable `id`, newest-`ts` snapshot winning, so a node re-reporting does not
    duplicate its sessions."""
    by_id = {}
    for snap in snapshots:
        for row in (snap or {}).get("sessions") or []:
            by_id[row.get("id")] = row
    return {"node": "fleet", "ts": now(), "sessions": list(by_id.values())}


def _panes(socket):
    rc, text = _run_tmux(socket, ["list-panes", "-a", "-F", _PANE_FMT])
    if rc != 0:
        return []
    rows = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 8:
            continue
        rows.append({
            "session_id": parts[0], "session_name": parts[1], "window_index": parts[2],
            "window_name": parts[3], "pane_pid": parts[4], "command": parts[5],
            "cwd": parts[6], "attached": parts[7],
        })
    return rows


def _dedup_windows(panes):
    seen = {}
    for p in panes:
        idx = _int(p.get("window_index"))
        if idx not in seen:
            seen[idx] = p.get("window_name", "")
    return [{"index": i, "name": n} for i, n in sorted(seen.items())]


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
