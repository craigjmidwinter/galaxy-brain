import os
import tempfile
import unittest
from unittest import mock

from mindseye import windows
from mindseye import workspace


class WindowsBootstrapTest(unittest.TestCase):
    def test_explicit_binary_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = os.path.join(tmp, "tmux.exe")
            with open(binary, "wb"):
                pass
            with mock.patch.dict(os.environ, {"MINDSEYE_TMUX": binary}, clear=False):
                self.assertEqual(windows.psmux_bin(), os.path.abspath(binary))

    def test_configure_prepends_binary_directory(self):
        binary = os.path.abspath(os.path.join("somewhere", "tmux.exe"))
        with mock.patch.object(windows, "psmux_bin", return_value=binary), \
                mock.patch.dict(os.environ, {"PATH": "elsewhere"}, clear=False):
            self.assertEqual(windows.configure(), binary)
            self.assertEqual(os.environ["PATH"].split(os.pathsep)[0],
                             os.path.dirname(binary))
            self.assertEqual(os.environ["GB_TMUX"], binary)

    def test_missing_psmux_is_actionable(self):
        with mock.patch.object(windows, "psmux_bin", return_value=""):
            with self.assertRaisesRegex(windows.WindowsEyeError, "winget install"):
                windows.configure()

    def test_main_continues_into_shared_composer(self):
        with mock.patch.object(windows, "configure", return_value="tmux.exe"):
            self.assertIsNone(windows.main([]))

    def test_powershell_panes_use_encoded_direct_argv(self):
        layout = workspace.normalise_layout({
            "navigator": False,
            "slots": [{"id": "hop", "kind": "command", "command": ["tool.cmd"]}],
        })
        commands = workspace.build_commands(layout, fab_bin="eye.cmd",
                                            shell="powershell")
        self.assertEqual(commands[0], ["tmux", "new-session", "-d", "-s", "eye"])
        command = commands[1]
        self.assertIn("--", command)
        self.assertIn("powershell.exe", command)
        self.assertIn("-EncodedCommand", command)

    def test_powershell_respawn_uses_psmux_command_separator(self):
        command = workspace.respawn_command("%7", ["ssh.exe", "host"],
                                             shell="powershell")
        self.assertEqual(command[:6],
                         ["tmux", "respawn-pane", "-k", "-t", "%7", "--"])
        self.assertIn("-EncodedCommand", command)


if __name__ == "__main__":
    unittest.main()
