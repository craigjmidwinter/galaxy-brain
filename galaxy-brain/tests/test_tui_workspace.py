"""Tests for workspace mode — the persistent multi-panel layout.

Everything asserted here is PURE: slot definitions in, tmux argv out. That seam is what let the
nesting fix, the key-table scoping, the quoting and the cycle all be verified before a single
pane was ever created on a live tmux server.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain.tui import workspace as ws


class LayoutTest(unittest.TestCase):
    """The layout is hand-editable config, so a typo costs the slot, never the workspace."""

    def test_default_is_two_slots(self):
        # One thing always there, one thing you move through — the shape alice described. A third
        # (notes, a log, a shell) is added by the operator, not assumed for them.
        layout = ws.normalise_layout({})
        self.assertEqual([s["id"] for s in layout["slots"]], ["pinned", "hop"])

    def test_unknown_kind_is_dropped_not_guessed(self):
        layout = ws.normalise_layout({"slots": [
            {"id": "a", "kind": "session"}, {"id": "b", "kind": "telepathy"}]})
        self.assertEqual([s["id"] for s in layout["slots"]], ["a"])

    def test_duplicate_ids_are_dropped(self):
        # Position in the layout IS the pane number, so two slots with one id could not both be
        # addressed and a hop would land unpredictably.
        layout = ws.normalise_layout({"slots": [
            {"id": "a", "kind": "session"}, {"id": "a", "kind": "session"}]})
        self.assertEqual(len(layout["slots"]), 1)

    def test_an_empty_layout_falls_back_to_the_default(self):
        self.assertTrue(ws.normalise_layout({"slots": []})["slots"])
        self.assertTrue(ws.normalise_layout({"slots": [{"junk": 1}]})["slots"])

    def test_junk_never_raises(self):
        for junk in (None, [], "string", 7, {"slots": "not a list"}):
            self.assertTrue(ws.normalise_layout(junk)["slots"])

    def test_nonsense_size_is_ignored(self):
        for size in (-5, 0, 100, 900, "big", None):
            layout = ws.normalise_layout({"slots": [{"id": "a", "kind": "session", "size": size}]})
            self.assertEqual(layout["slots"][0]["size"], 0)


class SlotCommandTest(unittest.TestCase):

    def test_a_session_slot_attaches_by_exact_match(self):
        # Without `=`, `chess` attaches to `orchard` — unnerving when the destination is a live
        # agent conversation.
        argv = ws.slot_command({"kind": "session", "target": "chess"})
        self.assertEqual(argv, ["tmux", "attach", "-t", "=chess"])

    def test_a_session_on_another_tmux_server_carries_its_socket(self):
        argv = ws.slot_command({"kind": "session", "target": "cc-pilot", "socket": "fabric"})
        self.assertEqual(argv, ["tmux", "-L", "fabric", "attach", "-t", "=cc-pilot"])

    def test_a_command_slot_runs_its_argv_verbatim(self):
        # fab does not know what a note is. It knows a slot hosts a command.
        argv = ws.slot_command({"kind": "command", "command": ["vim", "/notes.md"]})
        self.assertEqual(argv, ["vim", "/notes.md"])

    def test_an_unconfigured_slot_has_no_command(self):
        self.assertIsNone(ws.slot_command({"kind": "session", "target": ""}))
        self.assertIsNone(ws.slot_command({"kind": "command", "command": []}))

    def test_a_pane_command_clears_TMUX_so_the_nested_attach_is_permitted(self):
        """The refusal that would otherwise break every session slot.

        A workspace pane IS inside tmux, and `tmux attach` is refused while `$TMUX` is set.
        """
        self.assertIn("unset TMUX", ws.shell_for(["tmux", "attach", "-t", "=x"]))

    def test_an_empty_slot_holds_its_ground_rather_than_exiting(self):
        # A pane whose command exits takes the layout's geometry with it, which is the one thing
        # a persistent workspace must not do.
        command = ws.shell_for(None, "nothing here yet")
        self.assertIn("nothing here yet", command)
        self.assertIn("cat", command)

    def test_pane_commands_survive_a_real_shell_parser(self):
        """Quoting is not optional: pane commands are composed into a shell string and some of
        the pieces come from config a human edited. Round-tripping through `shlex` — the same
        grammar /bin/sh uses — proves an argument containing a quote, a semicolon and a command
        substitution arrives as ONE argument rather than becoming three commands.
        """
        import shlex
        nasty = "it's; rm -rf /; $(touch /tmp/pwned)"
        parsed = shlex.split(ws.shell_for(["echo", nasty]))
        self.assertEqual(parsed[0], "unset")
        self.assertIn("exec", parsed)
        self.assertEqual(parsed[-1], nasty, "the argument did not survive as one token")
        self.assertEqual(parsed[-2], "echo")


class BuildCommandsTest(unittest.TestCase):

    def _layout(self, n=3):
        slots = [{"id": "s%d" % i, "kind": "session", "target": "t%d" % i} for i in range(n)]
        return ws.normalise_layout({"session": "wsx", "slots": slots})

    def _flat(self, commands):
        return [" ".join(c) for c in commands]

    def test_one_new_session_then_a_split_per_extra_slot(self):
        commands = ws.build_commands(self._layout(3))
        self.assertEqual(sum(1 for c in commands if "new-session" in c), 1)
        self.assertEqual(sum(1 for c in commands if "split-window" in c), 2)

    def test_splits_never_address_a_numbered_pane(self):
        """The bug that produced a one-pane "workspace".

        Window and pane numbering are user configuration — alice's tmux sets `pane-base-index 1`
        — so `session:0.0` addresses a pane that does not exist and every split silently fails.
        Targeting the session means the ACTIVE pane, and tmux makes each new pane active, so
        splits chain across the row without anyone counting.
        """
        for command in ws.build_commands(self._layout(3)):
            if "split-window" in command:
                self.assertNotIn("wsx:0.0", command)
                self.assertIn("wsx", command)

    def test_the_workspace_gets_its_own_prefix(self):
        # Two tmux servers competing for one prefix means alice's keystrokes never reach the
        # agent he is looking at.
        flat = self._flat(ws.build_commands(self._layout(2)))
        self.assertTrue(any("prefix C-a" in f for f in flat))

    def test_hop_keys_are_session_local_never_global(self):
        """`bind-key -n` writes the server's ROOT table, which every session shares.

        Building a workspace that way silently rebinds two keys inside all fifteen of alice's
        live Claude sessions. (It did, for about a minute, during development.) The correct
        mechanism is a private key table pointed at by this session only.
        """
        commands = ws.build_commands(self._layout(2), fab_bin="/usr/local/bin/fab")
        for command in commands:
            if "bind-key" in command:
                self.assertNotIn("-n", command, "bind-key -n is server-global")
                self.assertIn("-T", command)
                self.assertIn(ws.KEY_TABLE, command)
        flat = self._flat(commands)
        self.assertTrue(any("key-table %s" % ws.KEY_TABLE in f for f in flat))

    def test_the_prefix_still_works_inside_the_private_table(self):
        # Setting `key-table` replaces the root lookup, so the prefix must be re-bound in it.
        flat = self._flat(ws.build_commands(self._layout(2), fab_bin="/bin/fab"))
        self.assertTrue(any("switch-client -T prefix" in f for f in flat))

    def test_no_bindings_without_a_fab_path(self):
        # A hotkey that silently does nothing is worse than no hotkey.
        for command in ws.build_commands(self._layout(2), fab_bin=""):
            self.assertNotIn("bind-key", command)

    def test_an_empty_layout_builds_nothing(self):
        self.assertEqual(ws.build_commands({"slots": []}), [])


class HopTest(unittest.TestCase):

    def test_cycle_advances_and_wraps(self):
        # A hop key that stops at the end is a hop key you have to think about.
        cycle = ["a", "b", "c"]
        self.assertEqual(ws.next_in_cycle(cycle, "a"), "b")
        self.assertEqual(ws.next_in_cycle(cycle, "c"), "a")
        self.assertEqual(ws.next_in_cycle(cycle, "a", -1), "c")

    def test_an_unknown_current_entry_starts_from_the_beginning(self):
        # The cycle is edited config and the thing it points at may have gone away.
        self.assertEqual(ws.next_in_cycle(["a", "b"], "vanished"), "a")

    def test_an_empty_cycle_yields_nothing(self):
        self.assertEqual(ws.next_in_cycle([], "a"), "")
        self.assertEqual(ws.next_in_cycle(None, "a"), "")

    def test_respawn_targets_a_pane_id_not_an_index(self):
        """A pane id is stable for the pane's life; an index depends on `pane-base-index`."""
        command = ws.respawn_command("%42", ["tmux", "attach", "-t", "=x"])
        self.assertEqual(command[:5], ["tmux", "respawn-pane", "-k", "-t", "%42"])

    def test_respawn_replaces_in_place_so_geometry_survives(self):
        # Rebuilding the session would reset every pane to a default size and lose the
        # arrangement, which is the one thing a persistent workspace must not do.
        self.assertIn("-k", ws.respawn_command("%1", ["true"]))

    def test_respawn_needs_a_target(self):
        self.assertIsNone(ws.respawn_command("", ["true"]))

    def test_pane_index_follows_layout_order(self):
        layout = ws.normalise_layout({"slots": [
            {"id": "a", "kind": "session"}, {"id": "b", "kind": "session"}]})
        self.assertEqual(ws.pane_index(layout, "a"), 0)
        self.assertEqual(ws.pane_index(layout, "b"), 1)
        self.assertIsNone(ws.pane_index(layout, "nope"))


class PersistenceTest(unittest.TestCase):
    """The layout survives a restart — alice arranges his panels once."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fabws-")
        self.path = os.path.join(self.dir, "fab-workspace.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_round_trip(self):
        layout = ws.normalise_layout({"session": "w", "slots": [
            {"id": "pinned", "kind": "session", "target": "conductor"},
            {"id": "notes", "kind": "command", "command": ["vim", "/n.md"]}]})
        self.assertTrue(ws.write_layout(layout, self.path))
        back = ws.read_layout(self.path)
        self.assertEqual(back["slots"][0]["target"], "conductor")
        self.assertEqual(back["slots"][1]["command"], ["vim", "/n.md"])

    def test_a_corrupt_file_costs_the_arrangement_not_the_workspace(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json at all")
        self.assertTrue(ws.read_layout(self.path)["slots"])

    def test_an_absent_file_reads_as_the_default(self):
        self.assertTrue(ws.read_layout(os.path.join(self.dir, "nope.json"))["slots"])

    def test_an_unwritable_path_returns_false_not_an_exception(self):
        blocker = os.path.join(self.dir, "blocker")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("not a directory\n")
        self.assertFalse(ws.write_layout(ws.normalise_layout({}),
                                         os.path.join(blocker, "sub", "layout.json")))


if __name__ == "__main__":
    unittest.main()
