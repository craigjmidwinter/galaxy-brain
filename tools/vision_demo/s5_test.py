#!/usr/bin/env python3
"""s5_test.py: tools/vision_demo/s5.py never prints PASS without measured numbers, and never runs docker.

usage: python3 tools/vision_demo/s5_test.py            exit 0 / 1
Standard library only. The script is run with a PATH holding only an empty dir or a tripwire `docker`
that records any call, so a real docker is never reached and a call to the tripwire fails the test.
"""
import os
import subprocess
import sys
import tempfile
import unittest

S5 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s5.py")
sys.path.insert(0, os.path.dirname(S5))
import s5  # noqa: E402


def run(path_dirs, *args):
    env = {"PATH": os.pathsep.join(path_dirs), "DOCKER_HOST": "unix:///nonexistent/gb-s5-test/docker.sock"}
    return subprocess.run([sys.executable, "-I", S5] + list(args), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=60)


class S5Check(unittest.TestCase):

    def test_it_fails_with_the_unmeasured_line_when_docker_is_absent(self):
        with tempfile.TemporaryDirectory() as empty:
            p = run([empty])
        self.assertEqual(1, p.returncode)
        self.assertEqual(b"FAIL s5 docker=absent lanes=0/6 cloud=0/4 spend=unmeasured\n", p.stdout)
        self.assertEqual(b"", p.stderr)

    def test_a_docker_on_path_is_looked_up_never_run_and_it_still_fails(self):
        with tempfile.TemporaryDirectory() as d:
            marker = os.path.join(d, "ran")
            trip = os.path.join(d, "docker")
            with open(trip, "w") as f:
                f.write("#!/bin/sh\ntouch '%s'\nexit 97\n" % marker)
            os.chmod(trip, 0o755)
            p = run([d])
            self.assertFalse(os.path.exists(marker), "s5.py ran docker")
        self.assertEqual(1, p.returncode)
        self.assertEqual(b"FAIL s5 docker=found lanes=0/6 cloud=0/4 spend=unmeasured\n", p.stdout)

    def test_it_never_prints_pass(self):
        for on_path in (True, False):
            line, rc = s5.result(on_path)
            self.assertTrue(line.startswith("FAIL s5 "), line)
            self.assertNotIn("PASS", line)
            self.assertEqual(1, rc)
        with open(S5, encoding="utf-8") as f:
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
