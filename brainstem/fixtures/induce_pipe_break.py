"""Induce the defect FOR REAL — kill the writer by pid and prove it died.

The first version of this passed while proving nothing: its pkill pattern never
matched (tmux quotes the path, `cat >> '/p'`), the log kept growing, and the
only "True" it produced came from an activity value I had fabricated. That is
the shape of check the report warned about, written by accident while trying to
avoid it. This one kills by pid, asserts the process is gone, and asserts the
log has genuinely stopped moving before it asks the question.
"""
import os
import signal
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE = tempfile.mkdtemp(prefix="pipe-probe-")
os.environ["CC_COCKPIT_STATE"] = STATE
sys.path.insert(0, os.path.join(ROOT, "bin"))

import importlib.machinery
import importlib.util

loader = importlib.machinery.SourceFileLoader(
    "stemd_probe", os.path.join(ROOT, "bin", "stemd"))
spec = importlib.util.spec_from_loader("stemd_probe", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)

SESS = "zz-pipe-probe"


def _setup():
    """Its own throwaway session and state home. Nothing here can
    reach a fleet pane or a real pane log."""
    subprocess.run(["tmux", "kill-session", "-t", SESS],
                   capture_output=True)
    subprocess.run(["tmux", "new-session", "-d", "-s", SESS,
                    "-x", "100", "-y", "20"], check=True)


_setup()


def tmux(*a):
    return subprocess.run(["tmux"] + list(a), capture_output=True,
                          text=True).stdout.strip()


def flag(w):
    for line in tmux("list-panes", "-a", "-F",
                     "#{window_id} #{pane_pipe} #{window_activity}").splitlines():
        b = line.split()
        if b[0] == w:
            return b[1], float(b[2])
    return None, 0.0


def writers(log):
    """Whoever actually holds the log open for writing, by fd.

    NOT a ps grep. `pipe-pane` runs `sh -c "cat >> file"`, which is TWO
    processes: the wrapper, whose argv contains the path, and the cat it
    forks, whose argv is just `cat`. The first version of this probe grepped
    for the path, killed the wrapper, declared the writer dead — and the cat
    went on writing, so the log grew by 462 bytes while the probe asserted it
    was frozen. lsof answers the question that was actually being asked."""
    out = subprocess.run(["lsof", "-t", log],
                         capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


w = tmux("list-windows", "-t", SESS, "-F", "#{window_id}").split("\n")[0]
log = m.pane_log(w)
assert m.start_pipe(w), "could not attach the pipe"
tmux("send-keys", "-t", SESS, "echo before-the-kill", "Enter")
time.sleep(0.6)
size_before = os.path.getsize(log)
pids = writers(log)
print("window %s" % w)
print("HEALTHY   : log=%d bytes  writers=%s  flag=%s"
      % (size_before, pids, flag(w)[0]))
assert pids, "no writer found; the probe cannot break what it cannot see"

# --- kill the writer, and PROVE it is dead ---------------------------------
for pid in pids:
    os.kill(pid, signal.SIGKILL)
for _ in range(100):
    if not writers(log):
        break
    time.sleep(0.05)
assert not writers(log), "the writer survived; probe invalid"
print("KILLED    : writers=%s" % writers(log))

# --- and prove the log has genuinely stopped moving ------------------------
tmux("send-keys", "-t", SESS, "echo after-the-kill-one", "Enter")
tmux("send-keys", "-t", SESS, "echo after-the-kill-two", "Enter")
time.sleep(1.5)
size_after = os.path.getsize(log)
pane = tmux("capture-pane", "-p", "-t", SESS)
produced = "after-the-kill-two" in pane
p, act = flag(w)

print("AFTER KILL: log %d -> %d bytes (delta %d)"
      % (size_before, size_after, size_after - size_before))
print("            pane produced new output? %s" % produced)
print("            tmux #{pane_pipe} = %s   <- unchanged; the flag cannot fail"
      % p)
print("            activity is %.1fs ahead of the log mtime"
      % (act - os.path.getmtime(log)))

assert size_after == size_before, \
    "the log kept growing, so the pipe was not actually broken"
assert produced, "the pane produced nothing; a quiet pane proves nothing here"
assert p == "1", "tmux noticed the dead writer, so the premise is wrong"

# The artefact check, against the clock it will really see. PIPE_STALE_AFTER
# is the grace, so a defect seconds old is deliberately NOT reported yet —
# that is the anti-thrash half doing its job, not a miss.
now = time.time()
print("            pipe_is_stale now (%.0fs old, grace %.0fs) -> %s"
      % (now - os.path.getmtime(log), m.PIPE_STALE_AFTER,
         m.pipe_is_stale(w, act, now)))

# Age the log by the grace period. This is the SAME broken pipe, still dead,
# still reporting 1 — only the clock moves, which is what waiting would do.
aged = os.path.getmtime(log) - (m.PIPE_STALE_AFTER + 5)
os.utime(log, (aged, aged))
p2, act2 = flag(w)
verdict = m.pipe_is_stale(w, act2)
print("            after %.0fs of the same broken pipe -> %s   (want True)"
      % (m.PIPE_STALE_AFTER + 5, verdict))
assert p2 == "1", "tmux still says piped"
assert verdict is True, "the artefact check missed a provably dead writer"

# ...and a genuinely quiet pane, same broken state, must NOT trip it.
assert m.pipe_is_stale(w, aged - 3600) is False, \
    "a quiet pane would be re-piped — this is the thrash the report warned of"

# --- repair ---------------------------------------------------------------
# TRUNCATE FIRST, so the -O claim is testable. The log is opened `>>` and this
# probe has run against it before, so counting occurrences of a marker proved
# nothing about replay — it counted history. An empty file at the moment of
# re-attach makes the question exact: anything in here afterwards arrived
# through the new pipe, and if -O were lost the pane's whole scrollback
# (including `before-the-kill`, still on screen) would be sitting in it.
open(log, "w").close()
size_after = 0
assert m.start_pipe(w), "re-attach failed"
tmux("send-keys", "-t", SESS, "echo after-the-repair", "Enter")
for _ in range(120):
    if os.path.getsize(log) > size_after:
        break
    time.sleep(0.05)
body = open(log, encoding="utf-8", errors="replace").read()
print("REPAIRED  : log grew to %d bytes, writers=%s"
      % (os.path.getsize(log), writers(log)))
assert os.path.getsize(log) > size_after, "the log did not resume"
assert "after-the-repair" in body, "the post-repair line never landed"
assert "before-the-kill" not in body, \
    "-O was lost: the scrollback was replayed into a freshly emptied log"
print("            scrollback replayed? no — the emptied log holds only "
      "post-repair output (%d bytes)" % len(body))
print()
print("INDUCED-DEFECT PROBE: pass")

subprocess.run(["tmux", "kill-session", "-t", SESS], capture_output=True)
shutil.rmtree(STATE, ignore_errors=True)
