"""Tests for the observed agent-session inventory (`galaxybrain/observed.py`).

Detection, session grouping, project inference, managed flagging, and the write/read/merge of
observed.json are asserted with INJECTED tmux data — no tmux server, no ps.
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

from galaxybrain import observed


def pane(sid, name, widx, wname, pid, command, cwd, attached="0"):
    return {"session_id": sid, "session_name": name, "window_index": widx, "window_name": wname,
            "pane_pid": pid, "command": command, "cwd": cwd, "attached": attached}


class Detection(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual("claude", observed.detect_kind("2.1.233"))   # Claude sets comm=version
        self.assertEqual("claude", observed.detect_kind("claude"))
        self.assertEqual("codex", observed.detect_kind("codex"))
        self.assertEqual("shell", observed.detect_kind("zsh"))
        self.assertEqual("shell", observed.detect_kind("-bash"))
        self.assertEqual("other", observed.detect_kind("node"))
        self.assertEqual("unknown", observed.detect_kind(""))


class Inventory(unittest.TestCase):
    def _inv(self, panes_by_socket, managed_socket="", home="/home/you"):
        return observed.inventory(
            "laptop", managed_socket=managed_socket,
            list_panes=lambda s: panes_by_socket.get(s, []),
            sockets=lambda: list(panes_by_socket.keys()),
            home=home, alive=lambda pid: True)

    def test_claude_session_with_project_and_windows(self):
        panes = {"default": [
            pane("$4", "orchard", "1", "agent", "100", "2.1.224",
                 "/home/you/workspace/orchard", attached="1"),
            pane("$4", "orchard", "2", "server", "101", "zsh",
                 "/home/you/workspace/orchard"),
        ]}
        (row,) = self._inv(panes)
        self.assertEqual("claude", row["agent"])
        self.assertEqual("running", row["state"])
        self.assertEqual("orchard", row["project"])
        self.assertEqual("orchard", row["label"])
        self.assertEqual("laptop:default:$4", row["id"])
        self.assertTrue(row["attached"])
        self.assertEqual({"socket": "", "target": "orchard"}, row["attach"])
        self.assertEqual([{"index": 1, "name": "agent"}, {"index": 2, "name": "server"}],
                         row["windows"])
        self.assertFalse(row["managed"])

    def test_shell_only_session_is_idle(self):
        panes = {"default": [pane("$7", "alice", "1", "sh", "200", "zsh", "/home/you")]}
        (row,) = self._inv(panes)
        self.assertEqual("shell", row["agent"])
        self.assertEqual("idle", row["state"])
        self.assertEqual("", row["project"])            # not under workspace -> ""

    def test_codex_detected(self):
        panes = {"default": [pane("$8", "wf", "1", "agent", "300", "codex",
                                   "/home/you/workspace/wayfinder")]}
        (row,) = self._inv(panes)
        self.assertEqual("codex", row["agent"])

    def test_managed_session_flagged_with_fsession(self):
        panes = {"fabric": [pane("$1", "cc-pilot", "1", "agent", "400", "bash",
                                 "/home/you/workspace/orchard")]}
        (row,) = self._inv(panes, managed_socket="fabric")
        self.assertTrue(row["managed"])
        self.assertEqual("fsession/laptop/cc-pilot", row["fsession"])
        self.assertEqual({"socket": "fabric", "target": "cc-pilot"}, row["attach"])

    def test_dead_when_agent_process_is_gone(self):
        panes = {"default": [pane("$9", "x", "1", "agent", "999", "2.1.0",
                                  "/home/you/workspace/x")]}
        rows = observed.inventory("laptop", list_panes=lambda s: panes.get(s, []),
                                  sockets=lambda: ["default"], home="/home/you",
                                  alive=lambda pid: False)
        self.assertEqual("idle", rows[0]["state"])      # a claude whose process is gone -> idle


class WriteReadMerge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-observed-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_write_then_read_roundtrips(self):
        # monkeypatch inventory via a tiny snapshot write
        path = os.path.join(self.tmp, "observed.json")
        snap = {"node": "laptop", "ts": 1, "sessions": [{"id": "laptop:default:$4"}]}
        with open(path, "w") as f:
            json.dump(snap, f)
        got = observed.read_observed(self.tmp)
        self.assertEqual(1, len(got["sessions"]))

    def test_read_missing_is_empty_not_a_crash(self):
        got = observed.read_observed(self.tmp)
        self.assertEqual([], got["sessions"])

    def test_merge_dedups_by_id_newest_wins(self):
        a = {"node": "laptop", "sessions": [{"id": "laptop:default:$4", "state": "running"}]}
        b = {"node": "vm", "sessions": [{"id": "vm:default:$1", "state": "idle"}]}
        c = {"node": "laptop", "sessions": [{"id": "laptop:default:$4", "state": "idle"}]}
        merged = observed.merge([a, b, c])
        ids = sorted(r["id"] for r in merged["sessions"])
        self.assertEqual(["laptop:default:$4", "vm:default:$1"], ids)
        row = [r for r in merged["sessions"] if r["id"] == "laptop:default:$4"][0]
        self.assertEqual("idle", row["state"])          # c overwrote a


if __name__ == "__main__":
    unittest.main()
