"""Tests for `mindseye.cli` — the thin executing layer over `workspace.py`.

`cli.py` is where the verbs turn into tmux subprocesses: argv construction, error-message
selection, verb dispatch. None of it is pure in the way `workspace.py` is — everything here
either shells out or touches the saved layout — so every test earns its isolation by swapping
the module-level seam a real build would call through (`_run`, `_tmux_out`, `pane_ids`,
`ws.read_layout`, `ws.write_layout`, `_repoint`, ...), the same technique `test_workspace.py`
already uses for `_repoint` and `cmd_hop`. Nothing here starts tmux, and nothing here reads or
writes the operator's real `~/.fabric/mindseye-layout.json` — every test that reaches
`ws.read_layout`/`ws.write_layout` swaps them first, even on an error path that returns before
using the result, because the call happens regardless.
"""
from __future__ import annotations

import os
import sys
import json
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from mindseye import cli
from mindseye import workspace as ws


def _quiet(test):
    """Swallow this test's own stdout/stderr into buffers the test can still read.

    The verbs under test SAY things — a refusal that prints nothing is not a refusal a stranger
    could debug — so tests that pin an error message need the text, not just the return code.
    Restored on cleanup rather than left swapped, so a failure in one test never leaks a muted
    stderr into the next.
    """
    import io
    out, err = io.StringIO(), io.StringIO()
    saved = (sys.stdout, sys.stderr)
    sys.stdout, sys.stderr = out, err
    test.addCleanup(lambda: setattr(sys, "stdout", saved[0]))
    test.addCleanup(lambda: setattr(sys, "stderr", saved[1]))
    return out, err


class _Row(object):
    """Stands in for the session rows `observe()`/`_fillable_sessions` hand `cli.py` — a plain
    attribute bag, since the real shape lives in `agentfabric` and is not eye's to define."""

    def __init__(self, name="", target="", label="", agent="", project=""):
        self.name = name
        self.target = target
        self.label = label
        self.agent = agent
        self.project = project


class CliTestCase(unittest.TestCase):
    """Common seam-swapping for anything that calls a `cmd_*` verb.

    Every verb starts with `ws.read_layout()`, so every subclass swaps it — including tests of an
    early refusal, because the call happens before the refusal does. `write_layout` is swapped
    too, both so nothing lands on disk and so a test can see whether a save was even attempted.
    """

    def setUp(self):
        self.out, self.err = _quiet(self)
        self.layout = ws.normalise_layout({})   # board, pinned, hop — the shape a fresh install has
        self.saved = []
        self._swap(ws, "read_layout", lambda path=None: self.layout)
        self._swap(ws, "write_layout", lambda layout, path=None: self.saved.append(layout) or True)

    def _swap(self, module, name, value):
        old = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(setattr, module, name, old)


class MainDispatchTest(unittest.TestCase):
    """`main` — the one place a verb string turns into a function call.

    A typo in the if-chain silently drops a verb into "unknown workspace verb", so this pins the
    whole table at once rather than trusting each `if verb == "..."` by inspection.
    """

    def setUp(self):
        _quiet(self)

    def test_every_known_verb_reaches_its_own_command(self):
        table = {"work": "cmd_work", "slots": "cmd_slots", "slot": "cmd_slot", "hop": "cmd_hop",
                 "pick": "cmd_pick", "release": "cmd_release", "fill": "cmd_fill",
                 "repoint": "cmd_repoint"}
        for verb, fn_name in table.items():
            calls = []
            old = getattr(cli, fn_name)
            setattr(cli, fn_name, lambda args, calls=calls: calls.append(list(args)) or 17)
            try:
                self.assertEqual(cli.main([verb, "a", "b"]), 17, verb)
                self.assertEqual(calls, [["a", "b"]], verb)
            finally:
                setattr(cli, fn_name, old)

    def test_an_unknown_verb_is_refused_not_guessed(self):
        self.assertEqual(cli.main(["frobnicate"]), 2)

    def test_help_after_a_verb_shows_the_grammar_not_the_verbs_own_output(self):
        # `eye slots -h` reaches `cli.main(["slots", "-h"])`; the check is on `args`, not on the
        # verb itself, so this prints the general USAGE rather than running `cmd_slots`.
        self.assertEqual(cli.main(["slots", "-h"]), 0)
        self.assertIn("a persistent multi-panel workspace", sys.stdout.getvalue())

    def test_bare_help_flag_as_a_verb_is_not_special_cased_here(self):
        # `bin/eye` intercepts `-h`/`--help`/`help` before `cli.main` ever sees them; asked for
        # directly, `cli.main` has no verb called "-h" and refuses it like any other typo. Pinned
        # so a future refactor cannot silently move that responsibility without a test noticing.
        self.assertEqual(cli.main(["-h"]), 2)


class SlotAddRemoveTest(CliTestCase):
    """`eye add <id>` / `eye rm <id>`, behind `eye slot --add` / `--remove`."""

    def test_add_needs_a_slot_id(self):
        self.assertEqual(cli.cmd_slot(["--add"]), 2)
        self.assertIn("--add needs a slot id", self.err.getvalue())
        self.assertEqual(self.saved, [])

    def test_add_refuses_a_slot_that_already_exists(self):
        self.assertEqual(cli.cmd_slot(["--add", "pinned"]), 2)
        self.assertIn("already exists", self.err.getvalue())
        self.assertEqual(self.saved, [])

    def test_add_creates_a_plain_session_slot_pending_a_reset(self):
        self.assertEqual(cli.cmd_slot(["--add", "logs"]), 0)
        slot = ws.slot_by_id(self.layout, "logs")
        self.assertIsNotNone(slot)
        self.assertEqual(slot["kind"], ws.SLOT_SESSION)
        self.assertEqual(slot["target"], "")
        self.assertIn("eye --reset", self.err.getvalue())

    def test_add_can_set_a_command_in_the_same_breath(self):
        self.assertEqual(cli.cmd_slot(["--add", "logs", "--cmd", "tail", "-f", "/var/log/x"]), 0)
        slot = ws.slot_by_id(self.layout, "logs")
        self.assertEqual(slot["kind"], ws.SLOT_COMMAND)
        self.assertEqual(slot["command"], ["tail", "-f", "/var/log/x"])

    def test_add_reports_when_the_layout_cannot_be_saved(self):
        self._swap(ws, "write_layout", lambda layout, path=None: False)
        self.assertEqual(cli.cmd_slot(["--add", "logs"]), 1)
        self.assertIn("could not save the layout", self.err.getvalue())

    def test_remove_needs_a_slot_id(self):
        self.assertEqual(cli.cmd_slot(["--remove"]), 2)
        self.assertIn("--remove needs a slot id", self.err.getvalue())

    def test_remove_refuses_an_unknown_slot(self):
        self.assertEqual(cli.cmd_slot(["--remove", "ghost"]), 2)
        self.assertIn("no slot 'ghost'", self.err.getvalue())
        self.assertEqual(self.saved, [])

    def test_remove_drops_the_named_slot_only(self):
        self.assertEqual(cli.cmd_slot(["--remove", "hop"]), 0)
        self.assertEqual([s["id"] for s in self.layout["slots"]], ["pinned"])


class SlotMutateTest(CliTestCase):
    """`eye slot <id> ...` — the general form every alias reduces to."""

    def setUp(self):
        super().setUp()
        self._swap(cli, "_repoint", lambda layout, sid: self.repointed.append(sid))
        self.repointed = []

    def test_no_id_at_all_shows_the_grammar(self):
        self.assertEqual(cli.cmd_slot([]), 2)
        self.assertIn("slot needs an id", self.err.getvalue())

    def test_an_unknown_slot_id_is_refused(self):
        self.assertEqual(cli.cmd_slot(["ghost", "orchard"]), 2)
        self.assertIn("no slot 'ghost'", self.err.getvalue())
        self.assertEqual(self.repointed, [])

    def test_an_id_with_nothing_to_do_is_refused(self):
        self.assertEqual(cli.cmd_slot(["hop"]), 2)
        self.assertIn("give a session, --cmd, or --cycle", self.err.getvalue())

    def test_cmd_needs_a_command(self):
        self.assertEqual(cli.cmd_slot(["hop", "--cmd"]), 2)
        self.assertIn("--cmd needs a command", self.err.getvalue())
        self.assertEqual(self.repointed, [])

    def test_cycle_needs_a_comma_separated_list(self):
        self.assertEqual(cli.cmd_slot(["hop", "--cycle"]), 2)
        self.assertIn("--cycle needs a comma-separated list", self.err.getvalue())

    def test_cycle_with_no_target_yet_defaults_to_its_first_entry(self):
        ws.slot_by_id(self.layout, "hop")["target"] = ""
        self.assertEqual(cli.cmd_slot(["hop", "--cycle", "orchard,getvect"]), 0)
        self.assertEqual(ws.slot_by_id(self.layout, "hop")["target"], "orchard")

    def test_pointing_at_a_session_that_is_not_running_warns_but_still_saves(self):
        self._swap(cli, "_known_sessions", lambda: ["conductor", "getvect"])
        self.assertEqual(cli.cmd_slot(["hop", "orchard"]), 0)
        self.assertIn("no session named 'orchard' is running", self.err.getvalue())
        self.assertEqual(ws.slot_by_id(self.layout, "hop")["target"], "orchard")

    def test_pointing_at_a_known_session_is_silent(self):
        self._swap(cli, "_known_sessions", lambda: ["conductor", "orchard"])
        self.assertEqual(cli.cmd_slot(["hop", "orchard"]), 0)
        self.assertNotIn("no session named", self.err.getvalue())

    def test_a_successful_mutation_repoints_the_live_pane(self):
        self.assertEqual(cli.cmd_slot(["hop", "orchard"]), 0)
        self.assertEqual(self.repointed, ["hop"])


class HopErrorTest(CliTestCase):
    """`eye hop` — the argv bug (`--set`'s value read as the slot id) already has coverage in
    `test_workspace.py`; this pins the refusals that were never exercised alongside it."""

    def setUp(self):
        super().setUp()
        self._swap(cli, "_repoint", lambda layout, sid: self.repointed.append(sid))
        self._swap(cli, "_observed", lambda: [])
        self.repointed = []

    def test_a_layout_with_no_cycle_anywhere_is_refused(self):
        self.layout = ws.normalise_layout({"navigator": False,
                                           "slots": [{"id": "a", "kind": "session"}]})
        self.assertEqual(cli.cmd_hop([]), 2)
        self.assertIn("no slot has a cycle", self.err.getvalue())
        self.assertEqual(self.repointed, [])

    def test_a_named_slot_with_no_cycle_is_refused(self):
        self.layout = ws.normalise_layout({"navigator": False,
                                           "slots": [{"id": "a", "kind": "session"}]})
        self.assertEqual(cli.cmd_hop(["a"]), 2)
        self.assertIn("slot 'a' has no cycle to hop through", self.err.getvalue())

    def test_hopping_an_unknown_slot_is_refused(self):
        self.assertEqual(cli.cmd_hop(["ghost"]), 2)
        self.assertIn("no slot 'ghost'", self.err.getvalue())

    def test_the_default_hop_slot_is_empty_when_nothing_could_move(self):
        layout = ws.normalise_layout({"navigator": False,
                                      "slots": [{"id": "a", "kind": "session"}]})
        self.assertEqual(cli._default_hop_slot(layout), "")


class PickDispatchTest(CliTestCase):
    """`eye pick` — the merge is `_pick_rows`'s job (pure, tested elsewhere); this is only the
    verb's own refusals and its choice of what to touch."""

    def test_an_unknown_slot_lists_the_real_ones(self):
        self.assertEqual(cli.cmd_pick(["ghost"]), 2)
        message = self.err.getvalue()
        self.assertIn("no slot 'ghost'", message)
        for sid in ("pinned", "hop"):
            self.assertIn(sid, message)

    def test_the_pane_presentation_passes_all_through(self):
        # review F4: `eye pick --pane --all` must respawn `eye pick <sid> --all`, or the
        # show-all toggle cannot be reached from the Hop panel's key binding.
        for args, want in ((["hop", "--pane", "--all"], ["/opt/eye", "pick", "hop", "--all"]),
                           (["hop", "--pane"], ["/opt/eye", "pick", "hop"])):
            seen, ids = [], [["%1"], ["%1", "%9"]]
            self._swap(cli, "pane_ids", lambda session: ids.pop(0) if ids else ["%1", "%9"])
            self._swap(cli, "_run", lambda cmd: 0)
            self._swap(cli, "_run_out", lambda cmd: (0, ""))     # no id reported: the diff fallback
            self._swap(cli, "_eye_bin", lambda: "/opt/eye")
            self._swap(ws, "pick_pane_respawn",
                       lambda target, argv, shell=None: seen.append((target, argv)) or ["true"])
            self.assertEqual(cli.cmd_pick(args), 0)
            self.assertEqual([argv for _target, argv in seen], [want])
            self.assertIn("%9", seen[0][0])

    def test_list_only_prints_the_rows_and_writes_nothing(self):
        self._swap(cli, "_pick_rows", lambda layout, show_all=False: [
            {"name": "orchard", "agent": "claude", "project": "chess", "node": "laptop"}])
        self.assertEqual(cli.cmd_pick(["hop", "--list-only"]), 0)
        self.assertIn("orchard", self.out.getvalue())
        self.assertEqual(self.saved, [])

    def test_no_rows_at_all_is_refused(self):
        self._swap(cli, "_pick_rows", lambda layout, show_all=False: [])
        self.assertEqual(cli.cmd_pick(["hop"]), 1)
        self.assertIn("nothing to pick from", self.err.getvalue())

    def test_cancelling_the_picker_leaves_the_layout_untouched(self):
        from mindseye import pick as pick_mod
        self._swap(cli, "_pick_rows", lambda layout, show_all=False: [{"name": "orchard"}])
        self._swap(pick_mod, "choose", lambda *a, **k: None)
        self.assertEqual(cli.cmd_pick(["hop"]), 0)
        self.assertEqual(self.saved, [])

    def test_choosing_a_row_updates_the_slot_and_hands_the_repoint_to_the_server(self):
        from mindseye import pick as pick_mod
        calls = []
        self._swap(cli, "_pick_rows", lambda layout, show_all=False: [{"name": "orchard"}])
        self._swap(pick_mod, "choose",
                  lambda rows, fmt, title="", footer="": {"name": "orchard", "socket": "s0",
                                                          "node": "laptop"})
        self._swap(cli, "_eye_bin", lambda: "/opt/eye")
        self._swap(cli, "_run", lambda argv: calls.append(list(argv)) or 0)
        self.assertEqual(cli.cmd_pick(["hop"]), 0)
        slot = ws.slot_by_id(self.layout, "hop")
        self.assertEqual(slot["target"], "orchard")
        self.assertEqual(slot["socket"], "s0")
        self.assertEqual(slot["node"], "laptop")
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(calls, [["tmux", "run-shell", "-b", "'/opt/eye' repoint 'hop'"]])


class ReleaseAllTest(CliTestCase):
    """`release_all` — CONTRACT §2.2, "release before any teardown eye performs".

    THE BODY OF THIS FUNCTION WAS UNTESTED until 2026-08-25, which the readiness pass found with
    a `settrace` sweep: its two callers were tested through a swapped seam, so the rule standing
    between a mistake and the one unrecoverable failure this project names was asserted at the
    call site and nowhere else.

    The happy path is the least of it. `release_all` exists FOR the case where something has gone
    wrong, so what matters is what it does when `break-pane` will not take — the home session was
    killed while its pane was out on loan, which is the exact situation a teardown is about to
    make permanent. A release that reports a clean count and then lets the caller kill the
    workspace is a detector that says all-clear and then dies.
    """

    def _tmux_world(self, panes, break_fails=()):
        """A fake tmux. `panes` maps pane id -> home session, or "" for a pane we did not borrow.

        `break_fails` names the panes whose `break-pane` returns non-zero — the home session is
        gone, so there is nowhere to put the pane back.
        """
        self.calls = []
        self._swap(cli, "pane_ids", lambda session: list(panes))

        def out(argv):
            if argv[:2] == ["show-options", "-p"] and "-v" in argv:
                pane = argv[argv.index("-t") + 1]
                name = argv[argv.index("-v") + 1]
                home = panes.get(pane) or ""
                if not home:
                    return [""]
                return {ws.HOME_SESSION_OPT: [home],
                        ws.HOME_WINDOW_OPT: ["agent"],
                        ws.HOME_INDEX_OPT: ["1"]}.get(name, [""])
            return []
        self._swap(cli, "_tmux_out", out)

        def run(argv):
            self.calls.append(list(argv))
            if argv[:2] == ["tmux", "break-pane"]:
                return 1 if argv[argv.index("-s") + 1] in break_fails else 0
            return 0
        self._swap(cli, "_run", run)

    def _unset_names(self, pane):
        return [a[-1] for a in self.calls
                if a[:2] == ["tmux", "set-option"] and "-u" in a and pane in a]

    # ----- the path where everything works ---------------------------------

    def test_every_borrowed_pane_goes_home_and_only_those_are_counted(self):
        self._tmux_world({"%1": "orchard", "%2": "", "%3": "getvect"})
        self.assertEqual(cli.release_all("eye"), (2, 0))
        broken = [a[a.index("-s") + 1] for a in self.calls if a[:2] == ["tmux", "break-pane"]]
        self.assertEqual(broken, ["%1", "%3"])          # %2 is eye's own pane, left alone

    def test_a_released_pane_stops_looking_borrowed(self):
        # Leaving the provenance set makes the pane look borrowed for ever — see
        # LegacyPerchNamespaceTest. Both namespaces, because either one left behind is enough.
        self._tmux_world({"%1": "orchard"})
        cli.release_all("eye")
        names = self._unset_names("%1")
        for current, legacy in ws.HOME_OPTS:
            self.assertIn(current, names)
            self.assertIn(legacy, names)

    def test_a_workspace_holding_nothing_borrowed_releases_nothing(self):
        self._tmux_world({"%1": "", "%2": ""})
        self.assertEqual(cli.release_all("eye"), (0, 0))

    # ----- the path it exists for ------------------------------------------

    def test_a_pane_that_could_NOT_go_home_is_reported_stranded_not_released(self):
        """The whole point. `break-pane` fails when the home session is gone, and the pane is
        then the ONLY copy of that conversation, sitting in a workspace the caller is about to
        tear down. Counting it as released is how the count becomes a lie in the flattering
        direction — the direction that gets somebody's session killed."""
        self._tmux_world({"%1": "orchard", "%2": "getvect"}, break_fails=("%2",))
        self.assertEqual(cli.release_all("eye"), (1, 1))

    def test_a_pane_that_could_not_go_home_KEEPS_its_provenance(self):
        """CONTRACT §2.4: provenance travels with the pane. Clearing it after a failed move
        turns a recoverable stranding into an unrecoverable one — nothing then knows where that
        conversation came from, so nothing can ever send it home."""
        self._tmux_world({"%1": "orchard"}, break_fails=("%1",))
        self.assertEqual(cli.release_all("eye"), (0, 1))
        self.assertEqual(self._unset_names("%1"), [])

    def test_a_stranded_pane_is_still_ours_on_the_retry_the_message_promises(self):
        """`_retire` tells the operator "`eye release` retries". That is only true if the failed
        attempt left the pane recognisable, so the retry is asserted rather than assumed."""
        self._tmux_world({"%1": "orchard"}, break_fails=("%1",))
        self.assertEqual(cli.release_all("eye"), (0, 1))
        self._tmux_world({"%1": "orchard"})       # the home session came back
        self.assertEqual(cli.release_all("eye"), (1, 0))

    def test_a_pane_whose_release_failed_is_NEVER_killed(self):
        """The catastrophic inversion, pinned. `_retire` kills whatever `_release` says is not
        ours, because a placeholder must not be broken out into a junk window. A failed move must
        therefore never look like "not ours": `kill-pane` on a borrowed pane kills the agent
        inside it, and here that agent is one whose home session has already gone."""
        self._tmux_world({"%1": "orchard"}, break_fails=("%1",))
        self._swap(cli, "_pane_exists", lambda pane: True)
        cli._retire("%1", "pinned")
        self.assertNotIn("kill-pane", [a[1] for a in self.calls if len(a) > 1])
        self.assertIn("could not send the borrowed pane home", self.err.getvalue())

    def test_a_pane_that_is_not_ours_IS_killed(self):
        # The other half of the same branch: eye's own placeholder is killed, not broken out.
        self._tmux_world({"%1": ""})
        cli._retire("%1", "pinned")
        self.assertIn(["tmux", "kill-pane", "-t", "%1"], self.calls)


class ReleaseTest(CliTestCase):
    """`eye release` — the safety valve, so its own report has to be honest about the count."""

    def test_no_workspace_running_is_reported_not_treated_as_an_error(self):
        self._swap(cli, "_session_exists", lambda session: False)
        self.assertEqual(cli.cmd_release([]), 0)
        self.assertIn("no workspace", self.err.getvalue())

    def test_the_count_released_is_singular_for_one(self):
        self._swap(cli, "_session_exists", lambda session: True)
        self._swap(cli, "release_all", lambda session: (1, 0))
        self.assertEqual(cli.cmd_release([]), 0)
        self.assertIn("released 1 borrowed session back home", self.out.getvalue())

    def test_the_count_released_is_plural_otherwise(self):
        self._swap(cli, "_session_exists", lambda session: True)
        self._swap(cli, "release_all", lambda session: (0, 0))
        cli.cmd_release([])
        self.assertIn("released 0 borrowed sessions back home", self.out.getvalue())

    def test_a_stranded_pane_is_said_out_loud_and_exits_non_zero(self):
        """A script wrapping `eye release` before its own teardown has the return code and
        nothing else to go on, so a partial release must not exit 0."""
        self._swap(cli, "_session_exists", lambda session: True)
        self._swap(cli, "release_all", lambda session: (2, 1))
        self.assertNotEqual(cli.cmd_release([]), 0)
        self.assertIn("released 2", self.out.getvalue())
        self.assertIn("1", self.err.getvalue())
        self.assertIn("could not be sent home", self.err.getvalue())


class NestedRemotePrefixTest(CliTestCase):
    """perch on the Mac, 2026-10-27: every slot a remote attach to fabric (prefix C-b), the Mac's
    own prefix C-a. The build must avoid the REMOTE prefix, so it keeps C-a for the workspace."""

    class _Built(Exception):
        pass

    def _build(self, local, remote):
        perch = {"session": "perch", "prefix": "C-a", "slots": [
            {"id": "a", "kind": ws.SLOT_SESSION, "target": "conductor", "node": "falcon"}]}
        seen = {}

        def build(layout, *a, **kw):
            seen["prefix"] = layout["prefix"]
            raise self._Built()
        self._swap(ws, "read_layout", lambda: dict(perch))
        self._swap(cli, "_ensure_conductor", lambda layout: None)
        self._swap(cli, "_session_exists", lambda session: False)
        self._swap(cli, "_inner_prefix", lambda: local)
        self._swap(cli, "_remote_prefix", remote)
        self._swap(cli, "_terminal_size", lambda: (120, 40))
        self._swap(cli.observe_mod, "local_node_name", lambda: "laptop")
        self._swap(ws, "build_commands", build)
        with self.assertRaises(self._Built):
            cli.cmd_work([])
        return seen["prefix"]

    def test_the_remote_sessions_prefix_is_not_chosen(self):
        self.assertEqual(self._build("C-a", lambda node, socket: "C-b"), "C-a")

    def test_an_unaskable_remote_is_taken_as_tmux_default(self):
        self.assertEqual(self._build("C-a", lambda node, socket: ""), "C-a")

    def test_the_mixed_case_warning_says_the_prefix_is_fixed_at_build(self):
        both = {"slots": [
            {"id": "a", "kind": ws.SLOT_SESSION, "target": "conductor", "node": "falcon"},
            {"id": "b", "kind": ws.SLOT_SESSION, "target": "notes", "node": "laptop"}]}
        self._swap(ws, "read_layout", lambda: dict(both, session="perch", prefix="C-a"))
        self._swap(cli, "_ensure_conductor", lambda layout: None)
        self._swap(cli, "_session_exists", lambda session: False)
        self._swap(cli, "_inner_prefix", lambda: "C-a")
        self._swap(cli, "_remote_prefix", lambda node, socket: "C-b")
        self._swap(cli, "_terminal_size", lambda: (120, 40))
        self._swap(cli.observe_mod, "local_node_name", lambda: "laptop")

        def build(layout, *a, **kw):
            raise self._Built()
        self._swap(ws, "build_commands", build)
        with self.assertRaises(self._Built):
            cli.cmd_work([])
        self.assertIn("prefix_preferred", self.err.getvalue())
        self.assertIn("eye --reset", self.err.getvalue())

    def test_remote_prefix_is_asked_over_ssh_and_parsed(self):
        calls = []

        class Done(object):
            returncode = 0
            stdout = b"prefix C-b\n"

        def run(argv, **kw):
            calls.append(argv)
            return Done()
        self._swap(cli, "_host_for", lambda node: "alice@falcon")
        self._swap(cli.subprocess, "run", run)
        self._swap(cli, "_REMOTE_PREFIX", {})
        self.assertEqual(cli._remote_prefix("falcon", "fleet"), "C-b")
        self.assertEqual(cli._remote_prefix("falcon", "fleet"), "C-b")
        self.assertEqual(len(calls), 1, "asked once per (node, socket)")
        self.assertIn("BatchMode=yes", calls[0])
        self.assertEqual(calls[0][-1], "tmux -L fleet show-options -g prefix")
        self._swap(cli, "_host_for", lambda node: "")
        self.assertEqual(cli._remote_prefix("nowhere"), "", "no host: unknown, not a guess")


class ResetTeardownTest(CliTestCase):
    """`eye --reset` kills the workspace, and CONTRACT §2.2 says what must happen first.

    The kill is the irreversible step: a borrowed pane IS the conversation, so `kill-session` on a
    workspace still holding one destroys the agent. Measured, and it is why `release_all` is
    called here at all — so the one thing this path must never do is call it, ignore what it
    said, and kill anyway.
    """

    def setUp(self):
        super().setUp()
        self.calls = []
        self._swap(cli, "_run", lambda argv: self.calls.append(list(argv)) or 0)
        self._swap(cli, "_ensure_conductor", lambda layout: None)
        self._swap(cli, "_session_exists", lambda session: True)
        self._swap(cli, "_enter", lambda session: 0)

    def _killed(self):
        return any(a[:2] == ["tmux", "kill-session"] for a in self.calls)

    def test_a_clean_release_lets_the_teardown_proceed(self):
        self._swap(cli, "release_all", lambda session: (2, 0))
        self.assertEqual(cli.cmd_work(["--reset"]), 0)
        self.assertTrue(self._killed())

    def test_a_STRANDED_pane_refuses_the_teardown(self):
        """The pane could not go home, so the workspace is now the only place that conversation
        exists. Killing it here is not a lost layout, it is a destroyed session — the failure
        this project spends most of its guards on."""
        self._swap(cli, "release_all", lambda session: (1, 1))
        self.assertEqual(cli.cmd_work(["--reset"]), 1)
        self.assertFalse(self._killed())
        self.assertIn("refusing to rebuild", self.err.getvalue())
        # And it did not go on to rebuild or re-enter the workspace either: a refusal that
        # carries on doing the rest of the verb has refused nothing.
        self.assertEqual(self.calls, [])

    def test_the_refusal_says_what_to_do_about_it(self):
        # A refusal a stranger cannot act on is a dead end with better manners.
        self._swap(cli, "release_all", lambda session: (0, 1))
        cli.cmd_work(["--reset"])
        self.assertIn("eye release", self.err.getvalue())


class WindowsReopenTest(CliTestCase):
    """Reopening detached psmux heals SSH panes dropped by sleep/network changes."""

    def setUp(self):
        super().setUp()
        self.layout = ws.normalise_layout({"navigator": False, "session": "eye", "slots": [
            {"id": "pinned", "kind": "session", "target": "conductor", "node": "falcon"},
            {"id": "board", "kind": "command", "command": ["stem-board-tui"]},
            {"id": "hop", "kind": "session", "target": "operator-b", "node": "falcon"}]})
        self.repointed = []
        self._swap(cli, "_ensure_conductor", lambda layout: None)
        self._swap(cli, "_session_exists", lambda session: True)
        self._swap(cli, "_shell_kind", lambda: "powershell")
        self._swap(cli, "_repoint", lambda layout, sid: self.repointed.append(sid))
        self._swap(cli, "_enter", lambda session: 0)
        self._swap(cli.observe_mod, "local_node_name", lambda: "windows")

    def test_a_detached_workspace_refreshes_only_remote_session_slots(self):
        self._swap(cli, "_session_has_clients", lambda session: False)
        self.assertEqual(cli.cmd_work([]), 0)
        self.assertEqual(self.repointed, ["pinned", "hop"])

    def test_an_attached_workspace_is_not_interrupted(self):
        self._swap(cli, "_session_has_clients", lambda session: True)
        self.assertEqual(cli.cmd_work([]), 0)
        self.assertEqual(self.repointed, [])


class FillTest(CliTestCase):
    """`eye fill <slot>` — the first-run dead end's fix, run with a plain `read`, so its own
    edge cases (EOF, a blank line, a number out of range) must never crash the pane."""

    def test_needs_a_slot_id(self):
        self.assertEqual(cli.cmd_fill([]), 2)
        self.assertIn("fill needs a slot id", self.err.getvalue())

    def test_refuses_an_unknown_slot(self):
        self.assertEqual(cli.cmd_fill(["ghost"]), 2)
        self.assertIn("no slot 'ghost'", self.err.getvalue())

    def test_eof_while_waiting_to_rescan_exits_rather_than_looping(self):
        import builtins

        def _raise_eof(prompt=""):
            raise EOFError

        self._swap(cli, "_fillable_sessions", lambda: [])
        self._swap(builtins, "input", _raise_eof)
        self.assertEqual(cli.cmd_fill(["hop"]), 1)

    def test_a_blank_choice_does_nothing(self):
        import builtins
        self._swap(cli, "_fillable_sessions", lambda: [_Row(name="orchard")])
        self._swap(builtins, "input", lambda prompt="": "")
        self.assertEqual(cli.cmd_fill(["hop"]), 0)
        self.assertEqual(self.saved, [])

    def test_a_non_numeric_choice_is_reported_and_does_not_crash(self):
        import builtins
        self._swap(cli, "_fillable_sessions", lambda: [_Row(name="orchard")])
        self._swap(builtins, "input", lambda prompt="": "banana")
        self.assertEqual(cli.cmd_fill(["hop"]), 0)
        self.assertIn("not a listed number", self.out.getvalue())
        self.assertEqual(self.saved, [])

    def test_an_out_of_range_choice_is_reported_and_does_not_crash(self):
        import builtins
        self._swap(cli, "_fillable_sessions", lambda: [_Row(name="orchard")])
        self._swap(builtins, "input", lambda prompt="": "9")
        self.assertEqual(cli.cmd_fill(["hop"]), 0)
        self.assertIn("not a listed number", self.out.getvalue())

    def test_choosing_a_session_saves_it_and_hands_the_repoint_to_the_server(self):
        import builtins
        calls = []
        self._swap(cli, "_fillable_sessions",
                  lambda: [_Row(name="orchard", target="", label="orchard", agent="claude")])
        self._swap(builtins, "input", lambda prompt="": "1")
        self._swap(cli, "_eye_bin", lambda: "/opt/eye")
        self._swap(cli, "_run", lambda argv: calls.append(list(argv)) or 0)
        self.assertEqual(cli.cmd_fill(["hop"]), 0)
        self.assertEqual(ws.slot_by_id(self.layout, "hop")["target"], "orchard")
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(calls, [["tmux", "run-shell", "-b", "'/opt/eye' repoint 'hop'"]])


class CurrentSessionTest(CliTestCase):
    """`_current_session` — which session eye is INSIDE, and the way that question used to lie.

    `tmux display-message -p` is not a question about this process. Run from outside any client
    it still answers, with the server's most recently attached session, and `_fillable_sessions`
    treats that answer as "the operator's own shell" and hides it. On a machine with one
    conversation that is the conversation, so `eye fill` offered nothing at all while the rest of
    the fabric listed the session normally.
    """

    def test_outside_tmux_there_is_no_current_session_and_tmux_is_not_asked(self):
        asked = []
        self._swap(cli.os, "environ", {})
        self._swap(cli, "_tmux_out", lambda argv: asked.append(list(argv)) or ["conductor"])
        self.assertEqual(cli._current_session(), "")
        self.assertEqual(asked, [], "tmux must not be consulted when $TMUX is unset")

    def test_inside_tmux_the_session_is_read_from_tmux(self):
        self._swap(cli.os, "environ", {"TMUX": "/private/tmp/tmux-501/default,123,0"})
        self._swap(cli, "_tmux_out", lambda argv: ["conductor"])
        self.assertEqual(cli._current_session(), "conductor")

    def test_the_only_session_on_the_machine_survives_a_fill_run_from_a_plain_terminal(self):
        self._swap(cli.os, "environ", {})
        self._swap(cli.observe_mod, "observe", lambda: [_Row(name="conductor", agent="claude")])
        self._swap(cli, "_tmux_out", lambda argv: ["conductor"])
        offered = [r.name for r in cli._fillable_sessions()]
        self.assertEqual(offered, ["conductor"])

    def test_the_session_eye_is_actually_inside_is_still_withheld(self):
        # The exclusion is CORRECT when it is true: borrowing the pane you are asking from
        # moves the question into its own answer.
        self._swap(cli.os, "environ", {"TMUX": "/private/tmp/tmux-501/default,123,0"})
        self._swap(cli.observe_mod, "observe", lambda: [_Row(name="conductor", agent="claude")])
        self._swap(cli, "_tmux_out", lambda argv: ["conductor"])
        self.assertEqual(cli._fillable_sessions(), [])


class RepointVerbTest(CliTestCase):
    """`eye repoint <slot>` — the internal verb `fill` and `pick` hand off to, so the repoint
    outlives the pane it was invoked from."""

    def test_needs_a_slot_id(self):
        self.assertEqual(cli.cmd_repoint([]), 2)
        self.assertIn("repoint needs a slot id", self.err.getvalue())

    def test_delegates_to_the_live_repoint_with_the_saved_layout(self):
        seen = []
        self._swap(cli, "_repoint", lambda layout, sid: seen.append((layout is self.layout, sid)))
        self.assertEqual(cli.cmd_repoint(["hop"]), 0)
        self.assertEqual(seen, [(True, "hop")])


class SlotsOutputTest(CliTestCase):
    """`eye slots` — pure formatting once the layout is in hand; nothing here touches tmux."""

    def test_a_missing_navigator_is_announced_only_when_it_is_missing(self):
        self.layout["navigator"] = True
        self.assertEqual(cli.cmd_slots([]), 0)
        self.assertNotIn("no navigator", self.out.getvalue())

        self.out.truncate(0)
        self.out.seek(0)
        self.layout["navigator"] = False
        cli.cmd_slots([])
        self.assertIn("no navigator", self.out.getvalue())

    def test_each_slot_line_names_its_shape(self):
        self.layout = ws.normalise_layout({"slots": [
            {"id": "pinned", "kind": "session", "target": "conductor"},
            {"id": "hop", "kind": "session", "target": "orchard",
             "cycle": ["orchard", "getvect"]},
            {"id": "board", "kind": "command", "command": ["notes-tui"],
             "stack": {"over": "pinned", "size": 40}}]})
        cli.cmd_slots([])
        printed = self.out.getvalue()
        self.assertIn("conductor", printed)
        self.assertIn("cycle: orchard,getvect", printed)
        self.assertIn("stacked: 40% above pinned", printed)


class ConductorLabelTest(unittest.TestCase):
    """`_label_conductor` / `_ensure_conductor` — the argv that stamps the ONE pane the doorbell
    can find across the whole server (CONTRACT: pane options travel with the pane; nothing else
    does after a borrow). Measured defect on 2026-08-19: a stale label on the wrong pane sent 347
    doorbell nudges to the wrong session, so this pins exactly when a label is (and is not) set.
    """

    def setUp(self):
        self.out, self.err = _quiet(self)
        self.calls = []

    def _swap(self, name, value):
        old = getattr(cli, name)
        setattr(cli, name, value)
        self.addCleanup(setattr, cli, name, old)

    def _record(self, argv):
        self.calls.append(list(argv))
        return 0

    def test_label_conductor_stamps_the_role_option_on_the_given_pane(self):
        self._swap("_run", self._record)
        self.assertTrue(cli._label_conductor("%7"))
        self.assertEqual(self.calls,
                         [["tmux", "set-option", "-p", "-t", "%7", "@cc_role", "conductor"]])

    def test_label_conductor_with_no_pane_touches_nothing(self):
        self._swap("_run", self._record)
        self.assertFalse(cli._label_conductor(""))
        self.assertEqual(self.calls, [])

    def test_ensure_conductor_ignores_a_layout_whose_pinned_slot_is_not_the_conductor(self):
        self._swap("_run", self._record)
        self._swap("_session_exists", lambda session: (_ for _ in ()).throw(
            AssertionError("should never be asked")))
        layout = ws.normalise_layout({"slots": [
            {"id": "pinned", "kind": "session", "target": "someone-else"}]})
        self.assertFalse(cli._ensure_conductor(layout))
        self.assertEqual(self.calls, [])

    def test_ensure_conductor_starts_the_session_when_nothing_is_listening(self):
        exists = iter([False, True])
        self._swap("_run", self._record)
        self._swap("_session_exists", lambda session: next(exists))
        self._swap("_conductor_cmd", lambda: "/bin/claude")
        self._swap("_label_conductor", lambda pane: True)
        self._swap("_tmux_out", lambda argv: ["%3"])
        layout = ws.normalise_layout({"slots": [
            {"id": "pinned", "kind": "session", "target": ws.DEFAULT_CONDUCTOR}]})
        self.assertTrue(cli._ensure_conductor(layout))
        self.assertEqual(self.calls, [["tmux", "new-session", "-d", "-s", "conductor", "-c",
                                       os.path.expanduser("~/workspace"), "/bin/claude"]])
        self.assertIn("started the 'conductor' session", self.err.getvalue())

    def test_ensure_conductor_relabels_an_existing_session_only_when_unlabelled(self):
        labelled = []
        self._swap("_run", self._record)
        self._swap("_session_exists", lambda session: True)
        self._swap("_conductor_labelled_anywhere", lambda: False)
        self._swap("_agent_pane", lambda session: "%9")
        self._swap("_label_conductor", lambda pane: labelled.append(pane) or True)
        layout = ws.normalise_layout({"slots": [
            {"id": "pinned", "kind": "session", "target": ws.DEFAULT_CONDUCTOR}]})
        self.assertFalse(cli._ensure_conductor(layout))
        self.assertEqual(labelled, ["%9"])
        self.assertEqual(self.calls, [])   # no new-session: it was already there

    def test_ensure_conductor_leaves_an_already_labelled_session_alone(self):
        labelled = []
        self._swap("_run", self._record)
        self._swap("_session_exists", lambda session: True)
        self._swap("_conductor_labelled_anywhere", lambda: True)
        self._swap("_label_conductor", lambda pane: labelled.append(pane) or True)
        layout = ws.normalise_layout({"slots": [
            {"id": "pinned", "kind": "session", "target": ws.DEFAULT_CONDUCTOR}]})
        self.assertFalse(cli._ensure_conductor(layout))
        self.assertEqual(labelled, [])


class TitlePanesTest(unittest.TestCase):
    """`title_panes` — the border label, so a stray literal path or a truncated basename shows up
    on the operator's screen, not just in a diff."""

    def setUp(self):
        _quiet(self)
        self.calls = []

    def _swap(self, name, value):
        old = getattr(cli, name)
        setattr(cli, name, value)
        self.addCleanup(setattr, cli, name, old)

    def _record(self, argv):
        self.calls.append(list(argv))
        return 0

    def _flat(self):
        return [" ".join(c) for c in self.calls]

    def test_the_navigator_pane_is_labelled_only_when_one_exists_beyond_the_slots(self):
        self._swap("_run", self._record)
        self._swap("_slot_pane", lambda layout, session, sid: "")
        layout = ws.normalise_layout({"slots": [{"id": "a", "kind": "session"}]})

        self._swap("pane_ids", lambda session: ["%0", "%1"])   # navigator + one slot
        cli.title_panes(layout, "wsx")
        self.assertTrue(any("navigator" in f for f in self._flat()))

        self.calls = []
        self._swap("pane_ids", lambda session: ["%1"])          # exactly one pane per slot
        cli.title_panes(layout, "wsx")
        self.assertFalse(any("navigator" in f for f in self._flat()))

    def test_a_command_slot_is_labelled_with_its_binarys_basename_not_the_full_path(self):
        self._swap("_run", self._record)
        self._swap("pane_ids", lambda session: ["%1"])
        self._swap("_slot_pane", lambda layout, session, sid: "%1" if sid == "board" else "")
        layout = ws.normalise_layout({"slots": [
            {"id": "board", "kind": "command", "command": ["/usr/local/bin/notes-tui"]}]})
        cli.title_panes(layout, "wsx")
        self.assertIn(["tmux", "set-option", "-p", "-t", "%1", "@perch-label",
                       "board: notes-tui"], self.calls)

    def test_a_session_slot_falls_back_to_its_own_id_with_no_target_yet(self):
        self._swap("_run", self._record)
        self._swap("pane_ids", lambda session: ["%1"])
        self._swap("_slot_pane", lambda layout, session, sid: "%1" if sid == "hop" else "")
        layout = ws.normalise_layout({"slots": [{"id": "hop", "kind": "session", "target": ""}]})
        cli.title_panes(layout, "wsx")
        self.assertIn(["tmux", "set-option", "-p", "-t", "%1", "@perch-label", "hop"], self.calls)


if __name__ == "__main__":
    unittest.main()


class LegacyPerchNamespaceTest(CliTestCase):
    """A pane stamped by an OLDER eye must still be resolvable and releasable.

    THIS IS THE MIGRATION'S WHOLE POINT AND IT IS WHY THE RENAME WAITED. The `@perch-*` pane
    options are not text in a file — they are stamped on panes that are borrowed RIGHT NOW, and
    they are the only record of where a conversation came from. A build that reads only the new
    names meets a pane borrowed by the previous build, finds no provenance, decides it is not one
    of ours, and leaves somebody's live session in a workspace it cannot be sent home from.
    CONTRACT §2 calls that the unrecoverable failure, so it gets a test rather than care.
    """

    def _pane_with(self, options):
        """Fake tmux: `show-options -p -t <pane> -v <name>` answers from `options`."""
        def out(argv):
            if argv[:2] == ["show-options", "-p"] and "-v" in argv:
                return [options.get(argv[argv.index("-v") + 1], "")]
            return []
        self._swap(cli, "_tmux_out", out)

    def test_a_pane_stamped_only_by_the_old_name_is_still_recognised_as_ours(self):
        self._pane_with({"@perch-home-session": "orchard",
                         "@perch-home-window": "agent",
                         "@perch-home-index": "1"})
        self.assertEqual(cli._pane_home("%9"), ("orchard", "agent", "1"))

    def test_the_new_name_wins_when_a_pane_carries_both(self):
        self._pane_with({"@perch-home-session": "stale",
                         "@mindseye-home-session": "orchard",
                         "@mindseye-home-window": "agent",
                         "@mindseye-home-index": "1"})
        self.assertEqual(cli._pane_home("%9"), ("orchard", "agent", "1"))

    def test_releasing_clears_BOTH_namespaces(self):
        # Leaving either set makes the pane look borrowed forever: `release_all` tries to move it
        # again and anything reading provenance is told a session is in a workspace that is gone.
        self._pane_with({"@perch-home-session": "orchard",
                         "@perch-home-window": "agent",
                         "@perch-home-index": "1"})
        calls = []
        self._swap(cli, "_run", lambda argv: calls.append(list(argv)) or 0)
        self.assertTrue(cli._release("%9"))
        unset = {c[-1] for c in calls if "-u" in c}
        self.assertIn("@perch-home-session", unset)
        self.assertIn("@mindseye-home-session", unset)


class BoundVerbsReachTheBinaryTest(unittest.TestCase):
    """Every verb the workspace binds a KEY to must be a verb the `eye` binary ACCEPTS.

    This is the test that was missing, and the gap it left cost two chords on every platform.
    `cli.cmd_focus` existed, `cli.main` dispatched it and `cli.USAGE` advertised it — but
    `bin/eye`, the actual front door, had `focus` missing from its passthrough tuple, so
    `eye focus pinned` exited 2 with a usage dump. `workspace.build_commands` binds exactly that
    string through `run-shell`, which discards stderr, so the key fired and nothing happened,
    identically on tmux and psmux.

    Every existing test was on the right side of the seam to miss it: `test_workspace` asserts
    what gets BOUND, `test_cli` asserts what `cli` DOES, and nothing joined the two across the
    launcher. So this walks the real bindings, extracts the verb each one invokes, and checks the
    launcher against them — no hardcoded list, because a hardcoded list is the thing that drifted.
    """

    @staticmethod
    def _launcher():
        """`bin/eye` imported as a module. It has no `.py` extension, being an installed binary."""
        import importlib.util
        path = os.path.join(REPO_ROOT, "bin", "eye")
        spec = importlib.util.spec_from_loader(
            "eye_launcher", importlib.machinery.SourceFileLoader("eye_launcher", path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _bound_verbs(shell="posix"):
        """The verb each key binding invokes, read out of the argv the workspace really emits."""
        import base64
        import re
        layout = ws.normalise_layout({"session": "wsx", "slots": [
            {"id": "pinned", "kind": "session", "target": "a"},
            {"id": "hop", "kind": "session", "target": "b"},
            {"id": "board", "kind": "command", "command": ["top"],
             "stack": {"over": "hop", "size": 40}}]})
        marker = "/bin/eye" if shell == "posix" else r"C:\bin\eye.cmd"
        verbs = set()
        for command in ws.build_commands(layout, fab_bin=marker, operator_prefix="C-a",
                                         local_node="laptop", shell=shell):
            if command[1] != "bind-key":
                continue
            text = " ".join(command)
            # On Windows the invocation is a base64 utf-16le payload, so the verb is not visible
            # in the argv at all. Decode it rather than assert against the encoding.
            for payload in re.findall(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", text):
                try:
                    text += " " + base64.b64decode(payload).decode("utf-16le")
                except Exception:               # pragma: no cover - a malformed payload
                    pass
            found = re.search(re.escape(marker) + r"'?\s+'?([a-z-]+)", text)
            if found:
                verbs.add(found.group(1))
        return verbs

    def test_the_bindings_invoke_the_verbs_we_think_they_do(self):
        """Guards the extraction itself: if this drifts, the assertions below go quietly vacuous."""
        self.assertEqual({"hop", "pick", "focus"}, self._bound_verbs("posix"))

    def test_every_bound_verb_is_accepted_by_the_launcher(self):
        launcher = self._launcher()
        accepted = set(launcher.PASSTHROUGH_VERBS) | set(launcher.ALIASES)
        for verb in self._bound_verbs("posix"):
            self.assertIn(verb, accepted,
                          "the workspace binds a key to `eye %s`, which the binary refuses" % verb)

    def test_psmux_binds_nothing_so_there_is_nothing_to_check(self):
        """On psmux eye emits no bindings at all — `workspace.KEY_TABLE_SHELLS` carries the
        keystroke measurement that forced it. Asserted here rather than left implicit, because
        this test's whole value is the join between "what is bound" and "what the binary takes",
        and a silently empty left-hand side would make it pass while checking nothing.

        The verbs still have to be REACHABLE on Windows — that is what the operator's
        `~/.tmux.conf` calls, and `test_every_bound_verb_is_accepted_by_the_launcher` plus
        `test_every_passthrough_verb_actually_exists_in_cli` between them cover that, since the
        config invokes the same `eye <verb>` strings through the same front door.
        """
        self.assertEqual(set(), self._bound_verbs("powershell"))
        launcher = self._launcher()
        accepted = set(launcher.PASSTHROUGH_VERBS) | set(launcher.ALIASES)
        for verb in ("hop", "pick", "focus"):
            self.assertIn(verb, accepted,
                          "the Windows config in docs/KEYS.md runs `eye %s`" % verb)

    def test_every_passthrough_verb_actually_exists_in_cli(self):
        """The other direction: the launcher must not advertise a verb `cli` cannot dispatch.

        Read STATICALLY out of `cli.main`'s dispatch rather than by calling it. Executing these
        verbs to find out would build a workspace and write the operator's real layout — this
        file's header forbids exactly that, and a test that tears down someone's live panes to
        prove a verb is spelled right would be a worse bug than the one it is guarding.
        """
        import inspect
        dispatch = inspect.getsource(cli.main)
        for verb in self._launcher().PASSTHROUGH_VERBS:
            self.assertIn('verb == "%s"' % verb, dispatch,
                          "the binary forwards `eye %s` but cli.main never dispatches it" % verb)

    def test_focus_is_the_regression_and_is_named(self):
        launcher = self._launcher()
        self.assertIn("focus", launcher.PASSTHROUGH_VERBS)
        self.assertIn("focus", launcher.USAGE)


if __name__ == "__main__":
    unittest.main()


class IndexedRowsTest(unittest.TestCase):
    """`stem-sessions --json` first: the bus-folded index, local if this machine folds one,
    else the fleet host's over ssh -- in place of the ~16s `fab sessions` round trip."""

    DOC = ('{"schema": "sessions-index/1", "sessions": ['
           '{"id": "host-b/media-tool", "name": "media-tool", "runner": "host-b", '
           '"state": "started", "live": "believed", "project": "tv"}], '
           '"snoozed": ["recyclarr", "scroller"]}')

    SS = "/opt/bin/stem-sessions"

    def _swap_capture(self, answers, which=None):
        calls = []
        saved = (cli._capture, cli.shutil.which)

        def fake(argv, timeout):
            calls.append(argv)
            return answers.pop(0)
        cli._capture = fake
        # `stem-sessions` is resolved through `shutil.which`; pinned so the host's PATH is moot.
        cli.shutil.which = which or (lambda name: self.SS if name == "stem-sessions" else None)
        self.addCleanup(lambda: (setattr(cli, "_capture", saved[0]),
                                 setattr(cli.shutil, "which", saved[1])))
        return calls

    def test_the_index_row_prefers_the_pane_class_over_the_lifecycle_word(self):
        """`pane` (prompt-idle, working, dialog...) says what a session is DOING; `started` only
        that it began. A row with no pane class keeps the lifecycle word."""
        doc = ('{"schema": "sessions-index/1", "sessions": ['
               '{"id": "n/a", "name": "a", "runner": "n", "state": "started", "live": "confirmed", '
               '"pane": "prompt-idle"}, '
               '{"id": "n/b", "name": "b", "runner": "n", "state": "started", "live": "believed", '
               '"pane": ""}], "snoozed": []}')
        self._swap_capture([doc])
        rows, _ = cli._indexed_rows("")
        self.assertEqual({"a": "prompt-idle", "b": "started"},
                         dict((r["name"], r["state"]) for r in rows))

    def test_a_local_index_answers_without_ssh(self):
        calls = self._swap_capture([self.DOC])
        rows, snoozed = cli._indexed_rows("alice@falcon")
        self.assertEqual([(r["name"], r["node"], r["project"]) for r in rows],
                         [("media-tool", "host-b", "tv")])
        # the snoozed names ride in the same payload (brainstem's stem-sessions --json)
        self.assertEqual(snoozed, frozenset({"recyclarr", "scroller"}))
        self.assertEqual(calls, [[self.SS, "--json"]])

    def test_no_local_index_reads_the_fleet_host_over_ssh(self):
        calls = self._swap_capture([None, self.DOC])
        rows, snoozed = cli._indexed_rows("alice@falcon")
        self.assertEqual([r["name"] for r in rows], ["media-tool"])
        self.assertEqual(snoozed, frozenset({"recyclarr", "scroller"}))
        self.assertEqual(calls[0], [self.SS, "--json"])
        self.assertEqual(calls[1][0], "ssh")
        self.assertEqual(calls[1][-2], "alice@falcon")
        self.assertIn("stem-sessions --json", calls[1][-1])

    def test_the_fast_path_hides_snoozed_sessions_unless_all(self):
        # host-b's picker answers from stem-sessions --json, not fab, so project snooze's
        # Hop hiding has to ride that payload: the names come back with the rows, and the
        # picker drops them unless --all.
        self._swap_capture([self.DOC.replace('"name": "media-tool"', '"name": "scroller"')])
        rows, snoozed = cli._fabric_payload_rows({"fleet": "alice@falcon"})
        self.assertEqual([r["name"] for r in rows], ["scroller"])
        self.assertEqual(snoozed, frozenset({"recyclarr", "scroller"}))
        self.assertEqual(ws.without_snoozed(rows, snoozed), [])
        self.assertEqual([r["name"] for r in ws.without_snoozed(rows, snoozed, True)],
                         ["scroller"])

    def test_empty_or_unparseable_is_None_so_the_caller_falls_back(self):
        for local in (None, "not json", '{"sessions": []}'):
            answers = [None, None] if local is None else [local]
            self._swap_capture(answers)
            self.assertIsNone(cli._indexed_rows("alice@falcon"))

    def test_windows_finds_the_cmd_shim_before_falling_back_to_ssh(self):
        # Windows installs `stem-sessions.cmd`; by the bare name the local index was never read
        # and every pick paid the ssh to the conductor (the B1 baseline).
        shim = r"C:\Users\you\.local\bin\stem-sessions.cmd"
        calls = self._swap_capture([self.DOC], which=lambda name: (
            shim if name == "stem-sessions.cmd" else None))
        rows, _ = cli._indexed_rows("alice@falcon")
        self.assertEqual([r["name"] for r in rows], ["media-tool"])
        self.assertEqual(calls, [[shim, "--json"]])

    def test_no_local_stem_sessions_goes_straight_to_the_fleet_host(self):
        calls = self._swap_capture([self.DOC], which=lambda name: None)
        self.assertEqual([r["name"] for r in cli._indexed_rows("alice@falcon")[0]],
                         ["media-tool"])
        self.assertEqual([c[0] for c in calls], ["ssh"])

    def test_live_and_source_ride_through_to_the_rows(self):
        self._swap_capture([self.DOC.replace('"live": "believed"',
                                             '"live": "confirmed", "source": "bus"')])
        row = cli._indexed_rows("")[0][0]
        self.assertEqual((row["live"], row["index_source"], row["agent"]),
                         ("confirmed", "bus", ""))

    def test_no_fleet_means_local_only_no_ssh(self):
        calls = self._swap_capture([None])
        self.assertIsNone(cli._indexed_rows(""))
        self.assertEqual(calls, [[self.SS, "--json"]])

    def test_fabric_pick_rows_returns_the_index_before_the_slow_path(self):
        calls = self._swap_capture([self.DOC])
        rows = cli._fabric_pick_rows({"fleet": "alice@falcon"})
        self.assertEqual([r["name"] for r in rows], ["media-tool"])
        self.assertEqual(calls, [[self.SS, "--json"]])


class FleetRowsTest(unittest.TestCase):
    """`layout["fleet"]`: one ssh round trip to the host whose `fab` sees the whole fleet."""

    FAB = ('{"rows": [{"id": "falcon/maple", "cells": {"NAME": "maple", "RUNNER": "falcon", '
           '"STATE": "refused"}}, {"id": "falcon/proof", "cells": {"NAME": "proof", '
           '"RUNNER": "falcon", "STATE": "refused"}}]}')

    def _swap_capture(self, answers):
        calls = []
        saved = cli._capture
        # These pin the ssh/fab fallback path, so the index must have nothing to say.
        saved_idx = cli._indexed_rows
        cli._indexed_rows = lambda fleet="": None
        self.addCleanup(lambda: setattr(cli, "_indexed_rows", saved_idx))

        def fake(argv, timeout):
            calls.append(argv)
            return answers.pop(0)
        cli._capture = fake
        self.addCleanup(lambda: setattr(cli, "_capture", saved))
        return calls

    def test_tmux_on_the_fleet_host_outranks_a_dead_bus_record(self):
        out = self.FAB + "\n\x1e\nfalcon\n\x1e\nmaple\nbrainstem\n"
        self._swap_capture([out])
        rows = ws.merge_sessions([], cli._fabric_pick_rows({"fleet": "falcon"}),
                                 local_node="laptop")
        self.assertEqual(sorted(r["name"] for r in rows), ["brainstem", "maple"])
        self.assertTrue(all(r["node"] == "falcon" for r in rows))

    def test_an_unreachable_fleet_falls_back_to_the_local_fab(self):
        _quiet(self)
        calls = self._swap_capture([None, None, '{"rows": []}'])
        self.assertEqual(cli._fabric_pick_rows({"fleet": "falcon"}), [])
        self.assertEqual([c[0] for c in calls[:2]], ["ssh", "ssh"])
        self.assertNotEqual(calls[2][0], "ssh")

    def test_a_first_connect_that_is_lost_is_retried_once(self):
        """host-b -> falcon: the first connect after idle times out, the next takes 0.3s."""
        calls = self._swap_capture([None, '{"rows": []}\n\x1e\nfalcon\n\x1e\nbrainstem\n'])
        rows = cli._fabric_pick_rows({"fleet": "falcon"})
        self.assertEqual([r["name"] for r in rows], ["brainstem"])
        self.assertEqual(len(calls), 2)

    def test_snoozed_sessions_are_hidden_unless_all(self):
        # brainstem's project snooze: the fleet's fab lists the snoozed names at the top level,
        # and the picker drops those names from EVERY source (most are plain tmux sessions)
        doc = json.loads(self.FAB)
        doc["snoozed"] = ["brainstem", "recyclarr"]
        out = json.dumps(doc) + "\n\x1e\nfalcon\n\x1e\nmaple\nbrainstem\nrecyclarr\n"
        self._swap_capture([out])
        rows, snoozed = cli._fabric_payload_rows({"fleet": "falcon"})
        self.assertEqual(snoozed, frozenset({"brainstem", "recyclarr"}))
        merged = ws.merge_sessions([{"name": "recyclarr", "node": "laptop"}], rows,
                                   local_node="laptop")
        kept = ws.without_snoozed(merged, snoozed)
        self.assertEqual(sorted(r["name"] for r in kept), ["maple"])
        self.assertEqual(len(ws.without_snoozed(merged, snoozed, show_all=True)), len(merged))
        self.assertEqual(ws.snoozed_names({"snoozed": ["x", 3, ""]}), frozenset({"x"}))
        self.assertEqual(ws.snoozed_names(None), frozenset())
        self.assertEqual(ws.without_snoozed(merged, frozenset()), merged)

    def test_the_picker_itself_drops_snoozed_names_and_all_brings_them_back(self):
        saved = (cli._fabric_payload_rows, cli._local_pick_rows, cli._borrowed_map)
        self.addCleanup(lambda: (setattr(cli, "_fabric_payload_rows", saved[0]),
                                 setattr(cli, "_local_pick_rows", saved[1]),
                                 setattr(cli, "_borrowed_map", saved[2])))
        cli._fabric_payload_rows = lambda layout=None: (
            [{"name": "maple", "live": "confirmed"}, {"name": "recyclarr", "live": "confirmed"}],
            frozenset({"recyclarr", "shelf"}))
        cli._local_pick_rows = lambda: [{"name": "shelf", "agent": "claude"},
                                        {"name": "notes", "agent": "claude"}]
        cli._borrowed_map = lambda layout, session: {}
        names = sorted(r["name"] for r in cli._pick_rows({}))
        self.assertEqual(names, ["maple", "notes"])
        names = sorted(r["name"] for r in cli._pick_rows({}, show_all=True))
        self.assertEqual(names, ["maple", "notes", "recyclarr", "shelf"])

    def test_no_fleet_means_this_machines_fab_only(self):
        calls = self._swap_capture(['{"rows": []}'])
        cli._fabric_pick_rows({})
        self.assertEqual(len(calls), 1)
        self.assertNotEqual(calls[0][0], "ssh")


class PickSwitchTest(unittest.TestCase):
    """`eye pick --switch`: choosing a row goes there instead of repointing a panel."""

    REMOTE = {"name": "operator-b", "node": "falcon", "remote": True, "socket": ""}
    LOCAL = {"name": "chess", "node": "laptop", "remote": False, "socket": ""}

    def _swap(self, chosen, exists=False, shell="posix"):
        from mindseye import pick as pick_mod
        runs = []
        saved = (cli._pick_rows, cli._run, cli._session_exists, cli._host_for,
                 cli.observe_mod.local_node_name, pick_mod.choose, cli._shell_kind,
                 cli.pane_ids, cli._which)
        cli._pick_rows = lambda layout, switch=False, show_all=False: [chosen]
        cli._run = lambda argv: runs.append(argv) or 0
        cli._session_exists = lambda name: exists
        cli._host_for = lambda node: "10.0.0.9"
        cli.observe_mod.local_node_name = lambda: "laptop"
        pick_mod.choose = lambda rows, line, **kw: rows[0]
        cli._shell_kind = lambda: shell
        cli.pane_ids = lambda session: ["%9"]
        cli._which = lambda name: "C:\\OpenSSH\\%s.exe" % name

        def restore():
            (cli._pick_rows, cli._run, cli._session_exists, cli._host_for,
             cli.observe_mod.local_node_name, pick_mod.choose, cli._shell_kind,
             cli.pane_ids, cli._which) = saved
        self.addCleanup(restore)
        return runs

    def test_a_local_row_is_switch_client_as_ccs_does(self):
        runs = self._swap(self.LOCAL)
        self.assertEqual(cli._pick_switch({}, False), 0)
        self.assertEqual(runs, [["tmux", "switch-client", "-t", "=chess"]])

    def test_a_remote_row_opens_its_own_session_over_ssh_and_switches_to_it(self):
        runs = self._swap(self.REMOTE)
        self.assertEqual(cli._pick_switch({}, False), 0)
        new, opt, switch = runs
        self.assertEqual(new[:6], ["tmux", "new-session", "-d", "-s", "operator-b@falcon", "sh"])
        import shlex
        remote = ws.REMOTE_TMUX_PATH + " tmux attach -t '=operator-b'"
        self.assertIn("-t -- 10.0.0.9 " + shlex.quote(remote), new[-1])
        self.assertIn("ServerAliveInterval=15", new[-1])
        # set-option takes a PANE target: `=name` alone matches window names and finds nothing.
        self.assertEqual(opt, ["tmux", "set-option", "-t", "=operator-b@falcon:",
                               "detach-on-destroy", "previous"])
        self.assertEqual(switch, ["tmux", "switch-client", "-t", "=operator-b@falcon"])

    def test_choosing_it_again_re_enters_rather_than_opening_a_second_ssh(self):
        runs = self._swap(self.REMOTE, exists=True)
        cli._pick_switch({}, False)
        self.assertEqual(runs, [["tmux", "switch-client", "-t", "=operator-b@falcon"]])

    @staticmethod
    def _decoded(argv):
        import base64
        return base64.b64decode(argv[-1]).decode("utf-16le")

    def test_on_psmux_a_remote_row_is_a_bare_session_respawned_with_the_ssh(self):
        """psmux runs no command given to new-session and has no detach-on-destroy (measured)."""
        runs = self._swap(self.REMOTE, shell="powershell")
        self.assertEqual(cli._pick_switch({}, False, origin="eye"), 0)
        new, respawn, switch = runs
        self.assertEqual(new, ["tmux", "new-session", "-d", "-s", "operator-b@falcon"])
        self.assertEqual(respawn[:6], ["tmux", "respawn-pane", "-k", "-t", "=operator-b@falcon:", "--"])
        script = self._decoded(respawn)
        remote = ws.REMOTE_TMUX_PATH + " tmux attach -t '=operator-b'"
        self.assertIn("'-t' '--' '10.0.0.9' " + ws._psq(remote), script)
        self.assertIn("& 'C:\\OpenSSH\\ssh.exe' '-o' 'ServerAliveInterval=15'", script)
        self.assertFalse([r for r in runs if "detach-on-destroy" in r])
        self.assertEqual(switch, ["tmux", "switch-client", "-t", "=operator-b@falcon"])

    def test_on_psmux_the_jump_pane_switches_the_client_BACK_when_the_ssh_ends(self):
        runs = self._swap(self.REMOTE, shell="powershell")
        cli._pick_switch({}, False, origin="eye")
        script = self._decoded(runs[1])
        self.assertTrue(script.endswith("& tmux switch-client -t '=eye'"))
        # A failed ssh holds the pane on its error first, instead of vanishing.
        self.assertIn("Read-Host", script)
        self.assertLess(script.index("ssh.exe"), script.index("switch-client"))

    def test_on_psmux_with_no_origin_there_is_nothing_to_switch_back_to(self):
        runs = self._swap(self.REMOTE, shell="powershell")
        cli._pick_switch({}, False, origin="")
        self.assertNotIn("switch-client", self._decoded(runs[1]))

    def test_on_psmux_choosing_it_again_re_enters(self):
        runs = self._swap(self.REMOTE, exists=True, shell="powershell")
        cli._pick_switch({}, False, origin="eye")
        self.assertEqual(runs, [["tmux", "switch-client", "-t", "=operator-b@falcon"]])


class PickSwitchPaneTest(unittest.TestCase):
    """`eye pick --switch --pane`: what the psmux `prefix j` binding runs."""

    def _swap(self, current="scroller", slots=()):
        calls = []
        saved = (ws.read_layout, cli._pick_in_pane, cli._key_session, cli._eye_bin)
        ws.read_layout = lambda path=None: {"session": "eye", "slots": list(slots)}
        cli._pick_in_pane = lambda layout, sid, session="", argv=None, show_all=False: \
            (calls.append((sid, session, argv)) if sid else calls.append((session, argv))) or 0
        cli._key_session = lambda: current
        cli._eye_bin = lambda: "eye"

        def restore():
            (ws.read_layout, cli._pick_in_pane, cli._key_session, cli._eye_bin) = saved
        self.addCleanup(restore)
        return calls

    def test_the_picker_opens_in_the_session_the_key_was_pressed_in(self):
        """Not the workspace: on psmux switch-client only works from inside the client's own
        session, and prefix j is bound in every session."""
        calls = self._swap(current="scroller")
        self.assertEqual(cli.cmd_pick(["--switch", "--pane"]), 0)
        self.assertEqual(calls, [("scroller", ["eye", "pick", "--switch", "--from", "scroller"])])

    HOP = {"id": "hop", "kind": "session", "target": "", "cycle": []}

    def test_INSIDE_the_workspace_prefix_j_repoints_the_hop_panel(self):
        """alice, 2026-10-02: picking "goes full screen with it instead of changing the jump
        panel". In the workspace the panel picker runs, exactly as `eye pick hop` does."""
        calls = self._swap(current="eye", slots=[self.HOP])
        self.assertEqual(cli.cmd_pick(["--switch", "--pane"]), 0)
        self.assertEqual(calls, [("hop", "", None)])

    def test_outside_the_workspace_it_still_jumps_full_screen(self):
        calls = self._swap(current="scroller", slots=[self.HOP])
        cli.cmd_pick(["--switch", "--pane"])
        self.assertEqual(calls, [("scroller", ["eye", "pick", "--switch", "--from", "scroller"])])

    def test_a_workspace_with_no_hop_panel_falls_back_to_the_jump(self):
        calls = self._swap(current="eye", slots=[])
        cli.cmd_pick(["--switch", "--pane"])
        self.assertEqual(calls, [("eye", ["eye", "pick", "--switch", "--from", "eye"])])

    def test_no_current_session_is_a_refusal_not_a_pane_in_the_wrong_place(self):
        _quiet(self)
        calls = self._swap(current="")
        self.assertEqual(cli.cmd_pick(["--switch", "--pane"]), 1)
        self.assertEqual(calls, [])


class PickInPaneSplitCaptureTest(CliTestCase):
    """`_pick_in_pane` takes the pane id the split REPORTS (`-P -F`), never a before/after
    diff: psmux builds the pane on its command queue and a `run-shell` caller's `list-panes`
    races it, so the diff saw nothing and refused though the pane existed (eye, 2026-10-20)."""

    def setUp(self):
        super().setUp()
        self.respawned = []
        self._swap(cli, "_eye_bin", lambda: "eye")
        self._swap(cli, "_run", lambda argv: 0)
        self._swap(ws, "pick_pane_respawn",
                   lambda target, argv, shell="posix":
                   self.respawned.append(target) or ["tmux", "respawn-pane", "-t", target])
        self._swap(ws, "zoom_pane_command", lambda target: ["tmux", "display-message"])

    def test_it_uses_the_pane_the_split_reported(self):
        self._swap(cli, "_run_out", lambda argv: (0, ["%26 eye 0.3"]))
        # A before/after diff would see no new pane here and refuse; the reported id must win.
        self._swap(cli, "pane_ids", lambda session: ["%1", "%3", "%4"])
        self.assertEqual(cli._pick_in_pane(self.layout, "hop", session="eye"), 0)
        self.assertEqual(self.respawned, ["=eye:0.3"])
        self.assertEqual(self.err.getvalue(), "")

    def test_the_reported_session_wins_over_the_one_asked_for(self):
        self._swap(cli, "_run_out", lambda argv: (0, ["%9 scroller 1.2"]))
        self._swap(cli, "pane_ids", lambda session: ["%1"])
        self.assertEqual(cli._pick_in_pane(self.layout, "hop", session="eye"), 0)
        self.assertEqual(self.respawned, ["=scroller:1.2"])

    def test_it_falls_back_to_the_diff_when_the_split_reports_nothing(self):
        self._swap(cli, "_run_out", lambda argv: (0, []))
        seen = {"n": 0}

        def fake_ids(session):
            seen["n"] += 1
            return ["%1"] if seen["n"] == 1 else ["%1", "%9"]
        self._swap(cli, "pane_ids", fake_ids)
        self._swap(cli, "_qualified_pane", lambda session, pane: "=%s:%s" % (session, pane))
        self.assertEqual(cli._pick_in_pane(self.layout, "hop", session="eye"), 0)
        self.assertEqual(self.respawned, ["=eye:%9"])

    def test_nothing_reported_and_nothing_new_is_still_refused(self):
        self._swap(cli, "_run_out", lambda argv: (0, []))
        self._swap(cli, "pane_ids", lambda session: ["%1"])
        self.assertEqual(cli._pick_in_pane(self.layout, "hop", session="eye"), 1)
        self.assertIn("picker pane was not created", self.err.getvalue())


class SwitchRowsTest(unittest.TestCase):
    """The jump list includes the workspace and folds earlier jump sessions into their rows."""

    def _swap(self, local, fabric):
        saved = (cli._local_pick_rows, cli._fabric_payload_rows, cli._borrowed_map,
                 cli.observe_mod.local_node_name, cli._host_for)
        cli._local_pick_rows = lambda: local
        cli._fabric_payload_rows = lambda layout=None: (fabric, frozenset())
        cli._borrowed_map = lambda layout, session: {}
        cli.observe_mod.local_node_name = lambda: "host-b"
        cli._host_for = lambda node: "h" if node == "falcon" else ""

        def restore():
            (cli._local_pick_rows, cli._fabric_payload_rows, cli._borrowed_map,
             cli.observe_mod.local_node_name, cli._host_for) = saved
        self.addCleanup(restore)

    def test_the_workspace_is_a_jump_destination_but_not_a_panel_choice(self):
        # `eye` is a shell session; the live-agent filter still keeps it as the way back.
        self._swap([{"name": "eye", "agent": "shell"}, {"name": "scroller", "agent": "claude"}],
                   [])
        layout = {"session": "eye"}
        self.assertEqual([r["name"] for r in cli._pick_rows(layout, switch=True)],
                         ["scroller", "eye"])
        self.assertEqual([r["name"] for r in cli._pick_rows(layout)], ["scroller"])

    def test_a_jump_session_is_folded_into_the_remote_row_it_stands_for(self):
        self._swap([{"name": "maple@falcon", "agent": "claude"},
                    {"name": "scroller", "agent": "claude"}],
                   [{"name": "maple", "node": "falcon", "live": "confirmed"}])
        names = [(r["name"], r.get("remote")) for r in cli._pick_rows({}, switch=True)]
        self.assertEqual(names, [("scroller", False), ("maple", True)])


class LiveAgentHopListTest(unittest.TestCase):
    """B1: by default the hop list is the LIVE AGENT sessions — the same rows on posix and on
    Windows for the same fleet — and `--all` shows the rest.

    The fleet is one index payload (`stem-sessions --json` on host-b) plus this machine's
    tmux. What differs by platform is the observer: on posix it walks `ps` and names the agent,
    on Windows it has no `ps` and calls every pane a `shell`. The real `_local_pick_rows`,
    `_indexed_rows` and merge run; only their subprocess seams are swapped."""

    INDEX = {"schema": "sessions-index/1", "snoozed": [], "sessions": [
        # this machine's own tmux, folded in by stem-sessions (fold_local): confirmed
        {"id": "host-b/scroller", "name": "scroller", "runner": "host-b",
         "live": "confirmed", "source": "bus"},
        # a gb session a reconcile found running
        {"id": "falcon/operator-b", "name": "operator-b", "runner": "falcon", "live": "confirmed",
         "source": "bus", "kind": "pinned"},
        # started on the bus, never confirmed: a claim
        {"id": "falcon/old-pilot", "name": "old-pilot", "runner": "falcon",
         "live": "believed", "source": "bus"},
        # a reconcile looked and did not find it
        {"id": "falcon/crashed", "name": "crashed", "runner": "falcon",
         "live": "unconfirmed-gone", "source": "bus"},
        # known only by what it said on the bus in the last 24 h (_stem_sessions ACTIVITY_WINDOW)
        {"id": "laptop/chatter", "name": "chatter", "runner": "laptop", "live": "believed",
         "source": "activity"}]}

    def _rows(self, os_name, show_all=False):
        import collections
        from unittest import mock
        Obs = collections.namedtuple("Obs", "target name node agent project state socket")
        agent = "shell" if os_name == "nt" else "claude"     # Windows: no `ps` to walk
        observed = [Obs("scroller", "scroller", "host-b", agent, "", "running", ""),
                    Obs("eye", "eye", "host-b", "shell", "", "running", "")]
        which = {"posix": {"stem-sessions": "/home/you/.local/bin/stem-sessions"},
                 "nt": {"stem-sessions.cmd": r"C:\Users\you\.local\bin\stem-sessions.cmd"}}
        ran = []

        def capture(argv, timeout):
            ran.append(argv)
            return json.dumps(self.INDEX) if argv[0] != "ssh" else None
        with mock.patch.object(cli.os, "name", os_name), \
                mock.patch.object(cli.shutil, "which", which[os_name].get), \
                mock.patch.object(cli, "_capture", capture), \
                mock.patch.object(cli, "_observed", lambda: observed), \
                mock.patch.object(cli, "_borrowed_map", lambda layout, session: {}), \
                mock.patch.object(cli, "_host_for", lambda node: node), \
                mock.patch.object(cli.observe_mod, "local_node_name", lambda: "host-b"):
            rows = cli._pick_rows({"session": "eye", "fleet": "alice@falcon"},
                                  show_all=show_all)
        self.assertNotIn("ssh", [a[0] for a in ran], "the local index answers on both")
        return [(r["name"], r["node"]) for r in rows]

    def test_the_same_live_agent_rows_on_posix_and_windows(self):
        want = [("scroller", "host-b"), ("operator-b", "falcon")]
        self.assertEqual(self._rows("posix"), want)
        self.assertEqual(self._rows("nt"), want)

    def test_the_default_is_no_longer_than_the_live_agents_and_all_shows_the_rest(self):
        for os_name in ("posix", "nt"):
            everything = self._rows(os_name, show_all=True)
            self.assertEqual(sorted(n for n, _ in everything),
                             ["chatter", "crashed", "old-pilot", "operator-b", "scroller"])
            self.assertLessEqual(len(self._rows(os_name)), 2)


class FleetHostsTest(unittest.TestCase):
    """The fleet host's inventory fills addresses this machine's inventory lacks."""

    def test_inventory_lines_become_targets_with_the_fleets_user_as_default(self):
        """`name<TAB>ssh label<TAB>user`: the label, else the node name; never a `host=`."""
        hosts = cli._fleet_hosts("laptop\t\t\nfalcon\talice@falcon.example\tbob\n"
                                 "mac\tmac.example\tcm\n\t\t\n", "alice@192.0.2.13")
        self.assertEqual(hosts, {"laptop": "alice@laptop",
                                 "falcon": "alice@falcon.example", "mac": "cm@mac.example"})

    def test_the_fourth_section_of_the_round_trip_fills_the_fallback(self):
        self._isolate()
        cli._capture = lambda argv, timeout: ('{"rows": []}\n\x1e\nfalcon\n\x1e\nconductor\n'
                                              '\x1e\nlaptop\tlaptop.example\t\n')
        cli._fleet_rows("alice@192.0.2.13")
        self.assertEqual(cli._host_for("laptop"), "alice@laptop.example")
        self.assertEqual(cli._host_for("nowhere"), "")

    def test_a_LATER_process_finds_the_address_on_disk(self):
        """The panel picker learns the address; `eye repoint hop` runs in a new process."""
        self._isolate()
        cli._capture = lambda argv, timeout: ('{"rows": []}\n\x1e\nfalcon\n\x1e\n\n'
                                              '\x1e\nlaptop\tlaptop.example\t\n')
        cli._fleet_rows("alice@192.0.2.13")
        cli._FLEET_HOSTS.clear()                    # what a fresh process starts with
        self.assertEqual(cli._host_for("laptop"), "alice@laptop.example")

    def _isolate(self):
        """Never the operator's real state home: the hosts file goes to a temp dir."""
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        saved = (cli._capture, dict(cli._FLEET_HOSTS), cli.skein.host_for,
                 cli._fleet_hosts_path)
        saved_problem = cli.skein.ssh_problem
        cli.skein.host_for = lambda node: ""
        cli.skein.ssh_problem = lambda node: ""
        cli._fleet_hosts_path = lambda: os.path.join(tmp, cli.FLEET_HOSTS_FILENAME)

        def restore():
            cli._capture, hosts, cli.skein.host_for, cli._fleet_hosts_path = saved
            cli.skein.ssh_problem = saved_problem
            cli._FLEET_HOSTS.clear()
            cli._FLEET_HOSTS.update(hosts)
            shutil.rmtree(tmp, ignore_errors=True)
        self.addCleanup(restore)

    def test_the_round_trip_asks_for_the_inventory_last(self):
        script = cli._fleet_argv("falcon")[-1]
        self.assertIn("galaxybrain.labels", script)
        self.assertGreater(script.index("galaxybrain.labels"), script.index("tmux list-sessions"))


class KeySessionTest(unittest.TestCase):
    """psmux's key-bound run-shell has no $TMUX, only PSMUX_TARGET_SESSION (measured)."""

    def _env(self, **values):
        saved = {k: os.environ.get(k) for k in ("TMUX", "PSMUX_TARGET_SESSION")}
        for key in saved:
            os.environ.pop(key, None)
        os.environ.update(values)

        def restore():
            for key, value in saved.items():
                os.environ.pop(key, None)
                if value is not None:
                    os.environ[key] = value
        self.addCleanup(restore)

    def test_psmux_names_the_session_in_its_own_variable(self):
        self._env(PSMUX_TARGET_SESSION="scroller")
        self.assertEqual(cli._key_session(), "scroller")

    def test_outside_any_multiplexer_there_is_no_key_session(self):
        self._env()
        self.assertEqual(cli._key_session(), "")


class QualifiedPaneTest(unittest.TestCase):
    """psmux pane ids repeat across sessions, so the picker's pane is named in full."""

    def _swap(self, lines):
        saved = cli._tmux_out
        cli._tmux_out = lambda argv: lines
        self.addCleanup(lambda: setattr(cli, "_tmux_out", saved))

    def test_a_pane_id_becomes_session_window_pane(self):
        self._swap(["%1 0.0", "%3 0.1"])
        self.assertEqual(cli._qualified_pane("jt-a", "%3"), "=jt-a:0.1")

    def test_an_unlisted_pane_keeps_its_id(self):
        self._swap([])
        self.assertEqual(cli._qualified_pane("jt-a", "%3"), "%3")


class KeySessionPrecedenceTest(unittest.TestCase):
    """An inherited $TMUX names another server; psmux's own variable is the exact answer."""

    def test_psmux_target_session_outranks_an_inherited_tmux(self):
        saved = (os.environ.get("TMUX"), os.environ.get("PSMUX_TARGET_SESSION"),
                 cli._tmux_out)
        os.environ["TMUX"] = "/tmp/psmux-1/default,55794,0"
        os.environ["PSMUX_TARGET_SESSION"] = "jt-b"
        cli._tmux_out = lambda argv: ["jump-fix-win"]

        def restore():
            for key, value in (("TMUX", saved[0]), ("PSMUX_TARGET_SESSION", saved[1])):
                os.environ.pop(key, None)
                if value is not None:
                    os.environ[key] = value
            cli._tmux_out = saved[2]
        self.addCleanup(restore)
        self.assertEqual(cli._key_session(), "jt-b")


class JumpResetTest(unittest.TestCase):
    """The full-screen jump session resets terminal modes after its ssh, like a slot does."""

    REMOTE = PickSwitchTest.REMOTE
    _swap = PickSwitchTest._swap

    def test_psmux_jump_resets_before_its_error_prompt(self):
        import base64
        runs = self._swap(self.REMOTE, shell="powershell")
        cli._pick_switch({}, False, origin="eye")
        script = base64.b64decode(runs[1][-1]).decode("utf-16le")
        self.assertIn("$e[?1003l", script)
        self.assertLess(script.index("ssh.exe"), script.index("[?1003l"))
        self.assertLess(script.index("[?1003l"), script.index("Read-Host"))

    def test_posix_jump_resets_before_its_error_prompt(self):
        runs = self._swap(self.REMOTE)
        cli._pick_switch({}, False)
        script = runs[0][-1]
        self.assertIn(r"\033[?1003l", script)
        self.assertLess(script.index("[?1003l"), script.index("read _"))


class OuterClientResetTest(unittest.TestCase):
    """A killed client leaves its terminal in mouse mode; eye's own attach resets after it."""

    def setUp(self):
        self.order = []
        self._saved = (cli._run_foreground, cli._reset_terminal, cli._save_input_mode,
                       cli._restore_input_mode, os.environ.get("TMUX"))
        cli._run_foreground = lambda argv, env=None: self.order.append(argv[1]) or 137
        cli._reset_terminal = lambda: self.order.append("reset")
        cli._save_input_mode = lambda: self.order.append("save") or ("nt", 1, 0x1f7)
        cli._restore_input_mode = lambda saved: self.order.append(("restore", saved[2]))
        os.environ.pop("TMUX", None)

    def tearDown(self):
        (cli._run_foreground, cli._reset_terminal, cli._save_input_mode,
         cli._restore_input_mode, tmux) = self._saved
        if tmux is not None:
            os.environ["TMUX"] = tmux

    def test_an_attach_is_followed_by_the_reset_however_it_ended(self):
        """Input mode saved before, put back after, then the output modes reset."""
        self.assertEqual(cli._enter("eye"), 137)
        self.assertEqual(self.order, ["save", "attach", ("restore", 0x1f7), "reset"])

    def test_nothing_saved_nothing_restored(self):
        cli._restore_input_mode = self._saved[3]
        cli._restore_input_mode(None)  # must not raise

    def test_a_switch_leaves_the_still_attached_client_alone(self):
        os.environ["TMUX"] = "/tmp/tmux-1/default,1,0"
        saved = cli._client_tty
        cli._client_tty = lambda: "/dev/pts/3"
        try:
            cli._enter("eye")
        finally:
            cli._client_tty = saved
        self.assertEqual(self.order, ["switch-client"])

    def test_no_terminal_no_output(self):
        cli._reset_terminal = self._saved[1]
        saved = sys.stdout
        sys.stdout = __import__("io").StringIO()
        try:
            cli._reset_terminal()
            self.assertEqual(sys.stdout.getvalue(), "")
        finally:
            sys.stdout = saved
