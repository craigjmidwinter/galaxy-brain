"""vt — a small, cell-exact VT emulator for the shells the TUI itself FORKS.

WHY THIS EXISTS, and why it is deliberately tiny. The Fabric TUI forks its own
interactive shells (a login shell in a project dir, `less`, `vim`, a Claude Code
session). Their raw byte stream is nothing like a captured tmux pane: Claude
Code alone emits megabytes with ZERO line feeds, placing every glyph by absolute
cursor addressing. Nothing can be appended; the stream has to be *emulated*. So
this module turns bytes into a `rows x cols` grid of `Cell`s plus a cursor, and a
curses painter (`panes.py`, not this file) draws that grid. Keeping the two apart
is what makes this one testable: it is PURE — no PTY, no curses, no I/O.

WHY NOT A GENERAL EMULATOR. The reputation for difficulty belongs to
general-purpose emulators — DEC charsets, DA/DSR replies, sixel, mouse, IME —
none of which a forked shell needs. cc-cockpit's HANDOFF-TUI §4 measured the real
scope against 8.5 MB of live logs (Claude Code, vim, less, CJK, emoji, combining
marks, scroll regions, alt-screen) and it is small: ~26 CSI finals, 7 ESC finals,
4 DEC private modes, OSC 0/2/8, 4 C0 controls, ~30 SGR params. Anything outside
that set is CONSUMED AND IGNORED — never echoed as garbage bytes. This file
implements exactly that scope and no more.

THE TWO BUGS THE HANDOFF SAYS EVERYONE HITS, handled here on purpose:

  (a) `?1049` alt-screen ORDERING. On ENTER the order is save-cursor -> switch to
      the alt buffer -> clear it; on EXIT it is switch back to primary -> restore
      cursor. Get the branch order wrong and ~3% of cells silently corrupt with
      nothing pointing at the cause. See `_set_private_mode`.

  (b) WIDE-CHAR CONTINUATION CELLS. A double-width glyph (CJK / emoji) occupies
      TWO grid cells: the base cell holds the whole grapheme, and the cell to its
      right is a zero-width CONTINUATION placeholder (`text == ""`) that a painter
      must NOT draw and that flattening MUST skip. And a combining mark is folded
      into its base cell's text rather than dropped — flattening with `ch[0]`
      would silently eat it. See `_put`.

SKIP RESIZE REFLOW, on purpose. tmux itself does not reflow — content at column
70 is DESTROYED when a pane goes 80->50, and full-screen apps redraw on SIGWINCH
anyway. So `resize` truncates on shrink and pads on grow; it never rewraps. That
is correct behaviour, not a shortcut.

THE PAINTER CONTRACT (so `panes.py` can be built against this):

  * `Cell` is a namedtuple `(text, fg, bg, attrs)`.
      - `text`  the full grapheme (`"a"`, `"国"`, `"é"`), `" "` for a blank
                cell, or `""` for a wide-char continuation placeholder — skip it.
      - `fg`/`bg` are `None` (default), an `int` 0-255 (a palette index), or an
                `(r, g, b)` tuple (truecolor). The painter maps those to curses.
      - `attrs` is a bitmask of the `A_*` constants in this module.
  * `Screen.grid` is a `list` of `rows` rows, each a `list` of `cols` `Cell`s.
  * `Screen.cursor_row` / `.cursor_col` (and `.cursor`) give the cursor position.
  * `Screen.title`, `.hyperlink`, `.cursor_visible`, `.autowrap`,
    `.bracketed_paste`, `.alt_screen` expose the rest of the exposed state.
  * `Screen.row_text(r)` flattens a row to a string, dropping continuation cells
    and preserving combining marks; `Screen.lines()` does the whole grid.

Python 3.8, standard library only (CONTRACT §0.1): `codecs` + `unicodedata`.
"""
from __future__ import annotations

import codecs
import unicodedata
from collections import namedtuple

# --- attributes -----------------------------------------------------------
# A small bitmask, one bit per SGR-settable attribute we keep. The painter owns
# the translation to curses (A_BOLD, A_DIM, ...); we stay free of curses so the
# grid can be asserted on in a plain unittest.
A_BOLD = 0x01
A_DIM = 0x02
A_ITALIC = 0x04
A_UNDERLINE = 0x08
A_REVERSE = 0x10
A_STRIKE = 0x20


# `text` is the FULL grapheme, never a single codepoint — that is what keeps a
# combining mark ("é") intact. A continuation cell carries `text == ""`.
Cell = namedtuple("Cell", ("text", "fg", "bg", "attrs"))


def is_continuation(cell):
    """True for the zero-width right half of a wide glyph — never drawn.

    A painter walks a row left to right advancing by display width; the base
    cell already reserved both columns, so its continuation must be stepped over
    rather than painted, or every wide glyph would print twice a column late.
    """
    return cell.text == ""


def char_width(ch):
    """Display columns for one codepoint: 0 (combining), 2 (wide), else 1.

    `unicodedata` (stdlib) is the whole width table. `combining` catches the
    marks that fold onto a previous glyph; East-Asian width `W`/`F` catches CJK
    and the emoji that terminals render double-wide. Everything else is one
    column — the common case, kept last and cheap.
    """
    if unicodedata.combining(ch):
        return 0
    if ch in ("​", "‌", "‍", "﻿"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


class Screen:
    """A `rows x cols` grid of `Cell`s with a cursor, fed raw terminal bytes.

    Feed bytes with `feed(data)`; read the result off `grid` + `cursor`. Every
    method is pure state mutation — there is no I/O anywhere in this class, which
    is exactly why the conformance suite can drive it byte for byte.
    """

    def __init__(self, rows=24, cols=80):
        self.rows = int(rows)
        self.cols = int(cols)
        # UTF-8 arrives in arbitrary chunks off a pty, so a multibyte codepoint
        # can straddle two `feed` calls. An incremental decoder holds the tail
        # between calls; `errors="replace"` turns real garbage into U+FFFD rather
        # than raising inside the read loop.
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._reset(full=True)

    # -- lifecycle ---------------------------------------------------------
    def _reset(self, full):
        """Bring the screen to power-on state. `full` also rebuilds the grids.

        Split from `__init__` because ESC c (RIS) resets everything *except* the
        already-allocated dimensions, and reusing this keeps the two definitions
        of "clean state" from drifting apart.
        """
        self.cx = 0
        self.cy = 0
        self.fg = None
        self.bg = None
        self.attrs = 0
        self.top = 0
        self.bot = self.rows - 1
        self.autowrap = True
        self.cursor_visible = True
        self.bracketed_paste = False
        self.alt_screen = False
        self.title = ""
        self.hyperlink = None
        # Deferred right-margin wrap: writing the last column leaves the cursor
        # ON it with this flag set; the NEXT printable glyph wraps first. Without
        # the defer, a line that exactly fills the width would wrap one glyph too
        # early and blank the final column.
        self._wrap_pending = False
        # DECSC / SCOSC save slot, and a SEPARATE slot for ?1049 so an app's own
        # cursor save cannot be clobbered by entering the alt screen.
        self._saved = None
        self._saved_1049 = None
        self._tabs = set(range(0, self.cols, 8))
        # Parser state, persisted across `feed` calls so an escape split over two
        # reads still parses. States: ground / esc / csi / osc / osc_esc / charset.
        self._state = "ground"
        self._csi = ""
        self._osc = ""
        self._last_base = (None, None)
        # The last GRAPHIC character written, for REP (CSI Ps b). ncurses emits REP only
        # when the terminfo entry declares `rep` -- among the terminals fab is used on that
        # is Ghostty and nothing else, which is precisely why a frame that is byte-perfect
        # under xterm-256color/tmux-256color arrives compressed under xterm-ghostty. An
        # emulator that ignores REP silently loses those runs (padding spaces, rule fills)
        # and reports a mangled frame that the real terminal never showed.
        self._last_graphic = None
        if full:
            self._primary = self._blank_grid()
            self._alt = self._blank_grid()
            self.grid = self._primary

    def _blank_grid(self):
        return [self._blank_row() for _ in range(self.rows)]

    def _blank_row(self):
        # Structural blank: default fg/bg. Erase/scroll use `_bce_row` instead so
        # the current background colour fills the gap (background-colour erase,
        # which is what tmux does and what cell-exactness against it requires).
        return [Cell(" ", None, None, 0) for _ in range(self.cols)]

    def _bce(self):
        return Cell(" ", None, self.bg, 0)

    def _bce_row(self):
        return [self._bce() for _ in range(self.cols)]

    # -- public read surface ----------------------------------------------
    @property
    def cursor_row(self):
        return self.cy

    @property
    def cursor_col(self):
        return self.cx

    @property
    def cursor(self):
        """(row, col) — a painter positions its hardware cursor from this."""
        return (self.cy, self.cx)

    def cell(self, r, c):
        return self.grid[r][c]

    def row_text(self, r):
        """Flatten one row to a string: continuation cells vanish, marks stay.

        Continuation cells hold `""` and so contribute nothing; base cells hold
        their whole grapheme, so a wide glyph appears once and a combining mark
        rides along with its base. This is the correct flatten — `ch[0]` here
        would drop every accent and print half of every CJK pair.
        """
        return "".join(cell.text for cell in self.grid[r])

    def lines(self):
        return [self.row_text(r) for r in range(self.rows)]

    # -- feed / parse ------------------------------------------------------
    def feed(self, data):
        """Consume a chunk of raw terminal bytes, updating the grid in place."""
        for ch in self._decoder.decode(data):
            self._consume(ch)

    def _consume(self, ch):
        state = self._state
        if state == "ground":
            self._ground(ch)
        elif state == "esc":
            self._esc(ch)
        elif state == "csi":
            self._csi_byte(ch)
        elif state == "osc":
            self._osc_byte(ch)
        elif state == "osc_esc":
            # We are one byte past an ESC seen inside an OSC string; a string
            # terminator is ESC \, so this byte ends the OSC regardless.
            self._dispatch_osc(self._osc)
            self._state = "ground"
            self._osc = ""
        elif state == "charset":
            # ESC ( / ) / * / + designates a G-set charset; the single following
            # byte is the charset id. Out of scope, so swallow it and move on.
            self._state = "ground"

    def _ground(self, ch):
        o = ord(ch)
        if o == 0x1B:               # ESC
            self._state = "esc"
        elif o == 0x08:             # BS
            self.cx = max(0, self.cx - 1)
            self._wrap_pending = False
        elif o == 0x09:             # HT
            self._tab()
        elif o == 0x0A or o == 0x0B or o == 0x0C:   # LF / VT / FF all index down
            self._index()
        elif o == 0x0D:             # CR
            self.cx = 0
            self._wrap_pending = False
        elif o == 0x07:             # BEL — no-op (no audible bell in a grid)
            pass
        elif o < 0x20 or o == 0x7F:
            # Other C0 controls and DEL carry no glyph; ignore rather than print.
            pass
        else:
            self._put(ch)

    def _esc(self, ch):
        if ch == "[":
            self._state = "csi"
            self._csi = ""
        elif ch == "]":
            self._state = "osc"
            self._osc = ""
        elif ch in "()*+":
            self._state = "charset"
        elif ch == "7":            # DECSC — save cursor + SGR
            self._save_cursor()
            self._state = "ground"
        elif ch == "8":            # DECRC — restore cursor + SGR
            self._restore_cursor()
            self._state = "ground"
        elif ch == "D":            # IND — index (down, scroll at bottom)
            self._index()
            self._state = "ground"
        elif ch == "M":            # RI — reverse index (up, scroll at top)
            self._reverse_index()
            self._state = "ground"
        elif ch == "E":            # NEL — next line
            self.cx = 0
            self._index()
            self._state = "ground"
        elif ch == "H":            # HTS — set a tab stop at the cursor column
            self._tabs.add(self.cx)
            self._state = "ground"
        elif ch == "c":            # RIS — full reset
            self._primary = self._blank_grid()
            self._alt = self._blank_grid()
            self.grid = self._primary
            self._reset(full=False)
        else:
            # ESC = / ESC > (keypad), ESC \ (ST), and any other single-byte
            # escape are out of scope: consume and return to ground.
            self._state = "ground"

    # -- CSI ---------------------------------------------------------------
    def _csi_byte(self, ch):
        o = ord(ch)
        if 0x40 <= o <= 0x7E:
            self._dispatch_csi(ch, self._csi)
            self._state = "ground"
            self._csi = ""
        else:
            # Parameter (0x30-0x3f, incl. '?' and ';') or intermediate (0x20-0x2f)
            # byte — keep collecting until the final arrives.
            self._csi += ch

    def _dispatch_csi(self, final, buf):
        private = buf.startswith("?")
        if private:
            buf = buf[1:]
        params = _parse_params(buf)

        if private and final in ("h", "l"):
            self._set_private_mode(params, final == "h")
            return
        if final in ("h", "l"):
            return              # non-private SM/RM: none in scope, swallow

        if final == "A":                        # CUU
            self._move(self.cy - _arg(params, 0), self.cx)
        elif final == "B":                      # CUD
            self._move(self.cy + _arg(params, 0), self.cx)
        elif final in ("C", "a"):               # CUF / HPR
            self._move(self.cy, self.cx + _arg(params, 0))
        elif final == "D":                      # CUB
            self._move(self.cy, self.cx - _arg(params, 0))
        elif final == "E":                      # CNL
            self._move(self.cy + _arg(params, 0), 0)
        elif final == "F":                      # CPL
            self._move(self.cy - _arg(params, 0), 0)
        elif final in ("G", "`"):               # CHA / HPA — absolute column
            self._move(self.cy, _arg(params, 0) - 1)
        elif final == "d":                      # VPA — absolute row
            self._move(_arg(params, 0) - 1, self.cx)
        elif final in ("H", "f"):               # CUP / HVP
            self._move(_arg(params, 0) - 1, _arg(params, 1) - 1)
        elif final == "J":                      # ED
            self._erase_display(_raw(params, 0))
        elif final == "K":                      # EL
            self._erase_line(_raw(params, 0))
        elif final == "L":                      # IL
            self._insert_lines(_arg(params, 0))
        elif final == "M":                      # DL
            self._delete_lines(_arg(params, 0))
        elif final == "@":                      # ICH
            self._insert_chars(_arg(params, 0))
        elif final == "P":                      # DCH
            self._delete_chars(_arg(params, 0))
        elif final == "b":                      # REP — repeat the last graphic character
            self._repeat(_arg(params, 0))
        elif final == "X":                      # ECH
            self._erase_chars(_arg(params, 0))
        elif final == "S":                      # SU — scroll up
            self._scroll_up(_arg(params, 0))
        elif final == "T":                      # SD — scroll down
            self._scroll_down(_arg(params, 0))
        elif final == "r":                      # DECSTBM — scroll region
            self._set_region(params)
        elif final == "s":                      # SCOSC — save cursor
            if not params:
                self._save_cursor()
        elif final == "u":                      # SCORC — restore cursor
            self._restore_cursor()
        elif final == "m":                      # SGR
            self._sgr(params)
        else:
            # DSR (n), DA (c), and anything else: no reply is possible in a pure
            # emulator and none is needed, so consume and ignore.
            pass

    def _set_private_mode(self, params, enable):
        """DEC private mode set/reset (CSI ? Pn h / l).

        This is where the `?1049` alt-screen bug lives; the ordering below is the
        whole point of the function and is commented accordingly.
        """
        for n in params:
            if n == 7:
                self.autowrap = enable
                if not enable:
                    self._wrap_pending = False
            elif n == 25:
                self.cursor_visible = enable
            elif n == 2004:
                self.bracketed_paste = enable
            elif n == 1049:
                if enable and not self.alt_screen:
                    # ENTER: save cursor FIRST, THEN switch, THEN clear. The
                    # save has to precede the switch or it records a cursor that
                    # already belongs to the alt buffer; the clear has to follow
                    # it or the app opens onto stale primary content.
                    self._saved_1049 = self._cursor_state()
                    self.grid = self._alt
                    self.alt_screen = True
                    self._clear_alt()
                elif not enable and self.alt_screen:
                    # EXIT: switch back to primary FIRST, THEN restore. Restoring
                    # before the switch would move the alt cursor and then throw
                    # the buffer away — the classic ~3% corruption.
                    self.grid = self._primary
                    self.alt_screen = False
                    self._restore_cursor_state(self._saved_1049)
                    self._saved_1049 = None
            # Every other private mode (mouse, bracketed variants, origin, ...)
            # is out of scope: silently consumed by falling through.

    def _clear_alt(self):
        for r in range(self.rows):
            self._alt[r] = self._blank_row()
        self._wrap_pending = False

    # -- SGR ---------------------------------------------------------------
    def _sgr(self, params):
        """Apply a Select-Graphic-Rendition run to the current pen.

        The ~30 params in scope, grouped: 0 reset; 1/2/3/4/7/9 set an attribute
        and 22/23/24/27/29 clear it; 30-37/90-97 + 39 foreground; 40-47/100-107 +
        49 background; and 38/48 with a `5;n` (256-colour) or `2;r;g;b`
        (truecolor) tail. `i` steps by hand because those tails consume params.
        """
        if not params:
            params = [0]
        i = 0
        n = len(params)
        while i < n:
            p = params[i]
            if p == 0:
                self.fg = None
                self.bg = None
                self.attrs = 0
            elif p == 1:
                self.attrs |= A_BOLD
            elif p == 2:
                self.attrs |= A_DIM
            elif p == 3:
                self.attrs |= A_ITALIC
            elif p == 4:
                self.attrs |= A_UNDERLINE
            elif p == 7:
                self.attrs |= A_REVERSE
            elif p == 9:
                self.attrs |= A_STRIKE
            elif p == 22:
                self.attrs &= ~(A_BOLD | A_DIM)
            elif p == 23:
                self.attrs &= ~A_ITALIC
            elif p == 24:
                self.attrs &= ~A_UNDERLINE
            elif p == 27:
                self.attrs &= ~A_REVERSE
            elif p == 29:
                self.attrs &= ~A_STRIKE
            elif 30 <= p <= 37:
                self.fg = p - 30
            elif p == 39:
                self.fg = None
            elif 90 <= p <= 97:
                self.fg = p - 90 + 8
            elif 40 <= p <= 47:
                self.bg = p - 40
            elif p == 49:
                self.bg = None
            elif 100 <= p <= 107:
                self.bg = p - 100 + 8
            elif p in (38, 48):
                colour, used = _extended_colour(params, i)
                if used:
                    if p == 38:
                        self.fg = colour
                    else:
                        self.bg = colour
                    i += used
            # Unknown params (blink 5, and the rest) are simply skipped.
            i += 1

    # -- cursor & motion ---------------------------------------------------
    def _move(self, row, col):
        self.cy = _clamp(row, 0, self.rows - 1)
        self.cx = _clamp(col, 0, self.cols - 1)
        self._wrap_pending = False

    def _tab(self):
        stops = [t for t in self._tabs if t > self.cx]
        self.cx = min(stops) if stops else self.cols - 1
        self._wrap_pending = False

    def _save_cursor(self):
        self._saved = self._cursor_state()

    def _restore_cursor(self):
        if self._saved is not None:
            self._restore_cursor_state(self._saved)

    def _cursor_state(self):
        return (self.cy, self.cx, self.fg, self.bg, self.attrs)

    def _restore_cursor_state(self, st):
        if st is None:
            self.cy = self.cx = 0
            self.fg = self.bg = None
            self.attrs = 0
        else:
            self.cy, self.cx, self.fg, self.bg, self.attrs = st
        self.cy = _clamp(self.cy, 0, self.rows - 1)
        self.cx = _clamp(self.cx, 0, self.cols - 1)
        self._wrap_pending = False

    def _index(self):
        """Move down one line, scrolling the region up if already at its floor.

        This is the shared body of LF, IND and the deferred autowrap: a line feed
        at the bottom of the scroll region does not move the cursor, it scrolls.
        """
        if self.cy == self.bot:
            self._scroll_up(1)
        elif self.cy < self.rows - 1:
            self.cy += 1

    def _reverse_index(self):
        if self.cy == self.top:
            self._scroll_down(1)
        elif self.cy > 0:
            self.cy -= 1

    # -- glyph placement ---------------------------------------------------
    def _repeat(self, count):
        """REP (CSI Ps b) — write the last graphic character `count` more times.

        ECMA-48's cheapest compression: a terminal whose terminfo declares `rep` lets ncurses
        send a run of N identical glyphs as the glyph plus `CSI N-1 b`. Ghostty declares it;
        xterm-256color and tmux-256color do not, so the SAME frame reaches Ghostty in a form no
        other terminal ever sees. Dropping REP here would make every capture of a Ghostty
        session quietly wrong in exactly the places runs live -- column padding and rule fills.

        Repetition goes through `_put`, so wrap, scroll, the current pen, and wide-glyph
        continuation cells all behave identically to the run having been sent literally. With no
        preceding graphic character REP is a no-op (ECMA-48 leaves it undefined; a no-op is the
        only reading that cannot corrupt). The count is capped at one screenful because a
        corrupt or hostile stream must not be able to spin the emulator.
        """
        ch = self._last_graphic
        if not ch:
            return
        for _ in range(max(0, min(count, self.rows * self.cols))):
            self._put(ch)

    def _put(self, ch):
        """Write one printable codepoint at the cursor, honouring width & wrap.

        The three widths are handled distinctly: a combining mark (0) folds into
        the last base cell; a wide glyph (2) claims a cell plus a continuation
        placeholder and refuses to straddle the right margin; a normal glyph (1)
        is the common path. All of them respect the deferred wrap left by a
        previous glyph that landed on the last column.
        """
        w = char_width(ch)

        if w == 0:
            br, bc = self._last_base
            if br is not None:
                base = self.grid[br][bc]
                self.grid[br][bc] = Cell(base.text + ch, base.fg, base.bg, base.attrs)
            return

        if self._wrap_pending and self.autowrap:
            self.cx = 0
            self._index()
            self._wrap_pending = False

        if w == 2 and self.cx == self.cols - 1:
            # A wide glyph cannot occupy a single trailing column. With autowrap
            # it drops to the next line; without, there is nowhere to put it.
            if self.autowrap:
                self.cx = 0
                self._index()
            else:
                return

        self._clear_neighbour(self.cy, self.cx)
        row = self.grid[self.cy]
        row[self.cx] = Cell(ch, self.fg, self.bg, self.attrs)
        self._last_base = (self.cy, self.cx)
        self._last_graphic = ch

        if w == 2 and self.cx + 1 < self.cols:
            self._clear_neighbour(self.cy, self.cx + 1)
            # The continuation carries the base pen so a background run stays
            # unbroken under the glyph, but `text == ""` marks it undrawable.
            row = self.grid[self.cy]
            row[self.cx + 1] = Cell("", self.fg, self.bg, self.attrs)

        advance = w
        if self.cx + advance >= self.cols:
            # Park on the last column and defer the wrap; do not step off-grid.
            self.cx = self.cols - 1
            self._wrap_pending = self.autowrap
        else:
            self.cx += advance

    def _clear_neighbour(self, r, c):
        """Blank a wide glyph's orphaned other-half before overwriting a cell.

        Overwriting the base of a wide glyph would strand its continuation (and
        vice versa), leaving a placeholder with no base or a base with no width.
        Blanking the partner keeps the row's display width honest.
        """
        row = self.grid[r]
        cell = row[c]
        if cell.text == "" and c > 0:                 # a continuation: clear base
            row[c - 1] = self._bce()
        elif char_width(cell.text[:1] or " ") == 2 and c + 1 < self.cols:
            if row[c + 1].text == "":                 # a base: clear continuation
                row[c + 1] = self._bce()

    # -- erase -------------------------------------------------------------
    def _erase_display(self, mode):
        if mode == 1:                       # begin-of-screen .. cursor
            for r in range(self.cy):
                self.grid[r] = self._bce_row()
            self._erase_in_row(self.cy, 0, self.cx)
        elif mode in (2, 3):                # whole screen
            for r in range(self.rows):
                self.grid[r] = self._bce_row()
        else:                               # 0: cursor .. end-of-screen
            self._erase_in_row(self.cy, self.cx, self.cols - 1)
            for r in range(self.cy + 1, self.rows):
                self.grid[r] = self._bce_row()

    def _erase_line(self, mode):
        if mode == 1:                       # begin-of-line .. cursor
            self._erase_in_row(self.cy, 0, self.cx)
        elif mode == 2:                     # whole line
            self._erase_in_row(self.cy, 0, self.cols - 1)
        else:                               # 0: cursor .. end-of-line
            self._erase_in_row(self.cy, self.cx, self.cols - 1)

    def _erase_in_row(self, r, c0, c1):
        row = self.grid[r]
        for c in range(c0, min(c1 + 1, self.cols)):
            row[c] = self._bce()

    def _erase_chars(self, count):
        self._erase_in_row(self.cy, self.cx, self.cx + count - 1)

    # -- insert / delete ---------------------------------------------------
    def _insert_chars(self, count):
        row = self.grid[self.cy]
        seg = ([self._bce() for _ in range(count)] + row[self.cx:self.cols])
        row[self.cx:self.cols] = seg[:self.cols - self.cx]

    def _delete_chars(self, count):
        row = self.grid[self.cy]
        seg = row[self.cx + count:self.cols] + [self._bce() for _ in range(count)]
        row[self.cx:self.cols] = seg[:self.cols - self.cx]

    def _insert_lines(self, count):
        if not (self.top <= self.cy <= self.bot):
            return
        seg = self.grid[self.cy:self.bot + 1]
        blanks = [self._bce_row() for _ in range(count)]
        self.grid[self.cy:self.bot + 1] = (blanks + seg)[:len(seg)]
        self.cx = 0
        self._wrap_pending = False

    def _delete_lines(self, count):
        if not (self.top <= self.cy <= self.bot):
            return
        seg = self.grid[self.cy:self.bot + 1]
        blanks = [self._bce_row() for _ in range(count)]
        self.grid[self.cy:self.bot + 1] = (seg[count:] + blanks)[:len(seg)]
        self.cx = 0
        self._wrap_pending = False

    # -- scrolling ---------------------------------------------------------
    def _scroll_up(self, count):
        top, bot = self.top, self.bot
        region = self.grid[top:bot + 1]
        blanks = [self._bce_row() for _ in range(min(count, len(region)))]
        self.grid[top:bot + 1] = (region[count:] + blanks)[:len(region)]

    def _scroll_down(self, count):
        top, bot = self.top, self.bot
        region = self.grid[top:bot + 1]
        blanks = [self._bce_row() for _ in range(min(count, len(region)))]
        self.grid[top:bot + 1] = (blanks + region)[:len(region)]

    def _set_region(self, params):
        top = _arg(params, 0) - 1
        bot = _arg(params, 1, self.rows) - 1
        if 0 <= top < bot <= self.rows - 1:
            self.top, self.bot = top, bot
        else:
            self.top, self.bot = 0, self.rows - 1
        # DECSTBM homes the cursor as a side effect (the app is about to redraw
        # the region top-down and relies on starting there).
        self.cx = 0
        self.cy = 0
        self._wrap_pending = False

    # -- OSC ---------------------------------------------------------------
    def _osc_byte(self, ch):
        o = ord(ch)
        if o == 0x07:               # BEL terminates an OSC string
            self._dispatch_osc(self._osc)
            self._state = "ground"
            self._osc = ""
        elif o == 0x1B:             # possible ST (ESC \)
            self._state = "osc_esc"
        else:
            self._osc += ch

    def _dispatch_osc(self, body):
        """Handle the three OSC codes in scope: 0/2 title, 8 hyperlink.

        Everything else (colour queries, clipboard, ...) is consumed by simply
        not matching. The title is exposed so the TUI can show a pane's name;
        the hyperlink is tracked so it is not mistaken for stray text.
        """
        if ";" in body:
            code, rest = body.split(";", 1)
        else:
            code, rest = body, ""
        if code in ("0", "2"):
            self.title = rest
        elif code == "8":
            # OSC 8 ; params ; URI  — the params field is ignored; empty URI
            # (`OSC 8 ; ;`) closes the current hyperlink.
            uri = rest.split(";", 1)[1] if ";" in rest else ""
            self.hyperlink = uri or None

    # -- resize ------------------------------------------------------------
    def resize(self, rows, cols):
        """Change grid dimensions WITHOUT reflow — truncate on shrink, pad on grow.

        tmux destroys content past the new width and full-screen apps redraw on
        SIGWINCH, so truncate-on-resize is the correct behaviour (HANDOFF §4).
        Both buffers are resized so an alt-screen app survives a resize; the
        cursor and scroll region are clamped back into bounds.
        """
        rows = max(1, int(rows))
        cols = max(1, int(cols))
        self._primary = self._resize_grid(self._primary, rows, cols)
        self._alt = self._resize_grid(self._alt, rows, cols)
        self.grid = self._alt if self.alt_screen else self._primary
        self.rows = rows
        self.cols = cols
        self.top = 0
        self.bot = rows - 1
        self.cx = _clamp(self.cx, 0, cols - 1)
        self.cy = _clamp(self.cy, 0, rows - 1)
        self._tabs = set(range(0, cols, 8))
        self._wrap_pending = False

    def _resize_grid(self, grid, rows, cols):
        out = []
        for r in range(rows):
            if r < len(grid):
                old = grid[r]
                row = old[:cols]
                if len(row) < cols:
                    row = row + [Cell(" ", None, None, 0) for _ in range(cols - len(row))]
            else:
                row = [Cell(" ", None, None, 0) for _ in range(cols)]
            out.append(row)
        return out


# --- parameter helpers ----------------------------------------------------
def _parse_params(buf):
    """CSI parameter string -> list of ints, empties as 0, junk as 0.

    Colon subparameters and intermediate bytes are out of scope, so a token that
    is not a plain decimal becomes 0 — enough to keep the dispatcher's indexing
    stable without pretending to understand a form we do not implement.
    """
    if not buf:
        return []
    out = []
    for tok in buf.split(";"):
        out.append(int(tok) if tok.isdigit() else 0)
    return out


def _arg(params, i, default=1):
    """Param `i` treating absent/zero as `default` — the CUx/CUP convention."""
    v = params[i] if i < len(params) else 0
    return v if v != 0 else default


def _raw(params, i, default=0):
    """Param `i` as-is (0 is meaningful) — the ED/EL convention."""
    return params[i] if i < len(params) else default


def _extended_colour(params, i):
    """Decode a 38/48 colour tail at index `i`. Returns (colour, params_used).

    `params_used` is how many EXTRA params past the 38/48 were eaten, so the SGR
    loop can advance past them. A `5;n` tail yields the int palette index; a
    `2;r;g;b` tail yields an `(r, g, b)` tuple; a malformed tail yields (None, 0)
    so the leader is skipped without consuming anything it should not.
    """
    if i + 1 >= len(params):
        return (None, 0)
    kind = params[i + 1]
    if kind == 5 and i + 2 < len(params):
        return (params[i + 2], 2)
    if kind == 2 and i + 4 < len(params):
        return ((params[i + 2], params[i + 3], params[i + 4]), 4)
    return (None, 0)


def _clamp(value, lo, hi):
    return lo if value < lo else hi if value > hi else value
