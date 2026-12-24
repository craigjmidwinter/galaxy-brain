#!/usr/bin/env python3
"""s3_test.py: tools/vision_demo/s3.py never prints PASS without measured numbers, and runs nothing.

usage: python3 tools/vision_demo/s3_test.py            exit 0 / 1
Standard library only. The script is run with an empty environment apart from PATH, so nothing it could
read from the caller's state or a real node is reached.
"""
import os
import subprocess
import sys
import tempfile
import unittest

S3 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s3.py")
sys.path.insert(0, os.path.dirname(S3))
import s3  # noqa: E402


def run(path_dirs, *args):
    env = {"PATH": os.pathsep.join(path_dirs)}
    return subprocess.run([sys.executable, "-I", S3] + list(args), env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)


class S3Check(unittest.TestCase):

    def test_it_fails_with_the_unmeasured_line(self):
        with tempfile.TemporaryDirectory() as empty:
            p = run([empty])
        self.assertEqual(1, p.returncode)
        self.assertEqual(b"FAIL s3 roundtrips=0/20 refusals=unmeasured\n", p.stdout)
        self.assertEqual(b"", p.stderr)

    def test_it_never_prints_pass(self):
        line, rc = s3.result()
        self.assertTrue(line.startswith("FAIL s3 "), line)
        self.assertNotIn("PASS", line)
        self.assertEqual(1, rc)
        with open(S3, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn('"PASS', src)
        self.assertNotIn("subprocess", src)

    def test_an_argument_is_refused(self):
        with tempfile.TemporaryDirectory() as empty:
            p = run([empty], "--anything")
        self.assertEqual(2, p.returncode)
        self.assertEqual(b"", p.stdout)


if __name__ == "__main__":
    unittest.main()
