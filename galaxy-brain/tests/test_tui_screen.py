"""Tests for the Fabric TUI curses screen's PURE logic (wave 2).

The screen is split so everything that decides a fact — the one-stack (crumbs/title/hints/esc),
the table geometry, the filter, the selection-by-id, the status->colour mapping, the hint reflow
and the freshness readout — is testable with NO terminal. These are that acceptance. Nothing here
drives real curses (the handoff's `--once`-before-the-screen rule, applied to the screen's own
logic); the curses painter only arranges the results asserted below.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain.tui import busfold
from galaxybrain.tui import model
from galaxybrain.tui import observe
from galaxybrain.tui import pins
from galaxybrain.tui import screen


def fake_resource(rows_holder, name="things", columns=("ID", "NAME")):
    """A Resource whose `build` returns whatever list `rows_holder` currently holds, so a test
    can mutate the rows under a live ViewStack (e.g. insert a row above the cursor) without any
    fold. `rows_holder` is a one-element list used as a mutable cell."""
    return model.Resource(name, (), tuple(columns), lambda _state: rows_holder[0])


def row(rid, status="ok", cells=None, fresh_ts=0):
    return model.Row(rid, status, fresh_ts, cells or {"ID": rid, "NAME": rid})


# ----- the one stack: crumbs / title / hints / esc --------------------------


class ViewStackTests(unittest.TestCase):

    def setUp(self):
        self.runners = model.resource_by_name_or_alias("runners")
        self.jobs = model.resource_by_name_or_alias("jobs")
        self.stack = screen.ViewStack(self.runners)

    def test_root_crumb_title_hints(self):
        self.assertEqual(self.stack.crumbs(), "fabric > runners")
        self.assertEqual(self.stack.title(), "RUNNERS")
        keys = [k for k, _d in self.stack.hints()]
        self.assertIn("/", keys)
        self.assertIn(":", keys)
        self.assertIn("q", keys)
        # runners has a natural child, so Enter/drill is offered here.
        self.assertIn("enter", keys)

    def test_esc_at_root_is_noop(self):
        self.assertFalse(self.stack.can_pop())
        self.assertEqual(self.stack.on_esc(), "noop")

    def test_push_resource_pushes_crumb_and_rehydrates_hints(self):
        self.stack.push_resource(self.jobs)
        self.assertEqual(self.stack.crumbs(), "fabric > runners > jobs")
        self.assertEqual(self.stack.title(), "JOBS")
        self.assertTrue(self.stack.can_pop())
        # jobs has no drill child, so Enter is NOT advertised, but Back (esc) now is.
        keys = [k for k, _d in self.stack.hints()]
        self.assertNotIn("enter", keys)
        self.assertIn("esc", keys)

    def test_esc_layered_filter_first_then_pop(self):
        # On a pushed view with a live filter, the FIRST esc clears the filter (no pop), the
        # SECOND esc pops the stack. This is the layered esc, the whole point of one stack.
        self.stack.push_resource(self.jobs)
        self.stack.set_filter("boom")
        self.assertEqual(self.stack.top.filter, "boom")

        self.assertEqual(self.stack.on_esc(), "filter-cleared")
        self.assertEqual(self.stack.top.filter, "")
        self.assertEqual(self.stack.crumbs(), "fabric > runners > jobs")  # still on jobs

        self.assertEqual(self.stack.on_esc(), "popped")
        self.assertEqual(self.stack.crumbs(), "fabric > runners")

    def test_filter_active_changes_esc_hint_only(self):
        # A filter pushes NO crumb and changes NO navigation hint — only the esc meaning flips
        # to "clear filter". Crumbs are identical with and without the filter.
        before = self.stack.crumbs()
        self.stack.set_filter("x")
        self.assertEqual(self.stack.crumbs(), before)
        self.assertIn(("esc", "clear filter"), self.stack.hints())


# ----- drill-in --------------------------------------------------------------


DRILL_BUS = "\n".join([
    '{"ts": 1000, "session": "runner/host-e", "state": "runner-health",'
    ' "fab": {"agent_auth": {"state": "ok"}}}',
    '{"ts": 1000, "session": "fsession/host-e/probe", "state": "session-started",'
    ' "sess": {"kind": "pinned"}}',
    '{"ts": 1000, "session": "job/j1", "state": "job-running",'
    ' "job": {"assignee": {"name": "host-e"}}}',
    '{"ts": 1000, "session": "job/j2", "state": "job-running",'
    ' "job": {"assignee": {"name": "someone-else"}}}',
])


class DrillTests(unittest.TestCase):

    def setUp(self):
        self.state = busfold.fold(DRILL_BUS, {}, {}, now=1000)
        self.stack = screen.ViewStack(model.resource_by_name_or_alias("runners"))

    def test_drill_pushes_child_view_filtered_to_the_runner(self):
        rows = self.stack.visible_rows(self.state)
        self.stack.sync_selection(rows)  # selects host-e (the only runner)
        self.assertTrue(self.stack.drill(self.state))

        self.assertEqual(self.stack.crumbs(), "fabric > runners > host-e")
        drilled = self.stack.visible_rows(self.state)
        # The runner's OWN session and OWN job, and NOT the job assigned to someone else.
        kinds = sorted(r.cells.get(screen.DRILL_KIND_COLUMN) for r in drilled)
        self.assertEqual(kinds, ["jobs", "sessions"])
        self.assertNotIn("j2", [r.cells.get("JOB", "") for r in drilled])
        self.assertIn(screen.DRILL_KIND_COLUMN, self.stack.top.columns())


# ----- table geometry --------------------------------------------------------


class ColumnWidthTests(unittest.TestCase):

    def test_widths_recomputed_from_data_and_header(self):
        rows = [row("a", cells={"ID": "a", "NAME": "host-e"}),
                row("bb", cells={"ID": "bb", "NAME": "x"})]
        widths = screen.column_widths(rows, ("ID", "NAME"))
        self.assertEqual(widths["ID"], 2)        # max("ID"=2, "a"=1, "bb"=2)
        self.assertEqual(widths["NAME"], len("host-e"))  # widest cell beats the 4-char header

    def test_format_row_single_space_gutter_and_no_trailing_pad(self):
        widths = {"ID": 3, "NAME": 8}
        line = screen.format_row(("ID", "NAME"), {"ID": "a", "NAME": "x"}, widths)
        # "a" padded to 3, one space, then the final column unpadded and the line rstripped.
        self.assertEqual(line, "a   x")

    def test_truncate_cell_marks_the_cut_with_one_column(self):
        self.assertEqual(screen.truncate_cell("abcdef", 4), "abc" + screen.ELLIPSIS)
        self.assertEqual(screen.truncate_cell("abc", 4), "abc")   # fits: unchanged
        self.assertEqual(screen.truncate_cell("abc", 0), "")
        self.assertEqual(len(screen.truncate_cell("abcdef", 4)), 4)  # exactly the budget

    def test_format_row_reflows_to_total_width(self):
        widths = {"ID": 3, "NAME": 20}
        line = screen.format_row(("ID", "NAME"), {"ID": "a", "NAME": "x" * 20}, widths,
                                 total_width=8)
        self.assertEqual(len(line), 8)
        self.assertTrue(line.endswith(screen.ELLIPSIS))


# ----- filter ----------------------------------------------------------------


class FilterTests(unittest.TestCase):

    def setUp(self):
        self.rows = [
            row("host-e", cells={"ID": "host-e", "NAME": "host-e"}),
            row("Mac", cells={"ID": "Mac", "NAME": "Mac"}),
            row("relay", cells={"ID": "relay", "NAME": "relay"}),
        ]

    def test_regex_filter_and_count(self):
        matched, count = screen.filter_rows(self.rows, "host")
        self.assertEqual(count, 1)
        self.assertEqual([r.id for r in matched], ["host-e"])

    def test_filter_is_case_insensitive(self):
        _matched, count = screen.filter_rows(self.rows, "MAC")
        self.assertEqual(count, 1)

    def test_empty_filter_matches_everything(self):
        matched, count = screen.filter_rows(self.rows, "")
        self.assertEqual(count, 3)
        self.assertEqual(len(matched), 3)

    def test_invalid_regex_falls_back_to_substring_not_crash(self):
        # A half-typed "(" must narrow harmlessly rather than raise.
        matched, count = screen.filter_rows(self.rows, "space(")
        self.assertEqual(count, 0)
        matched, count = screen.filter_rows(self.rows, "seed(")
        self.assertEqual(count, 0)  # literal "seed(" is in no cell


# ----- selection by id (never index) ----------------------------------------


class SelectionTests(unittest.TestCase):

    def test_selection_preserved_by_id_across_row_insert_above(self):
        holder = [[row("a"), row("b"), row("c")]]
        stack = screen.ViewStack(fake_resource(holder))

        rows = stack.visible_rows(None)
        stack.sync_selection(rows)
        stack.move_selection(None, 1)          # from a -> b
        self.assertEqual(stack.selected_id(), "b")

        # A NEW row inserts ABOVE the cursor. k9s's index-based selection would jump the cursor
        # to "a"; id-based selection must stay glued to "b".
        holder[0] = [row("z"), row("a"), row("b"), row("c")]
        rows = stack.visible_rows(None)
        stack.sync_selection(rows)
        self.assertEqual(stack.selected_id(), "b")

        stack.move_selection(None, 1)          # b -> c
        self.assertEqual(stack.selected_id(), "c")

    def test_selection_snaps_to_first_when_its_row_vanishes(self):
        holder = [[row("a"), row("b")]]
        stack = screen.ViewStack(fake_resource(holder))
        stack.sync_selection(stack.visible_rows(None))
        stack.move_selection(None, 1)
        self.assertEqual(stack.selected_id(), "b")
        holder[0] = [row("a")]                 # "b" filtered/gone
        self.assertEqual(stack.sync_selection(stack.visible_rows(None)), "a")


# ----- status -> colour slot -------------------------------------------------


class ColourSlotTests(unittest.TestCase):

    def test_status_maps_to_the_four_slots(self):
        self.assertEqual(screen.color_slot("error"), "error")
        self.assertEqual(screen.color_slot("warn"), "warn")
        self.assertEqual(screen.color_slot("ok"), "ok")
        self.assertEqual(screen.color_slot("inert"), "inert")

    def test_unknown_status_is_inert_not_an_alarm(self):
        self.assertEqual(screen.color_slot("wat"), "inert")
        self.assertEqual(screen.color_slot(""), "inert")

    def test_slots_capped_under_eight(self):
        self.assertLessEqual(len(screen.STATUS_SLOTS), 8)


# ----- reflow ----------------------------------------------------------------


class ReflowTests(unittest.TestCase):

    def setUp(self):
        self.stack = screen.ViewStack(model.resource_by_name_or_alias("runners"))
        self.hints = self.stack.hints()

    def test_reflow_non_empty_at_80_columns(self):
        lines = screen.reflow_hints(self.hints, 80)
        self.assertTrue(lines)
        self.assertTrue(any(line.strip() for line in lines))
        for line in lines:
            self.assertLessEqual(len(line), 80)

    def test_reflow_never_annihilates_hints_when_narrow(self):
        # k9s's failure is to drop the hint block at 80 cols; ours must wrap, never vanish.
        lines = screen.reflow_hints(self.hints, 20)
        self.assertTrue(any(line.strip() for line in lines))
        for line in lines:
            self.assertLessEqual(len(line), 20)

    def test_reflow_survives_absurdly_narrow(self):
        lines = screen.reflow_hints(self.hints, 3)
        self.assertTrue(any(line.strip() for line in lines))


# ----- freshness -------------------------------------------------------------


class FreshnessTests(unittest.TestCase):

    def test_fleet_freshness_reports_newest_evidence(self):
        rows = [row("a", fresh_ts=100), row("b", fresh_ts=140)]
        self.assertEqual(screen.fleet_freshness(rows, now=145), "fresh 5s")

    def test_fleet_freshness_no_evidence(self):
        rows = [row("a", fresh_ts=0), row("b", fresh_ts=0)]
        self.assertEqual(screen.fleet_freshness(rows, now=145), "no evidence")

    def test_row_freshness(self):
        self.assertEqual(screen.row_freshness(row("a", fresh_ts=100), now=160), "1m")
        self.assertEqual(screen.row_freshness(row("a", fresh_ts=0), now=160), "-")


# ----- command parsing -------------------------------------------------------


class CommandTests(unittest.TestCase):

    def test_resource_command(self):
        kind, payload = screen.parse_command(":jobs")
        self.assertEqual(kind, "resource")
        self.assertEqual(payload.name, "jobs")

    def test_alias_command(self):
        kind, payload = screen.parse_command(":ru")
        self.assertEqual(kind, "resource")
        self.assertEqual(payload.name, "runners")

    def test_quit_command(self):
        self.assertEqual(screen.parse_command(":q"), ("quit", None))
        self.assertEqual(screen.parse_command(":quit"), ("quit", None))

    def test_unknown_command(self):
        kind, payload = screen.parse_command(":nope")
        self.assertEqual(kind, "unknown")
        self.assertEqual(payload, "nope")


# ----- header composition (info block / hotkeys / titled rule / crumb chips) --


class HeaderInfoTests(unittest.TestCase):

    def setUp(self):
        self.state = busfold.fold(DRILL_BUS, {}, {}, now=1000)
        self.stack = screen.ViewStack(model.resource_by_name_or_alias("runners"))

    def test_info_block_folds_counts_and_freshness(self):
        rows = self.stack.visible_rows(self.state)
        info = screen.header_info(self.stack, self.state, rows)
        by_label = {lbl: (val, slot) for lbl, val, slot in info}
        # Counts come straight off the fold, so the header can never disagree with the table.
        self.assertEqual(by_label["Runners"][0], str(len(self.state.runners)))
        self.assertEqual(by_label["Jobs"][0], str(len(self.state.jobs)))
        # Freshness is folded into the header (D9), as the yellow metric slot, not an ad-hoc line.
        self.assertIn("Fresh", by_label)
        self.assertEqual(by_label["Fresh"][1], "metric")

    def test_info_values_carry_a_colour_slot(self):
        info = screen.header_info(self.stack, self.state, [])
        for _lbl, _val, slot in info:
            self.assertIn(slot, ("accent", "metric"))


class HeaderHotkeyTests(unittest.TestCase):

    def setUp(self):
        self.runners = model.resource_by_name_or_alias("runners")
        self.jobs = model.resource_by_name_or_alias("jobs")
        self.stack = screen.ViewStack(self.runners)

    def test_base_mnemonics_present(self):
        keys = [k for k, _a in screen.header_hotkeys(self.stack)]
        for expect in (":", "/", "enter", "d", "p", "q"):
            self.assertIn(expect, keys)

    def test_header_advertises_only_keys_that_do_something(self):
        """The header is a promise. `d`/`l`/`a`/`p` were all advertised while being complete
        no-ops -- half the block did nothing, which is worse than a smaller block, because a
        user who presses `a` and gets silence learns not to trust the header at all. `l` and `a`
        return when the PTY panes exist."""
        keys = [k for k, _a in screen.header_hotkeys(self.stack)]
        self.assertNotIn("l", keys)
        self.assertNotIn("a", keys)

    def test_esc_line_reflects_the_layered_esc(self):
        # At the root there is nothing to go back to, so no esc line is advertised.
        self.assertNotIn("esc", [k for k, _a in screen.header_hotkeys(self.stack)])
        # Pushed a view: esc means "back".
        self.stack.push_resource(self.jobs)
        self.assertIn(("esc", "back"), screen.header_hotkeys(self.stack))
        # A live filter: esc means "clear" first (the layered esc), never disagreeing with it.
        self.stack.set_filter("x")
        self.assertIn(("esc", "clear"), screen.header_hotkeys(self.stack))

    def test_grid_fits_width_and_never_drops_a_mnemonic(self):
        hk = screen.header_hotkeys(self.stack)
        for width in (120, 60, 30, 8):
            grid, key_w = screen.hotkey_grid(hk, width, max_rows=5)
            drawn = [cell for gridrow in grid for cell in gridrow if cell is not None]
            self.assertEqual(len(drawn), len(hk))   # nothing annihilated at any width
            self.assertGreaterEqual(key_w, len("<enter>"))


class TitledRuleTests(unittest.TestCase):

    def test_segments_sum_to_the_full_width(self):
        segs = screen.titled_rule_segments("Runners", 3, 80)
        self.assertEqual(sum(len(t) for t, _s in segs), 80)

    def test_name_and_count_are_present_and_styled(self):
        segs = screen.titled_rule_segments("Runners", 12, 80)
        text = "".join(t for t, _s in segs)
        self.assertIn("Runners", text)
        self.assertIn("12", text)
        # The count carries the accent slot so the rule lights it, per D2.
        self.assertIn("count", [s for _t, s in segs])

    def test_degrades_when_too_narrow_for_dashes(self):
        segs = screen.titled_rule_segments("Runners", 3, 6)
        self.assertLessEqual(sum(len(t) for t, _s in segs), 6)

    def test_label_centres_over_the_table_span_not_the_terminal(self):
        # With a narrow table on a wide terminal, the label sits over the table (the left
        # dashes are short), not floating in the empty right-hand space — a blind-judge fix.
        wide = screen.titled_rule_segments("Runners", 3, 100)
        narrow_span = screen.titled_rule_segments("Runners", 3, 100, span=30)
        self.assertEqual(sum(len(t) for t, _s in narrow_span), 100)  # still full width
        left_wide = len(wide[0][0])
        left_span = len(narrow_span[0][0])
        self.assertLess(left_span, left_wide)   # centred over 30, not over 100


class CrumbChipTests(unittest.TestCase):

    def setUp(self):
        self.stack = screen.ViewStack(model.resource_by_name_or_alias("runners"))

    def test_crumb_parts_track_the_stack(self):
        self.assertEqual(self.stack.crumb_parts(), ["fabric", "runners"])
        self.stack.push_resource(model.resource_by_name_or_alias("jobs"))
        self.assertEqual(self.stack.crumb_parts(), ["fabric", "runners", "jobs"])

    def test_last_crumb_is_the_active_accent(self):
        self.stack.push_resource(model.resource_by_name_or_alias("jobs"))
        segs = screen.crumb_segments(self.stack)
        # The deepest crumb ("jobs") is lit; the earlier ones are muted.
        active = [t for t, s in segs if s == "crumb"]
        self.assertEqual(active, ["jobs"])

    def test_narrow_keeps_the_deepest_crumb(self):
        self.stack.push_resource(model.resource_by_name_or_alias("jobs"))
        segs = screen.crumb_segments(self.stack, width=8)
        text = "".join(t for t, _s in segs)
        self.assertLessEqual(len(text), 8)
        self.assertIn("jobs", text)   # the current place survives; the root is clipped


class LabelHygieneTests(unittest.TestCase):

    def test_connection_labels_are_stripped(self):
        self.assertEqual(screen.clean_label_cell("host=192.0.2.13,os=linux"), "os=linux")

    def test_only_plumbing_collapses_to_dash(self):
        self.assertEqual(screen.clean_label_cell("host=10.0.0.1,addr=x"), "-")

    def test_non_label_values_pass_through(self):
        self.assertEqual(screen.clean_label_cell("-"), "-")
        self.assertEqual(screen.clean_label_cell("plain"), "plain")

    def test_clean_row_cells_touches_only_label_columns(self):
        cells = {"NAME": "host-e", "LABELS": "host=1.2.3.4,os=linux", "BIND": "1.2.3.4"}
        out = screen.clean_row_cells(cells)
        self.assertEqual(out["LABELS"], "os=linux")
        self.assertEqual(out["BIND"], "1.2.3.4")   # a real address column is not a label column
        self.assertEqual(out["NAME"], "host-e")


class RuleTitleTests(unittest.TestCase):

    def test_resource_rule_title_is_capitalised(self):
        stack = screen.ViewStack(model.resource_by_name_or_alias("runners"))
        self.assertEqual(stack.rule_title(), "Runners")


class RunnerColumnsTests(unittest.TestCase):
    """The runners table carries a STATUS column (and OS/JOBS) so a row's colour has a NAMED
    referent — a blind-judge finding: a colour with nothing to point at reads as arbitrary."""

    def setUp(self):
        self.runners = model.resource_by_name_or_alias("runners")
        # One up runner (linux) and one stale runner, to exercise the STATUS referent.
        bus_text = "\n".join([
            '{"ts": 1000, "session": "runner/box", "state": "runner-health",'
            ' "fab": {"jobs_running": 2, "agent_auth": {"state": "ok"}}}',
        ])
        self.state = busfold.fold(bus_text, {}, {}, now=1000)

    def test_status_os_jobs_columns_present(self):
        for col in ("STATUS", "OS", "LOAD", "DISK", "JOBS"):
            self.assertIn(col, self.runners.columns)

    def test_status_cell_is_the_runner_status_word(self):
        rows = self.runners.build(self.state)
        by_name = {r.cells["NAME"]: r for r in rows}
        self.assertEqual(by_name["box"].cells["STATUS"], "up")   # the colour's referent
        self.assertEqual(by_name["box"].cells["JOBS"], "2")

    def test_load_and_disk_columns_are_humanised(self):
        line = ('{"ts": 1000, "session": "runner/m", "state": "runner-health",'
                ' "fab": {"jobs_running": 0, "agent_auth": {"state": "ok"},'
                ' "load1": 1.5, "disk_free_bytes": 9876543210}}')
        state = busfold.fold(line, {}, {}, now=1000)
        row = model.resource_by_name_or_alias("runners").build(state)[0]
        self.assertEqual(row.cells["LOAD"], "1.50")
        self.assertEqual(row.cells["DISK"], "9.2G")   # 9876543210 bytes, binary units

    def test_missing_metrics_render_as_dash(self):
        line = ('{"ts": 1000, "session": "runner/m", "state": "runner-health",'
                ' "fab": {"jobs_running": 0, "agent_auth": {"state": "ok"}}}')
        state = busfold.fold(line, {}, {}, now=1000)
        row = model.resource_by_name_or_alias("runners").build(state)[0]
        self.assertEqual(row.cells["LOAD"], "-")
        self.assertEqual(row.cells["DISK"], "-")

    def test_os_is_promoted_out_of_labels(self):
        # os is a first-class column; it must not also be dumped back into the LABELS cell.
        inv = {"fp1": {"name": "box", "labels": {"os": "linux", "gpu": "yes"}}}
        state = busfold.fold("", inv, {}, now=1000)
        row = state and model.resource_by_name_or_alias("runners").build(state)[0]
        self.assertEqual(row.cells["OS"], "linux")
        self.assertNotIn("os=", row.cells["LABELS"])
        self.assertIn("gpu=yes", row.cells["LABELS"])   # other labels survive


class EdgeFillColumnTests(unittest.TestCase):
    """A rightmost DETAIL column carries a human summary so the grid reaches the right edge with
    real information instead of a dead zone (a blind-judge finding)."""

    def test_runners_last_column_is_a_detail_summary(self):
        runners = model.resource_by_name_or_alias("runners")
        self.assertEqual(runners.columns[-1], "DETAIL")
        bus_text = ('{"ts": 1000, "session": "runner/box", "state": "runner-health",'
                    ' "fab": {"jobs_running": 1, "agent_auth": {"state": "ok"}}}')
        state = busfold.fold(bus_text, {}, {}, now=1000)
        detail = state.runners and model.resource_by_name_or_alias("runners").build(state)[0].cells["DETAIL"]
        self.assertIn("healthy", detail)
        self.assertIn("1 job running", detail)   # singular, and a real referent for the colour

    def test_jobs_last_column_names_the_reason(self):
        jobs = model.resource_by_name_or_alias("jobs")
        self.assertEqual(jobs.columns[-1], "DETAIL")
        bus_text = "\n".join([
            '{"ts": 1000, "session": "job/j1", "state": "job-failed",'
            ' "job": {"assignee": {"name": "boxA"}}}',
            '{"ts": 1000, "session": "job/j2", "state": "job-queued"}',
        ])
        state = busfold.fold(bus_text, {}, {}, now=1000)
        by_id = {r.id: r for r in model.resource_by_name_or_alias("jobs").build(state)}
        self.assertIn("failed", by_id["j1"].cells["DETAIL"])
        self.assertIn("queued", by_id["j2"].cells["DETAIL"])

    def test_jobs_carry_requester_and_short_ref_columns(self):
        jobs = model.resource_by_name_or_alias("jobs")
        for col in ("REQUESTER", "REF"):
            self.assertIn(col, jobs.columns)
        bus_text = ('{"ts": 1000, "session": "job/j1", "state": "job-running",'
                    ' "job": {"requester": "conductor",'
                    ' "ref": "7c8f2ad33d185ba91fb71864462af5d1ea6a20ac",'
                    ' "assignee": {"name": "boxA"}}}')
        state = busfold.fold(bus_text, {}, {}, now=1000)
        row = model.resource_by_name_or_alias("jobs").build(state)[0]
        self.assertEqual(row.cells["REQUESTER"], "conductor")
        self.assertEqual(row.cells["REF"], "7c8f2ad")   # 7-char short sha
        # A job with neither renders both as `-`, never blank.
        state2 = busfold.fold('{"ts": 1000, "session": "job/j2", "state": "job-queued"}',
                              {}, {}, now=1000)
        row2 = model.resource_by_name_or_alias("jobs").build(state2)[0]
        self.assertEqual(row2.cells["REF"], "-")
        self.assertEqual(row2.cells["REQUESTER"], "-")


class BrandMarkTests(unittest.TestCase):

    def test_mark_is_a_one_line_plain_signature_not_a_logo(self):
        mark = screen.brand_mark()
        self.assertNotIn("\n", mark)          # one line — never an ASCII art block
        self.assertIn("fabric", mark)
        self.assertNotIn("█", mark)           # no block-glyph placeholder wordmark



class RepSafeTermTest(unittest.TestCase):
    """The Ghostty outline fix (`rep_safe_term`).

    Measured 2026-08-18: macOS system ncurses, given a terminfo that declares `rep`, drops long
    runs of MULTIBYTE characters from the wire entirely — neither the REP sequence nor the
    literal glyphs are emitted. At 100 columns fab put 0 `\u2500` bytes on the wire under stock
    xterm-ghostty and 182 under the same entry recompiled without `rep=`. Ghostty is the only
    terminal in fab's matrix declaring `rep`, hence the only one that loses its box.
    """

    def test_swaps_away_from_a_rep_declaring_term(self):
        self.assertEqual(
            screen.rep_safe_term("xterm-ghostty", True, colors=256), "screen-256color")

    def test_leaves_a_rep_free_term_alone(self):
        self.assertIsNone(screen.rep_safe_term("xterm-256color", False, colors=256))
        self.assertIsNone(screen.rep_safe_term("tmux-256color", False, colors=256))

    def test_no_term_is_left_alone(self):
        self.assertIsNone(screen.rep_safe_term("", True, colors=256))

    def test_never_returns_the_term_it_was_given(self):
        # A swap to the same description would be a silent no-op dressed as a fix.
        for term in screen.REP_SAFE_FALLBACKS:
            self.assertNotEqual(screen.rep_safe_term(term, True, colors=256), term)

    def test_low_colour_terminal_drops_to_an_eight_colour_entry(self):
        """8-colour terminals get an 8-colour description, never a 256-colour one.

        Was `xterm`, which declares `rep` on Linux — the low-colour half of the same defect.
        """
        chosen = screen.rep_safe_term("weird-term", True, colors=8)
        self.assertEqual("screen", chosen)
        self.assertIn(chosen, screen.REP_SAFE_FALLBACKS_8)
        self.assertNotIn(chosen, screen.REP_SAFE_FALLBACKS_256)

    def test_fallbacks_are_genuinely_rep_free_in_the_live_terminfo_db(self):
        """The one assertion that has to touch the real database.

        `rep_safe_term` cannot verify its own fallback at runtime: `curses.setupterm` does not
        reload a second description in the same process, so probing a candidate returns the
        FIRST entry's answer. The check therefore lives here, where each candidate can be
        inspected in its own subprocess against the terminfo this machine will actually use.
        """
        import subprocess
        import sys
        if os.name == "nt":
            self.skipTest("Windows has no authoritative native terminfo database")
        for candidate in screen.REP_SAFE_FALLBACKS:
            probe = (
                "import curses,sys\n"
                "try:\n"
                "    curses.setupterm(%r)\n"
                "except Exception:\n"
                "    sys.exit(2)\n"
                "sys.exit(1 if curses.tigetstr('rep') else 0)\n" % (candidate,)
            )
            rc = subprocess.call([sys.executable, "-c", probe],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if rc == 2:
                continue  # not installed on this machine; the ladder falls through to the next
            self.assertEqual(rc, 0, "%s declares `rep` and cannot be a fallback" % candidate)


class FitColumnsTest(unittest.TestCase):
    """Narrow-terminal reflow: drop whole low-priority columns, k9s-style.

    Before `fit_columns`, a table wider than the terminal was rendered by joining every column
    and truncating the LINE, so at 80 columns the runners view became a wall of `…` in which
    AUTH, AGE and DETAIL — the diagnostic columns — were the ones sacrificed, while LOAD and
    DISK survived intact. The rightmost column always lost, whatever it was.
    """

    RUNNERS = ["NAME", "STATUS", "OS", "LOAD", "DISK", "JOBS", "LABELS",
               "BIND", "AUTH", "AGE", "DETAIL"]

    def _widths(self, columns, each=8):
        return dict((c, max(len(c), each)) for c in columns)

    def test_everything_fits_when_there_is_room(self):
        w = self._widths(self.RUNNERS)
        self.assertEqual(screen.fit_columns(self.RUNNERS, w, 10000), self.RUNNERS)

    def test_survivors_keep_their_original_order(self):
        w = self._widths(self.RUNNERS)
        kept = screen.fit_columns(self.RUNNERS, w, 40)
        self.assertEqual(kept, [c for c in self.RUNNERS if c in kept])

    def test_identity_column_is_never_dropped(self):
        w = self._widths(self.RUNNERS)
        for avail in (0, 1, 5, 20, 60):
            kept = screen.fit_columns(self.RUNNERS, w, avail)
            self.assertIn("NAME", kept, "NAME dropped at avail=%d" % avail)
            self.assertTrue(kept)

    def test_diagnostics_die_before_state_and_detail(self):
        # The whole point: at a width that cannot hold everything, what an operator opened the
        # view FOR must outlive the plumbing columns.
        w = self._widths(self.RUNNERS)
        kept = screen.fit_columns(self.RUNNERS, w, 46)
        for keeper in ("NAME", "STATUS", "DETAIL"):
            self.assertIn(keeper, kept)
        for goner in ("LOAD", "DISK", "REF" if "REF" in kept else "BIND"):
            self.assertNotIn(goner, kept)

    def test_drops_lowest_priority_first(self):
        cols = ["NAME", "REQUESTER", "STATUS"]
        w = self._widths(cols)
        kept = screen.fit_columns(cols, w, 20)
        self.assertEqual(kept, ["NAME", "STATUS"])

    def test_ties_drop_the_rightmost_first(self):
        # LOAD and DISK carry the same priority; the later one should go first.
        cols = ["NAME", "LOAD", "DISK"]
        w = dict(NAME=4, LOAD=4, DISK=4)
        self.assertEqual(screen.fit_columns(cols, w, 9), ["NAME", "LOAD"])

    def test_trailing_column_is_charged_its_elastic_minimum(self):
        """The regression that elasticity fixes.

        DETAIL's natural width is a whole sentence. Charging it in full condemned columns that
        had always fitted at 120 — three of them — purely for sitting to its left. It is the
        column the painter stretches and truncates into, so it is charged what it needs to stay
        readable, not what it would like.
        """
        cols = ["NAME", "STATUS", "DETAIL"]
        w = dict(NAME=10, STATUS=6, DETAIL=200)
        avail = 10 + 6 + screen.ELASTIC_MIN + 2
        self.assertEqual(screen.fit_columns(cols, w, avail), cols)
        # One column short of that and priority takes over normally: DETAIL outranks the
        # plumbing columns but not STATUS, so at a width that cannot seat even a readable
        # DETAIL fragment the summary is what goes, not the state everyone came to read.
        self.assertEqual(screen.fit_columns(cols, w, avail - 1), ["NAME", "STATUS"])

    def test_elasticity_is_what_saves_the_full_table_at_120(self):
        # The concrete regression: charging DETAIL its natural sentence width dropped three
        # columns at 120 that had always fitted.
        cols = self.RUNNERS
        w = self._widths(cols, each=4)
        w["NAME"], w["AUTH"], w["DETAIL"] = 12, 12, 200
        natural = sum(w[c] for c in cols) + len(cols) - 1
        elastic = natural - w["DETAIL"] + screen.ELASTIC_MIN
        self.assertLess(elastic, natural)
        self.assertEqual(screen.fit_columns(cols, w, elastic), cols)

    def test_single_column_is_returned_untouched(self):
        self.assertEqual(screen.fit_columns(["NAME"], dict(NAME=99), 1), ["NAME"])

    def test_unknown_columns_get_the_default_priority(self):
        # A column added to a resource must degrade sensibly before anyone updates the table.
        cols = ["NAME", "NEWTHING", "REQUESTER"]
        w = self._widths(cols)
        kept = screen.fit_columns(cols, w, 20)
        self.assertIn("NEWTHING", kept)
        self.assertNotIn("REQUESTER", kept)


class HiddenColumnMarkerTest(unittest.TestCase):
    """Dropped columns are ANNOUNCED. A column that vanishes silently reads as a column the
    fabric does not have, and someone eventually goes looking in the wrong place for AUTH."""

    def _text(self, segs):
        return "".join(t for t, _s in segs)

    def test_marker_absent_when_nothing_was_hidden(self):
        self.assertNotIn("+", self._text(screen.titled_rule_segments("Runners", 4, 60)))

    def test_marker_reports_the_count(self):
        self.assertIn("Runners[4] +3",
                      self._text(screen.titled_rule_segments("Runners", 4, 60, hidden=3)))

    def test_rule_still_spans_exactly_the_requested_width(self):
        for width in range(14, 130):
            for hidden in (0, 2, 11):
                segs = screen.titled_rule_segments("Runners", 4, width, hidden=hidden)
                self.assertEqual(len(self._text(segs)), width,
                                 "width=%d hidden=%d" % (width, hidden))

    def test_marker_is_muted_not_an_alarm(self):
        segs = screen.titled_rule_segments("Runners", 4, 60, hidden=3)
        slot = [s for t, s in segs if t.strip() == "+3"]
        self.assertEqual(slot, ["muted"])


class PaletteFuzzyTest(unittest.TestCase):
    """Fuzzy matching, as a FALLBACK only.

    Mixed in as a parallel tier, a single `s` would drag runners, jobs and peers into the menu
    beside sessions, and a palette that answers one keystroke with four guesses is noise. As a
    fallback it only fires where the alternative was an empty palette.
    """

    def test_prefix_matches_are_not_diluted_by_fuzzy(self):
        self.assertEqual(screen.command_completions(":s"), ["sessions"])
        self.assertEqual(screen.command_completions(":jo"), ["jobs"])

    def test_fuzzy_rescues_a_near_miss(self):
        self.assertEqual(screen.command_completions(":jbs"), ["jobs"])
        self.assertEqual(screen.command_completions(":rnr"), ["runners"])

    def test_nonsense_still_matches_nothing(self):
        self.assertEqual(screen.command_completions(":zzz"), [])
        self.assertEqual(screen.command_completions(":qx"), [])

    def test_subsequence_primitive(self):
        self.assertTrue(screen._subsequence("jbs", "jobs"))
        self.assertTrue(screen._subsequence("", "jobs"))
        self.assertFalse(screen._subsequence("sbj", "jobs"))   # order matters
        self.assertFalse(screen._subsequence("jobss", "jobs"))


class PaletteGhostTest(unittest.TestCase):
    """Inline completion: the remainder shown greyed after the cursor.

    A completion menu tells you what exists; inline completion tells you what will happen. k9s
    does the latter, so `:jo` already reads `:jobs` and Tab merely accepts what is visible.
    """

    def test_ghost_completes_a_prefix(self):
        self.assertEqual(screen.command_ghost(":jo"), "bs")
        self.assertEqual(screen.command_ghost(":q"), "uit")

    def test_no_ghost_before_anything_is_typed(self):
        self.assertEqual(screen.command_ghost(":"), "")
        self.assertEqual(screen.command_ghost(""), "")

    def test_no_ghost_for_a_fuzzy_match(self):
        # `:jbs` matches jobs, but there is no remainder to append — rendering one would put
        # `:jbsobs` on screen.
        self.assertEqual(screen.command_ghost(":jbs"), "")

    def test_no_ghost_when_nothing_matches(self):
        self.assertEqual(screen.command_ghost(":zzz"), "")

    def test_ghost_completes_an_exact_match_to_nothing(self):
        self.assertEqual(screen.command_ghost(":jobs"), "")

    def test_typed_plus_ghost_is_always_a_real_command(self):
        for typed in (":r", ":ru", ":se", ":j", ":p", ":q"):
            whole = typed.lstrip(":") + screen.command_ghost(typed)
            self.assertIn(whole, [r.name for r in model.all_resources()] + ["quit"])


class PaletteHistoryTest(unittest.TestCase):
    """Command history: most recent last, with the in-progress draft preserved."""

    def test_add_records_in_order(self):
        h = screen.history_add(screen.history_add([], "jobs"), "peers")
        self.assertEqual(h, ["jobs", "peers"])

    def test_consecutive_repeats_do_not_stack(self):
        # Walking back through five identical `:jobs` entries is a stutter, not history.
        h = []
        for _ in range(5):
            h = screen.history_add(h, "jobs")
        self.assertEqual(h, ["jobs"])

    def test_a_repeat_after_something_else_is_kept(self):
        h = screen.history_add(screen.history_add(screen.history_add([], "jobs"), "peers"), "jobs")
        self.assertEqual(h, ["jobs", "peers", "jobs"])

    def test_blank_entries_are_never_recorded(self):
        self.assertEqual(screen.history_add([], "   "), [])
        self.assertEqual(screen.history_add([], ""), [])

    def test_history_is_capped(self):
        h = []
        for i in range(screen.HISTORY_MAX + 20):
            h = screen.history_add(h, "cmd%d" % i)
        self.assertEqual(len(h), screen.HISTORY_MAX)
        self.assertEqual(h[-1], "cmd%d" % (screen.HISTORY_MAX + 19))

    def test_up_from_a_fresh_line_enters_at_the_most_recent(self):
        self.assertEqual(screen.history_recall(["jobs", "peers"], None, -1), (1, "peers"))

    def test_up_again_walks_back(self):
        self.assertEqual(screen.history_recall(["jobs", "peers"], 1, -1), (0, "jobs"))

    def test_walking_off_the_old_end_stays_put(self):
        # Wrapping would make it impossible to tell you had reached the beginning.
        self.assertEqual(screen.history_recall(["jobs", "peers"], 0, -1), (0, "jobs"))

    def test_walking_off_the_recent_end_restores_the_draft(self):
        # The thing that makes a history which eats your half-written command infuriating.
        self.assertEqual(screen.history_recall(["jobs"], 0, +1, draft="pe"), (None, "pe"))

    def test_down_from_a_fresh_line_is_a_noop_returning_the_draft(self):
        self.assertEqual(screen.history_recall(["jobs"], None, +1, draft="pe"), (None, "pe"))

    def test_empty_history_returns_the_draft_untouched(self):
        self.assertEqual(screen.history_recall([], None, -1, draft="pe"), (None, "pe"))


class ContextLabelTest(unittest.TestCase):
    """The header's context line, after the vocabulary ruling.

    `docs/notes/ARCHITECTURE-RATIFIED.md` (2026-08-17) makes *director* and *manager* cockpit words — "the
    fabric knows nothing about projects or managers". This binary is a generic client of the
    fabric's API, so a header field named after one application's org chart could not stay. The
    old `Conductor:` line was that, and worse: its two values described the SHAPE of the
    deployment (`cockpit`/`standalone`) rather than naming the thing being watched. k9s answers
    "which cluster am I on"; this answers "which fabric", and a context is a name.
    """

    COCKPIT_BUS = "/home/you/.cockpit/events.jsonl"
    FABRIC_BUS = "/home/you/.fabric/events.jsonl"

    def test_explicit_env_outranks_everything(self):
        # What makes the label config-driven rather than inferred: two panes on one machine can
        # watch the same bus under two names, which is the whole point of a context.
        self.assertEqual(
            screen.context_label({"FAB_CONTEXT": "host-a"},
                                 {"name": "ignored"}, self.COCKPIT_BUS),
            "host-a")

    def test_conductor_record_names_the_fabric(self):
        self.assertEqual(
            screen.context_label({}, {"name": "director-box"}, self.FABRIC_BUS),
            "director-box")

    def test_derived_name_keeps_which_bus_these_rows_came_from(self):
        # The one genuinely useful bit the old label carried, preserved.
        self.assertEqual(screen.context_label({}, {}, self.COCKPIT_BUS), "cockpit")
        self.assertEqual(screen.context_label({}, {}, self.FABRIC_BUS), "local")

    def test_blank_and_whitespace_env_do_not_win(self):
        for blank in ("", "   "):
            self.assertEqual(
                screen.context_label({"FAB_CONTEXT": blank}, {"name": "real"}, ""),
                "real")

    def test_blank_conductor_name_falls_through(self):
        self.assertEqual(screen.context_label({}, {"name": "  "}, self.COCKPIT_BUS), "cockpit")

    def test_total_on_junk_input(self):
        # Never raise into a half-drawn frame.
        for conductor in (None, {}, {"name": None}, "not-a-dict", 7):
            self.assertTrue(screen.context_label({}, conductor, ""))

    def test_header_shows_context_not_conductor(self):
        stack = screen.ViewStack(model.resource_by_name_or_alias("runners"))
        state = busfold.fold("", {}, {}, now=1000)
        labels = [lbl for lbl, _v, _s in screen.header_info(stack, state, [])]
        self.assertIn("Context", labels)
        self.assertNotIn("Conductor", labels)


class PinsTest(unittest.TestCase):
    """Pins — the operator's own attention list, and the only thing `fab` writes.

    A pin marks a row worth coming back to. It is a VIEWING preference, not a fabric fact: it
    changes nothing about the thing it marks, places nothing, and is invisible to every other
    machine. So it is deliberately not a bus event — the bus is shared truth and a note-to-self
    has no business in it, and could not be retracted from it anyway.
    """

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fabpins-")
        self.path = os.path.join(self.dir, "fab-pins")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_key_is_namespaced_by_resource(self):
        # Ids are unique only WITHIN a resource; a runner and a session may share a name.
        self.assertNotEqual(pins.pin_key("runners", "laptop"), pins.pin_key("sessions", "laptop"))

    def test_toggle_pins_then_unpins(self):
        p, on = pins.toggle(set(), "sessions", "laptop/cc-pilot")
        self.assertTrue(on)
        self.assertTrue(pins.is_pinned(p, "sessions", "laptop/cc-pilot"))
        p, on = pins.toggle(p, "sessions", "laptop/cc-pilot")
        self.assertFalse(on)
        self.assertEqual(p, set())

    def test_toggle_does_not_mutate_its_input(self):
        # The caller decides whether the write succeeded before believing the change.
        original = {pins.pin_key("jobs", "j1")}
        snapshot = set(original)
        pins.toggle(original, "jobs", "j2")
        self.assertEqual(original, snapshot)

    def test_empty_row_id_is_refused(self):
        p, on = pins.toggle(set(), "sessions", "")
        self.assertFalse(on)
        self.assertEqual(p, set())

    def test_round_trip_through_the_file(self):
        p = {pins.pin_key("sessions", "a/b"), pins.pin_key("runners", "laptop")}
        self.assertTrue(pins.write_pins(p, self.path))
        self.assertEqual(pins.read_pins(self.path), p)

    def test_absent_file_reads_as_no_pins(self):
        # A lost preference is never worth an exception on the way to drawing a frame.
        self.assertEqual(pins.read_pins(os.path.join(self.dir, "nope")), set())

    def test_comments_blanks_and_overlong_keys_are_skipped(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("# a comment\n\n  \nsessions/real\n" + ("x" * 9999) + "\n")
        self.assertEqual(pins.read_pins(self.path), {"sessions/real"})

    def test_a_missing_state_directory_is_created(self):
        # The normal first-pin case on a fresh machine: the directory simply gets made.
        target = os.path.join(self.dir, "fresh", "fab-pins")
        self.assertTrue(pins.write_pins({"sessions/a"}, target))
        self.assertEqual(pins.read_pins(target), {"sessions/a"})

    def test_unwritable_path_returns_false_not_an_exception(self):
        # The caller is a key handler inside a paint loop: a pin that cannot be saved must leave
        # the screen alive and the pin unmade. A regular FILE standing where a directory needs to
        # be is the cheapest way to make the write genuinely impossible.
        blocker = os.path.join(self.dir, "blocker")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("not a directory\n")
        self.assertFalse(pins.write_pins({"a/b"}, os.path.join(blocker, "sub", "fab-pins")))

    def test_pin_cap_refuses_more_but_never_traps(self):
        full = set("sessions/s%d" % i for i in range(pins.MAX_PINS))
        p, on = pins.toggle(full, "sessions", "one-more")
        self.assertFalse(on)
        self.assertEqual(len(p), pins.MAX_PINS)
        # An unpin always succeeds, so the list can never become a trap you cannot get out of.
        p, on = pins.toggle(full, "sessions", "s0")
        self.assertEqual(len(p), pins.MAX_PINS - 1)


class PinColumnTest(unittest.TestCase):
    """The PIN column, which replaced a `PINNED` column that was always a lie.

    `PINNED` was speculated for a fabric-side pins file that never existed; the fabric's only
    pin-shaped thing is `kind=pinned`, which is a session LIFECYCLE, not attention. The column
    therefore rendered `-` for every row forever, including rows whose KIND was literally
    `pinned`, which read as a contradiction.
    """

    def _state(self, pinned=()):
        line = json.dumps({"ts": 100, "session": "fsession/laptop/cc-pilot",
                           "state": "session-started",
                           "sess": {"kind": "pinned", "labels": {"project": "orchard"}}})
        return busfold.fold(line, {}, {}, now=150, pins=pinned)

    def test_unpinned_rows_read_as_a_dash(self):
        rows = model.resource_by_name_or_alias("sessions").build(self._state())
        self.assertEqual(rows[0].cells["PIN"], "-")

    def test_pinned_row_is_marked(self):
        state = self._state({"sessions/laptop/cc-pilot"})
        rows = model.resource_by_name_or_alias("sessions").build(state)
        self.assertEqual(rows[0].cells["PIN"], "*")

    def test_a_pin_is_not_the_same_thing_as_kind_pinned(self):
        # The distinction the old column blurred: a `kind=pinned` session is normally NOT pinned.
        rows = model.resource_by_name_or_alias("sessions").build(self._state())
        self.assertEqual(rows[0].cells["KIND"], "pinned")
        self.assertEqual(rows[0].cells["PIN"], "-")

    def test_every_resource_carries_the_column(self):
        for res in model.all_resources():
            self.assertEqual(res.columns[0], "PIN", "%s lacks a PIN column" % res.name)

    def test_pins_do_not_cross_resources(self):
        # `sessions/x` must not light up a runner named `x`.
        state = self._state({"runners/cc-pilot"})
        rows = model.resource_by_name_or_alias("sessions").build(state)
        self.assertEqual(rows[0].cells["PIN"], "-")

    def test_mark_is_one_ascii_column(self):
        state = self._state({"sessions/laptop/cc-pilot"})
        mark = model.resource_by_name_or_alias("sessions").build(state)[0].cells["PIN"]
        self.assertEqual(len(mark), 1)
        self.assertTrue(mark.isascii())


class DescribeTest(unittest.TestCase):
    """`d` — everything about the selected row, including what the colour means."""

    def _row(self):
        return model.Row("laptop/cc-pilot", "ok", 900,
                         {"PIN": "-", "NAME": "cc-pilot", "RUNNER": "laptop",
                          "PROJECT": "orchard", "KIND": "pinned", "STATE": "started",
                          "AGE": "1m"})

    def _fields(self, rows):
        return dict((r.cells["FIELD"], r.cells["VALUE"]) for r in rows)

    def test_every_cell_appears(self):
        fields = self._fields(screen.describe_rows("sessions", self._row(), now=1000))
        for col in model.resource_by_name_or_alias("sessions").columns:
            self.assertIn(col, fields)

    def test_the_three_facts_the_table_encodes_but_never_spells_out(self):
        # A colour you cannot name is a colour you cannot act on.
        fields = self._fields(screen.describe_rows("sessions", self._row(), now=1000))
        self.assertEqual(fields["id"], "laptop/cc-pilot")
        self.assertEqual(fields["status"], "ok")
        self.assertIn("last evidence", fields)

    def test_empty_cells_render_as_the_models_dash(self):
        row = model.Row("x", "inert", 0, {"NAME": "", "RUNNER": "laptop"})
        fields = self._fields(screen.describe_rows("sessions", row, now=1000))
        self.assertEqual(fields["NAME"], "-")

    def test_describe_pushes_a_frame_and_esc_pops_it(self):
        state = busfold.fold(
            json.dumps({"ts": 100, "session": "fsession/laptop/cc-pilot",
                        "state": "session-started", "sess": {"kind": "pinned"}}),
            {}, {}, now=150)
        stack = screen.ViewStack(model.resource_by_name_or_alias("sessions"))
        stack.sync_selection(stack.visible_rows(state))
        self.assertTrue(stack.describe(state))
        self.assertEqual(stack.top.kind, "describe")
        self.assertEqual(stack.top.columns(), list(screen.DESCRIBE_COLUMNS))
        self.assertEqual(stack.on_esc(), "popped")
        self.assertEqual(stack.top.kind, "resource")

    def test_describe_on_an_empty_table_is_harmless(self):
        state = busfold.fold("", {}, {}, now=150)
        stack = screen.ViewStack(model.resource_by_name_or_alias("sessions"))
        self.assertFalse(stack.describe(state))

    def test_describe_rows_are_frozen_not_rebuilt(self):
        """Describe answers "what did I just select"; a panel whose values shifted mid-read
        would be answering a different question."""
        state = busfold.fold(
            json.dumps({"ts": 100, "session": "fsession/laptop/cc-pilot",
                        "state": "session-started", "sess": {"kind": "pinned"}}),
            {}, {}, now=150)
        stack = screen.ViewStack(model.resource_by_name_or_alias("sessions"))
        stack.sync_selection(stack.visible_rows(state))
        stack.describe(state)
        before = [r.cells["VALUE"] for r in stack.top.build_rows(state)]
        later = busfold.fold("", {}, {}, now=99999)
        after = [r.cells["VALUE"] for r in stack.top.build_rows(later)]
        self.assertEqual(before, after)


class AttachArgvTest(unittest.TestCase):
    """The command that puts the operator inside a session. Every branch here was a real failure.

    "just hit ENTER and have a wrapped Claude Code session open" — the wrapping is tmux's, and
    `fab` runs it in the FOREGROUND with curses suspended rather than emulating a terminal in a
    pane. The child gets the real terminal, so typing, resize, colour and every key Claude Code
    binds behave exactly as they do outside `fab`.
    """

    DEFAULT_TMUX = "/private/tmp/tmux-501/default,12345,0"
    FABRIC_TMUX = "/private/tmp/tmux-501/fabric,12345,0"

    def test_outside_tmux_attaches(self):
        self.assertEqual(screen.attach_argv("laptop", "orchard", "", "laptop", tmux_env=None),
                         ["tmux", "attach", "-t", "=orchard"])

    def test_inside_the_same_server_switches_rather_than_nests(self):
        """The bug that would have broken this for the operator on day one.

        They live in tmux, and `tmux attach` INSIDE tmux is refused outright ("sessions should be
        nested with care"). `switch-client` is the idiom for moving between sessions from within
        tmux, and it does the better thing anyway: it moves the terminal they are already looking at
        instead of stacking a second full-screen tmux inside the first.
        """
        argv = screen.attach_argv("laptop", "orchard", "", "laptop",
                                  tmux_env=self.DEFAULT_TMUX, tty="/dev/ttys004")
        self.assertIn("switch-client", argv)
        self.assertNotIn("attach", argv)
        self.assertEqual(argv[-2:], ["-t", "=orchard"])

    def test_switch_client_always_names_its_own_tty(self):
        """The side effect measured during testing, and the reason `-c` is not optional.

        Without `-c`, tmux chooses a client itself — the most recently active one on the whole
        server, which is somebody else's terminal. A `fab` running in a DETACHED session switched
        the operator's real attached terminal into the test session. Naming our own tty makes the
        command incapable of moving any client but the one `fab` is drawn on.
        """
        argv = screen.attach_argv("laptop", "orchard", "", "laptop",
                                  tmux_env=self.DEFAULT_TMUX, tty="/dev/ttys004")
        self.assertEqual(argv[:4], ["tmux", "switch-client", "-c", "/dev/ttys004"])

    def test_with_no_tty_to_name_it_refuses_to_switch_at_all(self):
        """Rather than switch something arbitrary. A nested attach still gets the operator where
        they asked to go, and cannot touch anyone else's terminal on the way."""
        argv = screen.attach_argv("laptop", "orchard", "", "laptop",
                                  tmux_env=self.DEFAULT_TMUX, tty="")
        self.assertNotIn("switch-client", argv)
        self.assertIn("attach", argv)

    def test_a_different_tmux_server_cannot_be_switched_to(self):
        # Managed sessions live on `-L fabric`, a human's on the default; no client can switch
        # across servers, so a genuinely nested attach is the only way in.
        argv = screen.attach_argv("laptop", "cc-pilot", "fabric", "laptop",
                                  tmux_env=self.DEFAULT_TMUX)
        self.assertEqual(argv, ["tmux", "-L", "fabric", "attach", "-t", "=cc-pilot"])

    def test_remote_goes_over_ssh_with_a_tty(self):
        # `ssh -t` forces a TTY, without which tmux refuses to attach at all.
        argv = screen.attach_argv("host-e", "probe", "", "laptop", host="10.0.0.1",
                                  tmux_env=self.DEFAULT_TMUX)
        self.assertEqual(argv, ["ssh", "-t", "--", "10.0.0.1", "tmux attach -t '=probe'"])

    def test_remote_without_an_address_refuses(self):
        # An Enter that does nothing is bad; an Enter that opens the WRONG machine is worse.
        self.assertIsNone(screen.attach_argv("host-e", "probe", "", "laptop", host=""))

    def test_no_session_name_refuses(self):
        self.assertIsNone(screen.attach_argv("laptop", "", "", "laptop"))

    def test_target_is_exact_match(self):
        """`-t =<name>`. Without the `=`, `tmux attach -t chess` cheerfully attaches to
        `orchard` — unnerving when the thing you land in is a live agent conversation."""
        for env in (None, self.DEFAULT_TMUX):
            argv = screen.attach_argv("laptop", "chess", "", "laptop", tmux_env=env,
                                      tty="/dev/ttys004")
            self.assertIn("=chess", argv)

    def test_server_label_is_read_from_the_tmux_env(self):
        self.assertEqual(screen._tmux_server_label(self.DEFAULT_TMUX), "default")
        self.assertEqual(screen._tmux_server_label(self.FABRIC_TMUX), "fabric")
        self.assertIsNone(screen._tmux_server_label(""))
        self.assertIsNone(screen._tmux_server_label(None))

    def test_unset_socket_means_the_default_server(self):
        self.assertTrue(screen._inside_tmux_server("", self.DEFAULT_TMUX))
        self.assertFalse(screen._inside_tmux_server("fabric", self.DEFAULT_TMUX))
        self.assertTrue(screen._inside_tmux_server("fabric", self.FABRIC_TMUX))
        self.assertFalse(screen._inside_tmux_server("", None))


class ObserveTest(unittest.TestCase):
    """Observing the agent sessions actually running — the sessions alice lives in.

    A landing view built only from managed `fsession`s would show three placeholder rows and
    none of their real work, which is precisely the complaint that prompted the reframe.
    """

    PS = """  PID  PPID COMMAND
    1     0 /sbin/launchd
  100     1 /bin/zsh -ic eval $CC_CMD; exec /bin/zsh
  200   100 claude --model opus --dangerously-skip-permissions
  300     1 /bin/zsh
"""

    def test_ps_is_parsed_and_the_header_skipped(self):
        procs = observe.parse_ps(self.PS)
        self.assertEqual(procs[200][0], 100)
        self.assertIn("claude", procs[200][1])
        self.assertNotIn(0, [p for p in procs if not isinstance(p, int)])

    def test_a_platform_with_odd_ps_output_yields_nothing_rather_than_nonsense(self):
        # Mis-splitting would attribute one process's command to another — the one error that
        # would put a WRONG agent name on screen, which is worse than none.
        self.assertEqual(observe.parse_ps("total garbage\nno numbers here"), {})

    def test_agent_is_found_by_real_argv_not_by_the_pane_command(self):
        """Why the obvious field is not used.

        `pane_current_command` for a Claude pane reads as a bare version string (`2.1.224`),
        because Claude sets its process title to its version. A "looks like a version" heuristic
        would mis-tag anything else doing the same and break silently the day Claude stops.
        """
        procs = observe.parse_ps(self.PS)
        self.assertEqual(observe.classify_agent(observe.children_of(procs, 100)), "claude")

    def test_a_bare_shell_is_shell_not_unknown(self):
        procs = observe.parse_ps(self.PS)
        self.assertEqual(observe.classify_agent(observe.children_of(procs, 300)), "shell")

    def test_unknown_is_distinct_from_shell(self):
        # "I looked and it is a shell" and "I could not tell" are different answers, and only
        # the second is a reason to go and look yourself.
        self.assertEqual(observe.classify_agent(["/usr/bin/some-daemon --serve"]), "unknown")
        self.assertEqual(observe.classify_agent(["-zsh"]), "shell")

    def test_child_walk_is_bounded(self):
        # A pane runs whatever it runs; an unbounded walk over a huge or cyclic tree would hang
        # the paint loop.
        procs = dict((i, (i - 1, "p%d" % i)) for i in range(1, 200))
        self.assertLessEqual(len(observe.children_of(procs, 0, depth=3)), 3)

    def test_project_is_inferred_from_the_workspace_directory(self):
        self.assertEqual(
            observe.project_of("/home/you/workspace/orchard/sub", workspace_root="/home/you/workspace"),
            "orchard")

    def test_a_directory_outside_the_workspace_has_no_project(self):
        # Rather than inventing a project from a home directory.
        self.assertEqual(observe.project_of("/home/you", workspace_root="/home/you/workspace"), "")
        self.assertEqual(observe.project_of("", workspace_root="/home/you/workspace"), "")

    def test_panes_fold_to_one_row_per_session(self):
        text = "\n".join([
            "orchard|1|agent|2.1.224|/home/you/workspace/orchard|0|1|100",
            "orchard|2|server|zsh|/home/you/workspace/orchard|0|0|300",
        ])
        rows = observe.parse_panes(text, observe.parse_ps(self.PS), "laptop",
                                   workspace_root="/home/you/workspace")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].agent, "claude")
        self.assertEqual(rows[0].project, "orchard")
        self.assertEqual(len(rows[0].windows), 2)

    def test_label_is_the_session_name_not_the_window_name(self):
        """alice's fleet names sessions after the work (`orchard`) and windows after their role
        (`agent`, `server`) — so the window name is the same word on every row and tells him
        nothing, while the session name is exactly the conversation he is looking for."""
        text = "orchard|1|agent|2.1.224|/home/you/workspace/orchard|0|1|100"
        rows = observe.parse_panes(text, observe.parse_ps(self.PS), "laptop")
        self.assertEqual(rows[0].label, "orchard")

    def test_a_shell_window_never_downgrades_a_session_with_an_agent(self):
        text = "\n".join([
            "x|1|server|zsh|/tmp|0|0|300",
            "x|2|agent|2.1.224|/home/you/workspace/x|0|1|100",
        ])
        rows = observe.parse_panes(text, observe.parse_ps(self.PS), "laptop")
        self.assertEqual(rows[0].agent, "claude")

    def test_an_agent_that_is_the_pane_process_itself_is_an_agent(self):
        """`tmux new-session claude` has no shell above the agent: the pane pid IS claude."""
        procs = observe.parse_ps("500 1 claude --resume\n")
        rows = observe.parse_panes("direct|1|w|claude|/tmp|0|1|500", procs, "laptop")
        self.assertEqual(rows[0].agent, "claude")

    def test_a_plain_shell_and_a_dead_pane_are_not_agents(self):
        procs = observe.parse_ps("300 1 -zsh\n")
        text = "\n".join(["sh|1|w|zsh|/tmp|0|1|300",
                          "dead|1|w|sleep|/tmp|0|1|999"])        # 999 has no process: a dead pane
        rows = dict((r.name, r) for r in observe.parse_panes(text, procs, "laptop"))
        self.assertEqual(rows["sh"].agent, "shell")
        self.assertEqual(rows["dead"].agent, "shell")

    def test_a_session_on_the_fabric_socket_carries_its_fsession(self):
        # The join key back to the bus fold, derivable locally because the fabric names its
        # managed sessions after their subject. It is what stops cc-pilot appearing twice.
        text = "cc-pilot|1|bash|bash|/tmp|0|1|300"
        rows = observe.parse_panes(text, observe.parse_ps(self.PS), "laptop",
                                   socket_label="fabric")
        self.assertEqual(rows[0].fsession, "fsession/laptop/cc-pilot")
        self.assertTrue(rows[0].managed)

    def test_observed_json_is_parsed_to_the_same_shape(self):
        payload = {"node": "laptop", "ts": 1, "sessions": [{
            "node": "laptop", "id": "laptop:default:$4", "label": "orchard",
            "session_name": "orchard", "agent": "claude", "state": "running",
            "attached": False, "project": "orchard", "cwd": "/w/orchard",
            "attach": {"socket": "", "target": "orchard"},
            "windows": [{"index": 1, "name": "agent"}], "managed": False, "fsession": ""}]}
        rows = observe.parse_observed(payload)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].label, rows[0].agent, rows[0].target), ("orchard", "claude", "orchard"))

    def test_a_row_without_an_id_is_dropped(self):
        # An id is what selection and pins key on; a row that cannot be selected is furniture.
        self.assertEqual(observe.parse_observed({"sessions": [{"label": "x"}]}), [])

    def test_a_malformed_file_costs_only_its_rows(self):
        for junk in (None, [], {}, {"sessions": "not a list"}, {"sessions": [None, 7]}):
            self.assertEqual(observe.parse_observed(junk), [])

    def test_target_is_taken_from_attach_not_from_the_label(self):
        """The label is what a human reads, and the fabric may upgrade it later to Claude Code's
        own conversation title — at which point attaching by label would name a session tmux has
        never heard of."""
        rows = observe.parse_observed({"sessions": [{
            "id": "a", "label": "Refactoring the fold", "session_name": "orchard",
            "attach": {"socket": "", "target": "orchard"}}]})
        self.assertEqual(rows[0].target, "orchard")
        self.assertEqual(rows[0].label, "Refactoring the fold")


class AgentsViewTest(unittest.TestCase):
    """The landing view: every conversation, ready to jump into."""

    def setUp(self):
        """Pin the local node name for this class.

        `observe.local_node_name()` reads the runner-name pin under `state_home()`, which other
        tests in this repo repoint via FABRIC_STATE — so whether a row counted as LOCAL or REMOTE
        depended on which tests had run before it, and `attach_target` correctly returns None for
        a remote row with no address. Pinning the state directory makes the distinction the test
        is actually about (local vs remote) independent of test order.
        """
        self._state_dir = tempfile.mkdtemp(prefix="fabnode-")
        with open(os.path.join(self._state_dir, "runner-name"), "w", encoding="utf-8") as f:
            f.write("laptop\n")
        self._old_state = os.environ.get("FABRIC_STATE")
        os.environ["GB_STATE"] = self._state_dir
        os.environ["FABRIC_STATE"] = self._state_dir

    def tearDown(self):
        if self._old_state is None:
            os.environ.pop("FABRIC_STATE", None)
        else:
            os.environ["GB_STATE"] = self._old_state
            os.environ["FABRIC_STATE"] = self._old_state
        shutil.rmtree(self._state_dir, ignore_errors=True)

    def _obs(self, **kw):
        base = dict(node="laptop", id="laptop:default:$1", name="orchard", label="orchard",
                    agent="claude", project="orchard", cwd="/w/orchard", state="running",
                    windows=(), attached=False, socket="", managed=False, target="orchard",
                    fsession="")
        base.update(kw)
        return observe.ObservedSession(**base)

    def _state(self, bus_text="", observed=(), now=1000):
        return busfold.fold(bus_text, {}, {}, now=now, observed=observed)

    def _rows(self, state):
        return model.resource_by_name_or_alias("agents").build(state)

    def test_agents_is_the_landing_view(self):
        # `fab` opens on the conversations, not the control plane.
        self.assertEqual(model.all_resources()[0].name, "agents")

    def test_observed_sessions_appear(self):
        rows = self._rows(self._state(observed=[self._obs()]))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].cells["SESSION"], "orchard")
        self.assertEqual(rows[0].cells["AGENT"], "claude")
        self.assertEqual(rows[0].cells["NODE"], "laptop")

    def test_a_managed_session_is_not_shown_twice(self):
        """De-dup by `fsession`, not by id: the fabric keys a managed session by its subject and
        the observer keys a tmux session by server and tmux id, so they never collide by
        accident and the explicit back-reference is what joins them."""
        line = json.dumps({"ts": 100, "session": "fsession/laptop/cc-pilot",
                           "state": "session-started",
                           "sess": {"kind": "pinned", "labels": {"project": "orchard"}}})
        obs = self._obs(id="laptop:fabric:$0", name="cc-pilot", label="cc-pilot",
                        socket="fabric", managed=True, target="cc-pilot",
                        fsession="fsession/laptop/cc-pilot")
        rows = self._rows(self._state(line, observed=[obs], now=150))
        self.assertEqual([r.cells["SESSION"] for r in rows], ["cc-pilot"])

    def test_observation_beats_a_stale_bus_verdict_on_liveness(self):
        """The measured case: cc-pilot's bus record read `envelope-refused` while the session was
        demonstrably running. A running process is ground truth for "is this alive"; trusting the
        record would have hidden a live conversation behind a stale verdict."""
        line = json.dumps({"ts": 100, "session": "fsession/laptop/cc-pilot",
                           "state": "session-envelope-refused", "sess": {}})
        obs = self._obs(id="laptop:fabric:$0", name="cc-pilot", label="cc-pilot",
                        fsession="fsession/laptop/cc-pilot", state="running")
        rows = self._rows(self._state(line, observed=[obs], now=150))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].cells["STATE"], "running")

    def test_the_bus_label_beats_an_inferred_project(self):
        # `project=` is a fact somebody declared; a working directory is where a thing happens
        # to be sitting.
        line = json.dumps({"ts": 100, "session": "fsession/laptop/cc-pilot",
                           "state": "session-started",
                           "sess": {"labels": {"project": "declared"}}})
        obs = self._obs(id="laptop:fabric:$0", name="cc-pilot",
                        fsession="fsession/laptop/cc-pilot", project="inferred")
        rows = self._rows(self._state(line, observed=[obs], now=150))
        self.assertEqual(rows[0].cells["PROJECT"], "declared")

    def test_dead_managed_sessions_are_not_places_to_jump_to(self):
        line = json.dumps({"ts": 100, "session": "fsession/laptop/gone",
                           "state": "session-ended", "sess": {}})
        self.assertEqual(self._rows(self._state(line, now=150)), [])

    def test_attached_sessions_sort_first(self):
        rows = self._rows(self._state(observed=[
            self._obs(id="b", name="zzz", label="zzz", state="running"),
            self._obs(id="a", name="aaa", label="aaa", state="attached"),
        ]))
        self.assertEqual(rows[0].cells["SESSION"], "aaa")

    def test_a_live_agent_outranks_a_placeholder_row(self):
        """The sort bug that undercut the whole view.

        Ordering on STATE alone floated `pilot-probe` — a remote managed session with no agent
        and no project — above every live Claude conversation on this machine, because `started`
        ranked with `running` and its empty project sorted first. The conversations are the point
        of the view, so having a real agent is the primary key.
        """
        line = json.dumps({"ts": 100, "session": "fsession/host-e/pilot-probe",
                           "state": "session-started", "sess": {}})
        rows = self._rows(self._state(line, observed=[self._obs()], now=150))
        self.assertEqual(rows[0].cells["SESSION"], "orchard")
        self.assertEqual(rows[-1].cells["SESSION"], "pilot-probe")

    def test_an_unprojected_agent_sorts_after_named_ones(self):
        # "-" would otherwise win every string comparison and pull the least-identified rows up.
        rows = self._rows(self._state(observed=[
            self._obs(id="a", name="alice", label="alice", project=""),
            self._obs(id="b", name="getvect", label="getvect", project="getvect"),
        ]))
        self.assertEqual([r.cells["SESSION"] for r in rows], ["getvect", "alice"])

    def test_a_shell_session_is_shown_but_ranks_below_agents(self):
        # It may be where someone is about to start work, so it is not hidden.
        rows = self._rows(self._state(observed=[
            self._obs(id="a", name="scratch", label="scratch", agent="shell", project=""),
            self._obs(id="b", name="getvect", label="getvect", project="getvect"),
        ]))
        self.assertEqual([r.cells["SESSION"] for r in rows], ["getvect", "scratch"])

    def test_enter_attaches_only_on_the_landing_view(self):
        state = self._state(observed=[self._obs()])
        agents = screen.ViewStack(model.resource_by_name_or_alias("agents"))
        agents.sync_selection(agents.visible_rows(state))
        self.assertIsNotNone(screen.attach_target(agents, state))
        runners = screen.ViewStack(model.resource_by_name_or_alias("runners"))
        runners.sync_selection(runners.visible_rows(state))
        self.assertIsNone(screen.attach_target(runners, state))

    def test_the_header_says_attach_where_enter_attaches(self):
        # A key whose meaning changes with the view must have its ADVERTISEMENT change with it,
        # or the header is lying again in a subtler way than when it listed keys that did nothing.
        agents = screen.ViewStack(model.resource_by_name_or_alias("agents"))
        self.assertEqual(dict(screen.header_hotkeys(agents))["enter"], "attach")
        runners = screen.ViewStack(model.resource_by_name_or_alias("runners"))
        self.assertEqual(dict(screen.header_hotkeys(runners))["enter"], "drill")

    def test_windows_key_lists_the_sessions_windows(self):
        obs = self._obs(windows=(("1", "agent", ""), ("2", "server", "")))
        state = self._state(observed=[obs])
        stack = screen.ViewStack(model.resource_by_name_or_alias("agents"))
        stack.sync_selection(stack.visible_rows(state))
        self.assertTrue(stack.windows(state))
        self.assertEqual(stack.top.kind, "windows")
        names = [r.cells["NAME"] for r in stack.top.build_rows(state)]
        self.assertEqual(names, ["agent", "server"])
        self.assertEqual(stack.on_esc(), "popped")

    def test_windows_key_is_harmless_with_no_window_list(self):
        # Window membership is a tmux fact; only the observer knows it.
        state = self._state(observed=[self._obs(windows=())])
        stack = screen.ViewStack(model.resource_by_name_or_alias("agents"))
        stack.sync_selection(stack.visible_rows(state))
        self.assertFalse(stack.windows(state))

if __name__ == "__main__":
    unittest.main()


class CommandPaletteCompletionTests(unittest.TestCase):
    """The `:` palette's inline autocomplete (k9s-style): completions, common prefix, and Tab.
    Pure functions, so the acceptance is here rather than in a terminal."""

    def test_empty_lists_every_command(self):
        comps = screen.command_completions(":")
        self.assertIn("runners", comps)
        self.assertIn("jobs", comps)
        self.assertIn("quit", comps)

    def test_prefix_narrows_on_name(self):
        self.assertEqual(screen.command_completions(":jo"), ["jobs"])
        self.assertEqual(screen.command_completions(":run"), ["runners"])

    def test_prefix_matches_alias_but_returns_canonical(self):
        # every resource alias resolves; the completion shown is the canonical name.
        for res in model.all_resources():
            if res.aliases:
                comps = screen.command_completions(":" + res.aliases[0])
                self.assertIn(res.name, comps)

    def test_quit_completes(self):
        self.assertEqual(screen.command_completions(":qu"), ["quit"])

    def test_unknown_prefix_is_empty(self):
        self.assertEqual(screen.command_completions(":zzz"), [])

    def test_common_prefix(self):
        self.assertEqual(screen.command_common_prefix(["jobs"]), "jobs")
        self.assertEqual(screen.command_common_prefix(["runners", "run"]), "run")
        self.assertEqual(screen.command_common_prefix([]), "")

    def test_tab_completes_sole_match_fully(self):
        self.assertEqual(screen.command_tab(":jo"), "jobs")
        self.assertEqual(screen.command_tab(":qu"), "quit")

    def test_tab_is_total_on_no_match(self):
        self.assertEqual(screen.command_tab(":zzz"), "zzz")


class NarrowGuardTests(unittest.TestCase):
    """The min-width guard reserves the last column and degrades to a card, never a mangled
    frame. We assert the constants and the fallback's own clipping discipline."""

    def test_min_constants_are_sane(self):
        self.assertGreaterEqual(screen.MIN_COLS, 20)
        self.assertGreaterEqual(screen.MIN_ROWS, 3)

    def test_too_small_card_never_writes_last_column(self):
        # A recording fake stdscr: every addstr must stay within the reserved (width) budget.
        writes = []

        class Rec(object):
            def addstr(self, y, x, text, attr=0):
                writes.append((y, x, text))

        full_width = 30
        width = full_width - 1  # reserved
        screen._paint_too_small(Rec(), height=10, width=width, full_width=full_width)
        self.assertTrue(writes, "the card should draw something")
        for _y, x, text in writes:
            self.assertLessEqual(x + len(text), width,
                                 "the fallback card wrote into the reserved last column")

class ObserveLocalDelegationTest(unittest.TestCase):
    """`observe_local` is four lines and was the last never-entered function in `observe.py`.

    It exists to wrap ONE socket label into the tuple `observe_sessions` expects, and that
    wrapping is the whole reason it is worth a test: `sockets=socket_label` instead of
    `(socket_label,)` type-checks fine, runs fine, and iterates the label one CHARACTER at a
    time — a caller asking for the `fabric` socket would silently be asking for six sockets
    named `f`, `a`, `b`, `r`, `i`, `c`. The result is `[]` either way, because a socket named
    `f` has no sessions, so the failure looks exactly like an idle machine.
    """

    def setUp(self):
        self.seen = []
        self.real = observe.observe_sessions
        observe.observe_sessions = lambda **kw: self.seen.append(kw) or []
        self.addCleanup(setattr, observe, "observe_sessions", self.real)

    def test_a_label_is_wrapped_in_a_tuple_not_passed_as_a_string(self):
        observe.observe_local(node="here", socket_label="fabric")
        self.assertEqual(("fabric",), self.seen[0]["sockets"],
                         "the label was not wrapped — a string here is iterated per character")

    def test_no_label_means_None_so_the_resolver_still_runs(self):
        """`None` is not the same as `()`. It means "use the default resolver"; an empty
        tuple would mean "look at no servers at all" and return [] forever."""
        observe.observe_local()
        self.assertIsNone(self.seen[0]["sockets"])

    def test_node_and_workspace_root_are_passed_through_untouched(self):
        observe.observe_local(node="host-a", workspace_root="/tmp/ws")
        self.assertEqual("host-a", self.seen[0]["node"])
        self.assertEqual("/tmp/ws", self.seen[0]["workspace_root"])
