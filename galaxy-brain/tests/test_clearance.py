"""galaxybrain.clearance: which `grant-clearance` lines count, and single use."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import galaxybrain
from galaxybrain import clearance

NOW = 1000000
CID = "c-0123456789ab"
OTHER = "c-ba9876543210"


def line(cid=CID, verified="signed", expires_at=NOW + 60, capability="evict", target="proj-a",
         **top):
    ev = {"state": "grant-clearance", "source": "stem-grant",
          "clearance": {"id": cid, "capability": capability, "target": target, "actor": "conductor",
                        "grant_id": "g-1", "verified": verified, "expires_at": expires_at}}
    ev.update(top)
    return ev


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = galaxybrain.redirect_state(self.tmp)
        self.bus = os.path.join(self.tmp, "events.jsonl")

    def tearDown(self):
        galaxybrain.restore_env(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, *events):
        with open(self.bus, "a", encoding="utf-8") as handle:
            for ev in events:
                handle.write(json.dumps(ev) + "\n")

    def find(self, **kw):
        kw.setdefault("now", NOW)
        return clearance.find("evict", "proj-a", **kw)


class FindTest(Base):
    def test_valid_is_found(self):
        self.write(line())
        self.assertEqual(self.find()["id"], CID)
        self.assertEqual(self.find(bus_path=self.bus)["id"], CID)

    def test_no_bus(self):
        self.assertIsNone(self.find())

    def test_expired(self):
        self.write(line(expires_at=NOW), line(cid=OTHER, expires_at=NOW - 1))
        self.assertIsNone(self.find())

    def test_mirrored(self):
        self.write(line(origin="peer"))
        self.assertIsNone(self.find())

    def test_wrong_target_or_capability(self):
        self.write(line(target="proj-a2"), line(cid=OTHER, capability="open"))
        self.assertIsNone(self.find())

    def test_wrong_state_or_source(self):
        self.write(line(state="note"), line(source="someone"))
        self.assertIsNone(self.find())

    def test_need_signed_refuses_every_line(self):
        # "signed" on the line is only its writer's claim, so it is refused like "attested".
        for verified in ("signed", "attested"):
            with self.subTest(verified=verified):
                if os.path.exists(self.bus):
                    os.unlink(self.bus)
                self.write(line(verified=verified))
                self.assertIsNone(self.find(need_signed=True))
                self.assertEqual(self.find()["id"], CID)

    def test_cited_in_proj_or_lane_payload(self):
        for key in ("proj", "lane"):
            with self.subTest(key=key):
                if os.path.exists(self.bus):
                    os.unlink(self.bus)
                self.write(line(), {"state": "used", key: {"clearance_id": CID}})
                self.assertIsNone(self.find())

    def test_spent_newest_falls_back_to_an_older_one(self):
        self.write(line(), line(cid=OTHER))
        self.assertEqual(self.find()["id"], OTHER)
        self.assertTrue(clearance.claim(OTHER))
        self.assertEqual(self.find()["id"], CID)

    def test_claimed(self):
        self.write(line())
        self.assertTrue(clearance.claim(CID))
        self.assertIsNone(self.find())

    def test_claim_files_are_read_from_the_given_state_dir(self):
        self.write(line())
        claimed, empty = os.path.join(self.tmp, "a"), os.path.join(self.tmp, "b")
        self.assertTrue(clearance.claim(CID, state=claimed))
        self.assertIsNone(self.find(state=claimed))
        self.assertEqual(self.find(state=empty)["id"], CID)

    def test_malformed_lines_and_fields_are_skipped(self):
        with open(self.bus, "w", encoding="utf-8") as handle:
            handle.write("not json\n[1]\n")
        self.write(line(cid="../../x"), line(expires_at="later"), {"state": "grant-clearance",
                   "source": "stem-grant", "clearance": "no"})
        self.assertIsNone(self.find())

    def test_only_the_tail_is_read(self):
        self.write(line())
        size = os.path.getsize(self.bus)
        self.assertEqual(self.find(tail_bytes=size)["id"], CID)
        self.assertIsNone(self.find(tail_bytes=size - 1))
        self.write(line(cid=OTHER, target="elsewhere"))
        self.assertIsNone(self.find(tail_bytes=size))


class ClaimTest(Base):
    def test_second_claim_is_false(self):
        self.assertTrue(clearance.claim(CID))
        self.assertFalse(clearance.claim(CID))
        path = os.path.join(self.tmp, "clearances", CID)
        self.assertTrue(os.path.isfile(path))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_explicit_state_dir(self):
        other = os.path.join(self.tmp, "other")
        self.assertTrue(clearance.claim(CID, state=other))
        self.assertTrue(os.path.isfile(os.path.join(other, "clearances", CID)))

    def claim_on_windows(self, restricted):
        """`claim` with `os.name` read as "nt" and the ACL helper answering `restricted`."""
        calls = []

        def restrict(path, *a, **k):
            calls.append(path)
            return restricted

        with mock.patch.object(clearance.os, "name", "nt"), \
                mock.patch.object(clearance.proc, "restrict_windows_acl", restrict):
            try:
                return clearance.claim(CID, state=self.tmp)
            finally:
                self.assertEqual(calls, [os.path.join(self.tmp, "clearances", CID)])

    def test_windows_failed_acl_leaves_it_unclaimed(self):
        with self.assertRaises(OSError):
            self.claim_on_windows(False)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "clearances", CID)))
        self.assertTrue(self.claim_on_windows(True))

    def test_windows_restricted_claim_keeps_the_file(self):
        self.assertTrue(self.claim_on_windows(True))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "clearances", CID)))

    def test_bad_id_creates_nothing(self):
        self.assertFalse(clearance.claim("../escape"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape")))


if __name__ == "__main__":
    unittest.main()
