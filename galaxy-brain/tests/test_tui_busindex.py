"""The fab bus index gives exactly the FoldState a whole-bus fold gives, through every way a bus
file can change underneath it (spec DESIGN-2026-11-05-fab-bus-index.md rev 2, section 5)."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain.tui import busfold, busindex  # noqa: E402

NOW = 1_800_000_000
INV = {"fp-a": {"name": "vm", "labels": {"role": "build"}}}
ADM = {"fp-a": "vm"}


def ev(**kw):
    base = {"ts": NOW - 100, "session": "", "window": "", "state": "", "msg": "", "cwd": "",
            "ntype": "", "source": "", "last_msg": ""}
    base.update(kw)
    return json.dumps(base)


def batch(n, t0=0, tag="a"):
    """A mix of every line kind the fold reads, plus noise it must ignore."""
    out = []
    for i in range(n):
        ts = NOW - 1000 + t0 + i
        out += [
            ev(ts=ts, session="runner/vm", state="runner-health", source="runner/vm",
               fab={"jobs_running": i % 3, "fingerprint": "fp-a"}),
            ev(ts=ts, session="job/%s%d" % (tag, i), state="job-queued", source="conductor",
               job={"id": "%s%d" % (tag, i), "runner": "vm"}),
            ev(ts=ts, session="job/%s%d" % (tag, i), state="job-done", source="runner/vm",
               job={"id": "%s%d" % (tag, i), "runner": "vm"}),
            ev(ts=ts, session="fsession/vm/s%d" % (i % 4), state="session-started",
               source="runner/vm", sess={"name": "s%d" % (i % 4)}),
            ev(ts=ts, session="brainstem", state="working", msg="noise %d" % i),
            "not json at all",
        ]
    out.append(ev(ts=NOW - 50, session="recyclarr", state="project-snoozed",
                  project={"id": "recyclarr", "sessions": [{"name": "recyclarr"}]}))
    return out


class BusIndexTest(unittest.TestCase):

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="busindex-test-")
        self.bus = os.path.join(self.d, "events.jsonl")
        self.idx = os.path.join(self.d, busindex.INDEX_NAME)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def write(self, lines, mode="w"):
        # newline="" on every fixture write in this file: the real bus is written by bus.append as
        # LF bytes on every OS, and a text-mode write on Windows would add a \r per line, so the
        # byte counts these tests compare would be off by one per line there (not a product bug).
        with open(self.bus, mode, newline="") as f:
            f.write("".join(l + "\n" for l in lines))

    def full(self):
        with open(self.bus, encoding="utf-8", errors="replace") as f:
            text = f.read()
        text = text[:text.rfind("\n") + 1]                 # a half line is never folded
        return busfold.fold(text, INV, ADM, now=NOW)

    def inc(self, index_path=None):
        i = busindex.FabIndex(bus_path=self.bus, index_path=index_path or self.idx,
                              size_fn=os.path.getsize)
        i.load()
        i.refresh()
        i.save()
        return i, i.fold_state(INV, ADM, now=NOW)

    def same(self, msg=""):
        i, got = self.inc()
        self.assertEqual(got, self.full(), msg)
        return i

    # -- the equivalence property -------------------------------------------------

    def test_cold_then_appends_equal_a_whole_fold(self):
        self.write(batch(5))
        st = self.full()
        self.assertTrue(st.jobs and st.sessions and st.runners and st.snoozed,
                        "the fixture exercises every accumulator: %r" % (st,))
        i = self.same("cold")
        self.assertTrue(i.saved and os.path.isfile(self.idx))
        if os.name != "nt":       # Windows reports 0o666 for any writable file (438 != 384 there)
            self.assertEqual(stat.S_IMODE(os.stat(self.idx).st_mode), 0o600)
        self.write(batch(1, 100, "b"), "a")
        i = self.same("one appended batch")
        self.assertEqual(i.resets, 0)
        self.write(batch(7, 200, "c"), "a")
        self.same("many appended lines")

    def test_a_half_line_waits_for_its_end(self):
        lines = batch(3)
        self.write(lines)
        self.same()
        tail = ev(ts=NOW - 10, session="job/zz", state="job-queued", job={"id": "zz"})
        with open(self.bus, "a", newline="") as f:
            f.write(tail[:30])
        i = self.same("half a line folds nothing")
        with open(self.bus, "a", newline="") as f:
            f.write(tail[30:] + "\n")
        i = self.same("its other half folds it")
        self.assertIn("zz", i.fold_state(INV, ADM, now=NOW).jobs)

    def test_rotate_folds_the_new_file_alone(self):
        self.write(batch(4))
        self.same()
        tmp = self.bus + ".new"
        with open(tmp, "w", newline="") as f:
            f.write("".join(l + "\n" for l in batch(2, 500, "r")))
        os.replace(tmp, self.bus)
        i = self.same("a new inode")
        self.assertEqual(i.resets, 1)

    def test_truncate_and_truncate_then_regrow(self):
        self.write(batch(6))
        self.same()
        self.write(batch(1, 0, "t"))                       # same inode, shorter than offset
        i = self.same("truncated")
        self.assertGreaterEqual(i.resets, 1)
        self.write(batch(9, 700, "g"))                     # same inode, regrown past offset
        i = self.same("truncated then regrown with other bytes")
        self.assertGreaterEqual(i.resets, 1)

    def test_head_rewrite_and_an_older_copy_restored(self):
        lines = batch(5)
        self.write(lines)
        self.same()
        with open(self.bus, "r+b") as f:                   # same size, different head
            f.seek(0)
            f.write(b"X" * 40)
        i = self.same("head rewritten in place")
        self.assertGreaterEqual(i.resets, 1)
        old = batch(5, 0, "o")
        self.write(old)
        self.same()
        self.write(old + batch(3, 50, "p"))                # grows: the index is warm
        self.same()
        self.write(old + batch(4, 900, "q"))               # an older copy restored, then grown
        i = self.same("older copy restored")
        self.assertGreaterEqual(i.resets, 1)

    def test_past_the_head_window_only_the_tail_check_sees_it(self):
        # F1 (a reviewer): a prefix longer than HEAD keeps the head checksum identical, so a
        # truncate-then-regrow, or an older copy restored, is caught by the tail check alone.
        pad = ev(session="brainstem", state="working", msg="p" * 300)
        prefix = [pad] * (busindex.HEAD // len(pad) + 50)
        self.write(prefix + batch(3, 0, "a"))
        self.same()
        self.write(prefix + batch(8, 400, "b"))            # same inode and head, regrown past
        i = self.same("regrown past offset beyond the head window")
        self.assertEqual(i.resets, 1)
        older = prefix + batch(3, 0, "a")
        self.write(older + batch(2, 800, "c"))
        self.same()
        self.write(older + batch(6, 900, "d"))             # an older copy back, then grown
        i = self.same("older copy beyond the head window")
        self.assertGreaterEqual(i.resets, 1)

    def test_a_new_inode_is_always_a_cold_fold(self):
        # Even when the new file starts with the same bytes: a rotation is a new identity.
        lines = batch(3)
        self.write(lines)
        self.same()
        tmp = self.bus + ".new"
        with open(tmp, "w", newline="") as f:
            f.write("".join(l + "\n" for l in lines + batch(1, 50, "n")))
        os.replace(tmp, self.bus)
        i = self.same("same prefix, new inode")
        self.assertEqual(i.resets, 1)

    def test_a_bad_or_foreign_index_is_a_cold_fold(self):
        self.write(batch(3))
        self.same()
        for body in ("not json", json.dumps({"schema": "other/1"}),
                     json.dumps({"schema": busindex.SCHEMA, "path": "/elsewhere/events.jsonl",
                                 "inode": 1, "offset": 5, "head": "", "tail": "", "accs": {}})):
            with open(self.idx, "w") as f:
                f.write(body)
            self.same("index file: %s" % body[:30])

    def test_two_indexes_racing_from_one_stale_file(self):
        self.write(batch(2))
        self.same()
        with open(self.idx) as f:
            stale = f.read()
        self.write(batch(2, 300, "x"), "a")
        a = busindex.FabIndex(bus_path=self.bus, index_path=self.idx, size_fn=os.path.getsize)
        b = busindex.FabIndex(bus_path=self.bus, index_path=self.idx, size_fn=os.path.getsize)
        a.load()
        b.load()
        a.refresh()
        a.save()
        self.write(batch(1, 400, "y"), "a")
        b.refresh()
        b.save()                                           # last writer wins, from the stale copy
        self.assertTrue(stale)
        self.same("after the race")

    def test_an_unwritable_directory_still_folds(self):
        self.write(batch(3))
        ro = os.path.join(self.d, "ro")
        os.mkdir(ro)
        os.chmod(ro, 0o500)
        try:
            if os.access(ro, os.W_OK):
                self.skipTest("running as a user who can write anywhere")
            i, got = self.inc(index_path=os.path.join(ro, busindex.INDEX_NAME))
            self.assertFalse(i.saved)
            self.assertEqual(got, self.full())
        finally:
            os.chmod(ro, 0o700)

    def test_an_unencodable_value_skips_the_save_and_never_raises(self):
        self.write(batch(2))
        i, _ = self.inc()
        i.accs["runners"]["vm"]["labels"] = {"x": object()}
        self.assertFalse(i.save())
        self.assertFalse(i.saved)

    def test_the_byte_filter_keeps_escaped_slashes(self):
        line = ev(session="job/esc1", state="job-queued", job={"id": "esc1"}).replace(
            "job/", "job\\/")
        self.assertTrue(busindex._keep(line.encode()))
        self.assertFalse(busindex._keep(ev(session="brainstem", state="working").encode()))

    def test_accumulators_round_trip_through_json(self):
        self.write(batch(4))
        i, _ = self.inc()
        back = busindex._dec(json.loads(json.dumps(busindex._enc(i.accs))))
        self.assertEqual(back, i.accs)
        self.assertIsInstance(next(iter(back["lifecycle"].values()))[2], frozenset)

    def test_the_finish_never_changes_the_kept_accumulators(self):
        self.write(batch(3))
        i, _ = self.inc()
        before = json.dumps(busindex._enc(i.accs), sort_keys=True)
        i.fold_state(INV, ADM, now=NOW)
        i.fold_state(INV, ADM, now=NOW + 99999)
        self.assertEqual(json.dumps(busindex._enc(i.accs), sort_keys=True), before)

    def test_a_warm_refresh_reads_only_what_was_appended(self):
        self.write(batch(5))
        i, _ = self.inc()
        extra = "".join(l + "\n" for l in batch(1, 600, "w"))
        with open(self.bus, "a", newline="") as f:
            f.write(extra)
        j = busindex.FabIndex(bus_path=self.bus, index_path=self.idx, size_fn=os.path.getsize)
        j.load()
        self.assertEqual(j.refresh(), len(extra.encode()))

    @unittest.skipUnless(os.path.exists("/proc/self/clear_refs"), "Linux only")
    def test_a_cold_fold_of_a_big_bus_stays_small(self):
        # 50 MB of mostly-noise bus: the fold must not hold it.
        with open(self.bus, "w", newline="") as f:
            noise = ev(session="brainstem", state="working", msg="x" * 400) + "\n"
            keep = "".join(l + "\n" for l in batch(1))
            for k in range(50 * 1024 * 1024 // len(noise)):
                f.write(keep if k % 500 == 0 else noise)

        def hwm():
            with open("/proc/self/status") as s:
                for line in s:
                    if line.startswith("VmHWM:"):
                        return int(line.split()[1]) // 1024
            return 0
        with open("/proc/self/clear_refs", "w") as f:
            f.write("5")
        base = hwm()
        i = busindex.FabIndex(bus_path=self.bus, index_path=self.idx, size_fn=os.path.getsize)
        i.refresh()
        self.assertLess(hwm() - base, 40, "a cold fold of 50 MB peaked %d MB above base"
                        % (hwm() - base))


if __name__ == "__main__":
    unittest.main()
