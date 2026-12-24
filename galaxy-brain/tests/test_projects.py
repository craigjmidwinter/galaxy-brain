"""galaxybrain.projects: the pinned registry, the lifecycle fold, and the wake interlock."""
from __future__ import annotations

import hashlib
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
from galaxybrain import clearance, events, federation, projects

CID = "c-0123456789ab"
NOW = 1000000
FILE = """version: 1
project: demo
remote: git@github.com:example/demo.git
lifecycle:
  states:
    paused:
      places: false
      reaps_idle: false
      evicts: false
      quiet: true
    review:
      places: true
      reaps_idle: true
      evicts: false
      quiet: false
sessions:
  - name: main
    command: ["true"]
"""


def stub(capability, target):
    return {"id": CID}


def none_found(capability, target):
    return None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = galaxybrain.redirect_state(self.tmp)
        self.bus = os.path.join(self.tmp, "events.jsonl")
        patcher = mock.patch.object(federation, "is_conductor", return_value=True)
        self.is_conductor = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        galaxybrain.restore_env(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def source(self, text=FILE):
        path = os.path.join(self.tmp, "src.yml")
        with open(path, "wb") as handle:
            handle.write(text.encode("utf-8"))
        return path

    def register(self, text=FILE, **kw):
        kw.setdefault("now", NOW)
        return projects.register(self.source(text), "alice", **kw)

    def lines(self):
        try:
            with open(self.bus, "r", encoding="utf-8") as handle:
                return [json.loads(line) for line in handle]
        except FileNotFoundError:
            return []

    def refused(self, reason, func, *args, **kw):
        with self.assertRaises(projects.ProjectRefused) as ctx:
            func(*args, **kw)
        self.assertEqual(ctx.exception.reason, reason)
        self.assertIn(reason, projects.REASONS)
        return str(ctx.exception)

    def pinned(self, name="fabric.yml"):
        return os.path.join(projects.projects_dir(), "demo", name)


class RegistryTest(Base):
    def test_round_trip(self):
        record = self.register()
        digest = hashlib.sha256(FILE.encode("utf-8")).hexdigest()
        self.assertEqual(record, {
            "id": "demo", "remote": "git@github.com:example/demo.git", "file_sha256": digest,
            "source_path": os.path.join(self.tmp, "src.yml"), "registered_at": NOW,
            "registered_by": "alice", "repo_config_ack": []})
        got, pf = projects.get("demo")
        self.assertEqual(got, record)
        self.assertTrue(pf.ok, pf.problems)
        self.assertEqual(pf.project, "demo")
        self.assertEqual(projects.list_all(), [record])
        with open(self.pinned(), "rb") as handle:
            self.assertEqual(handle.read(), FILE.encode("utf-8"))
        ev, = self.lines()
        self.assertEqual(events.validate(ev), [])
        self.assertEqual(ev["state"], "project-registered")
        self.assertEqual(ev["proj"], {"id": "demo", "file_sha256": digest, "by": "alice",
                                      "remote": record["remote"]})

    def test_exact_bytes_are_pinned(self):
        text = FILE.replace("\n", "\r\n")
        self.register(text)
        with open(self.pinned(), "rb") as handle:
            self.assertEqual(handle.read(), text.encode("utf-8"))
        self.assertTrue(projects.get("demo")[1].ok)

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_files_are_private(self):
        self.register()
        for name in ("fabric.yml", "record.json"):
            self.assertEqual(stat.S_IMODE(os.stat(self.pinned(name)).st_mode), 0o600)

    def test_reregister_replaces_and_appends(self):
        self.register()
        record = self.register(FILE + "# changed\n")
        self.assertEqual(projects.get("demo")[0], record)
        self.assertTrue(projects.get("demo")[1].ok)
        self.assertEqual(len(self.lines()), 2)

    def test_list_is_sorted(self):
        self.register(FILE.replace("project: demo", "project: zeta"))
        self.register()
        self.assertEqual([r["id"] for r in projects.list_all()], ["demo", "zeta"])

    def nothing_written(self):
        self.assertFalse(os.path.exists(projects.projects_dir()))
        self.assertEqual(self.lines(), [])

    def test_bad_file(self):
        message = self.refused("bad-file", self.register, "version: 2\nproject: demo\n")
        self.assertIn("version must be 1", message)
        self.assertIn("; ", self.refused("bad-file", self.register, "version: 2\n"))
        self.refused("bad-file", projects.register, os.path.join(self.tmp, "no"), "alice")
        self.nothing_written()

    def test_a_remote_with_credentials_is_not_registered_or_quoted(self):
        text = FILE.replace("git@github.com:example/demo.git",
                            "https://user:s3cret@github.com/example/demo.git")
        message = self.refused("bad-file", self.register, text)
        self.assertIn("remote must not carry credentials", message)
        self.assertNotIn("s3cret", message)
        self.nothing_written()

    def test_a_remote_with_a_query_or_fragment_is_not_registered_or_quoted(self):
        for url in ("https://github.com/example/demo.git?access_token=SECRET",
                    "https://github.com/example/demo.git#SECRET"):
            text = FILE.replace("git@github.com:example/demo.git", '"%s"' % url)
            message = self.refused("bad-file", self.register, text)
            self.assertIn("without a query, fragment or control characters", message)
            self.assertNotIn("SECRET", message)
        self.nothing_written()

    def test_bad_id(self):
        for pid in ("Demo", "de_mo", "a" * 64):
            self.refused("bad-id", self.register,
                         FILE.replace("project: demo", "project: " + pid))
        self.nothing_written()

    def test_not_conductor(self):
        self.is_conductor.return_value = False
        self.refused("not-conductor", self.register)
        self.nothing_written()

    def test_repo_config_ack(self):
        self.refused("bad-file", self.register, repo_config_ack=("AGENTS.md", "CLAUDE.md"))
        self.nothing_written()
        record = self.register(repo_config_ack=("AGENTS.md", ".codex", "AGENTS.md"))
        self.assertEqual(record["repo_config_ack"], [".codex", "AGENTS.md"])
        self.assertEqual(projects.get("demo")[0]["repo_config_ack"], [".codex", "AGENTS.md"])
        self.assertEqual(projects.REPO_CONFIG_NAMES,
                         (".codex", ".claude", "AGENTS.md", ".mcp.json"))

    def test_sha_mismatch(self):
        self.register()
        with open(self.pinned(), "ab") as handle:
            handle.write(b"# edited\n")
        pf = projects.get("demo")[1]
        self.assertIn(projects.SHA_MISMATCH, pf.problems)
        self.refused("unknown-state", projects.effects, "paused", pf)

    def test_unknown(self):
        self.assertIsNone(projects.get("demo"))
        self.assertIsNone(projects.get("../demo"))
        self.assertEqual(projects.list_all(), [])


def changed(pid="demo", to="dormant", ts=NOW, **top):
    ev = {"ts": ts, "state": "project-state-changed",
          "proj": {"id": pid, "to": to, "by": "alice"}}
    ev.update(top)
    return json.dumps(ev)


class FoldTest(Base):
    def test_fold(self):
        lines = [
            changed(to="dormant"),
            changed(to="archived", ts=NOW + 1).encode("utf-8"),
            changed(to="active", ts=NOW + 2, origin="peer"),
            '{"state": "project-state-changed", broken',
            '["project-state-changed"]',
            json.dumps({"state": "project-state-changed", "ts": NOW, "proj": {"id": "demo"}}),
            changed(ts="soon"),
            b'\xff "project-state-changed"',
            "unrelated",
        ]
        self.assertEqual(projects.fold_states(lines),
                         {"demo": {"state": "archived", "since": NOW + 1, "by": "alice"}})

    def test_read_states(self):
        self.assertEqual(projects.read_states(), {})
        with open(self.bus, "w", encoding="utf-8") as handle:
            handle.write("noise\n" + changed() + "\n" + changed("other", "archived") + "\n")
        self.assertEqual(projects.read_states()["demo"]["state"], "dormant")
        self.assertEqual(projects.read_states(self.bus)["other"]["state"], "archived")


class StateTest(Base):
    def setUp(self):
        Base.setUp(self)
        self.register()

    def move(self, to, find=none_found, **kw):
        return projects.set_state("demo", to, "alice", find_clearance=find, **kw)

    def state(self):
        return projects.read_states().get("demo", {}).get("state", "active")

    def test_reducing_needs_nothing(self):
        def never(capability, target):
            raise AssertionError("no clearance wanted")

        ev = self.move("dormant", never, now=NOW + 5, reason="secret words")
        self.assertEqual(events.validate(ev), [])
        self.assertEqual(ev["msg"], "project demo: active -> dormant")
        self.assertEqual(ev["proj"], {"id": "demo", "from": "active", "to": "dormant",
                                      "by": "alice", "clearance_id": ""})
        self.assertNotIn("secret", json.dumps(self.lines()))
        self.assertEqual(projects.read_states()["demo"],
                         {"state": "dormant", "since": NOW + 5, "by": "alice"})
        self.move("archived", never)

    def test_wake_needs_grant(self):
        self.move("dormant")
        before = self.lines()
        self.refused("needs-grant", self.move, "active")
        self.assertEqual(self.lines(), before)

    def test_wake_with_clearance(self):
        self.move("dormant")
        calls = []

        def find(capability, target):
            calls.append((capability, target))
            return {"id": CID}

        ev = self.move("active", find)
        self.assertEqual(calls, [("project-wake", "demo")])
        self.assertEqual(ev["proj"]["clearance_id"], CID)
        self.assertEqual(events.validate(ev), [])
        self.assertEqual(self.lines()[-1]["proj"]["clearance_id"], CID)
        self.assertEqual(self.state(), "active")

    def test_lost_claim(self):
        self.move("dormant")
        self.assertTrue(clearance.claim(CID))
        before = self.lines()
        self.refused("needs-grant", self.move, "active", stub)
        self.assertEqual(self.lines(), before)

    def test_default_find_reads_the_bus(self):
        self.move("dormant")
        line = {"state": "grant-clearance", "source": "stem-grant",
                "clearance": {"id": CID, "capability": "project-wake", "target": "demo",
                              "expires_at": NOW + 60}}
        with open(self.bus, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
        ev = projects.set_state("demo", "active", "alice", now=NOW)
        self.assertEqual(ev["proj"]["clearance_id"], CID)

    def test_refusals(self):
        self.refused("unknown-project", projects.set_state, "nope", "dormant", "alice")
        self.refused("unknown-state", self.move, "frozen")
        self.refused("already", self.move, "active")
        self.is_conductor.return_value = False
        self.refused("not-conductor", self.move, "dormant")
        self.assertEqual(len(self.lines()), 1)

    def test_custom_states(self):
        pf = projects.get("demo")[1]
        self.assertEqual(projects.effects("paused", pf),
                         {"places": False, "reaps_idle": False, "evicts": False, "quiet": True})
        self.assertEqual(projects.effects("archived", pf), projects.BUILTIN["archived"])
        self.move("paused")
        self.refused("needs-grant", self.move, "review")
        self.assertEqual(self.move("review", stub)["proj"]["from"], "paused")

    def test_a_state_no_longer_declared_needs_a_grant_to_wake(self):
        self.move("paused")
        self.register("version: 1\nproject: demo\nsessions:\n  - name: main\n"
                      "    command: [\"true\"]\n")
        self.refused("needs-grant", self.move, "active")

    def test_failed_append_raises(self):
        with mock.patch.object(projects.bus, "append", return_value=False):
            with self.assertRaises(OSError):
                self.move("dormant")


if __name__ == "__main__":
    unittest.main()
