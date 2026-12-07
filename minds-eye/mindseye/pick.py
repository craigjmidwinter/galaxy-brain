"""The hop picker's screen — a list, a cursor, and Enter.

WHAT THIS REPLACES, and why it is eye's and not the shell's. The operator's global `prefix j` opens a
`display-popup` running `ccs`: a picker that lists the local tmux server's sessions and ends in
`switch-client`. Outside eye that is exactly right. Inside eye it is the one thing the
workspace exists to stop — selecting a session YANKS THE WHOLE CLIENT out of the arrangement
instead of repointing a panel in it, so the navigator, the board and the pinned Conductor all
vanish and the way back is to type `eye` again. The operator, naming the boundary: "fab was supposed
to handle this switching by wrapping all the sessions on the fabric."

So `C-a j` inside the workspace opens THIS, which repoints one slot and leaves everything else
where it was. The global binding is untouched (CONTRACT §3.1) and still opens `ccs` everywhere
else on the machine.

STDLIB CURSES, AND NOTHING ELSE. It runs inside `tmux display-popup -E`, which is a real terminal
with a real TTY, so a full-screen list is honest here in a way it is not in a 49-column panel —
which is why `eye fill` is a numbered `read` prompt and this is not. The two are different
situations wearing the same word.

EVERYTHING THAT DECIDES WHAT IS IN THE LIST IS IN `workspace.py` AND PURE. This file draws rows
and reports which one was chosen. That seam is what lets the merge — local tmux plus
`fab sessions --json`, deduped, marked — be tested with no curses, no tmux and no fabric.
"""
from __future__ import annotations

import os

#: Keys that move, keys that choose, keys that leave. `j`/`k` beside the arrows because the hand
#: that pressed `C-a j` to get here is already there.
_UP = ("k", "K")
_DOWN = ("j", "J")
_CHOOSE = ("\n", "\r")
_QUIT = ("q", "Q", "\x1b", "\x07")


def choose(rows, render, title="", footer=""):
    """Put `rows` on the screen and return the one chosen, or None.

    `render` is the row formatter — injected rather than imported so this file has no opinion
    about what a row IS, and so the picker and `eye pick --list-only` cannot drift into showing
    two different lists.

    Returns None for every way of not choosing: q, Esc, Ctrl-C, an empty list, a terminal curses
    cannot drive. NONE OF THOSE IS AN ERROR — cancelling a picker is the most ordinary thing that
    happens to one, and a picker that repoints a live panel on the way out would be a picker
    nobody opens twice.
    """
    rows = list(rows or ())
    if not rows:
        return None
    if os.name == "nt":
        return _numbered(rows, render, title, footer)
    try:
        import curses
    except ImportError:                                 # pragma: no cover - no curses build
        return _numbered(rows, render, title, footer)
    try:
        return curses.wrapper(_run, curses, rows, render, title, footer)
    except Exception:
        # A popup that cannot be drawn must not take the workspace down with it: the caller falls
        # back to saying so on stderr, and the panel keeps running whatever it was running.
        return None


def _numbered(rows, render, title="", footer=""):
    """TTY-only picker for native Windows, where stdlib curses is unavailable."""
    if title:
        print(title)
        print("")
    for index, row in enumerate(rows, 1):
        print("  %2d) %s" % (index, render(row)))
    if footer:
        print("")
        print("  Type a number and press Enter; blank cancels.")
    try:
        value = input("\n  > ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not value:
        return None
    try:
        return rows[int(value) - 1]
    except (ValueError, IndexError):
        return None


def _run(screen, curses, rows, render, title, footer):
    # `curses.wrapper` hands the screen in FIRST and passes everything else through after it, so
    # the module itself arrives as an ordinary argument — injected rather than imported at the
    # top, so importing this file costs nothing on a machine where the picker is never opened.
    curses.curs_set(0)
    screen.keypad(True)
    cursor = 0
    top = 0
    while True:
        height, width = screen.getmaxyx()
        head = 2 if title else 0
        foot = 1 if footer else 0
        body = max(1, height - head - foot)
        if cursor < top:
            top = cursor
        if cursor >= top + body:
            top = cursor - body + 1
        screen.erase()
        if title:
            _put(screen, 0, 0, title, width, curses.A_BOLD)
        for offset in range(body):
            index = top + offset
            if index >= len(rows):
                break
            attr = curses.A_REVERSE if index == cursor else curses.A_NORMAL
            _put(screen, head + offset, 0, "%s %s" % ("›" if index == cursor else " ",
                                                      render(rows[index])), width, attr)
        if footer:
            _put(screen, height - 1, 0, footer, width, curses.A_DIM)
        screen.refresh()

        try:
            key = screen.get_wch()
        except (KeyboardInterrupt, curses.error):
            return None
        if key == "\x1b":
            # A BARE ESC IS "CANCEL"; AN ESC WITH SOMETHING BEHIND IT IS AN ARROW KEY.
            #
            # curses reads arrows through terminfo, and terminfo's entry for them assumes the
            # APPLICATION cursor mode `keypad(True)` turns on — which tmux honours, so inside the
            # popup this never comes up. A terminal left in NORMAL mode sends `\e[B` instead,
            # curses does not recognise it, and hands over the bare `\e`: a picker that quit on
            # that would close the moment anyone reached for the down arrow, and one that merely
            # ignored it would have dead arrows. Reading the rest of the sequence answers both.
            key = _escape_sequence(curses, screen)
            if key is None:
                return None                             # nothing behind it: a real Esc
            if not key:
                continue                                # some sequence we have no meaning for
        if key in (curses.KEY_UP,) or key in _UP:
            cursor = (cursor - 1) % len(rows)
        elif key in (curses.KEY_DOWN,) or key in _DOWN:
            cursor = (cursor + 1) % len(rows)
        elif key == curses.KEY_NPAGE:
            cursor = min(len(rows) - 1, cursor + body)
        elif key == curses.KEY_PPAGE:
            cursor = max(0, cursor - body)
        elif key == curses.KEY_HOME:
            cursor = 0
        elif key == curses.KEY_END:
            cursor = len(rows) - 1
        elif key in _CHOOSE or key == curses.KEY_ENTER:
            return rows[cursor]
        elif key in _QUIT:
            return None


#: The body of a CSI/SS3 sequence, mapped onto the key curses would have given us had terminfo
#: matched it. Only the movement keys; anything else — a modified arrow, a mouse report, a paste
#: bracket — is read to its end and thrown away, which is better than letting half of it fall
#: through and be typed at the list.
_ESCAPED = {"A": "UP", "B": "DOWN", "H": "HOME", "F": "END", "5~": "PPAGE", "6~": "NPAGE"}


def _escape_sequence(curses, screen):
    """What followed an ESC: the equivalent `curses.KEY_*`, `""` for a sequence with no meaning
    here, or None for a bare ESC with nothing behind it.

    Read without blocking, so a real Esc costs nothing and still cancels immediately.
    """
    screen.nodelay(True)
    try:
        try:
            lead = screen.get_wch()
        except curses.error:
            return None                                 # nothing behind it: a real Esc
        if lead not in ("[", "O"):
            return ""
        body = ""
        for _ in range(8):
            try:
                char = screen.get_wch()
            except curses.error:
                break
            if not isinstance(char, str):
                break
            body += char
            if char.isalpha() or char == "~":           # the terminator
                break
        name = _ESCAPED.get(body)
        return getattr(curses, "KEY_" + name, "") if name else ""
    finally:
        screen.nodelay(False)


def _put(screen, y, x, text, width, attr):
    """Write one line, clipped. curses raises on a write that reaches the last cell of the last
    line, so every write is trimmed and the failure is swallowed rather than crashing a popup."""
    try:
        screen.addnstr(y, x, str(text), max(0, width - x - 1), attr)
    except Exception:
        pass
