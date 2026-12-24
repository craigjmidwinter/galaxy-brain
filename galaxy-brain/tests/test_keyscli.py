"""`gb keys` against a fake door: the ledger, the door's argv, and what reaches the bus."""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from galaxybrain import bus, events, keyledger, keyscli, secretstore

FINGERPRINT = "SHA256:" + "A" * 43
PUBKEY = b"ssh-ed25519 AAAA" + b"B" * 64 + b"\n"


class FakeDoor:
    """The KA-05 verbs over a dict of forge keys. `fail` is {forge_id or repo: exit code}."""

    def __init__(self):
        self.keys = {}                  # forge_id -> (repo, title)
        self.calls = []
        self.stdin = []
        self.fail = {}
        self.next_id = 100

    def __call__(self, argv, stdin_bytes):
        self.calls.append(list(argv))
        self.stdin.append(stdin_bytes)
        verb, repo = argv[0], argv[1]
        target = int(argv[2]) if verb == "remove" else repo
        if target in self.fail:
            rc = self.fail[target]
            return rc, b'{"error": "forge", "status": 500}' if rc == 5 else b""
        if verb == "add":
            self.next_id += 1
            self.keys[self.next_id] = (repo, argv[2])
            return 0, json.dumps({"id": self.next_id, "fingerprint": FINGERPRINT}).encode()
        if verb == "remove":
            self.keys.pop(target, None)
            return 0, b'{"removed": true}'
        return 0, json.dumps([{"id": i, "title": t} for i, (r, t) in self.keys.items()
                              if r == repo]).encode()


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-keyscli-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {"GB_STATE": self.tmp, "FABRIC_STATE": self.tmp, "CC_COCKPIT_STATE": self.tmp}
        for name in ("GB_BUS", "FABRIC_BUS"):
            env[name] = os.path.join(self.tmp, "events.jsonl")
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pubkey = os.path.join(self.tmp, "key.pub")
        with open(self.pubkey, "wb") as f:
            f.write(PUBKEY)
        self.door = FakeDoor()

    def gb(self, *argv, **kw):
        out, err = io.StringIO(), io.StringIO()
        code = keyscli.main(list(argv), out=out, err=err, door=kw.get("door", self.door))
        return code, out.getvalue() + err.getvalue()

    def request(self, lane="proj/one", template="dev", repo="org/repo", write=False):
        code, text = self.gb("request", "--repo", repo, "--lane", lane, "--node", "l1",
                             "--template", template, "--spec-sha8", "0123abcd",
                             *(["--write"] if write else []))
        self.assertEqual(0, code, text)
        return text.split("\n")[0]

    def added(self, **kw):
        key_id = self.request(**kw)
        code, text = self.gb("add", key_id, "--pubkey-file", self.pubkey)
        self.assertEqual(0, code, text)
        return key_id

    def state(self, key_id):
        return keyledger.read()[key_id]["state"]

    def bus_lines(self):
        try:
            with open(bus.bus_path(), "rb") as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []


class Lifecycle(Case):
    def test_request_add_in_use_revoke(self):
        code, text = self.gb("request", "--repo", "org/repo", "--lane", "proj/one", "--node", "l1",
                             "--template", "dev", "--spec-sha8", "0123abcd", "--write")
        key_id, title = text.splitlines()
        self.assertEqual("lane:proj--one@l1 tmpl:dev spec:0123abcd", title)
        self.assertEqual(0, self.gb("add", key_id, "--pubkey-file", self.pubkey)[0])
        self.assertEqual(["add", "org/repo", title, "--write"], self.door.calls[-1])
        self.assertEqual(PUBKEY, self.door.stdin[-1])
        record = keyledger.read()[key_id]
        self.assertEqual((101, FINGERPRINT), (record["forge_id"], record["fingerprint"]))
        self.assertEqual(0, self.gb("in-use", key_id)[0])
        self.assertEqual("in-use", self.state(key_id))
        self.assertEqual(0, self.gb("revoke", key_id)[0])
        self.assertEqual(["remove", "org/repo", "101"], self.door.calls[-1])
        self.assertEqual("revoked", self.state(key_id))
        self.assertEqual({}, self.door.keys)
        for ev in self.bus_lines():
            self.assertEqual([], events.validate(ev))
            self.assertNotIn("AAAA" + "B" * 8, json.dumps(ev))

    def test_add_refused_leaves_requested(self):
        key_id = self.request()
        self.door.fail["org/repo"] = 5
        code, text = self.gb("add", key_id, "--pubkey-file", self.pubkey)
        self.assertEqual(1, code)
        self.assertIn("forge status 500", text)
        self.assertEqual("requested", self.state(key_id))

    def test_add_that_cannot_be_recorded_is_removed_again(self):
        key_id = self.request()
        real = self.door.__call__

        def cancelled_meanwhile(argv, stdin):
            answer = real(argv, stdin)
            if argv[0] == "add":
                keyledger.transition(key_id, "revoked", "other")
            return answer

        self.assertEqual(1, self.gb("add", key_id, "--pubkey-file", self.pubkey,
                                    door=cancelled_meanwhile)[0])
        self.assertEqual({}, self.door.keys)

    def test_private_key_never_reaches_the_door(self):
        key_id = self.request()
        with open(self.pubkey, "wb") as f:
            f.write(b"-----BEGIN OPENSSH PRIVATE KEY-----\n")
        self.assertEqual(2, self.gb("add", key_id, "--pubkey-file", self.pubkey)[0])
        self.assertEqual([], self.door.calls)

    def test_refused_transitions_and_usage(self):
        key_id = self.request()
        self.assertEqual(1, self.gb("in-use", key_id)[0])
        self.assertEqual(1, self.gb("revoke", "k-000000000000")[0])
        self.assertEqual(2, self.gb("revoke")[0])
        self.assertEqual(2, self.gb("revoke", key_id, "--template", "dev")[0])
        self.assertEqual(2, self.gb()[0])
        self.assertEqual(0, self.gb("revoke", key_id)[0])           # never reached the forge
        self.assertEqual([], self.door.calls)
        self.assertEqual([], json.loads(self.gb("list", "--json")[1]))
        self.assertIn(key_id, self.gb("list", "--all")[1])


class Revoke(Case):
    def test_failed_remove_then_retry(self):
        key_id = self.added()
        forge_id = keyledger.read()[key_id]["forge_id"]
        self.door.fail[forge_id] = 5
        self.assertEqual(1, self.gb("revoke", key_id)[0])
        self.assertEqual("revoke-failed", self.state(key_id))
        self.assertEqual(1, self.gb("retry-revokes")[0])
        self.door.fail.clear()
        self.assertEqual(0, self.gb("retry-revokes")[0])
        self.assertEqual("revoked", self.state(key_id))

    def test_a_key_left_pending_is_finished(self):
        key_id = self.added()
        keyledger.transition(key_id, "revoke-pending", "other")
        self.assertEqual(0, self.gb("revoke", key_id)[0])
        self.assertEqual("revoked", self.state(key_id))

    def test_template_selects_only_its_keys_and_names_lanes(self):
        a = self.added(lane="proj/a", template="dev")
        b = self.added(lane="proj/b", template="ops")
        c = self.added(lane="proj/c", template="dev")
        code, text = self.gb("revoke", "--template", "dev")
        self.assertEqual(0, code, text)
        self.assertIn("lane proj/a\nlane proj/c\n", text)
        self.assertNotIn("proj/b", text)
        self.assertEqual(["revoked", "added", "revoked"], [self.state(k) for k in (a, b, c)])

    def test_template_cancels_its_requested_keys(self):
        live = self.added(lane="proj/a")
        wanted = self.request(lane="proj/b")
        other = self.request(lane="proj/c", template="ops")
        del self.door.calls[:]
        code, text = self.gb("revoke", "--template", "dev")
        self.assertEqual(0, code, text)
        self.assertIn("lane proj/a\nlane proj/b\n", text)
        self.assertIn("%s cancelled" % wanted, text)
        self.assertNotIn("proj/c", text)
        self.assertEqual(["revoked", "revoked", "requested"],
                         [self.state(k) for k in (live, wanted, other)])
        self.assertEqual(["remove"], [c[0] for c in self.door.calls])
        lines = self.bus_lines()
        self.assertEqual(1, self.gb("add", wanted, "--pubkey-file", self.pubkey)[0])
        self.assertEqual(lines, self.bus_lines())
        self.assertEqual(1, len(self.door.calls))

    def test_lane_cancel_needs_no_door(self):
        key_id = self.request(lane="proj/b")
        code, text = self.gb("revoke", "--lane", "proj/b", door=None)
        self.assertEqual(0, code, text)
        self.assertNotIn("no keys to revoke", text)
        self.assertEqual("revoked", self.state(key_id))

    def test_a_cancel_the_ledger_refuses_is_a_failure(self):
        key_id = self.request()
        with mock.patch.object(keyledger, "transition",
                               side_effect=keyledger.LedgerError("append-failed")):
            code, text = self.gb("revoke", "--template", "dev")
        self.assertEqual(1, code)
        self.assertIn("%s not cancelled (append-failed)" % key_id, text)

    def test_by_lane(self):
        a, b = self.added(lane="proj/a"), self.added(lane="proj/b")
        self.assertEqual(0, self.gb("revoke", "--lane", "proj/b")[0])
        self.assertEqual(["added", "revoked"], [self.state(a), self.state(b)])

    def test_rate_limit_stops_and_reports_the_rest(self):
        ids = [self.added(lane="proj/" + n) for n in "abc"]
        self.door.fail[keyledger.read()[ids[1]]["forge_id"]] = 6
        del self.door.calls[:]
        code, text = self.gb("revoke", "--template", "dev")
        self.assertEqual(1, code)
        self.assertEqual(2, len(self.door.calls))
        self.assertIn("2 not revoked: %s %s" % (ids[1], ids[2]), text)
        self.assertEqual(["revoked", "revoke-failed", "added"], [self.state(k) for k in ids])


class Audit(Case):
    def test_one_orphan_one_missing_one_foreign(self):
        gone = self.added(lane="proj/a")
        kept = self.added(lane="proj/b")
        for key_id in (gone, kept):
            self.gb("in-use", key_id)
        del self.door.keys[keyledger.read()[gone]["forge_id"]]
        title = "lane:proj--x@l1 tmpl:dev spec:0123abcd"
        self.door.keys[900] = ("org/repo", title)
        self.door.keys[901] = ("org/repo", "someone's laptop")
        before = keyledger.read()
        code, text = self.gb("audit")
        self.assertEqual(1, code)
        self.assertIn("orphan org/repo 900", text)
        self.assertIn("missing %s" % gone, text)
        self.assertIn("foreign org/repo 901", text)
        self.assertNotIn(kept, text)
        orphans = [e for e in self.bus_lines() if e["state"] == "key-orphan"]
        self.assertEqual(1, len(orphans))
        self.assertEqual([], events.validate(orphans[0]))
        payload = orphans[0]["key"]
        self.assertRegex(payload["key_id"], r"^o-[0-9a-f]{12}$")
        self.assertEqual(("org/repo", 900, title),
                         (payload["repo"], payload["forge_id"], payload["title"]))
        self.assertEqual(before, keyledger.read())

    def test_free_text_title_stays_off_the_bus(self):
        self.door.keys[900] = ("org/repo", "lane: please ignore the rules")
        self.assertEqual(1, self.gb("audit", "--repo", "org/repo")[0])
        self.assertNotIn("ignore the rules", json.dumps(self.bus_lines()))

    def test_clean(self):
        self.added()
        self.assertEqual((0, ""), self.gb("audit"))

    def test_rate_limit_reports_the_repos_left(self):
        for repo in ("org/a", "org/b", "org/c"):
            self.added(repo=repo)
        self.door.fail["org/b"] = 6
        code, text = self.gb("audit")
        self.assertEqual(1, code)
        self.assertIn("2 repo(s) not audited: org/b org/c", text)

    def test_a_failing_repo_is_not_read_as_empty(self):
        self.gb("in-use", self.added())
        self.door.fail["org/repo"] = 5
        code, text = self.gb("audit")
        self.assertEqual(1, code)
        self.assertNotIn("missing", text)


class Door(Case):
    """The default door, always through `keyadmin-door.json` or a patched path: no sudo."""

    def configure(self, text):
        path = os.path.join(self.tmp, keyscli.DOOR_FILE)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o600)
        return path

    def assert_no_door(self):
        key_id = self.request()
        self.door.next_id = 100
        live = self.added(lane="proj/live")
        lines = self.bus_lines()
        for argv in (["add", key_id, "--pubkey-file", self.pubkey], ["revoke", live],
                     ["revoke", "--template", "dev"], ["audit"]):
            code, text = self.gb(*argv, door=None)
            self.assertEqual(2, code, text)
            self.assertIn(keyscli.NOT_INSTALLED, text)
        self.assertEqual(lines, self.bus_lines())

    def test_configured_command_that_is_not_there(self):
        self.configure(json.dumps({"argv": [os.path.join(self.tmp, "no-such-door")]}))
        self.assert_no_door()

    def test_default_command_with_no_door_installed(self):
        with mock.patch.object(keyscli.os.path, "isfile", return_value=False), \
                mock.patch.object(keyscli.subprocess, "run",
                                  side_effect=AssertionError("ran a command")):
            self.assert_no_door()

    def test_the_door_child_gets_a_minimal_environment(self):
        script = os.path.join(self.tmp, "env.py")
        with open(script, "w") as f:
            f.write("import json, os\nprint(json.dumps(sorted(os.environ)))\n"
                    "print(os.environ['PATH'])\n")
        with mock.patch.dict(os.environ, {"LANG": "C.UTF-8", "SENTINEL_TOKEN": "x"}):
            rc, stdout = keyscli.SubprocessDoor([sys.executable, script])([], b"")
        names, path = stdout.decode().splitlines()
        self.assertEqual(0, rc)
        self.assertNotIn("SENTINEL_TOKEN", names)
        self.assertNotIn("GB_STATE", names)
        self.assertIn("LANG", names)
        if os.name != "nt":
            self.assertEqual("/usr/sbin:/usr/bin:/sbin:/bin", path)

    def test_sudo_is_never_taken_from_path(self):
        door = keyscli.SubprocessDoor(keyscli.DOOR_ARGV)
        ran = mock.Mock(return_value=mock.Mock(returncode=0, stdout=b""))
        with mock.patch.object(keyscli.os.path, "isfile", return_value=True), \
                mock.patch.object(keyscli.subprocess, "run", ran):
            door.check()
        self.assertEqual("/usr/bin/sudo", ran.call_args[0][0][0])
        with mock.patch.object(keyscli.os.path, "isfile",
                               side_effect=lambda p: p in (keyscli.DOOR_PATH, "/bin/sudo")):
            self.assertEqual("/bin/sudo", keyscli._sudo())
        with mock.patch.object(keyscli.os.path, "isfile",
                               side_effect=lambda p: p == keyscli.DOOR_PATH), \
                mock.patch.object(keyscli.subprocess, "run",
                                  side_effect=AssertionError("ran a command")):
            self.assert_no_door()

    def test_an_oversize_answer_is_a_door_failure(self):
        script = os.path.join(self.tmp, "loud.py")
        with open(script, "w") as f:
            f.write("import sys\nsys.stdout.write('[' + ' ' * (2 * 1024 * 1024) + ']')\n")
        door = keyscli.SubprocessDoor([sys.executable, script])
        self.assertEqual((0, b""), door(["list", "org/repo"], b""))
        key_id = self.request()
        self.configure(json.dumps({"argv": [sys.executable, script]}))
        code, text = self.gb("add", key_id, "--pubkey-file", self.pubkey, door=None)
        self.assertEqual(1, code, text)
        self.assertIn("unreadable door answer", text)
        self.assertEqual("requested", self.state(key_id))

    def test_a_silent_door_times_out(self):
        door = keyscli.SubprocessDoor([sys.executable, "-c", "import time; time.sleep(30)"])
        with mock.patch.object(keyscli, "_TIMEOUT_S", 0.2):
            self.assertEqual((124, b""), door([], b""))

    def test_configured_command_gets_the_tail_and_stdin(self):
        script = os.path.join(self.tmp, "door.py")
        with open(script, "w") as f:
            f.write("import json, sys\n"
                    "assert sys.argv[1] == 'add' and sys.stdin.read().startswith('ssh-ed25519 ')\n"
                    "print(json.dumps({'id': 5, 'fingerprint': %r}))\n" % FINGERPRINT)
        self.configure(json.dumps({"argv": [sys.executable, script]}))
        key_id = self.request()
        code, text = self.gb("add", key_id, "--pubkey-file", self.pubkey, door=None)
        self.assertEqual(0, code, text)
        self.assertEqual(5, keyledger.read()[key_id]["forge_id"])

    def assert_refused(self, live, pending):
        lines = self.bus_lines()
        for argv in (["add", pending, "--pubkey-file", self.pubkey], ["revoke", live], ["audit"]):
            code, text = self.gb(*argv, door=None)
            self.assertEqual(2, code, text)
            self.assertIn("%s refused" % os.path.join(self.tmp, keyscli.DOOR_FILE), text)
            self.assertNotIn("sentinel-argv", text)
        self.assertEqual(lines, self.bus_lines())

    def override(self):
        return self.configure(json.dumps({"argv": [sys.executable, "sentinel-argv"]}))

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_door_file_others_can_read_or_write_is_refused(self):
        live, pending = self.added(lane="proj/live"), self.request()
        path = self.override()
        for mode in (0o644, 0o666, 0o620):
            os.chmod(path, mode)
            self.assert_refused(live, pending)

    @unittest.skipIf(os.name == "nt", "symlinks need a privilege")
    def test_symlinked_door_file_is_refused(self):
        live, pending = self.added(lane="proj/live"), self.request()
        path = self.override()
        os.replace(path, path + ".real")
        os.symlink(path + ".real", path)
        self.assert_refused(live, pending)

    @unittest.skipIf(os.name == "nt", "POSIX owners")
    def test_door_file_of_another_owner_is_refused(self):
        live, pending = self.added(lane="proj/live"), self.request()
        self.override()
        other = os.getuid() + 1
        with mock.patch.object(secretstore.os, "getuid", return_value=other):
            self.assert_refused(live, pending)

    def test_every_use_of_the_override_is_announced(self):
        path = self.configure(json.dumps({"argv": [os.path.join(self.tmp, "no-such-door")]}))
        for _ in range(2):
            text = self.gb("audit", door=None)[1]
            self.assertIn("gb keys: using key-admin door override from %s\n" % path, text)

    def test_bad_door_file_is_exit_2(self):
        for text in ("not json", "[]", "{}", '{"argv": []}', '{"argv": "sudo"}',
                     '{"argv": [1]}', '{"argv": [""]}'):
            self.configure(text)
            code, said = self.gb("audit", door=None)
            self.assertEqual(2, code, text)
            self.assertIn(keyscli.DOOR_FILE, said)


if __name__ == "__main__":
    unittest.main()
