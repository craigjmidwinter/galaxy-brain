"""A tripwire for the rule that cost the fleet its tmux server (2026-11-28): a test or tool that runs
`tmux kill-server` must run it against a PRIVATE server. Inside a tmux session $TMUX points every tmux
command at the live server and TMUX_TMPDIR is ignored, so a private server needs a `-L <unique>` socket
(the fleet rule since 2026-11-28: `tmux -L <unique> -f /dev/null`) AND $TMUX cleared.

This reads the source of every test and tool of this repository that says `kill-server` and asks for
evidence on the page of both halves. It cannot see a one-off shell command, which is where the incident
came from; it keeps the committed ones honest.
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
# THE FLEET RULE (a maintainer, 2026-11-28): a private `-L <unique>` server. TMUX_TMPDIR alone is not enough.
PRIVATE = re.compile(r"(?<![\w-])-L(?![\w-])")
CLEARED = re.compile(r"env -i|pop\([\"']TMUX[\"']|unset TMUX|env_for\(|env_m\(|self\.env\b|assertNotIn\([\"']TMUX[\"']")


def unsafe_kill_server(source):
    """True when `source` runs kill-server without evidence of a private server and a cleared $TMUX."""
    if "kill-server" not in source:
        return False
    return not (PRIVATE.search(source) and CLEARED.search(source))


def candidates():
    roots = [HERE, os.path.join(REPO, "tools"), os.path.join(REPO, "brainstem", "examples")]
    for root in roots:
        for d, _, files in os.walk(root):
            for f in files:
                if f.endswith((".py", ".sh")) and f != os.path.basename(__file__):
                    yield os.path.join(d, f)


class TmuxIsolationTest(unittest.TestCase):

    def test_every_committed_kill_server_has_a_private_server(self):
        bad = []
        for path in candidates():
            with open(path, encoding="utf-8", errors="replace") as f:
                if unsafe_kill_server(f.read()):
                    bad.append(os.path.relpath(path, REPO))
        self.assertEqual([], bad, "kill-server with no private-server evidence (a -L <unique> socket, and $TMUX cleared)")

    def test_the_tripwire_fires_on_the_incident_and_stays_quiet_on_the_safe_forms(self):
        incident = "TMUX_TMPDIR=$T tmux new-session -d -s x\nTMUX_TMPDIR=$T tmux kill-server\n"
        self.assertFalse(PRIVATE.search("tmux kill-server\n"))
        self.assertTrue(unsafe_kill_server("tmux kill-server\n"))
        self.assertTrue(unsafe_kill_server(incident), "TMUX_TMPDIR alone is exactly the incident")
        self.assertTrue(unsafe_kill_server("env -i TMUX_TMPDIR=$T tmux kill-server\n"), "a private TMUX_TMPDIR is not -L")
        self.assertFalse(unsafe_kill_server("env -i tmux -L x -f /dev/null kill-server\n"))
        self.assertFalse(unsafe_kill_server("env.pop('TMUX')\nrun(['tmux','-L',label,'kill-server'],env)\n"))
        self.assertFalse(unsafe_kill_server("tmux -L probe-1 -f /dev/null kill-server  # env -i\n"))
        self.assertFalse(unsafe_kill_server("no tmux here\n"))


if __name__ == "__main__":
    unittest.main()
