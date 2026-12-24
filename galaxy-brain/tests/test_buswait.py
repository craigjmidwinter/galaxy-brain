"""galaxybrain.buswait: match by req_id, never by timestamp; give up on timeout."""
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

import galaxybrain
from galaxybrain import buswait

REQ = "r-0123456789ab"


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []
        self.on_sleep = None

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds
        if self.on_sleep:
            self.on_sleep()


class WaitForTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = galaxybrain.redirect_state(self.tmp)
        self.bus = os.path.join(self.tmp, "events.jsonl")
        self.clock = Clock()

    def tearDown(self):
        galaxybrain.restore_env(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, *events):
        with open(self.bus, "a", encoding="utf-8") as handle:
            for ev in events:
                handle.write(json.dumps(ev) + "\n")

    def wait(self, states=("done",), timeout_s=10, **kw):
        return buswait.wait_for(states, REQ, timeout_s, sleep=self.clock.sleep,
                                now=self.clock.now, **kw)

    def test_old_timestamp_still_matches_in_each_payload(self):
        for key in ("proj", "lane", "sess"):
            with self.subTest(key=key):
                if os.path.exists(self.bus):
                    os.unlink(self.bus)
                self.write({"state": "done", "ts": 1, key: {"req_id": "r-ffffffffffff"}},
                           {"state": "other", key: {"req_id": REQ}},
                           {"state": "done", "ts": 1, "n": 1, key: {"req_id": REQ}},
                           {"state": "done", "n": 2, key: {"req_id": REQ}})
                self.assertEqual(self.wait()["n"], 1)

    def test_a_missing_req_id_raises_before_any_read(self):
        self.write({"state": "done", "proj": {}})

        def read(offset):
            self.fail("the bus was read")

        for bad in (None, "", 7):
            with self.subTest(req_id=bad):
                with self.assertRaises(ValueError):
                    buswait.wait_for("done", bad, 0, read=read)

    def test_a_payload_without_req_id_never_matches(self):
        self.write({"state": "done", "proj": {}}, {"state": "done", "lane": {"req_id": None}},
                   {"state": "done", "sess": {"req_id": ""}}, {"state": "done"})
        self.assertIsNone(self.wait(timeout_s=0))

    def test_timeout_is_none(self):
        self.write({"state": "done", "proj": {"req_id": "r-ffffffffffff"}})
        self.assertIsNone(self.wait(timeout_s=5))
        self.assertEqual(self.clock.slept, [2.0, 2.0, 1.0])

    def test_answer_arriving_during_the_wait(self):
        self.clock.on_sleep = lambda: self.write({"state": "done", "lane": {"req_id": REQ}})
        self.assertEqual(self.wait(states="done")["state"], "done")
        self.assertEqual(len(self.clock.slept), 1)

    def test_starts_64_kib_before_the_size_at_the_call(self):
        self.write({"state": "done", "proj": {"req_id": REQ}})
        self.write({"state": "noise", "pad": "x" * buswait.LOOKBACK_BYTES})
        self.assertIsNone(self.wait(timeout_s=0))
        offsets = []

        def read(offset):
            offsets.append(offset)
            return "", offset

        self.wait(timeout_s=0, read=read)
        self.assertEqual(offsets, [os.path.getsize(self.bus) - 64 * 1024])


if __name__ == "__main__":
    unittest.main()
