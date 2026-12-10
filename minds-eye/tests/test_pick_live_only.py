"""B1: the hop list holds only live agent sessions; `--all` shows the rest.

Measured on a private tmux server (`-L <unique> -f /dev/null`, tests/private_tmux.py), never the operator's: one session whose
shell runs an agent, one plain shell, one pane whose process has exited (remain-on-exit), and one
pane whose own process is the agent. `eye pick --list-only` must list the two agents and no
other; `--all` must add the shell and the dead pane. Skipped without tmux.
"""
import os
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
SLEEP = shutil.which("sleep")
#: The real interpreter, not a launcher or venv shim, so a symlink to it named `claude` still finds its own stdlib.
PYTHON = os.path.realpath(sys.executable)


def own_ps_rows(ps_text, roots):
    """The rows of `ps -A -o pid,ppid,command` output for `roots` (this test's pane pids) and
    their descendants, and NO other row. Pure. A failure dump lands in a CI log on a machine where
    real agents run; their command lines are not this test's to print."""
    procs = {}
    for line in ps_text.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            procs[int(parts[0])] = (int(parts[1]), line)
    keep = set(roots) & set(procs)
    grew = True
    while grew:
        grew = False
        for pid, (ppid, _line) in procs.items():
            if ppid in keep and pid not in keep:
                keep.add(pid)
                grew = True
    return [procs[p][1] for p in sorted(keep)]


class OwnPsRowsTest(unittest.TestCase):

    def test_only_the_tests_own_tree_is_kept(self):
        ps = ("  PID  PPID COMMAND\n"
              "  100     1 tmux -L eyepick-1 new-session\n"
              "  200   100 sh -c claude 600; :\n"
              "  201   200 claude 600\n"
              "  202   201 sleep 1\n"
              "  300     1 claude --some-secret-arg\n"
              "  301   300 claude --resume abc\n")
        rows = own_ps_rows(ps, [200, 999])
        self.assertEqual(["200", "201", "202"], [r.split()[0] for r in rows])
        self.assertFalse(any("secret" in r or "resume" in r for r in rows))
        self.assertEqual([], own_ps_rows(ps, []))


@unittest.skipUnless(TMUX and SLEEP and os.name == "posix", "needs tmux and sleep on posix")
class HopListLiveOnlyTest(unittest.TestCase):

    def setUp(self):
        self.pt = PrivateTmux("eyepick")
        self.addCleanup(self.pt.kill)            # kills ONLY this test's own -L server
        self.tmp = tempfile.mkdtemp(prefix="eye-b1-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for d in ("bin", "home", "state"):
            os.makedirs(os.path.join(self.tmp, d))
        # an agent is recognised by the basename of its command line: a SYMLINK named claude to the
        # real Python, running a two-line sleeper (`claude <sleeper> 600`). Not a copy: on macOS (arm64)
        # a copied system binary is killed at exec with SIGKILL (measured on a real Mac, 2026-12-03:
        # rc -9), while a symlink runs the original, signed binary and still shows `.../claude` as its
        # command line in ps. Not a symlink to `sleep`: GitHub's ubuntu runners ship sleep as a Rust
        # coreutils multicall binary, which refuses to run under any name but its own ("Security
        # violation: Requested utility `claude` does not match executable name", public CI 2026-12-08).
        self.claude = os.path.join(self.tmp, "bin", "claude")
        os.symlink(PYTHON, self.claude)
        self.sleeper = os.path.join(self.tmp, "bin", "sleeper.py")
        with open(self.sleeper, "w", encoding="utf-8") as f:
            f.write("import sys, time\ntime.sleep(float(sys.argv[1]))\n")
        # Run it once, here, before anything is timed, so a shim that cannot run fails by name
        # rather than reading as "no agent".
        first = subprocess.run([self.claude, self.sleeper, "0"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=60)
        self.assertEqual(0, first.returncode, "the claude shim (a symlink to python) cannot run here: rc=%s %r"
                         % (first.returncode, first.stderr[-300:]))
        self.env = self.pt.env(HOME=os.path.join(self.tmp, "home"),
                               GB_STATE=os.path.join(self.tmp, "state"),
                               CC_COCKPIT_STATE=os.path.join(self.tmp, "state"),
                               PYTHONPATH="%s:%s" % (REPO, GB))
        self.env["PATH"] = "%s:%s" % (os.path.join(self.tmp, "bin"), self.env["PATH"])   # shim stays after claude's dir

    def tmux(self, *argv):
        subprocess.check_call([self.pt.bin] + list(argv), env=self.env)

    def listing(self, *extra):
        out = subprocess.run([sys.executable, "-I", os.path.join(REPO, "bin", "eye"),
                              "pick", "--list-only"] + list(extra), env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             encoding="utf-8", timeout=60)
        return [line.split()[0] for line in out.stdout.splitlines() if line.strip()], out

    def diagnosis(self):
        """What the observer saw, for a failure message: the panes, the process table rows of
        their processes, and the observer's own classification (or the traceback that stopped it).
        ONLY this test's private server and its panes' process trees: nothing of the host's."""
        panes = self.pt.run("list-panes", "-a", "-F",
                            "#{session_name}|#{pane_pid}|#{pane_current_command}|#{pane_dead}",
                            env=self.env).stdout
        ps = subprocess.run(["ps", "-A", "-o", "pid,ppid,command"], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace").stdout
        roots = [int(ln.split("|")[1]) for ln in panes.splitlines()
                 if ln.count("|") >= 3 and ln.split("|")[1].isdigit()]
        mine = own_ps_rows(ps, roots)[:20]
        obs = subprocess.run([sys.executable, "-I", "-c",
                              "import sys; sys.path[:0] = [%r, %r]\n"
                              "from galaxybrain.tui import observe as o\n"
                              # sockets=("",): the shim's private server only. The default
                              # list adds "fabric", which the shim would turn into the HOST's server.
                              "for r in o.observe_sessions(sockets=('',)): print(r.name, r.agent, r.windows)"
                              % (REPO, GB)],
                             env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", timeout=60).stdout
        return "\n--- panes:\n%s--- ps (agent rows):\n%s\n--- observer:\n%s" % (
            panes, "\n".join(mine), obs[-2000:])

    def test_default_lists_live_agents_only_and_all_lists_the_rest(self):
        self.tmux("new-session", "-d", "-s", "plainshell")
        self.tmux("set-option", "-g", "remain-on-exit", "on")   # before the pane can exit
        self.tmux("new-session", "-d", "-s", "agent1", "sh -c 'claude %s 600; :'" % self.sleeper)
        self.tmux("new-session", "-d", "-s", "directagent", "claude %s 600" % self.sleeper)
        self.tmux("new-session", "-d", "-s", "deadpane", "sleep 0.1")
        # Polled, not one fixed sleep: the agents are listed once their processes are up, and a
        # slow host (a first exec, a loaded CI box) gets up to 15 s before that is a failure.
        deadline = time.monotonic() + 15
        while True:
            time.sleep(0.5)
            names, out = self.listing()
            if sorted(names) == ["agent1", "directagent"] or time.monotonic() > deadline:
                break
        if sorted(names) != ["agent1", "directagent"]:
            self.fail("live agents %r, expected ['agent1', 'directagent']\n%s%s"
                      % (sorted(names), out.stdout + out.stderr, self.diagnosis()))
        names_all, out = self.listing("--all")
        self.assertEqual(["agent1", "deadpane", "directagent", "plainshell"],
                         sorted(names_all), out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
