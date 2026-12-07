"""sgrpane — render an EXISTING tmux pane (`capture-pane -peN`) into a cell grid.

AN SGR PARSER AND NOTHING ELSE, and that is the whole point. tmux has already
run a terminal emulator over these panes, so `capture-pane -pe` hands back the
RENDERED screen with its attributes already baked into SGR escapes. Measured on
a real capture: of 136 escape sequences, all 136 are SGR — zero cursor motion,
zero erase, zero mode changes. So turning that text into a grid is a parse, not
an emulation. A shell the TUI FORKS is the opposite animal and needs the full
`vt.py`; this module must never be pointed at one.

PURE by design: text in -> a grid out. No tmux, no curses, no subprocess — a
different module runs `capture-pane` and hands us its bytes-decoded text. Purity
is exactly what makes it testable without a terminal.

The `-N` flag matters and is load-bearing: it preserves the background colour of
TRAILING SPACES (a frame grows 5.4 KB -> 9.0 KB with it). So this parser must
NOT strip trailing whitespace — those spaces carry `bg` and are real cells.

A `Cell` is (text, fg, bg, attrs):
  - text  : the glyph, INCLUDING any combining marks folded onto it. The second
            column of a double-width glyph is a continuation cell whose text is
            "" — a real grid column that draws nothing, so downstream column
            arithmetic stays exact. `flatten_row` skips it to recover the line.
  - fg/bg : None for the terminal default, an int 0-255 for an indexed colour
            (0-7 standard, 8-15 bright, 16-255 the 256-cube), or an (r, g, b)
            tuple for truecolor. Matches the shape `_cockpit_paint` proved out.
  - attrs : a bitmask of the A_* constants below.
"""
from __future__ import annotations

import re
import unicodedata
from collections import namedtuple

Cell = namedtuple("Cell", "text fg bg attrs")

# Attribute bits. Kept independent of curses (this module is pure) — the painter
# translates them to curses' A_* on the way to the screen.
A_BOLD = 1
A_DIM = 2
A_ITALIC = 4
A_UNDERLINE = 8
A_REVERSE = 16
A_STRIKE = 32

# Split a line on SGR escapes, KEEPING them (capturing group). Everything else in
# the stream between them is printable text (plus the odd stray escape we strip).
_SGR_SPLIT = re.compile(r"(\x1b\[[0-9;]*m)")

# Any non-SGR escape that could still appear (it should not in `-pe` output, but
# be safe): an OSC string (BEL- or ST-terminated), any other CSI final, or a
# lone two-byte escape. Consumed and dropped so its bytes never render as text.
_OTHER_ESC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]|\x1b.")

_NOCHANGE = object()  # sentinel: a malformed 38/48 leaves the colour untouched


def render(text, cols=None):
    """Parse `capture-pane -peN` text into a grid: a list of rows of `Cell`.

    Each `\\n`-separated line becomes one row; SGR state does NOT carry across
    the newline (a captured line is self-contained — tmux re-emits attributes
    per line). When `cols` is given the row is truncated or space-padded to
    exactly that many columns, so callers that want a fixed-width grid get one;
    with `cols=None` a row is as wide as its content, trailing background spaces
    included (the `-N` guarantee).
    """
    rows = []
    for line in (text or "").split("\n"):
        row = _render_line(line)
        if cols is not None:
            row = _fit(row, cols)
        rows.append(row)
    return rows


def flatten_row(row):
    """Recover a row's text, skipping continuation cells.

    A double-width glyph occupies two columns — the glyph then a `text == ""`
    continuation — so joining the non-continuation cells reproduces the line
    exactly once, wide chars and combining marks intact."""
    return "".join(c.text for c in row if c.text != "")


def is_continuation(cell):
    """True for the second column of a double-width glyph (draws nothing)."""
    return cell.text == ""


def _render_line(line):
    """One captured line -> a list of `Cell`."""
    fg = bg = None
    attrs = 0
    row = []
    for part in _SGR_SPLIT.split(line or ""):
        if not part:
            continue
        if part.startswith("\x1b[") and part.endswith("m"):
            fg, bg, attrs = _apply_sgr(part[2:-1], fg, bg, attrs)
            continue
        text = _OTHER_ESC.sub("", part)
        if text:
            _emit_text(text, fg, bg, attrs, row)
    return row


def _emit_text(text, fg, bg, attrs, row):
    """Append printable `text` to `row` under the current attributes.

    A zero-width mark folds onto the last real glyph rather than becoming its own
    cell (naive `ch[0]` flattening silently eats these). A double-width glyph
    emits the glyph plus an empty continuation cell so it owns two columns."""
    for ch in text:
        w = _char_cols(ch)
        if w == 0:
            for i in range(len(row) - 1, -1, -1):
                if row[i].text != "":
                    row[i] = row[i]._replace(text=row[i].text + ch)
                    break
            continue
        row.append(Cell(ch, fg, bg, attrs))
        if w == 2:
            row.append(Cell("", fg, bg, attrs))


def _char_cols(ch):
    """Display columns for one character: 0 (combining/format), 2 (wide), else 1."""
    if unicodedata.combining(ch):
        return 0
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def _apply_sgr(body, fg, bg, attrs):
    """Fold one `ESC [ ... m` parameter string into (fg, bg, attrs).

    Scope is the ~30 params a real terminal emits (HANDOFF-TUI §4): reset, the
    common attribute sets and their resets, the 16 fg/bg slots plus the bright
    ranges, and 38/48;5;n (256) and 38/48;2;r;g;b (truecolor). Anything else is
    skipped — never rendered as text."""
    parts = body.split(";") if body else [""]
    nums = [int(p) if p.isdigit() else 0 for p in parts]
    i = 0
    n = len(nums)
    while i < n:
        code = nums[i]
        if code == 0:
            fg = bg = None
            attrs = 0
        elif code == 1:
            attrs |= A_BOLD
        elif code == 2:
            attrs |= A_DIM
        elif code == 3:
            attrs |= A_ITALIC
        elif code == 4:
            attrs |= A_UNDERLINE
        elif code == 7:
            attrs |= A_REVERSE
        elif code == 9:
            attrs |= A_STRIKE
        elif code == 22:
            attrs &= ~(A_BOLD | A_DIM)
        elif code == 23:
            attrs &= ~A_ITALIC
        elif code == 24:
            attrs &= ~A_UNDERLINE
        elif code == 27:
            attrs &= ~A_REVERSE
        elif code == 29:
            attrs &= ~A_STRIKE
        elif 30 <= code <= 37:
            fg = code - 30
        elif code == 39:
            fg = None
        elif 40 <= code <= 47:
            bg = code - 40
        elif code == 49:
            bg = None
        elif 90 <= code <= 97:
            fg = code - 90 + 8
        elif 100 <= code <= 107:
            bg = code - 100 + 8
        elif code in (38, 48):
            colour, consumed = _ext_colour(nums, i)
            if colour is not _NOCHANGE:
                if code == 38:
                    fg = colour
                else:
                    bg = colour
            i += consumed
        # else: an SGR we do not model — consumed by the split, dropped here.
        i += 1
    return fg, bg, attrs


def _ext_colour(nums, i):
    """Decode a 38/48 extended colour starting at index `i`.

    Returns (value, extra_params_consumed). `;5;n` -> the int n (2 extra); `;2;r;g;b`
    -> an (r, g, b) tuple (4 extra). A truncated/unknown form changes nothing."""
    if i + 1 >= len(nums):
        return _NOCHANGE, 0
    mode = nums[i + 1]
    if mode == 5 and i + 2 < len(nums):
        return nums[i + 2], 2
    if mode == 2 and i + 4 < len(nums):
        return (nums[i + 2], nums[i + 3], nums[i + 4]), 4
    return _NOCHANGE, 0


def _fit(row, cols):
    """Truncate or space-pad a row to exactly `cols` columns (default cells)."""
    if len(row) >= cols:
        return row[:cols]
    return row + [Cell(" ", None, None, 0) for _ in range(cols - len(row))]
