"""Tests for workspace mode — the persistent multi-panel layout.

Everything asserted here is PURE: slot definitions in, tmux argv out. That seam is what let the
nesting fix, the key-table scoping, the quoting and the cycle all be verified before a single
pane was ever created on a live tmux server.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from mindseye import workspace as ws


def _quiet(test):
    """Swallow this test's own stdout/stderr. The verbs under test SAY things — that is half of
    what makes a refusal a refusal — and a suite that prints them is a suite nobody reads."""
    import io
    saved = (sys.stdout, sys.stderr)
    sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
    test.addCleanup(lambda: setattr(sys, "stderr", saved[1]))
    test.addCleanup(lambda: setattr(sys, "stdout", saved[0]))


class LayoutTest(unittest.TestCase):
    """The layout is hand-editable config, so a typo costs the slot, never the workspace."""

    def test_default_is_the_conductor_then_hop_and_no_board(self):
        """Two slots: the pinned Conductor and the hop panel. The board panel is retired (alice,
        2026-11-05: "we don't need the board on any eye ... take it out of eye across the
        fleet"), so a fresh layout has no board and nothing is stacked."""
        layout = ws.normalise_layout({})
        self.assertEqual([s["id"] for s in layout["slots"]], ["pinned", "hop"])
        self.assertEqual(layout["slots"][0]["target"], ws.DEFAULT_CONDUCTOR)
        self.assertFalse(ws.has_stack(layout))

    def test_a_saved_board_slot_is_dropped_on_read(self):
        # Every eye stops building the board on its next read, with no hand edit: the bare
        # command, a full path and a respawn-loop wrapper are all recognised; a stacked slot of
        # any other command is kept.
        for command in (["cockpit-board-tui"], ["stem-board-tui"], ["/usr/local/bin/stem-board-tui"],
                        ["sh", "-c", "while :; do stem-board-tui; sleep 2; done"],
                        ["sh", "-c", "stem-board-tui&&sleep 1"],
                        ["sh", "-c", "TERM=xterm stem-board-tui || true"],
                        # wrappers and option clusters (a reviewer's F1 on 36b2519)
                        ["bash", "-lc", "stem-board-tui"], ["sh", "-ec", "stem-board-tui"],
                        ["env", "FOO=1", "stem-board-tui"], ["nohup", "stem-board-tui"],
                        ["timeout", "5", "stem-board-tui"], ["timeout", "-s", "KILL", "5m", "stem-board-tui"],
                        ["watch", "-n2", "stem-board-tui"], ["watch", "-n", "2", "stem-board-tui"],
                        ["nice", "-n", "10", "setsid", "stdbuf", "-oL", "stem-board-tui"],
                        ["sh", "-c", "env stem-board-tui"], ["sh", "-c", "(stem-board-tui)"],
                        ["sh", "-c", "exec stem-board-tui"], ["sh", "-c", "bash -lc 'stem-board-tui'"],
                        ["pwsh", "-ExecutionPolicy", "Bypass", "-Command", "stem-board-tui"],
                        ["powershell.exe", "-NoProfile", "-File", "C:\\bin\\stem-board-tui.ps1"],
                        ["cmd", "/c", "stem-board-tui"]):
            layout = ws.normalise_layout({"slots": [
                {"id": "board", "kind": "command", "command": command,
                 "stack": {"over": "pinned", "size": 40}},
                {"id": "pinned", "kind": "session", "target": "conductor"},
                {"id": "hop", "kind": "session"}]})
            self.assertEqual([s["id"] for s in layout["slots"]], ["pinned", "hop"], command)
        kept = ws.normalise_layout({"slots": [
            {"id": "notes", "kind": "command", "command": ["notes-tui"],
             "stack": {"over": "pinned", "size": 40}},
            {"id": "pinned", "kind": "session", "target": "conductor"}]})
        self.assertEqual([s["id"] for s in kept["slots"]], ["notes", "pinned"])
        # a retired name that is only an ARGUMENT is not a run of it (a reviewer's N1)
        for command in (["vim", "/home/you/notes/stem-board-tui"], ["less", "stem-board-tui.log"],
                        ["sh", "-c", "grep stem-board-tui ~/notes.md"],
                        ["bash", "-lc", "grep stem-board-tui notes"],
                        ["env", "EDITOR=stem-board-tui", "vim", "x"],
                        ["timeout", "5", "less", "stem-board-tui.log"],
                        ["bash", "--rcfile", "stem-board-tui"],
                        ["pwsh", "-ExecutionPolicy", "Bypass", "-Command", "Get-Content stem-board-tui.log"]):
            argued = ws.normalise_layout({"slots": [
                {"id": "notes", "kind": "command", "command": command},
                {"id": "pinned", "kind": "session", "target": "conductor"}]})
            self.assertEqual([s["id"] for s in argued["slots"]], ["notes", "pinned"], command)
        # a session slot that happens to be called "board" is not a retired command
        named = ws.normalise_layout({"slots": [{"id": "board", "kind": "session", "target": "x"}]})
        self.assertEqual([s["id"] for s in named["slots"]], ["board"])

    def test_the_default_layout_is_never_shared_with_its_callers(self):
        # The fallback used to hand out shallow copies, which share the nested `stack` dict. One
        # caller editing a layout it believes it owns would have rewritten the default for the
        # whole process.
        first = ws.normalise_layout({"slots": []})
        first["slots"][0]["target"] = "edited"
        first["slots"][0]["cycle"].append("x")
        again = ws.normalise_layout({"slots": []})["slots"][0]
        self.assertEqual((again["target"], again["cycle"]), (ws.DEFAULT_CONDUCTOR, []))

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


class StackTest(unittest.TestCase):
    """A slot that sits ON another slot rather than beside it.

    alice's ask: the board goes in the TOP HALF of the Conductor's column, not in a fourth column
    of its own. The layout field is generic — any slot may stack on any other — and everything
    here pins the rules that keep the pane order tmux builds and the pane order the layout
    describes from drifting apart.
    """

    def _stacked(self, slots):
        return ws.normalise_layout({"slots": slots})["slots"]

    def test_a_stacked_slot_is_moved_to_sit_before_its_target(self):
        # Hand-edited config, so the human may type them in any order. Reordering here means the
        # layout is right whatever they typed, rather than subtly one pane off in every lookup.
        slots = self._stacked([
            {"id": "pinned", "kind": "session", "target": "conductor"},
            {"id": "hop", "kind": "session", "target": ""},
            {"id": "board", "kind": "command", "command": ["x"],
             "stack": {"over": "pinned", "size": 40}}])
        self.assertEqual([s["id"] for s in slots], ["board", "pinned", "hop"])
        self.assertEqual(ws.pane_index({"slots": slots}, "pinned"), 1)

    def test_a_stack_over_a_slot_that_is_not_there_costs_the_stack_not_the_slot(self):
        # Losing the panel would be a harsher punishment for a typo than losing its position.
        slots = self._stacked([
            {"id": "a", "kind": "session"},
            {"id": "board", "kind": "command", "command": ["x"], "stack": {"over": "ghost"}}])
        self.assertEqual([s["id"] for s in slots], ["a", "board"])
        self.assertIsNone(slots[1]["stack"])

    def test_a_slot_cannot_stack_on_itself(self):
        slots = self._stacked([{"id": "a", "kind": "session", "stack": {"over": "a"}}])
        self.assertIsNone(slots[0]["stack"])

    def test_a_stack_on_a_stack_is_refused(self):
        # A three-deep column is a different arrangement from "a slot above another", and
        # refusing keeps `select-pane -L` navigation across the row unambiguous.
        slots = self._stacked([
            {"id": "base", "kind": "session"},
            {"id": "mid", "kind": "command", "command": ["x"], "stack": {"over": "base"}},
            {"id": "top", "kind": "command", "command": ["y"], "stack": {"over": "mid"}}])
        self.assertIsNotNone(ws.slot_by_id({"slots": slots}, "mid")["stack"])
        self.assertIsNone(ws.slot_by_id({"slots": slots}, "top")["stack"])

    def test_only_the_first_stack_over_one_target_wins(self):
        slots = self._stacked([
            {"id": "base", "kind": "session"},
            {"id": "one", "kind": "command", "command": ["x"], "stack": {"over": "base"}},
            {"id": "two", "kind": "command", "command": ["y"], "stack": {"over": "base"}}])
        self.assertIsNotNone(ws.slot_by_id({"slots": slots}, "one")["stack"])
        self.assertIsNone(ws.slot_by_id({"slots": slots}, "two")["stack"])

    def test_nonsense_in_a_stack_costs_the_percentage_not_the_stack(self):
        # A percentage is the least important thing anybody typed.
        for size in (-5, 0, 100, 900, "big", None):
            slots = self._stacked([
                {"id": "a", "kind": "session"},
                {"id": "b", "kind": "command", "command": ["x"],
                 "stack": {"over": "a", "size": size}}])
            self.assertEqual(ws.slot_by_id({"slots": slots}, "b")["stack"]["size"],
                             ws.STACK_SIZE)

    def test_junk_in_a_stack_never_raises(self):
        for junk in (None, [], "over pinned", 7, {}, {"over": ""}):
            slots = self._stacked([{"id": "a", "kind": "session", "stack": junk}])
            self.assertIsNone(slots[0]["stack"])

    def test_stack_helpers_are_total_on_raw_dicts(self):
        # `build_commands` is handed un-normalised layouts by its own tests and by anything that
        # builds one by hand, so the helpers must not assume the normaliser ran.
        for junk in ({}, {"slots": []}, {"slots": ["not a dict"]}, {"slots": [{"id": "a"}]}):
            self.assertFalse(ws.has_stack(junk))
            self.assertEqual(ws.stacked_slots(junk), [])
        self.assertFalse(ws.has_stack(ws.normalise_layout({})))
        self.assertTrue(ws.has_stack(ws.normalise_layout({"slots": [
            {"id": "notes", "kind": "command", "command": ["notes-tui"],
             "stack": {"over": "pinned", "size": 40}},
            {"id": "pinned", "kind": "session", "target": "conductor"}]})))


class ResolveArgvTest(unittest.TestCase):
    """A command slot's binary, found at build time rather than hoped for at run time."""

    def test_a_bare_name_becomes_an_absolute_path(self):
        # tmux's server environment is whatever it was started with and regularly not the login
        # shell's PATH — the same fact `_navigator_bin` exists for.
        argv, note = ws.resolve_argv(["cockpit-board-tui"], lambda n: "/opt/bin/" + n)
        self.assertEqual(argv, ["/opt/bin/cockpit-board-tui"])
        self.assertEqual(note, "")

    def test_an_explicit_path_is_left_alone(self):
        argv, note = ws.resolve_argv(["/usr/bin/vim", "/n.md"], lambda n: "/wrong/" + n)
        self.assertEqual(argv, ["/usr/bin/vim", "/n.md"])
        self.assertEqual(note, "")

    def test_a_missing_binary_costs_the_panel_and_never_the_build(self):
        """The pane says one line. It does not loop reprinting `command not found`.

        `shell_for` wraps a slot's command in `while :; do …; done`, so a name that does not
        resolve would spin, and a spinning panel looks like a crash that is not one.
        """
        argv, note = ws.resolve_argv(["cockpit-board-tui"], lambda n: "")
        self.assertIsNone(argv)
        self.assertIn("cockpit-board-tui", note)
        self.assertIn("not on PATH", note)

    def test_no_resolver_is_a_no_op(self):
        # Which is what keeps this out of the way of every caller that does not want it.
        self.assertEqual(ws.resolve_argv(["vim", "/n.md"]), (["vim", "/n.md"], ""))
        self.assertEqual(ws.resolve_argv(None), ([], ""))

    def test_an_absent_binary_shows_the_note_and_not_the_filler(self):
        """`eye fill` lists sessions to point a slot at, which is no answer at all to "the tool
        this panel runs is not installed" — it offers a menu of the wrong thing."""
        layout = ws.normalise_layout({"slots": [
            {"id": "board", "kind": "command", "command": ["nope-tui"]}]})
        plan = dict(ws.pane_plan(layout, eye_bin="/bin/eye", resolve=lambda n: ""))
        self.assertIn("not on PATH", plan["board"])
        self.assertNotIn("fill", plan["board"])


class SlotCommandTest(unittest.TestCase):

    def test_a_local_session_slot_runs_NOTHING(self):
        """The inversion in one assertion.

        A local session is not RUN in the pane — it is MOVED into it with `join-pane`. `None` is
        how the caller knows to drive tmux instead of spawning something, and it is why there is
        no nested attach on this path, hence no second client to clamp sizing and no second
        prefix to collide with.
        """
        slot = {"kind": "session", "target": "chess", "node": "laptop"}
        self.assertIsNone(ws.slot_command(slot, local_node="laptop"))
        self.assertTrue(ws.is_local_session_slot(slot, "laptop"))

    def test_a_remote_session_slot_goes_over_ssh(self):
        # A remote pane cannot be moved, so this is where the nested-attach mechanism still
        # applies — between two DIFFERENT tmux servers, sharing neither prefix nor client.
        slot = {"kind": "session", "target": "probe", "node": "host-e"}
        argv = ws.slot_command(slot, local_node="laptop", host="10.0.0.1")
        self.assertEqual(argv, ["ssh"] + ws.SSH_KEEPALIVE + ["-t", "10.0.0.1", ws.REMOTE_TMUX_PATH + " tmux attach -t '=probe'"])
        self.assertFalse(ws.is_local_session_slot(slot, "laptop"))

    def test_a_remote_slot_carries_its_socket(self):
        argv = ws.slot_command({"kind": "session", "target": "cc-pilot", "socket": "fabric",
                                "node": "host-e"}, local_node="laptop", host="h")
        self.assertEqual(argv[-1], ws.REMOTE_TMUX_PATH + " tmux -L fabric attach -t '=cc-pilot'")

    def test_a_remote_target_is_QUOTED_for_the_far_shell(self):
        """`ssh` hands its command to a shell ON THE FAR HOST — so this is the one place in eye
        where a name becomes shell syntax.

        Everywhere else eye builds argv lists and no shell is involved, which is why this was
        easy to miss: the remote path joins its argv into a STRING because ssh's interface is a
        string. A session called `x;curl …|sh` then runs on the far host the moment somebody
        points a panel at it. Session names are not a trust boundary — they come off the fabric,
        from whoever created the session — so the name is quoted rather than trusted.
        """
        argv = ws.slot_command({"kind": "session", "target": "x; touch /tmp/pwned",
                                "node": "host-e"}, local_node="laptop", host="h")
        # The metacharacter is still THERE — inside quotes, so the far shell passes it to tmux
        # as part of a session name instead of reading it as a second command.
        self.assertEqual(argv[-1], ws.REMOTE_TMUX_PATH + " tmux attach -t '=x; touch /tmp/pwned'")
        argv = ws.slot_command({"kind": "session", "target": "probe", "socket": "s; id",
                                "node": "host-e"}, local_node="laptop", host="h")
        self.assertEqual(argv[-1], ws.REMOTE_TMUX_PATH + " tmux -L 's; id' attach -t '=probe'")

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

    def test_a_pane_outlives_what_it_runs(self):
        """Measured: detaching from the session inside a panel ended the `tmux attach`, which
        ended the pane's command, which closed the PANE — and with a single-slot layout that
        destroyed the whole workspace. The session itself survived, correctly; the arrangement
        did not, and rebuilding it is exactly the cost a persistent workspace exists to avoid."""
        command = ws.shell_for(["tmux", "attach", "-t", "=x"], label="x")
        self.assertIn("while", command)
        self.assertIn("re-enter", command)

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
        nasty = "it's; touch /tmp/pwned; $(id) && echo no"
        # `punctuation_chars=True` makes shlex treat `;`, `&&` and friends as separators the way
        # /bin/sh does — without it the separator after a quoted word is glued onto the word and
        # the test cannot tell correct quoting from broken quoting.
        lexer = shlex.shlex(ws.shell_for(["echo", nasty]), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
        self.assertIn("unset", tokens)
        self.assertIn(nasty, tokens, "the argument did not survive as one token")
        self.assertEqual(tokens[tokens.index(nasty) - 1], "echo")


class BuildCommandsTest(unittest.TestCase):

    def _layout(self, n=3):
        slots = [{"id": "s%d" % i, "kind": "session", "target": "t%d" % i} for i in range(n)]
        return ws.normalise_layout({"session": "wsx", "slots": slots})

    def _flat(self, commands):
        return [" ".join(c) for c in commands]

    def test_the_navigator_is_the_first_pane_and_runs_fab(self):
        """fab runs INSIDE tmux as the navigator — the inversion's whole shape."""
        commands = ws.build_commands(self._layout(2), fab_bin="/bin/fab")
        first = [c for c in commands if "new-session" in c][0]
        self.assertIn("/bin/fab", first[-1])

    def test_one_new_session_then_a_split_per_slot(self):
        # The navigator occupies the session's first pane, so N slots means N splits.
        commands = ws.build_commands(self._layout(3))
        self.assertEqual(sum(1 for c in commands if "new-session" in c), 1)
        self.assertEqual(sum(1 for c in commands if "split-window" in c), 3)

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

    def test_a_purely_local_workspace_leaves_the_prefix_KEY_alone(self):
        """Under the inversion there is nothing to protect against.

        A local session is a moved pane in the operator's own tmux — one layer, one prefix — so
        moving the prefix to a DIFFERENT KEY would gratuitously break the muscle memory the
        parity bar exists to protect. alice's prefix is C-a; a workspace that silently made it
        C-b fails that bar in the same way a swallowed keystroke does.

        The key is what must not move. The session's `prefix` OPTION is set to `None` and the
        same key is bound in eye's own table instead — measured on tmux 3.6a, the option
        preempts the session key-table, so that is the only way `C-a j` can mean something inside
        the workspace without writing to the server-global `prefix` table. Which key the operator
        presses is unchanged, and every binding they have still fires (see `PrefixPathTest`).
        """
        flat = self._flat(ws.build_commands(self._layout(2), local_node="laptop",
                                            fab_bin="/bin/eye", operator_prefix="C-a"))
        moved = [f for f in flat if f.startswith("tmux set-option") and " prefix" in f
                 and not f.endswith(" None")]
        self.assertEqual(moved, [], "a local workspace moved the prefix to another key")
        self.assertTrue(any("bind-key -T %s C-a" % ws.KEY_TABLE in f for f in flat))

    def test_a_workspace_with_a_REMOTE_slot_does_override_the_prefix(self):
        # A remote slot is still a nested attach to another host's tmux, and there the two layers
        # genuinely compete — so the derived prefix applies exactly then. It is the key bound in
        # eye's table that carries it, the session option having been neutralised for both
        # cases alike.
        layout = ws.normalise_layout({"session": "wsx", "prefix": "C-b", "slots": [
            {"id": "r", "kind": "session", "target": "t", "node": "host-e"}]})
        commands = ws.build_commands(layout, local_node="laptop", fab_bin="/bin/eye",
                                     operator_prefix="C-a")
        gate = [c for c in commands
                if c[:4] == ["tmux", "bind-key", "-T", ws.KEY_TABLE]
                and c[5:] == ["switch-client", "-T", ws.PREFIX_TABLE]]
        self.assertEqual([c[4] for c in gate], ["C-b"])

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
                # eye owns TWO tables now — `eye` for the no-prefix keys and the mouse, and
                # `eye-prefix` for what the prefix leads to. Both are private; the rule is that
                # neither is `root` or `prefix`.
                self.assertIn(command[command.index("-T") + 1], ws.PRIVATE_TABLES)
        flat = self._flat(commands)
        self.assertTrue(any("key-table %s" % ws.KEY_TABLE in f for f in flat))

    def test_the_prefix_still_works_inside_the_private_table(self):
        # Setting `key-table` replaces the root lookup, so the prefix must be re-bound in it.
        flat = self._flat(ws.build_commands(self._layout(2), fab_bin="/bin/fab"))
        self.assertTrue(any("switch-client -T prefix" in f for f in flat))

    def test_nothing_is_bound_into_the_global_prefix_table(self):
        """The `prefix` key table is SERVER-GLOBAL, exactly like `root`.

        The obvious nested-tmux escape hatch — `<prefix> <prefix>` forwarding a press inward —
        lives in that table, so adding it would change a key's meaning in every one of the
        operator's sessions: the same mistake as `bind-key -n`, one table over. It is also
        unnecessary, because `choose_prefix` guarantees the two prefixes differ and the inner one
        is absent from the workspace's table, so it passes straight through. Parity by NOT
        intercepting the key beats intercepting it and forwarding it back.

        eye REACHES the global prefix table — `eye-prefix`'s catch-all re-dispatches every key
        it does not claim into it, which is how `C-a c` still makes a window inside the workspace
        — but it never WRITES to it. Reading somebody's table is not the same as editing it.
        """
        for command in ws.build_commands(self._layout(2), fab_bin="/bin/fab"):
            if "bind-key" in command:
                self.assertIn(command[command.index("-T") + 1], ws.PRIVATE_TABLES)

    def test_the_workspace_prefix_never_collides_with_the_inner_one(self):
        """Measured on alice's machine: his server-global prefix is C-a, which is what this
        module originally hardcoded for the workspace. Two tmux layers sharing a prefix means the
        outer one eats every press and the agent in the panel can never be reached with its own
        keys."""
        for inner in ("C-a", "C-b", "C-z"):
            self.assertNotEqual(ws.choose_prefix(inner), inner)

    def test_a_remote_slots_prefix_is_avoided_too(self):
        """perch on the Mac, 2026-10-27: the local prefix is C-a and every slot is a remote attach
        to fabric, whose prefix is C-b. Avoiding only the local prefix picked C-b, the remote
        sessions' own key, and `C-a j` fell through to the pane."""
        perch = {"slots": [
            {"id": "a", "kind": ws.SLOT_SESSION, "target": "conductor", "node": "falcon"},
            {"id": "b", "kind": ws.SLOT_SESSION, "target": "brainstem", "node": "falcon",
             "socket": "fleet"},
            {"id": "c", "kind": ws.SLOT_COMMAND, "command": ["stem-board-tui"], "node": "falcon"},
        ]}
        asked = []

        def remote(node, socket):
            asked.append((node, socket))
            return "C-b"

        inner = ws.inner_prefixes(perch, "laptop", "C-a", remote)
        self.assertEqual(inner, {"C-b"}, "a remote slot nests the FAR server's prefix")
        self.assertEqual(asked, [("falcon", ""), ("falcon", "fleet")], "command slots ask nothing")
        self.assertNotEqual(ws.choose_prefix(inner), "C-b")
        self.assertEqual(ws.choose_prefix(inner), "C-a")
        # an unknown remote prefix is tmux's default, never "nothing to avoid"
        self.assertEqual(ws.inner_prefixes(perch, "laptop", "C-a", lambda n, s: ""), {"C-b"})
        self.assertEqual(ws.inner_prefixes(perch, "laptop", "C-a"), {"C-b"})
        # the same layout seen FROM fabric is all local
        self.assertEqual(ws.inner_prefixes(perch, "falcon", "C-b", remote), {"C-b"})
        # local and remote both nested: no default is free, so the caller has to say so
        mixed = {"slots": perch["slots"] + [
            {"id": "d", "kind": ws.SLOT_SESSION, "target": "notes", "node": "laptop"}]}
        both = ws.inner_prefixes(mixed, "laptop", "C-a", remote)
        self.assertEqual(both, {"C-a", "C-b"})
        self.assertIn(ws.choose_prefix(both), both)
        self.assertEqual(ws.choose_prefix(both, "C-q"), "C-q", "a free preferred key wins")
        self.assertEqual(ws.choose_prefix(both, "C-b"), "C-b", "documented: no free default")

    def test_choose_prefix_keeps_its_single_prefix_answers(self):
        self.assertEqual(ws.choose_prefix("C-a"), "C-b")
        self.assertEqual(ws.choose_prefix("C-b"), "C-a")
        self.assertEqual(ws.choose_prefix(""), "C-a")
        self.assertEqual(ws.choose_prefix("C-a", "C-a"), "C-b", "a colliding preference loses")

    def test_no_bindings_without_a_fab_path(self):
        # A hotkey that silently does nothing is worse than no hotkey.
        for command in ws.build_commands(self._layout(2), fab_bin=""):
            self.assertNotIn("bind-key", command)

    def test_a_slotless_layout_still_builds_the_navigator(self):
        # A workspace with no slots is still a navigator — that is the pane fab lives in.
        commands = ws.build_commands({"slots": []}, fab_bin="/bin/fab")
        self.assertTrue(any("new-session" in c for c in commands))


class StackedBuildTest(unittest.TestCase):
    """Building a slot that sits on top of another, which is the board over the Conductor.

    Everything asserted here was measured against tmux 3.6a before it was written down: the
    generated argv was replayed onto a throwaway socket, and the resulting panes came out
    `navigator | (board over pinned) | hop` with the pane LIST in exactly that order.
    """

    def _layout(self):
        return ws.normalise_layout({"session": "wsx", "slots": [
            {"id": "board", "kind": "command", "command": ["/bin/board"],
             "stack": {"over": "pinned", "size": 50}},
            {"id": "pinned", "kind": "session", "target": "conductor"},
            {"id": "hop", "kind": "session", "target": "orchard"}]})

    def _flat(self, commands):
        return [" ".join(c) for c in commands]

    def test_a_stacked_slot_is_not_part_of_the_row(self):
        """Three slots, two horizontal splits.

        The obvious version — split the column vertically when its pane is created — does not
        work: the NEXT `-h` split then splits the bottom half instead of the whole row, and the
        panel after the stacked one comes out half height.
        """
        commands = ws.build_commands(self._layout(), fab_bin="/bin/fab", local_node="laptop")
        self.assertEqual(sum(1 for c in commands if "split-window" in c and "-h" in c), 2)
        self.assertEqual(sum(1 for c in commands if "split-window" in c and "-b" in c), 1)

    def test_the_stack_is_split_AFTER_the_row_is_evened(self):
        """`even-horizontal` puts every pane in one row BY DEFINITION.

        Running it after a stack flattens the column straight back into a fourth panel — silently,
        and only on the first build, which is the worst way to find out. It is still wanted, so it
        runs while the row is still only a row.
        """
        flat = self._flat(ws.build_commands(self._layout(), fab_bin="/bin/fab",
                                            local_node="laptop"))
        even = [i for i, f in enumerate(flat) if "even-horizontal" in f]
        stack = [i for i, f in enumerate(flat) if "split-window -b -v" in f]
        self.assertTrue(even and stack)
        self.assertLess(even[0], stack[0])

    def test_the_stack_navigates_by_direction_never_by_a_pane_number(self):
        """The mistake this file has already made twice, refused a third time.

        Pane numbering is user configuration — alice's tmux sets `pane-base-index 1` — so
        `wsx.1` addresses a pane that does not exist and the split silently lands somewhere else.
        Directional movement carries no such assumption: N presses left from the right-hand end
        of a row of full-height panes reaches the Nth pane from the right, whatever anyone
        numbered them.
        """
        commands = ws.build_commands(self._layout(), fab_bin="/bin/fab", local_node="laptop")
        # `select-pane` also appears INSIDE the mouse bindings, which are not navigation.
        moves = [c for c in commands if c[1] == "select-pane"]
        # pinned sits one to the left of hop, which is where tmux leaves the active pane.
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0], ["tmux", "select-pane", "-t", "wsx", "-L"])
        for command in commands:
            if "split-window" in command or "select-pane" in command:
                self.assertNotIn("wsx.1", command)
                self.assertNotIn("wsx.2", command)

    def test_two_stacks_are_applied_right_to_left(self):
        """The one ordering that stays true.

        Each stack turns a full-height column into two half-height panes, and moving `-L` ACROSS
        one of those is ambiguous — tmux has to pick which half. Working from the right means
        every column crossed on the way to the next target is still whole.
        """
        layout = ws.normalise_layout({"session": "wsx", "slots": [
            {"id": "a", "kind": "session", "target": "ta"},
            {"id": "overA", "kind": "command", "command": ["/x"], "stack": {"over": "a"}},
            {"id": "b", "kind": "session", "target": "tb"},
            {"id": "c", "kind": "session", "target": "tc"},
            {"id": "overC", "kind": "command", "command": ["/y"], "stack": {"over": "c"}}]})
        flat = self._flat(ws.build_commands(layout, fab_bin="/bin/fab", local_node="laptop"))
        order = [f for f in flat if f.startswith("tmux select-pane")
                 or f.startswith("tmux split-window -b -v")]
        # c is row pane 3 and the active pane is 3, so it needs no movement; a is row pane 1, two
        # further left. Right-to-left: c first, then two moves, then a.
        self.assertTrue(order[0].startswith("tmux split-window -b -v"), order)
        self.assertEqual(sum(1 for f in order if "select-pane" in f), 2)
        self.assertTrue(order[-1].startswith("tmux split-window -b -v"), order)

    def test_a_layout_with_no_stack_generates_no_navigation_at_all(self):
        # The whole stacking mechanism is additive: a layout that does not use it produces
        # byte-identical output to the one that predates it.
        layout = ws.normalise_layout({"session": "wsx", "slots": [
            {"id": "pinned", "kind": "session", "target": "t"},
            {"id": "hop", "kind": "session", "target": "u"}]})
        for command in ws.build_commands(layout, fab_bin="/bin/fab", local_node="laptop"):
            self.assertNotEqual(command[1], "select-pane")
            if command[1] == "split-window":
                self.assertNotIn("-b", command)

    def test_the_stacked_pane_carries_its_own_percentage(self):
        flat = self._flat(ws.build_commands(self._layout(), fab_bin="/bin/fab",
                                            local_node="laptop"))
        split = [f for f in flat if "split-window -b -v" in f][0]
        self.assertIn("-l 50%", split)           # tmux 3.4 refuses -p in a detached window: size missing
        old = self._flat(ws.build_commands(self._layout(), fab_bin="/bin/fab", local_node="laptop",
                                           tmux_version="tmux 3.0a"))
        self.assertIn("-p 50", [f for f in old if "split-window -b -v" in f][0])


class NavigatorFlagTest(unittest.TestCase):
    """`"navigator": false` — a workspace of the operator's own panels and nothing else.

    alice's target shape is two primary panels (the pinned Conductor and the hop panel) plus the
    board stacked over the first. `fab agents` was a third thing in a row with room for two, so
    every `eye --reset` rebuilt a pane they closed by hand a minute later. The flag is how the
    layout says so; the default stays TRUE, because a default of false would silently delete a
    panel from every layout written before the field existed.
    """

    def _layout(self, navigator=None, stack=True):
        raw = {"session": "wsx", "slots": [
            {"id": "board", "kind": "command", "command": ["/bin/board"],
             "stack": {"over": "pinned", "size": 50}} if stack else
            {"id": "board", "kind": "command", "command": ["/bin/board"]},
            {"id": "pinned", "kind": "session", "target": "conductor", "node": "laptop"},
            {"id": "hop", "kind": "session", "target": "orchard", "node": "laptop"}]}
        if navigator is not None:
            raw["navigator"] = navigator
        return ws.normalise_layout(raw)

    def _flat(self, commands):
        return [" ".join(c) for c in commands]

    def _argv_stream(self, commands):
        return " ".join(self._flat(commands))

    # ----- the field itself -------------------------------------------------

    def test_absent_means_the_navigator_stays(self):
        """ABSENT IS NOT FALSE. Every layout on disk predates the field and has a navigator."""
        self.assertTrue(ws.has_navigator(self._layout()))
        self.assertIs(self._layout()["navigator"], True)
        self.assertTrue(ws.has_navigator(ws.normalise_layout({})))
        self.assertTrue(ws.has_navigator(ws.DEFAULT_LAYOUT))

    def test_false_means_false(self):
        self.assertFalse(ws.has_navigator(self._layout(False)))
        self.assertIs(self._layout(False)["navigator"], False)

    def test_has_navigator_is_total(self):
        # It is handed un-normalised layouts by `build_commands`' own callers.
        for raw in ({}, {"slots": []}, None, "not a layout"):
            self.assertTrue(ws.has_navigator(raw), raw)

    # ----- what the build does with it --------------------------------------

    def test_no_navigator_means_no_navigator_pane_in_the_argv(self):
        """The whole point, asserted on the argv stream: nothing runs `fab agents`."""
        stream = self._argv_stream(ws.build_commands(
            self._layout(False), fab_bin="/bin/eye", navigator_cmd="/bin/fab",
            local_node="laptop"))
        self.assertNotIn("agents", stream)
        self.assertNotIn("/bin/fab", stream)

    def test_the_navigator_pane_is_gone_not_merely_empty(self):
        """A pane count, because a suppressed navigator that still occupies a pane would push
        every slot one to the right and every pane lookup with it."""
        with_nav = ws.build_commands(self._layout(True), fab_bin="/bin/fab", local_node="laptop")
        without = ws.build_commands(self._layout(False), fab_bin="/bin/fab", local_node="laptop")
        # navigator, then two `-h` splits for pinned and hop, then the board stacked on pinned.
        self.assertEqual(sum(1 for c in with_nav if "split-window" in c), 3)
        # pinned IS the session's pane, so one `-h` split for hop and the board's stack. One pane
        # fewer and one split fewer, which is the difference being asserted.
        self.assertEqual(sum(1 for c in without if "split-window" in c), 2)
        self.assertEqual(sum(1 for c in without if "new-session" in c), 1)

    def test_the_session_is_created_with_a_real_panel_and_never_the_stacked_one(self):
        """alice's layout lists the board FIRST — `_place_stacks` puts a stacked slot immediately
        ahead of its target — so `plan[0]` without a navigator is a pane that must not exist yet.
        Creating the session with it would seat the board where the Conductor goes and then split
        the board again."""
        commands = ws.build_commands(self._layout(False), fab_bin="/bin/fab", local_node="laptop")
        new = [c for c in commands if "new-session" in c][0]
        self.assertIn("joining conductor", new[-1])
        self.assertNotIn("/bin/board", new[-1])
        self.assertEqual([c for c in commands if "@perch-slot" in c][0][-1], "pinned")

    def test_the_board_still_lands_on_the_conductor_column(self):
        """The stack survives losing the navigator. Its target is now the row's HEAD, which the
        old count — panes after the navigator — left out of the map entirely, silently dropping
        the board."""
        flat = self._flat(ws.build_commands(self._layout(False), fab_bin="/bin/fab",
                                            local_node="laptop"))
        stack = [f for f in flat if "split-window -b -v" in f]
        self.assertEqual(len(stack), 1)
        self.assertIn("/bin/board", stack[0])
        # One `select-pane -L` from the right-hand end of a two-pane row lands on the first.
        self.assertEqual(sum(1 for f in flat if f.endswith("select-pane -t wsx -L")), 1)

    def test_the_build_never_sizes_a_pane_itself(self):
        """The build asks for no widths at all — sizing is the caller's, which is the next test.
        `resize-pane -M` inside a mouse BINDING is not a resize, it is a drag handle."""
        for command in ws.build_commands(self._layout(False), fab_bin="/bin/fab",
                                         local_node="laptop"):
            if command[1] == "resize-pane":
                self.fail("the build resized a pane: %s" % " ".join(command))
            self.assertNotIn("-x", command)

    def test_no_fixed_width_sizing_when_there_is_no_navigator_to_size(self):
        """`_size_navigator` clamps `panes[0]` to a share of the terminal. With no navigator that
        pane is alice's own panel — the board or the Conductor — so an unconditional call would
        squeeze a conversation to 30% and then warn about the squeeze."""
        from mindseye import cli
        _quiet(self)
        calls = []
        for name, value in (("_run", lambda argv: calls.append(list(argv)) or 0),
                            ("pane_ids", lambda session: ["%0", "%1", "%2"]),
                            ("_terminal_size", lambda: (200, 50))):
            old = getattr(cli, name)
            setattr(cli, name, value)
            self.addCleanup(setattr, cli, name, old)

        cli._size_navigator("wsx", self._layout(False))
        self.assertEqual(calls, [])

        # ...and the layout that kept its navigator is sized exactly as it always was.
        cli._size_navigator("wsx", self._layout(True))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:5], ["tmux", "resize-pane", "-t", "%0", "-x"])

    def test_the_row_is_still_evened(self):
        # Two panels are still a row, and a row is still evened before anything is stacked on it.
        flat = self._flat(ws.build_commands(self._layout(False), fab_bin="/bin/fab",
                                            local_node="laptop"))
        self.assertIn("tmux select-layout -t wsx even-horizontal", flat)

    def test_a_lone_panel_is_not_evened(self):
        # One pane is not a row; `even-horizontal` on it is a command with nothing to do.
        layout = ws.normalise_layout({"session": "wsx", "navigator": False, "slots": [
            {"id": "only", "kind": "command", "command": ["/bin/thing"]}]})
        flat = self._flat(ws.build_commands(layout, fab_bin="/bin/fab", local_node="laptop"))
        self.assertFalse([f for f in flat if "even-horizontal" in f])
        self.assertTrue([f for f in flat if "new-session" in f])

    def test_everything_else_is_untouched(self):
        """Keys, mouse, titles and the prefix path belong to the workspace, not to the navigator.
        Turning a panel off must not quietly turn the workspace off with it."""
        flat = self._flat(ws.build_commands(self._layout(False), fab_bin="/bin/eye",
                                            local_node="laptop"))
        stream = " ".join(flat)
        self.assertIn("key-table", stream)
        self.assertIn("MouseDown1Pane", stream)
        self.assertIn("pane-border-status", stream)
        self.assertIn("set-option -t wsx prefix None", stream)

    def test_navigator_true_builds_exactly_what_it_always_did(self):
        """The compatibility bar, stated as an equality: an explicit true and a layout that never
        heard of the field produce the same argv, byte for byte."""
        self.assertEqual(ws.build_commands(self._layout(True), fab_bin="/bin/fab",
                                           navigator_cmd="/bin/fab", local_node="laptop"),
                         ws.build_commands(self._layout(None), fab_bin="/bin/fab",
                                           navigator_cmd="/bin/fab", local_node="laptop"))
        first = [c for c in ws.build_commands(self._layout(None), fab_bin="/bin/fab")
                 if "new-session" in c][0]
        self.assertIn("/bin/fab", first[-1])
        self.assertIn("agents", first[-1])


class RowWidthTest(unittest.TestCase):
    """`row_widths` — what `even-horizontal` would have said, for the layout that cannot run it.

    Pure arithmetic over the layout's own `size` fields, so the widths a stacked workspace is put
    back to are testable without a tmux server, a window, or a hop to provoke the drift.
    """

    def _layout(self, navigator=False, slots=None):
        return ws.normalise_layout({"session": "wsx", "navigator": navigator, "slots": slots or [
            {"id": "board", "kind": "command", "command": ["/bin/board"],
             "stack": {"over": "pinned"}},
            {"id": "pinned", "kind": "session", "target": "conductor", "size": 50},
            {"id": "hop", "kind": "session", "target": "", "size": 50}]})

    def test_the_row_splits_the_window_by_its_declared_sizes(self):
        # 215 columns, less the one tmux spends on the border between the two row panes.
        self.assertEqual(ws.row_widths(self._layout(), 215), [("pinned", 107), ("hop", 107)])

    def test_the_widths_ADD_UP_TO_THE_WINDOW_whatever_the_rounding(self):
        """The last slot takes the remainder rather than its own rounding. Every pane rounding
        independently is how a column goes missing — or turns up twice."""
        for total in range(20, 400):
            widths = [cols for _sid, cols in ws.row_widths(self._layout(), total)]
            self.assertEqual(sum(widths) + 1, total)

    def test_a_stacked_slot_has_no_width_in_the_row(self):
        """It rides its target's column; a share of its own would be that column counted twice."""
        self.assertEqual([sid for sid, _cols in ws.row_widths(self._layout(), 215)],
                         ["pinned", "hop"])

    def test_the_navigators_columns_are_RESERVED_not_shared_out(self):
        """`navigator_width` decides that pane and `_size_navigator` applies it, so the row must
        divide what is left — otherwise the two fight over the same columns and the last one to
        run wins. 215, less two borders, less the navigator's 64."""
        self.assertEqual(ws.row_widths(self._layout(navigator=True), 215, 64),
                         [("pinned", 74), ("hop", 75)])

    def test_a_slot_with_no_size_takes_an_even_share_of_what_is_left(self):
        """LAYOUT.md: "percentage for the split, or 0 for even"."""
        layout = self._layout(slots=[
            {"id": "a", "kind": "command", "command": ["/bin/a"], "size": 50},
            {"id": "b", "kind": "command", "command": ["/bin/b"]},
            {"id": "c", "kind": "command", "command": ["/bin/c"]}])
        self.assertEqual(ws.row_widths(layout, 203), [("a", 100), ("b", 50), ("c", 51)])

    def test_an_unknown_or_impossible_width_asks_for_nothing(self):
        """Nothing to divide, so nothing is moved: the caller does no resize at all rather than
        one from a guess."""
        self.assertEqual(ws.row_widths(self._layout(), 0), [])
        self.assertEqual(ws.row_widths(self._layout(), "wide"), [])
        # The navigator's floor alone is wider than this window.
        self.assertEqual(ws.row_widths(self._layout(navigator=True), 60, 64), [])


class MouseTest(unittest.TestCase):
    """Why clicks were dead, and the minimum that fixes it.

    tmux's mouse support is not a mode — it is `mouse on` plus ordinary key bindings in the ROOT
    table, with buttons arriving as keys named `MouseDown1Pane`, `WheelUpPane` and so on.
    Pointing a session's `key-table` at a private table replaces the root lookup wholesale: the
    hop keys work and every default mouse binding stops existing. alice turned `mouse on` by hand
    and nothing happened, which looked like a broken tmux and was a table that had never been
    told what a click means.
    """

    def _layout(self, n=2):
        slots = [{"id": "s%d" % i, "kind": "session", "target": "t%d" % i} for i in range(n)]
        return ws.normalise_layout({"session": "wsx", "slots": slots})

    def _flat(self, commands):
        return [" ".join(c) for c in commands]

    def test_the_mouse_is_turned_on_for_THIS_session_and_not_globally(self):
        """`-g` would set the default for every session on the server.

        Fifteen live Claude conversations would silently change how selection and copy behave,
        and terminal-native drag-select becomes tmux's selection instead of the terminal's. Same
        shape of mistake as `bind-key -n` and a server-wide `pane-border-status`.
        """
        flat = self._flat(ws.build_commands(self._layout(), fab_bin="/bin/fab"))
        on = [f for f in flat if f.startswith("tmux set-option") and f.endswith(" mouse on")]
        self.assertEqual(on, ["tmux set-option -t wsx mouse on"])

    def test_the_mouse_survives_a_rebuild(self):
        # It is emitted by the build, so it is re-applied every time the workspace is built —
        # which is the whole point: the Conductor set it live once and a `--reset` lost it.
        for _ in range(2):
            flat = self._flat(ws.build_commands(self._layout(), fab_bin="/bin/fab"))
            self.assertTrue(any("mouse on" in f for f in flat))

    def test_every_mouse_key_is_bound_in_the_private_table(self):
        commands = ws.build_commands(self._layout(), fab_bin="/bin/fab")
        bound = {}
        for command in commands:
            if "bind-key" in command:
                self.assertNotIn("-n", command, "bind-key -n is server-global")
                self.assertIn(command[command.index("-T") + 1], ws.PRIVATE_TABLES)
                if command[3] == ws.KEY_TABLE:
                    bound[command[4]] = command[5:]
        for key, _cmd in ws.MOUSE_BINDINGS:
            self.assertIn(key, bound, "the mouse belongs in the table `key-table` points at")

    def test_a_two_command_binding_keeps_BOTH_commands(self):
        """Measured on tmux 3.6a, and it half-works silently.

        A bare `;` argument is a command separator at tmux's OWN argv level, so
        `bind-key … MouseDown1Pane select-pane -t = ; send-keys -M` binds `select-pane` alone and
        then EXECUTES `send-keys -M` on the spot — which fails with `no mouse target` and leaves a
        binding that looks right in `list-keys` until you notice the second half is gone. The
        escaped form is one literal argument and the whole command list lands in the binding.
        """
        commands = ws.build_commands(self._layout(), fab_bin="/bin/fab")
        click = [c for c in commands if "MouseDown1Pane" in c][0]
        self.assertEqual(click[5:], ["select-pane", "-t", "=", "\\;", "send-keys", "-M"])
        self.assertNotIn(";", click, "a bare ; separates tmux commands, it does not join them")

    def test_the_wheel_defers_to_whatever_asked_for_the_mouse(self):
        # An alt-screen agent pane wants the wheel itself; a shell pane wants tmux's history.
        # `-e` leaves copy mode again at the bottom, so nobody is stranded in a mode they did not
        # choose.
        commands = ws.build_commands(self._layout(), fab_bin="/bin/fab")
        wheel = [c for c in commands if "WheelUpPane" in c][0]
        self.assertIn("#{mouse_any_flag}", wheel)
        self.assertIn("send-keys -M", wheel)
        self.assertIn("copy-mode -e -t =", wheel)

    def test_a_drag_in_a_pane_can_select_and_copy(self):
        # `mouse on` hands every drag to tmux, so with no `MouseDrag1Pane` in the private table a
        # drag selected nothing and copy was impossible in eye alone (2026-12-03, Ghostty).
        commands = ws.build_commands(self._layout(), fab_bin="/bin/fab")
        binds = {c[4]: c[5:] for c in commands if c[1] == "bind-key" and c[3] == ws.KEY_TABLE}
        self.assertEqual(binds["MouseDrag1Pane"],
                         ["if-shell", "-F", ws.IN_MODE, "send-keys -M", "copy-mode -M"])
        # Not handed to an app that asked for the mouse: every agent pane asks.
        self.assertNotIn("mouse_any_flag", " ".join(binds["MouseDrag1Pane"]))
        for key in ("DoubleClick1Pane", "TripleClick1Pane"):
            self.assertIn("copy-pipe-and-cancel", binds[key][-1])
            self.assertNotIn(";", binds[key][:-2], "a bare ; separates tmux commands")

    def test_the_wheel_works_in_both_directions(self):
        # "Wheel-scroll works" is not half true: without the down binding the wheel only turns one
        # way in the panel alice spends his day in.
        commands = ws.build_commands(self._layout(), fab_bin="/bin/fab")
        self.assertTrue(any("WheelDownPane" in c for c in commands))

    def test_nothing_is_bound_into_copy_mode(self):
        """`copy-mode` is SERVER-GLOBAL, exactly like `root` and `prefix`.

        Binding there would change a key's meaning in every one of alice's sessions. It is also
        unnecessary: a pane in copy mode is dispatched through its MODE table by tmux itself,
        which already carries the mouse defaults.
        """
        for command in ws.build_commands(self._layout(), fab_bin="/bin/fab"):
            if "bind-key" in command:
                self.assertNotIn("copy-mode", command[command.index("-T") + 1])

    def test_no_mouse_bindings_without_a_fab_path(self):
        # Without `fab_bin` no key table is set, root's own defaults still apply, and re-binding
        # them here would be binding over something that already works.
        for command in ws.build_commands(self._layout(), fab_bin=""):
            self.assertNotIn("bind-key", command)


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
        self.dir = tempfile.mkdtemp(prefix="eye-")
        self.path = os.path.join(self.dir, "perch-layout.json")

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

    def test_the_navigator_flag_survives_the_round_trip(self):
        """eye REWRITES this file on every hop, pick and fill. A flag the write drops is a
        preference that lasts until the next keystroke and then resurrects the pane it turned
        off — which is indistinguishable from the flag never having worked."""
        layout = ws.normalise_layout({"session": "w", "navigator": False, "slots": [
            {"id": "pinned", "kind": "session", "target": "conductor"}]})
        self.assertTrue(ws.write_layout(layout, self.path))
        with open(self.path, "r", encoding="utf-8") as f:
            self.assertIn('"navigator": false', f.read())
        self.assertFalse(ws.read_layout(self.path)["navigator"])
        # And again, through a second write of what was read back.
        self.assertTrue(ws.write_layout(ws.read_layout(self.path), self.path))
        self.assertFalse(ws.read_layout(self.path)["navigator"])

    def test_a_file_without_the_flag_reads_and_writes_as_having_a_navigator(self):
        layout = ws.normalise_layout({"session": "w", "slots": [
            {"id": "pinned", "kind": "session", "target": "conductor"}]})
        self.assertTrue(ws.write_layout(layout, self.path))
        self.assertTrue(ws.read_layout(self.path)["navigator"])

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


class LegacyLayoutFilenameTest(unittest.TestCase):
    """An arrangement saved by a PRE-MIGRATION eye must still open the workspace it describes.

    The sibling of `test_cli.py::LegacyPerchNamespaceTest`, and the same migration: the project
    was called `perch`, so the layout on every machine that has ever run this is called
    `perch-layout.json`. Renaming the file in code and nothing else does not lose data, but it
    does something a user cannot tell apart from losing it — eye opens on the DEFAULT layout,
    every panel they arranged is gone, and the file holding the real one is sitting right there
    under a name nothing reads any more.

    So the file migrates on the same rule as the pane options: READ NEW, THEN LEGACY. The write
    side differs deliberately and the difference is asserted below — see `write_layout`.
    """

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="eye-")
        self._real_state_home = ws.state_home
        ws.state_home = lambda: self.dir
        self.current = os.path.join(self.dir, "mindseye-layout.json")
        self.legacy = os.path.join(self.dir, "perch-layout.json")

    def tearDown(self):
        ws.state_home = self._real_state_home
        shutil.rmtree(self.dir, ignore_errors=True)

    def _write(self, path, session):
        layout = ws.normalise_layout({"session": session, "slots": [
            {"id": "pinned", "kind": "session", "target": session}]})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(layout, f)

    def test_the_names(self):
        self.assertEqual(ws.LAYOUT_FILENAME, "mindseye-layout.json")
        self.assertEqual(ws.LEGACY_LAYOUT_FILENAME, "perch-layout.json")

    def test_layout_path_is_the_live_name(self):
        self.assertEqual(ws.layout_path(), self.current)

    def test_a_layout_saved_only_under_the_old_name_is_still_read(self):
        self._write(self.legacy, "from-the-old-name")
        self.assertEqual(ws.read_layout()["session"], "from-the-old-name")

    def test_the_new_name_wins_when_both_exist(self):
        self._write(self.legacy, "stale")
        self._write(self.current, "live")
        self.assertEqual(ws.read_layout()["session"], "live")

    def test_a_corrupt_current_file_does_NOT_silently_fall_back_to_the_legacy_one(self):
        """The fallback is for a file that is ABSENT, not one that is broken.

        CONTRACT §4.1 says a malformed layout costs the arrangement, and it is honest about
        that: eye opens on the default and the operator can see something is wrong. Reaching
        past a corrupt current file to a legacy one would instead restore an arrangement from
        an unknown point in the past and say nothing, which is the worse of the two — the
        operator's next write then overwrites the file they were trying to recover.
        """
        with open(self.current, "w", encoding="utf-8") as f:
            f.write("{not json at all")
        self._write(self.legacy, "not-this-one")
        self.assertEqual(ws.read_layout()["session"], ws.DEFAULT_SESSION)

    def test_writing_uses_the_live_name_and_leaves_the_legacy_file_alone(self):
        """WRITE ONE NAME, unlike the pane options, which write both.

        The pane options dual-write because they are the only record of a LIVE borrow and an
        older build losing them strands a real session — CONTRACT §2. A layout is config: the
        worst a downgrade can do here is open on the arrangement that was saved before the
        migration, which costs a re-arrange and nothing else. Dual-writing would buy that back
        at the price of the installer's whole complaint — a dead name written fresh, for ever,
        onto machines that never had one.
        """
        self._write(self.legacy, "pre-migration")
        self.assertTrue(ws.write_layout(ws.normalise_layout({"session": "arranged-today"})))
        self.assertTrue(os.path.exists(self.current))
        with open(self.legacy, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f)["session"], "pre-migration")

    def test_an_explicit_path_still_beats_both(self):
        explicit = os.path.join(self.dir, "somewhere-else.json")
        self._write(self.legacy, "legacy")
        self._write(explicit, "explicit")
        self.assertEqual(ws.read_layout(explicit)["session"], "explicit")


class DrivingTmuxTest(unittest.TestCase):
    """The inversion: fab drives tmux rather than wrapping it.

    alice's own probe notes (cc-cockpit, 2026-08-06) list the three fragilities of the wrapping
    shape — the outer client eating the prefix, two clients clamping sizing, and telling panes
    apart by `pane_current_command`, "which is how it broke twice". Driving tmux removes all
    three at the root; these pin the mechanisms that do it.
    """

    def test_a_single_pane_session_is_never_borrowed(self):
        """Measured: `join-pane` on a one-window one-pane session DESTROYED it outright, name and
        all, and no `break-pane` brings a name back. Losing the name loses the row in `fab agents`
        and every other way of finding that conversation again."""
        self.assertTrue(ws.join_would_destroy(1, 1))
        self.assertEqual(ws.local_attach_argv({"target": "scroller"}),
                         ["tmux", "attach", "-t", "=scroller"])
        self.assertEqual(ws.local_attach_argv({"target": "s", "socket": "x"}),
                         ["tmux", "-L", "x", "attach", "-t", "=s"])
        self.assertIsNone(ws.local_attach_argv({"target": ""}))
        cmd = {"kind": ws.SLOT_COMMAND, "command": ["stem-board-tui"], "node": "falcon"}
        self.assertEqual(ws.slot_command(cmd, "host-b", host="h"),
                         ["ssh"] + ws.SSH_KEEPALIVE + ["-t", "h", "stem-board-tui"])
        self.assertIsNone(ws.slot_command(cmd, "host-b", host=""))
        self.assertEqual(ws.slot_command(cmd, "falcon"), ["stem-board-tui"])
        self.assertEqual(ws.slot_command(dict(cmd, node=""), "host-b"), ["stem-board-tui"])
        self.assertFalse(ws.join_would_destroy(2, 1))   # alice's shape: agent + server windows
        self.assertFalse(ws.join_would_destroy(1, 2))

    def test_provenance_is_written_before_the_move(self):
        # Pane options travel with the pane; afterwards there is no reliable way to say where it
        # came from — and the alternative, matching `pane_current_command`, is the mechanism their
        # notes record breaking twice.
        commands = ws.join_commands("%1", "%2", "orchard", "agent", "1")
        self.assertEqual(commands[-1][1], "join-pane")
        for command in commands[:-1]:
            self.assertEqual(command[1], "set-option")
            self.assertIn("-p", command)
        self.assertIn(ws.HOME_SESSION_OPT, [c[5] for c in commands[:-1]])

    def test_release_restores_name_and_index(self):
        # Verified live: `1:agent 2:server` before borrowing and identical after releasing.
        command = ws.release_command("%1", "orchard", "agent", "1")
        self.assertEqual(command[:4], ["tmux", "break-pane", "-d", "-s"])
        self.assertIn("-n", command)
        self.assertIn("agent", command)
        self.assertIn("orchard:1", command)

    def test_release_detaches_rather_than_following_the_pane(self):
        # `-d`, so returning a pane does not drag the operator out of the workspace with it.
        self.assertIn("-d", ws.release_command("%1", "s", "w", "1"))

    def test_release_needs_a_home(self):
        self.assertIsNone(ws.release_command("%1", "", "w", "1"))
        self.assertIsNone(ws.release_command("", "s", "w", "1"))

    def test_switch_client_always_names_its_own_tty(self):
        # tmux otherwise picks the server's most recently active client — somebody else's
        # terminal. Measured, and it moved alice's.
        argv = ws.switch_command("orchard", "/dev/ttys004")
        self.assertEqual(argv[:4], ["tmux", "switch-client", "-c", "/dev/ttys004"])
        self.assertIn("=orchard", argv)

    def test_switch_needs_a_session(self):
        self.assertIsNone(ws.switch_command(""))

    def test_a_command_can_be_spawned_BESIDE_a_borrowed_pane(self):
        """`respawn-pane -k` is a conversation-killer on a borrowed pane.

        `-k` kills what the pane is running, and what a borrowed pane is running IS the agent
        (CONTRACT §2.1) — so `eye slot hop --cmd vim` while hop held a live Claude would have
        destroyed it. The command goes in a pane beside it and the borrowed one is released home.
        """
        command = ws.spawn_beside_command("%42", ["/bin/vim", "/n.md"])
        self.assertEqual(command[:5], ["tmux", "split-window", "-h", "-t", "%42"])
        self.assertIn("/bin/vim", command[5])
        self.assertIsNone(ws.spawn_beside_command("", ["true"]))


class PrefixPathTest(unittest.TestCase):
    """`C-a j` inside the workspace, without a byte written to the global prefix table.

    THE MEASUREMENT, on tmux 3.6a with a real pty on an isolated socket: a session's `prefix`
    OPTION preempts its `key-table`. tmux asks "is this key the prefix?" before it looks the key
    up at all and, on a match, forces the client into the SERVER-GLOBAL `prefix` table. So while
    the option says `C-a`, a `bind-key -T eye C-a …` never fires — which is what the previous
    version of this binding was, harmlessly, because it bound the key to the same thing tmux was
    already doing.

    It stops being harmless when eye needs the key AFTER the prefix to mean something of its
    own. alice's global table binds `j` to a `ccs` popup that ends in `switch-client`, which yanks
    his whole client out of the workspace; eye may not rebind it (CONTRACT §3.1) and he still
    wants it everywhere else. Neutralising the option ON THIS SESSION lets eye's own table
    catch the key, and a catch-all hands everything eye does not claim back to the global table.
    """

    def _layout(self, n=2):
        slots = [{"id": "s%d" % i, "kind": "session", "target": "t%d" % i} for i in range(n)]
        return ws.normalise_layout({"session": "wsx", "slots": slots})

    def _commands(self, **kwargs):
        kwargs.setdefault("fab_bin", "/bin/eye")
        kwargs.setdefault("operator_prefix", "C-a")
        kwargs.setdefault("local_node", "laptop")
        return ws.build_commands(self._layout(), **kwargs)

    def _binds(self, table):
        return {c[4]: c[5:] for c in self._commands()
                if c[1] == "bind-key" and c[3] == table}

    def test_the_prefix_option_is_neutralised_on_THIS_session_only(self):
        """Never `-g`. It is a session option, so a global set would take the prefix away from
        every session on the machine — the same shape of mistake as `bind-key -n`."""
        neutral = [c for c in self._commands()
                   if c[1] == "set-option" and c[-2] in ("prefix", "prefix2")]
        self.assertEqual([c[-1] for c in neutral], ["None", "None"])
        for command in neutral:
            self.assertEqual(command[2:4], ["-t", "wsx"])
            self.assertNotIn("-g", command)

    def test_the_operators_own_key_leads_to_eyes_own_prefix_table(self):
        # The key does not move. Which table catches it does.
        self.assertEqual(self._binds(ws.KEY_TABLE)["C-a"],
                         ["switch-client", "-T", ws.PREFIX_TABLE])

    def test_j_opens_the_picker_in_a_popup_and_repoints_rather_than_switching(self):
        """The defect in one assertion: the old binding ended in `switch-client`, which moves the
        whole client. `eye pick` moves a PANEL."""
        binding = self._binds(ws.PREFIX_TABLE)[ws.PICK_KEY]
        self.assertEqual(binding[:2], ["display-popup", "-E"])
        self.assertIn("pick hop", binding[-1])
        self.assertIn("/bin/eye", binding[-1])
        self.assertNotIn("switch-client", binding)

    def test_every_other_key_is_handed_back_to_the_global_prefix_table(self):
        """tmux does NOT fall through from a private table to `prefix` on its own — an unmatched
        key falls back to the session's DEFAULT table and then to the pane, which would silently
        have eaten `C-a c`, `C-a d` and every other binding alice has.

        `Any` matches whatever is not otherwise bound; `send-keys -K` sends it to the CLIENT, so
        it is looked up in the client's key table rather than typed into the pane, and with no key
        argument tmux uses the key that triggered the binding. Measured: `C-a c` still makes a
        window, `C-a Left` still moves a pane and still repeats.
        """
        binding = self._binds(ws.PREFIX_TABLE)["Any"]
        self.assertEqual(binding, ["switch-client", "-T", "prefix", ws.SEP, "send-keys", "-K"])

    def test_the_catch_all_uses_the_escaped_separator(self):
        """A bare `;` is a command separator at tmux's OWN argv level: the binding would be
        `switch-client` alone and `send-keys -K` would run once, immediately, at build time. It
        looks right in `list-keys` until you notice the second half is gone — the same trap
        `MOUSE_BINDINGS` documents."""
        binding = self._binds(ws.PREFIX_TABLE)["Any"]
        self.assertIn("\\;", binding)
        self.assertNotIn(";", binding)

    def test_a_remote_workspace_puts_its_DERIVED_prefix_on_the_same_path(self):
        # A remote slot nests another host's tmux, so the workspace takes a different key — and
        # that key is the one bound into eye's table. The mechanism does not fork.
        layout = ws.normalise_layout({"session": "wsx", "prefix": "C-b", "slots": [
            {"id": "r", "kind": "session", "target": "t", "node": "host-e"}]})
        binds = {c[4]: c[5:] for c in ws.build_commands(layout, fab_bin="/bin/eye",
                                                        operator_prefix="C-a",
                                                        local_node="laptop")
                 if c[1] == "bind-key" and c[3] == ws.KEY_TABLE}
        self.assertEqual(binds["C-b"], ["switch-client", "-T", ws.PREFIX_TABLE])
        self.assertNotIn("C-a", binds)

    def test_no_prefix_path_at_all_without_an_eye_path(self):
        # A hotkey that silently does nothing is worse than no hotkey, and without the binary's
        # absolute path the popup could not be opened anyway.
        for command in ws.build_commands(self._layout(), fab_bin=""):
            self.assertNotIn("bind-key", command)


class PsmuxKeyPathTest(unittest.TestCase):
    """What eye binds on psmux: NOTHING, and the measurement that forced that answer.

    psmux is the Windows tmux, and it accepts every key mechanism eye is built from while
    implementing none of them. `rc 0`, no diagnostic, every time. From psmux 3.3.8's own
    `list-keys`/`show-options` on host-b, 2026-09-25:

      * `set-option prefix None` is IGNORED — `show-options` still reports `C-b` after.
      * `bind-key -T <table> Any …` is DROPPED — absent from `list-keys`.
      * a two-command binding is TRUNCATED to its first command.
      * `bind-key -n` is DROPPED — psmux's `root` table stays empty.

    And then the one that settles it, measured with a REAL KEYSTROKE rather than from
    `list-keys` — a psmux client attached inside another psmux pane so its stdin is a genuine
    pty, a session with `key-table eye`, and a plain `q` (no modifier to lose) bound in table
    `eye`:

      * the binding did not fire. The `q` went through to the pane as text. psmux stores
        `key-table`, reports it back correctly, and never consults it for a key lookup.

    So there is no table eye is ALLOWED to write that psmux will DISPATCH. Its `prefix` table
    does dispatch — verified the same way, a plain-letter prefix then a bound key fired
    `run-shell` — and that table is server-global, which CONTRACT §3.1 forbids. `root` cannot be
    written there at all.

    eye therefore emits no bindings and no `key-table` on such a shell. The alternative it
    replaced was five chords that registered, read back perfectly, and did nothing — which the
    operator cannot distinguish from their own mistake, and which is how it survived the cutover
    unnoticed. A Windows workspace gets its chords from the operator's own `~/.tmux.conf`, which
    psmux reads; `docs/KEYS.md` carries the config.
    """

    def _layout(self):
        return ws.normalise_layout({"session": "wsx", "prefix": "C-b", "slots": [
            {"id": "r", "kind": "session", "target": "t", "node": "host-e"}]})

    def _commands(self, shell="powershell"):
        return ws.build_commands(self._layout(), fab_bin=r"C:\bin\eye.cmd",
                                 operator_prefix="C-a", local_node="laptop", shell=shell)

    def test_no_key_is_bound_at_all(self):
        """The regression in one assertion. A binding here is a key that cannot fire."""
        bound = [c for c in self._commands() if c[1] == "bind-key"]
        self.assertEqual([], bound, "psmux cannot dispatch these, so they must not be emitted")

    def test_the_key_table_option_is_not_set_either(self):
        """Setting it is inert, and an inert option read back by a later test or a human is a
        false signal that the mechanism is live."""
        for command in self._commands():
            if command[1] == "set-option":
                self.assertNotIn("key-table", command, command)

    def test_the_prefix_options_are_not_touched(self):
        for command in self._commands():
            if command[1] == "set-option":
                self.assertNotIn(command[-2], ("prefix", "prefix2"), command)

    def test_the_workspace_is_still_composed(self):
        """Dropping the keys must not drop the panes. This is what psmux DOES honour, and it is
        the part the operator actually sits in front of."""
        verbs = [c[1] for c in self._commands()]
        self.assertIn("new-session", verbs)
        options = {c[-2]: c[-1] for c in self._commands() if c[1] == "set-option"}
        self.assertEqual("on", options.get("mouse"),
                         "psmux's own mouse handling is option-driven and still wanted")
        self.assertEqual("top", options.get("pane-border-status"))

    def test_posix_is_untouched_and_keeps_the_whole_path(self):
        """Both directions. tmux dispatches all of it, and nothing here may take it away."""
        binds = {c[4]: c[5:] for c in self._commands(shell="posix")
                 if c[1] == "bind-key" and c[3] == ws.KEY_TABLE}
        self.assertIn(ws.HOP_NEXT_KEY, binds)
        self.assertIn(ws.HOP_PREV_KEY, binds)
        self.assertEqual(binds["C-b"], ["switch-client", "-T", ws.PREFIX_TABLE])
        prefix_table = {c[4]: c[5:] for c in self._commands(shell="posix")
                        if c[1] == "bind-key" and c[3] == ws.PREFIX_TABLE}
        self.assertIn(ws.PICK_KEY, prefix_table)
        self.assertEqual(prefix_table["Any"],
                         ["switch-client", "-T", "prefix", ws.SEP, "send-keys", "-K"])
        neutral = [c for c in self._commands(shell="posix")
                   if c[1] == "set-option" and c[-2] in ("prefix", "prefix2")]
        self.assertEqual([c[-1] for c in neutral], ["None", "None"])

    def test_a_server_global_table_is_still_never_written_on_either(self):
        """The rule that does not bend for a substrate (CONTRACT §3.1). On psmux it holds
        trivially, because nothing is written; on posix it holds because the tables are private.
        Asserted on both so the trivial case cannot mask a future regression in the other."""
        for shell in ("posix", "powershell"):
            for command in self._commands(shell):
                if command[1] == "bind-key":
                    self.assertIn("-T", command)
                    self.assertIn(command[command.index("-T") + 1], ws.PRIVATE_TABLES, command)
                    self.assertNotIn("-n", command)


class PickListTest(unittest.TestCase):
    """What `eye pick` shows — merged, deduped, marked, and decided with no curses in sight.

    Two sources, neither a superset of the other: the local tmux server knows the sessions alice
    started by hand, and `fab sessions --json` knows the fabric's — including other nodes', which
    appear nowhere on this machine. The merge is where the marks come from.
    """

    FAB = {
        "resource": "sessions",
        "columns": ["PIN", "NAME", "RUNNER", "PROJECT", "KIND", "STATE", "AGE"],
        "rows": [
            {"id": "host-e/pilot-probe", "status": "ok",
             "cells": {"NAME": "pilot-probe", "RUNNER": "host-e", "PROJECT": "-",
                       "STATE": "started"}},
            {"id": "laptop/orchard", "status": "ok",
             "cells": {"NAME": "orchard", "RUNNER": "laptop", "PROJECT": "orchard",
                       "STATE": "started"}},
        ],
    }

    LOCAL = [
        {"name": "orchard", "node": "laptop", "agent": "claude", "project": "orchard"},
        {"name": "conductor", "node": "laptop", "agent": "shell", "project": ""},
        {"name": "eye", "node": "laptop", "agent": "shell", "project": ""},
    ]

    def _merged(self, **kwargs):
        kwargs.setdefault("workspace_session", "eye")
        kwargs.setdefault("local_node", "laptop")
        return ws.merge_sessions(self.LOCAL, ws.fabric_rows(self.FAB), **kwargs)

    def _by_name(self, rows):
        return {r["name"]: r for r in rows}

    def test_the_two_sources_become_one_row_per_session(self):
        rows = self._merged()
        self.assertEqual(sorted(r["name"] for r in rows),
                         ["conductor", "orchard", "pilot-probe"])

    def test_the_workspace_is_never_offered(self):
        """Borrowing a pane out of the session eye is composing would move a panel into itself
        — at worst the pane running the picker is the one being moved while it asks the
        question."""
        self.assertNotIn("eye", [r["name"] for r in self._merged()])

    def test_a_remote_session_is_marked_by_its_runner(self):
        # It cannot be moved into a window on this machine, so choosing it means `ssh -t`. The
        # picker says which before the operator commits to it.
        row = self._by_name(self._merged())["pilot-probe"]
        self.assertTrue(row["remote"])
        self.assertEqual(row["node"], "host-e")
        self.assertIn("host-e (remote)", ws.pick_line(row))

    def test_a_session_on_this_node_is_not_remote_however_it_was_found(self):
        self.assertFalse(self._by_name(self._merged())["orchard"]["remote"])

    def test_local_facts_win_on_a_collision_and_the_fabric_fills_the_gaps(self):
        """The observer walked the process tree and knows the pane runs `claude`; `fab` knows the
        bus record. Where both describe one session the local answer is the more specific one."""
        row = self._by_name(self._merged())["orchard"]
        self.assertEqual(row["agent"], "claude")        # only tmux knew this
        self.assertEqual(row["state"], "started")       # only the fabric knew this
        self.assertEqual(row["source"], "both")

    def test_a_borrowed_session_is_listed_and_says_where_it_is(self):
        """Hiding it would be the tidier list and the wrong one: "where is orchard?" is the
        question the picker is open to answer."""
        row = self._by_name(self._merged(borrowed={"orchard": "pinned"}))["orchard"]
        self.assertEqual(row["slot"], "pinned")
        self.assertIn("· in pinned", ws.pick_line(row))

    def test_locals_and_agents_come_first(self):
        # The picker opens on the first row and the row alice wants is almost always a local
        # conversation.
        self.assertEqual([r["name"] for r in self._merged()],
                         ["orchard", "conductor", "pilot-probe"])

    def test_a_missing_fab_costs_the_remote_rows_and_nothing_else(self):
        """The house rule: a broken enrichment never breaks the base. `fab` absent, erroring, or
        printing something unrecognisable all arrive here as no fabric rows."""
        for junk in ([], None):
            names = [r["name"] for r in ws.merge_sessions(self.LOCAL, junk,
                                                          workspace_session="eye",
                                                          local_node="laptop")]
            self.assertEqual(names, ["orchard", "conductor"])

    def test_fabric_rows_is_total_on_whatever_fab_prints(self):
        for junk in (None, [], "sessions", 7, {}, {"rows": "no"}, {"rows": [None, 7, {}]},
                     {"rows": [{"cells": "no"}]}):
            self.assertEqual(ws.fabric_rows(junk), [])

    def test_a_row_falls_back_to_the_id_when_the_columns_move(self):
        # `id` is `<runner>/<name>` and is structural; the columns are presentation and `fab` is
        # allowed to change them without eye losing the fleet.
        rows = ws.fabric_rows({"rows": [{"id": "host-e/probe", "cells": {}}]})
        self.assertEqual(rows[0]["name"], "probe")
        self.assertEqual(rows[0]["node"], "host-e")

    def test_fabs_empty_cell_dash_does_not_beat_a_real_value(self):
        # `fab` prints `-` for an empty column because a blank cell in an aligned table reads as
        # a bug. Carried into the merge it would mean "no project" outranking a project name.
        rows = ws.fabric_rows({"rows": [{"id": "x/y", "cells": {"NAME": "y", "PROJECT": "-"}}]})
        self.assertEqual(rows[0]["project"], "")

    def test_the_pick_line_shows_the_state_and_dash_only_when_nothing_knows_it(self):
        self.assertIn("started", ws.pick_line({"name": "a", "agent": "claude", "state": "started"}))
        cols = ws.pick_line({"name": "a", "agent": "claude", "state": "running"}).split()
        self.assertEqual(["a", "claude", "running"], cols[:3])
        cols = ws.pick_line({"name": "a", "agent": "claude"}).split()
        self.assertEqual(["a", "claude", "-"], cols[:3])

    def test_a_remote_session_with_no_known_state_shows_remote_not_nothing(self):
        remote = {"name": "a", "agent": "", "node": "far", "remote": True, "state": ""}
        self.assertEqual(["a", "-", "remote"], ws.pick_line(remote).split()[:3])
        local = {"name": "a", "agent": "claude", "node": "here", "remote": False, "state": ""}
        self.assertEqual(["a", "claude", "-"], ws.pick_line(local).split()[:3])
        known = dict(remote, state="started")
        self.assertEqual("started", ws.pick_line(known).split()[2], "a known state still wins")
        merged = ws.merge_sessions([], [{"name": "b", "node": "far", "state": ""}], local_node="here")
        self.assertEqual("remote", ws.pick_line(merged[0]).split()[2])

    def test_the_indexs_state_beats_the_local_observers(self):
        """`stem-sessions` (the bus-folded index, no daemon) says `started`; the observer's
        `running` only says a client is or is not attached. The index's word is the one shown;
        a session the index does not know keeps the observer's."""
        local = [{"name": "demo", "node": "laptop", "agent": "claude", "state": "running"},
                 {"name": "solo", "node": "laptop", "agent": "claude", "state": "attached"}]
        fabric = [{"name": "demo", "node": "laptop", "state": "started", "live": "confirmed"}]
        rows = dict((r["name"], r) for r in ws.merge_sessions(local, fabric, local_node="laptop"))
        self.assertEqual("started", rows["demo"]["state"])
        self.assertEqual("attached", rows["solo"]["state"])
        self.assertIn("started", ws.pick_line(rows["demo"]))

    def test_one_line_per_row_and_it_does_not_wrap_a_reasonable_terminal(self):
        for row in self._merged(borrowed={"orchard": "pinned"}):
            line = ws.pick_line(row)
            self.assertNotIn("\n", line)
            self.assertLessEqual(len(line), 80)

    def test_picking_a_remote_row_lands_on_the_documented_ssh_path(self):
        """A pane on another machine cannot be MOVED into a window on this one, so the picker's
        remote rows take the other half of the design: `node` is what forks it, and a node that
        is not this one makes `slot_command` produce `ssh -t <host> tmux attach` (docs/LAYOUT.md).
        `-t =<name>` is exact-match — without the `=`, `chess` attaches to `orchard`, which is
        unnerving when the destination is a live conversation."""
        row = self._by_name(self._merged())["pilot-probe"]
        slot = {"kind": ws.SLOT_SESSION, "target": row["name"], "node": row["node"],
                "socket": row["socket"]}
        self.assertFalse(ws.is_local_session_slot(slot, "laptop"))
        self.assertEqual(ws.slot_command(slot, local_node="laptop", host="10.0.0.9"),
                         ["ssh"] + ws.SSH_KEEPALIVE + ["-t", "10.0.0.9", ws.REMOTE_TMUX_PATH + " tmux attach -t '=pilot-probe'"])

    def test_picking_a_local_row_stays_on_the_join_pane_path(self):
        row = self._by_name(self._merged())["orchard"]
        slot = {"kind": ws.SLOT_SESSION, "target": row["name"], "node": row["node"]}
        self.assertTrue(ws.is_local_session_slot(slot, "laptop"))
        self.assertIsNone(ws.slot_command(slot, local_node="laptop"))

    def test_a_long_name_is_clipped_rather_than_shoving_the_columns_along(self):
        line = ws.pick_line({"name": "a-session-with-a-very-long-name-indeed", "node": "laptop"})
        self.assertLessEqual(len(line), 80)
        self.assertIn("laptop", line)

    def _fleet(self, *rows):
        return ws.fabric_rows({"rows": [
            {"id": "%s/%s" % (node, name),
             "cells": {"NAME": name, "RUNNER": node, "STATE": state}}
            for node, name, state in rows]})

    def test_the_same_name_on_two_nodes_is_two_rows(self):
        """Every machine in the fleet runs a `conductor`. Deduped by name alone, fabric's folded
        into the laptop's local one and could not be picked (measured 2026-10-01)."""
        rows = ws.merge_sessions(self.LOCAL, self._fleet(("falcon", "conductor", "detached"),
                                                         ("host-b", "conductor", "started")),
                                 workspace_session="eye", local_node="laptop")
        where = sorted((r["name"], r["node"], r["remote"]) for r in rows
                       if r["name"] == "conductor")
        self.assertEqual(where, [("conductor", "falcon", True), ("conductor", "host-b", True),
                                 ("conductor", "laptop", False)])

    def test_a_fabric_row_with_nothing_to_attach_to_is_not_offered(self):
        rows = ws.merge_sessions([], self._fleet(("falcon", "gone", "ended"),
                                                 ("falcon", "no", "refused"),
                                                 ("unplaced", "nowhere", "unassigned"),
                                                 ("falcon", "live", "started")),
                                 local_node="laptop")
        self.assertEqual([r["name"] for r in rows], ["live"])

    def test_tmux_listing_a_session_beats_a_dead_bus_record(self):
        # The bus can say `ended` about a name that has since been started again by hand.
        rows = ws.merge_sessions(self.LOCAL, self._fleet(("laptop", "conductor", "ended")),
                                 workspace_session="eye", local_node="laptop")
        self.assertIn("conductor", [r["name"] for r in rows])

    def test_a_remote_session_may_share_the_workspaces_name(self):
        rows = ws.merge_sessions([], self._fleet(("falcon", "eye", "started")),
                                 workspace_session="eye", local_node="laptop")
        self.assertEqual([(r["name"], r["node"]) for r in rows], [("eye", "falcon")])

    def test_a_remote_jump_session_is_named_for_tmux_to_find_again(self):
        self.assertEqual(ws.jump_session_name("conductor", "falcon"), "conductor@falcon")
        self.assertEqual(ws.jump_session_name("v1.2:x", "host.lan"), "v1_2_x@host_lan")


class LiveAgentTest(unittest.TestCase):
    """`is_live_agent`: what `eye pick` lists by default (criterion B1)."""

    def _merged(self, local, index):
        rows = ws.merge_sessions(local, index, workspace_session="eye", local_node="laptop")
        return {r["name"]: r for r in rows}

    def test_live_and_agent_both_have_to_hold(self):
        rows = self._merged(
            [{"name": "chess", "node": "laptop", "agent": "claude"},
             {"name": "notes", "node": "laptop", "agent": "shell"},
             {"name": "win", "node": "laptop", "agent": ""}],
            [{"name": "notes", "node": "laptop", "live": "confirmed"},
             {"name": "operator-b", "node": "falcon", "live": "confirmed", "index_source": "bus"},
             {"name": "pilot", "node": "falcon", "live": "believed", "index_source": "bus"},
             {"name": "chat", "node": "falcon", "live": "believed", "index_source": "activity"},
             {"name": "gone", "node": "falcon", "live": "unconfirmed-gone"}])
        shown = sorted(n for n, r in rows.items() if ws.is_live_agent(r))
        # chess: tmux lists it and the observer saw claude. operator-b: the index confirmed it and
        # nobody could classify it. notes: confirmed, but the observer saw a shell. win: nobody
        # could classify it and only tmux vouched — that takes the index (a Windows row).
        self.assertEqual(shown, ["chess", "operator-b"])
        self.assertEqual(rows["notes"]["live"], "confirmed", "the index's live is carried")
        self.assertEqual(rows["operator-b"]["index_source"], "bus")

    def test_a_remote_agent_needs_the_index_not_a_local_listing(self):
        # observed.json rows for other nodes arrive through the local observer, but this
        # machine's tmux never listed them.
        row = ws.merge_sessions([{"name": "pilot", "node": "falcon", "agent": "claude"}], [],
                                local_node="laptop")[0]
        self.assertFalse(ws.is_live_agent(row))
        row["live"] = "confirmed"
        self.assertTrue(ws.is_live_agent(row))


class FleetFieldTest(unittest.TestCase):
    """`fleet` names the host whose `fab` sees the whole fleet — a runner's own cannot."""

    def test_it_survives_the_round_trip(self):
        self.assertEqual(ws.normalise_layout({"fleet": " falcon "})["fleet"], "falcon")

    def test_a_layout_that_never_set_it_does_not_grow_it(self):
        self.assertNotIn("fleet", ws.normalise_layout({}))
        self.assertNotIn("fleet", ws.normalise_layout({"fleet": ""}))


class LiveApplyTest(unittest.TestCase):
    """`eye hop` must move the PANE, not just the config.

    THE MEASURED DEFECT: `eye hop --set orchard` printed success, `eye slots` showed the new
    target, and the pane in front of alice carried on running the old thing. The cause was an
    ordering that reads better than it works — the pane was RELEASED first and then joined into.
    `break-pane` REMOVES the pane, so every command after it targeted a pane id that no longer
    existed: the join, the kill, the respawn, all silently doing nothing to a live workspace that
    was now one panel short.

    So the new occupant arrives BEFORE the old one leaves, always. These assert the argv sequence
    that comes out — the same seam the rest of this file uses, one layer up: `cli`'s tmux calls
    are recorded instead of run, so a repoint can be verified without a tmux server, a fabric, or
    a conversation to risk.
    """

    class _Observer(object):
        @staticmethod
        def local_node_name():
            return "laptop"

        @staticmethod
        def observe():
            return []

    def setUp(self):
        from mindseye import cli
        _quiet(self)
        self.cli = cli
        self.calls = []
        self.panes = ["%0", "%1", "%2"]     # navigator, pinned, hop
        self.homes = {}                     # pane id -> provenance, i.e. "this one is borrowed"
        self.lends = {}                     # session -> what `_session_pane` finds in it
        self.stamped = {}                   # slot id -> pane id, from `@perch-slot-id`
        self._swap("_pane_slots", lambda session: dict(self.stamped))
        self._swap("_tmux_out", lambda argv: [])
        self._swap("_run", self._record)
        self._swap("_session_exists", lambda session: True)
        self._swap("pane_ids", lambda session: list(self.panes))
        self._swap("_pane_home", lambda pane: self.homes.get(pane))
        self._swap("_pane_exists", lambda pane: False)
        self._swap("_session_pane",
                   lambda target, prefer="": self.lends.get(target, ("", "", "", 0, 0)))
        self._swap("_agent_window", lambda target: "agent")
        # Kept before it is stubbed out, for the one test that wants the real thing back.
        self.real_size_navigator = cli._size_navigator
        self._swap("_size_navigator", lambda session, layout=None: None)
        self._swap("title_panes", lambda layout, session: None)
        self._swap("_which", lambda name: "/bin/" + name)
        self._swap("observe_mod", self._Observer)

    def _swap(self, name, value):
        old = getattr(self.cli, name)
        setattr(self.cli, name, value)
        self.addCleanup(setattr, self.cli, name, old)

    def _record(self, argv):
        self.calls.append(list(argv))
        return 0

    def _flat(self):
        return [" ".join(c) for c in self.calls]

    def _at(self, needle):
        for index, line in enumerate(self._flat()):
            if needle in line:
                return index
        return -1

    def _layout(self, hop_kind="session", command=None, stack=False):
        hop = {"id": "hop", "kind": hop_kind, "target": "orchard", "node": "laptop",
               "command": command or []}
        if hop_kind == ws.SLOT_COMMAND:
            hop["target"] = ""
        slots = [{"id": "pinned", "kind": "session", "target": "conductor", "node": "laptop"},
                 hop]
        if stack:
            slots.append({"id": "board", "kind": "command", "command": ["/bin/board"],
                          "stack": {"over": "pinned"}})
            self.panes = ["%0", "%9", "%1", "%2"]   # navigator, board, pinned, hop
        return ws.normalise_layout({"session": "wsx", "slots": slots})

    # ----- a session slot -------------------------------------------------

    def test_the_new_conversation_is_joined_BEFORE_the_old_one_is_released(self):
        """The whole fix. Released first, the destination pane is gone and the join has nowhere
        to land — which is a workspace one panel short and a config file that says otherwise."""
        layout = self._layout(stack=False)
        self.homes["%2"] = ("getvect", "agent", "1")
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertGreater(self._at("break-pane"), self._at("join-pane"))
        self.assertGreater(self._at("join-pane"), 0)

    def test_the_join_and_the_release_both_address_pane_IDS(self):
        """CONTRACT §3.2. `pane-base-index 1` is real configuration and `wsx.2` addresses
        nothing; a pane id is stable for the pane's life."""
        layout = self._layout()
        self.homes["%2"] = ("getvect", "agent", "1")
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        join = [c for c in self.calls if c[1] == "join-pane"][0]
        self.assertEqual(join, ["tmux", "join-pane", "-h", "-s", "%77", "-t", "%2"])
        release = [c for c in self.calls if c[1] == "break-pane"][0]
        self.assertEqual(release[:5], ["tmux", "break-pane", "-d", "-s", "%2"])
        self.assertIn("getvect:1", release)

    def test_a_borrowed_pane_is_NEVER_killed(self):
        """A borrowed pane IS the conversation (CONTRACT §2.1). `kill-pane` on it kills the
        agent, which is a destroyed conversation rather than a lost layout."""
        layout = self._layout()
        self.homes["%2"] = ("getvect", "agent", "1")
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertFalse([c for c in self.calls if c[1] == "kill-pane"])

    def test_a_placeholder_pane_IS_killed_rather_than_broken_away(self):
        # It carries no provenance, so it is eye's own and there is nowhere to send it. Breaking
        # it away would litter the server with junk windows.
        layout = self._layout()
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertGreater(self._at("kill-pane"), self._at("join-pane"))
        self.assertFalse([c for c in self.calls if c[1] == "break-pane"])

    def test_provenance_is_written_before_the_pane_moves(self):
        layout = self._layout()
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertLess(self._at(ws.HOME_SESSION_OPT), self._at("join-pane"))

    def test_a_target_that_is_not_running_leaves_the_pane_UNTOUCHED(self):
        """Never a blank pane. The refusal has somewhere to stand precisely because nothing has
        been released yet."""
        layout = self._layout()
        self.homes["%2"] = ("getvect", "agent", "1")
        self.cli._repoint(layout, "hop")
        self.assertEqual(self.calls, [])

    def test_a_single_pane_session_is_ATTACHED_never_moved(self):
        """One window, one pane: moving it out destroys the session outright, name and all
        (CONTRACT §2.3). It used to be refused, silently, after the layout was already saved.
        That was host-b's "it still keeps a-session open" (2026-09-30), where every local psmux
        session has one pane. Now the panel attaches to it and nothing touches the session."""
        layout = self._layout()
        self.lends["orchard"] = ("%77", "agent", "1", 1, 1)
        self.cli._repoint(layout, "hop")
        verbs = [c[1] for c in self.calls]
        self.assertNotIn("join-pane", verbs)
        self.assertFalse([c for c in self.calls if "%77" in c],
                         "the target session's own pane must never be addressed")
        respawn = [c for c in self.calls if c[1] == "respawn-pane"][0]
        self.assertEqual(respawn[:5], ["tmux", "respawn-pane", "-k", "-t", "%2"])
        self.assertIn("attach", respawn[5])
        self.assertIn("=orchard", respawn[5])

    def test_a_single_pane_session_over_a_BORROWED_pane_sends_the_borrowed_one_home(self):
        """The attach arrives beside the borrowed conversation and that conversation is then
        released home, never killed: the same order as every other path."""
        layout = self._layout()
        self.homes["%2"] = ("getvect", "agent", "1")
        self.lends["orchard"] = ("%77", "agent", "1", 1, 1)
        self.cli._repoint(layout, "hop")
        self.assertFalse([c for c in self.calls if c[1] in ("kill-pane", "respawn-pane")])
        self.assertGreater(self._at("break-pane"), self._at("split-window"))
        self.assertIn("=orchard", " ".join(self.calls[self._at("split-window")]))

    def test_a_command_slot_on_ANOTHER_node_runs_there_over_ssh(self):
        """host-b's board ran the local stem-board-tui and read a state home with no asks in
        it (2026-09-30). A command slot that names another node runs on that node."""
        layout = self._layout(hop_kind=ws.SLOT_COMMAND, command=["notes-tui"])
        layout["slots"][1]["node"] = "falcon"
        self._swap("_host_for", lambda node: "alice@192.0.2.13" if node == "falcon" else "")
        self.cli._repoint(layout, "hop")
        respawn = [c for c in self.calls if c[1] == "respawn-pane"][0]
        self.assertIn("/bin/ssh", respawn[5])
        self.assertIn("alice@192.0.2.13", respawn[5])
        self.assertIn("notes-tui", respawn[5])

    def test_a_remote_command_with_no_address_leaves_the_pane_UNTOUCHED(self):
        layout = self._layout(hop_kind=ws.SLOT_COMMAND, command=["notes-tui"])
        layout["slots"][1]["node"] = "nowhere"
        self._swap("_host_for", lambda node: "")
        self.cli._repoint(layout, "hop")
        self.assertEqual(self.calls, [])

    def test_the_workspace_itself_is_never_attached_into_its_own_panel(self):
        layout = self._layout()
        layout["slots"][1]["target"] = "wsx"
        self.lends["wsx"] = ("%0", "main", "0", 1, 1)
        self.cli._repoint(layout, "hop")
        self.assertEqual(self.calls, [])

    def test_repointing_a_panel_at_what_it_already_holds_does_nothing(self):
        """Hopping onto the panel you are already on is a normal thing to do with a cycle of
        three, and the honest answer is to leave the conversation alone rather than send it home
        and fetch it back."""
        layout = self._layout()
        self.homes["%2"] = ("orchard", "agent", "1")
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertEqual(self.calls, [])

    # ----- a command slot -------------------------------------------------

    def test_a_command_slot_respawns_its_own_pane_in_place(self):
        """Geometry survives: `respawn-pane -k` replaces what a pane RUNS without touching the
        arrangement alice sized by hand."""
        layout = self._layout(hop_kind=ws.SLOT_COMMAND, command=["vim", "/n.md"])
        self.cli._repoint(layout, "hop")
        respawn = [c for c in self.calls if c[1] == "respawn-pane"][0]
        self.assertEqual(respawn[:5], ["tmux", "respawn-pane", "-k", "-t", "%2"])
        self.assertIn("/bin/vim", respawn[5])

    def test_a_command_over_a_BORROWED_pane_splits_beside_it_and_never_respawns(self):
        """`respawn-pane -k` kills what the pane is running, and on a borrowed pane that is the
        agent. Pointing a session panel at a command is an ordinary thing to do and must not be
        how a conversation dies."""
        layout = self._layout(hop_kind=ws.SLOT_COMMAND, command=["vim", "/n.md"])
        self.homes["%2"] = ("getvect", "agent", "1")
        self.cli._repoint(layout, "hop")
        self.assertFalse([c for c in self.calls if c[1] == "respawn-pane"])
        self.assertGreater(self._at("break-pane"), self._at("split-window"))

    # ----- the arrangement ------------------------------------------------

    def test_an_apply_re_evens_a_plain_row(self):
        layout = self._layout()
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertGreater(self._at("even-horizontal"), 0)

    def test_an_apply_does_NOT_flatten_a_stacked_layout(self):
        """`even-horizontal` puts every pane in one row BY DEFINITION, so on a layout with a
        board above the Conductor it would turn the column into a fourth panel — silently, and
        only after a hop, which is the worst way to find out."""
        layout = self._layout(stack=True)
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertEqual(self._at("even-horizontal"), -1)

    def _alice(self):
        """alice's shape, and the one the widths were measured on: board stacked over pinned, hop
        beside them, no navigator. Stamped, because his live panes are."""
        layout = ws.normalise_layout({"session": "wsx", "navigator": False, "slots": [
            {"id": "board", "kind": "command", "command": ["/bin/board"],
             "stack": {"over": "pinned"}},
            {"id": "pinned", "kind": "session", "target": "conductor", "node": "laptop",
             "size": 50},
            {"id": "hop", "kind": "session", "target": "orchard", "node": "laptop",
             "size": 50}]})
        self.panes = ["%9", "%1", "%2"]                  # board, pinned, hop
        self.stamped = {"board": "%9", "pinned": "%1", "hop": "%2"}
        self._swap("_tmux_out", lambda argv: ["215"])    # #{window_width}
        return layout

    def test_a_stacked_settle_RESTORES_THE_ROWS_WIDTHS(self):
        """THE DEFECT MEASURED TONIGHT. The stacked branch skipped `even-horizontal` — correctly —
        and then did nothing else, so nothing put the row back: `join-pane -h` takes its space
        from the pane it lands beside and every hop walked the border left, until the Conductor
        held 160 columns and the hop panel 54.

        215 columns, one for the border between the two row panes, `size` 50/50 on both."""
        layout = self._alice()
        self.cli._settle(layout, "wsx")
        self.assertEqual([c for c in self.calls if c[1] == "resize-pane"],
                         [["tmux", "resize-pane", "-t", "%1", "-x", "107"],
                          ["tmux", "resize-pane", "-t", "%2", "-x", "107"]])
        # And still no flatten: the column is the whole reason we are here.
        self.assertEqual(self._at("even-horizontal"), -1)

    def test_the_stacked_slot_is_not_given_a_width_of_its_own(self):
        """It rides the column of the slot it stacks on. Resizing it sideways would resize that
        same column a second time, from a share it was never allotted."""
        layout = self._alice()
        self.cli._settle(layout, "wsx")
        self.assertFalse([c for c in self.calls if c[1] == "resize-pane" and "%9" in c])

    def test_a_slot_whose_pane_cannot_be_resolved_is_SKIPPED(self):
        """Never a pane picked by position (CONTRACT §3.2). Three slots and two panes is a window
        that is not aligned at all — one stamp answers, the other slot is left alone rather than
        resized by arithmetic."""
        layout = self._alice()
        self.panes = ["%1", "%2"]                        # fewer panes than slots: no fallback
        self.stamped = {"pinned": "%1"}
        self.cli._settle(layout, "wsx")
        self.assertEqual([c for c in self.calls if c[1] == "resize-pane"],
                         [["tmux", "resize-pane", "-t", "%1", "-x", "107"]])

    def test_an_unknown_window_width_resizes_NOTHING(self):
        """A guessed width moves the borders somewhere nobody asked for, which is worse than the
        drift it would be correcting."""
        layout = self._alice()
        self._swap("_tmux_out", lambda argv: [])
        self.cli._settle(layout, "wsx")
        self.assertFalse([c for c in self.calls if c[1] == "resize-pane"])

    def test_the_row_and_the_navigator_do_not_FIGHT_over_the_same_columns(self):
        """A stacked layout can still have a navigator, and then two things resize panes in the
        same window. `_size_row` reserves exactly the columns `_size_navigator` is about to apply
        — asserted here by running BOTH for real and adding the answers up: every pane width plus
        one border column per gap is the window, with nothing left over and nothing double-spent.
        """
        layout = ws.normalise_layout({"session": "wsx", "slots": [
            {"id": "board", "kind": "command", "command": ["/bin/board"],
             "stack": {"over": "pinned"}},
            {"id": "pinned", "kind": "session", "target": "conductor", "size": 50},
            {"id": "hop", "kind": "session", "target": "orchard", "size": 50}]})
        self.panes = ["%0", "%9", "%1", "%2"]            # navigator, board, pinned, hop
        self.stamped = {"board": "%9", "pinned": "%1", "hop": "%2"}
        self._swap("_tmux_out", lambda argv: ["215"])
        self._swap("_terminal_size", lambda: (215, 50))
        self._swap("_size_navigator", self.real_size_navigator)
        self.cli._settle(layout, "wsx")
        resizes = [c for c in self.calls if c[1] == "resize-pane"]
        self.assertEqual([c[3] for c in resizes], ["%1", "%2", "%0"])   # never the stacked %9
        # Three panes across the row: the navigator, the pinned column, the hop panel.
        self.assertEqual(sum(int(c[-1]) for c in resizes) + 2, 215)

    def test_a_plain_row_is_still_evened_AND_NEVER_RESIZED_BY_HAND(self):
        """The unstacked branch is untouched: `even-horizontal` already restores those widths, and
        a second opinion applied after it would only fight it."""
        layout = self._layout()
        self._swap("_tmux_out", lambda argv: ["215"])
        self.cli._settle(layout, "wsx")
        self.assertEqual(self._flat(), ["tmux select-layout -t wsx even-horizontal"])

    # ----- finding the panel at all ---------------------------------------

    def test_the_pane_is_found_by_its_own_stamp_before_any_counting(self):
        """CONTRACT §2.4, one layer out: a pane option says what a pane IS. Nothing is counted."""
        layout = self._layout()
        self.panes = ["%0", "%1", "%2"]
        self.stamped = {"pinned": "%2", "hop": "%1"}     # deliberately not layout order
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertEqual([c for c in self.calls if c[1] == "join-pane"][0][-1], "%1")

    def test_a_workspace_with_no_navigator_still_repoints_the_right_panel(self):
        """THE MEASURED DEFECT, in the shape it was actually found in. alice's live workspace had
        two panes for two slots — no navigator — and the old `pane_index + 1` arithmetic resolved
        `pinned` to the hop panel and `hop` to nothing at all. `eye hop` wrote the layout,
        printed success and moved no pane.

        Slots always occupy the LAST panes of the window, so counting backwards is right whether
        the navigator is there or not.
        """
        layout = self._layout()
        self.panes = ["%1", "%2"]                        # pinned, hop — and nothing else
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertEqual([c for c in self.calls if c[1] == "join-pane"][0][-1], "%2")

    def test_fewer_panes_than_slots_repoints_NOTHING(self):
        # Nothing can be aligned, and repointing a pane picked at random is worse than repointing
        # none — it would move a panel the operator is reading.
        layout = self._layout()
        self.panes = ["%0"]
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        self.assertEqual(self.calls, [])

    def test_a_stacked_layout_still_finds_the_right_pane(self):
        """A stacked slot sits immediately before its target in BOTH the layout and tmux's pane
        list, which is what `_place_stacks` is for — so the same arithmetic holds and the hop
        panel is still the hop panel."""
        layout = self._layout(stack=True)
        self.assertEqual([s["id"] for s in layout["slots"]], ["board", "pinned", "hop"])
        self.lends["orchard"] = ("%77", "agent", "1", 2, 1)
        self.cli._repoint(layout, "hop")
        join = [c for c in self.calls if c[1] == "join-pane"][0]
        self.assertEqual(join[-1], "%2")


class HopArgumentsTest(unittest.TestCase):
    """`eye hop --set <session>` — the second half of the same morning.

    It printed an error about a slot that does not exist, because `--set`'s VALUE was being read
    as the positional slot id. Nothing is asserted here about tmux; the layout read and write and
    the repoint are all recorded, so no live workspace and no saved layout is touched.
    """

    def setUp(self):
        from mindseye import cli
        _quiet(self)
        self.cli = cli
        self.saved = []
        self.repointed = []
        self.layout = ws.normalise_layout({"session": "wsx", "slots": [
            {"id": "pinned", "kind": "session", "target": "conductor"},
            {"id": "hop", "kind": "session", "target": "getvect",
             "cycle": ["getvect", "orchard"]}]})
        self._swap(ws, "read_layout", lambda path=None: self.layout)
        self._swap(ws, "write_layout", lambda layout, path=None: self.saved.append(layout) or True)
        self._swap(cli, "_repoint", lambda layout, sid: self.repointed.append(sid))
        self._swap(cli, "_observed", lambda: [])
        self._swap(cli, "_known_sessions", lambda: [])

    def _swap(self, module, name, value):
        old = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(setattr, module, name, old)

    def test_set_names_a_session_and_not_a_slot(self):
        # Measured on alice's machine: `orchard` was taken for the slot id, no slot by that name
        # was found, and the hop panel was never reached.
        self.assertEqual(self.cli.cmd_hop(["--set", "orchard"]), 0)
        self.assertEqual(self.repointed, ["hop"])
        self.assertEqual(ws.slot_by_id(self.layout, "hop")["target"], "orchard")

    def test_a_named_slot_still_wins(self):
        self.assertEqual(self.cli.cmd_hop(["pinned", "--set", "orchard"]), 0)
        self.assertEqual(self.repointed, ["pinned"])

    def test_every_hop_applies_to_the_live_workspace(self):
        for args in ([], ["--prev"], ["--set", "orchard"]):
            self.repointed = []
            self.cli.cmd_hop(args)
            self.assertEqual(self.repointed, ["hop"], args)

    def test_the_default_slot_is_the_hop_panel_even_with_no_cycle_configured(self):
        """"Send this panel somewhere specific" is a reasonable thing to want before you have
        decided what it should cycle through — and `eye pick` needs the same default."""
        for slot in self.layout["slots"]:
            slot["cycle"] = []
        self.assertEqual(self.cli._default_hop_slot(self.layout), "hop")

    def test_set_without_a_session_is_refused(self):
        self.assertEqual(self.cli.cmd_hop(["--set"]), 2)
        self.assertEqual(self.repointed, [])


if __name__ == "__main__":
    unittest.main()


class PickPaneTest(unittest.TestCase):
    """The picker's pane, and the two psmux behaviours that force its shape.

    `display-popup -E` is the right presentation and is what tmux gets. On psmux 3.3.8 it
    accepts the command, draws the frame with the correct title, and prints "Failed to start
    popup shell" inside it — measured with three command forms including a bare `cmd /c echo`,
    with a client attached. `display-menu` renders nothing. Both return rc 0, which on that
    substrate means only that the command parsed.

    So the picker gets a pane. Two things about how are load-bearing and neither is obvious:

      1. the split must be BARE. `split-window` with a command argument is silently ignored on
         psmux — the pane appears, the command does not — so the command arrives via
         `respawn_command`, which is the same path `eye hop` already uses and is proven on that
         machine. A future tidy-up that folds the command back into the split would produce a
         picker pane containing a shell prompt, and nothing would fail loudly.
      2. it cannot be a chained binding. psmux keeps only the FIRST command of a binding that
         chains two with tmux's escaped-semicolon separator, so split-then-respawn cannot live
         in the key binding and lives in `eye pick --pane` instead.
    """

    def test_the_split_carries_no_command(self):
        """The regression that has no loud failure mode."""
        split = ws.pick_pane_split("eye")
        self.assertEqual(split[:2], ["tmux", "split-window"])
        self.assertIn("-t", split)
        self.assertEqual(split[split.index("-t") + 1], "eye")
        # nothing that could be read as a command to run in the new pane
        self.assertNotIn("--", split)
        for token in split:
            self.assertNotIn("eye pick", token)
            self.assertNotIn("powershell", token.lower())

    def test_it_is_a_fixed_height_in_lines_not_a_share(self):
        """A percentage of an unknown terminal either wastes space or truncates the list."""
        split = ws.pick_pane_split("eye")
        size = split[split.index("-l") + 1]
        self.assertTrue(size.isdigit(), size)

    def test_the_command_half_uses_the_proven_respawn_form(self):
        """`-- powershell.exe … -EncodedCommand …`, not a quoted string.

        A bare quoted command in that position is ignored by psmux exactly as it is in
        `split-window`; routing through `respawn_command` is what makes the picker start.
        """
        cmd = ws.respawn_command("%5", [r"C:\bin\eye.cmd", "pick", "hop"], shell="powershell")
        self.assertEqual(cmd[:3], ["tmux", "respawn-pane", "-k"])
        self.assertIn("--", cmd)
        tail = cmd[cmd.index("--") + 1:]
        self.assertEqual(tail[0].lower(), "powershell.exe")
        self.assertIn("-EncodedCommand", tail)

    def test_posix_still_gets_a_popup(self):
        """tmux implements `display-popup`, so nothing here may take it away from tmux."""
        layout = ws.normalise_layout({"session": "wsx", "slots": [
            {"id": "pinned", "kind": "session", "target": "a"},
            {"id": "hop", "kind": "session", "target": "b"}]})
        popups = [c for c in ws.build_commands(layout, fab_bin="/bin/eye",
                                               operator_prefix="C-a", local_node="laptop")
                  if "display-popup" in c]
        self.assertTrue(popups, "tmux lost its popup picker")


class PsmuxStackGeometryTest(unittest.TestCase):
    """Two psmux divergences that produced a MIRRORED, MIS-SIZED arrangement rather than an error.

    Both were found by measuring the live workspace against what alice asked for — a full-height
    Conductor on the left, the board above Hop on the right — and both are silent.

      * `select-pane -R` WRAPS. The walk to the right edge moved `len(row)` times, so on a
        two-pane row it went first -> last -> wrap -> first and stacked on the LEFT column.
        Measured: conductor at(0,0), board at(0,35), hop 60x59 at(60,0) — the arrangement
        mirrored, which looks like a layout choice rather than a bug.
      * the split PERCENTAGE is inverted for `-b`. tmux gives the new pane `-p N`; psmux gives
        N to the pane being split. In a 40-row window `-p 25` produced 28/9 and `-p 75`
        produced 8/29.
    """

    def _layout(self):
        # `navigator: false` because that is alice's real layout — with a navigator the row is
        # three columns, not two, and the walk is correspondingly longer. The count under test
        # is "one short of the row", not the literal 1.
        return ws.normalise_layout({"session": "wsx", "navigator": False, "slots": [
            {"id": "pinned", "kind": "session", "target": "a"},
            {"id": "board", "kind": "command", "command": ["top"],
             "stack": {"over": "hop", "size": 25}},
            {"id": "hop", "kind": "session", "target": "b"}]})

    def _cmds(self, shell):
        return ws.build_commands(self._layout(), fab_bin="/bin/eye",
                                 operator_prefix="C-a", local_node="laptop", shell=shell)

    def test_the_walk_stops_one_short_of_a_lap(self):
        """`len(row)` moves is a full lap back to the start when the move wraps."""
        rights = [c for c in self._cmds("powershell")
                  if c[1] == "select-pane" and "-R" in c]
        self.assertEqual(len(rights), 1,
                         "a two-pane row needs ONE right-move; two is a lap")

    def test_the_percentage_is_inverted_for_psmux_only(self):
        split = [c for c in self._cmds("powershell") if c[1] == "split-window" and "-b" in c]
        self.assertTrue(split)
        self.assertEqual(split[0][split[0].index("-l") + 1], "75%",
                         "25% of the column means -l 75% on psmux (its percentage is inverted)")

    def test_tmux_keeps_the_percentage_it_was_given(self):
        split = [c for c in self._cmds("posix") if c[1] == "split-window" and "-b" in c]
        self.assertTrue(split)
        self.assertEqual(split[0][split[0].index("-l") + 1], "25%")
        self.assertNotIn("-p", split[0], "tmux 3.4 refuses -p in a detached window: size missing")

    def test_the_split_spelling_follows_the_tmux_version(self):
        """-l N% on tmux 3.1+ and psmux; -p N before 3.1, where -l takes cells only; unknown is modern."""
        for text, want in (("tmux 3.4", ["-l", "50%"]), ("tmux 3.1", ["-l", "50%"]), ("tmux next-3.5", ["-l", "50%"]),
                           ("tmux 3.3a", ["-l", "50%"]), ("psmux 3.3.8", ["-l", "50%"]), ("tmux 3.0a", ["-p", "50"]),
                           ("tmux 2.9", ["-p", "50"]), ("", ["-l", "50%"]), (None, ["-l", "50%"]),
                           ("tmux master", ["-l", "50%"]), ((3, 0), ["-p", "50"]), ((3, 2), ["-l", "50%"])):
            self.assertEqual(ws.split_size(50, text), want, text)
        self.assertEqual(ws.parse_tmux_version("tmux 3.3a"), (3, 3))
        self.assertIsNone(ws.parse_tmux_version("no number here"))

    def test_the_row_splits_use_the_chosen_spelling(self):
        layout = {"session": "w", "slots": [{"id": "a", "kind": "session", "target": "x", "size": 40},
                                            {"id": "b", "kind": "session", "target": "y", "size": 60}]}
        layout = ws.normalise_layout(layout)
        for ver, want in (("tmux 3.4", ["-l", "60%"]), ("tmux 3.0a", ["-p", "60"]), (None, ["-l", "60%"])):
            splits = [c for c in ws.build_commands(layout, fab_bin="/bin/eye", operator_prefix="C-a",
                                                   local_node="laptop", tmux_version=ver)
                      if c[1] == "split-window" and "-h" in c]
            self.assertTrue(splits, ver)
            self.assertTrue(any(c[c.index(want[0]):c.index(want[0]) + 2] == want for c in splits), (ver, splits))
            self.assertFalse(any(("-p" in c) for c in splits) and want[0] == "-l", ver)

    def test_tmux_does_not_get_the_edge_walk_at_all(self):
        """It leaves the rightmost split active already; walking would move off it."""
        rights = [c for c in self._cmds("posix") if c[1] == "select-pane" and "-R" in c]
        self.assertEqual(rights, [])


class RemoteTmuxPathTest(unittest.TestCase):
    """A Mac's non-interactive ssh PATH has no Homebrew, so `tmux` was not found there."""

    def test_the_remote_attach_extends_path_after_the_hosts_own(self):
        argv = ws.slot_command({"kind": ws.SLOT_SESSION, "target": "pac-dashboard",
                                "node": "laptop"}, "host-b", host="alice@192.0.2.11")
        self.assertEqual(argv[0], "ssh")
        self.assertEqual(argv[-3:-1], ["-t", "alice@192.0.2.11"])
        self.assertTrue(argv[-1].startswith("PATH=$PATH:/opt/homebrew/bin"))
        self.assertTrue(argv[-1].endswith("tmux attach -t '=pac-dashboard'"))

    def test_no_double_quote_reaches_powershell(self):
        """PowerShell 5.1 does not escape an embedded `"` in a native argument."""
        self.assertNotIn('"', ws.REMOTE_TMUX_PATH)


class RemoteQuoteTest(unittest.TestCase):
    """zsh expands a leading `=` as a command lookup; the target must reach tmux as written."""

    def test_an_equals_word_is_quoted_for_zsh(self):
        self.assertEqual(ws._remote_quote("=pac-dashboard"), "'=pac-dashboard'")

    def test_ordinary_words_are_left_as_shlex_leaves_them(self):
        self.assertEqual(ws._remote_quote("attach"), "attach")
        self.assertEqual(ws._remote_quote("=x; id"), "'=x; id'")


class PsmuxNestedAttachTest(unittest.TestCase):
    """psmux refuses a nested attach while PSMUX_SESSION is set, not only $TMUX."""

    def test_a_powershell_pane_clears_every_variable_psmux_checks(self):
        script = ws.shell_for(["tmux", "attach", "-t", "=jt-local"], label="jt-local",
                              shell="powershell")
        for var in ("$env:TMUX = $null", "$env:PSMUX_SESSION = $null",
                    "$env:PSMUX_TARGET_SESSION = $null"):
            self.assertIn(var, script)
        self.assertLess(script.index("PSMUX_SESSION = $null"), script.index("attach"))


class NestedPsmuxClientTest(unittest.TestCase):
    """A nested psmux client typed every mouse move into the session it showed (2026-10-03)."""

    VAR = "$env:SSH_TTY = 'eye-nested-psmux'"

    def test_a_local_attach_runs_on_the_vt_input_path(self):
        script = ws.shell_for([r"C:\psmux\tmux.EXE", "attach", "-t", "=scroller"],
                              label="scroller", shell="powershell")
        self.assertIn(self.VAR, script)
        self.assertLess(script.index(self.VAR), script.index("'attach'"))

    def test_only_a_local_attach_gets_it(self):
        for argv in (ws.ssh_argv("alice@h", "tmux attach -t '=x'"), ["stem-board-tui"],
                     ["tmux", "list-sessions"]):
            self.assertNotIn("SSH_TTY", ws.shell_for(argv, label="x", shell="powershell"))

    def test_never_on_posix(self):
        """`SSH_TTY` means something real to a POSIX shell, and the defect is psmux's."""
        self.assertNotIn("SSH_TTY", ws.shell_for(["tmux", "attach", "-t", "=x"], label="x"))

    def test_is_local_attach(self):
        self.assertTrue(ws._is_local_attach(["tmux", "-L", "s", "attach", "-t", "=x"]))
        self.assertTrue(ws._is_local_attach(["/usr/bin/psmux", "attach-session", "-t", "x"]))
        self.assertFalse(ws._is_local_attach(["ssh", "-t", "h", "tmux attach -t =x"]))
        self.assertFalse(ws._is_local_attach([]))


class SlotLoopTerminalResetTest(unittest.TestCase):
    """After a slot's ssh dies, mouse reports were typed into the pane as `ESC[<35;x;yM` junk."""

    MODES = ("1000", "1002", "1003", "1005", "1006", "1015", "2004", "1004", "1049")

    def _loop(self, shell, argv=None):
        argv = argv or ws.ssh_argv("alice@h", "tmux attach -t '=x'")
        return ws.shell_for(argv, label="x", shell=shell)

    def test_every_mode_is_reset_before_the_exit_message_powershell(self):
        script = self._loop("powershell")
        for mode in self.MODES:
            self.assertIn("$e[?%sl" % mode, script)
        self.assertIn("$e[?25h", script)
        self.assertLess(script.index("[?1003l"), script.index("exited]"))
        self.assertLess(script.index("[?1003l"), script.index("connection lost"))
        # ...and again at the prompt itself.
        self.assertLess(script.rindex("[?1003l"), script.index("Read-Host"))
        self.assertGreater(script.rindex("[?1003l"), script.index("exited]"))

    def test_every_mode_is_reset_before_the_exit_message_posix(self):
        script = self._loop("posix")
        for mode in self.MODES:
            self.assertIn(r"\033[?%sl" % mode, script)
        self.assertLess(script.index("[?1003l"), script.index("exited]"))
        self.assertLess(script.rindex("[?1003l"), script.index("read -r"))

    def test_a_lost_ssh_reconnects_with_backoff_instead_of_waiting(self):
        script = self._loop("powershell")
        self.assertIn("$rc -eq 255", script)
        self.assertIn("Start-Sleep -Seconds $d", script)
        self.assertIn("[Math]::Min($d * 2, %d)" % ws.RECONNECT_MAX_DELAY, script)
        posix = self._loop("posix")
        self.assertIn('[ 1 = 1 ] && [ "$rc" -eq 255 ]', posix)
        self.assertIn('sleep "$d"', posix)

    def test_a_non_ssh_command_never_auto_reconnects(self):
        """255 means "connection lost" only from ssh; a local command waits for Enter."""
        self.assertIn("if ($false -and $rc -eq 255)", self._loop("powershell", ["stem-board-tui"]))
        self.assertIn('[ 0 = 1 ]', self._loop("posix", ["stem-board-tui"]))

    def test_every_occupant_starts_with_the_reset_before_its_command(self):
        """A hop swaps the pane's process; the new occupant must not inherit the old one's modes."""
        ps = self._loop("powershell")
        self.assertLess(ps.index("[?1003l"), ps.index("ssh"))
        self.assertLess(ps.index("[?1003l"), ps.index("while ($true)") + 200)
        posix = self._loop("posix")
        self.assertLess(posix.index("[?1003l"), posix.index("'ssh'"))
        # ...including a slot with nothing in it yet, whose filler reads from the same pane.
        for script in (ws.shell_for([], filler="eye fill hop", shell="powershell"),
                       ws.shell_for([], placeholder="empty", shell="powershell")):
            self.assertTrue(script.startswith("$e = [char]27; [Console]::Out.Write("), script)
        for script in (ws.shell_for([], filler="eye fill hop"),
                       ws.shell_for([], placeholder="empty")):
            self.assertTrue(script.startswith("printf '\\033[?1000l"), script)

    def test_every_remote_slot_ssh_carries_keepalives(self):
        argv = ws.slot_command({"kind": ws.SLOT_SESSION, "target": "c", "node": "falcon"},
                               "host-b", host="h")
        self.assertEqual(argv[1:5], ["-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"])
        argv = ws.slot_command({"kind": ws.SLOT_COMMAND, "command": ["stem-board-tui"],
                                "node": "falcon"}, "host-b", host="h")
        self.assertIn("ServerAliveInterval=15", argv)
