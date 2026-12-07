"""Private tmux servers for the real-tmux tests: started, recorded by PID, and confirmed dead.

One helper for the three classes that start their own server (`RealTmuxTestCase` in
test_sessions.py, `RealTmuxSessionTestCase` in test_session_dispatch.py, `RealTmuxScreen` in
test_screen.py), and for any scratch harness that starts one. Not collected by discover (the
name does not start with `test`).

WHY. Before this, teardown was "list, kill-server, rmtree the socket dir", with kill-server's
return code ignored and nothing recording the server's PID. A kill-server that timed out under
load left the server running and then deleted its socket, after which nothing could reach it by
label; an interrupted run (timeout, tree kill, Ctrl-C) ran no cleanup at all. Servers leaked that
way kept a tick loop printing for days. So:

* `PrivateServer.run` records the server's PID and start time right after the first successful
  `new-session` (`display-message -p '#{pid}'`; start time from /proc/<pid>/stat field 22 on
  Linux, `ps -o lstart=` elsewhere). PID plus start time is the server's identity: no signal is
  ever sent to a PID whose start time no longer matches, so a reused PID is never touched.
* `PrivateServer.teardown` keeps the guards (every session on the server carries the test
  prefix, or nothing is killed), sends kill-server and CHECKS its return code, waits up to 5 s
  for the PID to exit, then SIGTERM, then SIGKILL after 2 s. The socket dir is removed only
  once the server is confirmed dead. If it will not die, the test fails naming the PID and the
  dir is left, so a human can still reach the server by its socket.
* A module-level registry of recorded servers is killed (same identity check) from `atexit` and
  from SIGTERM / SIGINT / SIGHUP handlers, each chained to the handler it replaced. SIGKILL
  cannot be covered; the bounded tick loops in the test files are the backstop for that.
* `check_module` is the per-module leak check (each file's tearDownModule), and `snapshot` /
  `check_suite` (run as `python3 -m tests._tmux_private snapshot|check FILE`, from run-tests.sh)
  are the per-suite one.

GUARDS, unchanged: nothing here runs `tmux` without `-L <label>`, nothing lists or reads the
default server, and the suite check identifies servers by process table (label after `-L`,
`-S` path, or TMUX_TMPDIR), never by asking a tmux server anything.

WINDOWS / psmux: the PID checks are skipped (`PID_CHECK` is False, reason in `NO_PID_REASON`).
psmux keeps no socket under TMUX_TMPDIR, there is no start time to prove identity with, and
`os.kill(pid, 0)` on Windows terminates the process instead of probing it. Teardown there is
the guarded kill-server with its return code checked, as before.

TEST-ONLY FAULT HOOK: `GB_TEST_TMUX_FAULT=survive` turns every kill this module performs into a
no-op (kill-server is not sent and no signal is delivered), so a server outlives teardown. It
exists only for the fault proof: with it set, the test's teardown, the module check and the suite
check must each fail and name the PID. Never set it otherwise; a server it leaves must be killed
by hand, by PID.
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

LABEL_PREFIX = "fabtest"
SOCKET_DIR_PREFIX = "fmux-"
SOCKET_ROOT = "/tmp"
FAULT_ENV = "GB_TEST_TMUX_FAULT"
#: run-tests.sh sets this to a token unique to one suite run; a server inherits it in its
#: environment, which lets the suite check tell its own leftovers from a concurrent run's (Linux).
SUITE_ENV = "GB_TEST_SUITE_RUN"
KILL_SERVER_WAIT = 5.0
SIGNAL_WAIT = 2.0

PID_CHECK = os.name != "nt"
NO_PID_REASON = ("PID checks skipped on Windows: psmux keeps no socket under TMUX_TMPDIR, there is "
                 "no server start time to prove identity with, and os.kill(pid, 0) there terminates "
                 "the process instead of probing it")

_REGISTRY = {}      # pid -> PrivateServer, for servers recorded and not yet confirmed dead
_DIRS = {}          # socket dir -> PrivateServer, for dirs this process made and has not removed
_PREVIOUS = {}      # signal number -> the handler ours replaced
_OWNER = os.getpid()  # a forked child inherits the registry and handlers; only this process acts


def _fault():
    return os.environ.get(FAULT_ENV) == "survive"


# --- process identity -------------------------------------------------------


def start_time(pid):
    """The process's start time as an opaque string, or None if it is gone (or a zombie)."""
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/%d/stat" % pid) as f:
                data = f.read()
        except OSError:
            return None
        fields = data.rsplit(")", 1)[-1].split()     # fields[0] is field 3 (state)
        if len(fields) < 20 or fields[0] in ("Z", "X"):
            return None
        return fields[19]                            # field 22, starttime
    try:
        proc = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = proc.stdout.decode("utf-8", "replace").strip()
    return out if proc.returncode == 0 and out else None


def same_process(pid, start):
    """True only while `pid` is still the process that had start time `start`."""
    return start is not None and start_time(pid) == start


def _wait_gone(pid, start, seconds):
    deadline = time.time() + seconds
    while same_process(pid, start):
        if time.time() >= deadline:
            return False
        time.sleep(0.05)
    return True


def terminate(pid, start, grace=KILL_SERVER_WAIT):
    """Wait `grace` s for pid to exit, then SIGTERM, then SIGKILL after 2 s. True once it is gone.

    The identity check runs immediately before each signal, so a PID that has been reused by
    another process is never signalled."""
    if _wait_gone(pid, start, grace):
        return True
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        if not _fault() and same_process(pid, start):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
        if _wait_gone(pid, start, SIGNAL_WAIT):
            return True
    return False


# --- one private server -----------------------------------------------------


def make_socket_home():
    """A short mkdtemp under /tmp for TMUX_TMPDIR (an AF_UNIX path is capped at 104 bytes and
    macOS's default TMPDIR is long enough to blow that), tracked for the module leak check."""
    return tempfile.mkdtemp(prefix=SOCKET_DIR_PREFIX, dir=SOCKET_ROOT)


class PrivateServer(object):
    """A tmux server on `-L label` under its own socket dir, which this process started."""

    def __init__(self, label, session_prefix):
        assert label.startswith(LABEL_PREFIX), "a private server's label starts with %r" % LABEL_PREFIX
        self.label = label
        self.session_prefix = session_prefix
        self.tmux = shutil.which("tmux")
        self.socket_home = make_socket_home()
        _DIRS[self.socket_home] = self
        self.pid = None
        self.start = None

    def env(self):
        env = dict(os.environ)
        env["TMUX_TMPDIR"] = self.socket_home
        env.pop("TMUX", None)                       # never inherit the caller's tmux client
        return env

    def run(self, args, check=False, timeout=20):
        """`tmux -L <label> <args>`; records the server the first time a new-session succeeds."""
        argv = [self.tmux, "-L", self.label] + list(args)
        proc = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, timeout=timeout, env=self.env())
        out = proc.stdout.decode("utf-8", "replace")
        if check and proc.returncode != 0:
            raise AssertionError("tmux %s failed: %s" % (" ".join(args), out))
        if proc.returncode == 0 and self.pid is None and "new-session" in args:
            self.record()
        return proc.returncode, out

    def record(self):
        """Read the server's PID and start time and put it in the registry."""
        if not PID_CHECK:
            return
        _code, out = self.run(["display-message", "-p", "#{pid}"])
        try:
            pid = int(out.strip())
        except ValueError:
            raise AssertionError("private tmux server %r: could not read its PID (%r)"
                                 % (self.label, out.strip()))
        start = start_time(pid)
        if start is None:
            raise AssertionError("private tmux server %r: PID %d has no start time" % (self.label, pid))
        self.pid, self.start = pid, start
        _REGISTRY[pid] = self

    def describe(self):
        return "tmux server pid %s (label %s, socket dir %s)" % (self.pid, self.label, self.socket_home)

    def _forget(self, remove_dir=True):
        _REGISTRY.pop(self.pid, None)
        if remove_dir:
            shutil.rmtree(self.socket_home, True)
            _DIRS.pop(self.socket_home, None)

    def _answers(self):
        try:
            code, _out = self.run(["list-sessions", "-F", "#{session_name}"])
        except subprocess.TimeoutExpired:
            return True                              # a wedged server is still a server
        return code == 0

    def teardown(self):
        """Kill the server, after proving it holds only test sessions, and confirm it is dead."""
        try:
            code, out = self.run(["list-sessions", "-F", "#{session_name}"])
        except subprocess.TimeoutExpired:
            code, out = None, ""
        if code == 0:
            for line in out.splitlines():
                if line.strip() and not line.strip().startswith(self.session_prefix):
                    self._forget(remove_dir=False)   # refused: nothing may kill it automatically
                    raise AssertionError(
                        "private tmux server %r holds a session this test did not create "
                        "(%r) — refusing to kill the server; %s left in place"
                        % (self.label, line, self.socket_home))
        if _fault():
            kill_rc, kill_out = "skipped (%s=survive)" % FAULT_ENV, ""
        else:
            try:
                kill_rc, kill_out = self.run(["kill-server"])
            except subprocess.TimeoutExpired:
                kill_rc, kill_out = "timeout", ""
        if self.pid is None:
            # Never recorded: the bootstrap failed, or this is psmux (NO_PID_REASON). The only
            # evidence left is whether the label still answers.
            if kill_rc != 0 and self._answers():
                raise AssertionError("private tmux server %r survived kill-server (rc %s: %s); "
                                     "%s left in place" % (self.label, kill_rc, kill_out.strip(),
                                                           self.socket_home))
            self._forget()
            return
        if terminate(self.pid, self.start):
            if kill_rc != 0 and code == 0:
                # It was alive and kill-server did not report success: say so. Not a failure,
                # since the PID check (and signals, if it came to that) confirmed nothing leaked.
                sys.stderr.write("note: %s: kill-server rc %s (%s); confirmed dead by PID\n"
                                 % (self.describe(), kill_rc, kill_out.strip()))
            self._forget()
            return
        raise AssertionError("%s survived kill-server (rc %s), SIGTERM and SIGKILL; the socket dir "
                             "is left so it can still be reached" % (self.describe(), kill_rc))


# --- interrupted runs: atexit and signals -----------------------------------


def kill_registered(why):
    """Kill every registered server that is still the process we recorded. Returns the leftovers."""
    left = []
    if os.getpid() != _OWNER:
        return left                                 # a forked child: the servers are not its own
    for pid, srv in sorted(_REGISTRY.items()):
        if not same_process(pid, srv.start):
            srv._forget()
            continue
        if terminate(pid, srv.start, grace=0):
            sys.stderr.write("%s: killed %s\n" % (why, srv.describe()))
            srv._forget()
        else:
            left.append(srv)
    return left


def _on_exit():
    kill_registered("tmux cleanup at exit")


def _on_signal(signum, frame):
    kill_registered("tmux cleanup on signal %d" % signum)
    previous = _PREVIOUS.get(signum)
    if callable(previous):
        previous(signum, frame)                     # default_int_handler raises KeyboardInterrupt
    elif previous == signal.SIG_IGN:
        return
    else:                                           # SIG_DFL, or a handler set outside Python
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)


def _install():
    """At import, so a runner that installs its own SIGINT handler later (unittest -c) wraps ours
    and keeps its graceful first Ctrl-C."""
    if not PID_CHECK:
        return
    atexit.register(_on_exit)
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):    # SIGHUP: the parent's terminal went away
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            _PREVIOUS[sig] = signal.signal(sig, _on_signal)
        except (ValueError, OSError):               # not the main thread
            pass


_install()


# --- the per-module leak check ----------------------------------------------


def check_module(module):
    """tearDownModule body: every recorded server is dead and no socket dir this process made
    remains. On a leftover it names the PID and label, kills it (identity-checked), and fails."""
    if not PID_CHECK:
        return
    problems = []
    for pid, srv in sorted(_REGISTRY.items()):
        if not same_process(pid, srv.start):
            srv._forget()
            continue
        if terminate(pid, srv.start, grace=0):
            problems.append("%s was still running; killed it now" % srv.describe())
            srv._forget()
        else:
            problems.append("%s is still running and would not die; dir left" % srv.describe())
    for path, srv in sorted(_DIRS.items()):
        if not os.path.exists(path):
            _DIRS.pop(path, None)
            continue
        if srv.pid is not None and srv.pid in _REGISTRY:
            continue                                # already named above: alive, dir kept
        problems.append("socket dir %s (label %s) made by this process remains" % (path, srv.label))
        alive = same_process(srv.pid, srv.start) if srv.pid is not None else srv._answers()
        if alive:                                   # e.g. refused by the guard: a human's to look at
            problems[-1] += "; its server is still running, so the dir is left"
        else:
            srv._forget()                           # its server is confirmed gone
    if problems:
        raise AssertionError("%s left tmux behind: %s" % (module, "; ".join(problems)))


# --- the per-suite leak check (run-tests.sh) --------------------------------


def _ours(argv, environ):
    """Label or socket that marks a test server, else None. Matches by label or socket path only,
    so a shared machine's other tmux servers never count."""
    for i, arg in enumerate(argv[:-1]):
        nxt = argv[i + 1]
        if arg == "-L" and nxt.startswith(LABEL_PREFIX):
            return "label %s" % nxt
        if arg == "-S" and os.path.basename(os.path.dirname(nxt)).startswith(SOCKET_DIR_PREFIX):
            return "socket %s" % nxt
    tmpdir = environ.get("TMUX_TMPDIR", "")
    if os.path.basename(tmpdir.rstrip("/")).startswith(SOCKET_DIR_PREFIX):
        return "TMUX_TMPDIR %s" % tmpdir
    return None


def tmux_servers():
    """{pid: {"start", "what", "suite"}} for this uid's tmux servers that look like test servers."""
    found = {}
    uid = os.getuid()
    if sys.platform.startswith("linux"):
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            base = "/proc/" + name
            try:
                if os.stat(base).st_uid != uid:
                    continue
                with open(base + "/comm") as f:
                    comm = f.read().strip()
                if comm != "tmux: server":           # a client's comm is plain "tmux"
                    continue
                with open(base + "/cmdline", "rb") as f:
                    argv = f.read().decode("utf-8", "replace").split("\0")
                with open(base + "/environ", "rb") as f:
                    environ = dict(kv.split("=", 1) for kv in
                                   f.read().decode("utf-8", "replace").split("\0") if "=" in kv)
            except OSError:
                continue
            what = _ours(argv, environ)
            if what:
                pid = int(name)
                found[pid] = {"start": start_time(pid), "what": what, "suite": environ.get(SUITE_ENV)}
        return found
    proc = subprocess.run(["ps", "-U", str(uid), "-o", "pid=,ppid=,command="], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=30)
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) < 3 or os.path.basename(parts[2]) != "tmux" or parts[1] != "1":
            continue                                 # a daemonised server's parent is launchd
        what = _ours(parts[2:], {})
        if what:
            pid = int(parts[0])
            found[pid] = {"start": start_time(pid), "what": what, "suite": None}
    return found


def snapshot(path):
    with open(path, "w") as f:
        json.dump({str(k): v for k, v in tmux_servers().items()}, f)


def new_servers(path):
    """Servers present now and not in the snapshot (by PID AND start time), minus another
    concurrent suite run's (its token differs from ours)."""
    with open(path) as f:
        before = json.load(f)
    mine = os.environ.get(SUITE_ENV)
    out = {}
    for pid, info in tmux_servers().items():
        old = before.get(str(pid))
        if old and old.get("start") == info["start"]:
            continue
        if mine and info["suite"] and info["suite"] != mine:
            continue
        out[pid] = info
    return out


def check_suite(path, settle=3.0):
    """Exit status for run-tests.sh: 1 and the PIDs if the suite left a test tmux server behind."""
    if os.name == "nt":
        print("tmux leak check: skipped — %s" % NO_PID_REASON)
        return 0
    deadline = time.time() + settle
    left = new_servers(path)
    while left and time.time() < deadline:          # a server mid-exit gets a moment to finish
        time.sleep(0.2)
        left = new_servers(path)
    if not left:
        print("tmux leak check: OK (no test tmux server left by this suite)")
        return 0
    print("tmux leak check: FAIL — the suite left %d tmux server(s) running:" % len(left))
    for pid, info in sorted(left.items()):
        print("  pid %d (%s)" % (pid, info["what"]))
    return 1


def main(argv):
    if len(argv) != 2 or argv[0] not in ("snapshot", "check"):
        print("usage: python3 -m tests._tmux_private snapshot|check FILE", file=sys.stderr)
        return 2
    if os.name == "nt":
        return check_suite(argv[1]) if argv[0] == "check" else 0
    if argv[0] == "snapshot":
        snapshot(argv[1])
        return 0
    return check_suite(argv[1])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
