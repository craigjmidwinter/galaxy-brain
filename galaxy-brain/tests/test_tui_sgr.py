"""Tests for galaxybrain.tui.sgrpane — the SGR-only renderer for existing tmux panes.

Pure text-in/grid-out, so nothing here touches tmux, curses, or the filesystem. The
load-bearing behaviours the HANDOFF calls out get their own tests: the `-N`
trailing-space background must survive, and a double-width glyph must own two grid
columns with a skipped continuation cell that flattens back to the original line.
"""
from __future__ import annotations

import unittest

from galaxybrain.tui import sgrpane
from galaxybrain.tui.sgrpane import (
    A_BOLD,
    A_REVERSE,
    A_UNDERLINE,
    Cell,
    flatten_row,
    render,
)


class RenderBasics(unittest.TestCase):
    def test_plain_line_is_default_cells(self):
        rows = render("hi")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], [
            Cell("h", None, None, 0),
            Cell("i", None, None, 0),
        ])

    def test_multiple_lines_multiple_rows(self):
        rows = render("ab\ncd\nef")
        self.assertEqual(len(rows), 3)
        self.assertEqual([flatten_row(r) for r in rows], ["ab", "cd", "ef"])

    def test_cols_pads_and_truncates(self):
        self.assertEqual(len(render("hi", cols=5)[0]), 5)
        self.assertEqual(len(render("hello world", cols=4)[0]), 4)


class Colours(unittest.TestCase):
    def test_fg_31_red_then_reset(self):
        row = render("\x1b[31mR\x1b[0mn")[0]
        self.assertEqual(row[0], Cell("R", 1, None, 0))
        self.assertEqual(row[1], Cell("n", None, None, 0))

    def test_bright_and_bg(self):
        row = render("\x1b[92;44mX")[0]
        # 92 -> bright green (8 + 2), 44 -> blue bg.
        self.assertEqual(row[0], Cell("X", 10, 4, 0))

    def test_256_colour(self):
        row = render("\x1b[38;5;208mZ")[0]
        self.assertEqual(row[0].fg, 208)
        self.assertIsNone(row[0].bg)

    def test_truecolor(self):
        row = render("\x1b[38;2;10;20;30mT")[0]
        self.assertEqual(row[0].fg, (10, 20, 30))

    def test_truecolor_bg(self):
        row = render("\x1b[48;2;1;2;3mB")[0]
        self.assertEqual(row[0].bg, (1, 2, 3))


class Attributes(unittest.TestCase):
    def test_bold_underline_reverse_bits(self):
        row = render("\x1b[1mA\x1b[4mB\x1b[7mC")[0]
        self.assertEqual(row[0].attrs, A_BOLD)
        self.assertEqual(row[1].attrs, A_BOLD | A_UNDERLINE)
        self.assertEqual(row[2].attrs, A_BOLD | A_UNDERLINE | A_REVERSE)

    def test_attribute_resets(self):
        row = render("\x1b[1;4mA\x1b[24mB\x1b[22mC")[0]
        self.assertEqual(row[0].attrs, A_BOLD | A_UNDERLINE)
        self.assertEqual(row[1].attrs, A_BOLD)        # 24 cleared underline
        self.assertEqual(row[2].attrs, 0)             # 22 cleared bold

    def test_reset_clears_colour_and_attrs(self):
        row = render("\x1b[1;31;44mA\x1b[0mB")[0]
        self.assertEqual(row[0], Cell("A", 1, 4, A_BOLD))
        self.assertEqual(row[1], Cell("B", None, None, 0))


class TrailingBackground(unittest.TestCase):
    def test_trailing_spaces_keep_bg(self):
        # The `-N` behaviour: spaces after a bg-set are real cells carrying bg,
        # and must NOT be stripped (5.4 KB -> 9.0 KB/frame rides on this).
        row = render("\x1b[41mok   ")[0]
        self.assertEqual(len(row), 5)
        for cell in row:
            self.assertEqual(cell.bg, 1)
        self.assertEqual(flatten_row(row), "ok   ")


class WideChars(unittest.TestCase):
    def test_cjk_occupies_two_cells_with_continuation(self):
        row = render("a世b")[0]  # 世 is double-width
        self.assertEqual(len(row), 4)
        self.assertEqual(row[0].text, "a")
        self.assertEqual(row[1].text, "世")
        self.assertTrue(sgrpane.is_continuation(row[2]))
        self.assertEqual(row[2].text, "")
        self.assertEqual(row[3].text, "b")

    def test_flatten_round_trips_wide(self):
        line = "x世界y"  # x 世 界 y
        row = render(line)[0]
        self.assertEqual(len(row), 6)  # 2 narrow + 2 wide*2 columns
        self.assertEqual(flatten_row(row), line)

    def test_combining_mark_stays_on_base_cell(self):
        row = render("é")[0]  # e + combining acute
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0].text, "é")
        self.assertEqual(flatten_row(row), "é")


class Robustness(unittest.TestCase):
    def test_unrecognised_sgr_param_is_skipped(self):
        # 53 (overline) is not modelled: it must be dropped, not printed, and it
        # must not corrupt the colour that follows it in the same escape.
        row = render("\x1b[53;31mQ")[0]
        self.assertEqual(row[0], Cell("Q", 1, None, 0))

    def test_non_sgr_escape_is_consumed_not_printed(self):
        # An OSC-8 hyperlink should not occur in `-pe` output, but if it does its
        # bytes must never render as visible text.
        row = render("\x1b]8;;http://x\x07link\x1b]8;;\x07")[0]
        self.assertEqual(flatten_row(row), "link")


class RealisticCapture(unittest.TestCase):
    def test_multiline_capture_with_several_runs(self):
        text = (
            "\x1b[1;32m✓\x1b[0m build ok\n"
            "\x1b[31mERR\x1b[0m \x1b[38;5;208mwarn\x1b[0m tail\n"
            "\x1b[44mstatus\x1b[0m   "
        )
        rows = render(text)
        self.assertEqual(len(rows), 3)

        # Row 0: bold-green check mark, then plain text.
        self.assertEqual(rows[0][0], Cell("✓", 2, None, A_BOLD))
        self.assertEqual(flatten_row(rows[0]), "✓ build ok")

        # Row 1: red ERR, a 256-colour warn, default tail.
        self.assertEqual(rows[1][0].fg, 1)
        warn = [c for c in rows[1] if c.fg == 208]
        self.assertEqual("".join(c.text for c in warn), "warn")
        self.assertEqual(flatten_row(rows[1]), "ERR warn tail")

        # Row 2: bg-blue status followed by default-bg trailing spaces (still cells).
        self.assertEqual(rows[2][0].bg, 4)
        self.assertEqual(flatten_row(rows[2]), "status   ")


if __name__ == "__main__":
    unittest.main()
