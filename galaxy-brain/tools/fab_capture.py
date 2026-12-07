#!/usr/bin/env python3
"""Capture an EXACT frame of `fab` at a given terminal size — headless, no window, no tmux.

WHY THIS EXISTS. The narrow-terminal work needs acceptance frames at 80/100/120, and the
fleet-wide rule forbids a focusable E2E window. tmux `capture-pane` is a real terminal and
stays a valid truth source, but it drags in tmux's own status line, its own TERM, and a
process we cannot resize deterministically mid-run. This harness forks `fab` on a bare PTY
sized exactly `cols x rows`, feeds the raw byte stream into the repo's OWN VT emulator
(`agentfabric.tui.vt`, the module already conformance-tested against 8.5 MB of live logs),
and flattens the resulting grid. What you get is what a terminal's cells would hold — cell
exact, reproducible, and with no window ever created.

The state is ALWAYS a sandbox dir (CONTRACT §0.2): the fixture bus, never `~/.cockpit`.

    python3 tools/fab_capture.py --cols 80 --rows 24 --resource runners
    python3 tools/fab_capture.py --cols 100 --keys ':'      # send keys, then capture
"""
from __future__ import annotations

import argparse
import fcntl
import os
import pty
import select
import signal
import struct
import sys
import termios
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from agentfabric.tui import vt  # noqa: E402


# Key sequences as a REAL terminal sends them to a curses app, for `--keys`.
#
# The arrows are the trap. `keypad(1)` (which curses.wrapper sets) emits `smkx`, putting the
# terminal into APPLICATION CURSOR mode, and xterm-family terminfo then defines `kcuu1=\EOA`.
# So a real Up arrow arrives as ESC O A, not the ESC [ A everyone writes from memory. Send the
# latter and ncurses matches no capability, hands the app a bare ESC followed by two printable
# characters, and a palette under test appears to close itself on every arrow press — a defect
# that exists only in the harness. Measured: ESC [ A -> [27, 91, 65]; ESC O A -> [259] (KEY_UP).
KEYS = {
    "up": "\x1bOA", "down": "\x1bOB", "right": "\x1bOC", "left": "\x1bOD",
    "enter": "\r", "tab": "\t", "esc": "\x1b", "backspace": "\x7f",
    "pgdn": "\x1b[6~", "pgup": "\x1b[5~", "home": "\x1bOH", "end": "\x1bOF",
}


def expand_keys(spec):
    """Expand `<up>`-style names in a `--keys` string to the bytes a real terminal would send.
    Anything not a known name is left verbatim, so `:jobs<enter><up>` reads as it behaves."""
    out = []
    i = 0
    while i < len(spec):
        if spec[i] == "<":
            end = spec.find(">", i)
            name = spec[i + 1:end].lower() if end > i else ""
            if name in KEYS:
                out.append(KEYS[name])
                i = end + 1
                continue
        out.append(spec[i])
        i += 1
    return "".join(out)


def _set_winsize(fd, rows, cols):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def capture(cols=120, rows=30, resource=None, state=None, keys="", settle=0.9, hold=1.6,
            term="xterm-256color", scrub_terminfo=False):
    """Fork `fab` on a PTY of exactly `cols x rows`, optionally send `keys`, return the flattened
    screen as a list of `rows` strings. The child is always killed; the PTY always closed.

    `hold` is how long to keep reading AFTER the keys are sent, and it defaults above ncurses'
    ESCDELAY (1 s) on purpose: a bare ESC is the prefix of every escape sequence, so ncurses
    waits that long before concluding the user really did press Escape. A shorter hold captures
    the frame BEFORE the Escape has been acted on and makes a working `esc` look broken."""
    state = state or "/tmp/fabtui-demo"
    argv = [sys.executable, os.path.join(REPO_ROOT, "bin", "fab")]
    if resource:
        argv.append(resource)

    env = dict(os.environ)
    env["FABRIC_STATE"] = state
    env["FABRIC_BUS"] = os.path.join(state, "events.jsonl")
    env["TERM"] = term
    if scrub_terminfo:
        # Simulate a session where the terminal's private terminfo bundle is NOT on the search
        # path (ssh into the box, a launchd job, a shell that resets the environment) -- the
        # exact condition under which ncurses cannot describe TERM and degrades.
        env.pop("TERMINFO", None)
        env.pop("TERMINFO_DIRS", None)
    env["LINES"] = str(rows)
    env["COLUMNS"] = str(cols)

    pid, fd = pty.fork()
    if pid == 0:  # child
        try:
            _set_winsize(0, rows, cols)
            os.execve(argv[0], argv, env)
        finally:
            os._exit(127)

    _set_winsize(fd, rows, cols)
    screen = vt.Screen(rows, cols)

    def _pump(seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            r, _w, _x = select.select([fd], [], [], max(0.0, deadline - time.time()))
            if not r:
                continue
            try:
                data = os.read(fd, 65536)
            except OSError:
                break
            if not data:
                break
            screen.feed(data)

    try:
        _pump(settle)
        if keys:
            os.write(fd, expand_keys(keys).encode("utf-8"))
            _pump(hold)
        return list(screen.lines())
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="Headless cell-exact frame capture of fab.")
    ap.add_argument("--cols", type=int, default=120)
    ap.add_argument("--rows", type=int, default=30)
    ap.add_argument("--resource", default=None)
    ap.add_argument("--state", default="/tmp/fabtui-demo")
    ap.add_argument("--keys", default="")
    ap.add_argument("--settle", type=float, default=0.9)
    ap.add_argument("--term", default="xterm-256color")
    ap.add_argument("--scrub-terminfo", action="store_true",
                    help="drop TERMINFO/TERMINFO_DIRS so a bundle-only terminfo is unreachable")
    ap.add_argument("--rulers", action="store_true", help="print a column ruler above the frame")
    args = ap.parse_args(argv)

    lines = capture(cols=args.cols, rows=args.rows, resource=args.resource,
                    state=args.state, keys=args.keys, settle=args.settle,
                    term=args.term, scrub_terminfo=args.scrub_terminfo)
    if args.rulers:
        tens = "".join(str((i // 10) % 10) for i in range(args.cols))
        ones = "".join(str(i % 10) for i in range(args.cols))
        print(tens)
        print(ones)
    for line in lines:
        print(line.rstrip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
