#!/usr/bin/env python3
"""psmux_state_probe.py: does `stem-status` read the right session state on psmux? (WINDOWS.md row 19.)

    python3 tools/psmux_state_probe.py SCRATCH_DIR [--tmux PATH]

Paints brainstem's recorded pane fixtures into panes of a PRIVATE tmux/psmux server and reads each back
through `stem-status --no-daemon`, comparing the class it reports with the class the fixture's manifest
entry says it is (prompt-idle, dialog, never-started, and a working footer that never repaints, which reads
`working` or, once the freeze probe has watched it, `stalled`). The same script runs on Linux tmux (a dry run)
and on a Windows host with psmux; on Windows it is a gb command job a maintainer runs, one at a time, scratch only.

THE HOUSE RULES, built in:
  * the server is `tmux -L <unique> -f ...`: a shim in SCRATCH/bin (`tmux` on POSIX, `tmux.cmd` on Windows)
    adds the flags, and COCKPIT_TMUX names the shim, which is how every stem tool finds tmux (on Windows
    they would use WezTerm instead if it is unset). `-f` is tried first and dropped if the server refuses it,
    and which form worked is printed: a finding about psmux, not an assumption.
  * before anything is created it lists the DEFAULT server's sessions (read only), and after cleanup it must
    list the same: it FAILS otherwise. It creates only `psprobe-*` sessions and removes only those, then
    kill-server on its own -L label and nothing else, and only once it has PROVEN that server is not the default.
  * HOME, USERPROFILE, CC_COCKPIT_STATE, GB_STATE and FABRIC_STATE are all inside SCRATCH.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import uuid

# UTF-8 on stdout and stderr on every OS: this probe prints text it captured (stem-status draws U+00B7 and a
# dash), and a Windows pipe defaults to cp1252, so those left as single bytes (0xB7, 0x97) that a UTF-8 log
# reader shows as U+FFFD (the real Windows run of row 19). The job clears PYTHONUTF8, so this must be in here.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "brainstem", "fixtures")
CASES = (("prompt-idle", "prompt-idle-orchard", ("prompt-idle",)),
         ("dialog", "dialog-trust-folder", ("dialog",)),
         ("never-started", "never-started-shell", ("never-started",)),
         # painted once and never repainted: `working`, or `stalled` after the freeze probe has watched it
         ("working", "working-tool-call", ("working", "stalled")))
NT = os.name == "nt"


def run(argv, env, timeout=60):
    p = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def main(argv):
    args = argv[:]
    real = None
    if "--tmux" in args:
        i = args.index("--tmux")
        real = args[i + 1]
        del args[i:i + 2]
    if len(args) != 1:
        sys.stderr.write(__doc__)
        return 2
    scratch = os.path.abspath(args[0])
    if os.path.exists(scratch):
        sys.stderr.write("psmux_state_probe: %s exists; give a path that does not\n" % scratch)
        return 2
    real = real or shutil.which("tmux") or shutil.which("tmux.exe")
    if not real:
        sys.stderr.write("psmux_state_probe: no tmux (psmux) found; pass --tmux PATH\n")
        return 2
    for d in ("bin", "home", "state"):
        os.makedirs(os.path.join(scratch, d))
    label = "psprobe-%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])
    env = dict(os.environ)
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)
    st = os.path.join(scratch, "state")
    env.update(HOME=os.path.join(scratch, "home"), USERPROFILE=os.path.join(scratch, "home"),
               CC_COCKPIT_STATE=st, GB_STATE=st, FABRIC_STATE=st, PYTHONUTF8="1")
    results, created = [], []
    shim = os.path.join(scratch, "bin", "tmux.cmd" if NT else "tmux")
    default_before = None
    private_proven = False

    def step(name, ok, detail=""):
        results.append(bool(ok))
        print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + detail) if detail and not ok else ""))

    def write_shim(flags):
        if NT:
            text = '@echo off\r\n"%s" %s %%*\r\n' % (real, flags)
        else:
            text = '#!/bin/sh\nexec "%s" %s "$@"\n' % (real, flags)
        with open(shim, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        if not NT:
            os.chmod(shim, 0o755)

    def tm(*a):
        return run([shim] + list(a), env)

    def sessions(binary, extra=()):
        rc, out = run([binary] + list(extra) + ["list-sessions", "-F", "#{session_name}"], env)
        return sorted(x.strip() for x in out.splitlines() if x.strip()) if rc == 0 else []

    try:
        rc, ver = run([real, "-V"], env)
        print("tmux:  %s  (%s)" % (real, ver.strip()))
        default_before = sessions(real)                  # the DEFAULT server, read only
        print("the default server's session COUNT before (untouched, listed only; names are not printed): %d" % len(default_before))
        # the -f flag: tried, and dropped if the server refuses it; which form worked is the finding
        flags = None
        for candidate in ("-L %s -f %s" % (label, "NUL" if NT else "/dev/null"), "-L %s" % label):
            write_shim(candidate)
            rc, out = tm("new-session", "-d", "-s", "psprobe-flagcheck")
            if rc == 0:
                created.append("psprobe-flagcheck")
                flags = candidate
                break
        step("a private server starts (flags: %s)" % (flags or "none worked"), flags is not None, out.strip()[:160])
        if flags is None:
            return 1
        # PROOF the server is private, before anything may kill it: our session is visible through the shim,
        # holds the only one there, and is NOT visible to the unflagged (default) binary. A psmux that ignores
        # -L would show it in both, and then kill-server must never run (it would take the live server).
        in_default = "psprobe-flagcheck" in sessions(real)
        private_empty = sessions(shim) == ["psprobe-flagcheck"] and not in_default
        step("the private server holds only our session and the default server cannot see it", private_empty,
             "through the shim %s; the default server %s it (a psmux that ignores -L shows it in both)"
             % (sessions(shim), "SEES" if in_default else "does not see"))
        if not private_empty:
            return 1
        private_proven = True
        env["COCKPIT_TMUX"] = shim                    # how every stem tool finds tmux; unset means WezTerm on nt

        # (A) the .cmd path of _stem.tmux(): an argv-echo .cmd, to see what cmd.exe really hands a wrapper. The
        # format strings carry `|`; unquoted, cmd takes it for a pipe (the real Windows run of row 19: "no tmux
        # server"). Windows only: on POSIX a .cmd is never run through cmd.exe.
        if NT:
            echo = os.path.join(scratch, "bin", "argv-echo.cmd")
            with open(echo, "w", encoding="utf-8", newline="") as f:
                f.write("@echo off\r\necho ARGS:%*\r\n")
            sys.path.insert(0, os.path.join(ROOT, "brainstem", "bin"))
            import _stem as C
            saved_env = {k: os.environ.get(k) for k in ("COCKPIT_TMUX",)}
            os.environ["COCKPIT_TMUX"] = echo
            try:
                rc, out = C.tmux(["list-windows", "-F", C.WIN_FMT, "-t", 'a "b" & c'])
            finally:
                for k, v in saved_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            step("a .cmd tmux wrapper receives WIN_FMT intact (its `|` is not a pipe) and the quoted argument",
                 rc == 0 and C.WIN_FMT in out and '"a ""b"" & c"' in out.replace("\r", ""), repr(out[:300]))
        else:
            print("INFO  the .cmd argv-echo step is Windows only")

        # the stand-in agent: a process NAMED claude, as the classifier's agent test wants
        stand = os.path.join(scratch, "bin", "claude.exe" if NT else "claude")
        python_for_agent = sys.executable
        try:
            if NT:
                shutil.copy(sys.executable, stand)
                ok = run([stand, "-c", "print(1)"], env)[0] == 0
                python_for_agent = stand if ok else sys.executable
                print("stand-in agent process: %s" % ("claude.exe (a copy of python)" if ok else
                      "NOT possible (the copy does not run): panes run plain python, expect never-started"))
            else:
                os.symlink(sys.executable, stand)
                python_for_agent = stand
        except OSError as exc:
            print("stand-in agent process: none (%s)" % exc)
        hold = os.path.join(scratch, "bin", "hold.py")
        with open(hold, "w", encoding="utf-8") as f:
            f.write("import sys, time\nsys.stdout.write(open(sys.argv[1], encoding='utf-8').read())\n"
                    "sys.stdout.flush()\n"
                    "# a line typed into this pane comes back as GOT:<line>, a receipt that does not depend on the\n"
                    "# terminal echoing keystrokes (the marker test below reads it)\n"
                    "while True:\n"
                    "    line = sys.stdin.readline()\n"
                    "    if not line:\n"
                    "        time.sleep(100000)\n"
                    "    sys.stdout.write('GOT:' + line)\n    sys.stdout.flush()\n")
        for state, fx, _ok in CASES:
            name = "psprobe-" + state
            cmd = '"%s" "%s" "%s"' % (python_for_agent, hold, os.path.join(FIX, "panes", fx + ".txt"))
            rc, out = tm("new-session", "-d", "-s", name, "-x", "160", "-y", "50", cmd)
            step("create %s" % name, rc == 0, out.strip()[:160])
            if rc == 0:
                created.append(name)
        time.sleep(4)                                  # let the panes paint

        def lines_of(fixture):
            with open(os.path.join(FIX, "panes", fixture + ".txt"), encoding="utf-8") as fh:
                return [l.strip() for l in fh.read().splitlines() if l.strip()]
        fixtures = {"psprobe-" + st: lines_of(fx) for st, fx, _ok in CASES}

        def ident(sess):
            """A line that identifies THIS session's pane among the four: one that appears in no other fixture, taken
            from the END of the fixture (the pane shows only its last rows, so a first line may have scrolled away)."""
            others = set(l for o, ls in fixtures.items() if o != sess for l in ls)
            unique = [l for l in fixtures[sess] if len(l) >= 12 and l not in others]
            return (unique[-1] if unique else fixtures[sess][-1])[:50]
        want = {sess: ident(sess) for sess in fixtures}
        mine = lambda text, sess: want[sess] in text and not any(want[o] in text for o in want if o != sess)

        # ID FACTS (a maintainer, real Windows run of row 19: every session read the SAME pane text and "shares a window
        # with" the others): stem keys windows by #{window_id} and panes by #{pane_id}, and targets them with
        # `-t @N` / `-t %N`. If psmux repeats those ids per session (it runs one server per session), a bare id
        # resolves in ONE session. Recorded, never a failure: what ids psmux prints, whether they collide, and which
        # target spelling reaches each session's own pane.
        rc, wl = tm("list-windows", "-a", "-F", "#{session_name} #{window_index} #{window_id}")
        rc2, pl = tm("list-panes", "-a", "-F", "#{session_name} #{window_id} #{pane_id} #{pane_index}")
        print("ID FACTS list-windows -a (session index window_id): %s" % wl.strip().replace("\n", "; "))
        print("ID FACTS list-panes -a (session window_id pane_id pane_index): %s" % pl.strip().replace("\n", "; "))
        wids = [l.split()[2] for l in wl.splitlines() if len(l.split()) >= 3 and l.split()[0].startswith("psprobe-")]
        pids = [l.split()[2] for l in pl.splitlines() if len(l.split()) >= 3 and l.split()[0].startswith("psprobe-")]
        print("ID FACTS window_id repeats across sessions: %s; pane_id repeats across sessions: %s"
              % (len(wids) != len(set(wids)), len(pids) != len(set(pids))))
        reach = {}
        for sess in ("psprobe-prompt-idle", "psprobe-dialog", "psprobe-never-started", "psprobe-working"):
            row = next((l.split() for l in wl.splitlines() if l.split()[:1] == [sess]), None)
            prow = next((l.split() for l in pl.splitlines() if l.split()[:1] == [sess]), None)
            if not row or not prow:
                continue
            spellings = (("bare window_id", row[2]), ("=session:window_id", "=%s:%s" % (sess, row[2])),
                         ("=session:index", "=%s:%s" % (sess, row[1])), ("bare pane_id", prow[2]),
                         ("=session:index.pane_index", "=%s:%s.%s" % (sess, row[1], prow[3])))
            for label, target in spellings:
                rc3, cap = tm("capture-pane", "-p", "-t", target)
                first = next((x.strip() for x in cap.splitlines() if x.strip()), "")
                own = rc3 == 0 and mine(cap, sess)
                reach.setdefault(label, []).append(own)
                print("ID FACTS capture-pane %-26s target %-34s -> rc %s %s, first line %r"
                      % (sess + " " + label, target, rc3, "OWN PANE" if own else "not its own pane", first[:60]))
        print("ID FACTS RESULT, which capture target reaches each session's OWN pane (of %d sessions):" % len(want))
        for label, hits in reach.items():
            print("ID FACTS RESULT   %-26s %d of %d" % (label, sum(hits), len(hits)))
        status = os.path.join(ROOT, "brainstem", "bin", "stem-status")
        rc, out = run([sys.executable, status, "--no-daemon", "--why"], env, timeout=120)
        raw = subprocess.run([sys.executable, status, "--no-daemon"], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=120).stdout
        print("stem-status raw bytes: %d x U+00B7 (c2 b7), %d x em dash (e2 80 94), %d x U+FFFD (ef bf bd), "
              "%d x lone 0x97/0xb7 (cp1252 leaking)" % (raw.count(b"\xc2\xb7"), raw.count(b"\xe2\x80\x94"),
              raw.count(b"\xef\xbf\xbd"), raw.replace(b"\xc2\xb7", b"").count(b"\xb7") + raw.count(b"\x97")))
        print("--- stem-status --no-daemon --why (raw) ---\n%s\n--- end ---" % out.rstrip())
        rows = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[0].startswith("psprobe-"):
                rows[parts[0]] = parts[3]
        for state, _fx, accept in CASES:
            got = rows.get("psprobe-" + state)
            step("stem-status reads psprobe-%s as %s (got %s)" % (state, "/".join(accept), got),
                 got in accept, "the pane class stem-status reported is not an accepted one")
        # EACH SESSION'S OWN TEXT, through the tool a person types: stem-peek --no-daemon <session> must show THIS
        # session's pane and none of the other three (the real Windows run of row 19 showed one pane for all four).
        peek = os.path.join(ROOT, "brainstem", "bin", "stem-peek")
        for state, _fx, _ok in CASES:
            sess = "psprobe-" + state
            rc, txt = run([sys.executable, peek, "--no-daemon", sess], env, timeout=60)
            step("stem-peek %s shows its own pane and none of the other three" % sess, rc == 0 and mine(txt, sess),
                 "rc %s, first line %r" % (rc, next((l.strip() for l in txt.splitlines() if l.strip()), "")[:60]))
        # WHICH QUALIFIED SPELLING A KEY REACHES (recorded, not required: this is the write-path evidence the lifts
        # wait for). On OUR private server only, into panes that are our own fixtures: a marker line is typed at each
        # spelling and the four panes are read back for where it landed. The bare pane id is the CONTROL: on a server
        # that repeats ids it lands in the wrong session, which is the thing being measured.
        import uuid as _uuid
        marks = {}
        for sess in want:
            row = next((l.split() for l in wl.splitlines() if l.split()[:1] == [sess]), None)
            prow = next((l.split() for l in pl.splitlines() if l.split()[:1] == [sess]), None)
            if not row or not prow:
                continue
            for label, target in (("=session:index.pane_index", "=%s:%s.%s" % (sess, row[1], prow[3])),
                                  ("=session:index", "=%s:%s" % (sess, row[1])), ("bare pane_id (control)", prow[2])):
                mark = "PSMARK" + _uuid.uuid4().hex[:8]
                tm("send-keys", "-t", target, "-l", mark)
                tm("send-keys", "-t", target, "Enter")
                marks[(sess, label)] = mark
        time.sleep(2)
        screens = {sess: tm("capture-pane", "-p", "-t", "=%s:" % sess)[1] for sess in want}
        print("KEY FACTS RESULT, where a marker typed at each spelling LANDED (the named session, or another):")
        for label in ("=session:index.pane_index", "=session:index", "bare pane_id (control)"):
            right, wrong, none = 0, 0, 0
            for sess in want:
                mark = marks.get((sess, label))
                landed = [o for o in want if mark and ("GOT:" + mark) in screens[o]]
                if landed == [sess]:
                    right += 1
                elif landed:
                    wrong += 1
                    print("KEY FACTS RESULT   %s typed at %s (%s) landed in %s" % (sess, label, mark, landed))
                else:
                    none += 1
            print("KEY FACTS RESULT   %-26s right session %d, WRONG session %d, nowhere seen %d (of %d)"
                  % (label, right, wrong, none, len(want)))
        rc, cmds = tm("list-panes", "-a", "-F", "#{session_name} #{pane_current_command}")
        print("pane_current_command per session (what psmux reports): %s" % cmds.strip().replace("\n", "; "))
    finally:
        for name in created:
            tm("kill-session", "-t", "=" + name)
        if private_proven:                                        # only a server proven distinct from the default
            run([real, "-L", label, "kill-server"], env)          # only our own -L label
        else:
            print("kill-server NOT run: the server was not proven private (our sessions were removed by name)")
        if default_before is not None:
            after = sessions(real)
            step("the default server's sessions are unchanged (before == after)", after == default_before,
                 "before %d session(s), after %d (names not printed); the set differs" % (len(default_before), len(after)))
        shutil.rmtree(scratch, ignore_errors=True)
    ok = bool(results) and all(results)
    print("psmux_state_probe: %s (%d steps)" % ("PASS" if ok else "FAIL", len(results)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
