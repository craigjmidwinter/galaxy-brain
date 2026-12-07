"""The workspace verbs: `fab work`, `fab slots`, `fab slot`, `fab hop`.

The thin executing layer over `workspace.py`, which is pure. Everything that DECIDES lives there
and is tested without a terminal; everything here runs a subprocess or prints. Keeping the seam
in that exact place is what let the layout, the nesting fix, the quoting and the cycle be
verified before a single pane was ever created.
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import observe as observe_mod
from . import workspace as ws

USAGE = """\
fab work — a persistent multi-panel workspace

usage:
  fab work [--reset]            build (or re-enter) the workspace
  fab slots                     show the current layout
  fab slot <id> <session>       point a slot at a session
  fab slot <id> --cmd <argv...> point a slot at any command
  fab slot <id> --cycle a,b,c   set a slot's hop cycle
  fab slot --add <id> [--cmd ...]   add a slot
  fab slot --remove <id>        remove a slot
  fab hop [<id>] [--prev|--set <session>]   move a slot along its cycle

A workspace is a tmux session `fab` composes from SLOTS. A slot shows a session
(interactively — real typing, it is a real attach) or runs any command at all: an editor
on a notes file, a log tail, a shell. `fab` does not know what a note is; it knows a slot
hosts a command.

The layout persists in fab's config, so `fab work` puts your panels back.

Inside the workspace the prefix is C-a, not C-b — the sessions running INSIDE the panels
keep C-b, so your keystrokes reach the agent you are looking at instead of being eaten by
the workspace around it.\
"""


def _run(argv):
    try:
        return subprocess.call(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return 1


def _session_exists(session):
    return _run(["tmux", "has-session", "-t", "=%s" % session]) == 0


def _known_sessions():
    """Every session a slot could point at, from the live observation `fab` already does."""
    try:
        return [o.target or o.name for o in observe_mod.observe()]
    except Exception:
        return []


def cmd_work(args):
    """Build the workspace if it is not there, then enter it."""
    reset = "--reset" in args
    layout = ws.read_layout()
    session = layout.get("session") or ws.DEFAULT_SESSION

    if reset and _session_exists(session):
        _run(["tmux", "kill-session", "-t", "=%s" % session])

    if not _session_exists(session):
        size = _terminal_size()
        for argv in ws.build_commands(layout, *size, fab_bin=_fab_bin()):
            _run(argv)
        if not _session_exists(session):
            sys.stderr.write(
                "fab: could not build the workspace (is tmux installed and on PATH?)\n")
            return 1
        sys.stderr.write("fab: built workspace %r with %d slot(s)\n"
                         % (session, len(layout.get("slots") or ())))

    return _enter(session)


def _fab_bin():
    """The absolute path to this `fab`, for the tmux key bindings.

    tmux's server environment is whatever it was started with, which is regularly not the login
    shell's PATH — so a binding that ran bare `fab` would silently do nothing on exactly the
    machines where the workspace matters most.
    """
    return os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else "fab"


def _terminal_size():
    try:
        size = os.get_terminal_size()
        return (size.columns, size.lines)
    except OSError:
        return (None, None)


def _enter(session):
    """Attach to the workspace, or switch to it when we are already inside tmux.

    The same three-case rule Enter-to-attach uses, and for the same reasons: `tmux attach` inside
    tmux is refused, `switch-client` without `-c` moves somebody else's terminal, and a client we
    cannot name is a client we must not move.
    """
    tmux_env = os.environ.get("TMUX")
    if tmux_env:
        tty = _own_tty()
        if tty:
            return _run_foreground(["tmux", "switch-client", "-c", tty, "-t", "=%s" % session])
        env = dict(os.environ)
        env.pop("TMUX", None)
        return _run_foreground(["tmux", "attach", "-t", "=%s" % session], env=env)
    return _run_foreground(["tmux", "attach", "-t", "=%s" % session])


def _own_tty():
    for fd in (0, 1, 2):
        try:
            return os.ttyname(fd)
        except OSError:
            continue
    return ""


def _run_foreground(argv, env=None):
    """Hand the terminal over; this is interactive, so no output is swallowed."""
    try:
        return subprocess.call(argv, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write("fab: %s\n" % (exc,))
        return 1


def cmd_slots(_args):
    layout = ws.read_layout()
    print("workspace %s (prefix %s)" % (layout["session"], layout["prefix"]))
    for index, slot in enumerate(layout["slots"]):
        if slot["kind"] == ws.SLOT_COMMAND:
            shows = " ".join(slot["command"]) or "-"
        else:
            shows = slot["target"] or "-"
        line = "  pane %d  %-10s %-8s %s" % (index, slot["id"], slot["kind"], shows)
        if slot["cycle"]:
            line += "   cycle: %s" % ",".join(slot["cycle"])
        print(line)
    return 0


def cmd_slot(args):
    """Point a slot at something, or add/remove one. Persists, then repoints the live pane."""
    layout = ws.read_layout()

    if "--add" in args:
        i = args.index("--add")
        if i + 1 >= len(args):
            sys.stderr.write("fab: --add needs a slot id\n")
            return 2
        sid = args[i + 1]
        if ws.slot_by_id(layout, sid) is not None:
            sys.stderr.write("fab: slot %r already exists\n" % sid)
            return 2
        layout["slots"].append({"id": sid, "kind": ws.SLOT_SESSION, "target": "",
                                "socket": "", "command": [], "cycle": [], "size": 0})
        rest = args[i + 2:]
        if rest:
            _apply(layout, sid, rest)
        return _save(layout, "added slot %r — `fab work --reset` to rebuild the panes" % sid)

    if "--remove" in args:
        i = args.index("--remove")
        if i + 1 >= len(args):
            sys.stderr.write("fab: --remove needs a slot id\n")
            return 2
        sid = args[i + 1]
        before = len(layout["slots"])
        layout["slots"] = [s for s in layout["slots"] if s["id"] != sid]
        if len(layout["slots"]) == before:
            sys.stderr.write("fab: no slot %r\n" % sid)
            return 2
        return _save(layout, "removed slot %r — `fab work --reset` to rebuild the panes" % sid)

    if not args:
        sys.stderr.write("fab: slot needs an id\n\n%s\n" % USAGE)
        return 2

    sid, rest = args[0], args[1:]
    if ws.slot_by_id(layout, sid) is None:
        sys.stderr.write("fab: no slot %r (see `fab slots`)\n" % sid)
        return 2
    if not rest:
        sys.stderr.write("fab: slot %r: give a session, --cmd, or --cycle\n" % sid)
        return 2
    problem = _apply(layout, sid, rest)
    if problem:
        sys.stderr.write("fab: %s\n" % problem)
        return 2
    rc = _save(layout, "slot %r updated" % sid)
    _repoint(layout, sid)
    return rc


def _apply(layout, sid, rest):
    """Apply one `slot` mutation. Returns a problem string, or None."""
    slot = ws.slot_by_id(layout, sid)
    if rest[0] == "--cmd":
        if len(rest) < 2:
            return "--cmd needs a command"
        slot["kind"] = ws.SLOT_COMMAND
        slot["command"] = list(rest[1:])
        return None
    if rest[0] == "--cycle":
        if len(rest) < 2:
            return "--cycle needs a comma-separated list"
        slot["cycle"] = [c for c in rest[1].split(",") if c]
        if slot["cycle"] and not slot["target"]:
            slot["target"] = slot["cycle"][0]
        return None
    target = rest[0]
    known = _known_sessions()
    if known and target not in known:
        # A warning, not a refusal: a session that is not running yet is a perfectly reasonable
        # thing to point a slot at, and the pane will pick it up when it starts.
        sys.stderr.write("fab: note: no session named %r is running right now\n" % target)
    slot["kind"] = ws.SLOT_SESSION
    slot["target"] = target
    for obs in _observed():
        if (obs.target or obs.name) == target:
            slot["socket"] = obs.socket
            break
    return None


def _observed():
    try:
        return observe_mod.observe()
    except Exception:
        return []


def cmd_hop(args):
    """Move a slot along its cycle — the fast keystroke, as a command."""
    layout = ws.read_layout()
    delta = -1 if "--prev" in args else 1
    explicit = None
    if "--set" in args:
        i = args.index("--set")
        if i + 1 >= len(args):
            sys.stderr.write("fab: --set needs a session\n")
            return 2
        explicit = args[i + 1]
    positional = [a for a in args if not a.startswith("--")]
    # Default to the LAST slot with a cycle: a workspace has one thing that moves, and making the
    # operator name it every time would defeat the point of a one-keystroke hop.
    sid = positional[0] if positional else _default_hop_slot(layout)
    if not sid:
        sys.stderr.write("fab: no slot has a cycle (see `fab slot <id> --cycle a,b,c`)\n")
        return 2
    slot = ws.slot_by_id(layout, sid)
    if slot is None:
        sys.stderr.write("fab: no slot %r\n" % sid)
        return 2

    target = explicit or ws.next_in_cycle(slot.get("cycle"), slot.get("target"), delta)
    if not target:
        sys.stderr.write("fab: slot %r has no cycle to hop through\n" % sid)
        return 2
    slot["kind"] = ws.SLOT_SESSION
    slot["target"] = target
    for obs in _observed():
        if (obs.target or obs.name) == target:
            slot["socket"] = obs.socket
            break
    ws.write_layout(layout)
    _repoint(layout, sid)
    print("%s -> %s" % (sid, target))
    return 0


def _default_hop_slot(layout):
    for slot in reversed(layout.get("slots") or ()):
        if slot.get("cycle"):
            return slot.get("id")
    return ""


def pane_ids(session):
    """The session's pane IDs in layout order (`%12`), or [].

    QUERIED, never computed. Window and pane numbering are user configuration — the operator's tmux
    sets `pane-base-index 1` — so `session:0.N` addresses a pane that does not exist on their
    machine, which is exactly how the first build produced a one-pane "workspace" with every
    split silently failing. The Nth slot is the Nth pane in tmux's own listing, and a pane id is
    stable for the pane's life, so a hop lands on the panel the operator meant.
    """
    try:
        out = subprocess.run(["tmux", "list-panes", "-t", "=%s" % session, "-F", "#{pane_id}"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return [line.strip() for line in out.stdout.decode("utf-8", "replace").splitlines()
            if line.strip()]


def _repoint(layout, sid):
    """Repoint the live pane, if the workspace is running. Silent when it is not — configuring a
    slot before opening the workspace is normal, not an error."""
    session = layout.get("session") or ws.DEFAULT_SESSION
    if not _session_exists(session):
        return
    index = ws.pane_index(layout, sid)
    panes = pane_ids(session)
    if index is None or index >= len(panes):
        return
    slot = ws.slot_by_id(layout, sid)
    argv = ws.slot_command(slot) if slot else None
    command = ws.respawn_command(panes[index], argv, "slot '%s' has no target yet" % sid)
    if command:
        _run(command)


def _save(layout, message):
    if not ws.write_layout(layout):
        sys.stderr.write("fab: could not save the layout\n")
        return 1
    sys.stderr.write("fab: %s\n" % message)
    return 0


def main(argv):
    verb, args = argv[0], argv[1:]
    if "-h" in args or "--help" in args:
        print(USAGE)
        return 0
    if verb == "work":
        return cmd_work(args)
    if verb == "slots":
        return cmd_slots(args)
    if verb == "slot":
        return cmd_slot(args)
    if verb == "hop":
        return cmd_hop(args)
    sys.stderr.write("fab: unknown workspace verb %r\n" % verb)
    return 2
