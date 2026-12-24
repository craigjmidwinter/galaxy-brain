"""`eye` run INSIDE tmux enters the workspace (tmux 3.4: switch-client -c wants a CLIENT tty).

A real scratch tmux server (its own TMUX_TMPDIR) with a real attached client on a pty. A pane of
session `home` runs `cli._enter("work")`; from there the process's own tty is the pane's pty,
which tmux 3.4 refuses as a client. The client must end up on `work`. Skipped without tmux.
"""
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from private_tmux import PrivateTmux  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GB = os.path.join(os.path.dirname(REPO), "galaxy-brain")
TMUX = shutil.which("tmux")


@unittest.skipUnless(TMUX and os.name == "posix", "needs tmux on posix")
class EnterFromInsideTmuxTest(unittest.TestCase):

    def setUp(self):
        self.pt = PrivateTmux("eyeenter")          # `tmux -L <unique> -f /dev/null`, this test's own server
        self.addCleanup(self.pt.kill)              # kills ONLY that server
        self.tmp = tempfile.mkdtemp(prefix="eye-enter-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = self.pt.env(HOME=self.tmp, PYTHONPATH="%s:%s" % (REPO, GB))

    def tmux(self, *argv):
        return self.pt.run(*argv, env=self.env)

    def test_the_client_lands_on_the_workspace(self):
        done = os.path.join(self.tmp, "rc")
        go = os.path.join(self.tmp, "go")
        # _enter runs only once the client is attached, as when somebody types `eye` in a pane they are looking at.
        # Started sooner it finds no client, rightly attaches inside the pane, and never returns.
        code = ("from mindseye import cli; rc = cli._enter('work'); "
                "open(%r, 'w').write(str(rc))" % done)
        self.tmux("new-session", "-d", "-s", "work", "-x", "100", "-y", "30")
        self.tmux("new-session", "-d", "-s", "home", "-x", "100", "-y", "30",
                  "while [ ! -e %s ]; do sleep 0.05; done; %s -c \"%s\"; sleep 30" % (go, sys.executable, code))
        # attach a real client to `home`, on a pty we hold open
        master, slave = pty.openpty()
        client = subprocess.Popen([self.pt.bin, "attach", "-t", "=home"],
                                  env=self.env, stdin=slave, stdout=slave, stderr=slave,
                                  close_fds=True)
        self.addCleanup(lambda: (client.kill(), client.wait(), os.close(master), os.close(slave)))
        deadline = time.time() + 20
        while time.time() < deadline and not os.path.exists(done):
            if not os.path.exists(go) and self.tmux("list-clients", "-F", "#{client_session}").stdout.split() == ["home"]:
                open(go, "w", encoding="utf-8").close()
            if not select.select([master], [], [], 0.2)[0]:   # drain, so the client never blocks on output
                continue
            try:
                os.read(master, 65536)
            except OSError:
                pass
        self.assertTrue(os.path.exists(go), "the client never attached to home")
        self.assertTrue(os.path.exists(done), "eye never returned from _enter")
        sessions = self.tmux("list-clients", "-F", "#{client_session}").stdout.split()
        self.assertEqual(["work"], sessions, "the client did not land on the workspace")


if __name__ == "__main__":
    unittest.main()
