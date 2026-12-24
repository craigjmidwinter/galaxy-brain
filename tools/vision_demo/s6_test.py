#!/usr/bin/env python3
"""s6_test.py: tools/vision_demo/s6.py never prints PASS, only looks up its state files, and runs nothing.

usage: python3 tools/vision_demo/s6_test.py            exit 0 / 1
Standard library only. Each case points GB_STATE at a temp dir and makes the two files exist or not; the
script is run with an empty environment apart from PATH and GB_STATE, so no real state home is reached.
"""
import os
import subprocess
import sys
import tempfile
import unittest

S6 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s6.py")
sys.path.insert(0, os.path.dirname(S6))
import s6  # noqa: E402


def run(state, *args):
    env = {"PATH": os.environ.get("PATH", os.defpath), "GB_STATE": state}
    return subprocess.run([sys.executable, "-I", S6] + list(args), env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)


def make(state, tls=False, token=False):
    if tls:
        os.makedirs(os.path.join(state, "tls"))
        with open(os.path.join(state, "tls", "require"), "w") as f:
            f.write("")
    if token:
        with open(os.path.join(state, "token"), "w") as f:
            f.write("secret-bearer\n")


class S6Check(unittest.TestCase):

    def check(self, tls, token, expected):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "gb-state")
            os.makedirs(state)
            make(state, tls=tls, token=token)
            p = run(state)
        self.assertEqual(1, p.returncode)
        self.assertEqual(expected, p.stdout)
        self.assertEqual(b"", p.stderr)

    def test_tls_off_and_legacy_token_absent(self):
        self.check(False, False, b"FAIL s6 tls=off legacy=absent restart=unmeasured stranger=unmeasured\n")

    def test_tls_on_and_legacy_token_present(self):
        self.check(True, True, b"FAIL s6 tls=on legacy=present restart=unmeasured stranger=unmeasured\n")

    def test_tls_on_and_legacy_token_absent(self):
        self.check(True, False, b"FAIL s6 tls=on legacy=absent restart=unmeasured stranger=unmeasured\n")

    def test_tls_off_and_legacy_token_present(self):
        self.check(False, True, b"FAIL s6 tls=off legacy=present restart=unmeasured stranger=unmeasured\n")

    def test_the_files_are_looked_up_never_read(self):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, "gb-state")
            os.makedirs(os.path.join(state, "tls"))
            for rel in (os.path.join("tls", "require"), "token"):
                with open(os.path.join(state, rel), "w") as f:
                    f.write("x")
                os.chmod(os.path.join(state, rel), 0o000)
            try:
                p = run(state)
            finally:
                for rel in (os.path.join("tls", "require"), "token"):
                    os.chmod(os.path.join(state, rel), 0o600)
        self.assertEqual(1, p.returncode)
        self.assertEqual(b"FAIL s6 tls=on legacy=present restart=unmeasured stranger=unmeasured\n", p.stdout)

    def test_it_never_prints_pass(self):
        for tls in (True, False):
            for token in (True, False):
                line, rc = s6.result(tls, token)
                self.assertTrue(line.startswith("FAIL s6 "), line)
                self.assertNotIn("PASS", line)
                self.assertEqual(1, rc)
        with open(S6, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn('"PASS', src)
        self.assertNotIn("subprocess", src)

    def test_an_argument_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = run(d, "--anything")
        self.assertEqual(2, p.returncode)
        self.assertEqual(b"", p.stdout)


if __name__ == "__main__":
    unittest.main()
