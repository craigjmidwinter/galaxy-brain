"""_stem_screen — the curses chrome for `cockpit`. The only file with a tty.

Layout, top to bottom, and the shape is k9s's because the grammar is worth
copying exactly:

    header    7 lines   context block | keybinding hints | wordmark
    prompt    3 lines   ONLY while `:` or `/` is open — it INSERTS, pushing the
                        table down, rather than overlaying it, so nothing you
                        were reading is hidden by the thing you are typing
    content   flex      bordered; the title lives IN the top border
    crumbs    1 line    where you are, plus the freshness readout
    flash     1 line    transient, decays after FLASH_SECS, never accumulates

IT REFLOWS, WHICH K9S DOES NOT. k9s pins a 50-column info block beside a
26-column wordmark, so at 80 columns the hint block is annihilated and its
answer is a manual `--headless` flag. Here the wordmark drops first, then the
whole header collapses to one line, and a short terminal goes headless by
itself. Breakpoints are in `header_mode`.

NO EMOJI ANYWHERE. k9s puts 🐶 in its prompt and ships a `noIcons` flag because
width-2 glyphs with uneven terminal support break column arithmetic. Box
drawing is safe on tmux-256color and carries the same weight.
"""
import curses
import time

import _stem_tui as T

FLASH_SECS = 6.0
LOGO_W = 26
INFO_W = 34
HEADER_H = 7
PROMPT_H = 3

WORDMARK = ["┌─┐┌─┐┌─┐┬┌─┌─┐┬┌┬┐",
            "│  │ ││  ├┴┐├─┘│ │ ",
            "└─┘└─┘└─┘┴ ┴┴  ┴ ┴ "]

# key, label — column-major, six rows max, exactly as k9s fills its hint block.
HINTS = [("↑↓/jk", "move"), ("enter", "drill in"), ("esc", "back"),
         (":", "command"), ("/", "filter"), ("?", "help"),
         ("a", "asks"), ("f", "fleet"), ("r", "runners"),
         ("j", "jobs"), ("ctrl-r", "refresh"), (":q", "quit")]

_PAIRS = {}


def init_colors():
    """One curses pair per palette colour on the base background, plus one
    inverted pair per colour for the cursor row.

    THE CURSOR TAKES THE ROW'S OWN COLOUR AS ITS BACKGROUND — black on
    orangered for a failed row, black on green for a healthy one. It is the
    single most alive detail in k9s and the reason a flat one-accent highlight
    is strictly worse: selecting a row must never destroy the status it was
    telling you."""
    curses.start_color()
    try:
        curses.use_default_colors()
    except curses.error:
        pass
    n = 1
    for name, (_hex, idx) in sorted(T.PALETTE.items()):
        try:
            curses.init_pair(n, idx, -1)
            _PAIRS[name] = n
            n += 1
            curses.init_pair(n, T.PALETTE["bg0"][1], idx)
            _PAIRS["sel:" + name] = n
            n += 1
        except curses.error:
            _PAIRS.setdefault(name, 0)
    return _PAIRS


def attr(name, bold=False):
    pair = _PAIRS.get(name, 0)
    a = curses.color_pair(pair) if pair else 0
    return a | (curses.A_BOLD if bold else 0)


def put(win, y, x, text, name="fg", bold=False, cols=None):
    """Write clipped to the window. curses raises on the bottom-right cell of
    any window; that is a library quirk and never an error worth surfacing."""
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w:
        return
    text = T.elide(text, (cols if cols is not None else w - x))
    try:
        win.addstr(y, x, text, attr(name, bold))
    except curses.error:
        pass


def header_mode(w, h):
    """full | nologo | oneline — see the module docstring on why this exists."""
    if h < 20:
        return "oneline"
    if w >= 110:
        return "full"
    if w >= 88:
        return "nologo"
    return "oneline"


class Screen(object):
    def __init__(self, stdscr):
        self.scr = stdscr
        self.flash_text = ""
        self.flash_kind = "dim"
        self.flash_at = 0.0

    def flash(self, text, kind="dim"):
        self.flash_text, self.flash_kind, self.flash_at = text, kind, time.time()

    # -- header ---------------------------------------------------------------

    def draw_header(self, y, w, ctx, mode):
        if mode == "oneline":
            put(self.scr, y, 0, "cockpit", "purple", True)
            put(self.scr, y, 8, " ".join("%s %s" % (k, v) for k, v in ctx), "dim")
            return 1
        for i, (label, value) in enumerate(ctx[:HEADER_H]):
            put(self.scr, y + i, 1, T.pad(label + ":", 9), "dim")
            put(self.scr, y + i, 10, T.elide(value, INFO_W - 11), "cyan")
        hint_x = INFO_W
        hint_w = w - INFO_W - (LOGO_W if mode == "full" else 0)
        self.draw_hints(y, hint_x, hint_w)
        if mode == "full":
            for i, line in enumerate(WORDMARK):
                put(self.scr, y + i, w - LOGO_W + 2, line, "purple", True)
            put(self.scr, y + 3, w - LOGO_W + 2, "read only", "dim")
        return HEADER_H

    def draw_hints(self, y, x, w):
        """Column-major, six rows, keys bold and padded to the widest key in
        THEIR OWN column — which is what makes the block read as columns rather
        than as a ragged list."""
        rows = 6
        cols = [HINTS[i:i + rows] for i in range(0, len(HINTS), rows)]
        cx = x
        for col in cols:
            kw = max(len(k) for k, _ in col)
            cw = kw + 2 + max(len(v) for _, v in col) + 2
            if cx + cw > x + w:
                break
            for i, (key, label) in enumerate(col):
                put(self.scr, y + i, cx + 1, T.pad(key, kw, "right"), "blue", True)
                put(self.scr, y + i, cx + kw + 2, label, "white")
            cx += cw

    # -- content --------------------------------------------------------------

    def draw_box(self, y, x, h, w, title_text, focused=True):
        colour = "blue" if focused else "grey"
        put(self.scr, y, x, "┌" + "─" * (w - 2) + "┐", colour)
        for i in range(1, h - 1):
            put(self.scr, y + i, x, "│", colour)
            put(self.scr, y + i, x + w - 1, "│", colour)
        put(self.scr, y + h - 1, x, "└" + "─" * (w - 2) + "┘", colour)
        self.draw_title(y, x + 2, title_text)

    def draw_title(self, y, x, frame_title):
        """The title is drawn INTO the top border, and its three parts are
        three different colours: the noun bold, the scope, the count. The
        filter suffix is the only reverse-video thing on the whole screen,
        which is why "why am I only seeing three rows" never needs thinking
        about."""
        i = x
        head, _, rest = frame_title.partition("[")
        noun, _, scope = head.partition("(")
        put(self.scr, y, i, noun, "fg", True)
        i += T.width(noun)
        if scope:
            put(self.scr, y, i, "(" + scope, "purple", True)
            i += T.width(scope) + 1
        count, _, filt = rest.partition("]")
        put(self.scr, y, i, "[" + count + "]", "amber", True)
        i += T.width(count) + 2
        if filt.strip():
            try:
                self.scr.addstr(y, i, " " + filt.strip() + " ",
                                attr("green", True) | curses.A_REVERSE)
            except curses.error:
                pass

    def draw_table(self, y, x, h, w, columns, rows, pads, keep, cursor,
                   marks, kind, state_key):
        """One colour per row, and the cursor inverts using that same colour."""
        hx = x
        for i in keep:
            put(self.scr, y, hx, T.pad(columns[i]["title"].upper(), pads[i]),
                "white", True)
            hx += pads[i] + T.COL_GUTTER
        for r in range(h - 1):
            idx = r + max(0, cursor - (h - 2))
            if idx >= len(rows):
                break
            row = rows[idx]
            colour = T.severity(kind, row.get(state_key))
            sel = idx == cursor
            name = ("sel:" + colour) if sel else colour
            cx = x
            for i in keep:
                cell = T.pad(str(row.get(columns[i]["key"], "")), pads[i])
                put(self.scr, y + 1 + r, cx, cell, name, sel)
                cx += pads[i] + T.COL_GUTTER
            mark = marks.get(row.get("id"))
            if mark:
                # THE RESERVED GUTTER, never appended to the cell text — k9s
                # appends and its columns twitch a character wider the instant
                # any value changes.
                put(self.scr, y + 1 + r, x - 1,
                    "▸" if mark == "new" else "·",
                    "green" if mark == "new" else "amber", True)

    # -- prompt, crumbs, flash -------------------------------------------------

    def draw_prompt(self, y, w, mode, buf, ghost):
        colour = "cyan" if mode == ":" else "green"
        put(self.scr, y, 0, "┌" + "─" * (w - 2) + "┐", colour)
        put(self.scr, y + 1, 0, "│", colour)
        put(self.scr, y + 1, w - 1, "│", colour)
        put(self.scr, y + 2, 0, "└" + "─" * (w - 2) + "┘", colour)
        put(self.scr, y + 1, 2, mode, colour, True)
        put(self.scr, y + 1, 4, buf, "fg", True)
        if ghost:
            put(self.scr, y + 1, 4 + T.width(buf), ghost, "dim")

    def draw_crumbs(self, y, w, crumbs, fresh):
        x = 0
        for i, name in enumerate(crumbs):
            live = i == len(crumbs) - 1
            chip = " <%s> " % name
            try:
                self.scr.addstr(y, x, chip,
                                attr("sel:amber" if live else "sel:cyan", True))
            except curses.error:
                pass
            x += len(chip)
        text, colour = fresh
        put(self.scr, y, max(x + 1, w - len(text) - 8), "⟳ " + text, colour)

    def draw_flash(self, y, w):
        if not self.flash_text:
            return
        if time.time() - self.flash_at > FLASH_SECS:
            self.flash_text = ""
            return
        put(self.scr, y, 1, self.flash_text, self.flash_kind, True)
