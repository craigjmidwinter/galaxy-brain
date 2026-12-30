"""galaxybrain.eyedevices and `gb peer-token accept-device` / `revoke` (eye plan SC-03).

What these pin, against the security review's conditions on SC-03 (B0-1, C1-C5, C15):

* C1: the digest is sha256 over the bearer's exact ASCII (one fixture vector, shared with the
  eye), and `verify` compares against every tombstone and every live record with
  `hmac.compare_digest`, with no early exit; the device name is checked after the digest;
* C2: a tombstoned digest is refused, even when a live record carrying it is put back by hand,
  and `accept-device` refuses it;
* C3: `--rotate` leaves `eye-read` only, and eye-act needs a new clearance;
* C5: a same-size rewrite within one second changes `stat_key()`;
* the 30-day edge, revoke then verify, an unsafe file, and every refusal of the CLI;
* no function returns a token, and nothing printed or put on the bus carries a digest.

Every value here is an obviously fake test value. Everything runs in a mkdtemp() state home.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import events, eyedevices  # noqa: E402

NOW = 1900000000
DAY = 86400
VECTOR = os.path.join(REPO_ROOT, "tests", "fixtures", "eye-device-token-vector.json")
CID = "c-0123456789ab"
CID2 = "c-ba9876543210"


def fake_bearer(device, fill):
    """An obviously fake bearer for `device`: 43 copies of one character."""
    return "eye1.%s.%s" % (device, fill * 43)


def digest_of(bearer):
    return hashlib.sha256(bearer.encode("ascii")).hexdigest()


D1 = digest_of(fake_bearer("laptop-eye", "A"))
D2 = digest_of(fake_bearer("laptop-eye", "B"))
D3 = digest_of(fake_bearer("tablet-eye", "C"))

POSIX_ONLY = unittest.skipIf(os.name == "nt", "owner and mode bits are POSIX; Windows uses the ACL helper")


class StoreCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-eyedev-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS", "CC_COCKPIT_STATE")
        saved = dict((k, os.environ.get(k)) for k in keys)

        def restore():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ.pop("CC_COCKPIT_STATE", None)
        eyedevices._cache.update(key=None, where=None, store=None)
        eyedevices._seen_noted.clear()

    def accept(self, name="laptop-eye", digest=D1, scope="eye-read", now=NOW, **kw):
        return eyedevices.accept(name, digest, scope, now, **kw)

    def raw(self, target):
        try:
            with open(target, "rb") as f:
                return f.read()
        except OSError:
            return b""

    def put_line(self, target, obj):
        """A hand edit, appended in place the way an agent would do it."""
        with open(target, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj) + "\n")
        os.chmod(target, 0o600)

    def bus_lines(self):
        try:
            with open(os.environ["GB_BUS"], encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []


class VectorTest(unittest.TestCase):
    """C1: one fixture vector pins exactly which bytes are hashed, for both sides."""

    def test_the_fixture_vector(self):
        with open(VECTOR, encoding="utf-8") as f:
            vec = json.load(f)
        bearer = vec["bearer"]
        self.assertEqual(vec["hashed_length"], len(bearer.encode("ascii")))
        self.assertEqual(vec["sha256"], hashlib.sha256(bearer.encode("ascii")).hexdigest())
        self.assertEqual(vec["sha256"], eyedevices.bearer_digest(bearer))
        self.assertEqual(vec["device"], eyedevices.token_device(bearer))
        self.assertEqual(vec["digest_id"], eyedevices.digest_id(vec["sha256"]))
        # nothing is added to the bytes: not a newline, not a prefix
        self.assertNotEqual(vec["sha256"], hashlib.sha256((bearer + "\n").encode("ascii")).hexdigest())

    def test_a_bearer_of_another_shape_is_never_hashed(self):
        good = fake_bearer("laptop-eye", "A")
        self.assertTrue(eyedevices.bearer_digest(good))
        for bad in ("", "eye1.laptop-eye." + "A" * 42, "eye1.laptop-eye." + "A" * 44,
                    "eye2.laptop-eye." + "A" * 43, "eye1.Laptop-eye." + "A" * 43,
                    "eye1.ab." + "A" * 43, "eye1.laptop-eye." + "A" * 42 + "=",
                    good + "\n", " " + good, None, 7):
            self.assertEqual("", eyedevices.bearer_digest(bad), repr(bad))

    def test_names_digests_and_ids(self):
        self.assertTrue(eyedevices.valid_name("laptop-eye"))
        for bad in ("ab", "a" * 33, "Laptop", "laptop_eye", "laptop eye", "", None):
            self.assertFalse(eyedevices.valid_name(bad), repr(bad))
        self.assertEqual(D1, eyedevices.normalize_digest("sha256:" + D1.upper()))
        self.assertEqual("", eyedevices.normalize_digest(D1[:-1]))
        self.assertTrue(eyedevices.digest_id(D1).startswith("d-"))
        self.assertNotIn(eyedevices.digest_id(D1)[2:], D1, "the id is a hash, not a prefix")


class AcceptVerifyTest(StoreCase):

    def test_accept_then_verify(self):
        done = self.accept()
        self.assertEqual("added", done["change"])
        self.assertEqual(("laptop-eye", ("eye-read",), NOW + 30 * DAY), eyedevices.verify(D1, NOW + 1))
        self.assertIsNone(eyedevices.verify(D2, NOW + 1))
        self.assertEqual((None, "unknown"), eyedevices.verify_detail(D2, NOW))

    @POSIX_ONLY
    def test_files_are_owner_only(self):
        self.accept()
        self.assertEqual(0o600, stat.S_IMODE(os.stat(eyedevices.path()).st_mode))
        eyedevices.revoke("laptop-eye", NOW)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(eyedevices.tombstones_path()).st_mode))

    def test_the_thirty_day_edge(self):
        self.accept()
        end = NOW + 30 * DAY
        self.assertIsNotNone(eyedevices.verify(D1, end - 1))
        self.assertEqual((None, "expired"), eyedevices.verify_detail(D1, end))
        self.assertEqual("expired", eyedevices.device_state("laptop-eye", end))

    def test_the_device_name_is_checked_after_the_digest(self):
        self.accept()
        self.assertEqual("ok", eyedevices.verify_detail(D1, NOW, name="laptop-eye")[1])
        self.assertEqual((None, "wrong-device"), eyedevices.verify_detail(D1, NOW, name="tablet-eye"))
        self.assertEqual((None, "unknown"), eyedevices.verify_detail(D2, NOW, name="laptop-eye"))
        # a bearer naming another device than the one its digest is recorded for
        self.accept(name="tablet-eye", digest=digest_of(fake_bearer("laptop-eye", "Z")))
        self.assertEqual("wrong-device", eyedevices.verify_bearer(fake_bearer("laptop-eye", "Z"), NOW)[1])
        self.assertEqual("ok", eyedevices.verify_bearer(fake_bearer("laptop-eye", "A"), NOW)[1])
        self.assertEqual("malformed", eyedevices.verify_bearer("Bearer nonsense", NOW)[1])

    def test_every_record_and_every_tombstone_is_compared(self):
        """C1: no early exit and no dict lookup: the comparison count does not depend on where,
        or whether, the digest matches."""
        self.accept(name="aaa-eye", digest=D3)
        self.accept(name="bbb-eye", digest=digest_of(fake_bearer("bbb-eye", "D")))
        self.accept()
        eyedevices.revoke("aaa-eye", NOW)
        self.accept(name="ccc-eye", digest=digest_of(fake_bearer("ccc-eye", "E")))
        store = eyedevices.load()
        want = len(store["live"]) + len(store["tombs"])
        for probe in (D1, D3, D2, store["live"][0]["digest"], store["live"][-1]["digest"]):
            with mock.patch.object(eyedevices.hmac, "compare_digest",
                                   side_effect=lambda a, b: a == b) as cmp:
                eyedevices.verify(probe, NOW)
            self.assertEqual(want, cmp.call_count, probe[:8])

    def test_refusals_write_nothing(self):
        self.accept()
        before = (self.raw(eyedevices.path()), self.raw(eyedevices.tombstones_path()))
        cases = [
            dict(name="LAPTOP"), dict(name="ab"), dict(digest="0" * 63), dict(digest=D1.upper()),
            dict(scope="eye-admin"),
            dict(),                                         # the name exists and no --rotate
            dict(name="tablet-eye"),                        # the digest is held by another device
            dict(name="tablet-eye", digest=D3, rotate=True),  # nothing to rotate
            dict(rotate=True),                              # rotate to the digest it already holds
            dict(scope="eye-act", rotate=True, clearance_id=CID),
            dict(scope="eye-act"),                          # no clearance id
            dict(scope="eye-act", clearance_id="c-nothex"),
            dict(scope="eye-act", digest=D2, clearance_id=CID),   # not the digest it holds
            dict(scope="eye-act", name="tablet-eye", digest=D3, clearance_id=CID),  # not a device
            dict(scope="eye-act", now=NOW + 30 * DAY, clearance_id=CID),  # expired
        ]
        for kw in cases:
            with self.assertRaises(ValueError, msg=repr(kw)):
                self.accept(**kw)
            self.assertEqual(before, (self.raw(eyedevices.path()), self.raw(eyedevices.tombstones_path())),
                             repr(kw))
        self.accept(scope="eye-act", clearance_id=CID)
        with self.assertRaises(ValueError):
            self.accept(scope="eye-act", clearance_id=CID2)      # already holds eye-act

    def test_eye_act_is_a_second_accept_of_the_same_digest(self):
        self.accept()
        done = self.accept(scope="eye-act", clearance_id=CID)
        self.assertEqual("scope-added", done["change"])
        self.assertEqual(("eye-read", "eye-act"), eyedevices.verify(D1, NOW)[1])
        self.assertEqual(NOW + 30 * DAY, eyedevices.verify(D1, NOW)[2], "eye-act does not extend the life")
        self.assertEqual("live-act", eyedevices.device_state("laptop-eye", NOW))


class RotateRevokeTest(StoreCase):

    def test_rotate_drops_eye_act(self):
        """C3: a rotated record holds eye-read only, whatever it held before."""
        self.accept()
        self.accept(scope="eye-act", clearance_id=CID)
        done = self.accept(digest=D2, now=NOW + DAY, rotate=True)
        self.assertEqual("rotated", done["change"])
        self.assertTrue(done["dropped_eye_act"])
        self.assertEqual(("laptop-eye", ("eye-read",), NOW + 31 * DAY), eyedevices.verify(D2, NOW + DAY))
        self.assertEqual((None, "revoked"), eyedevices.verify_detail(D1, NOW + DAY))
        self.assertEqual("live-read", eyedevices.device_state("laptop-eye", NOW + DAY))
        # getting eye-act back is a new accept with a new clearance
        self.assertEqual("scope-added", self.accept(digest=D2, scope="eye-act", clearance_id=CID2)["change"])

    def test_revoke_then_verify(self):
        self.accept()
        done = eyedevices.revoke("laptop-eye", NOW + 5)
        self.assertEqual({"name": "laptop-eye", "digest_id": eyedevices.digest_id(D1), "scopes": ["eye-read"]},
                         done)
        self.assertEqual((None, "revoked"), eyedevices.verify_detail(D1, NOW + 6))
        self.assertEqual("revoked", eyedevices.device_state("laptop-eye", NOW + 6))
        self.assertIsNone(eyedevices.revoke("laptop-eye", NOW + 7), "unknown now")
        self.assertIsNone(eyedevices.revoke("never-eye", NOW + 7))

    def test_a_tombstone_denies_a_record_put_back_by_hand(self):
        """C2: the tombstones are a deny list, not a history."""
        self.accept()
        record = json.loads(self.raw(eyedevices.path()).decode("utf-8").splitlines()[0])
        eyedevices.revoke("laptop-eye", NOW)
        self.put_line(eyedevices.path(), record)
        self.assertEqual(1, len(eyedevices.load()["live"]), "the hand-added record parses")
        self.assertEqual((None, "revoked"), eyedevices.verify_detail(D1, NOW + 1))
        with self.assertRaises(ValueError):
            self.accept(name="tablet-eye", digest=D1, now=NOW + 2)

    def test_accept_refuses_a_tombstoned_digest(self):
        self.accept()
        eyedevices.revoke("laptop-eye", NOW)
        with self.assertRaises(ValueError):
            self.accept(now=NOW + 1)
        self.assertEqual("added", self.accept(digest=D2, now=NOW + 1)["change"], "a new digest is fine")

    def test_a_crash_between_the_two_writes_still_refuses(self):
        """Tombstone first, then the live file: a digest in both is refused, never in neither."""
        self.accept()
        real = eyedevices._write_lines
        calls = []

        def once_then_die(target, lines):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("simulated crash")
            return real(target, lines)
        with mock.patch.object(eyedevices, "_write_lines", side_effect=once_then_die):
            with self.assertRaises(OSError):
                eyedevices.revoke("laptop-eye", NOW)
        self.assertEqual([eyedevices.tombstones_path(), eyedevices.path()], calls)
        eyedevices._cache.update(key=None, store=None)
        self.assertEqual((None, "revoked"), eyedevices.verify_detail(D1, NOW))


class FileSafetyTest(StoreCase):

    @POSIX_ONLY
    def test_an_unsafe_store_refuses_everything(self):
        self.accept()
        target = eyedevices.path()
        os.chmod(target, 0o600)                     # explicit: never the umask's say
        self.assertIsNotNone(eyedevices.verify(D1, NOW))
        os.chmod(target, 0o644)
        self.assertEqual((None, "store-unsafe"), eyedevices.verify_detail(D1, NOW))
        self.assertEqual("unsafe", eyedevices.device_state("laptop-eye", NOW))
        with self.assertRaises(ValueError):
            self.accept(name="tablet-eye", digest=D3)
        os.chmod(target, 0o600)
        self.assertIsNotNone(eyedevices.verify(D1, NOW))
        os.rename(target, target + ".real")
        os.symlink(target + ".real", target)
        self.assertEqual((None, "store-unsafe"), eyedevices.verify_detail(D1, NOW))
        self.assertIn("symlink", eyedevices.load()["why"])
        os.unlink(target)
        os.rename(target + ".real", target)
        with open(eyedevices.tombstones_path(), "w", encoding="utf-8") as f:
            f.write("x" * (eyedevices.MAX_BYTES + 1))
        os.chmod(eyedevices.tombstones_path(), 0o600)
        self.assertEqual((None, "store-unsafe"), eyedevices.verify_detail(D1, NOW))

    @POSIX_ONLY
    def test_the_store_is_written_owner_only_whatever_the_umask(self):
        old = os.umask(0o002)
        try:
            self.accept()
            self.accept(name="laptop-eye", digest=D2, rotate=True)
        finally:
            os.umask(old)
        for target in (eyedevices.path(), eyedevices.tombstones_path()):
            self.assertEqual(0o600, stat.S_IMODE(os.lstat(target).st_mode), target)
        self.assertIsNotNone(eyedevices.verify(D2, NOW))

    def test_a_mode_change_alone_changes_the_stat_key(self):
        """C5: the kernel's ctime is coarse, so two chmods in one tick can leave every time equal;
        the mode and owner are in the key so a cached trust verdict never outlives its bits."""
        real = os.lstat
        mode = [0o100600]

        def fake(target, *a, **k):
            st = real(target, *a, **k)
            fields = list(st)
            fields[stat.ST_MODE] = mode[0]
            return os.stat_result(fields)
        self.accept()
        with mock.patch.object(eyedevices.os, "lstat", fake):
            before = eyedevices.stat_key()
            mode[0] = 0o100644
            self.assertNotEqual(before, eyedevices.stat_key())

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() != 0, "needs root to chown")
    def test_another_owner_is_refused(self):
        self.accept()
        os.chown(eyedevices.path(), 65534, -1)
        self.assertEqual((None, "store-unsafe"), eyedevices.verify_detail(D1, NOW))

    def test_a_malformed_line_refuses_only_itself_and_duplicates_refuse_both(self):
        self.accept()
        self.put_line(eyedevices.path(), {"v": 1, "name": "tablet-eye", "digest": D3, "scopes": ["eye-act"],
                                          "accepted_at": NOW, "expires_at": NOW + DAY})
        self.put_line(eyedevices.path(), {"v": 1, "name": "x", "digest": D3})
        with open(eyedevices.path(), "a", encoding="utf-8") as f:
            f.write("{not json\n")
        store = eyedevices.load()
        self.assertEqual(3, store["malformed"])
        self.assertIsNotNone(eyedevices.verify(D1, NOW))
        self.assertIsNone(eyedevices.verify(D3, NOW), "eye-act without eye-read or a clearance never parses")
        with self.assertRaises(ValueError):
            self.accept(name="tablet-eye", digest=D3)      # a dirty store is not written over
        # two live records for one name: both refused
        os.unlink(eyedevices.path())
        self.accept()
        self.put_line(eyedevices.path(), {"v": 1, "name": "laptop-eye", "digest": D2, "scopes": ["eye-read"],
                                          "accepted_at": NOW, "expires_at": NOW + DAY})
        self.assertIsNone(eyedevices.verify(D1, NOW))
        self.assertIsNone(eyedevices.verify(D2, NOW))
        self.assertEqual("ambiguous", eyedevices.device_state("laptop-eye", NOW))

    def test_a_same_size_rewrite_within_a_second_changes_the_stat_key(self):
        """C5: (st_ino, st_size, st_mtime_ns, st_ctime_ns); writers replace by rename."""
        self.accept()
        size = os.path.getsize(eyedevices.path())
        before = eyedevices.stat_key()
        self.assertIsNotNone(eyedevices.verify(D1, NOW))
        t0 = time.time()
        text = self.raw(eyedevices.path()).decode("utf-8").replace(D1, D2)
        eyedevices._write_lines(eyedevices.path(), text.splitlines())
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(size, os.path.getsize(eyedevices.path()), "the same size")
        self.assertNotEqual(before, eyedevices.stat_key())
        self.assertIsNone(eyedevices.verify(D1, NOW), "the cache saw the change")
        self.assertIsNotNone(eyedevices.verify(D2, NOW))


class SnapshotDiffTest(StoreCase):

    def test_snapshot_carries_no_digest(self):
        self.accept()
        self.accept(name="tablet-eye", digest=D3)
        eyedevices.revoke("tablet-eye", NOW)
        snap = eyedevices.snapshot(NOW)
        self.assertEqual({"laptop-eye"}, set(snap["devices"]))
        self.assertEqual(["tablet-eye"], snap["revoked"])
        blob = json.dumps([snap, eyedevices.list_devices(NOW)])
        for d in (D1, D3):
            self.assertNotIn(d, blob)

    def test_diff(self):
        a = {"laptop-eye": {"digest_id": "d-1", "scopes": ["eye-read"], "expires_at": 5},
             "old-eye": {"digest_id": "d-2", "scopes": ["eye-read"], "expires_at": 5},
             "act-eye": {"digest_id": "d-3", "scopes": ["eye-read", "eye-act"], "expires_at": 5}}
        b = {"laptop-eye": {"digest_id": "d-1", "scopes": ["eye-read", "eye-act"], "expires_at": 9},
             "new-eye": {"digest_id": "d-4", "scopes": ["eye-read"], "expires_at": 5},
             "act-eye": {"digest_id": "d-5", "scopes": ["eye-read"], "expires_at": 9}}
        self.assertEqual([{"device": "act-eye", "change": "rotated"},
                          {"device": "laptop-eye", "change": "scope-added"},
                          {"device": "laptop-eye", "change": "expiry-changed"},
                          {"device": "new-eye", "change": "added"},
                          {"device": "old-eye", "change": "removed"}], eyedevices.diff(a, b))
        self.assertEqual([{"device": "act-eye", "change": "scope-removed"}],
                         eyedevices.diff({"act-eye": a["act-eye"]},
                                         {"act-eye": dict(a["act-eye"], scopes=["eye-read"])}))
        self.assertEqual([], eyedevices.diff(a, a))
        for c in eyedevices.diff(a, b):
            self.assertIn(c["change"], eyedevices.CHANGES)

    def test_last_seen_at_most_once_a_minute(self):
        self.assertTrue(eyedevices.note_seen("laptop-eye", NOW))
        self.assertFalse(eyedevices.note_seen("laptop-eye", NOW + 59))
        self.assertTrue(eyedevices.note_seen("laptop-eye", NOW + 60))
        self.assertEqual({"laptop-eye": NOW + 60}, eyedevices.last_seen())

    def test_the_store_hash_sees_a_same_size_edit_in_place_and_forget_rereads(self):
        """C5's stated limit and its closer: an edit in place (no rename) of the same size moves
        the whole-store hash, and forget() makes the next read see the bytes whatever the stat
        key says. The hash is 64 hex and is not any record's digest."""
        empty = eyedevices.store_hash()
        self.accept()
        before = eyedevices.store_hash()
        self.assertNotEqual(empty, before)
        self.assertIsNotNone(eyedevices.verify(D1, NOW))
        target = eyedevices.path()
        text = self.raw(target)
        with open(target, "r+b") as f:                  # in place: the inode is kept
            f.write(text.replace(D1.encode("ascii"), D2.encode("ascii")))
        self.assertEqual(len(text), os.path.getsize(target))
        after = eyedevices.store_hash()
        self.assertNotEqual(before, after)
        self.assertEqual(after, eyedevices.store_hash(), "the same bytes hash the same")
        self.assertRegex(after, r"\A[0-9a-f]{64}\Z")
        self.assertNotIn(after, (D1, D2))
        eyedevices.forget()
        self.assertIsNone(eyedevices.verify(D1, NOW))
        self.assertIsNotNone(eyedevices.verify(D2, NOW))


class CliCase(StoreCase):

    def setUp(self):
        StoreCase.setUp(self)
        loader = SourceFileLoader("gb_eyedevices_test", os.path.join(REPO_ROOT, "bin", "gb"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.cli = importlib.util.module_from_spec(spec)
        saved = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            loader.exec_module(self.cli)
        finally:
            sys.dont_write_bytecode = saved

    def run_cli(self, argv):
        saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        try:
            code = self.cli.main(argv)
            return code, sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr = saved

    def clearance_line(self, cid=CID, target="laptop-eye", expires_at=None, digest=D1, ts=None, drop=(), **over):
        """One line as `stem-grant check --emit-clearance --digest` writes it, then bent by the caller."""
        ts = int(time.time()) if ts is None else ts
        ev = {"ts": ts, "session": "operator", "state": "grant-clearance", "source": "stem-grant",
              "clearance": {"id": cid, "capability": "eye-act", "target": target, "actor": "operator",
                            "grant_id": "g-1", "verified": "signed", "digest": digest,
                            "expires_at": expires_at or int(time.time()) + 600}}
        ev["clearance"].update(over)
        for key in drop:
            (ev if key == "ts" else ev["clearance"]).pop(key)
        with open(os.environ["GB_BUS"], "a", encoding="utf-8") as f:
            f.write(json.dumps(ev) + "\n")


class CliTest(CliCase):

    def test_accept_device_writes_one_waking_line_with_no_digest(self):
        code, stdout, stderr = self.run_cli(["peer-token", "accept-device", "laptop-eye", D1,
                                             "--scope", "eye-read"])
        self.assertEqual(0, code, stderr)
        lines = self.bus_lines()
        self.assertEqual(["device-accepted"], [e["state"] for e in lines])
        ev = lines[0]
        self.assertEqual([], events.validate(ev))
        self.assertEqual("device/laptop-eye", ev["session"])
        self.assertEqual({"device", "scopes", "expires_at", "digest_id"}, set(ev["dev"]))
        for blob in (stdout, stderr, json.dumps(lines)):
            self.assertNotIn(D1, blob)
        self.assertIn(eyedevices.digest_id(D1), stdout)

    def test_eye_act_without_a_clearance_exits_2_and_writes_nothing(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        before = (self.raw(eyedevices.path()), self.raw(os.environ["GB_BUS"]))
        code, stdout, stderr = self.run_cli(["peer-token", "accept-device", "laptop-eye", D1,
                                             "--scope", "eye-act"])
        self.assertEqual(2, code)
        self.assertEqual("gb peer-token accept-device: eye-act for laptop-eye needs the operator's typed "
                         "grant (stem-grant, capability eye-act)\n", stderr)
        self.assertEqual(before, (self.raw(eyedevices.path()), self.raw(os.environ["GB_BUS"])))
        # a clearance for another device, or an expired one, does not count either
        self.clearance_line(target="tablet-eye")
        self.clearance_line(cid=CID2, expires_at=int(time.time()) - 1)
        self.assertEqual(2, self.run_cli(["peer-token", "accept-device", "laptop-eye", D1,
                                          "--scope", "eye-act"])[0])

    def test_eye_act_with_a_clearance_claims_it_once(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        self.clearance_line()
        code, stdout, stderr = self.run_cli(["peer-token", "accept-device", "laptop-eye", D1,
                                             "--scope", "eye-act"])
        self.assertEqual(0, code, stderr)
        granted = [e for e in self.bus_lines() if e["state"] == "device-scope-granted"]
        self.assertEqual(1, len(granted))
        self.assertEqual(CID, granted[0]["dev"]["clearance_id"])
        self.assertIn("pid", granted[0]["dev"]["by"])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "clearances", CID)))
        # the same clearance cannot grant a second device
        self.run_cli(["peer-token", "accept-device", "tablet-eye", D3, "--scope", "eye-read"])
        self.clearance_line(cid=CID, target="tablet-eye", digest=D3)
        self.assertEqual(2, self.run_cli(["peer-token", "accept-device", "tablet-eye", D3,
                                          "--scope", "eye-act"])[0])

    def test_eye_act_refuses_before_it_spends_a_clearance(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        self.clearance_line()
        code, _, stderr = self.run_cli(["peer-token", "accept-device", "laptop-eye", D2, "--scope", "eye-act"])
        self.assertEqual(1, code)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "clearances", CID)), "not spent")

    # ----- C-1: the spender checks the clearance itself -----

    EYE_ACT = ["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-act"]

    def refused_unspent(self, why):
        """`--scope eye-act` exits 2 naming `why`, with nothing claimed and nothing written."""
        before = (self.raw(eyedevices.path()), self.raw(os.environ["GB_BUS"]))
        code, stdout, stderr = self.run_cli(self.EYE_ACT)
        self.assertEqual((2, ""), (code, stdout), stderr)
        self.assertIn("the newest clearance was refused: " + why, stderr)
        self.assertNotIn(D1, stderr)
        self.assertEqual(before, (self.raw(eyedevices.path()), self.raw(os.environ["GB_BUS"])))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "clearances")), "nothing claimed")

    def test_eye_act_refuses_a_clearance_that_is_not_bound(self):
        now = int(time.time())
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        for why, bent in (
                ("it names no actor", dict(actor="")),
                ("it names no actor", dict(actor="  ")),
                ("it names no actor", dict(actor=7)),
                ("it names no actor", dict(drop=("actor",))),
                ("it names no grant_id", dict(grant_id="")),
                ("it names no grant_id", dict(drop=("grant_id",))),
                ("it has no usable ts", dict(drop=("ts",))),
                ("it has no usable ts", dict(ts=str(now))),
                ("it has no usable ts", dict(ts=now + 0.5)),
                ("it has no usable ts", dict(ts=True)),
                ("its ts is in the future", dict(ts=now + 600, expires_at=now + 900)),
                ("it expires more than 3600 s after it was minted", dict(ts=now, expires_at=now + 3601)),
                ("it expires more than 3600 s after it was minted", dict(ts=now - 3000, expires_at=now + 900)),
                ("it carries no device digest", dict(drop=("digest",))),
                ("it carries no device digest", dict(digest="")),
                ("it carries no device digest", dict(digest=[D1])),
                ("it carries no device digest", dict(digest=D1[:-1])),
                ("it is for another device digest", dict(digest=D2)),
                # the line anyone could write before C-1: no digest, whatever it claims
                ("it carries no device digest", dict(verified="signed", drop=("digest",)))):
            with self.subTest(why=why, bent=sorted(bent)):
                with open(os.environ["GB_BUS"], "w", encoding="utf-8"):
                    pass
                self.clearance_line(**bent)
                self.refused_unspent(why)

    def test_eye_act_takes_the_longest_lifetime_and_the_digest_in_any_spelling(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        now = int(time.time())
        self.clearance_line(ts=now, expires_at=now + 3600, digest="SHA256:" + D1.upper())
        code, _, stderr = self.run_cli(self.EYE_ACT)
        self.assertEqual(0, code, stderr)

    def test_a_bad_newest_clearance_neither_hides_a_good_one_nor_is_spent(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        self.clearance_line()
        self.clearance_line(cid=CID2, digest=D2)
        self.clearance_line(digest=D2)                       # even one that reuses the good one's id
        code, _, stderr = self.run_cli(self.EYE_ACT)
        self.assertEqual(0, code, stderr)
        self.assertEqual([CID], os.listdir(os.path.join(self.tmp, "clearances")))
        self.assertEqual(CID, self.bus_lines()[-1]["dev"]["clearance_id"])

    def test_a_clearance_is_not_spent_twice_by_changing_gb_state(self):
        """The claim is kept beside the bus: another GB_STATE over the same bus finds it spent."""
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        self.clearance_line()
        self.assertEqual(0, self.run_cli(self.EYE_ACT)[0])
        other = tempfile.mkdtemp(prefix="gb-eyedev-other-")
        self.addCleanup(shutil.rmtree, other, True)
        os.environ["GB_STATE"] = os.environ["FABRIC_STATE"] = other
        self.assertEqual(0, self.run_cli(["peer-token", "accept-device", "laptop-eye", D1,
                                          "--scope", "eye-read"])[0], "a second store, the same device")
        self.assertEqual(2, self.run_cli(self.EYE_ACT)[0])
        self.assertEqual(["eye-read"], [r["scopes"] for r in eyedevices.load()["live"]][0])
        self.assertFalse(os.path.exists(os.path.join(other, "clearances")))
        if os.name == "posix":
            # nor through a symlink to the bus in another directory
            link = os.path.join(other, "events.jsonl")
            os.symlink(os.environ["GB_BUS"], link)
            os.environ["GB_BUS"] = os.environ["FABRIC_BUS"] = link
            self.assertEqual(2, self.run_cli(self.EYE_ACT)[0])

    def test_a_claim_that_cannot_be_recorded_grants_nothing(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        self.clearance_line()
        with open(os.path.join(self.tmp, "clearances"), "w", encoding="utf-8"):
            pass                                             # a file stands where the directory goes
        code, _, stderr = self.run_cli(self.EYE_ACT)
        self.assertEqual(1, code)
        self.assertIn("could not be claimed", stderr)
        self.assertEqual(["eye-read"], eyedevices.load()["live"][0]["scopes"])

    def test_rotate_with_eye_act_is_refused(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        code, _, stderr = self.run_cli(["peer-token", "accept-device", "laptop-eye", D2,
                                        "--scope", "eye-act", "--rotate"])
        self.assertEqual(2, code)
        self.assertIn("--rotate yields eye-read only", stderr)

    def test_rotate_writes_device_rotated(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        self.assertEqual(1, self.run_cli(["peer-token", "accept-device", "laptop-eye", D2,
                                          "--scope", "eye-read"])[0], "exists without --rotate")
        code, _, stderr = self.run_cli(["peer-token", "accept-device", "laptop-eye", D2,
                                        "--scope", "eye-read", "--rotate"])
        self.assertEqual(0, code, stderr)
        ev = self.bus_lines()[-1]
        self.assertEqual("device-rotated", ev["state"])
        self.assertFalse(ev["dev"]["dropped_eye_act"])

    def test_revoke(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        code, stdout, stderr = self.run_cli(["peer-token", "revoke", "laptop-eye"])
        self.assertEqual(0, code, stderr)
        ev = self.bus_lines()[-1]
        self.assertEqual("device-revoked", ev["state"])
        self.assertEqual({"device", "scopes", "digest_id"}, set(ev["dev"]))
        self.assertIsNone(eyedevices.verify(D1, int(time.time())))
        self.assertEqual(1, self.run_cli(["peer-token", "revoke", "laptop-eye"])[0], "unknown now")
        self.assertEqual(1, self.run_cli(["peer-token", "revoke", "never-eye"])[0])

    def test_bad_input_is_refused(self):
        for argv in (["laptop-eye", "abc", "--scope", "eye-read"],
                     ["LAPTOP", D1, "--scope", "eye-read"]):
            code, _, _ = self.run_cli(["peer-token", "accept-device"] + argv)
            self.assertEqual(1, code, argv)
        self.assertEqual([], self.bus_lines())

    def test_peers_lists_devices_without_a_digest(self):
        self.run_cli(["peer-token", "accept-device", "laptop-eye", D1, "--scope", "eye-read"])
        code, stdout, _ = self.run_cli(["peers", "--json"])
        self.assertEqual(0, code)
        doc = json.loads(stdout)
        self.assertEqual(["laptop-eye"], [d["name"] for d in doc["devices"]])
        self.assertIsNone(doc["devices"][0]["last_seen"])
        code, text, _ = self.run_cli(["peers"])
        self.assertIn("laptop-eye", text)
        for blob in (stdout, text):
            self.assertNotIn(D1, blob)

    def test_every_device_state_validates(self):
        for state in events.DEVICE_STATES:
            ev = events.device_event(state, "laptop-eye", {"digest_id": "d-0"}, "x", "gb")
            self.assertEqual([], events.validate(ev), state)
            self.assertEqual("laptop-eye", ev["dev"]["device"])
        with self.assertRaises(ValueError):
            events.device_event("job-done", "laptop-eye", {}, "x", "gb")

    def test_no_module_function_returns_a_digest_or_a_token(self):
        """There is no token to return; and the only function that hands back a record's digest
        is none: every result here is checked for the digest."""
        done = [self.accept(), self.accept(scope="eye-act", clearance_id=CID),
                self.accept(digest=D2, rotate=True, now=NOW + 1), eyedevices.revoke("laptop-eye", NOW + 2),
                eyedevices.snapshot(NOW), eyedevices.list_devices(NOW), eyedevices.verify(D2, NOW)]
        blob = json.dumps(done, default=str)
        for d in (D1, D2):
            self.assertNotIn(d, blob)


if __name__ == "__main__":
    unittest.main()
