"""The workspace, built by the real `eye` on a real tmux, in a pseudo-terminal, on a PRIVATE server.

`eye` builds its workspace detached and attaches after. On tmux 3.4 every `split-window -p N` of that build
failed with "size missing" (no client is attached yet), so the workspace came up as its navigator pane alone
and `eye` still reported "built workspace with 2 slot(s)" (found 2026-11-29, Ubuntu 24.04). The unit tests
checked the argv, never what tmux made of it. This runs the whole build and counts the panes tmux made.

A stand-in navigator (FAB_BIN, a script that sleeps) keeps the first pane alive; the pseudo-terminal is what a
terminal gives eye (its size, and a client to attach). Skipped without tmux or on Windows.
"""
import fcntl
import os
import pty
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from private_tmux import PrivateTmux  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GB = os.path.join(os.path.dirname(REPO), "galaxy-brain")


@unittest.skipUnless(shutil.which("tmux") and os.name == "posix", "needs tmux on posix")
class WorkspaceBuiltByRealEyeTest(unittest.TestCase):

    def setUp(self):
        self.pt = PrivateTmux("eyebuild")
        self.addCleanup(self.pt.kill)
        self.tmp = tempfile.mkdtemp(prefix="eye-build-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for d in ("home", "state"):
            os.makedirs(os.path.join(self.tmp, d))
        self.fab = os.path.join(self.tmp, "fakefab")
        with open(self.fab, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexec sleep 3600\n")
        os.chmod(self.fab, 0o755)
        self.env = self.pt.env(HOME=os.path.join(self.tmp, "home"), GB_STATE=os.path.join(self.tmp, "state"),
                               CC_COCKPIT_STATE=os.path.join(self.tmp, "state"), FAB_BIN=self.fab,
                               PYTHONPATH="%s:%s" % (REPO, GB))

    def eye(self, *argv):
        return subprocess.run([sys.executable, "-I", os.path.join(REPO, "bin", "eye")] + list(argv),
                              env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              encoding="utf-8", timeout=60)

    def panes(self):
        out = self.pt.run("list-panes", "-t", "=eye", "-F", "#{@mindseye-slot}|#{pane_width}", env=self.env)
        return [line.split("|") for line in out.stdout.splitlines() if line.strip()]

    def test_every_slot_gets_a_pane_not_just_the_navigator(self):
        self.pt.run("new-session", "-d", "-s", "alpha", env=self.env)
        self.pt.run("new-session", "-d", "-s", "beta", env=self.env)
        self.eye("pin", "alpha")
        self.eye("cycle", "alpha,beta")
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
        proc = subprocess.Popen([sys.executable, "-I", os.path.join(REPO, "bin", "eye")], env=self.env,
                                stdin=slave, stdout=slave, stderr=slave, close_fds=True)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), os.close(master), os.close(slave)))
        deadline, panes = time.time() + 20, []
        while time.time() < deadline:
            try:
                os.read(master, 65536) if __import__("select").select([master], [], [], 0.2)[0] else None
            except OSError:
                break
            panes = self.panes()
            if len(panes) >= 3:
                break
        self.assertEqual(3, len(panes), "the workspace has a navigator, a pinned and a hop pane: %r" % panes)
        widths = [int(p[1]) for p in panes]
        self.assertTrue(all(w > 20 for w in widths), "each pane has room: %r" % widths)


if __name__ == "__main__":
    unittest.main()
