#!/usr/bin/env python3
"""Induce the SECOND pipe defect: a healthy writer and a stopped reader.

The first defect is the producer — tmux says a pipe exists, nothing is writing
the file (see induce_pipe_break.py). This is its mirror and it is a different
bug: the file grows normally and STEMD stops reading it. From outside the two
are indistinguishable — both make a working session climb towards `stalled` —
which is why getvect was reported as "no output for 103m16s" on 2026-08-25
while its log was 2.2 MB and being written in the same second it was measured.

Verified the same way as the first: induce it, do not reason about it. This
wedges the reader for one window by never calling drain() for it, keeps the log
growing, and checks that the daemon says the reader stopped rather than
accusing the session.

Runs entirely on a temp state home. No tmux, no fleet, no live pane.
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE = tempfile.mkdtemp(prefix="reader-probe-")
os.environ["CC_COCKPIT_STATE"] = STATE
sys.path.insert(0, os.path.join(ROOT, "bin"))

import importlib.machinery
import importlib.util

loader = importlib.machinery.SourceFileLoader(
    "stemd_probe", os.path.join(ROOT, "bin", "stemd"))
spec = importlib.util.spec_from_loader("stemd_probe", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)

WID = "@51"
LOG = m.pane_log(WID)
os.makedirs(os.path.dirname(LOG), exist_ok=True)


def write(n):
    """A healthy writer: bytes land and the mtime moves."""
    with open(LOG, "a") as f:
        f.write("x" * n)
        f.flush()
        os.fsync(f.fileno())


def row(fleet, now):
    return next(r for r in fleet.agents(now) if r["window"] == WID)


fleet = m.Fleet(quiet=10.0)
tails = m.Tails(fleet)
survey = [{"session": "getvect", "wid": WID, "state": "working",
           "activity": 0, "pane": "working", "note": "", "why": "",
           "harness": "claude"}]

write(100)
tails.drain({WID})                 # first sight: adopts EOF
fleet.put_survey(survey)
t0 = time.time()
print("HEALTHY   : quiet_for=%s  pane=%s"
      % (row(fleet, t0)["quiet_for"], row(fleet, t0)["pane"]))

# --- wedge the reader: the writer keeps going, drain() never runs again -----
write(5000)
later = t0 + 3600.0                       # an hour of this
# The writer is alive THROUGHOUT that hour, so its last write lands at `later`,
# not at the moment this probe happens to run. Stamping the mtime to "now" and
# then asking the question an hour in the future is a reader that is AHEAD of
# the log, which is the healthy case — the first version of this probe did
# exactly that and reported a lag of 0s while claiming to model a wedge.
os.utime(LOG, (later, later))
fleet.put_survey(survey)                  # the surveyor still classifies it

r = row(fleet, later)
print()
print("WEDGED    : log=%d bytes, mtime %.0fs ahead of the last byte stemd read"
      % (os.path.getsize(LOG), m.reader_lag(WID, fleet._bytes[WID])))
print("            pane  = %s" % r["pane"])
print("            note  = %s" % (r["note"] or "(none)"))

assert r["pane"] != "stalled", \
    "blamed the session for a reader that stopped — this is the 103m16s report"
assert "READER STUCK" in (r["note"] or ""), \
    "the note does not say which half failed: %r" % (r["note"],)
assert "not the session" in r["note"]

# --- and the control: a genuinely silent pane MUST still be called stalled --
QUIET = "@52"
qlog = m.pane_log(QUIET)
with open(qlog, "w") as f:
    f.write("y")
old = time.time() - 7200
os.utime(qlog, (old, old))
fleet.put_survey(survey + [{"session": "quietone", "wid": QUIET,
                            "state": "working", "activity": 0,
                            "pane": "working", "note": "", "why": "",
                            "harness": "claude"}])
tails.offsets[QUIET] = 1
fleet.saw_bytes(QUIET, old)
q = next(r for r in fleet.agents(later) if r["window"] == QUIET)
print()
print("CONTROL   : a pane whose log really has not moved")
print("            pane  = %s" % q["pane"])
print("            note  = %s" % (q["note"] or "(none)"))
assert q["pane"] == "stalled", \
    "a genuinely silent pane must still be reported stalled, or this fix has " \
    "just deleted the stall detector"
assert "turn never ended" in q["note"]

# --- the reader recovering must clear it -----------------------------------
tails.drain({WID})
r2 = row(fleet, later + 1)
print()
print("RECOVERED : after one drain pass, pane=%s" % r2["pane"])
assert "READER STUCK" not in (r2["note"] or ""), \
    "the note persisted after the reader caught up"

print()
print("INDUCED-READER-STALL PROBE: pass")

# The pipe RETRY rule used to be asserted here with hand-set clocks, and
# stopped working the moment pipe_is_stale grew an idle gate — this file
# does not own time.time(), so its timestamps were in another epoch. It
# lives in induce_pipe_thrash.py now, which does own the clock, and which
# asserts the quiet cases before the broken one.

shutil.rmtree(STATE, ignore_errors=True)
