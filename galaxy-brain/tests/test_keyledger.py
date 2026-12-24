"""keyledger: the transition table, the fold's refusals, and the title the door will accept."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from galaxybrain import bus, events, keyledger

# Copied from the KA-05 story (the key-admin door's TITLE pattern), planned and not yet built.
DOOR_TITLE_RE = re.compile(r"^lane:[A-Za-z0-9_-]{1,64}@[a-z0-9-]{1,40} "
                           r"tmpl:[a-z0-9-]{1,32} spec:[0-9a-f]{8}$")

ADDED = {"fingerprint": "SHA256:" + "A" * 43, "forge_id": 7}

#: How to reach each state from `requested`.
PATHS = {
    "requested": (),
    "added": ("added",),
    "in-use": ("added", "in-use"),
    "revoke-pending": ("added", "revoke-pending"),
    "revoked": ("added", "revoke-pending", "revoked"),
    "revoke-failed": ("added", "revoke-pending", "revoke-failed"),
}

ALLOWED = (
    ("requested", "added"), ("requested", "revoked"), ("added", "in-use"),
    ("added", "revoke-pending"), ("in-use", "revoke-pending"), ("revoke-pending", "revoked"),
    ("revoke-pending", "revoke-failed"), ("revoke-failed", "revoke-pending"),
)


class Ledger:
    """An in-memory bus: the injected append, and the fold of what it took."""

    def __init__(self):
        self.lines = []

    def append(self, ev):
        self.lines.append(json.dumps(ev))
        return True

    def fold(self):
        return keyledger.fold(self.lines)

    def request(self, **kw):
        args = dict(repo="org/repo", node="l1", lane="proj/one", template="dev",
                    spec_sha8="0123abcd", by="operator")
        args.update(kw)
        return keyledger.request(append=self.append, **args)["key_id"]

    def move(self, key_id, to, **fields):
        if to == "added" and not fields:
            fields = ADDED
        return keyledger.transition(key_id, to, "operator", fold_now=self.fold(),
                                    append=self.append, **fields)

    def at(self, state):
        key_id = self.request()
        for step in PATHS[state]:
            self.move(key_id, step)
        return key_id


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.bus = os.path.join(tmp, "events.jsonl")
        env = mock.patch.dict(os.environ, {"GB_STATE": tmp, "GB_BUS": self.bus})
        env.start()
        self.addCleanup(env.stop)


class Transitions(Base):
    def test_every_allowed_transition(self):
        for source, to in ALLOWED:
            with self.subTest(source=source, to=to):
                ledger = Ledger()
                key_id = ledger.at(source)
                record = ledger.move(key_id, to)
                self.assertEqual(record["state"], to)
                self.assertEqual(ledger.fold()[key_id], record)

    def test_every_disallowed_transition_appends_nothing(self):
        for source in keyledger.STATES:
            for to in keyledger.STATES + ("orphan", "nonsense"):
                if (source, to) in ALLOWED:
                    continue
                with self.subTest(source=source, to=to):
                    ledger = Ledger()
                    key_id = ledger.at(source)
                    before = list(ledger.lines)
                    with self.assertRaises(keyledger.LedgerError) as caught:
                        ledger.move(key_id, to)
                    self.assertEqual(caught.exception.code, "bad-transition")
                    self.assertEqual(ledger.lines, before)

    def test_unknown_key(self):
        ledger = Ledger()
        with self.assertRaises(keyledger.LedgerError):
            ledger.move("k-000000000000", "added")
        self.assertEqual(ledger.lines, [])

    def test_bad_fields_append_nothing(self):
        ledger = Ledger()
        for name, value in (("repo", "org"), ("repo", "org/repo\n"), ("node", "L1"),
                            ("lane", "proj"), ("lane", "proj.x/one"), ("lane", "p/" + "n" * 64),
                            ("template", "a b"), ("spec_sha8", "0123ABCD"), ("write", 1),
                            ("by", "two words")):
            with self.subTest(name=name, value=value):
                with self.assertRaises(keyledger.LedgerError):
                    ledger.request(**{name: value})
        self.assertEqual(ledger.lines, [])
        key_id = ledger.request()
        for fields in ({"forge_id": 7}, dict(ADDED, forge_id="7"), dict(ADDED, forge_id=True),
                       dict(ADDED, fingerprint="SHA256:short"), dict(ADDED, repo="o/r")):
            with self.subTest(fields=fields):
                with self.assertRaises(keyledger.LedgerError):
                    ledger.move(key_id, "added", **fields)
        self.assertEqual(len(ledger.lines), 1)

    def test_repo_shape(self):
        ledger = Ledger()
        for repo in ("../..", "../r", "o/..", "o/.", ".git/x", "o/.git", "-x/y", "o/-y",
                     "o/r/s", "o/" + "r" * 101, "o" * 101 + "/r", "o" * 70 + "/" + "r" * 70):
            with self.subTest(repo=repo):
                with self.assertRaises(keyledger.LedgerError):
                    ledger.request(repo=repo)
        self.assertEqual(ledger.lines, [])
        for repo in ("Org-1/repo.name_x", "o/r.git", "o" * 69 + "/" + "r" * 70):
            with self.subTest(repo=repo):
                ledger.request(repo=repo)

    def test_failed_append_raises(self):
        with self.assertRaises(keyledger.LedgerError) as caught:
            keyledger.request("o/r", "l1", "p/n", "dev", "0123abcd", "op", append=lambda ev: False)
        self.assertEqual(caught.exception.code, "append-failed")

    def test_events_validate_and_carry_ids_only(self):
        ledger = Ledger()
        key_id = ledger.at("revoke-failed")
        ledger.move(key_id, "revoke-pending")
        ledger.move(key_id, "revoked")
        for line in ledger.lines:
            ev = json.loads(line)
            self.assertEqual(events.validate(ev), [])
            self.assertEqual(ev["session"], "key/" + key_id)
            self.assertEqual(ev["source"], "gb-keys")
            self.assertEqual(ev["msg"], "key %s %s" % (key_id, ev["state"][len("key-"):]))


class Fold(Base):
    def test_replayed_lines_change_nothing(self):
        ledger = Ledger()
        key_id = ledger.at("revoke-failed")
        ledger.move(key_id, "revoke-pending")
        ledger.move(key_id, "revoke-failed")
        want = ledger.fold()
        for line in list(ledger.lines):
            with self.subTest(line=line):
                self.assertEqual(keyledger.fold(ledger.lines + [line]), want)
        self.assertEqual(keyledger.fold(ledger.lines * 2), want)

    def test_mirrored_lines_are_ignored(self):
        ledger = Ledger()
        key_id = ledger.at("added")
        ledger.move(key_id, "revoke-pending")
        mirrored = [dict(json.loads(line), origin="peer") for line in ledger.lines]
        self.assertEqual(keyledger.fold(mirrored), {})
        folded = keyledger.fold(ledger.lines[:2] + mirrored[2:])
        self.assertEqual(folded[key_id]["state"], "added")

    def test_bad_lines_are_ignored(self):
        ledger = Ledger()
        ledger.at("requested")
        good = json.loads(ledger.lines[0])
        junk = ["", "not json", b"\xff\xfe", "[1]", None, 3, "[" * 100000,
                {"state": "key-added", "key": None, "ts": 1},
                {"state": ["key-added"]},
                dict(good, state="key-orphan"),
                dict(good, key=dict(good["key"], key_id=["x"]))]
        self.assertEqual(keyledger.fold(junk + ledger.lines + junk), ledger.fold())

    def test_read_streams_the_bus(self):
        self.assertEqual(keyledger.read(), {})
        record = keyledger.request("o/r", "l1", "p/n", "dev", "0123abcd", "op", write=True)
        bus.append(events.base("job/x", "job-done", msg="unrelated"))
        done = keyledger.transition(record["key_id"], "added", "op", **ADDED)
        self.assertEqual(keyledger.read(), {record["key_id"]: done})
        self.assertEqual(keyledger.read(self.bus), {record["key_id"]: done})

    def test_selectors(self):
        ledger = Ledger()
        ids = {state: ledger.at(state) for state in keyledger.STATES}
        other = ledger.request(lane="proj/two", template="ops")
        folded = ledger.fold()
        self.assertEqual(set(keyledger.by_template(folded, "ops")), {other})
        self.assertEqual(set(keyledger.by_lane(folded, "proj/one")), set(ids.values()))
        self.assertEqual(set(keyledger.live(folded)),
                         {ids[s] for s in ("added", "in-use", "revoke-pending", "revoke-failed")})


class Writers(Base):
    def test_racing_writers_apply_one_line_and_the_loser_is_told(self):
        key_id = keyledger.request("o/r", "l1", "p/n", "dev", "0123abcd", "op")["key_id"]
        keyledger.transition(key_id, "added", "op", **ADDED)
        # Each reader waits for the other after folding. Unlocked, both pass with the same fold;
        # locked, the second cannot read until the first has appended, so the wait times out.
        meet = threading.Barrier(2, timeout=0.5)
        real_read = keyledger.read

        def slow_read(*args):
            folded = real_read(*args)
            try:
                meet.wait()
            except threading.BrokenBarrierError:
                pass
            return folded

        won, lost = [], []

        def revoke(by):
            try:
                won.append(keyledger.transition(key_id, "revoke-pending", by))
            except keyledger.LedgerError as e:
                lost.append(e.code)

        with mock.patch.object(keyledger, "read", slow_read):
            threads = [threading.Thread(target=revoke, args=(by,)) for by in ("one", "two")]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(lost, ["bad-transition"])
        self.assertEqual(len(won), 1)
        self.assertEqual(keyledger.read()[key_id], won[0])
        with open(self.bus, "rb") as f:
            self.assertEqual(sum(b"key-revoke-pending" in line for line in f), 1)

    def test_a_held_lock_refuses_and_appends_nothing(self):
        with mock.patch.object(keyledger, "_LOCK_TIMEOUT_S", 0.05):
            with keyledger._writer_lock():
                with self.assertRaises(keyledger.LedgerError) as caught:
                    keyledger.request("o/r", "l1", "p/n", "dev", "0123abcd", "op")
        self.assertEqual(caught.exception.code, "lock-failed")
        self.assertEqual(keyledger.read(), {})


class QuietShape(Base):
    """Security review ruling L2: brainstem treats key-added and key-revoked as quiet ONLY when the
    line's source is exactly "gb-keys" and it has no `origin` key at all; every other shape wakes
    the Conductor. galaxy-brain may not import brainstem, so this pins the shape the ledger writes
    on its real append path, not brainstem's rule itself."""

    def test_added_and_revoked_carry_gb_keys_and_no_origin(self):
        key_id = keyledger.request("o/r", "l1", "p/n", "dev", "0123abcd", "op")["key_id"]
        for state, fields in (("added", ADDED), ("in-use", {}), ("revoke-pending", {}),
                              ("revoked", {})):
            keyledger.transition(key_id, state, "op", **fields)
        with open(self.bus) as f:
            lines = [json.loads(line) for line in f if '"key-' in line]
        self.assertEqual([e["state"] for e in lines],
                         ["key-requested", "key-added", "key-in-use", "key-revoke-pending",
                          "key-revoked"])
        self.assertEqual(keyledger.SOURCE, "gb-keys")
        for e in lines:
            self.assertEqual(e.get("source"), "gb-keys", e["state"])
            self.assertNotIn("origin", e, e["state"])


class Title(Base):
    def test_matches_the_door(self):
        for args in (("proj--one", "l1", "dev", "0123abcd"),
                     ("P_" + "a" * 62, "n" * 40, "t" * 32, "ffffffff")):
            self.assertIsNotNone(DOOR_TITLE_RE.fullmatch(keyledger.title_for(*args)))

    def test_request_titles_with_the_session_name(self):
        ledger = Ledger()
        key_id = ledger.request()
        record = ledger.fold()[key_id]
        self.assertEqual(record["lane"], "proj/one")
        self.assertEqual(record["title"], "lane:proj--one@l1 tmpl:dev spec:0123abcd")
        self.assertIsNotNone(DOOR_TITLE_RE.fullmatch(record["title"]))

    def test_lanes_that_would_share_a_title_are_refused(self):
        ledger = Ledger()
        for lane in ("a--b/c", "a/b--c", "a-/b", "a/-b"):
            with self.subTest(lane=lane):
                with self.assertRaises(keyledger.LedgerError):
                    ledger.request(lane=lane)
        self.assertEqual(ledger.lines, [])
        for lane in ("a-b/c", "a/b-c", "a_-b/c-_d"):
            with self.subTest(lane=lane):
                ledger.request(lane=lane)

    def test_refuses_what_the_door_would(self):
        with self.assertRaises(keyledger.LedgerError):
            keyledger.title_for("proj/one", "l1", "dev", "0123abcd")


if __name__ == "__main__":
    unittest.main()
