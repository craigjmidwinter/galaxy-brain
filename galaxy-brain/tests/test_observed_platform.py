"""`_sockets` and `_process_alive` — the two POSIX assumptions that cost every Windows node its
census, silently, for nine days.

WHY THE SUITE DID NOT ALREADY COVER THIS. `inventory()` takes `sockets=` and `alive=` as
injection seams, and every existing test uses them — correctly, because a test that enumerates
the developer's real tmux server is a measurement of the machine and not a test
(`test_observed_write`'s header says so). The cost is that the DEFAULTS behind those seams were
reached only in production, and both of them were wrong on Windows:

  * `_sockets()` called `os.getuid()` unconditionally to build `/tmp/tmux-<uid>`. That attribute
    does not exist on Windows, so it raised `AttributeError` — which
    `Runner._write_observed`'s `except Exception` swallowed, exactly as designed. The daemon
    stayed up, `observed.json` was never written, and `fab`/`eye` had no fleet view and no error
    to point at. Measured on host-b 2026-09-25.

  * `_process_alive()` used the POSIX `os.kill(pid, 0)` idiom. On Windows `signal.CTRL_C_EVENT`
    IS `0`, so CPython routes that to `GenerateConsoleCtrlEvent(CTRL_C_EVENT, pid)` — a
    read-only census delivering Ctrl-C to the agent panes it counts — and it returns SUCCESS for
    a pid that has already exited, so every row came back alive whether it was or not.

So these tests deliberately call the real defaults, and they are written to assert the same
CONTRACT on both platforms rather than to skip on one: the answers below are true of POSIX and
Windows alike, which is the point. Both were seen to fail before the fix existed.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import observed  # noqa: E402


class SocketsTest(unittest.TestCase):
    """`_sockets()` is total on every platform, and always offers the default server."""

    def setUp(self):
        self._saved = os.environ.get("TMUX_TMPDIR")

    def tearDown(self):
        if self._saved is None:
            os.environ.pop("TMUX_TMPDIR", None)
        else:
            os.environ["TMUX_TMPDIR"] = self._saved

    def test_it_does_not_raise_on_a_platform_without_getuid(self):
        """The regression itself. `AttributeError` here was invisible to the daemon and cost the
        whole census, so the assertion is simply that asking is safe."""
        os.environ.pop("TMUX_TMPDIR", None)
        self.assertIsInstance(observed._sockets(), list)

    def test_the_default_server_is_always_offered(self):
        """`default` means "run tmux with no -L", which is how psmux's only server is reached —
        so a node with no socket directory still gets censused rather than skipped."""
        os.environ["TMUX_TMPDIR"] = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "no-such-tmpdir")
        self.assertEqual(["default"], observed._sockets())

    def test_an_unlistable_tmpdir_costs_its_labels_and_nothing_else(self):
        """A path that exists but is not a directory raises `NotADirectoryError`, not
        `FileNotFoundError` — a second `OSError` shape, and it must cost only the labels."""
        os.environ["TMUX_TMPDIR"] = os.path.abspath(__file__)
        self.assertEqual(["default"], observed._sockets())


class ProcessAliveTest(unittest.TestCase):
    """The liveness probe must answer truthfully and must not touch what it asks about."""

    def test_a_live_process_is_alive(self):
        self.assertTrue(observed._process_alive(os.getpid()))

    def test_an_exited_process_is_not_alive(self):
        """The half that made Windows report every dead session as running."""
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        self.assertFalse(observed._process_alive(proc.pid),
                         "a pid that has exited was reported as running")

    def test_a_live_process_survives_being_asked_about(self):
        """A census that killed or interrupted what it counted would violate this module's
        header. `os.kill(pid, 0)` on Windows sends a console Ctrl-C; this asserts the probe is
        inert."""
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertTrue(observed._process_alive(proc.pid))
            self.assertIsNone(proc.poll(), "the probe disturbed the process it asked about")
            self.assertTrue(observed._process_alive(proc.pid),
                            "the process stopped being alive between two identical questions")
        finally:
            proc.kill()
            proc.wait()

    def test_nonsense_is_not_alive_rather_than_an_exception(self):
        for value in ("nonsense", None, "", 0.5):
            self.assertFalse(observed._process_alive(value), repr(value))

    def test_a_non_positive_pid_is_never_alive(self):
        """Its own case, because on POSIX these are not merely invalid — they are WILDCARDS.

        `os.kill(0, sig)` addresses the caller's entire process group and `os.kill(-1, sig)`
        every process the user may signal; both SUCCEED, so the POSIX branch reported a pid that
        cannot exist as running. Linux CI caught `-1`. Windows returned False for both already,
        but only because `OpenProcess` happens to fail — which is luck, not a guarantee, and not
        something a reader of this module should have to know.
        """
        for value in (0, -1, -2, -99999):
            self.assertFalse(observed._process_alive(value), repr(value))


if __name__ == "__main__":
    unittest.main()
