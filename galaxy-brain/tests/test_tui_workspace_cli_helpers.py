"""The five `workspace_cli` functions that can be tested without a terminal.

`workspace_cli.py` had 8 of 19 functions never entered, and its docstring explains why: the
seam is deliberate — "everything that DECIDES lives in `workspace.py` and is tested without a
terminal; everything here runs a subprocess or prints." I checked that claim against the eight
before writing anything, and it holds for seven of them. Three genuinely need a tty or a live
tmux server (`cmd_work`, `_own_tty`, `_run_foreground`) and are left alone.

**It does not hold for `_enter`**, which picks between three different tmux invocations from
`$TMUX` and its own tty — a rule, not a call, on the wrong side of the module's own seam. That
is the finding here rather than the coverage number, and `EnterTest` below is where it is
pinned. Getting that rule wrong does not crash: it moves a terminal belonging to somebody else.

The other four are plain helpers, and each carries a documented failure mode that has ALREADY
happened or would be silent:

  * `pane_ids` is queried, never computed — computing `session:0.N` shipped once and produced a
    one-pane "workspace" with every split failing quietly, because `pane-base-index 1` is user
    configuration;
  * `_fab_bin` returns an ABSOLUTE path, because tmux's server environment is not the login
    shell's PATH and a bare `fab` binding does nothing on exactly the machines that need it;
  * `_known_sessions` and `_terminal_size` swallow their failures, and a swallowed failure that
    returns the wrong empty value is indistinguishable from a quiet success.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain.tui import workspace_cli  # noqa: E402


class Completed(object):
    """Stand-in for `subprocess.CompletedProcess` — only the fields `pane_ids` reads."""

    def __init__(self, returncode=0, stdout=b""):
        self.returncode = returncode
        self.stdout = stdout


class PaneIdsTest(unittest.TestCase):
    """`pane_ids` — QUERIED, never computed. This one has already been the bug."""

    def stub(self, result):
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            if isinstance(result, Exception):
                raise result
            return result

        real = workspace_cli.subprocess.run
        workspace_cli.subprocess.run = fake_run
        self.addCleanup(setattr, workspace_cli.subprocess, "run", real)
        return calls

    def test_it_asks_tmux_and_returns_the_ids_in_listed_order(self):
        calls = self.stub(Completed(0, b"%12\n%13\n%14\n"))
        self.assertEqual(["%12", "%13", "%14"], workspace_cli.pane_ids("ws"))
        self.assertIn("list-panes", calls[0],
                      "pane ids were computed rather than queried — `pane-base-index 1` makes "
                      "session:0.N address a pane that does not exist")

    def test_the_session_is_addressed_exactly_with_an_equals_prefix(self):
        """`=name` is tmux's exact-match form. Without it a prefix match can hit another
        session, and the workspace would rearrange somebody else's panes."""
        calls = self.stub(Completed(0, b"%1\n"))
        workspace_cli.pane_ids("ws")
        self.assertIn("=ws", calls[0])

    def test_blank_lines_are_dropped_so_a_slot_never_maps_to_an_empty_id(self):
        self.stub(Completed(0, b"%1\n\n  \n%2\n"))
        self.assertEqual(["%1", "%2"], workspace_cli.pane_ids("ws"))

    def test_a_nonzero_exit_is_an_empty_list_not_a_crash(self):
        self.stub(Completed(1, b"no server running\n"))
        self.assertEqual([], workspace_cli.pane_ids("ws"))

    def test_no_tmux_at_all_is_an_empty_list(self):
        self.stub(OSError("no tmux"))
        self.assertEqual([], workspace_cli.pane_ids("ws"))

    def test_a_hung_tmux_is_an_empty_list(self):
        self.stub(subprocess.TimeoutExpired("tmux", 5))
        self.assertEqual([], workspace_cli.pane_ids("ws"))

    def test_undecodable_output_does_not_raise(self):
        self.stub(Completed(0, b"%1\n\xff\xfe\n"))
        self.assertIn("%1", workspace_cli.pane_ids("ws"))


class FabBinTest(unittest.TestCase):
    """The absolute path matters: tmux's server env is not the login shell's PATH."""

    def setUp(self):
        self.real_argv = sys.argv[:]
        self.addCleanup(lambda: sys.argv.__setitem__(slice(None), self.real_argv))

    def test_it_returns_an_absolute_path(self):
        sys.argv[:] = ["bin/fab", "work"]
        self.assertTrue(os.path.isabs(workspace_cli._fab_bin()),
                        "a relative path in a tmux binding silently does nothing")

    def test_an_empty_argv_falls_back_to_the_bare_name(self):
        """Better a binding that might work than a crash while building the workspace."""
        sys.argv[:] = [""]
        self.assertEqual("fab", workspace_cli._fab_bin())


class SwallowedFailureTest(unittest.TestCase):

    def test_known_sessions_is_empty_when_observation_fails(self):
        """Slot completion is a convenience. It must not take `fab` down with it."""
        real = workspace_cli.observe_mod.observe

        def boom():
            raise RuntimeError("no tmux")

        workspace_cli.observe_mod.observe = boom
        self.addCleanup(setattr, workspace_cli.observe_mod, "observe", real)
        self.assertEqual([], workspace_cli._known_sessions())

    def test_terminal_size_is_a_pair_of_Nones_when_there_is_no_tty(self):
        """(None, None), not (0, 0) — a caller can tell "unknown" from "zero columns"."""
        real = workspace_cli.os.get_terminal_size

        def boom(*a):
            raise OSError("not a tty")

        workspace_cli.os.get_terminal_size = boom
        self.addCleanup(setattr, workspace_cli.os, "get_terminal_size", real)
        self.assertEqual((None, None), workspace_cli._terminal_size())


class EnterTest(unittest.TestCase):
    """`_enter` — the one place in this module that DECIDES, and the module says it should not.

    `workspace_cli`'s docstring draws the seam as "everything that DECIDES lives in
    `workspace.py`; everything here runs a subprocess or prints". That is true of the other
    seven uncovered functions and NOT true of this one: `_enter` picks between three different
    tmux invocations based on `$TMUX` and whether it can name its own tty. It is a rule, not a
    call, and it was untested.

    The rule matters because the wrong branch is not a crash. `tmux switch-client` without `-c`
    moves whichever client tmux feels like — which can be a terminal belonging to somebody
    else, or another window of the operator's, yanked to a workspace they did not ask for. A test that
    only checked "it ran tmux" would pass on every one of those.
    """

    def setUp(self):
        self.ran = []
        real_run = workspace_cli._run_foreground
        workspace_cli._run_foreground = lambda argv, env=None: self.ran.append((argv, env)) or 0
        self.addCleanup(setattr, workspace_cli, "_run_foreground", real_run)
        self.real_env = os.environ.get("TMUX")
        self.addCleanup(self._restore_tmux)

    def _restore_tmux(self):
        if self.real_env is None:
            os.environ.pop("TMUX", None)
        else:
            os.environ["TMUX"] = self.real_env

    def _stub_tty(self, value):
        real = workspace_cli._own_tty
        workspace_cli._own_tty = lambda: value
        self.addCleanup(setattr, workspace_cli, "_own_tty", real)

    def test_outside_tmux_it_attaches(self):
        os.environ.pop("TMUX", None)
        workspace_cli._enter("ws")
        argv, env = self.ran[0]
        self.assertEqual(["tmux", "attach", "-t", "=ws"], argv)
        self.assertIsNone(env)

    def test_inside_tmux_with_a_known_tty_it_switches_THAT_client(self):
        os.environ["TMUX"] = "/tmp/tmux-501/default,123,0"
        self._stub_tty("/dev/ttys004")
        workspace_cli._enter("ws")
        argv, _env = self.ran[0]
        self.assertEqual(["tmux", "switch-client", "-c", "/dev/ttys004", "-t", "=ws"], argv)

    def test_inside_tmux_without_a_tty_it_attaches_with_TMUX_removed(self):
        """A client it cannot name is a client it must not move, so it attaches instead — and
        `tmux attach` inside tmux is refused unless `$TMUX` is cleared from the child's env."""
        os.environ["TMUX"] = "/tmp/tmux-501/default,123,0"
        self._stub_tty("")
        workspace_cli._enter("ws")
        argv, env = self.ran[0]
        self.assertEqual(["tmux", "attach", "-t", "=ws"], argv)
        self.assertIsNotNone(env, "the child inherited $TMUX and tmux will refuse the attach")
        self.assertNotIn("TMUX", env)

    def test_it_never_switches_a_client_it_cannot_name(self):
        """The hazard in one assertion: no branch may emit a bare `switch-client`."""
        for tmux_env, tty in (("", ""), ("/tmp/s,1,0", ""), ("/tmp/s,1,0", "/dev/ttys004")):
            self.ran = []
            if tmux_env:
                os.environ["TMUX"] = tmux_env
            else:
                os.environ.pop("TMUX", None)
            self._stub_tty(tty)
            workspace_cli._enter("ws")
            argv, _env = self.ran[0]
            if "switch-client" in argv:
                self.assertIn("-c", argv,
                              "switch-client without -c moves a terminal we did not choose")

    def test_every_branch_addresses_the_session_exactly(self):
        for tmux_env, tty in (("", ""), ("/tmp/s,1,0", ""), ("/tmp/s,1,0", "/dev/ttys004")):
            self.ran = []
            if tmux_env:
                os.environ["TMUX"] = tmux_env
            else:
                os.environ.pop("TMUX", None)
            self._stub_tty(tty)
            workspace_cli._enter("ws")
            argv, _env = self.ran[0]
            self.assertIn("=ws", argv, "a prefix match could attach to another session")


if __name__ == "__main__":
    unittest.main()
