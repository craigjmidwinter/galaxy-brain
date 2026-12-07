from __future__ import annotations

import os
import unittest
from unittest import mock

from galaxybrain import wezterm


class WezTermBackendTest(unittest.TestCase):
    def test_create_uses_reserved_unique_workspace_and_argv(self):
        calls = []
        rows = []

        def cli(argv, timeout=wezterm.CLI_TIMEOUT_S):
            calls.append(list(argv))
            if argv[0] == "spawn":
                workspace = argv[argv.index("--workspace") + 1]
                rows[:] = [{"pane_id": 7, "window_id": 9, "workspace": workspace}]
                return 0, "7\n", ""
            return 0, "[]", ""

        with mock.patch.object(wezterm, "_cli", side_effect=cli), \
                mock.patch.object(wezterm, "panes", side_effect=lambda: list(rows)):
            identity = wezterm.create("conductor", cwd=os.getcwd(),
                                      command=["codex", "--no-alt-screen"])
        self.assertEqual(identity["pane_id"], "7")
        self.assertEqual(identity["window_id"], "9")
        self.assertTrue(identity["workspace"].startswith("gb-conductor-"))
        spawn = calls[0]
        self.assertIn("--new-window", spawn)
        self.assertEqual(spawn[-3:], ["--", "codex", "--no-alt-screen"])

    def test_create_ignores_panes_left_in_the_previous_sessions_own_workspace(self):
        # The conductor pane exited but Mind's Eye's board/hop splits kept its workspace
        # alive. Those panes are excluded from the reservation check and never addressed.
        calls = []
        rows = [{"pane_id": 2, "window_id": 1, "workspace": "gb-conductor-3edaab989743"},
                {"pane_id": 3, "window_id": 1, "workspace": "gb-conductor-3edaab989743"}]

        def cli(argv, timeout=wezterm.CLI_TIMEOUT_S):
            calls.append(list(argv))
            if argv[0] == "spawn":
                workspace = argv[argv.index("--workspace") + 1]
                rows.append({"pane_id": 7, "window_id": 9, "workspace": workspace})
                return 0, "7\n", ""
            return 0, "[]", ""

        with mock.patch.object(wezterm, "_cli", side_effect=cli), \
                mock.patch.object(wezterm, "panes", side_effect=lambda: list(rows)):
            with self.assertRaises(wezterm.WezTermError):
                wezterm.create("conductor", command=["codex"])
            identity = wezterm.create("conductor", command=["codex"],
                                      stale_workspace="gb-conductor-3edaab989743")
        self.assertEqual(identity["pane_id"], "7")
        self.assertNotEqual(identity["workspace"], "gb-conductor-3edaab989743")
        self.assertTrue(all(argv[0] in ("spawn", "list") for argv in calls))

    def test_namespace_is_an_exact_shape_not_a_prefix(self):
        rows = [{"pane_id": 7, "workspace": "gb-conductor-yolo-453737991c07"},
                {"pane_id": 4, "workspace": "gb-conductor-318a86a3ba5b"},
                {"pane_id": 9, "workspace": "gb-conductor-318a86a3ba5bXX"},
                {"pane_id": 0, "workspace": "default"}]
        with mock.patch.object(wezterm, "panes", return_value=rows):
            self.assertEqual([r["pane_id"] for r in wezterm.find_for_name("conductor")], [4])
            self.assertEqual([r["pane_id"] for r in wezterm.find_for_name("conductor-yolo")],
                             [7])
        self.assertTrue(wezterm.owns_workspace("a.b", "gb-a.b-0123456789ab"))
        self.assertFalse(wezterm.owns_workspace("a.b", "gb-axb-0123456789ab"))

    def test_probe_requires_all_recorded_identity_fields(self):
        rows = [{"pane_id": 3, "window_id": 4, "workspace": "gb-a-token"}]
        with mock.patch.object(wezterm, "panes", return_value=rows):
            self.assertIsNotNone(wezterm.probe(
                {"pane_id": "3", "window_id": "4", "workspace": "gb-a-token"}))
            self.assertIsNone(wezterm.probe(
                {"pane_id": "3", "window_id": "5", "workspace": "gb-a-token"}))
            self.assertIsNone(wezterm.probe(
                {"pane_id": "3", "window_id": "4", "workspace": "gb-a-other"}))

    def test_kill_refuses_to_address_a_recycled_pane(self):
        with mock.patch.object(wezterm, "probe", return_value=None), \
                mock.patch.object(wezterm, "_cli") as cli:
            self.assertFalse(wezterm.kill(
                {"pane_id": "3", "window_id": "4", "workspace": "gb-a-old"}))
        cli.assert_not_called()

    def test_capture_is_read_only(self):
        identity = {"pane_id": "3", "window_id": "4", "workspace": "gb-a-token"}
        with mock.patch.object(wezterm, "probe", return_value={"pane_id": 3}), \
                mock.patch.object(wezterm, "_cli", return_value=(0, "screen\n", "")) as cli:
            self.assertEqual(wezterm.capture(identity), "screen\n")
        self.assertEqual(cli.call_args[0][0],
                         ["get-text", "--pane-id", "3", "--escapes"])


if __name__ == "__main__":
    unittest.main()
