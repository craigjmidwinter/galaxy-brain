"""Conformance suite for the VT emulator (galaxybrain/tui/vt.py).

Cell-exact assertions, not smoke tests: each case feeds a real byte stream and
checks the exact grid cell, cursor position, or flattened row that a tmux-driven
terminal would produce. The two bugs the handoff calls out — `?1049` ordering and
wide-char continuation cells — get their own dedicated classes because getting
them wrong is silent, so only a pointed assertion catches a regression.

Standard library only; run with `python3 -m unittest tests.test_tui_vt`.
"""
from __future__ import annotations

import unittest

from galaxybrain.tui import vt
from galaxybrain.tui.vt import (
    A_BOLD, A_DIM, A_ITALIC, A_REVERSE, A_STRIKE, A_UNDERLINE, Screen,
)


def esc(s):
    """Encode a text stream (with `\\x1b` etc.) to the bytes `feed` expects."""
    return s.encode("utf-8")


class SGRTest(unittest.TestCase):
    """SGR params must land the right fg/bg/attrs on the written cell."""

    def setUp(self):
        self.s = Screen(4, 20)

    def _pen(self, r=0, c=0):
        return self.s.grid[r][c]

    def test_basic_colours(self):
        self.s.feed(esc("\x1b[31;42mX"))
        cell = self._pen()
        self.assertEqual(cell.text, "X")
        self.assertEqual(cell.fg, 1)      # 31 -> red index 1
        self.assertEqual(cell.bg, 2)      # 42 -> green index 2

    def test_bright_colours(self):
        self.s.feed(esc("\x1b[92;101mY"))
        cell = self._pen()
        self.assertEqual(cell.fg, 10)     # 92 -> bright green 8+2
        self.assertEqual(cell.bg, 9)      # 101 -> bright red 8+1

    def test_attributes_set_and_clear(self):
        self.s.feed(esc("\x1b[1;3;4;7;9mA"))
        a = self._pen(0, 0).attrs
        self.assertTrue(a & A_BOLD and a & A_ITALIC and a & A_UNDERLINE
                        and a & A_REVERSE and a & A_STRIKE)
        # 22 clears bold+dim, 24 underline, 27 reverse — italic/strike remain.
        self.s.feed(esc("\x1b[22;24;27mB"))
        b = self._pen(0, 1).attrs
        self.assertFalse(b & A_BOLD)
        self.assertFalse(b & A_UNDERLINE)
        self.assertFalse(b & A_REVERSE)
        self.assertTrue(b & A_ITALIC)
        self.assertTrue(b & A_STRIKE)

    def test_dim_cleared_by_22(self):
        self.s.feed(esc("\x1b[2mA\x1b[22mB"))
        self.assertTrue(self._pen(0, 0).attrs & A_DIM)
        self.assertFalse(self._pen(0, 1).attrs & A_DIM)

    def test_reset_clears_everything(self):
        self.s.feed(esc("\x1b[1;31;42m\x1b[0mZ"))
        cell = self._pen()
        self.assertEqual(cell.fg, None)
        self.assertEqual(cell.bg, None)
        self.assertEqual(cell.attrs, 0)

    def test_default_colour_params(self):
        self.s.feed(esc("\x1b[31;42m\x1b[39;49mQ"))
        cell = self._pen()
        self.assertIsNone(cell.fg)
        self.assertIsNone(cell.bg)

    def test_256_colour(self):
        self.s.feed(esc("\x1b[38;5;196;48;5;21mC"))
        cell = self._pen()
        self.assertEqual(cell.fg, 196)
        self.assertEqual(cell.bg, 21)

    def test_truecolor(self):
        self.s.feed(esc("\x1b[38;2;10;20;30;48;2;40;50;60mT"))
        cell = self._pen()
        self.assertEqual(cell.fg, (10, 20, 30))
        self.assertEqual(cell.bg, (40, 50, 60))


class CursorMotionTest(unittest.TestCase):
    def setUp(self):
        self.s = Screen(10, 20)

    def test_cup_absolute_is_one_based(self):
        self.s.feed(esc("\x1b[3;5H"))
        self.assertEqual(self.s.cursor, (2, 4))     # row 3 col 5 -> (2,4)

    def test_cup_defaults_to_home(self):
        self.s.feed(esc("\x1b[5;5H\x1b[H"))
        self.assertEqual(self.s.cursor, (0, 0))

    def test_relative_moves(self):
        self.s.feed(esc("\x1b[5;5H"))               # -> (4, 4)
        self.s.feed(esc("\x1b[2A"))
        self.assertEqual(self.s.cursor, (2, 4))
        self.s.feed(esc("\x1b[3B"))
        self.assertEqual(self.s.cursor, (5, 4))
        self.s.feed(esc("\x1b[2C"))
        self.assertEqual(self.s.cursor, (5, 6))
        self.s.feed(esc("\x1b[4D"))
        self.assertEqual(self.s.cursor, (5, 2))

    def test_move_defaults_to_one(self):
        self.s.feed(esc("\x1b[5;5H\x1b[A"))
        self.assertEqual(self.s.cursor, (3, 4))

    def test_edge_clamping(self):
        self.s.feed(esc("\x1b[1;1H\x1b[10A\x1b[10D"))
        self.assertEqual(self.s.cursor, (0, 0))
        self.s.feed(esc("\x1b[99B\x1b[99C"))
        self.assertEqual(self.s.cursor, (9, 19))

    def test_column_and_row_absolute(self):
        self.s.feed(esc("\x1b[5;5H\x1b[10G"))
        self.assertEqual(self.s.cursor, (4, 9))     # CHA to column 10
        self.s.feed(esc("\x1b[3d"))
        self.assertEqual(self.s.cursor, (2, 9))     # VPA to row 3


class EraseTest(unittest.TestCase):
    def setUp(self):
        self.s = Screen(3, 5)
        self.s.feed(esc("AAAAA\x1b[2;1HBBBBB\x1b[3;1HCCCCC"))

    def test_el_0_cursor_to_end(self):
        self.s.feed(esc("\x1b[2;3H\x1b[0K"))
        self.assertEqual(self.s.row_text(1), "BB   ")

    def test_el_1_start_to_cursor(self):
        self.s.feed(esc("\x1b[2;3H\x1b[1K"))
        self.assertEqual(self.s.row_text(1), "   BB")

    def test_el_2_whole_line(self):
        self.s.feed(esc("\x1b[2;3H\x1b[2K"))
        self.assertEqual(self.s.row_text(1), "     ")

    def test_ed_0_cursor_to_end(self):
        self.s.feed(esc("\x1b[2;3H\x1b[0J"))
        self.assertEqual(self.s.row_text(0), "AAAAA")
        self.assertEqual(self.s.row_text(1), "BB   ")
        self.assertEqual(self.s.row_text(2), "     ")

    def test_ed_1_start_to_cursor(self):
        self.s.feed(esc("\x1b[2;3H\x1b[1J"))
        self.assertEqual(self.s.row_text(0), "     ")
        self.assertEqual(self.s.row_text(1), "   BB")
        self.assertEqual(self.s.row_text(2), "CCCCC")

    def test_ed_2_whole_screen(self):
        self.s.feed(esc("\x1b[2J"))
        self.assertEqual(self.s.lines(), ["     ", "     ", "     "])


class ControlAndWrapTest(unittest.TestCase):
    def test_cr_lf_bs(self):
        s = Screen(4, 10)
        s.feed(esc("abc\r"))
        self.assertEqual(s.cursor, (0, 0))
        s.feed(esc("X\n"))
        # LF moves down keeping the column; CR already reset it to 0, X wrote at 0.
        self.assertEqual(s.cursor, (1, 1))
        self.assertEqual(s.row_text(0), "Xbc       ")
        # The cursor was at column 1 (X wrote at col 0, advancing to 1), so Y/Z
        # land at columns 1 and 2 — LF preserves the column, it does not reset it.
        s.feed(esc("YZ\b"))
        self.assertEqual(s.cursor, (1, 2))
        self.assertEqual(s.row_text(1), " YZ       ")

    def test_tab(self):
        s = Screen(2, 20)
        s.feed(esc("\tX"))
        self.assertEqual(s.cursor, (0, 9))
        self.assertEqual(s.grid[0][8].text, "X")

    def test_autowrap_at_right_margin(self):
        s = Screen(3, 4)
        s.feed(esc("ABCD"))
        # Cursor parks on the last column with a deferred wrap; nothing has moved.
        self.assertEqual(s.cursor, (0, 3))
        self.assertEqual(s.row_text(0), "ABCD")
        s.feed(esc("E"))
        # The next glyph performs the wrap it was holding.
        self.assertEqual(s.cursor, (1, 1))
        self.assertEqual(s.row_text(1), "E   ")

    def test_autowrap_off_overwrites_last_column(self):
        s = Screen(3, 4)
        s.feed(esc("\x1b[?7l"))
        s.feed(esc("ABCDE"))
        self.assertEqual(s.row_text(0), "ABCE")     # D overwritten by E
        self.assertEqual(s.cursor, (0, 3))


class ScrollRegionTest(unittest.TestCase):
    def test_decstbm_scroll_up_on_lf(self):
        s = Screen(5, 4)
        for i in range(5):
            s.feed(esc("\x1b[%d;1HL%d" % (i + 1, i)))   # L0..L4, one per row
        # Constrain scrolling to rows 2..4 (1-based), then feed an LF at the floor.
        s.feed(esc("\x1b[2;4r"))
        self.assertEqual(s.cursor, (0, 0))          # DECSTBM homes the cursor
        s.feed(esc("\x1b[4;1HX\n"))                 # bottom of region, then LF
        self.assertEqual(s.row_text(0), "L0  ")     # outside region: untouched
        self.assertEqual(s.row_text(1), "L2  ")     # region scrolled up
        self.assertEqual(s.row_text(2), "X3  ")     # X overwrote only L3's "L"
        self.assertEqual(s.row_text(3), "    ")     # fresh blank at region floor
        self.assertEqual(s.row_text(4), "L4  ")     # outside region: untouched

    def test_scroll_up_at_screen_bottom(self):
        s = Screen(3, 4)
        s.feed(esc("A\r\nB\r\nC"))
        self.assertEqual(s.cursor, (2, 1))
        s.feed(esc("\n"))
        self.assertEqual(s.row_text(0), "B   ")
        self.assertEqual(s.row_text(1), "C   ")
        self.assertEqual(s.row_text(2), "    ")

    def test_reverse_index_scrolls_down_at_top(self):
        s = Screen(3, 4)
        s.feed(esc("A\r\nB\r\nC\x1b[1;1H"))
        s.feed(esc("\x1bM"))                         # RI at the top row
        self.assertEqual(s.row_text(0), "    ")
        self.assertEqual(s.row_text(1), "A   ")
        self.assertEqual(s.row_text(2), "B   ")


class InsertDeleteTest(unittest.TestCase):
    def test_ich_dch(self):
        s = Screen(2, 6)
        s.feed(esc("ABCDEF\x1b[1;3H"))
        s.feed(esc("\x1b[2@"))                       # insert 2 blanks at col 3
        self.assertEqual(s.row_text(0), "AB  CD")
        s.feed(esc("\x1b[1;3H\x1b[2P"))              # delete 2 chars at col 3
        self.assertEqual(s.row_text(0), "ABCD  ")

    def test_il_dl(self):
        s = Screen(4, 3)
        s.feed(esc("AAA\x1b[2;1HBBB\x1b[3;1HCCC\x1b[4;1HDDD"))
        s.feed(esc("\x1b[2;1H\x1b[1L"))              # insert a line at row 2
        self.assertEqual(s.lines(), ["AAA", "   ", "BBB", "CCC"])
        s.feed(esc("\x1b[2;1H\x1b[1M"))              # delete it again
        self.assertEqual(s.lines(), ["AAA", "BBB", "CCC", "   "])

    def test_ech(self):
        s = Screen(1, 6)
        s.feed(esc("ABCDEF\x1b[1;2H\x1b[3X"))
        self.assertEqual(s.row_text(0), "A   EF")


class AltScreenTest(unittest.TestCase):
    """The `?1049` bug: enter/exit must preserve the primary grid AND cursor."""

    def test_enter_exit_restores_primary_and_cursor(self):
        s = Screen(4, 6)
        s.feed(esc("PRIMARY"[:6]))                   # "PRIMAR" on row 0
        s.feed(esc("\x1b[2;3H"))                     # park cursor at (1,2)
        primary_snapshot = s.lines()
        primary_cursor = s.cursor

        s.feed(esc("\x1b[?1049h"))                   # ENTER alt screen
        self.assertTrue(s.alt_screen)
        # The alt buffer opens cleared — none of the primary content bleeds in.
        self.assertEqual(s.lines(), ["      "] * 4)
        s.feed(esc("\x1b[1;1HALT"))
        self.assertEqual(s.row_text(0), "ALT   ")

        s.feed(esc("\x1b[?1049l"))                   # EXIT alt screen
        self.assertFalse(s.alt_screen)
        # Primary grid AND cursor come back exactly as they were left.
        self.assertEqual(s.lines(), primary_snapshot)
        self.assertEqual(s.cursor, primary_cursor)

    def test_alt_edits_do_not_touch_primary(self):
        s = Screen(3, 4)
        s.feed(esc("keep"))
        s.feed(esc("\x1b[?1049h\x1b[2J\x1b[1;1Hgone\x1b[?1049l"))
        self.assertEqual(s.row_text(0), "keep")

    def test_private_mode_toggles_exposed(self):
        s = Screen(3, 4)
        s.feed(esc("\x1b[?25l"))
        self.assertFalse(s.cursor_visible)
        s.feed(esc("\x1b[?25h"))
        self.assertTrue(s.cursor_visible)
        s.feed(esc("\x1b[?2004h"))
        self.assertTrue(s.bracketed_paste)


class WideCharTest(unittest.TestCase):
    """The wide-char bug: 2 cells per wide glyph, a skipped continuation, and a
    combining mark folded into (not stripped from) its base cell."""

    def test_cjk_occupies_two_cells(self):
        s = Screen(2, 6)
        s.feed("国".encode("utf-8"))
        base = s.grid[0][0]
        cont = s.grid[0][1]
        self.assertEqual(base.text, "国")
        self.assertTrue(vt.is_continuation(cont))    # zero-width placeholder
        self.assertEqual(cont.text, "")
        self.assertEqual(s.cursor, (0, 2))           # advanced by 2
        # Flattening drops the continuation, so the glyph appears exactly once.
        self.assertEqual(s.row_text(0), "国    ")
        self.assertEqual(len(s.row_text(0)), 5)      # 1 wide + 4 trailing blanks

    def test_emoji_occupies_two_cells(self):
        s = Screen(2, 6)
        s.feed("😀X".encode("utf-8"))
        self.assertEqual(s.grid[0][0].text, "😀")
        self.assertTrue(vt.is_continuation(s.grid[0][1]))
        self.assertEqual(s.grid[0][2].text, "X")     # X lands past the wide glyph
        self.assertEqual(s.cursor, (0, 3))

    def test_combining_mark_preserved(self):
        s = Screen(2, 6)
        s.feed(b"e\xcc\x81")                          # e + U+0301 combining acute
        cell = s.grid[0][0]
        self.assertEqual(cell.text, "é")        # full grapheme, not "e"
        self.assertEqual(s.cursor, (0, 1))            # a combining mark is width 0
        self.assertEqual(s.row_text(0)[0], "é"[0])

    def test_wide_char_will_not_straddle_right_margin(self):
        s = Screen(2, 3)
        s.feed(esc("AB"))                             # cursor now at col 2 (last)
        s.feed("国".encode("utf-8"))                  # cannot fit at last column
        self.assertEqual(s.row_text(0), "AB ")        # wide glyph dropped to row 1
        self.assertEqual(s.grid[1][0].text, "国")
        self.assertTrue(vt.is_continuation(s.grid[1][1]))

    def test_overwriting_wide_base_clears_continuation(self):
        s = Screen(1, 4)
        s.feed("国X".encode("utf-8"))                 # 国 at 0-1, X at 2
        s.feed(esc("\x1b[1;1Hz"))                     # overwrite base at col 0
        self.assertEqual(s.grid[0][0].text, "z")
        self.assertEqual(s.grid[0][1].text, " ")      # orphaned continuation blanked
        self.assertEqual(s.row_text(0), "z X ")


class OscTest(unittest.TestCase):
    def test_osc_2_sets_title(self):
        s = Screen(2, 10)
        s.feed(esc("\x1b]2;my session\x07rest"))
        self.assertEqual(s.title, "my session")
        self.assertEqual(s.row_text(0), "rest      ")

    def test_osc_0_sets_title(self):
        s = Screen(2, 10)
        s.feed(esc("\x1b]0;win\x1b\\"))               # ST-terminated form
        self.assertEqual(s.title, "win")

    def test_osc_8_hyperlink_tracked_not_printed(self):
        s = Screen(2, 20)
        s.feed(esc("\x1b]8;;http://x/\x07link\x1b]8;;\x07"))
        self.assertEqual(s.row_text(0), "link" + " " * 16)
        self.assertIsNone(s.hyperlink)                # closed by the empty URI


class UnknownSequenceTest(unittest.TestCase):
    def test_unknown_csi_swallowed(self):
        s = Screen(2, 10)
        s.feed(esc("\x1b[?1000hAB"))                  # mouse mode: out of scope
        self.assertEqual(s.row_text(0), "AB        ")

    def test_unknown_csi_final_swallowed(self):
        s = Screen(2, 10)
        s.feed(esc("\x1b[3ZAB"))                      # CBT: unimplemented final
        self.assertEqual(s.row_text(0), "AB        ")

    def test_device_status_report_produces_no_garbage(self):
        s = Screen(2, 10)
        s.feed(esc("\x1b[6nOK"))                      # DSR — no reply, no echo
        self.assertEqual(s.row_text(0), "OK        ")

    def test_charset_designator_swallowed(self):
        s = Screen(2, 10)
        s.feed(esc("\x1b(BAB"))                       # designate ASCII into G0
        self.assertEqual(s.row_text(0), "AB        ")


class SaveRestoreAndResetTest(unittest.TestCase):
    def test_decsc_decrc(self):
        s = Screen(4, 8)
        s.feed(esc("\x1b[2;3H\x1b[31m\x1b7"))         # save at (1,2) with red pen
        s.feed(esc("\x1b[4;8H\x1b[0m"))               # move + clear pen
        s.feed(esc("\x1b8Z"))                         # restore, then write Z
        self.assertEqual(s.cursor, (1, 3))            # (1,2)+1 after writing Z
        self.assertEqual(s.grid[1][2].text, "Z")
        self.assertEqual(s.grid[1][2].fg, 1)          # red pen restored

    def test_ris_resets(self):
        s = Screen(3, 5)
        s.feed(esc("\x1b[31mAAAAA\x1b[2;1HBB"))
        s.feed(esc("\x1bc"))                          # RIS
        self.assertEqual(s.cursor, (0, 0))
        self.assertEqual(s.lines(), ["     ", "     ", "     "])
        s.feed(esc("x"))
        self.assertIsNone(s.grid[0][0].fg)            # pen reset too


class ResizeTest(unittest.TestCase):
    def test_shrink_truncates(self):
        s = Screen(3, 6)
        s.feed(esc("ABCDEF\x1b[2;1HGHIJKL"))
        s.resize(2, 4)
        self.assertEqual(s.rows, 2)
        self.assertEqual(s.cols, 4)
        self.assertEqual(s.lines(), ["ABCD", "GHIJ"])

    def test_grow_pads_with_blanks(self):
        s = Screen(1, 3)
        s.feed(esc("XYZ"))
        s.resize(2, 5)
        self.assertEqual(s.row_text(0), "XYZ  ")
        self.assertEqual(s.row_text(1), "     ")

    def test_split_multibyte_across_feeds(self):
        s = Screen(1, 4)
        raw = "国".encode("utf-8")                    # 3 bytes
        s.feed(raw[:1])
        s.feed(raw[1:])                                # completed on the 2nd feed
        self.assertEqual(s.grid[0][0].text, "国")



class REPTest(unittest.TestCase):
    """REP (CSI Ps b) — repeat the last graphic character.

    Only terminals whose terminfo declares `rep` ever receive these, which in fab's matrix means
    Ghostty and nothing else. An emulator that ignores REP reports a MANGLED frame for a session
    that the real terminal rendered correctly, so every capture taken under Ghostty would lie in
    exactly the places runs live: column padding and rule fills.
    """

    def test_repeats_last_character(self):
        s = Screen(2, 10)
        s.feed(esc("-\x1b[4bX"))
        self.assertEqual(s.lines()[0], "-----X    ")

    def test_repeats_a_multibyte_glyph(self):
        # The case that matters: the box-drawing rule fab draws its frame from.
        s = Screen(2, 10)
        s.feed(esc("\u2500\x1b[3b|"))
        self.assertEqual(s.lines()[0], "\u2500\u2500\u2500\u2500|     ")

    def test_default_param_repeats_once(self):
        s = Screen(2, 10)
        s.feed(esc("a\x1b[b"))
        self.assertEqual(s.lines()[0], "aa        ")

    def test_no_preceding_graphic_is_a_noop(self):
        # ECMA-48 leaves this undefined; a no-op is the only reading that cannot corrupt.
        s = Screen(2, 10)
        s.feed(esc("\x1b[5b"))
        self.assertEqual(s.lines()[0], " " * 10)

    def test_repeat_honours_wrap(self):
        s = Screen(2, 4)
        s.feed(esc("x\x1b[5b"))
        self.assertEqual(s.lines()[0], "xxxx")
        self.assertEqual(s.lines()[1], "xx  ")

    def test_repeat_carries_the_current_pen(self):
        s = Screen(1, 6)
        s.feed(esc("\x1b[31m*\x1b[2b"))
        for c in range(3):
            self.assertEqual(s.grid[0][c].fg, 1)

    def test_absurd_count_is_capped_not_hung(self):
        s = Screen(2, 5)
        s.feed(esc("z\x1b[999999b"))
        self.assertEqual(len(s.lines()), 2)

if __name__ == "__main__":
    unittest.main()
