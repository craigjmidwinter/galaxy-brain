#!/usr/bin/env python3
"""Wedge a session on purpose, on a real tmux server, and watch what the
detector says about it.

WHY THIS EXISTS. Every stall verdict this project has shipped was tuned against
a HEALTHY fleet: somebody watched working sessions, saw a number they did not
like, and moved a threshold. Six false positives on 2026-08-27 came out of that
loop, then two more the same afternoon. There was no wedged session anywhere to
check the change against, so "it stopped firing" and "it stopped working" were
the same observation — which is docs/PROBES.md §3 with a specific bill attached.

So this induces the defect. A pane paints a live Claude Code footer and then
stops painting for good, with the frame still on screen — and the same code path
the daemon runs (`Tails.drain` over a real `pipe-pane` log, then `Fleet.agents`)
is asked what it thinks. Two controls run beside it, and they are the whole
point:

  healthy   paints twice a second, forever.  MUST NEVER be reported.
  pausing   paints, goes quiet past the threshold, then RESUMES.  This is the
            false positive — 117 of the 205 stalls on the live bus retracted
            themselves this way, the longest after 47m32s — so it is asserted
            as a case that must not escalate, not merely as one nobody checked.
  wedged    paints, then hangs forever.  MUST be reported.
            (SIGSTOP cannot be used — tmux resumes a stopped pane
            process. Measured; see the comment above WEDGED.)
  parked    a FINISHED frame, then silence — sharing a window with a second
            agent, which is how perch composes them.  MUST NOT be reported
            `working` off the neighbour's hook hint.

THE LAST ONE IS THE SAME DISEASE INVERTED and it is why an induced idle belongs
here rather than in a probe of its own: the three above ask whether a silent
session is wedged, and every one of them passes for a detector that simply calls
everything `working`. galaxy-brain was reported working for over an hour at a
finished handoff on 2026-08-27. A signal that can be wrong in BOTH directions is
not noisy, it is uncorrelated — and no threshold repairs an uncorrelated signal.

Nothing here touches the live fleet. It runs its own tmux server on a private
socket (`tmux -L …`) and its own state home, so a synthetic session can never
reach the operator's bus or be swept as a real one.

  python3 fixtures/induce_wedge_pane.py            # ~25s
  python3 fixtures/induce_wedge_pane.py --selftest # same thing; the suite's name

Exits 0 when every assertion holds, 1 on the first that does not, and 0 with a
printed skip when tmux is not installed.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# One server name per run: with a fixed name, two suites run at once by one user share a server, take
# each other's session names and kill each other's panes.
SOCKET = "stem-wedge-probe-%d" % os.getpid()

# A frame that classify() must read as `working`. `esc to interrupt` is the
# claude grammar's own marker — see _stem._ESC_INTERRUPT — so this is the real
# signal and not a shape invented to satisfy the classifier.
FRAME = "\\033[H\\033[2J\\u273b Thinking\\u2026 (%ds \\u00b7 esc to interrupt)\\n"

# EACH PAINTER RECORDS ITS OWN PID, and that is not bookkeeping — it is the
# whole reason this probe can assert anything about the process. `#{pane_pid}`
# is the SHELL tmux started, not the program running in it: it reads state `S`
# and Δcpu 0.0 for a pane whose agent is demonstrably working. Anything that
# tries to tell a wedge from a healthy session by looking at `#{pane_pid}` is
# measuring the wrong process, and the first draft of this probe's own
# precondition check did exactly that and failed honestly.
PAINT = (
    "import sys,time,os\n"
    "open(os.environ['PROBE_PIDFILE'],'w').write(str(os.getpid()))\n"
    "def paint(i):\n"
    "    sys.stdout.write('%s' %% i); sys.stdout.flush()\n" % FRAME)

HEALTHY = PAINT + (
    "i=0\n"
    "while True:\n"
    "    paint(i); i+=1; time.sleep(0.4)\n")

# THE WEDGE: THE PAINTER STOPS PAINTING AND NEVER COMES BACK, with the pane
# still open and the last frame still on it. That is what a real one looks like
# — a session sat from 13:50 to 16:30 on 2026-08-15 showing a frame nothing was
# producing any more.
#
# SIGSTOP IS NOT AVAILABLE FOR THIS AND THAT IS MEASURED, not assumed. tmux
# will not leave a pane's process stopped: a painter that stops itself prints
# "RESUMED" on the next line, and one stopped from outside goes on painting
# through four seconds of `kill -STOP`. `ps -o state=` is no help either — it
# reports `Ss+` for a pane process while reporting `T` correctly for a plain
# forked child, which is the `#{pane_pid}` disease again: a signal that reads
# healthy for something that is not. Neither is used as a precondition here.
#
# So the wedge is a hang. The process is alive, scheduled, and will never write
# another byte — and from the byte stream that is indistinguishable from
# `pausing` except by DURATION. Saying so plainly is the finding, not a
# shortcoming of the probe.
WEDGED = PAINT + (
    # Long enough that the WATCHER sees it painting, not just long
    # enough that it painted: `pipe-pane` attaches a couple of seconds
    # in and `Tails.drain` adopts EOF on first sight, so frames laid
    # down before that are invisible to the thing under test. A probe
    # whose "before" is entirely off-camera is asserting nothing.
    "for i in range(20): paint(i); time.sleep(0.3)\n"
    "while True: time.sleep(3600)\n")


# A FINISHED TURN, not a working one: no `esc to interrupt`, a bare composer,
# and Claude Code's own closing line. classify() must read this `prompt-idle`,
# and the probe asserts that before it asserts anything built on it.
IDLE_FRAME = ("\\033[H\\033[2J\u273b Cogitated for 1m 17s \u00b7 done 5:01 PM\\n"
              + "\u2500" * 40 + "\\n\u276f \\n" + "\u2500" * 40
              + "\\n  \u23f5\u23f5 auto mode on (shift+tab to cycle)\\n")

# NODE, not python: this pane has to READ as an agent to `agent_command()`,
# which is what puts it and its neighbour in the same window as two possible
# authors of one `@cc_state`. See Probe.spawn.
PARKED = (
    "require('fs').writeFileSync(process.env.PROBE_PIDFILE, String(process.pid));\n"
    "process.stdout.write('%s');\n"
    # ...and then nothing, ever. A finished session is SILENT, which is what
    # makes this the false negative's twin: from the byte stream it is
    # byte-identical to the wedge above.
    "setInterval(function(){}, 1000000);\n" % IDLE_FRAME)

# The neighbour. It never paints and never needs to — it exists to be a SECOND
# possible author of the window's hook hint, which is what perch's composed
# windows create and what nothing was checking for.
NEIGHBOUR = "setInterval(function(){}, 1000000);\n"


def pausing(quiet):
    return PAINT + (
        "for i in range(8): paint(i); time.sleep(0.3)\n"
        "time.sleep(%f)\n"
        "i=100\n"
        "while True:\n"
        "    paint(i); i+=1; time.sleep(0.4)\n" % quiet)


class Probe(object):
    """The isolated tmux server, its panes, and the daemon objects reading them."""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="wedge-probe-")
        self.state = os.path.join(self.tmp, "cockpit")
        # THE WRAPPER IS THE ISOLATION. _stem shells out to $COCKPIT_TMUX, so
        # pointing it at a script that adds `-L <socket>` puts every call this
        # probe makes — capture, list-panes, pipe-pane — on a server that has
        # nothing else on it. Without it a synthetic `working` session would sit
        # on the operator's real server, be surveyed, and be reported stalled for real.
        self.wrapper = os.path.join(self.tmp, "tmux")
        with open(self.wrapper, "w") as f:
            f.write("#!/bin/sh\nexec tmux -L %s \"$@\"\n" % SOCKET)
        os.chmod(self.wrapper, 0o755)
        os.environ["COCKPIT_TMUX"] = self.wrapper
        os.environ["CC_COCKPIT_STATE"] = self.state
        self.pids = {}

    # -- lifecycle --
    def tmux(self, *args):
        return subprocess.run([self.wrapper] + list(args),
                              capture_output=True, text=True)

    def pidfile(self, name):
        return os.path.join(self.tmp, name + ".pid")

    def spawn(self, name, script, runner=None, ext=".py"):
        """Start a session whose `agent` window runs `script`.

        `runner` names the interpreter. It defaults to this Python, which is
        fine for everything the stall cases need — but `agent_command()` only
        recognises `claude`, `node`, or a command starting with a digit (Claude
        Code's node process is reported by its version string), and macOS
        reports the framework binary as `Python` however the file is named, so
        a pane that must READ as an agent has to be a real `node`."""
        path = os.path.join(self.tmp, name + ext)
        with open(path, "w") as f:
            f.write(script)
        self.tmux("new-session", "-d", "-s", name, "-n", "agent",
                  "PROBE_PIDFILE=%s %s %s"
                  % (self.pidfile(name), runner or sys.executable, path))

    def pid(self, name):
        """The PAINTER's pid, read from what the painter itself wrote."""
        try:
            with open(self.pidfile(name)) as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            return 0

    def kill(self):
        self.tmux("kill-server")
        shutil.rmtree(self.tmp, ignore_errors=True)


def main(argv):
    if not shutil.which("tmux"):
        print("skip: tmux is not installed — nothing to wedge")
        return 0

    probe = Probe()
    sys.path.insert(0, os.path.join(ROOT, "bin"))
    import _stem as C
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader(
        "stemd_probe", os.path.join(ROOT, "bin", "stemd"))
    spec = importlib.util.spec_from_loader("stemd_probe", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)

    QUIET = m.STALL_QUIET                    # the real constant, not a copy
    PAUSE = QUIET + 4.0                      # long enough to trip it, then back
    fails = []

    def check(ok, label, detail=""):
        print("  %-4s %s%s" % ("ok" if ok else "FAIL", label,
                               ("  — " + detail) if detail and not ok else ""))
        if not ok:
            fails.append(label)

    try:
        probe.spawn("healthy", HEALTHY)
        probe.spawn("wedged", WEDGED)
        probe.spawn("pausing", pausing(PAUSE))
        node = shutil.which("node")
        if node:
            probe.spawn("parked", PARKED, runner=node, ext=".js")
        time.sleep(1.5)

        wins = C.list_windows()
        panes = C.list_panes()
        target = {}
        for s in ("healthy", "wedged", "pausing") + (("parked",) if node else ()):
            t = C.agent_target(s, wins, panes)
            if t is None:
                print("could not resolve a pane for %s — is tmux usable here?" % s)
                return 1
            target[s] = t
            probe.pids[s] = probe.pid(s)

        fleet = m.Fleet(quiet=QUIET)
        tails = m.Tails(fleet)
        wids = set(target.values())
        for wid in wids:
            m.start_pipe(wid)
        time.sleep(0.8)

        # -- watch, feeding the daemon's own reader and classifier -----------
        seen = {s: [] for s in target}       # [(elapsed, pane-class)]
        sizes = {s: [] for s in target}
        t0 = time.time()
        while time.time() - t0 < PAUSE + QUIET + 6.0:
            time.sleep(0.5)
            tails.drain(wids)
            rows = []
            for s, t in target.items():
                f = C.classify(C.capture(t, C.CAPTURE_FOOTER),
                               C.target_harness(t, panes))
                rows.append({"session": s, "wid": t, "state": f.state,
                             "activity": 0, "pane": f.state, "note": "",
                             "why": f.why, "harness": "claude"})
            fleet.put_survey(rows)
            now = time.time()
            for r in fleet.agents(now):
                seen[r["session"]].append((round(now - t0, 1), r["pane"]))
            for s, t in target.items():
                try:
                    sizes[s].append(os.path.getsize(m.pane_log(t)))
                except OSError:
                    sizes[s].append(0)

        def classes(s):
            return set(c for _, c in seen[s])

        def first_stall(s):
            return next((e for e, c in seen[s] if c == "stalled"), None)

        # ---- 1. THE PRECONDITIONS, before any verdict is read --------------
        # "The mutation survived" and "the mutation was never exercised" are the
        # same green. So prove the three panes are actually in the three states
        # this probe claims to have built.
        print("\npreconditions — is this actually a wedge, a pause and a healthy pane?")
        check(sizes["healthy"][-1] > sizes["healthy"][0],
              "healthy really is still writing",
              "log did not grow: %s" % sizes["healthy"][-3:])
        tail = sizes["wedged"][-4:]
        check(len(set(tail)) == 1,
              "wedged really has stopped writing",
              "log still moving: %s" % tail)
        # ...AND NEVER CAME BACK. That is the ONLY thing separating it from
        # `pausing`, and saying so is the point rather than an apology for the
        # probe: from this byte stream a wedge and a long pause differ in
        # DURATION and in nothing else, so anything reading only this stream is
        # choosing how long to wait, never what to believe.
        # It painted FIRST and then stopped: a pane that never started is a
        # different class the detector already has a name for.
        check(sizes["wedged"][2] > sizes["wedged"][0],
              "wedged was painting before it stopped",
              "never painted at all: %s" % sizes["wedged"][:4])
        # ...AND NEVER CAME BACK. That is the ONLY thing separating it from
        # `pausing`, and saying so is the point rather than an apology for the
        # probe: from this byte stream a wedge and a long pause differ in
        # DURATION and in nothing else, so anything reading only this stream is
        # choosing how long to wait, never what to believe.
        check(len(set(sizes["wedged"][-8:])) == 1,
              "wedged never resumed — the ONLY thing separating it from a pause",
              "it wrote again: %s" % sizes["wedged"][-8:])
        check("working" in classes("wedged"),
              "wedged still PAINTS `working` — the footer outlives the process",
              "classes seen: %s" % classes("wedged"))
        check(sizes["pausing"][-1] > sizes["pausing"][0],
              "pausing really did come back",
              "log never resumed: %s" % sizes["pausing"][-3:])

        # ---- 2. THE QUIET CASES, and they come first ----------------------
        print("\nquiet cases — what must NEVER be called stalled")
        check("stalled" not in classes("healthy"),
              "a pane painting twice a second is never reported",
              "reported at t=%ss" % first_stall("healthy"))

        # ---- 3. THE ALARM CAN SPEAK ---------------------------------------
        print("\nthe alarm — what MUST be reported")
        check("stalled" in classes("wedged"),
              "a genuinely wedged pane is reported",
              "never reported; classes seen: %s" % classes("wedged"))

        # ---- 4. THE DISEASE IS STILL MEASURED, AND NOW IT IS RANKED -------
        # The pause is still DETECTED — nothing is hidden, and a fix that
        # deleted the detector would fail right here. What changed is what the
        # reader is asked to do about it.
        print("\nthe disease — still seen, no longer a decision owed")
        fs = first_stall("pausing")
        check(fs is not None,
              "a pane that pauses %.0fs and resumes is still DETECTED" % PAUSE,
              "not detected — the reading was suppressed, not just de-ranked")

        # ---- 5. THE ESCALATION, AGAINST THE INDUCED WEDGE -----------------
        # The verdicts, from the real detector output, through the real router.
        import _stem_router as R

        def verdict_now(when):
            """What the bus would carry, and how the router would rank it."""
            rows = [{"session": a.get("session"), "pane": a.get("pane"),
                     "note": a.get("note"), "why": a.get("why"),
                     "wid": a.get("window"), "activity": a.get("activity"),
                     "quiet_for": a.get("quiet_for")}
                    for a in fleet.agents(when)]
            st = {}
            out = {}
            for row in rows:
                if row["pane"] not in C.SILENT:
                    continue
                ev = C.silent_event(row, when, "stemd")
                out[row["session"]] = (ev, R.rule_verdict(ev))
            return out

        print("\nranking — the same reading, weighed by how long it has lasted")
        now = time.time()
        early = verdict_now(now)
        we = early.get("wedged")
        check(we is not None, "the wedge is on the bus within seconds", "absent")
        if we:
            check(we[1][0] == R.INFO,
                  "a young silence is informational, not a wake",
                  "ranked %r: %s" % (we[1][0], we[1][1]))
            check(isinstance(we[0].get("quiet_for"), float),
                  "the event carries the silence AS A NUMBER, not only in prose",
                  "quiet_for = %r" % we[0].get("quiet_for"))

        # ---- the five-minute horizon, and the ONE pane it may be asked of --
        #
        # `quiet_for` is `now` minus a kernel mtime, so asking from further in
        # the future is the same measurement taken later — BUT ONLY FOR A PANE
        # WHOSE BYTE CLOCK HAS GENUINELY STOPPED. For a pane that is still
        # writing, moving the observer's clock forward invents a silence that
        # never happened: the first draft of this block asked the question of
        # all three and got `healthy` reported stalled for six minutes while it
        # was painting twice a second. The probe caught it, which is the only
        # reason it is written down instead of shipped.
        #
        # So the horizon is asked of `wedged` alone, and the controls keep their
        # answers at real time, where their clocks are real. That is also why
        # the real-time half above is not redundant: a probe that only steps in
        # units larger than the interval it guards has never looked inside it
        # (docs/PROBES.md §1).
        horizon = now + C.STALL_ESCALATE + 60.0
        late = verdict_now(horizon)
        wl = late.get("wedged")
        check(wl is not None and wl[1][0] == R.ESCALATE,
              "...and once it has outlived %gs, the SAME wedge escalates"
              % C.STALL_ESCALATE,
              "ranked %r" % ((wl[1] if wl else None),))
        check("healthy" not in early,
              "the healthy pane never enters a silent class at real time",
              "it did: %r" % ((early.get("healthy"),)))

        # ---- 6. AND THE ESCALATION IS ANNOUNCED ONCE ----------------------
        # A second line per streak is the whole point; a third would be the
        # cried-wolf failure wearing the fix's clothes.
        # ONE LINE AT ONSET, ONE MORE WHEN IT CROSSES, NEVER A THIRD — walked
        # in the real order: the wedge is first seen while the silence is still
        # young, and only later outlives the line. Feeding it old from the start
        # would test the other path (a stall born past the line, which stemd's
        # own selftest covers) and would silently skip this one.
        def wedged_row(when):
            return [{"session": a.get("session"), "pane": a.get("pane"),
                     "note": a.get("note"), "why": a.get("why"),
                     "wid": a.get("window"), "activity": a.get("activity"),
                     "quiet_for": a.get("quiet_for")}
                    for a in fleet.agents(when)
                    if a.get("session") == "wedged"]

        st = {}
        young = wedged_row(now)
        assert young and young[0]["quiet_for"] < C.STALL_ESCALATE, \
            ("the probe must meet the wedge while it is still young, or it is "
             "testing the other path: %r" % (young and young[0]["quiet_for"],))
        onset = C.silent_findings(young, st, now, source="stemd", dry=True)
        quiet = C.silent_findings(young, st, now + 1, source="stemd", dry=True)
        old_rows = wedged_row(horizon)
        cross = C.silent_findings(old_rows, st, horizon, source="stemd", dry=True)
        again = C.silent_findings(old_rows, st, horizon + 1, source="stemd", dry=True)
        check([r["session"] for r in onset] == ["wedged"],
              "the onset is announced once",
              "got %r" % ([r["session"] for r in onset],))
        check(quiet == [],
              "and not again while the silence is still young",
              "re-announced: %r" % ([r["session"] for r in quiet],))
        check([r["session"] for r in cross] == ["wedged"],
              "crossing %gs is announced once more" % C.STALL_ESCALATE,
              "got %r" % ([r["session"] for r in cross],))
        check(again == [],
              "and never a third time for the same streak",
              "announced again: %r" % ([r["session"] for r in again],))

        # ---- 7. THE FALSE NEGATIVE, WHICH IS THE SAME DISEASE INVERTED -----
        #
        # galaxy-brain was reported `working` for over an hour while parked at a
        # finished handoff, its pane byte-identical from 17:45 to 18:53. The
        # stall work above is about a signal that says WEDGED when a session is
        # fine; this is the same signal class saying WORKING when a session is
        # done. A signal that can be wrong in both directions is not noisy, it
        # is UNCORRELATED — and a detector that cannot tell finished from
        # working will pass every wedge test above without noticing.
        print("\nthe false negative — a finished session must not read as working")
        if not node:
            # SKIPPED LOUDLY. An absent dependency must not read as a pass:
            # `agent_command` accepts `node` and a digit-leading command and
            # nothing else this probe can produce, so without node there is no
            # way to build a window with two possible hint authors.
            print("  skip  no `node` on PATH — cannot build a pane that reads "
                  "as an agent, so the shared-window case is UNTESTED here")
            raise SystemExit(0 if not fails else 1)
        parked_rows = {r["session"]: r for r in C.survey(probe=False)}
        pk = parked_rows.get("parked")
        check(pk is not None, "the parked session is surveyed at all", "absent")
        if pk:
            check(pk["pane"] == "prompt-idle",
                  "a finished frame CLASSIFIES as finished",
                  "read %r (%s)" % (pk["pane"], pk["why"][:60]))

        # THE MECHANISM, INDUCED. `@cc_state` is a WINDOW option and a window
        # can hold panes from several sessions — perch composes them that way.
        # galaxy-brain's pane %12 sat in perch's window @3 beside %0, owned by
        # the conductor, and one `@cc_state` served all three. So the hint
        # `stem-status` printed under galaxy-brain's name was whatever the
        # NEIGHBOUR's hook had last written.
        #
        # The neighbour's hook is one command — `tmux set-window-option -t $win
        # @cc_state working`, from ~/.claude/cc-flag.sh — so the probe runs that
        # command rather than starting a second agent to run it. Nothing is
        # simulated: the same option, set the same way, on a window that really
        # does hold two owners.
        nb = os.path.join(probe.tmp, "neighbour.js")
        with open(nb, "w") as f:
            f.write(NEIGHBOUR)
        win = C.target_window(target["parked"], C.list_windows(), C.list_panes())
        wid_p = (win or {}).get("id") or target["parked"]
        probe.tmux("set-window-option", "-t", wid_p, "@cc_state", "working")
        time.sleep(0.4)

        # THE CONTROL FIRST, because a rule that drops every hint would pass the
        # defect case below and be strictly worse than the bug. A borrowed
        # composer sitting in somebody else's window beside plain shells has
        # exactly ONE possible author — itself — so its hint is its own and must
        # SURVIVE. This is the shape stemd's own selftest pins for that session,
        # and the first version of this rule broke it by counting occupants
        # instead of authors.
        probe.tmux("split-window", "-d", "-t", wid_p, "sleep 600")
        time.sleep(0.6)
        shells = [q["id"] for q in C.list_panes() if q["window"] == wid_p]
        probe.tmux("set", "-p", "-t", shells[-1],
                   "@mindseye-home-session", "someone-else")
        time.sleep(0.4)
        ctl = {r["session"]: r for r in C.survey(probe=False)}.get("parked")
        check(ctl is not None and ctl["state"] == "working",
              "a shell pane next door does not cost a session its own hint",
              "STATE says %r — the rule is dropping hints it can attribute"
              % ((ctl or {}).get("state"),))

        # ...AND NOW A SECOND AGENT. `@cc_state` is a WINDOW option and a window
        # can hold panes from several sessions — perch composes them that way.
        # galaxy-brain's pane %12 sat in perch's window @3 beside %0, owned by
        # the conductor, and one `@cc_state` served both. So the hint
        # `stem-status` printed under galaxy-brain's name was whatever the
        # NEIGHBOUR's hook had last written, and it printed `working` for over
        # an hour at a finished handoff.
        #
        # Both hooks set that option with one command — `tmux set-window-option
        # -t $win @cc_state <state>`, ~/.claude/cc-flag.sh and bin/stem-codex-hook
        # alike — so the probe runs that command rather than starting a second
        # agent to run it. Nothing is simulated: the same option, set the same
        # way, on a window that really does hold two possible authors.
        probe.tmux("split-window", "-d", "-t", wid_p, "%s %s" % (node, nb))
        time.sleep(1.2)
        agents = [q for q in C.list_panes() if q["window"] == wid_p
                  and C.agent_command(q["cmd"], C.pane_harness(q))]
        probe.tmux("set", "-p", "-t", agents[-1]["id"],
                   "@mindseye-home-session", "someone-else")
        time.sleep(0.4)

        agents = [q for q in C.list_panes() if q["window"] == wid_p
                  and C.agent_command(q["cmd"], C.pane_harness(q))]
        check(len(set(C.pane_owner(q) for q in agents)) > 1,
              "the window really holds two agents owned by two sessions",
              "authors: %r" % (sorted(set(C.pane_owner(q) for q in agents)),))

        shared = {r["session"]: r for r in C.survey(probe=False)}
        sp = shared.get("parked")
        check(sp is not None and sp["pane"] == "prompt-idle",
              "the parked pane still MEASURES as finished",
              "read %r" % ((sp or {}).get("pane"),))
        check(sp is not None and sp["state"] != "working",
              "...and a finished session is NOT reported working off a "
              "neighbour's hint",
              "STATE says %r — the hint belongs to the pane next door"
              % ((sp or {}).get("state"),))
        check(sp is not None and "shares a window" in (sp.get("note") or ""),
              "...and the row SAYS it cannot attribute the hint",
              "note: %r" % ((sp or {}).get("note"),))
    finally:
        probe.kill()

    print()
    if fails:
        print("FAILED: %s" % ", ".join(fails))
        return 1
    print("induced a wedge, a pause and a healthy pane; the wedge escalates "
          "and the pause is a reading")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
