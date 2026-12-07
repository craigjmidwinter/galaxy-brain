"""`fab slot` / `fab slots` / `fab hop` — the command surface that edits the saved layout.

`tests/test_tui_workspace.py` has 31 tests and every one of them is about `workspace.py`: the
layout model and the tmux composition. NONE touches `workspace_cli.py`, the 350-line CLI that
MUTATES the persisted layout at `$GB_STATE/fab-workspace.json`. Found 2026-08-25 by mapping
tui modules to test files.

The grammar here is documented in `docs/CLI.md` §17a, written the same week. These assert the
document is true, and pin the two properties that matter for a command that writes state: a
change round-trips through the file, and an unknown slot is REFUSED rather than silently
created — because a typo that quietly invents a slot leaves a pane nobody meant to exist and
no error saying so.
"""
from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain.tui import workspace, workspace_cli  # noqa: E402


class WorkspaceCliTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-wscli-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS")
        self._saved = dict((k, os.environ.get(k)) for k in self.keys)
        for key in ("GB_STATE", "FABRIC_STATE"):
            os.environ[key] = self.tmp
        for key in ("GB_BUS", "FABRIC_BUS"):
            os.environ[key] = os.path.join(self.tmp, "events.jsonl")
        self.addCleanup(self._restore)

    def _restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def run_cli(self, *argv):
        """(exit_code, stdout+stderr) for one in-process invocation."""
        saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        try:
            code = workspace_cli.main(list(argv))
            return code, sys.stdout.getvalue() + sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr = saved

    def slot_ids(self):
        return [s.get("id") for s in workspace.read_layout().get("slots", [])]

    # --- the properties that matter for a command that writes state ---------

    def test_adding_a_slot_round_trips_through_the_layout_file(self):
        code, out = self.run_cli("slot", "--add", "9")
        self.assertEqual(0, code, out)
        self.assertIn("9", self.slot_ids())

        # ...and it is on DISK, not just in memory: the file is the whole point.
        path = os.path.join(self.tmp, workspace.LAYOUT_FILENAME)
        self.assertTrue(os.path.exists(path), "no layout file was written")
        with open(path, encoding="utf-8") as handle:
            self.assertIn('"9"', handle.read())

    def test_removing_a_slot_round_trips_too(self):
        self.run_cli("slot", "--add", "9")
        code, out = self.run_cli("slot", "--remove", "9")
        self.assertEqual(0, code, out)
        self.assertNotIn("9", self.slot_ids())

    def test_an_unknown_slot_is_refused_not_silently_created(self):
        """A typo must not invent a pane nobody meant to exist."""
        before = self.slot_ids()
        code, out = self.run_cli("slot", "99", "some-session")
        self.assertNotEqual(0, code, "an unknown slot id was accepted: %s" % out)
        self.assertIn("no slot", out)
        self.assertEqual(before, self.slot_ids(), "a refused edit changed the layout anyway")

    def test_slot_with_no_id_is_refused_rather_than_guessed(self):
        code, out = self.run_cli("slot")
        self.assertNotEqual(0, code)
        self.assertIn("needs an id", out)

    def test_a_command_slot_stores_its_argv(self):
        self.run_cli("slot", "--add", "9")
        code, out = self.run_cli("slot", "9", "--cmd", "echo", "hi")
        self.assertEqual(0, code, out)
        slots = dict((s.get("id"), s) for s in workspace.read_layout().get("slots", []))
        # The stored key is `command`, not `cmd` — checked against a real layout after
        # guessing wrong. The property that matters is that it is a LIST.
        self.assertEqual(["echo", "hi"], slots["9"].get("command"),
                         "the argv must be stored as a LIST; a joined string would go through "
                         "a shell when the pane runs it")

    def test_a_cycle_is_stored_and_hop_advances_it(self):
        self.run_cli("slot", "--add", "9")
        self.run_cli("slot", "9", "--cycle", "a,b")
        code, out = self.run_cli("hop", "9")
        self.assertEqual(0, code, out)
        self.assertIn("9 ->", out, "hop should report where the slot landed")

    def test_hop_with_no_cycle_anywhere_says_so_instead_of_doing_nothing(self):
        code, out = self.run_cli("hop")
        self.assertNotEqual(0, code)
        self.assertIn("no slot has a cycle", out,
                      "a silent no-op would look like a broken keybinding")

    def test_slots_lists_without_mutating(self):
        self.run_cli("slot", "--add", "9")
        before = self.slot_ids()
        code, out = self.run_cli("slots")
        self.assertEqual(0, code, out)
        self.assertEqual(before, self.slot_ids(), "`slots` is a read and must not write")


if __name__ == "__main__":
    unittest.main()
