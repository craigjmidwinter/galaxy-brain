"""A private tmux server for a test, by the fleet's rule (a maintainer, 2026-11-28): tests start tmux only on a
server of their own, `tmux -L <unique> -f /dev/null`, and never `kill-server` anything else.

Code under test (eye, stem-status) calls a bare `tmux`, which cannot take a `-L`. So the server is
reached through a one-line `tmux` shim placed first on PATH: it runs the real tmux as
`tmux -L <label> -f /dev/null "$@"`. Everything the test and the code under test run through that PATH
therefore lands on the one private server. $TMUX is dropped from the environment (inside a tmux session it
points every command at the LIVE server) and TMUX_TMPDIR is a directory of the test's own as a second layer.
POSIX only (the shim is a shell script); the tests that use it skip on Windows.
"""
import os
import shutil
import subprocess
import tempfile
import uuid


class PrivateTmux:

    def __init__(self, prefix="eyetest"):
        self.real = shutil.which("tmux")
        self.label = "%s-%d-%s" % (prefix, os.getpid(), uuid.uuid4().hex[:8])
        self.dir = tempfile.mkdtemp(prefix="eye-ptmux-", dir="/tmp")
        self.bin = os.path.join(self.dir, "tmux")
        if self.real:
            with open(self.bin, "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\nexec "%s" -L %s -f /dev/null "$@"\n' % (self.real, self.label))
            os.chmod(self.bin, 0o755)
        self.tmpdir = os.path.join(self.dir, "run")
        os.makedirs(self.tmpdir, exist_ok=True)

    def env(self, **extra):
        e = {"PATH": "%s:%s" % (self.dir, "/usr/bin:/bin"), "TMUX_TMPDIR": self.tmpdir, "TERM": "xterm"}
        e.update(extra)
        assert "TMUX" not in e and e["PATH"].startswith(self.dir)
        return e

    def run(self, *argv, env=None):
        return subprocess.run([self.bin] + list(argv), env=env or self.env(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, encoding="utf-8")

    def kill(self):
        """Kill THIS server (its own -L label) and remove its files. Never another server."""
        if self.real:
            subprocess.call([self.real, "-L", self.label, "kill-server"], env=self.env(),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(self.dir, ignore_errors=True)
