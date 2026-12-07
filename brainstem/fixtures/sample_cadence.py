#!/usr/bin/env python3
"""Measure how often a pane ACTUALLY repaints, by watching it repaint.

    python3 fixtures/sample_cadence.py %15 120 [interval]

Written by the OSS-release session on 2026-08-24 and kept here;
the disposable session that produced it is gone.

WHY IT EXISTS. `stalled` rests on a measured claim: a live turn repaints about
once a second, because the spinner is a local render loop, so ten seconds of
true silence means the render loop itself stopped. That number was measured
against CLAUDE CODE. Every threshold derived from it is therefore a claim about
one harness, and the Codex adapter inherited all of them without anybody
sampling a Codex pane — which is the same "written down twice and proves
nothing" failure fixtures/capture.py exists to prevent, one layer up: a
threshold tuned against a classifier's own assumptions is not evidence either.

READ ONLY, like its neighbour: one `tmux capture-pane -p` every INTERVAL, a
hash per frame, and nothing written anywhere. It never sends a key and never
touches the state home. Safe to point at a pane mid-turn, including a pane you
are sitting in.

WHAT IT MEASURES AND WHAT IT DOES NOT. It measures what the TERMINAL renders,
not what the agent says about itself — the two disagree exactly when it
matters. MAX gap is the number the thresholds care about; the median is
reassuring and nearly useless, because `stalled` fires on the tail. It cannot
tell a slow repaint from a stopped one in less time than it samples, so a run
shorter than the threshold under test proves nothing about that threshold.

IT ALSO SATURATES, and reading past that is the easy mistake. First run,
2026-08-24, a Claude pane mid-turn: 16 frames, 16 repaints, every gap between
0.50s and 0.53s. That is not a measurement of the repaint rate — it is INTERVAL
with noise on it, because the pane changed faster than the sampler looked. A
median that sits on INTERVAL means "faster than I can see", not "this fast";
drop INTERVAL until the gaps rise off the floor. The same run against an idle
pane recorded no repaint at all in 8s, which is the number that has content.

The distinct working-marker lines are printed because a harness whose spinner
grammar is unknown is the other half of the problem: `_CODEX_WORKING` was
written from one captured pane, and this is how the next one gets read.
"""
import hashlib
import io
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, "bin"))
import _stem as C  # noqa: E402

SELFTEST = "--selftest" in sys.argv[1:]
TARGET = sys.argv[1] if not SELFTEST else None
SECONDS = float(sys.argv[2]) if len(sys.argv) > 2 else 120.0
# INTERVAL is an argument because the first run of this SATURATED at the
# default: every sample differed, so the measured gap was the sampling period
# with noise on it rather than the repaint rate. Answering "how fast does a live
# turn actually repaint" needs a period below the thing being measured, and the
# only way to know you are below it is to be able to change it.
INTERVAL = float(sys.argv[3]) if len(sys.argv) > 3 else 0.5


def cap(t):
    p = subprocess.run(["tmux", "capture-pane", "-p", "-t", t],
                       capture_output=True, text=True)
    return p.stdout


# WORKING GAPS ARE THE ONLY ONES THAT MEAN ANYTHING, and the first version of
# this did not separate them. The claim under test is "a LIVE TURN repaints
# about once a second" — the basis for STALL_QUIET — and a pane between turns
# is not a live turn. Sampling my own pane for five minutes would have spanned
# long idle stretches and reported a MAX of minutes, which says nothing about a
# render loop and everything about nobody typing. That number would then have
# looked like evidence against a threshold it has no bearing on.
#
# So gaps are bucketed by whether the frame that OPENED them looked like a
# running turn, and both are reported. An idle gap is still worth printing: it
# is the control, and seeing minutes there beside milliseconds here is what
# tells you the working figure is measuring what it claims.
# WHICH FRAMES COUNT AS WORKING IS THE CLASSIFIER'S QUESTION, NOT THIS FILE'S.
# This used to answer it with two substrings scanned over the WHOLE pane:
# "Working" or "esc to interrupt". Measured against every pane fixture in this
# repo on 2026-08-25, that disagrees with classify() on a real frame:
#
#   unknown-bg-agents-typed-draft.txt   classify=working   substrings=absent   (as of
#   2026-08; relabelled 2026-10-21 — the background-agent wait line is no
#   longer working evidence, see _stem._BG_WAIT)
#
# because that footer is `✻ Waiting for 2 background agents to finish` — a
# spinner line with neither word in it. A run over such a turn would report
# `gaps WHILE WORKING: none observed` and file every real repaint gap in the
# idle bucket, which is the control. Both halves of the output wrong, in the
# direction that matters, while looking like a clean measurement.
#
# That is the same defect as the one this tool was written to catch, turned on
# itself: a threshold measured with the classifier's assumptions baked in is
# not independent evidence — but a sampler that DISAGREES with the classifier
# is not measuring the thing the threshold is about either. STALL_QUIET is
# consumed by classify(); so the frames counted here are the frames classify()
# calls working, by construction, under the pane's own harness grammar.
def looks_working(txt, harness="claude"):
    rows = txt.splitlines()[-C.CAPTURE_FOOTER:]
    f = C.classify(rows, harness)
    return f.why or "working" if f.state == "working" else None


def fold_gaps(samples, end=None):
    """Bucket inter-change gaps by whether the frame that OPENED them worked.

    ``samples`` is [(t, frame_text, working_bool)] in order, ``end`` the
    moment sampling stopped. Returns (work_gaps, idle_gaps). Pure, so the
    property can be tested without a pane: the gap belongs to the state at its
    START, not its end — a turn that finishes mid-gap does not retroactively
    make that gap idle, and an idle stretch that a keystroke ends does not
    become a working one.

    THE LIVE LOOP CALLS THIS. It is not a second implementation written to be
    testable beside the one that runs; that arrangement tests the copy.

    The gap still open when sampling stopped is counted on purpose: a pane that
    went quiet and stayed quiet has its silence in the numbers, not off the
    end."""
    work, idle = [], []
    last_hash = last_working = None
    last_change = samples[0][0] if samples else 0.0
    for t, txt, working in samples:
        h = hashlib.sha1(txt.encode("utf-8", "replace")).hexdigest()
        if h != last_hash:
            if last_hash is not None:
                (work if last_working else idle).append(t - last_change)
            last_hash, last_change, last_working = h, t, working
    if end is not None and samples:
        (work if last_working else idle).append(end - last_change)
    return work, idle


def _selftest():
    """Two properties, neither needing tmux.

    One: the working test agrees with classify() on every pane fixture in the
    repo, under that fixture's own harness. This is the check that failed
    before 2026-08-25 and the reason this file no longer carries its own
    grammar.

    Two: a gap belongs to the state at its START."""
    here = os.path.dirname(os.path.abspath(__file__))
    panes = os.path.join(here, "panes")
    n = 0
    for name in sorted(os.listdir(panes)):
        if not name.endswith(".txt"):
            continue
        txt = io.open(os.path.join(panes, name), encoding="utf-8").read()
        harness = "codex" if name.startswith("codex") else "claude"
        state = C.classify(txt.splitlines()[-C.CAPTURE_FOOTER:], harness).state
        got = looks_working(txt, harness) is not None
        assert got == (state == "working"), \
            "%s: sampler says working=%s, classify says %s" % (name, got, state)
        n += 1
    assert n >= 8, "expected the pane fixture family, saw %d" % n

    # A gap opened by a working frame stays a working gap even though the turn
    # ends inside it, and vice versa. Frame text differs each step so every
    # sample is a change.
    work, idle = fold_gaps([(0.0, "a", True), (1.0, "b", True),
                            (9.0, "c", False), (10.0, "d", False),
                            (40.0, "e", True)])
    assert work == [1.0, 8.0], work      # the 8s gap opened while working
    assert idle == [1.0, 30.0], idle     # the 30s gap opened while idle

    # ...and the gap still open at the end is counted, in the bucket of the
    # frame that opened it. A pane that goes quiet and stays quiet is exactly
    # the case `stalled` is about, so losing that gap off the end would drop
    # the only sample that could contradict the threshold.
    work, idle = fold_gaps([(0.0, "a", True), (1.0, "b", True)], end=31.0)
    assert work == [1.0, 30.0], work
    assert idle == [], idle
    print("sample_cadence: selftest ok (%d pane fixtures, gaps bucket by start)"
          % n)
    return 0


if SELFTEST:
    sys.exit(_selftest())

if TARGET is None:
    sys.exit(__doc__.strip().splitlines()[2].strip())

HARNESS = C.target_harness(TARGET)
start = time.time()
samples = []
working_seen = []

while time.time() - start < SECONDS:
    txt = cap(TARGET)
    marker = looks_working(txt, HARNESS)
    samples.append((time.time(), txt, marker is not None))
    if marker and marker not in working_seen:
        working_seen.append(marker)
    time.sleep(INTERVAL)

frames = len(samples)
work_gaps, idle_gaps = fold_gaps(samples, end=time.time())

def summarise(label, g):
    g = sorted(g)
    if not g:
        print("%-22s none observed" % label)
        return
    m = len(g)
    print("%-22s n=%-4d min %.2fs  median %.2fs  p90 %.2fs  MAX %.2fs"
          % (label, m, g[0], g[m // 2], g[min(m - 1, int(m * 0.9))], g[-1]))


print("frames sampled      : %d over %.0fs at %.2fs intervals (harness %s)"
      % (frames, SECONDS, INTERVAL, HARNESS))
summarise("gaps WHILE WORKING :", work_gaps)
summarise("gaps while idle    :", idle_gaps)
print("distinct working-marker lines seen:")
for w in working_seen[:12]:
    print("   %s" % w[:150])
