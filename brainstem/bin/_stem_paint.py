"""_stem_paint — a rendered tmux pane, painted into a curses window.

AN SGR PARSER AND NOTHING ELSE, and that is the whole point. tmux has already
run a terminal emulator over these panes, so `capture-pane -pe` hands back the
RENDERED screen with its attributes intact. Measured on this machine: of 136
escape sequences in a real capture, all 136 are SGR — zero cursor motion, zero
erase, zero mode changes. Turning that into curses is a translation, not an
emulation.

WHY NOT EMULATE. Claude Code's live byte stream is a different animal — 7.8MB
of it across the pane logs contains ZERO line feeds and places every glyph by
absolute addressing, so nothing can be appended and a full VT emulator is
required to follow it. That emulator is real and measured at 274 lines, and it
is the right tool for a shell this process forks itself. It is the wrong tool
here for a reason that has nothing to do with difficulty: those sessions are
already running under tmux's PTYs, and you cannot attach a second PTY to a
process you did not fork. Rendering the live fleet "properly" would mean
killing and restarting every one of the operator's sessions.

WHAT THIS COSTS, stated rather than discovered later. A capture is 4.2ms and a
full repaint 2ms, so 4-10Hz is free. What is lost is the frames between
samples — spinner animation, nothing else, because an alt-screen pane keeps no
history and its visible screen IS its complete state. Measured: an alt-screen
pane emitting 500 lines left tmux's `history_size` unchanged. A SHELL is the
opposite and this module must never be pointed at one; see the pty path.
"""
import curses
import re

import _stem_tui as T

_SPLIT = re.compile(r"(\x1b\[[0-9;]*m)")
_OTHER = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]|\x1b.")

_pairs = {}
_next = [64]        # leave the low pairs to the chrome


def pair(fg, bg):
    """A curses pair per (fg, bg), allocated on demand and cached.

    A real Claude Code screen needs about seven. `COLOR_PAIRS` is 32767 here,
    so running out is not a scenario worth code — but the cap is honoured
    anyway, because degrading to the default pair is better than raising in a
    paint loop."""
    key = (fg, bg)
    got = _pairs.get(key)
    if got is not None:
        return got
    if _next[0] >= min(curses.COLOR_PAIRS, 32000):
        return 0
    n = _next[0]
    try:
        curses.init_pair(n, fg if fg is not None else -1,
                         bg if bg is not None else -1)
    except curses.error:
        return 0
    _pairs[key] = n
    _next[0] += 1
    return n


def runs(line):
    """[(text, fg, bg, attr)] for one captured line.

    Non-SGR escapes are stripped rather than interpreted: an OSC hyperlink or a
    stray mode set carries no glyph, and passing it through would print its
    bytes as text."""
    fg = bg = None
    at = 0
    out = []
    for part in _SPLIT.split(line or ""):
        if not part:
            continue
        if part.startswith("\x1b["):
            fg, bg, at = _sgr(part[2:-1], fg, bg, at)
            continue
        text = _OTHER.sub("", part)
        if text:
            out.append((text, fg, bg, at))
    return out


def _sgr(body, fg, bg, at):
    nums = [int(n) if n else 0 for n in (body or "0").split(";") if n.isdigit() or n == ""]
    i = 0
    while i < len(nums):
        n = nums[i]
        if n == 0:
            fg = bg = None
            at = 0
        elif n == 1:
            at |= curses.A_BOLD
        elif n == 2:
            at |= curses.A_DIM
        elif n == 3:
            at |= curses.A_ITALIC if hasattr(curses, "A_ITALIC") else curses.A_DIM
        elif n == 4:
            at |= curses.A_UNDERLINE
        elif n == 7:
            at |= curses.A_REVERSE
        elif n in (22, 23, 24, 27):
            at = 0
        elif 30 <= n <= 37:
            fg = n - 30
        elif n == 39:
            fg = None
        elif 40 <= n <= 47:
            bg = n - 40
        elif n == 49:
            bg = None
        elif 90 <= n <= 97:
            fg = n - 90 + 8
        elif 100 <= n <= 107:
            bg = n - 100 + 8
        elif n in (38, 48) and i + 2 < len(nums) and nums[i + 1] == 5:
            if n == 38:
                fg = nums[i + 2]
            else:
                bg = nums[i + 2]
            i += 2
        i += 1
    return fg, bg, at


def draw(win, y, x, h, w, lines, dim=False):
    """Paint captured lines into a window region, clipped, bottom-anchored.

    BOTTOM-ANCHORED because the interesting end of an agent pane is the end:
    the composer, the footer, the thing it just said. A top-anchored view of a
    52-row screen in a 20-row box shows the part that already scrolled past."""
    view = lines[-h:] if len(lines) > h else lines
    for r in range(h):
        if r >= len(view):
            break
        cx = x
        for text, fg, bg, at in runs(view[r]):
            if cx >= x + w:
                break
            text = T.elide(text, x + w - cx)
            if not text:
                continue
            a = curses.color_pair(pair(fg, bg)) | at
            if dim:
                # An UNFOCUSED pane is dimmed rather than hidden, so the second
                # pane stays readable while it is obvious which one has the
                # keyboard.
                a = (a | curses.A_DIM) & ~curses.A_BOLD
            try:
                win.addstr(y + r, cx, text, a)
            except curses.error:
                pass
            cx += T.width(text)
