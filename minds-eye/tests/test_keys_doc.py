"""docs/KEYS.md's tmux table and the bindings eye installs on tmux are the same set.

Every row of the "On tmux" table must name a binding `build_commands` really emits, and every binding it
emits (in the tables eye owns, `eye` and `eye-prefix`) must have a row. A chord added to the code without a
row, or a row left behind when a chord goes, fails here. ROWS is the one place a row is tied to the key
tmux sees; the mouse rows are prose, so they are tied by hand.
"""
from __future__ import annotations

import os
import re
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from mindseye import workspace as ws  # noqa: E402

KEYS_MD = os.path.join(REPO_ROOT, "docs", "KEYS.md")

#: the first column of each row of KEYS.md's "On tmux" table -> the (table, key) bindings it documents.
#: `<prefix>` itself is bound in `eye` to enter `eye-prefix`; it is documented by the two prefix rows.
ROWS = {
    "`M-]`": [("eye", "M-]")],
    "`M-[`": [("eye", "M-[")],
    "`<prefix> j`": [("eye", "<prefix>"), ("eye-prefix", "j")],
    "`<prefix> c`": [("eye", "<prefix>"), ("eye-prefix", "c")],
    "any other `<prefix> <key>`": [("eye-prefix", "Any")],
    "click a pane": [("eye", "MouseDown1Pane")],
    "wheel": [("eye", "WheelUpPane"), ("eye", "WheelDownPane")],
    "drag a border": [("eye", "MouseDrag1Border")],
    "click the status line": [("eye", "MouseDown1Status")],
    "drag in a pane": [("eye", "MouseDrag1Pane")],
    "double / triple click": [("eye", "DoubleClick1Pane"), ("eye", "TripleClick1Pane")],
}


def tmux_rows():
    """The first cells of the table under '**On tmux**', up to the next blank line."""
    with open(KEYS_MD, encoding="utf-8") as f:
        text = f.read()
    block = text.split("**On tmux**", 1)[1].split("\n\n", 2)[1]
    return [m.group(1).strip() for m in re.finditer(r"^\| (.+?) \|", block, re.M)
            if m.group(1).strip() not in ("key", "---")]


def emitted(prefix="C-a"):
    """{(table, key)} eye binds on tmux; the key that enters `eye-prefix` is reported as `<prefix>`,
    whichever key choose_prefix picked."""
    out = set()
    for c in ws.build_commands(dict(ws.DEFAULT_LAYOUT), width=200, height=50, fab_bin="/x/eye",
                               local_node="n", operator_prefix=prefix, shell="posix"):
        if c[:3] == ["tmux", "bind-key", "-T"]:
            table, key = c[3], c[4]
            enters_prefix = c[5:8] == ["switch-client", "-T", ws.PREFIX_TABLE]
            out.add((table, "<prefix>" if table == ws.KEY_TABLE and enters_prefix else key))
    return out


class KeysDocMatchesTmuxBindingsTest(unittest.TestCase):

    def test_every_row_is_known(self):
        self.assertEqual(sorted(ROWS), sorted(tmux_rows()),
                         "KEYS.md's tmux table and ROWS here disagree: tie each new row to its binding")

    def test_every_documented_binding_is_installed_and_none_is_undocumented(self):
        documented = set(b for bs in ROWS.values() for b in bs)
        got = emitted()
        self.assertEqual(sorted(documented - got), [], "documented in KEYS.md, not bound by eye on tmux")
        self.assertEqual(sorted(got - documented), [], "bound by eye on tmux, not in KEYS.md's table")

    def test_a_planted_undocumented_chord_is_caught(self):
        real = ws.build_commands

        def planted(*a, **k):
            return real(*a, **k) + [["tmux", "bind-key", "-T", ws.KEY_TABLE, "M-z", "run-shell", "x"]]
        ws.build_commands = planted
        try:
            self.assertIn(("eye", "M-z"), emitted() - set(b for bs in ROWS.values() for b in bs))
        finally:
            ws.build_commands = real


if __name__ == "__main__":
    unittest.main()
