"""The picker's last-resort local list (row 34, WINDOWS.md): `cli._tmux_pick_rows` and how `_local_pick_rows` reaches it.

No tmux is run: `cli._tmux_out` is replaced by a table of what a tmux (or a psmux) would print for each argv, so the
three ways a multiplexer can answer `#{session_attached}` are each tested: it expands it, it refuses the format, it
prints the format unexpanded. What a real psmux answers is measured by galaxy-brain/tools/sessions_win_job.py (its
`attached` line), not here.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mindseye import cli, workspace as ws  # noqa: E402

WITH = ["list-sessions", "-F", "#{session_name}\t#{session_attached}"]
PLAIN = ["list-sessions", "-F", "#{session_name}"]


class TmuxPickRowsTest(unittest.TestCase):
    def setUp(self):
        self.saved = cli._tmux_out
        self.addCleanup(setattr, cli, "_tmux_out", self.saved)

    def answer(self, table):
        cli._tmux_out = lambda argv: list(table.get(tuple(argv), []))

    def test_a_tmux_that_expands_the_format_gives_the_observers_state_words(self):
        self.answer({tuple(WITH): ["alpha\t0", "beta\t2", "gamma\t1"], tuple(PLAIN): ["alpha", "beta", "gamma"]})
        rows = cli._tmux_pick_rows()
        self.assertEqual([(r["name"], r.get("state")) for r in rows],
                         [("alpha", "running"), ("beta", "attached"), ("gamma", "attached")])

    def test_a_tmux_that_refuses_the_format_costs_only_the_state(self):
        self.answer({tuple(PLAIN): ["alpha", "beta"]})          # the first call returns [] (non-zero exit)
        self.assertEqual(cli._tmux_pick_rows(), [{"name": "alpha"}, {"name": "beta"}])

    def test_a_format_printed_unexpanded_is_not_trusted_at_all(self):
        self.answer({tuple(WITH): ["#{session_name}\t#{session_attached}"], tuple(PLAIN): ["alpha"]})
        self.assertEqual(cli._tmux_pick_rows(), [{"name": "alpha"}], "no row is named after the format string")
        self.answer({tuple(WITH): ["alpha\t#{session_attached}", "beta\t0"], tuple(PLAIN): ["alpha", "beta"]})
        self.assertEqual(cli._tmux_pick_rows(), [{"name": "alpha"}, {"name": "beta"}],
                         "one unexpanded line discards the whole answer: a half-expanded format is not believed")

    def test_an_empty_or_non_numeric_second_column_gives_no_state(self):
        self.answer({tuple(WITH): ["alpha", "beta\tx"], tuple(PLAIN): ["alpha", "beta"]})   # `alpha\t` is stripped to `alpha`
        rows = cli._tmux_pick_rows()
        self.assertEqual(rows, [{"name": "alpha"}, {"name": "beta"}])

    def test_no_sessions_is_an_empty_list_not_an_error(self):
        self.answer({})
        self.assertEqual(cli._tmux_pick_rows(), [])


class ReachedOnlyWithoutTheObserverTest(unittest.TestCase):
    def setUp(self):
        self.saved = (cli._observed, cli._tmux_pick_rows)
        self.addCleanup(lambda: (setattr(cli, "_observed", self.saved[0]), setattr(cli, "_tmux_pick_rows", self.saved[1])))

    def test_the_observer_wins_when_it_has_rows_and_the_fallback_is_not_asked(self):
        class Obs:
            target, name, node, agent, project, state, socket = "alpha", "alpha", "n", "claude", "p", "attached", ""
        cli._observed = lambda: [Obs()]
        cli._tmux_pick_rows = lambda: self.fail("the fallback must not run when the observer answered")
        self.assertEqual([r["name"] for r in cli._local_pick_rows()], ["alpha"])

    def test_no_observer_rows_reaches_the_tmux_fallback(self):
        cli._observed = lambda: []
        cli._tmux_pick_rows = lambda: [{"name": "alpha", "state": "running"}]
        self.assertEqual(cli._local_pick_rows(), [{"name": "alpha", "state": "running"}])


class MergeKeepsTheIndexWordTest(unittest.TestCase):
    def test_the_index_state_still_wins_over_the_tmux_fallback_state(self):
        local = [{"name": "alpha", "state": "running"}, {"name": "plainshell", "state": "attached"}]
        fabric = [{"name": "alpha", "node": "", "state": "prompt-idle", "live": "confirmed"}]
        rows = {r["name"]: r for r in ws.merge_sessions(local, fabric)}
        self.assertEqual(rows["alpha"]["state"], "prompt-idle", "the index's word wins where it knows the session")
        self.assertEqual(rows["plainshell"]["state"], "attached", "a session in no index keeps the tmux state, not '-'")


if __name__ == "__main__":
    unittest.main()
