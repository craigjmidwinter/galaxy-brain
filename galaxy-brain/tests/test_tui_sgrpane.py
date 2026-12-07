"""`sgrpane` — the SGR parser that turns a captured tmux pane into a cell grid.

220 lines with ZERO coverage until 2026-08-25: all nine of its functions were never entered by
any test. Found by tracing the tui suite and asking which top-level defs never run — the same
question that found three unreachable guards in `yamlsubset.py`, one level up from `raise` to
`def`.

The module is pure by design (text in, grid out, no tmux and no curses), so the only reason it
had no tests is that nobody wrote them. Its docstring makes three claims that are load-bearing
for what a reader SEES in an attached session, and each is now pinned:

  * trailing spaces are real cells carrying `bg` — stripping them is the specific mistake the
    `capture-pane -N` flag exists to make possible to avoid;
  * a double-width glyph occupies TWO grid columns, the second a continuation cell whose text
    is "", so downstream column arithmetic stays exact;
  * `flatten_row` skips continuations to recover the original line.

Every expected value below was produced by running the parser, not read off the source.
"""
from __future__ import annotations

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain.tui import sgrpane  # noqa: E402

ESC = "\x1b"


class SgrPaneTest(unittest.TestCase):

    def cells(self, text, row=0):
        return sgrpane.render(text)[row]

    # --- the claim the -N flag exists for -----------------------------------

    def test_trailing_spaces_are_real_cells_that_carry_background(self):
        """The load-bearing one. `capture-pane -N` preserves these and a strip would lose them.

        A parser that trimmed trailing whitespace would silently drop the coloured run at the
        end of every line — the thing that makes a highlighted row look highlighted to its
        right edge.
        """
        row = self.cells(ESC + "[41m  ")
        self.assertEqual(2, len(row), "trailing spaces were stripped")
        for cell in row:
            self.assertEqual(" ", cell.text)
            self.assertEqual(1, cell.bg, "a trailing space lost its background")

    # --- width, and the continuation cell -----------------------------------

    def test_a_double_width_glyph_occupies_two_columns(self):
        row = self.cells("世x")
        self.assertEqual(3, len(row), "a wide glyph did not take two grid columns")
        self.assertEqual("世", row[0].text)
        self.assertEqual("", row[1].text, "the second column must be an empty continuation")
        self.assertTrue(sgrpane.is_continuation(row[1]))
        self.assertFalse(sgrpane.is_continuation(row[0]))
        self.assertEqual("x", row[2].text)

    def test_flatten_row_recovers_the_line(self):
        self.assertEqual("世x", sgrpane.flatten_row(self.cells("世x")))
        self.assertEqual("plain", sgrpane.flatten_row(self.cells("plain")))

    def test_the_continuation_skip_in_flatten_row_is_inert(self):
        """An honest test for a filter that cannot be observed.

        `flatten_row` filters `c.text != ""` and its docstring calls this "skipping continuation
        cells". It is INERT: a continuation's text is "" and joining "" contributes nothing, so
        removing the filter changes no output. I proved this by deleting it and watching all
        twelve tests still pass — my first version of this test claimed to verify the skip and
        could not have.

        The filter is harmless and documents intent, so it stays. What is actually load-bearing
        is the property that MAKES it inert — a continuation carries no text — and that is
        pinned above, where doctoring `is_continuation` to return False is detected.
        """
        row = self.cells("世x")
        self.assertEqual("世x", "".join(c.text for c in row),
                         "a continuation contributed text, which would make the filter "
                         "load-bearing after all — re-read flatten_row")

    # --- the colour forms ---------------------------------------------------

    def test_the_four_colour_forms(self):
        self.assertEqual(1, self.cells(ESC + "[31mX")[0].fg, "standard 0-7")
        self.assertEqual(9, self.cells(ESC + "[91mX")[0].fg, "bright maps to 8-15")
        self.assertEqual(196, self.cells(ESC + "[38;5;196mX")[0].fg, "256-cube")
        self.assertEqual((10, 20, 30), self.cells(ESC + "[38;2;10;20;30mX")[0].fg,
                         "truecolor is an (r, g, b) tuple")

    def test_background_uses_the_same_forms(self):
        self.assertEqual(21, self.cells(ESC + "[48;5;21mX")[0].bg)
        self.assertEqual((1, 2, 3), self.cells(ESC + "[48;2;1;2;3mX")[0].bg)

    def test_default_is_None_not_a_colour_number(self):
        """`None` means "the terminal's default", which is not the same as colour 0."""
        cell = self.cells("X")[0]
        self.assertIsNone(cell.fg)
        self.assertIsNone(cell.bg)
        self.assertEqual(0, cell.attrs)

    # --- attributes ---------------------------------------------------------

    def test_attributes_combine_as_a_bitmask(self):
        self.assertEqual(sgrpane.A_BOLD | sgrpane.A_UNDERLINE,
                         self.cells(ESC + "[1;4mX")[0].attrs)

    def test_reset_clears_colour_and_attributes_mid_line(self):
        row = self.cells(ESC + "[1;31ma" + ESC + "[0mb")
        self.assertEqual(1, row[0].fg)
        self.assertEqual(sgrpane.A_BOLD, row[0].attrs)
        self.assertIsNone(row[1].fg, "reset did not clear the foreground")
        self.assertEqual(0, row[1].attrs, "reset did not clear the attributes")

    # --- shape --------------------------------------------------------------

    def test_each_input_line_is_one_row(self):
        grid = sgrpane.render("one\ntwo\nthree")
        self.assertEqual(3, len(grid))
        self.assertEqual(["one", "two", "three"],
                         [sgrpane.flatten_row(r) for r in grid])

    def test_cols_pads_or_truncates_to_an_exact_width(self):
        narrow = sgrpane.render("abcdef", cols=3)[0]
        self.assertEqual(3, len(narrow), "cols did not truncate")
        padded = sgrpane.render("ab", cols=5)[0]
        self.assertEqual(5, len(padded), "cols did not pad")
        self.assertEqual("ab   ", "".join(c.text for c in padded))

    def test_an_empty_input_is_not_a_crash(self):
        """A pane can legitimately be empty; the TUI still has to draw a frame."""
        for text in ("", "\n"):
            grid = sgrpane.render(text)
            self.assertIsInstance(grid, list)
            for row in grid:
                self.assertEqual("", sgrpane.flatten_row(row))

    def test_an_unknown_escape_does_not_leak_into_the_text(self):
        """Only SGR is expected here, but a stray sequence must not print as glyphs."""
        row = self.cells(ESC + "[?25lX")
        self.assertNotIn("[", sgrpane.flatten_row(row),
                         "an escape sequence was rendered as literal text")


if __name__ == "__main__":
    unittest.main()
