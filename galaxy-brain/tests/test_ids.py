"""Identity primitives: the job id and the spec hash.

The last package module with no test file (found 2026-08-25 by mapping modules to
`tests/test_*.py`). It is a small module carrying two properties the rest of the system is
built on, and both are the kind that fail silently.

`spec_sha256` is the one the `harness` field work was designed around: adding a key
unconditionally to a session spec would have changed the hash of every session that predated
the field and broken `FABRIC_SPEC_SHA` correlation fleet-wide. That design reasoning is only
sound if the hash is genuinely stable, and nothing asserted that it was.
"""
from __future__ import annotations

import collections
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import ids  # noqa: E402


class SpecHashIsStableTest(unittest.TestCase):
    """The hash must be identical on both machines, for the same spec, forever.

    Hardcoded expected digests on purpose. Computing them from `ids.spec_sha256` would make
    this test agree with whatever the code currently does, which is the one thing it must not
    do — the point is to fail if `sort_keys`, the separators, or `ensure_ascii` ever change,
    because each of those silently rewrites the identity of every spec ever hashed.
    """

    SPEC = {"kind": "pinned", "command": ["sleep", "60"], "cwd": "", "labels": {}, "needs": []}
    SPEC_DIGEST = "33ab0b2c4afc41c3e13cb078219781f945d56d3265f3895c69131e60b74f38f3"

    def test_a_known_spec_hashes_to_a_known_digest(self):
        self.assertEqual(self.SPEC_DIGEST, ids.spec_sha256(self.SPEC))

    def test_key_order_does_not_change_the_hash(self):
        """`sort_keys=True` is why two machines agree. Without it, dict order would decide."""
        reversed_order = collections.OrderedDict(reversed(list(self.SPEC.items())))
        self.assertEqual(self.SPEC_DIGEST, ids.spec_sha256(reversed_order))

    def test_non_ascii_hashes_as_utf8_not_as_escapes(self):
        """`ensure_ascii=False` — flipping it would rewrite every hash containing non-ASCII."""
        self.assertEqual(
            "2f04918ce185d545be576aa2d308e911b86acd73cc5e094995b26eb689e0ae70",
            ids.spec_sha256({"msg": "caf\u00e9"}))

    def test_an_empty_spec_still_hashes(self):
        self.assertEqual(
            "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
            ids.spec_sha256({}))

    def test_a_changed_value_changes_the_hash(self):
        """Otherwise every assertion above could be satisfied by a constant."""
        other = dict(self.SPEC, cwd="/tmp")
        self.assertNotEqual(self.SPEC_DIGEST, ids.spec_sha256(other))


class JobIdTest(unittest.TestCase):

    def test_the_timestamp_is_UTC_not_local(self):
        """The docstring's reason: "a DST fold would reorder it".

        Asserted against fixed epochs so it fails on any machine whose local time is not UTC
        if someone swaps `gmtime` for `localtime` — which is the mistake this guards, and one
        that would pass every test written on a UTC box.
        """
        self.assertTrue(ids.new_job_id(0).startswith("19700101-000000"))
        self.assertTrue(ids.new_job_id(1787644194).startswith("20260825-074954"))

    def test_the_shape_is_what_is_job_id_accepts(self):
        for when in (0, 1787644194, None):
            job_id = ids.new_job_id(when)
            self.assertTrue(ids.is_job_id(job_id), "%r failed its own validator" % job_id)
            self.assertTrue(re.match(r"^\d{8}-\d{6}-[0-9a-f]{6}$", job_id))

    def test_each_id_carries_the_random_bytes_it_was_given(self):
        """Same second, different ids: the suffix is what tells them apart. The bytes are supplied, so nothing here is left to chance."""
        drawn = [b"\x00\x00\x00", b"\x00\x00\x01", b"\xab\xcd\xef", b"\xff\xff\xff"]
        with mock.patch.object(ids.os, "urandom", side_effect=drawn) as source:
            made = [ids.new_job_id(1787644194) for _ in drawn]
        self.assertEqual(["20260825-074954-" + x for x in ("000000", "000001", "abcdef", "ffffff")], made)
        self.assertEqual([mock.call(3)] * len(drawn), source.call_args_list)

    def test_ids_sort_chronologically_as_strings(self):
        """Sortable is a documented property; `ls` and a bus grep both rely on it."""
        earlier = ids.new_job_id(1787644194)
        later = ids.new_job_id(1787644195)
        self.assertLess(earlier[:15], later[:15])

    def test_near_misses_are_rejected(self):
        for bad in ("", None, 7, "20260825-074954", "20260825-074954-ABCDEF",
                    "20260825-074954-12345", "20260825-074954-1234567",
                    " 20260825-074954-abc123", "2026825-074954-abc123"):
            self.assertFalse(ids.is_job_id(bad), "%r was accepted as a job id" % (bad,))


class FileHashTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-ids-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)

    def test_a_missing_file_is_empty_string_not_an_exception(self):
        """Documented: a missing artifact is a result to report, not a raise in a report path.

        A raise here would take down the runner's done-record write, turning "the job produced
        no artifact" into "the runner crashed while saying so".
        """
        self.assertEqual("", ids.sha256_file(os.path.join(self.tmp, "nope")))

    def test_an_unreadable_file_is_also_empty_string(self):
        if os.name == "nt":
            self.skipTest("POSIX mode bits")
        path = os.path.join(self.tmp, "locked")
        with open(path, "wb") as handle:
            handle.write(b"x")
        os.chmod(path, 0o000)
        self.addCleanup(os.chmod, path, 0o600)
        try:
            with open(path, "rb"):
                pass
        except OSError:
            self.assertEqual("", ids.sha256_file(path))
        else:
            self.skipTest("this user can read a 0000 file (running as root?)")

    def test_streaming_matches_hashing_the_whole_thing(self):
        """Chunked reads must not change the digest — asserted across a chunk boundary."""
        data = os.urandom(300000)
        path = os.path.join(self.tmp, "big")
        with open(path, "wb") as handle:
            handle.write(data)
        self.assertEqual(ids.sha256_bytes(data), ids.sha256_file(path))
        self.assertEqual(ids.sha256_bytes(data), ids.sha256_file(path, chunk=7))

    def test_text_and_bytes_agree_for_utf8(self):
        self.assertEqual(ids.sha256_bytes("caf\u00e9".encode("utf-8")),
                         ids.sha256_text("caf\u00e9"))


if __name__ == "__main__":
    unittest.main()
