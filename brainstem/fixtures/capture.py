#!/usr/bin/env python3
"""Capture real evidence out of the live machine into fixtures/.

READ ONLY, and that is the whole design: it runs `tmux capture-pane -p`, reads
`~/.cockpit/events.jsonl`, and reads Claude Code transcript JSONL. It never
sends a key, never writes to the state home, never touches the daemon's write
surface. Run it from anywhere; it writes only under fixtures/.

WHY IT EXISTS. The house rule (memory: verify-classifiers-against-real-panes) is
that a guessed fixture agrees with the classifier by construction — it is the
classifier's own assumptions, written down twice, and it proves nothing. A real
one is evidence. This script is how the evidence gets in, and how a reviewer
re-derives it: every fixture in MANIFEST.json names the command that produced
it, the window/session it came from, and when.

    python3 fixtures/capture.py --list          # what is live now
    python3 fixtures/capture.py --pane @31 dialog-trust-folder
    python3 fixtures/capture.py --events        # one real line per kind
    python3 fixtures/capture.py --transcript <session>

Nothing here is imported by cockpitd. The daemon reads the .txt/.jsonl files
and MANIFEST.json; this only produces them.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
PANES = os.path.join(HERE, "panes")
EVENTS = os.path.join(HERE, "events")
TRANSCRIPTS = os.path.join(HERE, "transcripts")
MANIFEST = os.path.join(HERE, "MANIFEST.json")


def sh(args):
    p = subprocess.run(args, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def load_manifest():
    try:
        with open(MANIFEST, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"fixtures": {}}


def save_manifest(doc):
    doc["fixtures"] = dict(sorted(doc["fixtures"].items()))
    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False, sort_keys=False)
        f.write("\n")


def _drop_trailing_blanks(rows):
    """The tail of a capture, minus the blank rows under the drawn UI.

    Mirrors _stem.capture(), deliberately: the two must agree or a fixture
    stops standing in for a live pane."""
    rows = list(rows)
    while rows and not rows[-1].strip():
        rows.pop()
    return rows


def pane_harness(win):
    """The harness stamped on the pane, or read off its running command.

    Falls back to `claude`, matching _stem.pane_harness: an unstamped pane is
    a Claude pane, because every pane predates the adapter."""
    rc, out, _ = sh(["tmux", "display-message", "-p", "-t", win,
                     "#{@stem_harness}|#{pane_current_command}"])
    if rc:
        return "claude"
    stamp, _, cmd = out.strip().partition("|")
    if stamp.strip():
        return stamp.strip()
    return "codex" if cmd.strip() == "codex" else "claude"


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def record(doc, name, path, entry):
    # PROVENANCE IS REQUIRED, because check_manifest.py rejects an entry
    # without one and this is the only thing that writes entries. The default
    # in the print below used to be "?", so a caller that forgot would file a
    # fixture the suite then refused — the writer permitting what the checker
    # forbids, which is the same two-halves-must-agree shape as the plan schema
    # and its parser. Caught 2026-08-25 while giving this file its first test.
    if not (entry.get("provenance") or "").strip():
        raise ValueError("refusing to file %s with no provenance: a capture "
                         "without the command that produced it is an "
                         "assertion, and check_manifest.py rejects it" % name)
    entry["sha256"] = sha(path)
    entry["bytes"] = os.path.getsize(path)
    entry["captured_at"] = entry.get("captured_at") or time.strftime("%Y-%m-%dT%H:%M:%S%z")
    doc["fixtures"][name] = entry
    save_manifest(doc)
    print("%s  <- %s  (%d bytes)" % (name, entry["provenance"], entry["bytes"]))


def cmd_list():
    rc, out, err = sh(["tmux", "list-windows", "-a", "-F",
                       "#{session_name} #{window_id} #{window_name} #{pane_current_command}"])
    if rc:
        return print(err.strip() or "tmux is not running", file=sys.stderr) or 2
    print(out.rstrip())
    return 0


# ESCAPES ARE EVIDENCE, and this could not file them until 2026-08-25. The one
# question a pane capture most often has to settle — is that line a human's
# draft or the harness's own dim placeholder — is answerable ONLY from the SGR,
# because the two are byte-identical once it is stripped. So every fixture
# taken here was mute on exactly the thing that matters, and a board item sat
# open for a day saying the deciding capture could not be taken. It could; the
# tool just could not write it down.
# THE GRAMMAR THAT READS A PANE IS PART OF THE CAPTURE. Without it a fixture
# defaults to Claude, and the rig's `pane_fixtures(..., "claude")` then hands a
# Codex pane to the Claude classifier, which reads it `never-started` — there is
# no Claude in it — and thirty-three scene assertions fail for a reason that has
# nothing to do with the scene. Measured 2026-08-25 by filing two Codex panes
# and watching the rig go red. The two Codex fixtures already here carry
# `harness` because somebody hand-edited the manifest; this makes the tool
# record what it observed instead.
def cmd_pane(win, name, lines, state, note, esc=False, harness=None):
    rc, out, err = sh(["tmux", "capture-pane", "-p"] + (["-e"] if esc else [])
                      + ["-t", win, "-S", "-%d" % lines])
    if rc:
        print(err.strip() or "capture failed", file=sys.stderr)
        return 2
    # TRAILING BLANKS ARE DROPPED, because _stem.capture() drops them and a
    # fixture that keeps them is not the thing the classifier is ever handed.
    # Measured: a Codex pane in a 50-row terminal draws its composer eleven
    # rows down and leaves twenty-six blank rows under it, so the classifier's
    # last-fifteen window was entirely empty and a healthy idle pane filed here
    # read `unknown` — while the same pane read `prompt-idle` live, through
    # capture(). A fixture that disagrees with the live path is not evidence
    # about the live path.
    out = "\n".join(_drop_trailing_blanks(out.split("\n"))) + "\n"
    rc2, sess, _ = sh(["tmux", "display-message", "-p", "-t", win, "#{session_name}"])
    os.makedirs(PANES, exist_ok=True)
    path = os.path.join(PANES, name + ".txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(out)
    doc = load_manifest()
    record(doc, "panes/" + name + ".txt", path, {
        "kind": "capture",
        "type": "pane",
        "session": sess.strip(),
        "window": win,
        "expect_state": state,
        "note": note,
        "escapes": bool(esc),
        "harness": harness or pane_harness(win),
        "provenance": "tmux capture-pane -p%s -t %s -S -%d on %s (window %s)"
                      % (" -e" if esc else "", win, lines, sess.strip(), win),
    })
    return 0


def cmd_events():
    """The MOST RECENT real bus line of each state kind, verbatim.

    Most recent, not first: the bus spans months and the early lines predate
    fields the daemon writes today (`mid` arrived with the queue reconciler).
    A schema fixture has to be the CURRENT shape or the assertions built on it
    are asserting history."""
    path_in = os.path.join(os.environ.get("CC_COCKPIT_STATE") or
                           os.path.expanduser("~/.cockpit"), "events.jsonl")
    picked = {}
    with open(path_in, encoding="utf-8", errors="replace") as f:
        for raw in f:
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            picked[ev.get("state") or "(blank)"] = raw.rstrip("\n")
    os.makedirs(EVENTS, exist_ok=True)
    out_path = os.path.join(EVENTS, "one-per-kind.jsonl")
    with open(out_path, "w", encoding="utf-8") as f:
        for k in sorted(picked):
            f.write(picked[k] + "\n")
    doc = load_manifest()
    record(doc, "events/one-per-kind.jsonl", out_path, {
        "kind": "capture",
        "type": "events",
        "session": "(fleet-wide)",
        "expect_state": "",
        "note": "the most recent real line of each distinct `state` value in "
                "the live bus, verbatim. %d kinds: %s"
                % (len(picked), ", ".join(sorted(picked))),
        "provenance": "last-of-kind scan over %s" % path_in,
    })
    return 0


def cmd_transcript(session, lines):
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bin"))
    import _cockpit as C                                   # noqa: E402
    path, how = C.transcript_path(session)
    if not path:
        print("no transcript for %s" % session, file=sys.stderr)
        return 2
    raw, _ = C._tail_lines(path, lines)
    os.makedirs(TRANSCRIPTS, exist_ok=True)
    out_path = os.path.join(TRANSCRIPTS, "%s-tail.jsonl" % session)
    with open(out_path, "wb") as f:
        for line in raw:
            f.write(line + b"\n")
    doc = load_manifest()
    kinds = {}
    for line in raw:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        kinds[d.get("type")] = kinds.get(d.get("type"), 0) + 1
    record(doc, "transcripts/%s-tail.jsonl" % session, out_path, {
        "kind": "capture",
        "type": "transcript",
        "session": session,
        "expect_state": "",
        "note": "last %d records; types %s; resolved by %s"
                % (len(raw), json.dumps(kinds, sort_keys=True), how),
        "provenance": "_cockpit._tail_lines(%s, %d)" % (path, lines),
    })
    return 0


def cmd_jsonl(path_in, name, head, note):
    """Head of any on-disk JSONL, verbatim — used for the subagent traces that
    live OUTSIDE the main transcript in the current format."""
    kept = []
    with open(path_in, "rb") as f:
        for raw in f:
            if not raw.strip():
                continue
            kept.append(raw.rstrip(b"\n"))
            if len(kept) >= head:
                break
    os.makedirs(TRANSCRIPTS, exist_ok=True)
    out_path = os.path.join(TRANSCRIPTS, name)
    with open(out_path, "wb") as f:
        for line in kept:
            f.write(line + b"\n")
    doc = load_manifest()
    record(doc, "transcripts/" + name, out_path, {
        "kind": "capture",
        "type": "jsonl",
        "session": "",
        "expect_state": "",
        "note": note or ("first %d records" % len(kept)),
        "provenance": "head -n %d %s" % (head, path_in),
    })
    return 0


def cmd_dead(base, name, marker):
    """The ONE composed fixture, and it says so.

    No session on this machine was dead during WS0's capture window, and a dead
    session cannot be induced without killing a real turn — which this script is
    not allowed to do. So this one is spliced from two real sources and labelled
    `composed`, never `capture`:

      1. the frame: a real live capture (`base`), verbatim, including the
         past-tense spinner line Claude Code prints after EVERY turn;
      2. the fatal line: the verbatim `msg` of a real `dead` event on the bus,
         which is the classifier's own `_clean()` of the line it read off a real
         pane at the time.

    Splicing 2 in immediately above the spinner line reproduces the exact shape
    of the 2026-08-15 pane quoted in _cockpit.py's _TURN_MARK comment: fatal,
    then "✻ Crunched for 2m 59s", then a bare composer. That ordering is the
    regression this fixture exists for — reading the past-tense spinner as proof
    of life put the pane back to `prompt-idle` and hid a 2h40m death.

    Replace it the moment a real dead pane can be captured. See docs/history/RIG.md.
    """
    with open(os.path.join(PANES, base), encoding="utf-8") as f:
        lines = f.read().split("\n")
    at = next((i for i, l in enumerate(lines) if l.startswith(marker)), None)
    if at is None:
        print("no line starting %r in %s" % (marker, base), file=sys.stderr)
        return 2
    ev_path = os.path.join(EVENTS, "one-per-kind.jsonl")
    fatal = ""
    with open(ev_path, encoding="utf-8") as f:
        for raw in f:
            ev = json.loads(raw)
            if ev.get("state") == "dead":
                fatal, fatal_ev = ev["msg"], ev
                break
    if not fatal:
        print("no real `dead` event in %s" % ev_path, file=sys.stderr)
        return 2
    out = lines[:at] + [fatal, ""] + lines[at:]
    path = os.path.join(PANES, name + ".txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    doc = load_manifest()
    record(doc, "panes/" + name + ".txt", path, {
        "kind": "composed",
        "type": "pane",
        "session": "%s (frame) + %s (fatal line)"
                   % (doc["fixtures"]["panes/" + base]["session"],
                      fatal_ev.get("session")),
        "window": doc["fixtures"]["panes/" + base]["window"],
        "expect_state": "dead",
        "note": "COMPOSED, not captured — no pane on this machine was dead "
                "during the capture window and inducing one means killing a "
                "real turn. Frame is panes/%s verbatim; the fatal line is the "
                "verbatim msg of the real `dead` bus event at ts=%s (%s). It is "
                "spliced ABOVE the past-tense spinner line so the fixture "
                "reproduces the 2026-08-15 ordering that broke the classifier."
                % (base, fatal_ev.get("ts"), fatal_ev.get("session")),
        "provenance": "compose(panes/%s, dead-event ts=%s from "
                      "fixtures/events/one-per-kind.jsonl)"
                      % (base, fatal_ev.get("ts")),
    })
    return 0


def _selftest():
    """The writer and the checker of the evidence base must agree.

    capture.py files fixtures and check_manifest.py verifies them, and until
    2026-08-25 neither knew about the other: `record` would happily write an
    entry with no provenance, which the checker rejects. This runs the round
    trip on a temp tree — file a fixture, then verify it — so the two halves
    cannot drift apart.

    No tmux and no live bus: `record` is the seam both sides meet at, so that
    is what is exercised."""
    import shutil
    import subprocess
    import tempfile
    global PANES, MANIFEST
    real_panes, real_manifest = PANES, MANIFEST
    tmp = tempfile.mkdtemp(prefix="capture-selftest-")
    try:
        PANES = os.path.join(tmp, "panes")
        MANIFEST = os.path.join(tmp, "MANIFEST.json")
        os.makedirs(PANES)
        target = os.path.join(PANES, "probe.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("❯ \n  ⏵⏵ auto mode on (shift+tab to cycle)\n")

        doc = {"fixtures": {}}
        record(doc, "panes/probe.txt", target,
               {"kind": "capture", "type": "pane", "session": "probe",
                "expect_state": "prompt-idle",
                "provenance": "tmux capture-pane -p -t @1 (selftest)"})
        e = doc["fixtures"]["panes/probe.txt"]
        assert e["bytes"] == os.path.getsize(target), e
        assert len(e["sha256"]) == 64, e
        assert e["captured_at"], e

        # ...and the checker accepts what the writer produced. Run as a
        # subprocess against the temp tree, because that is the real contract:
        # not "these functions agree" but "the file one writes, the other
        # passes".
        checker = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "check_manifest.py")
        if os.path.exists(checker):
            src = open(checker, encoding="utf-8").read()
            shim = os.path.join(tmp, "check_here.py")
            with open(shim, "w", encoding="utf-8") as f:
                f.write(src.replace(
                    'HERE = os.path.dirname(os.path.abspath(__file__))',
                    'HERE = %r' % tmp))
            # --min-zero: this temp tree holds one fixture on purpose, and
            # the real run's floor is about the repo, not about this test.
            r = subprocess.run([sys.executable, shim, "-q", "--min-zero"],
                               capture_output=True, text=True)
            assert r.returncode == 0, \
                "check_manifest rejected what capture wrote: %s%s" % (r.stdout,
                                                                      r.stderr)

        # A capture with no provenance is refused rather than filed.
        try:
            record(doc, "panes/anon.txt", target, {"kind": "capture"})
            raise AssertionError("filed a fixture with no provenance")
        except ValueError as exc:
            assert "provenance" in str(exc), exc
    finally:
        PANES, MANIFEST = real_panes, real_manifest
        shutil.rmtree(tmp, ignore_errors=True)
    print("capture: selftest ok")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="live tmux windows")
    ap.add_argument("--pane", nargs=2, metavar=("WINDOW", "NAME"))
    ap.add_argument("--lines", type=int, default=60)
    ap.add_argument("--state", default="", help="the state this capture is expected to classify as")
    ap.add_argument("--note", default="")
    ap.add_argument("--harness", default=None,
                    help="which grammar reads this pane; detected from the "
                         "pane's own stamp or command when omitted")
    ap.add_argument("--esc", action="store_true",
                    help="keep the SGR escapes (capture-pane -e) — required for "
                         "any fixture about a composer, dim or otherwise")
    ap.add_argument("--events", action="store_true")
    ap.add_argument("--transcript", metavar="SESSION")
    ap.add_argument("--jsonl", nargs=2, metavar=("PATH", "NAME"))
    ap.add_argument("--head", type=int, default=12)
    ap.add_argument("--compose-dead", nargs=2, metavar=("BASE_FIXTURE", "NAME"),
                    help="splice a real fatal line into a real idle frame")
    ap.add_argument("--marker", default="✻ ",
                    help="the line in BASE_FIXTURE to splice above")
    ap.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if a.jsonl:
        return cmd_jsonl(a.jsonl[0], a.jsonl[1], a.head, a.note)
    if a.compose_dead:
        return cmd_dead(a.compose_dead[0], a.compose_dead[1], a.marker)
    if a.list:
        return cmd_list()
    if a.pane:
        return cmd_pane(a.pane[0], a.pane[1], a.lines, a.state, a.note, a.esc,
                        a.harness)
    if a.events:
        return cmd_events()
    if a.transcript:
        return cmd_transcript(a.transcript, a.lines)
    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
