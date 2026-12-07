"""Observe the agent sessions actually running on THIS machine, fabric-managed or not.

WHY THIS EXISTS. The operator's reframe, 2026-08-18: "What I want when I go into fab is to see all the
agent sessions going on, with their project associations and a label, and just hit ENTER and
have a wrapped Claude Code session open." The sessions they mean are the ones they started by
hand — `orchard`, `conductor`, `getvect` — tmux sessions the fabric has never heard of and
that appear nowhere on the bus. A landing view built only from managed `fsession`s would show
them three placeholder rows and none of their actual work, which is exactly the complaint.

SCOPE, AND THE SEAM WITH THE RUNNER-SIDE OBSERVER. This module reads the LOCAL tmux server
only. agent-fabric is building a runner-side observed inventory that will publish other nodes'
sessions onto the bus; when it lands, the agents view folds both and prefers the bus record for
any session both sources describe. Reading local tmux here is not a duplicate of that work but
the thing that makes the local node work with no daemon, no bus write and no token — the same
class of client-side read as the pins file.

HOW AN AGENT IS IDENTIFIED, and why not by the obvious field. `pane_current_command` for a
Claude Code pane reads as a bare version string (`2.1.224`), because Claude sets its process
title to its version — so the obvious heuristic ("does the command look like a version?") would
both mis-tag anything else that does the same and silently break the day Claude stops. Instead
this walks the process tree under each pane and looks at real argv: the pane's shell has a child
whose command is `claude --model opus ...`, and that is the fact. One `ps` for the whole machine
per poll, not one per pane.

NOTHING HERE IS EVER FATAL. Every subprocess is wrapped: no tmux, a tmux server that is not
running, a `ps` that behaves differently on this platform — each yields an empty list, so the
agents view degrades to the fabric-managed sessions rather than taking the screen down.
"""
from __future__ import annotations

import collections
import os
import subprocess

#: One observed session. `id` is stable across polls (the tmux session name on this node), which
#: matters because selection and pins key on it and a row whose id churned would lose the cursor
#: every refresh. `attach` is the argv to run to get INTO it — the field the whole feature turns
#: on. `windows` is `[(index, name, command)]` for the "show me this session's other windows" key.
ObservedSession = collections.namedtuple(
    "ObservedSession",
    "node id name label agent project cwd state windows attached socket managed target fsession")

#: The tmux format string. `|`-joined because a tmux session name cannot contain one (the
#: fabric's own `SESSION_RE` forbids it and tmux itself treats it poorly in targets), so a naive
#: split is safe and a real parser would be scaffolding.
PANE_FORMAT = ("#{session_name}|#{window_index}|#{window_name}|#{pane_current_command}"
               "|#{pane_current_path}|#{session_attached}|#{window_active}|#{pane_pid}")

#: Commands that mean "an agent is running here", mapped to the name shown in the AGENT column.
#: Matched against the FIRST argv element's basename, so `/opt/homebrew/bin/claude` counts and a
#: file merely named `claude-notes.md` on someone's command line does not.
AGENT_COMMANDS = {
    "claude": "claude",
    "codex": "codex",
}

#: Shells, which are what a pane runs when no agent is in it. Named explicitly so `shell` and
#: `unknown` stay distinguishable — "I looked and it is a shell" and "I could not tell" are
#: different answers and only one of them is a reason to go looking.
SHELL_COMMANDS = frozenset(("sh", "bash", "zsh", "fish", "dash", "ksh", "tcsh", "csh"))

_TIMEOUT_S = 4


def _run(argv):
    """Run `argv` and return stdout, or "" on any failure. Never raises, never blocks forever."""
    try:
        proc = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    try:
        return proc.stdout.decode("utf-8", "replace")
    except Exception:
        return ""


def parse_ps(text):
    """`{pid: (ppid, command)}` from `ps -eo pid,ppid,command` output. Pure.

    The header line and anything that does not start with two integers is skipped rather than
    guessed at, because `ps` output varies by platform and a mis-split here would attribute one
    process's command to another — the one error that would put a WRONG agent name on screen,
    which is worse than none.
    """
    out = {}
    for line in (text or "").splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue        # the header, or a line this platform formats differently
        out[pid] = (ppid, parts[2])
    return out


def children_of(procs, pid, depth=4):
    """Every command beneath `pid`, breadth-first, bounded. Pure.

    Bounded because a pane's descendants are attacker-influenced in the general case (a session
    runs whatever it runs) and an unbounded walk over a cyclic or enormous tree would hang the
    paint loop. Four levels is enough for shell -> agent -> its own workers.
    """
    kids = collections.defaultdict(list)
    for child, (parent, command) in procs.items():
        kids[parent].append((child, command))
    out = []
    frontier = [pid]
    for _ in range(depth):
        nxt = []
        for p in frontier:
            for child, command in kids.get(p, ()):
                out.append(command)
                nxt.append(child)
        if not nxt:
            break
        frontier = nxt
    return out


def classify_agent(commands):
    """The AGENT value for a pane, given the commands running beneath it. Pure.

    `unknown` is a real answer and deliberately distinct from `shell`: "I looked and it is a
    shell" and "I could not tell what this is" are different, and only the second is a reason to
    go and look yourself.
    """
    for command in commands:
        argv0 = (command.split() or [""])[0]
        base = os.path.basename(argv0).lower()
        if base in AGENT_COMMANDS:
            return AGENT_COMMANDS[base]
    for command in commands:
        base = os.path.basename((command.split() or [""])[0]).lower()
        if base.lstrip("-") in SHELL_COMMANDS:
            return "shell"
    return "unknown" if commands else "shell"


def project_of(cwd, workspace_root=None):
    """The project a session belongs to, inferred from its working directory. Pure.

    A session sitting in `~/workspace/orchard` is orchard's. This is an INFERENCE and is
    kept separate from the `project=` label `gb up` writes, which is a fact; the agents view
    prefers the label wherever one exists and falls back to this. Returns "" when the directory
    is not under the workspace root, rather than inventing a project from a home directory.
    """
    if not cwd:
        return ""
    root = os.path.abspath(os.path.expanduser(
        workspace_root or os.environ.get("FAB_WORKSPACE_ROOT") or "~/workspace"))
    path = os.path.abspath(os.path.expanduser(cwd))
    if path == root or not path.startswith(root + os.sep):
        return ""
    return path[len(root) + 1:].split(os.sep)[0]


def parse_panes(text, procs, node, workspace_root=None, socket_label=""):
    """Fold `tmux list-panes` output plus a process table into `ObservedSession`s. Pure.

    One row per tmux SESSION, not per pane: the operator asked to see conversations, and a conversation
    is a session with an agent in it. The session's agent is the first non-shell agent found in
    any of its panes, its cwd is that pane's, and every window is retained for the windows key.
    """
    sessions = collections.OrderedDict()
    for line in (text or "").splitlines():
        parts = line.split("|")
        if len(parts) < 8:
            continue
        name, w_index, w_name, _cmd, cwd, attached, _active, pane_pid = parts[:8]
        if not name:
            continue
        try:
            pid = int(pane_pid)
        except ValueError:
            pid = 0
        # The pane's own process counts too: `tmux new-session claude` runs the agent AS the pane
        # process, with no shell above it, and looking only beneath it read that as a shell.
        own = [procs[pid][1]] if pid in procs else []
        agent = classify_agent(own + children_of(procs, pid)) if pid else "unknown"
        acc = sessions.get(name)
        if acc is None:
            acc = {"windows": [], "agent": "shell", "cwd": "", "label": "",
                   "attached": attached not in ("", "0")}
            sessions[name] = acc
        acc["windows"].append((w_index, w_name, agent))
        # The session's identity comes from its first REAL agent pane; a shell window never
        # overrides one, so a session whose second window is a plain shell still reads `claude`.
        if agent in AGENT_COMMANDS.values() and acc["agent"] not in AGENT_COMMANDS.values():
            acc["agent"] = agent
            acc["cwd"] = cwd
        elif not acc["cwd"]:
            acc["cwd"] = cwd

    out = []
    for name, acc in sessions.items():
        out.append(ObservedSession(
            node=node,
            id="%s/%s" % (node, name),
            name=name,
            # LABEL v1 is the tmux SESSION name, not the window name. The operator's fleet names its
            # sessions after the work (`orchard`, `getvect`) and its windows after their role
            # (`agent`, `server`) — so the window name is the same word on every row and tells
            # them nothing, while the session name is exactly the conversation they are looking for.
            # agent-fabric's contract agrees; when they can extract Claude Code's own
            # conversation title it fills this same field and the column upgrades for free.
            label=name,
            agent=acc["agent"],
            project=project_of(acc["cwd"], workspace_root),
            cwd=acc["cwd"],
            state="attached" if acc["attached"] else "running",
            windows=tuple(acc["windows"]),
            attached=acc["attached"],
            socket=socket_label or "",
            managed=bool(socket_label),
            target=name,
            # A session on the fabric's OWN tmux server is a managed session, and the fabric
            # names those after their subject — so the join key back to the bus fold is
            # derivable here without asking anyone. Producing the same `fsession` the fabric's
            # observer produces is what stops cc-pilot appearing twice when this local view is
            # unioned with the file.
            fsession=("fsession/%s/%s" % (node, name)) if socket_label else ""))
    return out


#: The merged observed-session inventory the fabric writes (agent-fabric's contract, 2026-08-18):
#: each runner overwrites its own node's sessions and serves them at `GET /api/observed`; the
#: conductor's daemon fetches every admitted runner and writes the MERGED file here. Overwritten
#: each poll, never appended — observed sessions are poll STATE, and a row per session per poll on
#: an append-only bus would grow forever for something that is only ever "what is true now".
OBSERVED_FILENAME = "observed.json"

#: How stale the file may be before it is treated as absent. A daemon that died leaves its last
#: poll on disk forever; rendering a dead fleet as live is a worse failure than falling back to
#: what this machine can see for itself, because it is indistinguishable from the fleet being fine.
OBSERVED_MAX_AGE_S = 120


def observed_path(path=None):
    from .. import state_home
    return path or os.path.join(state_home(), OBSERVED_FILENAME)


def parse_observed(payload, node_default="?"):
    """Fold the fabric's `observed.json` into `ObservedSession`s. Pure and total.

    Tolerant by construction: this file is written by another process on another schedule, and
    a half-written or version-skewed record must cost at most the rows it describes, never the
    view. Anything missing degrades to a documented default; a row without an id is dropped,
    because an id is what selection and pins key on and a row that cannot be selected is furniture.
    """
    rows = payload.get("sessions") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    out = []
    for rec in rows:
        if not isinstance(rec, dict):
            continue
        rid = str(rec.get("id") or "").strip()
        if not rid:
            continue
        attach = rec.get("attach") if isinstance(rec.get("attach"), dict) else {}
        windows = []
        for w in (rec.get("windows") or []):
            if isinstance(w, dict):
                windows.append((str(w.get("index", "")), str(w.get("name", "")), ""))
        name = str(rec.get("session_name") or rec.get("label") or rid)
        out.append(ObservedSession(
            node=str(rec.get("node") or node_default),
            id=rid,
            name=name,
            label=str(rec.get("label") or name),
            agent=str(rec.get("agent") or "unknown"),
            project=str(rec.get("project") or ""),
            cwd=str(rec.get("cwd") or ""),
            state="attached" if rec.get("attached") else str(rec.get("state") or "running"),
            windows=tuple(windows),
            attached=bool(rec.get("attached")),
            socket=str(attach.get("socket") or ""),
            managed=bool(rec.get("managed")),
            # `attach.target` is the tmux target to attach to, which is NOT always the label:
            # the label is what a human reads and the fabric may upgrade it later to Claude
            # Code's own conversation title, at which point attaching by label would name a
            # session tmux has never heard of.
            target=str(attach.get("target") or rec.get("session_name") or ""),
            # The managed session this row IS, if any (`fsession/<runner>/<name>`). agent-fabric
            # reports managed sessions WITH this flag rather than omitting them, so `fab` gets
            # their attach coordinates and window list too — and this field is what keeps the
            # same session from appearing twice.
            fsession=str(rec.get("fsession") or "")))
    return out


def read_observed(path=None, now=None, max_age_s=OBSERVED_MAX_AGE_S):
    """The fabric's merged observed inventory, or None when there is none worth trusting.

    None — not `[]` — is the "no inventory" answer, so the caller can tell "the fabric says there
    are no sessions" apart from "the fabric is not telling me anything" and fall back to looking
    at this machine itself only in the second case.
    """
    import json
    import time
    target = observed_path(path)
    try:
        stat = os.stat(target)
    except OSError:
        return None
    age = (now if now is not None else time.time()) - stat.st_mtime
    if max_age_s and age > max_age_s:
        return None                      # a dead daemon's last poll is not the current fleet
    try:
        with open(target, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return parse_observed(payload)


def observe(path=None, node=None, workspace_root=None):
    """Every agent session `fab` can see: THIS machine live, plus every other node from the file.

    Not "the file, falling back to local". The fabric's observer refreshes `observed.json` on the
    health cadence — minutes — which is right for a fleet inventory and wrong for the thing the operator
    walks up to: start a session, open `fab`, and it would not be there yet. A tmux query is
    milliseconds and this machine is the one they are sitting at, so the local node is always read
    live and the file supplies only the nodes we cannot see for ourselves.

    That also makes `fab` work with no daemon at all, on a laptop that has never run one — the
    same standalone character as folding the bus with no network and no token.

    The two sources are joined on node name, so a node appears from exactly one of them and a
    stale file can never contradict what is running here.
    """
    local_node = node or local_node_name()
    rows = list(observe_sessions(node=local_node, workspace_root=workspace_root))
    for rec in (read_observed(path) or ()):
        if rec.node and rec.node != local_node:
            rows.append(rec)
    return rows


def local_node_name():
    """This machine's canonical runner name — the same pinned name the runner writes, so a row's
    NODE column matches the runners table instead of showing a hostname nobody recognises (this
    Mac answers to `My-MacBook` but IS `laptop`). Falls back to the hostname only when no pin
    exists, which is the state of a machine the runner has never started on."""
    from .. import state_home
    try:
        with open(os.path.join(state_home(), "runner-name"), "r", encoding="utf-8") as f:
            pinned = f.read().strip()
            if pinned:
                return pinned
    except (OSError, UnicodeDecodeError):
        pass
    try:
        import socket
        return (socket.gethostname() or "local").split(".")[0]
    except Exception:
        return "local"


#: The tmux servers to look at, in order. BOTH are needed and neither is optional:
#:
#:   ""        the default server — where a human typing `tmux` lands, and therefore where every
#:             session the operator started by hand lives. This is the one their complaint is about.
#:   "fabric"  the fabric's own server. A runner deployment sets `FABRIC_TMUX_SOCKET` precisely
#:             so the daemon physically cannot see, let alone kill, a session a human started.
#:             Managed sessions therefore do NOT appear on the default server and would be
#:             invisible here if only one server were polled.
#:
#: A server that is not running costs one failed subprocess and contributes nothing, so naming a
#: socket that does not exist is free rather than an error.
DEFAULT_SOCKETS = ("", "fabric")


def observe_sessions(node=None, sockets=None, workspace_root=None):
    """Every agent session on this machine, across every tmux server worth looking at.

    `[]` on any failure — no tmux, no server running, an unfamiliar `ps` — so the agents view
    degrades to whatever else it has rather than the screen going down.

    The process table is read ONCE and shared across servers: it is the expensive call, it is
    machine-wide anyway, and re-reading it per server would make the answer depend on the order
    the servers happened to be polled in.
    """
    node = node or local_node_name()
    if sockets is None:
        # Same resolver the sessions themselves use (GB_TMUX_SOCKET ahead of the legacy
        # FABRIC_TMUX_SOCKET). Reading only the legacy name here meant the TUI polled the
        # default server while the fabric's sessions lived on the labelled one.
        #
        # Tolerant on purpose: `tmux_socket()` REFUSES a malformed label, which is right when
        # creating a session and wrong here — a read-only census must not be the thing that
        # dies on a bad label, and `gb session request` will refuse it with a message that
        # actually says so.
        from .. import sessions as sessions_mod
        try:
            env_socket = sessions_mod.tmux_socket()
        except sessions_mod.SessionError:
            env_socket = ""
        # On psmux each gb session runs on its own server (`-L gb-<name>`), named in its record
        # and nowhere else; follow the record rather than guess a label.
        try:
            own = tuple(sessions_mod.recorded_servers())
        except Exception:
            own = ()
        sockets = tuple(collections.OrderedDict.fromkeys(DEFAULT_SOCKETS + (env_socket,) + own))

    raw = []
    for label in sockets:
        argv = ["tmux"] + (["-L", label] if label else []) + ["list-panes", "-a", "-F", PANE_FORMAT]
        text = _run(argv)
        if text:
            raw.append((label, text))
    if not raw:
        return []

    procs = parse_ps(_run(["ps", "-eo", "pid,ppid,command"]))
    out = []
    seen = set()
    for label, text in raw:
        for sess in parse_panes(text, procs, node, workspace_root=workspace_root,
                                socket_label=label):
            # The default server is polled first, so a name present on both keeps the human's
            # session rather than being replaced by a same-named managed one.
            if sess.id in seen:
                continue
            seen.add(sess.id)
            out.append(sess)
    return out


def observe_local(node=None, socket_label=None, workspace_root=None):
    """One tmux server's worth of sessions — the single-server entry point. `observe_sessions`
    is what the screen calls."""
    sockets = (socket_label,) if socket_label is not None else None
    return observe_sessions(node=node, sockets=sockets, workspace_root=workspace_root)
