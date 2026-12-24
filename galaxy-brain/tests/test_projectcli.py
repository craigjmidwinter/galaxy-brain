"""`gb project register | list | show | state | open | evict | evictable`, driven through `projectcli.main`."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import galaxybrain
from galaxybrain import bus, clearance, events, federation, projectcli, projectops, projects

FILE = """version: 1
project: demo
remote: git@github.com:example/demo.git
runbook: RUNBOOK.md
roles:
  builder:
    instructions: roles/builder.md
    model: claude-sonnet-5
lifecycle:
  states:
    paused:
      places: false
      reaps_idle: false
      evicts: false
      quiet: true
sessions:
  - name: build
    kind: lane
    role: builder
    labels:
      note: "SECRET free words"
    lane:
      ref: "SECRET ref words"
      ttl: 14d
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        saved = galaxybrain.redirect_state(self.tmp)
        self.addCleanup(galaxybrain.restore_env, saved)
        self.bus = os.path.join(self.tmp, "events.jsonl")
        patcher = mock.patch.object(federation, "is_conductor", return_value=True)
        self.is_conductor = patcher.start()
        self.addCleanup(patcher.stop)

    def source(self, text=FILE, name="src.yml"):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as handle:
            handle.write(text.encode("utf-8"))
        return path

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = projectcli.main(list(argv), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def refused(self, reason, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, out), (2, ""), err)
        self.assertTrue(err.startswith("gb project: refused (%s): " % reason), err)
        return err

    def register(self, text=FILE, *extra):
        return self.ok("register", "-f", self.source(text), "--by", "alice", *extra)


class RegisterTest(Base):
    def test_register(self):
        digest = hashlib.sha256(FILE.encode("utf-8")).hexdigest()
        self.assertEqual(self.register(), "registered demo sha256:%s lanes=1\n" % digest[:12])
        self.assertEqual(projects.get("demo")[0]["registered_by"], "alice")

    def test_default_file_and_user(self):
        self.source(name=".fabric.yml")
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)
        with mock.patch.dict(os.environ, {"USER": "ada"}):
            self.ok("register")
        self.assertEqual(projects.get("demo")[0]["registered_by"], "ada")

    def test_no_file(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)
        code, out, err = self.run_cli("register")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no project file found", err)

    def test_ack_repo_config(self):
        self.register(FILE, "--ack-repo-config", "AGENTS.md, .codex")
        self.assertEqual(projects.get("demo")[0]["repo_config_ack"], [".codex", "AGENTS.md"])
        self.assertIn("repo_config_ack: .codex, AGENTS.md\n", self.ok("show", "demo"))
        err = self.refused("bad-file", "register", "-f", self.source(),
                           "--ack-repo-config", "CLAUDE.md")
        self.assertIn("repo_config_ack entries must be one of", err)

    def test_refusals_do_not_quote_the_file(self):
        cases = (
            "version: 1\nproject: SECRET words\n",
            FILE.replace("ref: \"SECRET ref words\"", "ttl2: \"SECRET words\"\n      SECRET words: 1"),
            FILE.replace("name: build", "name: SECRET words"),
            FILE.replace("remote: git@github.com:example/demo.git", "remote: SECRET words"),
            "version: 1\nSECRET words\n",
            "version: 1\nproject: [a] SECRET words\n",
        )
        for text in cases:
            err = self.refused("bad-file", "register", "-f", self.source(text))
            self.assertNotIn("SECRET", err)
        self.assertEqual(projects.list_all(), [])

    def test_bad_id_missing_file_and_not_conductor(self):
        self.refused("bad-id", "register", "-f", self.source(FILE.replace("demo\n", "Demo\n")))
        self.refused("bad-file", "register", "-f", os.path.join(self.tmp, "absent"))
        self.is_conductor.return_value = False
        self.refused("not-conductor", "register", "-f", self.source())

    def test_write_failure_is_a_fixed_message(self):
        with mock.patch.object(projects, "register", side_effect=OSError("SECRET")):
            code, _out, err = self.run_cli("register", "-f", self.source())
        self.assertEqual((code, err), (
            2, "gb project: could not read or write the project state or the bus\n"))


class ListShowTest(Base):
    def test_list(self):
        self.assertEqual(self.ok("list").split(),
                         ["PROJECT", "STATE", "SINCE", "LANES", "REMOTE"])
        self.assertEqual(json.loads(self.ok("list", "--json")), [])
        self.register()
        self.assertEqual(self.ok("list").splitlines()[1].split(),
                         ["demo", "active", "-", "1", "git@github.com:example/demo.git"])
        self.assertEqual(json.loads(self.ok("list", "--json")), [{
            "id": "demo", "state": "active", "since": None, "lanes": ["build"],
            "remote": "git@github.com:example/demo.git",
            "file_sha256": hashlib.sha256(FILE.encode("utf-8")).hexdigest()}])

    def test_show(self):
        self.register()
        text = self.ok("show", "demo")
        for part in ("project demo", "state: active", "builder instructions=roles/builder.md",
                     "build session=demo--build role=builder", "ttl=14d"):
            self.assertIn(part, text)
        self.assertNotIn("SECRET", text)
        raw = self.ok("show", "demo", "--json")
        self.assertNotIn("SECRET", raw)
        shown = json.loads(raw)
        self.assertEqual(shown["record"]["id"], "demo")
        self.assertEqual(shown["state"], "active")
        self.assertEqual(shown["roles"]["builder"]["model"], "claude-sonnet-5")
        self.assertEqual(shown["lanes"][0]["lane"]["ref"], projectcli.HIDDEN)
        self.assertEqual(shown["lanes"][0]["labels"], {"note": projectcli.HIDDEN})

    def test_remote_credentials_are_not_printed(self):
        # `register` refuses such a remote; a record written before it did may still hold one.
        self.register()
        path = os.path.join(projects.projects_dir(), "demo", "record.json")
        with open(path, "r", encoding="utf-8") as handle:
            record = json.load(handle)
        record["remote"] = "https://me:hunter2@example.com/demo.git"
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        for argv in (("list",), ("list", "--json"), ("show", "demo"), ("show", "demo", "--json")):
            text = self.ok(*argv)
            self.assertNotIn("hunter2", text)
            self.assertIn("https://example.com/demo.git", text)

    def test_edited_pinned_file_declares_nothing(self):
        self.register()
        with open(os.path.join(projects.projects_dir(), "demo", "fabric.yml"), "ab") as handle:
            handle.write(b"# edited\n")
        self.assertIn("problem: %s" % projects.SHA_MISMATCH, self.ok("show", "demo"))
        self.assertEqual(json.loads(self.ok("list", "--json"))[0]["lanes"], [])
        self.assertIn("?", self.ok("list").splitlines()[1].split())

    def test_unknown(self):
        self.refused("unknown-project", "show", "nope")
        self.refused("unknown-project", "show", "../x")


class StateTest(Base):
    def setUp(self):
        Base.setUp(self)
        self.register()

    def test_print(self):
        self.assertEqual(self.ok("state", "demo"),
                         "demo active places=yes reaps_idle=no evicts=no quiet=no\n")

    def test_set_and_reason_stays_off_the_bus(self):
        self.assertEqual(self.ok("state", "demo", "dormant", "--reason", "SECRET why"),
                         "demo: active -> dormant\n")
        self.assertIn("dormant places=no reaps_idle=yes", self.ok("state", "demo"))
        self.assertEqual(json.loads(self.ok("list", "--json"))[0]["state"], "dormant")
        self.assertIsInstance(json.loads(self.ok("list", "--json"))[0]["since"], int)
        with open(self.bus, encoding="utf-8") as handle:
            self.assertNotIn("SECRET", handle.read())

    def test_needs_grant(self):
        self.ok("state", "demo", "paused")
        code, out, err = self.run_cli("state", "demo", "active", "--by", "alice")
        self.assertEqual((code, out, err), (
            2, "", "stem-grant check alice project-wake demo --emit-clearance\n"))
        self.assertEqual(projects.read_states()["demo"]["state"], "paused")
        cleared = {"id": "c-0123456789ab"}
        with mock.patch.object(clearance, "find", return_value=cleared):
            self.assertEqual(self.ok("state", "demo", "active"), "demo: paused -> active\n")

    def test_refusals(self):
        self.refused("already", "state", "demo", "active")
        self.refused("unknown-state", "state", "demo", "nope")
        self.refused("unknown-project", "state", "other")
        self.refused("unknown-project", "state", "other", "dormant")
        self.is_conductor.return_value = False
        self.refused("not-conductor", "state", "demo", "dormant")


class ParserTest(Base):
    def test_usage_errors_return_2(self):
        for argv in ((), ("bogus",), ("show",)):
            code, out, err = self.run_cli(*argv)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("gb project", err)
        self.assertEqual(self.run_cli("--help")[0], 0)


class PassthroughTest(Base):
    def test_bin_gb_reaches_projectcli(self):
        self.register()
        env = dict(os.environ, CC_COCKPIT_STATE=self.tmp, HOME=self.tmp)
        with contextlib.suppress(KeyError):
            del env["PYTHONPATH"]
        done = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "bin", "gb"), "project", "list", "--json"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([row["id"] for row in json.loads(done.stdout.decode("utf-8"))],
                         ["demo"])


class Remote(Base):
    """`open` and `evict`: the request is faked, the answer comes through the `read` seam."""

    REQ = "r-0123456789ab"

    def setUp(self):
        super().setUp()
        self.ok("register", "-f", self.source(), "--by", "op")
        self.sent = []
        self.clock = [0.0]
        for name, kind in (("request_open", projectops.OPEN), ("request_evict", projectops.EVICT)):
            patcher = mock.patch.object(projectops, name, self._request(kind))
            patcher.start()
            self.addCleanup(patcher.stop)

    def _request(self, kind):
        def request(*args):
            self.sent.append((kind,) + args)
            return {"state": kind, "proj": {"req_id": self.REQ}}
        return request

    def answer(self, state, req_id=REQ, **fields):
        payload = dict(fields, id="demo", name="_main", req_id=req_id)
        ev = events.project_event(state, "demo", payload, "SECRET prose", "runner/n1")
        ev["ts"] = 1                                  # a slow clock must not matter
        return json.dumps(ev) + "\n"

    def wait(self, answers, *argv):
        out, err = io.StringIO(), io.StringIO()

        def sleep(seconds):
            self.clock[0] += seconds

        code = projectcli.main(list(argv), out=out, err=err, read=lambda off: (answers, off),
                               sleep=sleep, now=lambda: self.clock[0])
        for text in (out.getvalue(), err.getvalue()):
            self.assertNotIn("SECRET", text)
            self.assertNotIn("example/demo", text)
        return code, out.getvalue(), err.getvalue()

    def test_opened(self):
        sha = "a" * 40
        text = self.answer("project-opened", sha=sha, path="/w/demo/_main", created=True)
        code, out, err = self.wait(text, "open", "demo", "--node", "n1")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("opened demo/_main at %s on n1" % sha[:12], out)
        self.assertIn("path: /w/demo/_main", out)
        self.assertEqual(self.sent, [(projectops.OPEN, "demo", "_main",
                                      "git@github.com:example/demo.git", "HEAD", "", "n1")])
        code, out, _err = self.wait(text, "open", "demo", "--node", "n1", "--json")
        self.assertEqual((code, json.loads(out)["result"]), (0, "opened"))

    def test_open_refused_and_free_text_hidden(self):
        text = self.answer("project-open-refused", rule="busy", rules=["busy", "SECRET words"])
        code, out, err = self.wait(text, "open", "demo", "--node", "n1")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("open refused on n1: busy, ...", err)

    def test_timeout_ignores_another_requests_answer(self):
        other = self.answer("project-opened", req_id="r-ffffffffffff", sha="a" * 40)
        code, out, err = self.wait(other, "open", "demo", "--node", "n1", "--wait", "7")
        self.assertEqual((code, out), (3, ""))
        self.assertEqual(err, "requested; no answer from n1 in 7s\n")
        self.assertEqual(self.clock[0], 7)

    def test_state_gate_sends_nothing(self):
        self.ok("state", "demo", "paused", "--by", "op")
        code, _out, err = self.wait("", "open", "demo", "--node", "n1")
        self.assertEqual(code, 2)
        self.assertIn("refused (state): project demo is paused", err)
        self.assertEqual(self.sent, [])
        # evict is not gated by state
        code, _out, _err = self.wait(self.answer("project-evicted", freed_bytes=5),
                                     "evict", "demo", "--node", "n1")
        self.assertEqual(code, 0)

    def test_unknown_project_and_request_refusal(self):
        for verb in ("open", "evict"):
            code, _out, err = self.wait("", verb, "nope", "--node", "n1")
            self.assertEqual(code, 2)
            self.assertIn("unknown-project", err)
        self.assertEqual(self.sent, [])
        refusal = projectops.ProjectOpsError("unknown-node")
        with mock.patch.object(projectops, "request_open", side_effect=refusal):
            code, _out, err = self.wait("", "open", "demo", "--node", "n9")
        self.assertEqual(code, 2)
        self.assertIn("refused (unknown-node)", err)

    def test_evicted_and_refused_with_every_rule(self):
        code, out, err = self.wait(self.answer("project-evicted", freed_bytes=42),
                                   "evict", "demo", "--node", "n1", "--name", "build")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("evicted demo/build on n1, freed 42 bytes", out)
        self.assertEqual(self.sent, [(projectops.EVICT, "demo", "build", "n1")])
        text = self.answer("project-evict-refused", rule="dirty",
                           rules=["dirty", "untracked", "unpushed"])
        code, out, err = self.wait(text, "evict", "demo", "--node", "n1")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("evict refused on n1: dirty, untracked, unpushed", err)


class Evictable(Base):
    NOW = 2000000000
    OLD = NOW - 30 * 86400

    def opened(self, name, ts=None, state="project-opened"):
        ev = events.project_event(state, "demo", {"id": "demo", "name": name}, "x", "runner/n1")
        ev["ts"] = self.OLD if ts is None else ts
        self.assertTrue(bus.append(ev))

    def observed(self, name, age=10, source="runner/n1", **fields):
        payload = dict({"node": "n1", "rules": [], "session_live": False, "bytes": 100,
                        "last_commit_ts": self.OLD, "stream_mtime": self.OLD}, **fields)
        ev = events.lane_event("lane-observed", "demo", name, payload, "x", source)
        ev["ts"] = self.NOW - age
        self.assertTrue(bus.append(ev))

    def rows(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = projectcli.main(["evictable", "--json"] + list(argv), out=out, err=err,
                               now=lambda: self.NOW)
        self.assertEqual((code, err.getvalue()), (0, ""))
        return {row["name"]: row for row in json.loads(out.getvalue())}

    def test_listing(self):
        for name in ("clean", "dirty", "stale", "unseen", "recent", "live", "gone", "forged"):
            self.opened(name)
        self.observed("clean")
        self.observed("dirty", rules=["dirty"])
        self.observed("stale", age=projectcli.STALE_S + 1)
        self.observed("recent", stream_mtime=self.NOW - 60)
        self.observed("live", session_live=True)
        self.observed("gone")
        self.opened("gone", state="project-evicted")
        self.observed("forged", source="runner/other")
        rows = self.rows()
        self.assertEqual(sorted(rows), ["clean", "forged", "unseen"])
        self.assertEqual(rows["clean"], {"node": "n1", "project": "demo", "name": "clean",
                                         "last_activity": self.OLD, "bytes": 100,
                                         "safety": "safe"})
        self.assertEqual(rows["unseen"]["safety"], "unknown")
        self.assertEqual(rows["forged"]["safety"], "unknown")
        self.assertNotIn("clean", self.rows("--days", "60"))

        out = io.StringIO()
        self.assertEqual(projectcli.main(["evictable"], out=out, now=lambda: self.NOW), 0)
        self.assertIn("safety: unknown", out.getvalue())
        self.assertIn("1 evictable, 2 unknown", out.getvalue())

    def test_empty_bus_and_read_only(self):
        self.assertEqual(self.rows(), {})
        self.assertFalse(os.path.exists(bus.bus_path()))

    def test_the_stale_constant_matches_lanes(self):
        try:
            from galaxybrain import lanes
        except ImportError:
            self.skipTest("lanes (LN-02) is not on this branch")
        self.assertEqual(projectcli.STALE_S, lanes.STALE_S)


if __name__ == "__main__":
    unittest.main()
