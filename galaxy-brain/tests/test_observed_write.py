"""`snapshot` and `write_observed` — the poll-state writer, untested until 2026-08-25.

Found by tracing the suite for functions no test ever enters. `observed.py` had six, and these
two are the ones with a contract worth holding: `observed.json` is the ONE state file this
project overwrites. Everything about the bus is append-only and CONTRACT §0 says so; this file
is deliberately the opposite, and a change that "made it consistent" with the bus would be
silently wrong in the direction that looks principled.

They were untested for a reason, and the reason is worth stating: `snapshot()` calls
`inventory()`, which shells out to the REAL tmux server. Called bare in a test it enumerates
whatever the developer happens to have running — it listed ten of the operator's live sessions when I
probed it. So `inventory` is stubbed here, and nothing below reaches a real socket. That is the
same rule AGENTS.md states for state directories, one layer further in: a test that reads the
machine is not a test, it is a measurement of the machine.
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

from galaxybrain import observed  # noqa: E402


def row(session_id, label="s"):
    return {"id": session_id, "label": label, "node": "nodeA", "state": "idle"}


class ObservedWriteTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-observed-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.rows = [row("nodeA:default:$1"), row("nodeA:default:$2")]
        real = observed.inventory
        observed.inventory = lambda node, managed_socket="": list(self.rows)
        self.addCleanup(setattr, observed, "inventory", real)

    def dest(self):
        return os.path.join(self.tmp, observed.OBSERVED_FILE)

    # --- the property that separates this file from the bus -----------------

    def test_a_second_write_replaces_the_first_and_does_not_append(self):
        """`observed.json` is poll state: the newest snapshot is the whole truth.

        If this ever appended, the file would grow without bound and `read_observed` would
        return whichever record `json.load` happened to reach — which for a concatenated file
        is a parse error, i.e. an empty inventory. The failure would look like "the TUI shows
        nothing" rather than like a corrupt file.
        """
        observed.write_observed(self.tmp, "nodeA")
        self.rows = [row("nodeA:default:$9", "only-one")]
        observed.write_observed(self.tmp, "nodeA")

        with open(self.dest(), encoding="utf-8") as handle:
            raw = handle.read()
        self.assertEqual(1, raw.count('"sessions"'), "the file grew — this is not append-only")
        self.assertEqual(["nodeA:default:$9"],
                         [s["id"] for s in json.loads(raw)["sessions"]])

    def test_the_write_is_atomic_and_leaves_no_temp_file(self):
        observed.write_observed(self.tmp, "nodeA")
        leftovers = [n for n in os.listdir(self.tmp) if n.endswith(".tmp")]
        self.assertEqual([], leftovers, "a .tmp file survived a successful write")

    # --- best-effort: a daemon must not die because a disk did --------------

    def test_an_unwritable_destination_returns_minus_one_rather_than_raising(self):
        """This runs inside the daemon's poll loop. An exception here would take the daemon
        down over a file that is, by design, disposable."""
        self.assertEqual(-1, observed.write_observed(os.path.join(self.tmp, "no", "such", "dir"),
                                                     "nodeA"))

    def test_it_returns_the_number_of_sessions_written(self):
        self.assertEqual(2, observed.write_observed(self.tmp, "nodeA"))
        self.rows = []
        self.assertEqual(0, observed.write_observed(self.tmp, "nodeA"),
                         "an empty inventory is 0, and must not be confused with -1")

    def test_zero_and_minus_one_are_different_answers(self):
        """0 means "I looked and there is nothing"; -1 means "I could not look". A caller that
        treats them the same reports a broken node as an idle one."""
        self.rows = []
        self.assertNotEqual(observed.write_observed(self.tmp, "nodeA"),
                            observed.write_observed(os.path.join(self.tmp, "nope"), "nodeA"))

    # --- shape, and the explicit path ---------------------------------------

    def test_snapshot_wraps_the_inventory_with_a_node_and_a_timestamp(self):
        snap = observed.snapshot("nodeA")
        self.assertEqual(["node", "sessions", "ts"], sorted(snap))
        self.assertEqual("nodeA", snap["node"])
        self.assertIsInstance(snap["ts"], int)
        self.assertEqual(["nodeA:default:$1", "nodeA:default:$2"],
                         [s["id"] for s in snap["sessions"]])

    def test_an_explicit_path_wins_over_the_state_home(self):
        elsewhere = os.path.join(self.tmp, "somewhere-else.json")
        observed.write_observed(self.tmp, "nodeA", path=elsewhere)
        self.assertTrue(os.path.exists(elsewhere))
        self.assertFalse(os.path.exists(self.dest()),
                         "it wrote to the state home as well as the explicit path")

    def test_what_was_written_reads_back(self):
        observed.write_observed(self.tmp, "nodeA")
        back = observed.read_observed(self.tmp)
        self.assertEqual("nodeA", back["node"])
        self.assertEqual(["nodeA:default:$1", "nodeA:default:$2"],
                         [s["id"] for s in back["sessions"]])


if __name__ == "__main__":
    unittest.main()
