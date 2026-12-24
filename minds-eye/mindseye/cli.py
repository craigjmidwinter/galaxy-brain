"""The composer verbs, behind the `eye` binary's grammar.

The thin executing layer over `workspace.py`, which is pure. Everything that DECIDES lives there
and is tested without a terminal; everything here runs a subprocess or prints. Keeping the seam
in that exact place is what let the layout, the nesting fix, the quoting and the cycle be
verified before a single pane was ever created.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys

from . import skein
from . import workspace as ws
from .skein import observe as observe_mod

USAGE = """\
eye — a persistent multi-panel workspace

usage:
  eye [--reset]            build (or re-enter) the workspace
  eye slots                     show the current layout
  eye pin <session>       point a slot at a session
  eye slot <id> --cmd <argv...> point a slot at any command
  eye slot <id> --node <node>   run the slot's session or command on that node (ssh -t)
  eye cycle a,b,c   set a slot's hop cycle
  eye add <id> [--cmd ...]   add a slot
  eye rm <id>        remove a slot
  eye hop [<id>] [--prev|--set <session>]   move a slot along its cycle
  eye pick [<id>] [--list-only] [--all]   choose what a slot shows, from the live agent
                                sessions on the fabric (bound to <prefix> j inside eye);
                                --all also lists shells, unconfirmed and snoozed sessions
  eye pick --switch [--list-only] [--all]   the same list, but go TO the session instead
                                (a remote one opens as <name>@<node> over ssh)
  eye focus <id>                 focus one workspace slot (internal shortcut)
  eye release                   send every borrowed session back to its own
                                session (do this before killing the workspace
                                by hand -- see the warning below)

A workspace is a tmux session `fab` composes from SLOTS. A slot shows a session
(interactively — real typing, it is a real attach) or runs any command at all: an editor
on a notes file, a log tail, a shell. `eye` does not know what a note is; it knows a slot
hosts a command.

The layout persists in fab's config, so `eye` puts your panels back.

fab runs INSIDE tmux as the navigator and DRIVES it. A local session is not re-attached
in the pane, it is MOVED there by tmux -- one layer, your own prefix, no second client.
Enter in `fab agents` switches your client to a session outright, which is lossless.

WARNING: a borrowed pane IS the conversation. `tmux kill-session` on the workspace while
it holds one kills that agent. `eye --reset` releases them first; if you tear the
workspace down by hand, run `eye release` before you do.\
"""


SOCKET_ENV = "MINDSEYE_TMUX_SOCKET"
_SOCKET_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def socket_problem():
    """Why $MINDSEYE_TMUX_SOCKET cannot be used, or "" (unset, or a plain label). A bad value is refused, never
    ignored: ignoring it would send every tmux command to the DEFAULT server, the direction that does harm."""
    sock = os.environ.get(SOCKET_ENV, "")
    if sock and not _SOCKET_OK.match(sock):
        return "%s must be a plain socket label (letters, digits, . _ -), not %r" % (SOCKET_ENV, sock)
    return ""


def tmux_argv(argv):
    """`argv` with `-L <label>` after a leading `tmux` when $MINDSEYE_TMUX_SOCKET names a private server.

    On Windows the PATH only ever holds the real tmux.exe (CreateProcess appends .exe, so a tmux.cmd wrapper is
    skipped), and an environment variable does not move psmux to another server, so a private server can only be
    asked for in the command line. EVERY tmux eye runs goes through here, so they all reach that one server; a call
    that already names a socket (-L, a remote slot's) is left alone. Unset: argv unchanged."""
    sock = os.environ.get(SOCKET_ENV, "")
    if not sock or not argv or re.split(r"[\\/]", str(argv[0]))[-1].lower() not in ("tmux", "tmux.exe"):
        return argv
    if len(argv) > 1 and argv[1] in ("-L", "-S"):
        return argv
    return [argv[0], "-L", sock] + list(argv[1:])


def _run(argv):
    argv = tmux_argv(argv)
    try:
        return subprocess.call(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return 1

def _run_out(argv):
    """`(rc, [lines])` for `argv` — like `_run`, but KEEPS stdout so a command that reports
    what it did (a `-P -F` split) can be read back. stderr is dropped, exactly as `_run`
    drops it."""
    argv = tmux_argv(argv)
    try:
        out = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=5)
    except (OSError, subprocess.SubprocessError):
        return 1, []
    lines = [l.strip() for l in out.stdout.decode("utf-8", "replace").splitlines()
             if l.strip()]
    return out.returncode, lines


def _shell_kind():
    # windows.configure stamps one of these before handing control here. Keeping
    # the default POSIX also lets the pure command tests describe Unix exactly.
    if os.name == "nt" and (os.environ.get("MINDSEYE_TMUX") or os.environ.get("GB_TMUX")):
        return "powershell"
    return "posix"


def _shell_command(argv):
    return ws.shell_command(argv, _shell_kind())


def _server_shell_command(argv):
    command = _shell_command(argv)
    return ws.powershell_invocation(command) if _shell_kind() == "powershell" else command


def _session_pane_option(kind, value):
    """A psmux-safe session option keyed by pane/slot identity."""
    token = str(value or "").encode("utf-8").hex()
    return "@mindseye-%s-%s" % (kind, token)


def _session_exists(session):
    return _run(["tmux", "has-session", "-t", "=%s" % session]) == 0


def _session_has_clients(session):
    """Whether an interactive client is currently looking at ``session``.

    A detached native-Windows workspace is safe to refresh before it is shown.
    An attached one is not: respawning its SSH panes would visibly interrupt the
    operator (or another terminal) merely because somebody ran ``eye`` again.
    """
    return session in _tmux_out(["list-clients", "-F", "#{session_name}"])


def _known_sessions():
    """Every session a slot could point at, from the live observation `fab` already does."""
    try:
        return [o.target or o.name for o in observe_mod.observe()]
    except Exception:
        return []


def _conductor_cmd():
    """What the Conductor pane runs. Overridable, because the chat client is not eye's business."""
    import shutil
    return os.environ.get("PERCH_CONDUCTOR_CMD") or shutil.which("claude") or "claude"


def _which(name):
    """Where a command slot's binary actually is, or "" when it is not installed.

    Two things ride on this and both have bitten. tmux's server environment is whatever it was
    started with and regularly not the login shell's PATH — the same fact `_navigator_bin` exists
    for — so a panel running a bare name fails on exactly the machines where the workspace
    matters most. And the answer for a tool that is genuinely absent has to be one legible line
    in that panel, never a broken build: `resolve_argv` turns the "" into the note.

    Resolution happens at BUILD time and never lands in the layout file. An absolute path in
    saved config is a path that goes stale the first time an install moves, and a panel is a bad
    place to discover that. An operator who wants a specific binary says so the ordinary way:
    `eye slot notes --cmd /path/to/it`.
    """
    import shutil
    return shutil.which(name) or ""


def _agent_pane(session):
    """The pane of `session` running the chat client, or "". A bare shell is not it."""
    for line in _tmux_out(["list-panes", "-s", "-t", "=%s" % session, "-F",
                           "#{pane_id} #{pane_current_command}"]):
        bits = line.split()
        if len(bits) >= 2 and (bits[1][:1].isdigit() or bits[1] in ("claude", "node")):
            return bits[0]
    return ""


def _conductor_labelled_anywhere():
    """True if ANY pane on the server already carries `@cc_role=conductor`."""
    for line in _tmux_out(["list-panes", "-a", "-F", "#{pane_id} #{@cc_role}"]):
        bits = line.split()
        if len(bits) >= 2 and bits[1] == "conductor":
            return True
    return False


def _label_conductor(pane):
    """Stamp `@cc_role=conductor` on one pane.

    cockpitd's doorbell — the `cockpit-event: drain` line it types at the Conductor — resolves
    that pane by searching this label across the WHOLE server, not by session name. It has to:
    eye borrows the Conductor's pane into the workspace with `join-pane`, and a tmux pane
    option travels with the pane while the session name stays behind with the placeholder shell.
    The label is the one identifier that survives the borrow, so whoever creates the pane owes it
    one — an unlabelled Conductor is a doorbell nobody hears.
    """
    if not pane:
        return False
    return _run(["tmux", "set-option", "-p", "-t", pane, "@cc_role", "conductor"]) == 0


def _ensure_conductor(layout):
    """Create the Conductor session if the pinned slot wants it and it is not there.

    eye arranges panes; it does not normally start agents. This is the one exception, and it
    is deliberate: an empty pinned slot is not a cosmetic gap, it is the absence of the
    Conductor, and the fabric fills that absence badly. On 2026-08-19 the old cockpit home TUI
    kept `@cc_role=conductor` on its own single pane while that pane mirrored a project session
    over a nested `tmux attach`; 347 doorbell nudges addressed to the Conductor were typed into
    the willow-toolbox composer instead. A Conductor that exists by default is the structural
    fix — there is no pane to mislabel when the real one is present.

    Creates DETACHED and only when absent, so it never disturbs a live conversation.
    """
    slot = ws.slot_by_id(layout, "pinned")
    if slot is None or slot.get("kind") != ws.SLOT_SESSION:
        return False
    target = (slot.get("target") or "").strip()
    if target != ws.DEFAULT_CONDUCTOR:
        return False
    local_node = observe_mod.local_node_name()
    if slot.get("node") and slot.get("node") != local_node:
        return False
    if _session_exists(target):
        # A Conductor that predates the label, or one whose pane was rebuilt, is still the
        # Director and still needs the doorbell to find it. Only ever ADD, never move: a pane
        # carrying the label ANYWHERE on the server is the Director — borrowed into this
        # workspace, most likely — and a second label is how the doorbell picks the wrong one.
        if not _conductor_labelled_anywhere():
            _label_conductor(_agent_pane(target))
        return False
    _run(["tmux", "new-session", "-d", "-s", target,
          "-c", os.path.expanduser("~/workspace"), _conductor_cmd()])
    if _session_exists(target):
        _label_conductor(next(iter(_tmux_out(["list-panes", "-t", target, "-F", "#{pane_id}"])),
                              ""))
        sys.stderr.write("eye: started the %r session (nothing was listening for the "
                         "Conductor)\n" % target)
        return True
    sys.stderr.write("eye: could not start %r — the pinned panel will be empty\n" % target)
    return False


def cmd_work(args):
    """Build the workspace if it is not there, then enter it."""
    reset = "--reset" in args
    layout = ws.read_layout()
    session = layout.get("session") or ws.DEFAULT_SESSION
    _ensure_conductor(layout)

    if reset and _session_exists(session):
        # RELEASE BEFORE KILLING. A borrowed pane is the REAL conversation, moved — so killing the
        # workspace while it holds one kills the agent with it. Measured: `kill-session` on a
        # workspace holding a borrowed pane left the source session alive but the `claude` process
        # DEAD, which is a destroyed conversation, not a lost layout. Every teardown path fab
        # controls sends borrowed panes home first.
        released, stranded = release_all(session)
        if stranded:
            # REFUSE, DO NOT PROCEED. The kill is the irreversible step and this is the one
            # signal that says it must not happen: a stranded pane's home session is gone, so
            # the workspace is the only place that conversation still exists. Rebuilding the
            # layout is worth nothing next to that, so eye keeps the workspace it has and says
            # why. CONTRACT §2.2 — release BEFORE any teardown eye performs; a release that did
            # not take has not satisfied it.
            sys.stderr.write(
                "eye: refusing to rebuild %r — %d borrowed pane%s could not be sent home\n"
                "       (released %d). Killing the workspace now would destroy %s: %s home\n"
                "       session is gone, so this workspace is the only place %s still exists.\n"
                "       Move the pane where you want it, or start that session again and run\n"
                "       `eye release`, then retry.\n"
                % (session, stranded, "" if stranded == 1 else "s", released,
                   "a live conversation" if stranded == 1 else "live conversations",
                   "its" if stranded == 1 else "their", "it" if stranded == 1 else "they"))
            return 1
        _run(["tmux", "kill-session", "-t", "=%s" % session])

    built_now = False
    if not _session_exists(session):
        # Derive a prefix that does not collide with the sessions inside the panels. The operator's
        # server-global prefix is C-a, the value this module used to hardcode — so the workspace
        # would have eaten the very key they press to talk to the agent in the panel.
        # And the sessions inside are not all on this server: a REMOTE slot nests the far host's
        # tmux, with the far host's prefix (perch on the Mac, 2026-10-27: every slot is fabric,
        # whose prefix is C-b, so avoiding only the Mac's C-a picked the remote sessions' key).
        inner = ws.inner_prefixes(layout, observe_mod.local_node_name(), _inner_prefix(),
                                  _remote_prefix)
        layout["prefix"] = ws.choose_prefix(inner, layout.get("prefix_preferred", ""))
        if layout["prefix"] in inner:
            sys.stderr.write(
                "eye: the workspace prefix %s is also the prefix of a session inside it (%s);\n"
                "       that session's own prefix keys will reach the workspace, not it.\n"
                "       Set `prefix_preferred` in the layout to a key none of them use, then\n"
                "       `eye --reset`: the prefix is chosen only when the workspace is built.\n"
                % (layout["prefix"], ", ".join(sorted(inner))))
        size = _terminal_size()
        # NO NAVIGATOR COMMAND FOR A LAYOUT THAT HAS NO NAVIGATOR. `build_commands` decides the
        # pane from the layout's own flag, so this is belt and braces rather than the mechanism —
        # but resolving `fab` on PATH to hand it to a pane nobody is going to build is work with
        # nowhere to land, and passing it would suggest the flag lives here.
        navigator = ws.has_navigator(layout)
        for argv in ws.build_commands(layout, *size, fab_bin=_navigator_bin(),
                                      navigator_cmd=_fab_cmd() if navigator else "",
                                      local_node=observe_mod.local_node_name(),
                                      operator_prefix=_inner_prefix(), resolve=_which,
                                      shell=_shell_kind(), tmux_version=_tmux_version()):
            _run(argv)
        # The panes exist but the joined ones are empty placeholders; fill them now that there is
        # something to join INTO.
        for slot in layout.get("slots") or ():
            _repoint(layout, slot.get("id"))
        _size_navigator(session, layout)
        title_panes(layout, session)
        if not _session_exists(session):
            sys.stderr.write(
                "eye: could not build the workspace (is tmux installed and on PATH?)\n")
            return 1
        # THE PREFIX IS FIXED HERE, at build. A nested host that changes its own prefix later
        # (fabric, say) collides again until the workspace is rebuilt, so the line says how.
        sys.stderr.write("eye: built workspace %r with %d slot(s), prefix %s\n"
                         "       (chosen now, against the sessions inside; if one of their\n"
                         "       hosts changes its prefix, run `eye --reset` to choose again)\n"
                         % (session, len(layout.get("slots") or ()), layout["prefix"]))
        built_now = True

    # Laptop sleep or a network change can leave psmux's PowerShell wrapper
    # alive after its nested SSH client has exited.  Reattaching to that
    # detached workspace used to show "[conductor exited]" until every remote
    # pane was manually repointed.  On reopen, refresh remote session slots
    # before attaching.  Fresh builds already performed the same repoints, and
    # an attached workspace is deliberately left untouched.
    if (_shell_kind() == "powershell" and not built_now and
            not _session_has_clients(session)):
        local_node = observe_mod.local_node_name()
        for slot in layout.get("slots") or ():
            if (slot.get("kind") == ws.SLOT_SESSION and slot.get("target") and
                    not ws.is_local_session_slot(slot, local_node)):
                _repoint(layout, slot.get("id"))

    return _enter(session)


def _fab_cmd():
    """What the navigator pane runs: skein's `fab`, NOT eye.

    The navigator is the generic fabric client; eye only arranges the panes around it. Resolved
    from PATH, or `FAB_BIN` when it lives somewhere unusual — and falling back to the bare name so
    the pane shows a legible "command not found" rather than an empty panel if skein is absent.
    """
    return (os.environ.get("FAB_BIN") or shutil.which("fab") or
            shutil.which("fab.cmd") or shutil.which("gb") or shutil.which("gb.cmd") or "fab")


_TMUX_VERSION = {}


def _tmux_version():
    """The text of `tmux -V` (or psmux's), once per process; "" when it cannot be read. workspace.split_size
    picks the split-size spelling by it."""
    if "v" not in _TMUX_VERSION:
        rc, lines = _run_out(["tmux", "-V"])
        _TMUX_VERSION["v"] = lines[0] if rc == 0 and lines else ""
    return _TMUX_VERSION["v"]


def _eye_bin():
    """This eye binary's absolute path, for commands tmux will run later in its own
    environment — which is regularly not the login shell's PATH."""
    if os.name == "nt":
        return shutil.which("eye") or shutil.which("eye.cmd") or "eye.cmd"
    return os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else "eye"


def _navigator_bin():
    """The absolute path to the `eye` binary, for the tmux key bindings.

    tmux's server environment is whatever it was started with, which is regularly not the login
    shell's PATH — so a binding that ran bare `fab` would silently do nothing on exactly the
    machines where the workspace matters most.
    """
    return _eye_bin()


def _inner_prefix():
    """The prefix the sessions inside the panels will use — tmux's server-global setting, since a
    nested attach inherits it. "" when tmux cannot be asked, which `choose_prefix` treats as
    unknown and falls back from."""
    try:
        out = subprocess.run(tmux_argv(["tmux", "show-options", "-g", "prefix"]),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    if out.returncode != 0:
        return ""
    parts = out.stdout.decode("utf-8", "replace").split()
    return parts[1] if len(parts) > 1 else ""


_REMOTE_PREFIX = {}


def _remote_prefix(node, socket=""):
    """The prefix of the tmux server a remote slot attaches to, asked over the same ssh the slot
    uses. "" when it cannot be asked, which `inner_prefixes` reads as tmux's default. BatchMode
    so a missing key fails instead of prompting; one ask per (node, socket) per run."""
    key = (node, socket)
    if key not in _REMOTE_PREFIX:
        host = _host_for(node)
        found = ""
        inner = ["tmux"] + (["-L", socket] if socket else []) + ["show-options", "-g", "prefix"]
        # The socket label comes off the bus with the session. One that is not a plain name
        # (`ws.REMOTE_SOCKET_RE`) is never put into a command for the far host: nothing is
        # asked, and the prefix is unknown.
        plain = not socket or (isinstance(socket, str) and ws.REMOTE_SOCKET_RE.fullmatch(socket))
        argv = ws._no_double_quote(_ssh_batch_argv(
            host, " ".join(ws._remote_quote(part) for part in inner))) if host and plain else None
        if argv:
            try:
                out = subprocess.run(
                    argv,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
                parts = out.stdout.decode("utf-8", "replace").split() if out.returncode == 0 else []
                found = parts[1] if len(parts) > 1 and parts[0] == "prefix" else ""
            except (OSError, subprocess.SubprocessError):
                found = ""
        _REMOTE_PREFIX[key] = found
    return _REMOTE_PREFIX[key]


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
        if os.name == "nt":
            return _run_foreground(["tmux", "switch-client", "-t", "=%s" % session])
        tty = _client_tty()
        if tty:
            return _run_foreground(["tmux", "switch-client", "-c", tty, "-t", "=%s" % session])
        env = dict(os.environ)
        env.pop("TMUX", None)
        return _attach_then_reset(session, env=env)
    return _attach_then_reset(session)


def _attach_then_reset(session, env=None):
    """`tmux attach`, then put the terminal's modes back however the client ended.

    The client turns on mouse reporting in the terminal it runs in, and only a client that
    exits cleanly turns it off again. Measured on the Windows machine, 2026-10-03: after a clean detach a
    mouse sweep sent nothing to the next reader; after the client was killed, 23 of 23 moves
    reached it as `ESC[<35;x;yM`. A killed client (closed from outside, lost after sleep) left
    the terminal typing junk into whatever ran next in that tab.

    ON WINDOWS THE STUCK STATE IS THE CONSOLE'S INPUT MODE, which belongs to the console, not
    the process: the killed client left stdin at `0x98` (mouse input, no line/echo) where it
    found `0x1f7`. Writing DECRST alone changed nothing (23 of 23 again); putting the mode back
    gave 0. So the input mode is saved before the attach and restored after (termios is the
    same thing on POSIX), and the DECRST is still written for a terminal that holds the mode
    itself. By the time `attach` returns nothing here wants mouse reports, so this is always
    right.
    """
    saved = _save_input_mode()
    rc = _run_foreground(["tmux", "attach", "-t", "=%s" % session], env=env)
    _restore_input_mode(saved)
    _reset_terminal()
    return rc


def _console_kernel32():
    """This module's own kernel32 with the console calls' prototypes declared. Never ctypes' shared,
    process-wide loader instance: undeclared, GetStdHandle's HANDLE comes back as a C int (truncated on
    64-bit), and its prototypes are process-wide state another module could change."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetStdHandle.restype = wintypes.HANDLE
    k32.GetStdHandle.argtypes = [wintypes.DWORD]
    k32.GetConsoleMode.restype = wintypes.BOOL
    k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.SetConsoleMode.restype = wintypes.BOOL
    k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    return k32


def _save_input_mode():
    """This terminal's input mode (Windows console mode, or termios), or None."""
    try:
        if not sys.stdin.isatty():
            return None
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel32 = _console_kernel32()
            handle = kernel32.GetStdHandle(wintypes.DWORD(-10).value)   # STD_INPUT_HANDLE
            mode = wintypes.DWORD()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                return ("nt", handle, mode.value)
            return None
        import termios
        return ("posix", sys.stdin.fileno(), termios.tcgetattr(sys.stdin.fileno()))
    except Exception:  # best effort, and termios.error is not an OSError
        return None


def _restore_input_mode(saved):
    if not saved:
        return
    try:
        if saved[0] == "nt":
            _console_kernel32().SetConsoleMode(saved[1], saved[2])
        else:
            import termios
            termios.tcsetattr(saved[1], termios.TCSADRAIN, saved[2])
    except Exception:  # best effort: a terminal that is gone has nothing to restore
        pass


def _reset_terminal():
    """Write `ws.RESET_MODES` to this process's terminal, if it has one."""
    try:
        if not sys.stdout.isatty():
            return
    except (AttributeError, ValueError):
        return
    restore = None
    if os.name == "nt":
        # A console only interprets the sequences with VT processing on, which Python does not
        # turn on. Without it they would be PRINTED, not obeyed. The mode is restored after.
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = _console_kernel32()
            handle = kernel32.GetStdHandle(wintypes.DWORD(-11).value)   # STD_OUTPUT_HANDLE
            mode = wintypes.DWORD()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
                restore = (kernel32, handle, mode.value)
        except (AttributeError, OSError, ImportError):
            pass
    try:
        sys.stdout.write("".join("\x1b[?%sl" % m for m in ws.RESET_MODES) + "\x1b[?25h")
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    if restore:
        kernel32, handle, mode = restore
        kernel32.SetConsoleMode(handle, mode)


def _client_tty():
    """The tty of the tmux CLIENT this process runs under, or "".

    `switch-client -c` takes a CLIENT's tty. From inside a pane our own stdio is the pane's pty
    (`/dev/pts/N`), which on tmux 3.4 is refused ("can't find client"), so the tty is asked of
    tmux (`#{client_tty}`), and only a tty `list-clients` really lists is used: a client we
    cannot name is a client we must not move. Our own tty still counts when it IS a client's
    (a tmux that reports it that way).
    """
    clients = set(_tmux_out(["list-clients", "-F", "#{client_tty}"]))
    for candidate in (_tmux_out(["display-message", "-p", "#{client_tty}"]) or [""])[:1] + [_own_tty()]:
        if candidate and candidate in clients:
            return candidate
    return ""


def _own_tty():
    for fd in (0, 1, 2):
        try:
            return os.ttyname(fd)
        except OSError:
            continue
    return ""


def _run_foreground(argv, env=None):
    """Hand the terminal over; this is interactive, so no output is swallowed."""
    argv = tmux_argv(argv)
    try:
        return subprocess.call(argv, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write("eye: %s\n" % (exc,))
        return 1


def cmd_slots(_args):
    layout = ws.read_layout()
    # The navigator is said out loud only when it is ABSENT. A missing pane that nothing mentions
    # reads as a build that failed; a pane that is simply there needs no announcement.
    print("workspace %s (prefix %s)%s" % (ws.shown(layout["session"]), ws.shown(layout["prefix"]),
                                          "" if ws.has_navigator(layout) else "  no navigator"))
    for index, slot in enumerate(layout["slots"]):
        if slot["kind"] == ws.SLOT_COMMAND:
            shows = " ".join(slot["command"]) or "-"
        else:
            shows = slot["target"] or "-"
        line = "  pane %d  %-10s %-8s %s" % (index, slot["id"], slot["kind"], shows)
        if slot["cycle"]:
            line += "   cycle: %s" % ",".join(slot["cycle"])
        if slot.get("stack"):
            # Said out loud, because a panel that is half the height of the one beside it looks
            # like a resize accident until you know it was asked for.
            line += "   stacked: %d%% above %s" % (slot["stack"]["size"], slot["stack"]["over"])
        print(ws.shown(line))
    return 0


def cmd_slot(args):
    """Point a slot at something, or add/remove one. Persists, then repoints the live pane."""
    layout = ws.read_layout()

    if "--add" in args:
        i = args.index("--add")
        if i + 1 >= len(args):
            sys.stderr.write("eye: --add needs a slot id\n")
            return 2
        sid = args[i + 1]
        if ws.slot_by_id(layout, sid) is not None:
            sys.stderr.write("eye: slot %r already exists\n" % sid)
            return 2
        layout["slots"].append({"id": sid, "kind": ws.SLOT_SESSION, "target": "",
                                "socket": "", "command": [], "cycle": [], "size": 0})
        rest = args[i + 2:]
        if rest:
            _apply(layout, sid, rest)
        return _save(layout, "added slot %r — `eye --reset` to rebuild the panes" % sid)

    if "--remove" in args:
        i = args.index("--remove")
        if i + 1 >= len(args):
            sys.stderr.write("eye: --remove needs a slot id\n")
            return 2
        sid = args[i + 1]
        before = len(layout["slots"])
        layout["slots"] = [s for s in layout["slots"] if s["id"] != sid]
        if len(layout["slots"]) == before:
            sys.stderr.write("eye: no slot %r\n" % sid)
            return 2
        return _save(layout, "removed slot %r — `eye --reset` to rebuild the panes" % sid)

    if not args:
        sys.stderr.write("eye: slot needs an id\n\n%s\n" % USAGE)
        return 2

    sid, rest = args[0], args[1:]
    if ws.slot_by_id(layout, sid) is None:
        sys.stderr.write("eye: no slot %r (see `eye slots`)\n" % sid)
        return 2
    if not rest:
        sys.stderr.write("eye: slot %r: give a session, --cmd, or --cycle\n" % sid)
        return 2
    problem = _apply(layout, sid, rest)
    if problem:
        sys.stderr.write("eye: %s\n" % problem)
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
    if rest[0] == "--node":
        # Where the slot's session or command lives. A command slot on another node runs there
        # over `ssh -t` (workspace.slot_command); "" or this machine's name means here.
        if len(rest) < 2:
            return "--node needs a node name (or '' for this machine)"
        slot["node"] = rest[1]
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
        sys.stderr.write("eye: note: no session named %r is running right now\n" % target)
    slot["kind"] = ws.SLOT_SESSION
    slot["target"] = target
    for obs in _observed():
        if (obs.target or obs.name) == target:
            slot["socket"] = obs.socket
            slot["node"] = obs.node       # decides join-pane (local) vs ssh -t (remote)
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
    consumed = set()
    if "--set" in args:
        i = args.index("--set")
        if i + 1 >= len(args):
            sys.stderr.write("eye: --set needs a session\n")
            return 2
        explicit = args[i + 1]
        # `--set`'s VALUE IS NOT A POSITIONAL. It read as one, so `eye hop --set orchard`
        # took `orchard` for the slot id, found no slot by that name and never reached the
        # slot the operator meant. Measured on the operator's machine today.
        consumed.add(i + 1)
    positional = [a for i, a in enumerate(args)
                  if not a.startswith("--") and i not in consumed]
    # Default to the LAST slot with a cycle: a workspace has one thing that moves, and making the
    # operator name it every time would defeat the point of a one-keystroke hop.
    sid = positional[0] if positional else _default_hop_slot(layout)
    if not sid:
        sys.stderr.write("eye: no slot has a cycle (see `eye cycle a,b,c`)\n")
        return 2
    slot = ws.slot_by_id(layout, sid)
    if slot is None:
        sys.stderr.write("eye: no slot %r\n" % sid)
        return 2

    target = explicit or ws.next_in_cycle(slot.get("cycle"), slot.get("target"), delta)
    if not target:
        sys.stderr.write("eye: slot %r has no cycle to hop through\n" % sid)
        return 2
    slot["kind"] = ws.SLOT_SESSION
    slot["target"] = target
    for obs in _observed():
        if (obs.target or obs.name) == target:
            slot["socket"] = obs.socket
            slot["node"] = obs.node
            break
    ws.write_layout(layout)
    _repoint(layout, sid)
    print("%s -> %s" % (ws.shown(sid), ws.shown(target)))
    return 0


#: The slot `eye hop` and `eye pick` move when nobody names one.
DEFAULT_HOP_SLOT = "hop"


def _default_hop_slot(layout):
    """Which slot moves when the operator does not say. A workspace has one thing that moves, and
    making them name it every time would defeat the point of a one-keystroke hop.

    The last slot with a cycle, because a cycle is the operator SAYING which panel moves. Failing
    that the slot named `hop`, which the default layout provides and which `eye pick` and
    `eye hop --set` need even on a layout where no cycle has ever been configured — "send this
    panel somewhere specific" is a perfectly reasonable thing to want before you have decided
    what it should cycle through.
    """
    for slot in reversed(layout.get("slots") or ()):
        if slot.get("cycle"):
            return slot.get("id")
    if ws.slot_by_id(layout, DEFAULT_HOP_SLOT) is not None:
        return DEFAULT_HOP_SLOT
    return ""


def _pick_in_pane(layout, sid, session="", argv=None, show_all=False):
    """Open the picker in a temporary pane, and return as soon as it is running.

    `session` and `argv` default to the workspace and `eye pick <sid>`; `eye pick --switch
    --pane` passes the session the key was pressed in and its own argv instead.

    THE PANE IS FOUND BY DIFFERENCE, not by position. `split-window` does not report the id it
    created in a form this can rely on across implementations, and addressing the new pane by
    index would repeat the `pane-base-index` mistake `pane_ids` exists to document. So the ids
    are listed before and after and the new one is whatever appeared — which is also the only
    method that stays correct if the split lands somewhere unexpected.

    IT DOES NOT WAIT. The picker reads a line from its own pane; blocking here would hold the
    key binding's `run-shell` open for as long as the operator takes to choose, and tmux runs
    those on its command queue. Spawn and return.

    Failure is a refusal rather than a mess: if the split produced no pane there is nothing to
    respawn, and leaving a bare shell pane behind would be worse than saying so.
    """
    session = session or layout.get("session") or ws.DEFAULT_SESSION
    shell = _shell_kind()
    before = set(pane_ids(session))
    # Take the pane id the split ITSELF reports (`-P -F`), not a before/after `pane_ids` diff.
    # psmux creates the pane on its command queue, and a `run-shell` caller's immediately-
    # following `list-panes` races that queue and comes back WITHOUT it — which read as "the
    # picker pane was not created" though the pane was there (measured on eye, 2026-10-20: the
    # split printed `%26 eye` and the pane existed). `-P` returns the id atomically; the diff
    # stays as the fallback for a substrate that reports nothing.
    rc, reported = _run_out(ws.pick_pane_split(session, printed=True))
    target = _parse_split_pane(reported, session)
    if target is None:
        if rc != 0:
            sys.stderr.write("eye: could not open a pane for the picker\n")
            return 1
        after = [p for p in pane_ids(session) if p not in before]
        if not after:
            sys.stderr.write("eye: the picker pane was not created\n")
            return 1
        target = _qualified_pane(session, after[-1])
    argv = argv or [_eye_bin(), "pick", sid] + (["--all"] if show_all else [])
    command = ws.pick_pane_respawn(target, argv, shell=shell)
    if command is None or _run(command) != 0:
        # Do not leave a stray shell sitting in the operator's workspace.
        _run(["tmux", "kill-pane", "-t", target])
        sys.stderr.write("eye: could not start the picker in its pane\n")
        return 1
    # Zoomed LAST, so a failure above leaves a small pane rather than a full-window one the
    # operator has to work out how to dismiss. Best-effort: a substrate without zoom still gets
    # a working picker, just a short one.
    _run(ws.zoom_pane_command(target))
    return 0


def _parse_split_pane(lines, session):
    """The qualified pane target a `-P -F` split reported (`<id> <session> <win>.<pane>`), or
    None when it reported nothing. Named in FULL — `=<session>:<win>.<pane>` — because a bare
    psmux pane id is ambiguous across sessions (see `_qualified_pane`); the session the split
    reports wins over the one asked for, since that is where the pane landed."""
    for line in lines:
        parts = line.split()
        if not parts or not parts[0].startswith("%"):
            continue
        where = parts[1] if len(parts) > 1 else session
        if len(parts) > 2:
            return "=%s:%s" % (where, parts[2])
        return _qualified_pane(where, parts[0])
    return None


def _qualified_pane(session, pane):
    """`=<session>:<window>.<pane>` for a pane id, or the id itself when tmux cannot say.

    psmux numbers panes per SERVER and runs one server per session, so the same `%3` exists in
    several sessions at once (`psmux: ambiguous pane id %3: present in sessions eye, jt-a`,
    measured 2026-10-02) and a bare id resolves wherever the caller happens to be. The session
    the picker opens in is no longer always the workspace, so its pane is named in full.
    """
    for line in _tmux_out(["list-panes", "-s", "-t", "=%s" % session, "-F",
                           "#{pane_id} #{window_index}.#{pane_index}"]):
        parts = line.split()
        if len(parts) == 2 and parts[0] == pane:
            return "=%s:%s" % (session, parts[1])
    return pane


def pane_ids(session):
    """The session's pane IDs in layout order (`%12`), or [].

    QUERIED, never computed. Window and pane numbering are user configuration — the operator's tmux
    sets `pane-base-index 1` — so `session:0.N` addresses a pane that does not exist on their
    machine, which is exactly how the first build produced a one-pane "workspace" with every
    split silently failing. The Nth slot is the Nth pane in tmux's own listing, and a pane id is
    stable for the pane's life, so a hop lands on the panel the operator meant.
    """
    try:
        out = subprocess.run(tmux_argv(["tmux", "list-panes", "-t", "=%s" % session, "-F", "#{pane_id}"]),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return [line.strip() for line in out.stdout.decode("utf-8", "replace").splitlines()
            if line.strip()]


def _tmux_out(argv):
    """tmux stdout as a list of lines, or []."""
    try:
        out = subprocess.run(tmux_argv(["tmux"] + argv), stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return [l.strip() for l in out.stdout.decode("utf-8", "replace").splitlines() if l.strip()]


def _session_pane(session, prefer_window=""):
    """`(pane_id, window_name, window_index, window_count, pane_count)` for the pane worth
    borrowing from `session`.

    NOT simply the active pane. A session's active window is whichever was touched last, which in
    a freshly built session is the one created last — measured: borrowing "the active pane" of a
    session shaped like the operator's took the `server` window instead of the conversation. So the
    caller passes the window the OBSERVER found an agent in (`prefer_window`), and only failing
    that does this fall back to the active pane. Getting this wrong borrows the wrong panel and
    is invisible until you look at it.
    """
    rows = _tmux_out(["list-panes", "-s", "-t", "=%s" % session, "-F",
                      "#{pane_active} #{pane_id} #{window_name} #{window_index} "
                      "#{window_panes}"])
    windows = len(_tmux_out(["list-windows", "-t", "=%s" % session, "-F", "#{window_id}"]))
    parsed = []
    for row in rows:
        parts = row.split(None, 4)
        if len(parts) >= 5:
            parsed.append(parts)
    if prefer_window:
        for parts in parsed:
            if parts[2] == prefer_window or parts[3] == str(prefer_window):
                return (parts[1], parts[2], parts[3], windows, int(parts[4] or 1))
    for parts in parsed:
        if parts[0] == "1":
            return (parts[1], parts[2], parts[3], windows, int(parts[4] or 1))
    if parsed:
        parts = parsed[0]
        return (parts[1], parts[2], parts[3], windows, int(parts[4] or 1))
    return ("", "", "", windows, 0)


def _agent_window(target):
    """The window name the observer saw an agent running in, or "". This is what makes the borrow
    land on the conversation rather than on whatever window was touched last."""
    for obs in _observed():
        if (obs.target or obs.name) != target:
            continue
        for entry in (obs.windows or ()):
            if len(entry) >= 3 and entry[2] in ("claude", "codex"):
                return str(entry[1] or "")
        break
    return ""


def _pane_opt(pane, current, legacy):
    """One pane option, current name first, legacy name as the fallback.

    The whole option set is read this way during the `@perch` -> `@mindseye` migration, so a
    pane borrowed by an older build is still recognised as ours. Reading the two independently
    per option would let a half-stamped pane answer from two different eras; every caller here
    reads the trio together and takes the era that answered first.
    """
    value = (_tmux_out(["show-options", "-p", "-t", pane, "-v", current]) or [""])[0]
    if value:
        return value
    return (_tmux_out(["show-options", "-p", "-t", pane, "-v", legacy]) or [""])[0]


def _pane_home(pane):
    """The provenance recorded on a borrowed pane, or None if it is not one of ours."""
    session = _pane_opt(pane, ws.HOME_SESSION_OPT, ws.LEGACY_HOME_SESSION_OPT)
    if not session:
        owner = (_tmux_out(["display-message", "-p", "-t", pane,
                            "#{session_name}"]) or [""])[0]
        if owner:
            values = []
            for kind in ("home-session", "home-window", "home-index"):
                values.append((_tmux_out(["show-options", "-t", "=%s" % owner, "-v",
                                          _session_pane_option(kind, pane)]) or [""])[0])
            if values[0]:
                return tuple(values)
        return None
    # SAME ERA FOR ALL THREE. If the pane answered on the current name, read window and index
    # from the current names too — mixing a current session with a legacy window is how a pane
    # gets sent to a window that belonged to a different borrow.
    current_era = bool((_tmux_out(["show-options", "-p", "-t", pane, "-v",
                                   ws.HOME_SESSION_OPT]) or [""])[0])
    window_opt, index_opt = ((ws.HOME_WINDOW_OPT, ws.HOME_INDEX_OPT) if current_era
                             else (ws.LEGACY_HOME_WINDOW_OPT, ws.LEGACY_HOME_INDEX_OPT))
    window = (_tmux_out(["show-options", "-p", "-t", pane, "-v", window_opt]) or [""])[0]
    index = (_tmux_out(["show-options", "-p", "-t", pane, "-v", index_opt]) or [""])[0]
    return (session, window, index)


#: What `_release` answers. Three states, not two, because "we tried and it did not work" is a
#: different thing from both success and "not ours" — and the caller that gets them confused
#: kills a live agent. See `_release`.
RELEASED = "home"
STRANDED = "stranded"
NOT_OURS = ""


def _release(pane):
    """Send a borrowed pane home. Answers RELEASED, STRANDED or NOT_OURS.

    THREE ANSWERS, AND THE MIDDLE ONE IS THE POINT. `break-pane` fails when the home session was
    killed while its pane was out on loan — and that pane is then the ONLY copy of that
    conversation, sitting in a workspace somebody is about to tear down. Both wrong readings of
    that state destroy it:

      * called RELEASED, the count is a lie in the flattering direction and `--reset` kills the
        workspace on the strength of it;
      * called NOT_OURS, `_retire` runs `kill-pane` on a live agent (CONTRACT §2.1).

    So a failed move keeps the pane's provenance and says STRANDED, which is recoverable: the
    pane still knows where it came from, and `eye release` really does retry. Clearing the
    options after a failed move was the actual bug here — it turned a doubled panel into a pane
    nothing on the machine could ever send home (CONTRACT §2.4).
    """
    owner = (_tmux_out(["display-message", "-p", "-t", pane,
                        "#{session_name}"]) or [""])[0]
    home = _pane_home(pane)
    if not home:
        return NOT_OURS
    command = ws.release_command(pane, *home)
    if not command or _run(command) != 0:
        return STRANDED
    # CLEAR THE PROVENANCE. A pane that has gone home is not borrowed, and leaving the options set
    # makes it look borrowed forever: `release_all` would try to move it again, and anyone reading
    # `@perch-home-session` to see what is out on loan would be told a session is in a workspace
    # that no longer exists. The options are eye's own, so unsetting them is eye's job.
    # ONLY ON SUCCESS, for the reason in the docstring.
    # BOTH NAMESPACES. Unsetting only one leaves the pane looking borrowed to whichever build
    # reads the other, which is the same "looks borrowed forever" bug in a new coat.
    for current, legacy in ws.HOME_OPTS:
        _run(["tmux", "set-option", "-p", "-u", "-t", pane, current])
        _run(["tmux", "set-option", "-p", "-u", "-t", pane, legacy])
    if owner:
        for kind in ("home-session", "home-window", "home-index"):
            _run(["tmux", "set-option", "-u", "-t", "=%s" % owner,
                  _session_pane_option(kind, pane)])
    return RELEASED


def title_panes(layout, session):
    """Name each pane after its SLOT, so the border says what the panel IS.

    The operator's first run showed `2 cat` and `3 cat` — the placeholder command leaking into the UI.
    A pane's title is set from the layout: the navigator is named, and a slot shows its target
    once it has one and its own id until then. Resolved by pane ID, never by index
    (CONTRACT §3.2).
    """
    panes = pane_ids(session)
    if not panes:
        return
    slots = layout.get("slots") or []
    # The label goes in a PANE OPTION, not in the pane title. A borrowed agent pane owns its
    # title — Claude Code rewrites it as the conversation moves — so a title eye set would be
    # overwritten within seconds and the panel would go unnamed again. The option is ours and
    # nothing else touches it; the border format composes the two.
    if len(panes) > len(slots):
        _run(["tmux", "set-option", "-p", "-t", panes[0], ws.LABEL_OPT, "navigator"])
        _run(["tmux", "set-option", "-p", "-t", panes[0], ws.LEGACY_LABEL_OPT, "navigator"])
    for slot in slots:
        pane = _slot_pane(layout, session, slot.get("id"))
        if not pane:
            continue
        label = slot.get("target") or slot.get("id") or "slot"
        if slot.get("kind") == ws.SLOT_COMMAND and slot.get("command"):
            label = "%s: %s" % (slot.get("id"), os.path.basename(slot["command"][0]))
        label = ws.shown(label, 64)      # drawn in the pane border; a target is a name off the bus
        labelled = _run(["tmux", "set-option", "-p", "-t", pane, ws.LABEL_OPT, label]) == 0
        _run(["tmux", "set-option", "-p", "-t", pane, ws.LEGACY_LABEL_OPT, label])
        if not labelled:
            # psmux 3.3.8 supports pane titles but not arbitrary pane-scoped
            # user options. The title keeps the Windows border useful.
            _run(["tmux", "select-pane", "-t", pane, "-T", label])
        # AND THE SLOT ID ITSELF, which is the thing that stops a repoint counting panes. See
        # `_slot_pane`. Stamped here because this runs after every build and every apply, so a
        # workspace that predates the option acquires it the first time anything touches it.
        _run(["tmux", "set-option", "-p", "-t", pane, ws.SLOT_OPT, slot.get("id") or ""])
        _run(["tmux", "set-option", "-p", "-t", pane, ws.LEGACY_SLOT_OPT, slot.get("id") or ""])
        _run(["tmux", "set-option", "-t", "=%s" % session,
              _session_pane_option("slot", slot.get("id") or ""), pane])


def _size_navigator(session, layout=None):
    """Give the navigator its fixed width and the conversations the rest.

    Resolved by PANE ID, never by index: `pane-base-index 1` makes `<session>.0` a pane that does
    not exist, and the resize then silently does nothing — which is how the navigator ended up
    with 150 columns and the live Claude pane with 49. A 19-column Claude still renders and is
    useless; it cannot draw its paste indicator or its ctrl+r overlay, and that looks exactly like
    lost functionality when it is lost space.

    NOTHING TO SIZE WHEN THERE IS NO NAVIGATOR, and this is the half that would have gone wrong
    quietly. The width is applied to `panes[0]`, which on a `"navigator": false` layout is the
    operator's first PANEL — so an unconditional call would clamp the board or the Conductor to a
    navigator's 30% and warn about a conversation nobody had squeezed. The layout is passed rather
    than inferred from the pane count, because "fewer panes than usual" is not the same fact.
    """
    if layout is not None and not ws.has_navigator(layout):
        return
    panes = pane_ids(session)
    if len(panes) < 2:
        return
    total = _sizing_total(session)
    width = _navigator_cols(total)
    _run(["tmux", "resize-pane", "-t", panes[0], "-x", str(width)])
    warning = ws.layout_warning(total, width)
    if warning:
        sys.stderr.write("eye: %s\n" % warning)


def _sizing_total(session):
    """The width `_size_navigator` measures itself against: the terminal, or the window when there
    is no terminal to ask. Unchanged, and extracted only so `_size_row` can reserve the navigator's
    columns from the SAME number rather than a second opinion of it."""
    total = _terminal_size()[0] or 0
    if not total:
        total = _tmux_out(["display-message", "-p", "-t", session, "#{window_width}"])
        total = int(total[0]) if total and total[0].isdigit() else 0
    return total


def _navigator_cols(total):
    """The columns `_size_navigator` will hand the navigator, at this terminal width.

    One function because two callers must agree to the column: `_size_row` RESERVES this many
    before dividing the rest between the row's slots, and `_size_navigator` then applies it. Two
    copies of the same arithmetic drifting apart would put the two resizes into a tug of war over
    the same columns, and the one that ran last would win — which is the class of bug this whole
    change is about.
    """
    return ws.navigator_width(total, skein.navigator_min_cols())


def release_all(session):
    """Send every borrowed pane in `session` home. Returns `(released, stranded)`.

    The safety valve for the one genuinely dangerous property of borrowing: a joined pane IS the
    conversation, so anything that destroys the pane destroys the agent. fab calls this before
    every teardown it performs, and `eye release` exposes it for the case fab is not the one doing
    the tearing down.

    TWO NUMBERS, BECAUSE ONE CANNOT SAY WHAT A CALLER ABOUT TO DELETE SOMETHING NEEDS TO KNOW.
    This is the check standing in front of `kill-session`, so "how many went home" is the less
    important half: what decides whether a teardown may proceed is whether anything DID NOT. A
    single count cannot distinguish a clean workspace from one still holding a conversation that
    has nowhere to go, and a detector that cannot report a failure reports all-clear right up
    until the thing it was watching for happens.

    A caveat this cannot fix from here: `pane_ids` answers `[]` both for a workspace holding
    nothing and for a tmux that could not be reached, so `(0, 0)` is not by itself proof that
    there was nothing to release. Both callers ask `_session_exists` first, which is as close as
    this layer gets.
    """
    released = stranded = 0
    for pane in pane_ids(session):
        outcome = _release(pane)
        if outcome == RELEASED:
            released += 1
        elif outcome == STRANDED:
            stranded += 1
    return released, stranded


def cmd_fill(args):
    """`eye fill <slot>` — what an EMPTY pane runs. Lists what eye can see; takes a number.

    This is the answer to the first-run dead end. The old empty state said "slot pinned has no
    target yet" and waited, which reports the state and withholds the remedy — on a first run
    that is the whole interaction, and the operator has nowhere to go but the docs.

    Deliberately a plain numbered list read with `read`, not a curses picker: it runs inside a
    pane that may be 49 columns wide, it must work when skein is absent (it then says so rather
    than showing an empty menu), and a picker would be a second TUI inside a workspace whose
    whole design is that it does not embed one.
    """
    if not args:
        sys.stderr.write("eye: fill needs a slot id\n")
        return 2
    sid = args[0]
    layout = ws.read_layout()
    slot = ws.slot_by_id(layout, sid)
    if slot is None:
        sys.stderr.write("eye: no slot %r\n" % sid)
        return 2

    sessions = _fillable_sessions()
    print("")
    print("  this panel is empty — slot %r" % sid)
    print("")
    if not sessions:
        print("  eye cannot see any agent sessions to put here.")
        print("")
        print("  Start one, then press Enter to look again — or point this panel at any")
        print("  command instead:   eye slot %s --cmd <command...>" % sid)
        print("")
        try:
            input("  [Enter to rescan] ")
        except (EOFError, KeyboardInterrupt):
            return 1
        return 0

    for i, sess in enumerate(sessions, 1):
        project = (" · %s" % sess.project) if sess.project else ""
        print("  %2d) %-28s %s%s" % (i, ws.shown(sess.label or sess.name, 60),
                                     ws.shown(sess.agent or "-", 12), ws.shown(project, 40)))
    print("")
    print("  Type a number and press Enter to put that session here.")
    print("  Or: eye slot %s --cmd <command...>   to run something instead." % sid)
    print("")
    try:
        choice = input("  > ").strip()
    except (EOFError, KeyboardInterrupt):
        return 1
    if not choice:
        return 0
    try:
        pick = sessions[int(choice) - 1]
    except (ValueError, IndexError):
        print("  not a listed number")
        return 0

    problem = _apply(layout, sid, [pick.target or pick.name])
    if problem:
        sys.stderr.write("eye: %s\n" % problem)
        return 0
    if not ws.write_layout(layout):
        sys.stderr.write("eye: could not save the layout\n")
        return 0
    # THE REPOINT MUST OUTLIVE THIS PANE. `eye fill` runs INSIDE the pane that `_repoint` then
    # kills, so calling it directly is suicide: the process dies at `kill-pane` and everything
    # after it — re-evening the layout, re-sizing the navigator, naming the panes — silently never
    # runs. Measured: the conversation landed but at 35 columns beside a 97-column navigator, with
    # no label on the border.
    #
    # `tmux run-shell -b` hands the work to the tmux SERVER, which is not the thing being killed.
    _run(["tmux", "run-shell", "-b",
          _server_shell_command([_eye_bin(), "repoint", sid])])
    return 0


def cmd_repoint(args):
    """`eye repoint <slot>` — apply a slot's target to its pane. Internal.

    Split out from `fill` because it must run somewhere that survives the pane being replaced;
    exposed as a verb rather than hidden so the same operation is available by hand when a panel
    needs putting straight.
    """
    if not args:
        sys.stderr.write("eye: repoint needs a slot id\n")
        return 2
    layout = ws.read_layout()
    _repoint(layout, args[0])
    return 0


def cmd_focus(args):
    """Focus one slot without changing what it contains."""
    if not args:
        sys.stderr.write("eye: focus needs a slot id\n")
        return 2
    layout = ws.read_layout()
    session = layout.get("session") or ws.DEFAULT_SESSION
    pane = _slot_pane(layout, session, args[0])
    if not pane:
        sys.stderr.write("eye: no live slot %r\n" % args[0])
        return 1
    return _run(["tmux", "select-pane", "-t", pane])


def _current_session():
    """The tmux session this process is running inside, or "". Used to keep the workspace (and
    the operator's own shell) out of the pick list.

    `$TMUX` IS THE QUESTION, and asking tmux instead was a real defect. `display-message -p`
    does not fail when it is run from outside a client — it answers with the SERVER's current
    session, the one most recently attached. So `eye` run from a plain terminal reported
    whatever session the operator last used, `_fillable_sessions` added that name to
    `forbidden`, and the one conversation on a single-session machine became the one
    conversation the picker refused to offer: "eye cannot see any agent sessions to put here",
    while every other node on the fabric listed it fine.

    Outside tmux there IS no session we are inside, and "" is the honest answer.
    """
    if not os.environ.get("TMUX"):
        return ""
    out = _tmux_out(["display-message", "-p", "#{session_name}"])
    return out[0] if out else ""


def _fillable_sessions():
    """Sessions worth offering, freshest first, with the one already pinned elsewhere last."""
    try:
        rows = list(observe_mod.observe())
    except Exception:
        return []
    layout = ws.read_layout()
    # NEVER OFFER THE WORKSPACE ITSELF. Borrowing a pane out of the session eye is composing
    # would move a panel into itself; at best the layout eats its own navigator, at worst the
    # pane holding `eye fill` is the one being moved while it is asking the question. The
    # session `$TMUX` says we are inside is excluded for the same reason — on a first run that is
    # the operator's own shell, and it is never a conversation.
    forbidden = {layout.get("session") or ws.DEFAULT_SESSION}
    here = _current_session()
    if here:
        forbidden.add(here)
    rows = [o for o in rows if (o.target or o.name) not in forbidden]

    taken = set()
    for slot in (layout.get("slots") or ()):
        if slot.get("target"):
            taken.add(slot["target"])
    rows.sort(key=lambda o: ((o.target or o.name) in taken,
                             o.agent not in ("claude", "codex"),
                             o.label or o.name))
    return rows


def _local_pick_rows():
    """Every session on the LOCAL tmux server, as pick rows.

    From skein's observer when it is there, because it knows things tmux does not: which pane is
    running a real agent (walked out of the process tree, never guessed from
    `pane_current_command` — CONTRACT §2.4), and which project the session belongs to.

    Falling back to tmux's own list when skein is absent, because §1.4 says eye runs without
    the fabric and a picker with nothing local in it is not a degraded picker, it is a broken one.
    """
    rows = []
    here = observe_mod.local_node_name() if os.name == "nt" else ""
    for obs in _observed():
        agent = obs.agent
        if os.name == "nt" and agent == "shell" and obs.node == here:
            # The observer finds agents by walking `ps`, and Windows has none: every local row
            # reads `shell` there. That is "could not look", not "looked and saw a shell", so it
            # is blanked and `ws.is_live_agent` asks the index instead (the B1 note).
            agent = ""
        rows.append({"name": obs.target or obs.name, "node": obs.node, "agent": agent,
                     "project": obs.project, "state": obs.state, "socket": obs.socket})
    if rows:
        return rows
    return _tmux_pick_rows()


def _tmux_pick_rows():
    """The local sessions straight from tmux: the last resort when the observer returned nothing (always the case
    on Windows, where it needs `ps`). Asks for `#{session_attached}` too and gives the same state words the observer
    does, `attached` (a client is on it) or `running`, so a session no index knows is not blank in the hop list.

    FAILS SAFE TO NAMES. A tmux that refuses the format (it exits non-zero: `_tmux_out` gives []), or prints it
    unexpanded (a literal `#{...}` where a name should be), or leaves the second column empty, costs the state and
    nothing else: the plain `#{session_name}` list is what was always returned, and the index's state still wins
    over this one in `ws.merge_sessions`."""
    rows = []
    for line in _tmux_out(["list-sessions", "-F", "#{session_name}\t#{session_attached}"]):
        name, _tab, attached = line.partition("\t")
        if not name or "#{" in line:
            rows = []
            break                                  # the format did not expand: do not trust any of it
        row = {"name": name}
        if attached.isdigit():
            row["state"] = "attached" if int(attached) > 0 else "running"
        rows.append(row)
    if rows:
        return rows
    return [{"name": name} for name in
            _tmux_out(["list-sessions", "-F", "#{session_name}"])]


def _fabric_payload_rows(layout=None):
    """`fab sessions --json`, or nothing at all.

    THE ENRICHMENT NEVER BREAKS THE BASE. `fab` not installed, `fab` on a machine with no fabric
    state, `fab` erroring, `fab` printing something this release does not recognise — every one of
    them yields no rows and a local-only list, silently. The picker's job is to put a session in a
    panel and tmux alone is enough to do that; refusing to open because the fabric is having a bad
    day would be the enrichment holding the base hostage.

    This is also the ONLY thing the picker knows about other machines: a session on another runner
    appears nowhere on the local tmux server, so without this the fabric's own sessions would be
    invisible in the fabric's own workspace.

    The layout's `fleet` host is asked FIRST when it names one (`workspace.FLEET_FIELD`): on a
    runner this machine's own `fab` cannot see past its own sessions. If that host does not answer,
    the local `fab` is still asked — a fleet that is unreachable costs the other machines' rows,
    not this one's.
    """
    fleet = str((layout or {}).get(ws.FLEET_FIELD) or "")
    indexed = _indexed_rows(fleet)
    if indexed is not None:
        return indexed
    if fleet:
        # TWICE. From the Windows machine the first connect to fabric after an idle spell is regularly
        # lost outright (`Connection timed out`), and the very next one takes 0.3s — measured
        # 2026-10-02, 1 of 6 tries in a row, and it was the first. One retry turns a picker
        # that silently lost two machines into one that is three seconds slower.
        for _attempt in range(2):
            got = _fleet_rows(fleet, with_snoozed=True)
            if got is not None:
                return got
        sys.stderr.write("eye: %s did not answer — listing what this machine knows\n" % fleet)
    out = _capture([_fab_cmd(), "sessions", "--json"], timeout=10)
    payload = _json(out) if out is not None else None
    return ws.fabric_rows(payload), ws.snoozed_names(payload)


def _fabric_pick_rows(layout=None):
    """The rows of `_fabric_payload_rows`, without the snoozed names."""
    return _fabric_payload_rows(layout)[0]


def _indexed_rows(fleet):
    """`(rows, snoozed names)` from a bus-folded index, in place of the ~16s `fab sessions`
    round trip on the picker's hot path -- or None to fall back.

    `stem-sessions --json` (brainstem) reads a file the bus keeps current, so a session on
    another subnet shows up with no `fab` at all. It is tried LOCALLY first (the conductor
    folds its own, ~0.8s); on a runner, which folds no complete index of its own (brainstem
    section 16.28), the conductor's is read instead over the one ssh that already works
    (~1.4s against this fleet, versus ~16s for `fab sessions`).

    None, not [], when the index cannot answer: `stem-sessions` absent, erroring, printing
    something else, or holding nothing. The caller then does what it always did. An empty
    answer on a machine that really has sessions is a cold start, and a cold start must not
    read as an empty fleet.
    """
    argv = _stem_sessions_argv()
    out = _capture(argv + ["--json"], timeout=2) if argv else None
    if out is None and fleet:
        out = _capture(_ssh_batch_argv(
            fleet, 'PATH="$HOME/.local/bin:$PATH"; stem-sessions --json'), timeout=5)
    payload = _json(out) if out is not None else None
    if not isinstance(payload, dict) or not isinstance(payload.get("sessions"), list):
        return None
    rows = []
    for entry in payload["sessions"]:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        # `live` and `source` (bus | activity | observed) are what `ws.is_live_agent` decides
        # on; the index records no agent type, so `agent` stays unknown, except: `harness` is set only on a row an adapter READ (`source: observed`, brainstem's
        # fleet-worker VMs and Windows psmux panes): it saw the agent process, so it is the agent.
        harness = str(entry.get("harness") or "")
        rows.append({"name": str(entry["name"]), "node": str(entry.get("runner") or ""),
                     "agent": harness if harness in ws.AGENT_NAMES else "",
                     "project": str(entry.get("project") or ""),
                     # `pane` (the activity class: prompt-idle, working, dialog...) says what the
                     # session is DOING; the lifecycle `state` (started...) is the fallback.
                     "state": str(entry.get("pane") or entry.get("state") or ""), "socket": "",
                     "live": str(entry.get("live") or ""),
                     "index_source": str(entry.get("source") or "")})
    # `snoozed` rides in the same payload (brainstem's stem-sessions lists the sessions of
    # snoozed projects), so the fast path hides them exactly as the `fab` path does.
    return (rows, ws.snoozed_names(payload)) if rows else None


def _stem_sessions_argv():
    """This machine's `stem-sessions`, as an argv prefix, or None when it has none.

    Resolved through `shutil.which` because Windows installs it as `stem-sessions.cmd`, which
    `CreateProcess` does not find by the bare name: the local index was never read there and
    every pick paid the ssh to the conductor instead (the B1 baseline)."""
    for name in ("stem-sessions", "stem-sessions.cmd"):
        path = shutil.which(name)
        if path:
            return [path]
    return None


#: Separates the parts of the one ssh round trip `_fleet_rows` makes.
_FLEET_SEP = "\x1e"


def _fleet_argv(host):
    """One ssh round trip to `host`: its `fab sessions --json`, its runner name, its tmux sessions.

    The tmux list is there because the bus is not the whole truth on the fleet host: a session
    started by hand (`brainstem`, `stemd`) never reaches it, and one restarted by hand after a
    refused request stays `refused` there (an OSS-release session, measured 2026-10-01) while it is
    plainly running. tmux listing it is proof, as it is for local rows.

    `BatchMode` because this runs in a popup with nobody to answer a password prompt: a host that
    wants one fails fast instead of hanging the picker. The remote PATH gets `~/.local/bin`, where
    the installer puts `fab`, because a non-interactive ssh command does not read a login profile.

    The fleet host's RUNNER INVENTORY rides along last (`name<TAB>ssh<TAB>user` lines: the line's
    `ssh=` label, never its `host=`, which is an API address and not an ssh target), because
    a runner's own inventory can be missing a machine the conductor's has. The Windows machine's knows
    only itself and fabric, so the laptop's rows had no address and were dropped as history
    (measured 2026-10-02). See `_FLEET_HOSTS`.
    """
    inventory = ("import galaxybrain.labels as L; "
                 "[print(chr(9).join([r.get(\"name\") or \"\", "
                 "(r.get(\"labels\") or {}).get(\"ssh\") or \"\", "
                 "(r.get(\"labels\") or {}).get(\"ssh_user\") or "
                 "(r.get(\"labels\") or {}).get(\"user\") or \"\"])) "
                 "for r in (L.read_inventory() or {}).values()]")
    script = ('PATH="$HOME/.local/bin:$PATH"; fab sessions --json; printf "\\n%s\\n"; '
              'cat "${GB_STATE:-$HOME/.fabric}/runner-name" 2>/dev/null; printf "\\n%s\\n"; '
              "tmux list-sessions -F '#{session_name}' 2>/dev/null; printf '\\n%s\\n'; "
              "PYTHONPATH=\"$HOME/.local/lib/galaxybrain\" python3 -c '%s' 2>/dev/null; true"
              % (_FLEET_SEP, _FLEET_SEP, _FLEET_SEP, inventory))
    return _ssh_batch_argv(host, script)


def _ssh_batch_argv(host, script):
    """`ssh` to `host` with no prompt and a short connect, running `script`; None when `host` is
    not a target ssh may be given (`ws.ssh_target_problem`: loopback, or not a plain name).
    `--` comes before the host, so ssh can never read it as an option."""
    if ws.ssh_target_problem(host):
        return None
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "--", host, script]


#: node -> ssh address, from the fleet host's inventory (`_fleet_rows` fills it). Consulted only
#: when this machine's own inventory has no address for the node — see `_host_for`.
_FLEET_HOSTS = {}


def _fleet_rows(host, with_snoozed=False):
    """The fleet host's tmux sessions, then its `fab` rows — or None when it did not answer.
    `with_snoozed` returns `(rows, snoozed names)` instead, the names from the same payload."""
    out = _capture(_fleet_argv(host), timeout=15)
    if out is None:
        return None
    parts = out.split(_FLEET_SEP)
    payload = _json(parts[0])
    if payload is None:
        return None
    node = parts[1].strip() if len(parts) > 1 else ""
    tmux_rows = []
    if node and len(parts) > 2:
        # FIRST, so the merge sees tmux's word on a session before the bus's (`merge_sessions`
        # drops a dead bus row only when nothing else has already listed that session).
        # A tmux listing is that host's own word, as a reconcile's is: `live: confirmed`.
        tmux_rows = [{"name": name.strip(), "node": node, "live": "confirmed"}
                     for name in parts[2].splitlines() if name.strip()]
    if len(parts) > 3:
        problems = []
        hosts = _fleet_hosts(parts[3], host, problems)
        for problem in problems:
            _warn_ssh(problem)
        _FLEET_HOSTS.update(hosts)
        _save_fleet_hosts(hosts)
    rows = tmux_rows + ws.fabric_rows(payload)
    return (rows, ws.snoozed_names(payload)) if with_snoozed else rows


#: Where the fleet-learned addresses are kept between processes, under `state_home()`.
#:
#: WHY ON DISK. The panel picker learns the laptop's address from the fleet round trip, then
#: hands the repoint to `run-shell -b eye repoint hop`, a NEW process that never made that round
#: trip. Without this the repoint found no address and left the panel unchanged ("no address
#: for node 'laptop'"). It holds addresses only, never a credential.
#:
#: The name changed with the rule for what an address is (the `ssh=` label or the node name,
#: never `host=`): a file an older eye wrote, `mindseye-fleet-hosts.json`, holds `host=` values
#: and is never read again.
FLEET_HOSTS_FILENAME = "mindseye-ssh-targets.json"


def _fleet_hosts_path():
    return os.path.join(skein.state_home(), FLEET_HOSTS_FILENAME)


def _save_fleet_hosts(hosts):
    """Best effort: a failed write costs a later repoint its fallback, never the picker."""
    import json
    if not hosts:
        return
    try:
        with open(_fleet_hosts_path(), "w", encoding="utf-8") as f:
            json.dump(hosts, f, indent=2, sort_keys=True)
    except OSError:
        pass


def _load_fleet_hosts():
    import json
    try:
        with open(_fleet_hosts_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    # Checked again on the way in: the file is only a cache, and a target ssh may not be given
    # is no more usable from disk than from the inventory.
    return {str(k): str(v) for k, v in data.items()
            if isinstance(v, str) and not ws.ssh_target_problem(v)}


#: Routes to hosts eye has no address for (fleet-worker VMs), under `state_home()`:
#: `{node: {"via": "<node>", "command": [argv...], "typing": false}}` (`ws.relay_problem`).
#: Written by the operator, never by eye; it names a route and holds no credential (the via
#: host's own key does the far hop). A session panel uses it only for a READ-ONLY attach; the
#: jump (`eye pick --switch`) attaches read-only too unless the entry says `"typing": true`
#: (card effcf5); a command slot never uses it.
RELAYS_FILENAME = "mindseye-relays.json"


def _relay_for(node):
    """`(via_host, relay)` for a read-only node, or `(None, reason)`. A missing file is no relay;
    a broken entry is a reason the jump says out loud, never a guess."""
    import json
    if not node:
        return None, ""
    try:
        with open(os.path.join(skein.state_home(), RELAYS_FILENAME), "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None, ""
    except (OSError, ValueError) as exc:
        return None, "%s is unreadable (%s)" % (RELAYS_FILENAME, exc.__class__.__name__)
    relay = data.get(node) if isinstance(data, dict) else None
    if relay is None:
        return None, ""
    bad = ws.relay_problem(relay)
    if bad:
        return None, "%s entry for %s: %s" % (RELAYS_FILENAME, _shown_node(node), bad)
    via_host = _host_for(relay["via"])
    if not via_host:
        return None, "%s entry for %s: no address for via node %r" % (
            RELAYS_FILENAME, _shown_node(node), relay["via"])
    return via_host, relay


def _fleet_hosts(text, fleet, problems=None):
    """`{node: "user@target"}` from the fleet host's inventory lines. Pure.

    Each line is `name<TAB>ssh label<TAB>user`. The target is the `ssh=` label, else the node
    name (`ws.ssh_target`); the fleet's inventory `host=` is never sent and never used. A node
    whose target is refused is left out, and why is appended to `problems` when given.

    A record with no user borrows the FLEET's (`you` in `you@192.0.2.10`): an ssh from
    Windows otherwise logs in as the Windows account name, `Jane Doe`, which exists on no
    other machine. Same operator, same login, is the assumption, and it is only a default — a
    `ssh_user` label on the runner wins.
    """
    default_user = fleet.split("@", 1)[0] if "@" in fleet else ""
    hosts = {}
    for line in (text or "").splitlines():
        cells = line.split("\t")
        name = cells[0].strip()
        if not name:
            continue
        labels = {"ssh": cells[1].strip() if len(cells) > 1 else "",
                  "ssh_user": (cells[2].strip() if len(cells) > 2 else "") or default_user}
        target, problem = ws.ssh_target(name, labels)
        if target:
            hosts[name] = target
        elif problem and problems is not None:
            problems.append(problem)
    return hosts


def _capture(argv, timeout):
    """`argv`'s stdout as text, or None when it could not run or exited non-zero. A None `argv`
    (a command that was refused before it was built) is None too."""
    if not argv:
        return None
    try:
        out = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.decode("utf-8", "replace")


def _json(text):
    import json
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _borrowed_map(layout, session):
    """`{session name: slot id}` for every conversation currently borrowed INTO the workspace.

    Read from the panes' own provenance (`@perch-home-session`), which is the only identifier
    that survives the move — the session name stays behind with the placeholder and the pane's
    command line was never trustworthy (CONTRACT §2.4).
    """
    out = {}
    if not _session_exists(session):
        return out
    for slot in (layout.get("slots") or ()):
        pane = _slot_pane(layout, session, slot.get("id"))
        if not pane:
            continue
        home = _pane_home(pane)
        if home and home[0]:
            out[home[0]] = slot.get("id") or ""
    return out


def _pick_rows(layout, switch=False, show_all=False):
    """The merged list the picker shows. All the deciding is pure; this only gathers.

    `switch` is the jump list (`eye pick --switch`), which differs in two ways: the workspace
    session IS a destination there (it is where you jump back to; it is only excluded from the
    panel picker because a workspace cannot be shown inside itself), and a local `<name>@<node>`
    session opened by an earlier jump is folded into the remote row it stands for, since
    choosing that row re-enters it anyway.

    Sessions of a SNOOZED project (brainstem's project snooze; the names come from the same
    payload as the fleet's rows, `stem-sessions --json` or `fab sessions --json`) are left out
    unless `show_all`, whichever source listed them: most of them are plain tmux sessions, not
    gb sessions.

    BY DEFAULT ONLY LIVE AGENT SESSIONS are listed (`ws.is_live_agent`), plus the workspace in
    the jump list: a hop list no longer than the fleet's running conversations, the same rows on
    every platform. `show_all` lists the rest too — shells, bus claims nothing confirmed, snoozed
    projects.
    """
    session = layout.get("session") or ws.DEFAULT_SESSION
    fabric, snoozed = _fabric_payload_rows(layout)
    rows = ws.merge_sessions(_local_pick_rows(), fabric,
                             workspace_session="" if switch else session,
                             borrowed=_borrowed_map(layout, session),
                             local_node=observe_mod.local_node_name())
    # A remote row whose node has no address cannot be opened: `slot_command` has nothing to ssh
    # to. Those nodes are runners renamed or retired since the bus recorded them — one is
    # `fabric` under its pre-2026-09-29 name — so the row is history, not a session.
    # EXCEPT AN OBSERVED ROW (`ws.mark_read_only`): an adapter read that pane on its last pass,
    # on a host that is no runner (a fleet-worker VM), so it is a session, just not one eye
    # can open. It is listed, marked read-only, and choosing it says where to open it.
    rows = ws.mark_read_only(rows, _host_for)
    rows = [r for r in rows if not r.get("remote") or r.get("read_only")
            or _host_for(r.get("node") or "")]
    if switch:
        jumps = set(ws.jump_session_name(r.get("name") or "", r.get("node") or "")
                    for r in rows if r.get("remote"))
        rows = [r for r in rows if r.get("remote") or r.get("name") not in jumps]
    rows = ws.without_snoozed(rows, snoozed, show_all)
    if show_all:
        return rows
    # The workspace stays in the jump list whatever runs in it: it is where you jump back to.
    return [r for r in rows if ws.is_live_agent(r)
            or (switch and not r.get("remote") and r.get("name") == session)]


def cmd_pick(args):
    """`eye pick [slot] [--list-only]` — choose what a panel shows, and repoint it live.

    Bound to `C-a j` inside the workspace (see `workspace.PREFIX_TABLE`), run through
    `tmux display-popup -E`. Selecting a session REPOINTS THE SLOT; it does not switch the
    client, which is the entire difference between this and the `ccs` popup it shadows.

    `--list-only` prints the merged rows as text and repoints nothing. It exists so the merge can
    be exercised against a real `fab` and a real tmux server without moving a single pane of a
    workspace somebody is working in.
    """
    layout = ws.read_layout()
    list_only = "--list-only" in args
    in_pane = "--pane" in args
    show_all = "--all" in args          # also non-agent, unconfirmed and snoozed sessions
    if "--switch" in args:
        origin = _arg_value(args, "--from") or _key_session()
        hop = _default_hop_slot(layout)
        if in_pane and not list_only and origin and \
                origin == (layout.get("session") or ws.DEFAULT_SESSION) and hop:
            # INSIDE THE WORKSPACE, prefix j REPOINTS THE PANEL. Switching there threw away the
            # arrangement the operator sits in for one full-screen session (2026-10-02: "it now opens
            # the right session but goes full screen with it instead of changing the jump
            # panel"). The full-screen jump is for everywhere else, where there is no panel.
            return _pick_in_pane(layout, hop, show_all=show_all)
        if in_pane and not list_only:
            # The same presentation split as the panel picker below, opened in the session the
            # key was pressed in — on psmux the only place a `switch-client` takes effect is a
            # pane inside the client's own session (measured; see `_pick_switch`).
            if not origin:
                sys.stderr.write("eye: no current session to open the jump picker in\n")
                return 1
            return _pick_in_pane(layout, "", session=origin,
                                 argv=[_eye_bin(), "pick", "--switch", "--from", origin]
                                 + (["--all"] if show_all else []))
        return _pick_switch(layout, list_only, origin=origin, show_all=show_all)
    positional = [a for a in args if not a.startswith("--")]
    sid = positional[0] if positional else _default_hop_slot(layout)
    if not sid or ws.slot_by_id(layout, sid) is None:
        # `eye pick hop` is what the key binding runs, so a layout whose hop slot was renamed
        # or removed lands here — and the answer is which slots there ARE, not "no".
        sys.stderr.write("eye: no slot %r — try one of: %s\n"
                         % (sid, ", ".join(s.get("id") or "?"
                                           for s in (layout.get("slots") or ())) or "none"))
        return 2

    if in_pane:
        # PRESENTATION ONLY — this re-runs the very same verb without `--pane`, in a temporary
        # pane, and returns. It does not pick anything itself. Keeping the decision in one place
        # is what stops the two presentations drifting into two pickers, which is the mistake
        # `pick.py`'s header already names about `render` being injected.
        return _pick_in_pane(layout, sid, show_all=show_all)

    if not list_only and layout.get(ws.FLEET_FIELD):
        sys.stderr.write("eye: asking %s for the fleet's sessions…\n" % layout[ws.FLEET_FIELD])
    rows = _pick_rows(layout, show_all=show_all)
    if list_only:
        for row in rows:
            print(ws.pick_line(row))
        return 0
    if not rows:
        sys.stderr.write("eye: nothing to pick from — no tmux sessions and no fabric rows\n")
        return 1

    from . import pick as pick_mod
    chosen = pick_mod.choose(
        rows, ws.pick_line,
        title="eye — what goes in the %r panel?" % sid,
        footer="  ↑↓/jk move   enter choose   q cancel")
    if not chosen:
        return 0
    if chosen.get("read_only"):
        # Pickable only through an operator-named relay, and then READ-ONLY (`_repoint` builds the
        # `tmux attach -r` from the same file when it fills the panel). No relay: refused.
        via_host, relay = _relay_for(chosen.get("node") or "")
        if not via_host:
            if relay:
                sys.stderr.write("eye: %s\n" % relay)
            return _refuse_read_only(chosen)
        if ws.relay_attach_argv(via_host, relay, chosen.get("name") or "",
                                chosen.get("socket") or "") is None:
            return _refuse_unrelayable(chosen)
    elif chosen.get("remote") and ws.remote_name_problem(chosen.get("name") or "",
                                                         chosen.get("socket") or ""):
        # Refused HERE, before the layout is saved: a slot pointed at a session eye will never
        # open would say one thing while its panel showed another.
        return _refuse_remote_name(chosen)

    slot = ws.slot_by_id(layout, sid)
    slot["kind"] = ws.SLOT_SESSION
    slot["target"] = chosen.get("name") or ""
    slot["socket"] = chosen.get("socket") or ""
    # `node` IS THE FORK, and it is the whole reason a remote session is pickable at all. A node
    # that is not this one makes `slot_command` produce `ssh -t <host> tmux attach -t =<name>` —
    # the documented remote path (docs/LAYOUT.md), because a pane on another machine cannot be
    # moved into a window on this one. Local rows carry the local node and take `join-pane`.
    slot["node"] = chosen.get("node") or ""
    if not ws.write_layout(layout):
        sys.stderr.write("eye: could not save the layout\n")
        return 1
    # THE REPOINT MUST OUTLIVE THIS POPUP, for the same reason `eye fill` hands its repoint to
    # the tmux server: `display-popup -E` closes the moment this process exits, and a repoint that
    # is still moving panes when its own popup is torn down is a race nobody should have to think
    # about. `run-shell -b` puts the work on the server, which is not the thing going away.
    _run(["tmux", "run-shell", "-b",
          _server_shell_command([_eye_bin(), "repoint", sid])])
    return 0


def _refuse_read_only(row):
    """Choosing a read-only row (`ws.mark_read_only`): say why nothing opened and where it can
    be, and hold a terminal open on it until Enter, so a popup does not close over the message.
    Never a silent no-op, and never an improvised ssh: eye opens a remote session only through
    an address the runner inventory gives it."""
    node = _shown_node(row.get("node"))
    sys.stderr.write("eye: %s runs on %s, which eye has no address or ssh path for: "
                     "it is listed read-only. Open it on %s, or name a read-only route to it "
                     "in %s.\n"
                     % (_shown_session(row.get("name")), node, node, RELAYS_FILENAME))
    if sys.stdin.isatty() and sys.stderr.isatty():
        sys.stderr.write("eye: Enter closes\n")
        try:
            sys.stdin.readline()
        except (OSError, ValueError, KeyboardInterrupt):
            pass
    return 1


def _refuse_remote_name(row):
    """A remote row whose session name or socket is not a plain name (`ws.remote_name_problem`):
    eye puts no such name into a command for another host. Said without repeating the name,
    nothing run, nothing saved, the same Enter-to-close as `_refuse_read_only`."""
    sys.stderr.write("eye: that session on %s was not opened: %s; nothing was run.\n"
                     % (_shown_node(row.get("node")),
                        ws.remote_name_problem(row.get("name") or "", row.get("socket") or "")))
    if sys.stdin.isatty() and sys.stderr.isatty():
        sys.stderr.write("eye: Enter closes\n")
        try:
            sys.stdin.readline()
        except (OSError, ValueError, KeyboardInterrupt):
            pass
    return 1


def _refuse_unrelayable(row):
    """A relayed row whose name (or socket) is not a plain name (`ws.remote_name_problem`):
    said without repeating the name, nothing run, the same Enter-to-close as
    `_refuse_read_only`."""
    sys.stderr.write("eye: that session on %s was not opened: %s; eye passes nothing else "
                     "through a relay.\n"
                     % (_shown_node(row.get("node")),
                        ws.remote_name_problem(row.get("name") or "", row.get("socket") or "")
                        or "its name is not one eye passes through a relay"))
    if sys.stdin.isatty() and sys.stderr.isatty():
        sys.stderr.write("eye: Enter closes\n")
        try:
            sys.stdin.readline()
        except (OSError, ValueError, KeyboardInterrupt):
            pass
    return 1


def _arg_value(args, flag):
    """The value after `flag` in `args`, or ""."""
    if flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            return args[i + 1]
    return ""


def _key_session():
    """The session a key binding fired in, or "" — psmux's own answer first, then tmux's.

    psmux names the session a binding fired in, exactly, in `PSMUX_TARGET_SESSION`. `$TMUX`
    there is NOT evidence: a psmux server keeps the environment it was started from, so a
    session created from inside another one carries that one's `$TMUX`, and `display-message`
    then answers with the OTHER server's session. Measured 2026-10-02: `prefix j` in `jt-b`
    (made from inside `jump-fix-win`) opened its picker in `jump-fix-win`. And in a server
    started outside psmux `$TMUX` is simply empty, which `_current_session` reads as "not in
    tmux" — so psmux's variable is asked first and tmux's route is the fallback.
    """
    return os.environ.get("PSMUX_TARGET_SESSION", "") or _current_session()


def _pick_switch(layout, list_only, origin="", show_all=False):
    """`eye pick --switch` — the same list, but choosing a session GOES there.

    For the plain `prefix j` outside the workspace, where there is no panel to repoint: without
    this, `eye pick` from an ordinary session would silently rearrange a workspace in some other
    terminal and leave the operator where they were.

    A local row is `switch-client`, exactly what `ccs` does. A remote row cannot be switched to —
    it is on another tmux server — so it gets a local session of its own, `<name>@<node>`, running
    the same `ssh -t <host> tmux attach` a remote panel runs (`workspace.slot_command`), and the
    client switches to that. Choosing it again re-enters it rather than opening a second ssh.
    """
    if not list_only and layout.get(ws.FLEET_FIELD):
        # The fleet round trip takes seconds (`fab sessions` on the far end, ~4s measured from
        # the Windows machine); an empty pane for that long reads as a hung key.
        sys.stderr.write("eye: asking %s for the fleet's sessions…\n" % layout[ws.FLEET_FIELD])
    rows = _pick_rows(layout, switch=True, show_all=show_all)
    if list_only:
        for row in rows:
            print(ws.pick_line(row))
        return 0
    if not rows:
        sys.stderr.write("eye: nothing to pick from — no tmux sessions and no fabric rows\n")
        return 1
    from . import pick as pick_mod
    chosen = pick_mod.choose(
        rows, ws.pick_line, title="eye — jump to a session",
        footer="  ↑↓/jk move   enter jump   q cancel")
    if not chosen:
        return 0
    name = chosen.get("name") or ""
    node = chosen.get("node") or ""
    typing = False      # only a relay entry's `"typing": true` changes it (below)
    if chosen.get("read_only"):
        # A host eye has no address for can still be reached through a relay the operator named
        # (`mindseye-relays.json`, e.g. the fleet host's worker wrapper): `tmux attach -r`, a
        # read-only view, unless the entry says `"typing": true` (card effcf5), and then a typing
        # attach in its own `-rw` session. No relay, or a broken one, is the refusal it always was.
        via_host, relay = _relay_for(node)
        if not via_host:
            if relay:
                sys.stderr.write("eye: %s\n" % relay)
            return _refuse_read_only(chosen)
        typing = relay.get("typing") is True
        argv = ws.relay_attach_argv(via_host, relay, name, chosen.get("socket") or "",
                                    typing=typing)
        if argv is None:
            return _refuse_unrelayable(chosen)
    elif not chosen.get("remote"):
        return _run(["tmux", "switch-client", "-t", "=%s" % name])
    else:
        argv = ws.slot_command({"kind": ws.SLOT_SESSION, "target": name, "node": node,
                                "socket": chosen.get("socket") or ""},
                               observe_mod.local_node_name(), host=_host_for(node))
    if not argv:
        bad = ws.remote_name_problem(name, chosen.get("socket") or "")
        if bad:
            # Refused, not unreachable: said without repeating the name, and nothing is run.
            sys.stderr.write("eye: that session on %s was not opened: %s; nothing was run\n"
                             % (_shown_node(node), bad))
        else:
            sys.stderr.write("eye: no address for node %r\n" % node)
        return 1
    local = ws.jump_session_name(name, node, typing=typing)
    if _shell_kind() == "powershell":
        return _jump_remote_psmux(local, argv, origin, name, node)
    if not _session_exists(local):
        # A failed ssh would otherwise close the session before anyone saw why, so a non-zero exit
        # holds the pane open on the error. A clean detach at the far end exits 0 and just closes.
        # The terminal modes the far end may have left on are reset first (`ws.RESET_MODES`):
        # a dropped ssh otherwise leaves mouse reporting on, and the error prompt fills with
        # `ESC[<35;x;yM` as soon as the mouse moves.
        script = ('%s; rc=$?; %s; [ "$rc" -eq 0 ] || { printf "\\neye: exited %%s — Enter closes\\n" '
                  '"$rc"; read _; }' % (" ".join(shlex.quote(a) for a in argv), ws._reset_posix()))
        if _run(["tmux", "new-session", "-d", "-s", local, "sh", "-c", script]) != 0:
            sys.stderr.write("eye: could not open a session for %s on %s\n"
                             % (_shown_session(name), _shown_node(node)))
            return 1
        # When the ssh ends the session goes with it; `previous` returns the client to where it
        # jumped from instead of detaching it from tmux altogether (the server default). The
        # trailing `:` matters: set-option takes a PANE target, where a bare `=name` is matched
        # against window names and finds nothing (tmux 3.6a, measured).
        _run(["tmux", "set-option", "-t", "=%s:" % local, "detach-on-destroy", "previous"])
    return _run(["tmux", "switch-client", "-t", "=%s" % local])


def _jump_remote_psmux(local, argv, origin, name, node):
    """The remote half of `eye pick --switch` on psmux, where the tmux recipe above cannot work.

    Three psmux facts, all measured on 3.3.8 (2026-10-02), each of which breaks that recipe:

      * a command given to `new-session` is not run — the session starts the default shell, as
        `split-window` does (see `workspace.pick_pane_split`). So the session is made bare and
        its one pane respawned with the ssh, the way every eye pane is.
      * `detach-on-destroy` is not an option psmux has. When the ssh ends and the session goes,
        nothing returns the client to where it jumped from. So the pane does it ITSELF: after
        the ssh, it runs `switch-client` back to `origin`. That works because…
      * …`switch-client` takes effect only when run from a pane inside the client's own session
        (each psmux session is its own server, addressed by the pane's `$TMUX`). From outside it
        returns 0 and moves nothing. This pane is inside the jump session, so it can.

    A failed ssh (the laptop refuses port 22) holds the pane on its error until Enter, then goes
    back, so the jump never strands the operator in a dead pane.
    """
    if not _session_exists(local):
        argv, note = ws.resolve_argv(argv, _which)
        if argv is None:
            sys.stderr.write("eye: %s\n" % note)
            return 1
        back = ("; & tmux switch-client -t %s" % ws._psq("=%s" % origin)) if origin else ""
        script = ("$e = [char]27; %s; $rc = $LASTEXITCODE; %s; if ($rc -ne 0) { "
                  "Write-Output ''; "
                  "Write-Output ('eye: ssh to {0} exited {1} - Enter goes back' -f %s, $rc); "
                  "[void](Read-Host) }%s"
                  % (ws.shell_command(argv, "powershell"), ws._reset_powershell(),
                     ws._psq(_shown_node(node)), back))
        if _run(["tmux", "new-session", "-d", "-s", local]) != 0:
            sys.stderr.write("eye: could not open a session for %s on %s\n"
                             % (_shown_session(name), _shown_node(node)))
            return 1
        # `=<local>:`, NEVER the pane id. psmux numbers panes per SERVER, one server per session,
        # so a new session's pane is `%1` like nearly every other session's, and a bare `%1`
        # resolves in the CALLER's session — this runs in the picker pane, so that would respawn
        # the pane the operator jumped from. (`psmux: ambiguous pane id %3: present in sessions
        # eye, jt-a`, measured 2026-10-02.)
        if _run(["tmux", "respawn-pane", "-k", "-t", "=%s:" % local]
                + ws.pane_arguments(script, "powershell")) != 0:
            _run(["tmux", "kill-session", "-t", "=%s" % local])
            sys.stderr.write("eye: could not start the ssh for %s on %s\n"
                             % (_shown_session(name), _shown_node(node)))
            return 1
    return _run(["tmux", "switch-client", "-t", "=%s" % local])


def cmd_release(args):
    """`eye release` — park every borrowed conversation back in its own session.

    Run this before killing the workspace by hand. `tmux kill-session` on a workspace holding a
    borrowed pane kills the agent inside it; fab cannot hook that, so the honest answer is a
    command that makes it safe plus a warning that says why.
    """
    layout = ws.read_layout()
    session = layout.get("session") or ws.DEFAULT_SESSION
    if not _session_exists(session):
        sys.stderr.write("eye: no workspace %r is running\n" % session)
        return 0
    n, stranded = release_all(session)
    print("released %d borrowed session%s back home" % (n, "" if n == 1 else "s"))
    if stranded:
        # SAID OUT LOUD, AND NON-ZERO. Anything scripting a teardown around this command has the
        # exit status and nothing else, and a partial release that exits 0 is worse than no
        # release at all: it is a green light for the `kill-session` that destroys what could
        # not be moved.
        sys.stderr.write(
            "eye: %d borrowed pane%s could not be sent home — %s home session is gone.\n"
            "       %s still in the workspace and %s the only copy. Do NOT kill it: move the\n"
            "       pane somewhere you want it, or start that session again and `eye release`.\n"
            % (stranded, "" if stranded == 1 else "s", "its" if stranded == 1 else "their",
               "It is" if stranded == 1 else "They are", "is" if stranded == 1 else "are"))
        return 1
    return 0


def _pane_slots(session):
    """`{slot id: pane id}` from the panes' own `@perch-slot-id` options.

    The same discipline as `@perch-home-*` and for the same reason (CONTRACT §2.4): a pane option
    travels with the pane and says what the pane IS, where every other way of working it out is
    an inference that goes wrong quietly.

    A VALUE ON MORE THAN ONE PANE IS DISCARDED. tmux user options cascade — a pane with no value
    of its own answers with the window's, the session's, or the global one — so a stray
    `set -g @perch-slot-id` anywhere on the machine would have every pane in the workspace claim
    to be the same slot. Two panes with one slot id is not a fact about this workspace whichever
    way it happened, and falling back to counting is better than believing it.
    """
    seen = {}
    for line in _tmux_out(["list-panes", "-t", "=%s" % session, "-F",
                           "#{pane_id} #{?#{%s},#{%s},#{%s}}"
                           % (ws.SLOT_OPT, ws.SLOT_OPT, ws.LEGACY_SLOT_OPT)]):
        bits = line.split(None, 1)
        if len(bits) == 2 and bits[1]:
            seen.setdefault(bits[1], []).append(bits[0])
    return {sid: panes[0] for sid, panes in seen.items() if len(panes) == 1}


def _slot_pane(layout, session, sid):
    """The live pane holding a slot, or "". Always a PANE ID, never an index (CONTRACT §3.2).

    ASKED OF THE PANE FIRST. `title_panes` stamps `@perch-slot-id` on every pane it names, so the
    ordinary answer is a lookup and no arithmetic at all.

    THE FALLBACK ALIGNS FROM THE END, and that is the second half of the measured defect. The old
    version was `pane_index(slot) + 1` — position in the layout, plus one for the navigator — and
    it is wrong the moment the pane count and the slot count disagree. The operator's live workspace at
    the time of the report had TWO panes and TWO slots: no navigator (it had been closed at some
    point), so `pinned` resolved to the hop pane and `hop` resolved past the end of the list and
    returned nothing. `eye hop` then wrote the layout, printed success, and repointed a pane
    that the arithmetic said did not exist.

    Slots always occupy the LAST panes of the window — the navigator is created first and every
    split goes after it — so counting backwards is right whether or not the navigator is there.
    A window with fewer panes than slots is not aligned at all and yields "": repointing a pane
    picked at random is worse than repointing none.
    """
    stamped = _pane_slots(session).get(sid)
    if stamped:
        return stamped
    mapped = (_tmux_out(["show-options", "-t", "=%s" % session, "-v",
                         _session_pane_option("slot", sid)]) or [""])[0]
    if mapped and _pane_exists(mapped):
        return mapped
    ids = [s.get("id") for s in (layout.get("slots") or ())]
    if sid not in ids:
        return ""
    panes = pane_ids(session)
    if len(panes) < len(ids):
        return ""
    return panes[len(panes) - len(ids):][ids.index(sid)]


def _pane_exists(pane):
    return bool(pane) and _run(["tmux", "display-message", "-p", "-t", pane, "#{pane_id}"]) == 0


def _retire(pane, what):
    """Get the OLD occupant of a pane out of the way, once its replacement is already in.

    The one branch in eye where getting it wrong destroys a conversation, so it is one function
    and every caller goes through it. A pane carrying eye's provenance is a BORROWED
    conversation and is sent home; anything else is eye's own placeholder or command and is
    killed. Never the other way round: `kill-pane` on a borrowed pane kills the agent
    (CONTRACT §2.1) and `break-pane` on a placeholder litters the server with junk windows.

    A release that does not take — the home session was killed while its pane was out on loan, so
    `break-pane` has nowhere to put it — leaves the pane alive and says so. The panel is then
    doubled, which is ugly and visible; the alternative is killing a live agent to tidy up.

    STRANDED COUNTS AS OURS. It is the same test as NOT_OURS by shape and the opposite by
    consequence: a pane whose move failed is a borrowed conversation whose home is gone, so it is
    the LAST thing that may be killed to tidy the panel up.
    """
    if _release(pane) != NOT_OURS:
        if _pane_exists(pane):
            sys.stderr.write(
                "eye: could not send the borrowed pane home (its session is gone?) — it is\n"
                "       still in the %s panel beside the new one. `eye release` retries.\n"
                % what)
        return
    _run(["tmux", "kill-pane", "-t", pane])


def _settle(layout, session):
    """Put the arrangement back after a pane came or went.

    A join or a split changes the geometry, so the arrangement is no longer the one that was
    sized: measured after a first-run fill, the navigator had grown to 97 columns and the
    conversation was squeezed to 35.

    ...UNLESS SOMETHING IS STACKED. `even-horizontal` puts every pane in one row by definition,
    so on a layout with a board above the Conductor it would flatten the column into a fourth
    panel — silently, which is the worst way to find out.

    SKIPPING IT WAS ONLY HALF AN ANSWER, and the other half is the defect measured tonight.
    The operator's layout is stacked and has no navigator, so this function did nothing at all to the
    row: `_size_navigator` returns early with no navigator to size, and no width was restored by
    anything else. `join-pane -h` takes its space from the pane it lands beside, so every hop and
    every pick moved the border a little further left — the Conductor at 160 columns and the hop
    panel at 54, which reads from the operator's chair as "prefix j resizes the hop pane". The
    picker itself is innocent; the repoint that follows it is not.

    So the stacked branch restores the row's widths EXPLICITLY, which is the same job
    `even-horizontal` does on the row that is allowed to have it — `row_widths` is that arithmetic
    (the layout's own `size` fields), and `_size_row` applies it by slot stamp.
    """
    if ws.has_stack(layout):
        _size_row(session, layout)
    else:
        _run(["tmux", "select-layout", "-t", session, "even-horizontal"])
    _size_navigator(session, layout)
    title_panes(layout, session)


def _size_row(session, layout):
    """Put the row's slots back at the widths the layout asks for. The stacked layout's stand-in
    for `even-horizontal`.

    THE WINDOW IS ASKED, NOT THE TERMINAL. `_size_navigator` reads `_terminal_size()` first and
    that is right for it — it runs on the build path, where the process that is about to create
    the window owns the tty. This runs after a hop, which reaches here from `run-shell` or from
    inside a `display-popup`: the calling process's tty is then the popup's 80 columns, or none at
    all, and neither is the window being divided. `#{window_width}` is the window itself, always.

    NO WIDTH, NO RESIZE. An unknown window width means the sizes cannot be computed, and a guessed
    width would move the borders somewhere nobody asked for — worse than the drift.

    EVERY PANE IS RESOLVED BY ITS `@perch-slot-id` STAMP (CONTRACT §3.2, and 86bec0f's whole
    point), and a slot whose stamp resolves to nothing is SKIPPED rather than guessed at: resizing
    a pane picked by position is how the wrong panel gets squeezed, which is the bug class this
    fix belongs to rather than a new one.
    """
    total = _tmux_out(["display-message", "-p", "-t", session, "#{window_width}"])
    total = int(total[0]) if total and total[0].isdigit() else 0
    if not total:
        return
    # RESERVED FROM THE NUMBER `_size_navigator` WILL ACTUALLY APPLY, which is measured against
    # the terminal rather than the window (`_sizing_total`). Reserving a differently-derived
    # figure would leave the two resizes fighting over the columns between them.
    navigator = _navigator_cols(_sizing_total(session)) if ws.has_navigator(layout) else 0
    for sid, cols in ws.row_widths(layout, total, navigator):
        pane = _slot_pane(layout, session, sid)
        if not pane:
            continue
        _run(["tmux", "resize-pane", "-t", pane, "-x", str(cols)])


def _repoint(layout, sid):
    """Point a slot's pane at its target, driving tmux. Silent when the workspace is not running
    — configuring a slot before opening it is normal, not an error, and is what `eye hop` does
    on a machine where nothing has been opened yet.

    THIS IS THE LIVE HALF OF EVERY VERB. `eye hop`, `eye hop --set`, `eye hop --prev`,
    `eye pin`, `eye slot` and `eye pick` all write the layout and then come here; without
    it they were config editors that printed success while the panel in front of the operator carried on
    running the old thing.

    Three paths, and which one applies is the whole design: a LOCAL session is moved in with
    `join-pane` (native, no nesting, no second client); a REMOTE one runs `ssh -t`; a command
    runs itself.

    THE NEW OCCUPANT ARRIVES BEFORE THE OLD ONE LEAVES, always, and that ordering is the fix for
    the measured defect rather than a detail of it. Releasing first reads better and cannot work:
    `break-pane` REMOVES the pane, so the pane id every following command targets — the
    `join-pane -t`, the `respawn-pane -t` — is a pane that no longer exists, and tmux silently
    does nothing to a live workspace that is now one panel short. Joining first also gives the
    refusals somewhere to stand: a target that is not running leaves the panel exactly as it was
    rather than blank. A local session the borrow would destroy (one window, one pane) is not
    refused: it is ATTACHED, through the command path, and never moved.
    """
    session = layout.get("session") or ws.DEFAULT_SESSION
    if not _session_exists(session):
        return
    pane = _slot_pane(layout, session, sid)
    if not pane:
        return
    slot = ws.slot_by_id(layout, sid) or {}
    local_node = observe_mod.local_node_name()
    attach_argv = None

    if ws.is_local_session_slot(slot, local_node):
        target = slot.get("target") or ""
        home = _pane_home(pane)
        if home and home[0] == target:
            # Already showing it. Not an error and not worth a round trip through somebody's
            # conversation: hopping onto the panel you are already on is a normal thing to do
            # with a cycle of three, and the honest answer is to leave it alone.
            return
        src, win, widx, windows, panecount = _session_pane(target, _agent_window(target))
        if not src:
            sys.stderr.write("eye: no session %r to join — the %s panel is unchanged\n"
                             % (target, sid))
            return
        if ws.join_would_destroy(windows, panecount):
            # Moving the only pane of the only window would destroy the session outright, name
            # and all — and no `break-pane` brings a NAME back. So it is not borrowed: the panel
            # ATTACHES to it, a second client on the same server, exactly as a remote slot
            # attaches over ssh. Hopping away kills that client and never the session, which is
            # the property that matters (the Hop view: removing a representation leaves
            # the session alive).
            #
            # THIS USED TO REFUSE, and the refusal was the Windows bug. Every local psmux session
            # on the Windows machine has one window and one pane, so every local pick was refused. The
            # refusal went to stderr inside `run-shell -b`, where nobody reads it, AFTER
            # `cmd_pick` had saved the layout. The layout said `scroller` while the panel kept
            # showing that session (the operator, 2026-09-30: "it still keeps it open"; measured by job
            # 20260930-143556-9ad557).
            if target == session:
                sys.stderr.write("eye: %r is this workspace; the %s panel cannot show itself\n"
                                 % (target, sid))
                return
            attach_argv = ws.local_attach_argv(slot)
        if attach_argv is None:
            for command in ws.join_commands(src, pane, target, win, widx):
                _run(command)
            # psmux 3.3.8 does not implement arbitrary pane user options.
            # Mirror the provenance in destination-session options keyed by the
            # stable pane id so release remains lossless on native Windows.
            if os.name == "nt" and _pane_exists(src):
                for kind, value in (("home-session", target), ("home-window", win),
                                    ("home-index", widx)):
                    _run(["tmux", "set-option", "-t", "=%s" % session,
                          _session_pane_option(kind, src), str(value or "")])
            # `join-pane` ADDS a pane beside the old one rather than replacing it, which is what
            # makes the ordering above possible: the replacement is in and holding the space
            # before the thing it replaces is asked to leave.
            _retire(pane, sid)
            _settle(layout, session)
            return

    argv = attach_argv if attach_argv is not None else \
        ws.slot_command(slot, local_node, host=_host_for(slot.get("node") or ""))
    if argv is None and slot.get("kind") == ws.SLOT_SESSION and slot.get("target") \
            and slot.get("node") and slot.get("node") != local_node:
        # A SESSION on a node with no address: a READ-ONLY view through the operator's relay,
        # if one is named (`_relay_for`). Never a command slot: a relay is for watching a lane,
        # and a command run through it would be typing by another name.
        via_host, relay = _relay_for(slot.get("node"))
        if via_host:
            argv = ws.relay_attach_argv(via_host, relay, slot["target"], slot.get("socket") or "")
            if argv is None:
                sys.stderr.write("eye: that session's name is not a name eye passes through a "
                                 "relay — the %s panel is unchanged\n" % sid)
                return
        elif relay:
            sys.stderr.write("eye: %s\n" % relay)
    remote_cmd = (slot.get("kind") == ws.SLOT_COMMAND and slot.get("command")
                  and slot.get("node") and slot.get("node") != local_node)
    if argv is None and ((slot.get("kind") == ws.SLOT_SESSION and slot.get("target"))
                         or remote_cmd):
        # A remote session whose node has no ssh target (unknown here and on the fleet host, or
        # its `ssh=` label or name was refused, which `_host_for` has said). There is no
        # address to ssh to, so there is nothing to put in the pane — and blanking a live panel to
        # say so is the one outcome worse than saying nothing.
        refused = ws.slot_refusal(slot, local_node)
        if refused:
            # Not unreachable but REFUSED: a session name, socket or command eye will not put
            # into a command for another host. Said without repeating it; nothing is run.
            sys.stderr.write("eye: the slot on %s gets nothing: %s — the %s panel is unchanged\n"
                             % (_shown_node(slot.get("node")), refused, sid))
            return
        sys.stderr.write("eye: no address for node %r — the %s panel is unchanged\n"
                         % (slot.get("node") or "?", sid))
        return
    # THE SAME PATH RESOLUTION THE BUILD DOES. A repoint that ran the bare name would work at
    # build time and fail on the next hop, which is the worst of the two.
    argv, note = ws.resolve_argv(argv, _which)
    # AN EMPTY SLOT IS RESPAWNED WITH ITS FILLER, not with a message. Without this the build's
    # good filler pane is immediately overwritten by the old dead-end text — the first-run defect
    # surviving its own fix, because the repoint runs afterwards and knew nothing about it.
    placeholder = "slot '%s' has no target yet" % sid
    filler = ""
    if note:
        placeholder = note
    elif not argv:
        filler = _shell_command([_eye_bin(), "fill", sid])
    label = slot.get("target") or sid
    if _pane_home(pane):
        # THE PANE IS A BORROWED CONVERSATION AND `respawn-pane -k` WOULD KILL IT. Pointing a
        # session slot at a command is an ordinary thing to do — `eye slot hop --cmd vim` — and
        # doing it while the panel holds a live agent must not be how that agent dies. Spawn
        # beside, then send the borrowed one home: the same order as the join path.
        command = ws.spawn_beside_command(pane, argv, placeholder, label=label, filler=filler,
                                          shell=_shell_kind())
        if command:
            _run(command)
            _retire(pane, sid)
            _settle(layout, session)
            return
    command = ws.respawn_command(pane, argv, placeholder, label=label, filler=filler,
                                 shell=_shell_kind())
    if command:
        _run(command)
    title_panes(layout, session)


def _shown_node(node):
    """A node name for a refusal message: itself when it is a plain name, else `?`."""
    return node if isinstance(node, str) and ws.SSH_TARGET_RE.fullmatch(node) else "?"


def _shown_session(name):
    """A session name for a message about a session eye did NOT open: itself when it is a
    plain name (`ws.REMOTE_SESSION_RE`), else the words `that session`. A name off the bus is
    never printed raw on a refusal or error path."""
    plain = isinstance(name, str) and ws.REMOTE_SESSION_RE.fullmatch(name)
    return name if plain else "that session"


_SSH_WARNED = set()


def _warn_ssh(problem):
    """Say once per run why a node has no ssh target (a refused `ssh=` label or node name)."""
    if problem and problem not in _SSH_WARNED:
        _SSH_WARNED.add(problem)
        sys.stderr.write("eye: %s\n" % problem)


def _host_for(node):
    """The ssh target for a remote node: its `ssh=` label in the runner inventory, else its
    name, and NEVER its `host=` label (an API address; loopback behind a tunnel). This
    machine's inventory first, then the fleet host's (`_FLEET_HOSTS`, or the copy saved on disk
    by the last fleet round trip of another process).

    "" when there is none, and also when the target is REFUSED (loopback, or not a plain
    `[user@]host`): the reason goes to stderr once, and the fleet's answer is not used in its
    place."""
    if not node:
        return ""
    target = skein.host_for(node)
    if target:
        if ws.ssh_target_problem(target):
            _warn_ssh("node %s: its ssh target was refused" % (
                node if ws.SSH_TARGET_RE.fullmatch(node) else "?"))
            return ""
        return target
    problem = skein.ssh_problem(node)
    if problem:
        _warn_ssh(problem)
        return ""
    target = _FLEET_HOSTS.get(node, "") or _load_fleet_hosts().get(node, "")
    return target if target and not ws.ssh_target_problem(target) else ""


def _save(layout, message):
    if not ws.write_layout(layout):
        sys.stderr.write("eye: could not save the layout\n")
        return 1
    sys.stderr.write("eye: %s\n" % message)
    return 0


def main(argv):
    verb, args = argv[0], argv[1:]
    bad = socket_problem()
    if bad:
        sys.stderr.write("eye: %s\n" % bad)
        return 2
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
    if verb == "pick":
        return cmd_pick(args)
    if verb == "release":
        return cmd_release(args)
    if verb == "fill":
        return cmd_fill(args)
    if verb == "repoint":
        return cmd_repoint(args)
    if verb == "focus":
        return cmd_focus(args)
    sys.stderr.write("eye: unknown workspace verb %r\n" % verb)
    return 2
