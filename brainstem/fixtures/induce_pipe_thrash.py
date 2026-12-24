#!/usr/bin/env python3
"""The two questions the pipe health check has to answer, both induced.

  1. An IDLE session, several cycles running: ZERO repairs.
  2. A LIVE pane whose pipe is wedged:        exactly ONE repair.

Written after shipping two versions that got (1) wrong in different ways, both
found on the live fleet rather than here:

  * v1 asked only "is the log older than the activity clock by more than the
    grace". A pane that produced 25 hours ago over a log 29 hours cold has a
    3.8-hour gap and is simply idle — audio-studio, total-connect-client and five
    others repaired on EVERY cycle, indefinitely, because re-attaching cannot
    change a condition about bytes that are already gone.
  * v2 rate-limited the retry on elapsed time, which bounds the rate of a busy
    loop without ending it.

The cost of getting this wrong is not the wasted repipes. Those events are the
conductor's signal channel: seven false alarms per cycle is how a real pipe
failure becomes invisible. A monitor that cries wolf every cycle has negative
value, not neutral value — which is why (1) is the first case here and not the
second.

Runs on a temp state home. No tmux, no fleet, no live pane.
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE = tempfile.mkdtemp(prefix="thrash-probe-")
os.environ["CC_COCKPIT_STATE"] = STATE
sys.path.insert(0, os.path.join(ROOT, "bin"))

import importlib.machinery
import importlib.util

loader = importlib.machinery.SourceFileLoader(
    "stemd_probe", os.path.join(ROOT, "bin", "stemd"))
spec = importlib.util.spec_from_loader("stemd_probe", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)

os.makedirs(os.path.join(STATE, "panes"), exist_ok=True)

# ensure_pipes() reads time.time() itself, so the probe has to own that clock or
# its synthetic timestamps land in a different epoch and every case falls
# through the idle gate. The first version of this file did exactly that and
# reported the WEDGED case as zero repairs — a probe measuring its own epoch
# mismatch. Advancing the clock between cycles is also what separates the idle
# gate from the rate limiter: without it, cycles 2..N are suppressed by elapsed
# time and the idle case would pass with the gate removed.
import types

CLOCK = [2_000_000.0]
_real_time = m.time
m.time = types.SimpleNamespace(time=lambda: CLOCK[0],
                               sleep=_real_time.sleep,
                               monotonic=_real_time.monotonic)
NOW = CLOCK[0]
CYCLES = 8

repairs = []
announced = []
_real_piped = m.piped_panes
_real_tmux = m.C.tmux
m.start_pipe = lambda wid: (repairs.append(wid), True)[1]
_real_append = m.C.append_event


def _catch(ev):
    if ev.get("state") == "pipe-restored":
        announced.append(ev)
        return True
    return _real_append(ev)


m.C.append_event = _catch


def log_for(wid, age):
    p = m.pane_log(wid)
    with open(p, "w") as f:
        f.write("x")
    os.utime(p, (NOW - age, NOW - age))
    return p


def run(wid, activity_age, log_age, cycles=CYCLES, start=NOW,
        still_talking=False):
    """`cycles` surveys of one pane.

    `activity_age` is how long before the FIRST cycle the pane last produced.
    By default that timestamp stays put as the clock advances, which is what a
    pane that spoke once and went quiet looks like — most of the fleet, most of
    the time. `still_talking` holds it fresh on every cycle instead: a pane
    producing continuously into a pipe that never recovers."""
    del repairs[:]
    CLOCK[0] = start
    log_for(wid, log_age)
    tails = m.Tails(m.Fleet())
    for i in range(cycles):
        # Real cycles are SURVEY_EVERY apart and the grace is PIPE_STALE_AFTER,
        # so stepping past the grace each time is what makes "every cycle"
        # meaningful rather than "once, then rate-limited".
        CLOCK[0] = start + i * (m.PIPE_STALE_AFTER + 30.0)
        now = CLOCK[0]
        act = (now if still_talking else start) - activity_age
        m.piped_panes = lambda: ({wid}, {wid: act})
        tails.ensure_pipes({wid})
    return list(repairs)


# --- 1. THE IDLE CASE, exactly as it appeared on the fleet ------------------
# audio-studio: last produced 25h ago, log 29h cold. Both ancient; the gap is
# 3.8h. This is the input that fired on every cycle.
got = run("@6", activity_age=91_800.0, log_age=105_400.0)
print("IDLE (audio-studio's real clocks, %d cycles): %d repairs" % (CYCLES, len(got)))
assert got == [], (
    "an idle pane was repaired %d times — this is the cry-wolf loop, and every "
    "one of those is a false alarm on the conductor's signal channel" % len(got))

# ...and an idle pane whose log is merely old, with no gap at all.
got = run("@7", activity_age=40_000.0, log_age=40_000.0)
print("IDLE (quiet, log and activity together): %d repairs" % len(got))
assert got == [], got

# --- 2. THE LIVE WEDGE ------------------------------------------------------
# The pane produced seconds ago and the log did not receive it. This is the
# only shape that means the pipe is broken.
del announced[:]
got = run("@8", activity_age=1.0, log_age=100_000.0)
print("WEDGED (spoke once, cold log, %d cycles): %d repair(s), %d announced"
      % (CYCLES, len(got), len(announced)))
assert len(got) == 1, (
    "a wedged pipe must be repaired exactly once while the pane stays quiet "
    "afterwards, got %d" % len(got))

# ...and one that KEEPS producing into a pipe that never recovers. Retrying is
# still right — it is cheap and it might work — but announcing it every cycle
# is the cry-wolf failure, so the bus hears about it once per streak.
del announced[:]
got = run("@10", activity_age=1.0, log_age=100_000.0, still_talking=True)
print("WEDGED, still talking: %d repairs, %d announced"
      % (len(got), len(announced)))
assert len(got) > 1, "a pane that keeps producing should keep being retried"
assert len(announced) == 1, (
    "an unrecovering pipe announced itself %d times; seven of these per cycle "
    "is how a real failure becomes invisible" % len(announced))

# --- 2b. SURVEYS INSIDE ONE GRACE WINDOW ------------------------------------
# The idle gate only closes once the last output is older than the grace, so
# between a repair and that moment there are several surveys where the pane
# still counts as recently productive. Without the retry rule those all repair
# again. Mutation testing found this: removing the rule left the probe green
# because every case here stepped a full grace period per cycle and never
# looked inside one.
del repairs[:]
del announced[:]
CLOCK[0] = NOW
log_for("@11", 100_000.0)
tails = m.Tails(m.Fleet())
spoke_at = NOW - 1
for i in range(6):                        # six surveys, 10s apart, one burst
    CLOCK[0] = NOW + i * 10.0
    m.piped_panes = lambda: ({"@11"}, {"@11": spoke_at})
    tails.ensure_pipes({"@11"})
print("ONE BURST, six surveys inside the grace: %d repairs" % len(repairs))
assert len(repairs) == 1, (
    "repaired %d times for a single burst of output — every survey inside the "
    "grace re-attached, which is the busy loop at a finer grain" % len(repairs))

# --- 3. A HEALTHY PIPE ------------------------------------------------------
got = run("@9", activity_age=1.0, log_age=1.0)
print("HEALTHY (both fresh): %d repairs" % len(got))
assert got == [], got

# --- 4. A PANE SHARING ITS WINDOW ------------------------------------------
# tmux 3.6a has no per-pane activity clock, so #{window_activity} is the newest
# of every pane in the window. perch borrows agent panes into one window, and a
# busy neighbour made a quiet pane read as broken: %39 (devlog, borrowed into
# @3) on 2026-08-25.
#
# THIS EXERCISES piped_panes() ITSELF. The first version stubbed it out and
# then asserted about the stub, so the mutation that removes the window-of-one
# rule left it green — a check testing my own fixture rather than the code.
m.piped_panes = _real_piped
_t = str(int(NOW))
_listing = [                          # three panes in one window, one clock...
    " ".join(["@3", "%0", "1", _t]),
    " ".join(["@3", "%39", "1", _t]),
    " ".join(["@3", "%7", "0", _t]),
    " ".join(["@20", "%90", "1", _t]),   # ...and an ordinary window of one
]
m.C.tmux = lambda args: (0, "\n".join(_listing)) \
    if args[:1] == ["list-panes"] else (1, "")
_live, _act = m.piped_panes()
print("SHARED WINDOW: clock offered for %s"
      % (sorted(k for k in _act) or "nothing"))
assert "%39" not in _act and "@3" not in _act, (
    "offered a window-wide clock for a shared window: %r" % (sorted(_act),))
assert "%90" in _act and "@20" in _act, (
    "an ordinary window of one lost its clock: %r" % (sorted(_act),))

del repairs[:]
log_for("%39", 100_000.0)
tails = m.Tails(m.Fleet())
for i in range(CYCLES):
    CLOCK[0] = NOW + i * (m.PIPE_STALE_AFTER + 30.0)
    tails.ensure_pipes({"%39"})
print("SHARED WINDOW (no usable clock): %d repairs" % len(repairs))
assert repairs == [], (
    "claimed a verdict from a clock that speaks for the whole window: %r"
    % (repairs,))

m.time = _real_time
m.C.tmux = _real_tmux
shutil.rmtree(STATE, ignore_errors=True)
print()
print("PIPE-THRASH PROBE: pass")
