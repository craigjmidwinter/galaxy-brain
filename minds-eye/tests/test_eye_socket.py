"""eye honours a private tmux server: $MINDSEYE_TMUX_SOCKET names a `-L` label and EVERY tmux eye runs gets it.

Why (Windows, rows 33/34): MINDSEYE_TMUX only prepends the binary's directory to PATH and the core then runs a bare
`tmux`; CreateProcess appends .exe only, so a tmux.cmd wrapper is skipped and the real psmux (the LIVE server) runs.
An environment variable does not move psmux to another server either. A private server can only be asked for on the
command line, so eye puts `-L <label>` there itself.

  * argv level: tmux_argv inserts it, leaves other programs, an explicit -L/-S and the unset case alone;
  * every way eye starts tmux (_run, _run_out, _run_foreground, _inner_prefix, the pane lister, _tmux_out) goes
    through it, checked on the argv each hands to subprocess;
  * a bad label is refused (exit 2), never ignored: ignoring it would use the default server;
  * real tmux: with no shim on PATH at all, eye's calls reach the labelled server and, without the variable, do not.
"""
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mindseye import cli  # noqa: E402
from private_tmux import PrivateTmux  # noqa: E402


class ArgvTest(unittest.TestCase):

    def test_inserted_after_tmux(self):
        with mock.patch.dict(os.environ, {cli.SOCKET_ENV: "eyeprobe-1-ab"}):
            self.assertEqual(cli.tmux_argv(["tmux", "has-session", "-t", "=x"]),
                             ["tmux", "-L", "eyeprobe-1-ab", "has-session", "-t", "=x"])
            self.assertEqual(cli.tmux_argv(["C:\\psmux\\tmux.exe", "-V"])[:3], ["C:\\psmux\\tmux.exe", "-L", "eyeprobe-1-ab"])

    def test_left_alone(self):
        with mock.patch.dict(os.environ, {cli.SOCKET_ENV: "lbl"}):
            for argv in (["ssh", "host", "tmux"], ["tmux", "-L", "other", "ls"], ["tmux", "-S", "/p", "ls"], []):
                self.assertEqual(cli.tmux_argv(argv), argv)
        env = {k: v for k, v in os.environ.items() if k != cli.SOCKET_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(cli.tmux_argv(["tmux", "ls"]), ["tmux", "ls"])

    def test_a_bad_label_is_refused_not_ignored(self):
        for bad in ("../x", "a b", "a/b", "-L", "x;y", "", "é"):
            with mock.patch.dict(os.environ, {cli.SOCKET_ENV: bad}):
                if bad:
                    self.assertTrue(cli.socket_problem(), bad)
                    with mock.patch.object(cli.sys, "stderr", new=mock.MagicMock()):
                        self.assertEqual(cli.main(["slots"]), 2, bad)
                else:
                    self.assertEqual(cli.socket_problem(), "")
        with mock.patch.dict(os.environ, {cli.SOCKET_ENV: "eyeprobe-12-ab.cd_e"}):
            self.assertEqual(cli.socket_problem(), "")


class EveryCallTest(unittest.TestCase):
    """Each place eye starts tmux hands subprocess an argv with the socket in it."""

    def seen(self, fn, *a):
        got = []

        def fake(argv, *args, **kw):
            got.append(list(argv))
            return mock.MagicMock(returncode=0, stdout=b"", stderr=b"") if not isinstance(argv, int) else 0
        with mock.patch.dict(os.environ, {cli.SOCKET_ENV: "lbl-7"}), \
                mock.patch.object(cli.subprocess, "call", side_effect=lambda argv, *x, **k: got.append(list(argv)) or 0), \
                mock.patch.object(cli.subprocess, "run", side_effect=fake):
            fn(*a)
        return got

    def test_every_wrapper(self):
        cases = [(cli._run, (["tmux", "has-session", "-t", "=s"],)),
                 (cli._run_out, (["tmux", "-V"],)),
                 (cli._run_foreground, (["tmux", "attach", "-t", "=s"],)),
                 (cli._inner_prefix, ()),
                 (cli._tmux_out, (["list-sessions"],))]
        pane_lister = next((getattr(cli, n) for n in dir(cli) if n.startswith("_") and "pane" in n and
                            callable(getattr(cli, n)) and getattr(cli, n).__code__.co_argcount == 1
                            and "list-panes" in getattr(cli, n).__code__.co_consts), None)
        for fn, args in cases:
            got = self.seen(fn, *args)
            self.assertTrue(got and all(c[:3] == ["tmux", "-L", "lbl-7"] for c in got), (fn.__name__, got))
        self.assertIsNotNone(pane_lister, "the pane lister was not found")
        got = self.seen(pane_lister, "sess")
        self.assertTrue(got and got[0][:3] == ["tmux", "-L", "lbl-7"], got)


@unittest.skipIf(os.name == "nt" or not shutil.which("tmux"), "needs a POSIX tmux")
class RealServerTest(unittest.TestCase):

    def test_calls_reach_the_labelled_server_with_no_shim_on_path(self):
        pt = PrivateTmux("eyesock")
        try:
            rc = pt.run("new-session", "-d", "-s", "sockprobe")
            self.assertEqual(rc.returncode, 0, rc.stderr)
            real_dir = os.path.dirname(pt.real)
            env = {"PATH": real_dir + ":/usr/bin:/bin", "TMUX_TMPDIR": pt.tmpdir, "TERM": "xterm"}
            self.assertNotIn("TMUX", env)
            self.assertFalse(os.path.exists(os.path.join(real_dir, "tmux.cmd")))
            # the variable set: eye's own plumbing (bare `tmux`, no shim) lists OUR server
            with mock.patch.dict(os.environ, dict(env, **{cli.SOCKET_ENV: pt.label}), clear=True):
                rc_, lines = cli._run_out(["tmux", "list-sessions", "-F", "#{session_name}"])
                self.assertEqual((rc_, lines), (0, ["sockprobe"]))
                self.assertEqual(cli._run(["tmux", "has-session", "-t", "=sockprobe"]), 0)
            # the variable unset: the same call reaches the DEFAULT socket of this TMUX_TMPDIR, where nothing runs
            with mock.patch.dict(os.environ, env, clear=True):
                rc_, lines = cli._run_out(["tmux", "list-sessions", "-F", "#{session_name}"])
                self.assertNotEqual(rc_, 0)
                self.assertEqual(lines, [])
        finally:
            pt.kill()


@unittest.skipIf(os.name == "nt" or not shutil.which("tmux"), "needs a POSIX tmux")
class ProbeGateTest(unittest.TestCase):
    """tools/eye_probe.py refuses to drive an eye that does not use its private server (exit 2, nothing changed)."""

    def test_an_older_eye_that_ignores_the_variable_is_refused(self):
        import tempfile
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        work = tempfile.mkdtemp(prefix="eye-gate-", dir="/tmp")
        try:
            old = os.path.join(work, "eye")
            with open(old, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nunset MINDSEYE_TMUX_SOCKET\nPATH=/usr/bin:/bin\nexport PATH\n"
                        "exec %s %s \"$@\"\n" % (sys.executable, os.path.join(root, "minds-eye", "bin", "eye")))
            os.chmod(old, 0o755)
            # the whole run happens under a TMUX_TMPDIR of its own with $TMUX cleared: even a probe that failed to
            # isolate could only reach a server in this directory, never the operator's
            env = {"PATH": os.path.dirname(sys.executable) + ":" + os.path.dirname(shutil.which("tmux")) +
                   ":/usr/bin:/bin", "TMUX_TMPDIR": work, "TERM": "xterm", "HOME": work}
            self.assertNotIn("TMUX", env)
            p = subprocess.run([sys.executable, os.path.join(root, "tools", "eye_probe.py"),
                                os.path.join(work, "scratch"), "--eye", old], env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, encoding="utf-8", timeout=120)
            self.assertEqual(p.returncode, 2, p.stdout)
            self.assertIn("REFUSED", p.stdout)
            self.assertIn("did not list the sentinel session", p.stdout)
            self.assertNotIn("PASS  eye slots", p.stdout, "no mutating eye step may have run")
            self.assertNotIn("PASS  eye pin", p.stdout)
        finally:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
