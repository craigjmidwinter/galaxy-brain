#!/usr/bin/env python3
"""The wedge backstop: prove it stays silent before proving it can speak.

A session at 97-100% context that wedges cannot write its own handoff, so only
an outside observer is left to notice — and on 2026-08-27 three sessions hit
that state and every one was found by a human. The signal exists and nothing
consumed it: the token nudge is a DISPLAY, which by this repo's own enforcement
taxonomy is weaker than the weakest category it tracks.

THE TRAP THIS PROBE EXISTS FOR. The obvious trigger is "the note vanished", and
it is wrong: a note vanishes because the classifier could not read the pane, and
a pane reads unknown for a wedge, a mid-repaint, a capture during a redraw, or a
TUI clearing the screen. Measured three minutes apart on the live fleet, getvect
(wedged) and minds-eye (working) both showed pane=unknown with no note — and
minds-eye came back. Duration is the discriminator, not the disappearance.

Ordered quiet-first, per docs/PROBES.md rule 5. A monitor with false positives
has negative value, not neutral value, and this one is aimed at a channel a
human already has to read.

Hermetic: no tmux, no fleet, no bus.
"""
import os
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE = tempfile.mkdtemp(prefix="wedge-probe-")
os.environ["CC_COCKPIT_STATE"] = STATE
sys.path.insert(0, os.path.join(ROOT, "bin"))

import importlib.machinery
import importlib.util

loader = importlib.machinery.SourceFileLoader(
    "stemd_probe", os.path.join(ROOT, "bin", "stemd"))
spec = importlib.util.spec_from_loader("stemd_probe", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)

CLOCK = [1_000_000.0]
_real = m.time
m.time = types.SimpleNamespace(time=lambda: CLOCK[0], sleep=_real.sleep,
                               monotonic=_real.monotonic)


def row(session, note, pane, state="working"):
    """`state` is the HOOK-DERIVED turn state stem-status prints, and it is a
    separate signal from `pane`, which is the classifier's read.

    They disagree constantly and the disagreement is the whole problem: a
    session that finished its turn cleanly shows state=done with pane=unknown
    whenever the classifier cannot parse its footer. Four false wedges came from
    reading only the second."""
    return {"session": session, "note": note, "pane": pane, "state": state,
            "activity": 0, "why": "", "wid": "@1", "harness": "claude"}


def run(fleet, rows, at):
    CLOCK[0] = at
    return fleet.note_watch(rows, now=at)


NUDGE = "/clear to save 950.4k tokens"

# --- 1. A HEALTHY SESSION, watched for an hour: silent ----------------------
f = m.Fleet()
fired = []
for i in range(20):
    fired += run(f, [row("alpha", NUDGE, "prompt-idle")], 1_000_000 + i * 180)
print("HEALTHY (nudge present, 20 passes over an hour): %d events" % len(fired))
assert fired == [], fired

# --- 2. A SESSION WITH NO NUDGE AT ALL: silent ------------------------------
#     Most sessions never show one. If their absence fired, the alarm would be
#     about the whole fleet on the day it shipped.
f = m.Fleet()
fired = []
for i in range(20):
    fired += run(f, [row("beta", "", "prompt-idle")], 1_000_000 + i * 180)
print("NO NUDGE EVER (readable throughout): %d events" % len(fired))
assert fired == [], fired

# --- 2b. AN IDLE SESSION THAT GOES DARK: silent -----------------------------
#     THE FALSE POSITIVE THIS DETECTOR ACTUALLY SHIPPED, hours after it went
#     live: "oss-steward wedge-suspected, unreadable for 5m01s". Daisy was not
#     wedged — she had finished a turn cleanly and was sitting at a prompt,
#     which is the correct state for a session with nothing to do. Her pane read
#     `unknown` only because it held an unsent draft, and `prompt-idle` requires
#     a BARE composer.
#
#     A quiet session and a stuck one produce identical silence. The witness is
#     the unfinished turn, not the duration.
f = m.Fleet()
fired = run(f, [row("daisy", "", "prompt-idle", "idle")], 1_000_000)
for i in range(20):
    fired += run(f, [row("daisy", "", "unknown", "idle")], 1_000_100 + i * 180)
print("IDLE THEN DARK (finished its turn, then unreadable for an hour): "
      "%d events" % len(fired))
assert fired == [], ("fired on a session that had already finished its turn — "
                     "this is the oss-steward false positive: %r" % (fired,))

# --- 2c. A FINISHED TURN WITH AN UNREADABLE PANE: silent --------------------
#     THE FOUR FALSE POSITIVES THIS DETECTOR ACTUALLY PRODUCED, all in one day,
#     zero true ones. Measured on the live fleet 2026-08-27:
#
#       getvect             state=done  pane=unknown  act 21s
#       oscarsoutsider-com  state=idle  pane=unknown  act 780s
#       devlog              state=idle  pane=unknown
#       galaxy-brain        state=idle  pane=unknown
#
#     `done` and `idle` mean THE TURN ENDED. getvect was reported wedged while
#     the same stem-status output read `working 0s` — the detector contradicting
#     its own program in one breath, because it consulted the classifier's
#     `pane` and never the liveness `state` stem already computes and prints.
for finished in ("done", "idle"):
    f = m.Fleet()
    fired = run(f, [row("zeta", NUDGE, "working", "working")], 1_000_000)
    for i in range(20):
        fired += run(f, [row("zeta", "", "unknown", finished)],
                     1_000_100 + i * 180)
    print("FINISHED TURN, pane unreadable (state=%s, an hour): %d events"
          % (finished, len(fired)))
    assert fired == [], (
        "fired on a session whose turn had ENDED — state=%s says so and the "
        "detector must ask: %r" % (finished, fired))

# --- 3. THE TRANSIENT — the case that makes this hard -----------------------
#     Note vanishes, pane unreadable, and it comes back well inside the
#     threshold. This is minds-eye. A disappearance-triggered alarm fires here.
f = m.Fleet()
fired = run(f, [row("gamma", NUDGE, "working")], 1_000_000)
fired += run(f, [row("gamma", "", "unknown")], 1_000_030)
fired += run(f, [row("gamma", "", "unknown")], 1_000_090)
fired += run(f, [row("gamma", NUDGE, "working")], 1_000_150)
print("TRANSIENT (unreadable 120s, then back): %d events" % len(fired))
assert fired == [], ("fired on a transient — this is minds-eye, and it was "
                     "working the whole time: %r" % (fired,))

# --- 4. THE WEDGE — and only now -------------------------------------------
f = m.Fleet()
# WORKING, not prompt-idle: a wedge is an UNFINISHED TURN going dark. The
# first version of this probe started from an idle pane, which is why the
# detector shipped firing on idle sessions — the probe encoded the same wrong
# precondition the code did, so it could not catch it.
fired = run(f, [row("delta", NUDGE, "working")], 1_000_000)
fired += run(f, [row("delta", "", "unknown")], 1_000_030)
mid = run(f, [row("delta", "", "unknown")], 1_000_200)
assert mid == [], ("fired before the threshold: %r" % (mid,))
late = run(f, [row("delta", "", "unknown")], 1_000_400)
print("WEDGE (unreadable past the threshold): %d event(s)" % len(late))
assert len(late) == 1 and late[0][1] == "wedge-suspected", late

# ...AND IT CARRIES WHAT THE SESSION STANDS TO LOSE. That is the whole point of
# a backstop: "what is this session doing" and "what does it stand to lose" are
# different questions and only the second justifies waking someone.
assert "950.4k" in late[0][2], late[0][2]

# --- 5. ONCE PER EPISODE, not once per pass ---------------------------------
#     Seven false alarms per cycle is how a real failure becomes invisible.
more = []
for i in range(10):
    more += run(f, [row("delta", "", "unknown")], 1_000_500 + i * 180)
print("STILL WEDGED (10 further passes): %d events" % len(more))
assert more == [], ("re-alarmed on the same episode: %r" % (more,))

# --- 6. THE RETRACTION, matching stalled/recovered --------------------------
back = run(f, [row("delta", NUDGE, "working")], 1_002_400)
print("RECOVERED: %s" % (back[0][1] if back else "NOTHING"))
assert len(back) == 1 and back[0][1] == "wedge-cleared", back

# ...and a second episode on the same session alarms again. A session that
# wedged, recovered and wedged again is news the second time.
again = run(f, [row("delta", "", "unknown")], 1_002_500)
again += run(f, [row("delta", "", "unknown")], 1_003_000)
assert len(again) == 1 and again[0][1] == "wedge-suspected", again
print("SECOND EPISODE: alarms again")

# --- 7. PANE READABLE BUT NOTE GONE: silent ---------------------------------
#     The nudge disappears legitimately the moment a session is /cleared. If
#     that fired, the alarm would go off every time somebody did the very thing
#     it is trying to get them to do.
f = m.Fleet()
fired = run(f, [row("eps", NUDGE, "working")], 1_000_000)
for i in range(10):
    fired += run(f, [row("eps", "", "prompt-idle")], 1_000_100 + i * 180)
print("CLEARED (note gone, pane readable): %d events" % len(fired))
assert fired == [], ("fired on a session that simply cleared its context: %r"
                     % (fired,))

m.time = _real
shutil.rmtree(STATE, ignore_errors=True)
print()
print("WEDGE PROBE: pass")
