"""Tests for galaxybrain.secretmirror and `gb secret mirror`: temp GB_STATE, fake `age` and sink.

PATH is a temp directory holding only the fakes. The sentinel is every stored value, so any
plaintext that reaches an output, a child's argv, environment or the sink is caught.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from galaxybrain import secretcli, secretmirror, secretstore

SENTINEL = "MIRRORSENTINEL-9a2c4e-never-printed"
RECIPIENT = "age1" + "q" * 58

# Never outputs its input: the "ciphertext" is a header, a hash and a footer.
_AGE = """
import hashlib, json, os, sys
data = sys.stdin.buffer.read()
with open({log!r}, "a") as h:
    h.write(json.dumps({{"argv": sys.argv[1:], "env": dict(os.environ), "bytes": len(data)}}) + "\\n")
mode = {mode!r}
if mode == "fail":
    sys.stderr.write(data.decode())
    sys.exit(3)
if mode == "plain":
    sys.stdout.buffer.write(data)
    sys.exit(0)
print("-----BEGIN AGE ENCRYPTED FILE-----")
print(hashlib.sha256(data).hexdigest())
print("-----END AGE ENCRYPTED FILE-----")
"""

_SINK = """
import json, os, sys
data = sys.stdin.buffer.read()
with open({log!r}, "a") as h:
    h.write(json.dumps({{"argv": sys.argv[1:], "env": dict(os.environ),
                         "stdin": data.decode("latin-1")}}) + "\\n")
sys.stdout.write("SINK-STDOUT")
sys.stderr.write("SINK-STDERR")
sys.exit(5 if sys.argv[-1] in {bad!r} else 0)
"""


@unittest.skipIf(os.name == "nt", "the fakes are #! scripts")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="gb-mirror-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.state)
        os.makedirs(self.bin)
        bus = os.path.join(self.tmp, "bus.jsonl")
        patcher = mock.patch.dict(os.environ, {
            "GB_STATE": self.state, "FABRIC_STATE": self.state, "GB_BUS": bus, "FABRIC_BUS": bus,
            "PATH": self.bin, "GB_TEST_PARENT_SECRET": "parent-env-must-not-pass"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.age_log = os.path.join(self.tmp, "age.log")
        self.sink_log = os.path.join(self.tmp, "sink.log")
        self.age()
        self.sink()

    def script(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as handle:
            handle.write("#!" + sys.executable + "\n" + body)
        os.chmod(path, 0o755)

    def age(self, mode="ok"):
        self.script("age", _AGE.format(log=self.age_log, mode=mode))

    def sink(self, bad=()):
        self.script("sink", _SINK.format(log=self.sink_log, bad=list(bad)))

    def config(self, mode=0o600, raw=None, **changes):
        data = {"adapter": "exec", "recipient": RECIPIENT, "command": ["sink", "put"],
                "list_command": None, "exclude": []}
        data.update(changes)
        path = os.path.join(self.state, secretmirror.CONFIG_NAME)
        with open(path, "w") as handle:
            handle.write(json.dumps(data) if raw is None else raw)
        os.chmod(path, mode)

    def put(self, *names):
        for name in names:
            secretstore.put(name, SENTINEL.encode("ascii"))

    def records(self, path):
        if not os.path.exists(path):
            return []
        with open(path) as handle:
            text = handle.read()
        self.assertNotIn(SENTINEL, text)          # argv, env and the sink's stdin alike
        self.assertNotIn("parent-env-must-not-pass", text)
        return [json.loads(line) for line in text.splitlines()]

    def cli(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        code = secretcli.main(["mirror"] + list(extra), out=out, err=err)
        text = out.getvalue() + err.getvalue()
        for leak in (SENTINEL, "SINK-STD"):
            self.assertNotIn(leak, text)
        return code, out.getvalue(), err.getvalue()

    def results(self, out):
        rows = [line.split() for line in out.splitlines()[1:]]
        return {r[0]: r[3] for r in rows if len(r) == 4}

    def tripwire(self, *attrs):
        for attr in attrs:
            patcher = mock.patch.object(secretstore, attr,
                                        side_effect=AssertionError("secret was read"))
            patcher.start()
            self.addCleanup(patcher.stop)


class TestPlan(unittest.TestCase):
    def test_actions_and_purity(self):
        rows = [{"name": n, "bytes": 3, "sha8": "x", "mtime": 1} for n in ("a", "b", "lk-1")]
        got = secretmirror.plan(rows, ["b", "lk-1", "elsewhere"], ["lk-*"])
        self.assertEqual([(r["name"], r["action"]) for r in got],
                         [("a", "drop"), ("b", "exists"), ("lk-1", "excluded")])
        self.assertEqual(sorted(got[0]), ["action", "bytes", "name", "sha8"])
        self.assertNotIn("action", rows[0])


class TestConfig(Base):
    def test_no_config_is_off(self):
        self.put("a")
        self.tripwire("read", "names")
        for extra in ([], ["--apply"], ["--apply", "--only", "a"]):
            code, out, err = self.cli(*extra)
            self.assertEqual((code, out, err), (2, "", "no mirror configured\n"))
        self.assertEqual(self.records(self.sink_log), [])

    def test_bad_configs_exit_2_without_reading(self):
        self.put("a")
        self.tripwire("read", "names")
        bad = [{"mode": 0o644}, {"mode": 0o400}, {"recipient": "age1short"},
               {"recipient": RECIPIENT + "\n"}, {"recipient": RECIPIENT.upper()},
               {"recipient": None}, {"command": []}, {"command": "sink"}, {"command": [""]},
               {"command": ["sink", 1]}, {"list_command": []}, {"list_command": "ls"},
               {"exclude": "a*"}, {"exclude": [1]}, {"adapter": "bw"}, {"excludes": ["a"]},
               {"raw": "{not json"}, {"raw": "[]"}]
        for changes in bad:
            path = os.path.join(self.state, secretmirror.CONFIG_NAME)
            if os.path.exists(path):
                os.chmod(path, 0o600)
            self.config(**changes)
            code, out, err = self.cli("--apply")
            self.assertEqual((code, out), (2, ""), changes)
            self.assertIn("bad config", err, changes)
        self.assertEqual(self.records(self.age_log) + self.records(self.sink_log), [])

    def test_symlinked_config_is_refused(self):
        self.config()
        path = os.path.join(self.state, secretmirror.CONFIG_NAME)
        os.rename(path, path + ".real")
        os.symlink(path + ".real", path)
        self.assertEqual(self.cli()[0], 2)


class TestDryRun(Base):
    def test_reads_no_secret_and_sends_nothing(self):
        self.put("a", "b", "skip-me")
        self.script("lister", "print('b')\n")
        self.config(list_command=["lister"], exclude=["skip-*"])
        self.tripwire("read")
        code, out, _ = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.results(out), {"a": "drop", "b": "exists", "skip-me": "excluded"})
        self.assertIn("dry run", out)
        self.assertEqual(self.records(self.age_log) + self.records(self.sink_log), [])


class TestApply(Base):
    def test_sends_ciphertext_and_skips_excluded_and_existing(self):
        self.put("a", "b", "skip-me")
        self.script("lister", "print('b')\n")
        self.config(list_command=["lister"], exclude=["skip-*"])
        code, out, err = self.cli("--apply")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.results(out), {"a": "dropped", "b": "exists", "skip-me": "excluded"})
        (age,), (sink,) = self.records(self.age_log), self.records(self.sink_log)
        self.assertEqual(age["argv"], ["-a", "-r", RECIPIENT])
        self.assertEqual(age["bytes"], len(SENTINEL))
        self.assertEqual(sink["argv"], ["put", "a"])
        self.assertTrue(sink["stdin"].startswith("-----BEGIN AGE ENCRYPTED FILE-----\n"))

    def test_missing_age_exits_6_and_reads_nothing(self):
        self.put("a")
        os.unlink(os.path.join(self.bin, "age"))
        self.script("lister", "raise SystemExit('must not run')\n")
        self.config(list_command=["lister"])
        self.tripwire("read", "names")
        code, out, err = self.cli("--apply")
        self.assertEqual((code, out), (6, ""))
        self.assertIn("age", err)
        self.assertEqual(self.records(self.sink_log), [])

    def test_age_failure_or_unarmored_output_sends_nothing(self):
        self.put("a")
        self.config()
        for mode, want in (("fail", "failed:3"), ("plain", "failed:not-armored")):
            self.age(mode)
            code, out, _ = self.cli("--apply")
            self.assertEqual((code, self.results(out)), (1, {"a": want}))
        self.assertEqual(self.records(self.sink_log), [])

    def test_one_sink_failure_does_not_stop_the_rest(self):
        self.put("a", "b")
        self.sink(bad=["a"])
        self.config()
        code, out, _ = self.cli("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(self.results(out), {"a": "failed:5", "b": "dropped"})

    def test_missing_command_timeout_and_insecure_secret_fail_the_row(self):
        self.put("a")
        self.config(command=["no-such-sink"])
        self.assertEqual(self.results(self.cli("--apply")[1]), {"a": "failed:exec"})
        self.script("slow", "import time\ntime.sleep(30)\n")
        self.config(command=["slow"])
        with mock.patch.object(secretmirror, "SINK_TIMEOUT_S", 0.5):
            self.assertEqual(self.results(self.cli("--apply")[1]), {"a": "failed:timeout"})
        self.config()
        os.chmod(os.path.join(self.state, "secrets", "a"), 0o644)
        code, out, _ = self.cli("--apply")
        self.assertEqual((code, self.results(out)), (1, {"a": "failed:unreadable"}))
        self.assertEqual(self.records(self.sink_log), [])

    def test_failed_listing_sends_nothing(self):
        self.put("a")
        self.script("lister", "raise SystemExit(4)\n")
        self.config(list_command=["lister"])
        for extra in ([], ["--apply"]):
            code, out, err = self.cli(*extra)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("list_command failed:4", err)
        self.assertEqual(self.records(self.age_log) + self.records(self.sink_log), [])

    def test_only(self):
        self.put("a", "b", "c", "skip-me")
        self.config(exclude=["skip-*"])
        code, out, _ = self.cli("--apply", "--only", "a", "--only", "c", "--only", "skip-me")
        self.assertEqual(code, 0)
        self.assertEqual(self.results(out), {"a": "dropped", "c": "dropped", "skip-me": "excluded"})
        self.assertEqual([r["argv"][-1] for r in self.records(self.sink_log)], ["a", "c"])

    def test_only_unknown_name_sends_nothing_and_is_not_echoed(self):
        self.put("a")
        self.config()
        for typed in ("nope", SENTINEL):
            code, out, err = self.cli("--apply", "--only", "a", "--only", typed)
            self.assertEqual((code, out), (2, ""))
            self.assertNotIn(typed, err)
        self.assertEqual(self.records(self.sink_log), [])


if __name__ == "__main__":
    unittest.main()
