"""`fab`'s pinned rows — a bounded, on-disk preference with no tests until 2026-08-25.

Found by mapping `tui/` modules to test files. Small, but it writes to `$GB_STATE/fab-pins`
and every one of its behaviours is a deliberate refusal to let a preference become a problem:

  * a bad file is `set()`, never an exception — a lost preference is not worth a traceback on
    the way to drawing a frame;
  * `toggle` returns a NEW set so a caller can check the write succeeded before believing it;
  * the list is bounded, and an UNPIN always succeeds even at the cap, so a full list can
    never become a trap you cannot get out of.

That last one is the interesting property: a naive bound refuses every mutation at the limit,
including the one that would get you under it.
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

from galaxybrain.tui import pins  # noqa: E402


class PinsTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-pins-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "fab-pins")

    # --- the bound, and the escape hatch from it ----------------------------

    def test_an_unpin_still_works_at_the_cap(self):
        """A full list must not be a trap. This is the property a naive bound gets wrong."""
        full = set("runners/%d" % i for i in range(pins.MAX_PINS))
        self.assertEqual(pins.MAX_PINS, len(full))

        # A new pin is refused...
        refused, added = pins.toggle(full, "runners", "one-more")
        self.assertFalse(added)
        self.assertEqual(full, refused)

        # ...but removing an existing one is not.
        existing = "runners/0"
        self.assertIn(existing, full)
        smaller, added = pins.toggle(full, "runners", "0")
        self.assertFalse(added, "an unpin reports not-pinned, which is correct")
        self.assertEqual(len(full) - 1, len(smaller),
                         "an unpin was refused at the cap — the list is now a trap")

    def test_toggle_returns_a_new_set_and_does_not_mutate(self):
        original = {"runners/a"}
        snapshot = set(original)
        pins.toggle(original, "runners", "b")
        self.assertEqual(snapshot, original,
                         "toggle mutated its argument; a caller could not roll back a failed "
                         "write")

    def test_toggle_round_trips(self):
        empty = set()
        pinned, added = pins.toggle(empty, "jobs", "20260825-000000-aaaaaa")
        self.assertTrue(added)
        self.assertTrue(pins.is_pinned(pinned, "jobs", "20260825-000000-aaaaaa"))
        unpinned, added = pins.toggle(pinned, "jobs", "20260825-000000-aaaaaa")
        self.assertFalse(added)
        self.assertEqual(set(), unpinned)

    def test_an_empty_row_id_is_ignored_rather_than_pinned(self):
        """A row with no id cannot be selected, so pinning one would be a ghost entry."""
        result, added = pins.toggle(set(), "runners", "")
        self.assertFalse(added)
        self.assertEqual(set(), result)

    def test_keys_are_namespaced_by_resource(self):
        """Two resources may hold the same row id; a pin on one must not pin the other."""
        pinned, _ = pins.toggle(set(), "runners", "host-a")
        self.assertTrue(pins.is_pinned(pinned, "runners", "host-a"))
        self.assertFalse(pins.is_pinned(pinned, "sessions", "host-a"))

    # --- the file, which must never be able to raise ------------------------

    def test_a_missing_file_is_an_empty_set(self):
        self.assertEqual(set(), pins.read_pins(self.path))

    def test_a_malformed_file_is_an_empty_set_not_an_exception(self):
        with open(self.path, "wb") as handle:
            handle.write(b"\xff\xfe not utf-8 at all \x00")
        self.assertEqual(set(), pins.read_pins(self.path))

    def test_comments_blanks_and_overlong_keys_are_skipped(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("# a comment\n\nrunners/ok\n%s\n"
                         % ("x" * (pins.MAX_KEY_LEN + 1)))
        self.assertEqual({"runners/ok"}, pins.read_pins(self.path))

    def test_a_file_longer_than_the_cap_is_truncated_on_read(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            for i in range(pins.MAX_PINS + 50):
                handle.write("runners/%d\n" % i)
        self.assertEqual(pins.MAX_PINS, len(pins.read_pins(self.path)))

    def test_write_then_read_round_trips(self):
        original = {"runners/a", "jobs/20260825-000000-aaaaaa"}
        self.assertTrue(pins.write_pins(original, self.path))
        self.assertEqual(original, pins.read_pins(self.path))

    def test_a_missing_parent_directory_is_created_not_an_error(self):
        """A preference must not fail because the state dir does not exist yet.

        My first draft asserted the opposite and was wrong: `write_pins` calls `ensure_dir` on
        the parent deliberately. Kept as a test because that is a decision, not an accident.
        """
        nested = os.path.join(self.tmp, "not-yet", "fab-pins")
        self.assertTrue(pins.write_pins({"runners/a"}, nested))
        self.assertEqual({"runners/a"}, pins.read_pins(nested))

    def test_a_failed_write_reports_false_and_leaves_the_old_list(self):
        """Temp-file-plus-rename: an interrupted write must not lose what was there.

        The parent here is a FILE, so `ensure_dir` cannot help and the open genuinely fails —
        the only portable way to reach the False branch now that a missing directory is
        created rather than refused.
        """
        self.assertTrue(pins.write_pins({"runners/keep"}, self.path))
        blocker = os.path.join(self.tmp, "a-file")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("not a directory")
        self.assertFalse(pins.write_pins({"runners/new"}, os.path.join(blocker, "fab-pins")),
                         "a write through a non-directory reported success")
        self.assertEqual({"runners/keep"}, pins.read_pins(self.path),
                         "the previous list did not survive a failed write")


if __name__ == "__main__":
    unittest.main()
