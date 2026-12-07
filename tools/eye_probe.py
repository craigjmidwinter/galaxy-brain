#!/usr/bin/env python3
"""eye_probe.py: eye's hop, cycle, pick and a non-ASCII session, against a PRIVATE tmux/psmux server
and scratch state. The Windows tier-1 proof for eye (WINDOWS.md rows 33 and 34), written so it runs
unchanged on Linux tmux (a dry run) and on a Windows host with psmux.

    python3 tools/eye_probe.py SCRATCH_DIR [--eye CMD] [--tmux-env KEY=VALUE ...] [--keep]

SCRATCH_DIR must not exist; it holds the probe's whole state (HOME, USERPROFILE, GB_STATE,
CC_COCKPIT_STATE, FABRIC_STATE) and is removed at the end unless --keep. NOTHING live is touched:

  * every session the probe creates is named `eyeprobe-...`, and it kills only those (never the server);
  * it lists the server's sessions before and after and FAILS if any session it did not create has
    appeared or gone: that is the proof the live fleet was not disturbed;
  * With no --tmux-env the server is `tmux -L eyeprobe-<pid>-<hex> -f /dev/null` (`-f NUL` on Windows): a one-line
    shim in SCRATCH_DIR/bin, first on PATH, adds those flags, so the probe's own tmux calls and eye's reach only
    that server (the fleet rule: a private -L server, never the default socket). $TMUX is cleared. On Windows the
    shim is `tmux.cmd`, and eye is handed the label as MINDSEYE_TMUX_SOCKET (its core runs a bare tmux, which on
    Windows is the real tmux.exe and never the shim; psmux honours -L, measured; environment variables alone do not
    move it to another server). There the proof of privacy is that a session made through the flags
    is INVISIBLE to the unflagged binary, the default server's sessions are listed (read-only) before and after
    and must be unchanged, and kill-server runs only on a server so proven.
  * eye gets MINDSEYE_TMUX_SOCKET=<label> on every OS, so its own tmux calls carry -L <label> whatever PATH holds.
  * `--tmux-env KEY=VALUE` instead puts your own private-server variables into every call (no shim is built).

The steps (WINDOWS.md rows 33 and 34): pick --list-only --all, cycle, slots, hop --set, hop, pin, add, slot, rm,
release, the split-percentage share (-l N% and -p N), and the layout file as UTF-8, each against a non-ASCII
session or argument.

`--eye` is the eye command to run (default: `eye` on PATH, i.e. `eye.cmd` on Windows, which also proves
the shim; else this checkout's bin/eye under this Python). Exit 0 only if every step passes.
"""
import os
import shutil
import subprocess
import sys

# UTF-8 on stdout and stderr on every OS: this probe prints text it captured, and a Windows pipe defaults to
# cp1252, so those left as single bytes (0xB7, 0x97) that a UTF-8 log reader shows as U+FFFD (the real Windows
# run of row 19). The job clears PYTHONUTF8, so this must be in here.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREFIX = "eyeprobe-"
NAME_A = PREFIX + "alpha"
NAME_B = PREFIX + "café"           # non-ASCII on purpose: UTF-8 end to end


def run(argv, env, timeout=60):
    p = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace")


# Fleet tools that must NOT be reachable from the probe's PATH: eye would run the LIVE ones (a live
# stem-sessions index, a live fab) instead of the probe's own. The probe refuses to start if any resolves.
LIVE_TOOLS = ("stem-sessions", "stem-sessions.cmd", "fab", "fab.cmd", "gb", "gb.cmd", "gbd", "stemd", "stem-status")


def clean_path(first, tmux_real):
    """A PATH built from scratch, never from the caller's: the probe's own dirs, Python's, tmux's, and the
    system's. Nothing the operator installed (~/.local/bin and the like) is on it."""
    dirs = list(first) + [os.path.dirname(os.path.abspath(sys.executable)), os.path.dirname(os.path.abspath(tmux_real))]
    if os.name == "nt":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        dirs += [os.path.join(root, "System32"), root]
    else:
        dirs += ["/usr/bin", "/bin"]
    out = []
    for d in dirs:
        if d and os.path.normcase(d) not in [os.path.normcase(x) for x in out]:
            out.append(d)
    return os.pathsep.join(out)


def parse_eye_cmd(text):
    """`--eye` as an argv. A value that is itself an existing file is ONE program, whatever spaces its path has
    (C:\\Program Files\\..., a profile directory with a space: splitting on whitespace broke these on Windows);
    otherwise it is split like a shell would (quotes honoured), `python path\\to\\eye` being the usual two words."""
    if os.path.isfile(text):
        return [text]
    import shlex
    parts = shlex.split(text, posix=(os.name != "nt"))
    return [p[1:-1] if len(p) > 1 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def default_eye(checkout=None, which=shutil.which):
    """THIS CHECKOUT'S eye first, never a live install's: an `eye` earlier on PATH is whatever was installed there (the
    real Windows run picked ~/.local/bin/eye.cmd, an older eye that ignores MINDSEYE_TMUX_SOCKET, and the gate rightly
    refused). A different eye is asked for with --eye; PATH's is only the last resort when the checkout has none."""
    checkout = checkout or os.path.join(ROOT, "minds-eye", "bin", "eye")
    if os.path.isfile(checkout):
        return [sys.executable, checkout]
    found = which("eye")
    return [found] if found else [sys.executable, checkout]


def main(argv):
    args = argv[:]
    keep = "--keep" in args
    args = [a for a in args if a != "--keep"]
    eye_cmd, tmux_env = None, {}
    while "--eye" in args:
        i = args.index("--eye")
        eye_cmd = parse_eye_cmd(args[i + 1])
        del args[i:i + 2]
    while "--tmux-env" in args:
        i = args.index("--tmux-env")
        k, _, v = args[i + 1].partition("=")
        tmux_env[k] = v
        del args[i:i + 2]
    if len(args) != 1:
        sys.stderr.write(__doc__)
        return 2
    scratch = os.path.abspath(args[0])
    if os.path.exists(scratch):
        sys.stderr.write("eye_probe: %s exists; give a path that does not\n" % scratch)
        return 2
    tmux = shutil.which("tmux") or shutil.which("tmux.exe")
    if not tmux:
        sys.stderr.write("eye_probe: no tmux (psmux) on PATH\n")
        return 2
    for d in ("home", "state", "tmux"):
        os.makedirs(os.path.join(scratch, d))
    env = dict(os.environ)
    env.update(HOME=os.path.join(scratch, "home"), USERPROFILE=os.path.join(scratch, "home"),
               GB_STATE=os.path.join(scratch, "state"), FABRIC_STATE=os.path.join(scratch, "state"),
               CC_COCKPIT_STATE=os.path.join(scratch, "state"), PYTHONUTF8="1")
    # THE RULE (learned the hard way): inside a tmux session $TMUX points every tmux command at THAT
    # server and TMUX_TMPDIR is ignored, so both are cleared for every call this probe makes.
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)
    real_tmux, label = tmux, None
    if not tmux_env:
        import uuid
        label = "eyeprobe-%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])
        os.makedirs(os.path.join(scratch, "bin"))
        if os.name == "nt":
            # psmux HONOURS -L (measured on real Windows, rows 19/32/35) and an environment variable does not move
            # it to another server. The probe's OWN tmux calls go through a tmux.cmd shim that adds the flags. EYE
            # cannot use that shim (its core runs a bare `tmux`, which on Windows is the real tmux.exe: CreateProcess
            # appends .exe only), so eye is given the label itself: MINDSEYE_TMUX_SOCKET makes every tmux eye runs
            # carry -L <label>; MINDSEYE_TMUX names the REAL binary. COCKPIT_TMUX is how stem tools find tmux (they
            # run a .cmd through cmd.exe; the _stem quoting fix keeps WIN_FMT's `|` from becoming a pipe).
            shim = os.path.join(scratch, "bin", "tmux.cmd")
            with open(shim, "w", encoding="utf-8", newline="") as f:
                f.write('@echo off\r\n"%s" -L %s -f NUL %%*\r\n' % (real_tmux, label))
            tmux_env = {"MINDSEYE_TMUX": real_tmux, "MINDSEYE_TMUX_SOCKET": label, "COCKPIT_TMUX": shim}
        else:
            shim = os.path.join(scratch, "bin", "tmux")
            with open(shim, "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\nexec "%s" -L %s -f /dev/null "$@"\n' % (real_tmux, label))
            os.chmod(shim, 0o755)
            tmux_env = {"TMUX_TMPDIR": os.path.join(scratch, "tmux"),      # a second layer, not the first
                        "MINDSEYE_TMUX_SOCKET": label}                     # eye's own -L, as on Windows
        tmux = shim
    env.update(tmux_env)
    env["PATH"] = clean_path([os.path.join(scratch, "bin")] if label else [], real_tmux)
    leaked = [(n, shutil.which(n, path=env["PATH"])) for n in LIVE_TOOLS if shutil.which(n, path=env["PATH"])]
    if leaked:
        sys.stderr.write("eye_probe: refusing to start: %s resolve on the probe's PATH (%s), so eye would run a LIVE "
                         "fleet tool; put tmux and python in directories that hold none of them\n"
                         % (", ".join(n for n, _ in leaked), env["PATH"]))
        shutil.rmtree(scratch, ignore_errors=True)
        return 2
    if eye_cmd is None:
        eye_cmd = default_eye()
    results, created = [], []
    private = {"ok": False}

    def step(name, ok, detail=""):
        results.append(ok)
        print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + detail) if detail and not ok else ""))

    def sessions():
        rc, out = run([tmux, "list-sessions", "-F", "#{session_name}"], env)
        return sorted(l.strip() for l in out.splitlines() if l.strip()) if rc == 0 else []

    def default_sessions():
        """The DEFAULT server's sessions, listed read-only through the real binary with no flags."""
        rc, out = run([real_tmux, "list-sessions", "-F", "#{session_name}"], env)
        return sorted(l.strip() for l in out.splitlines() if l.strip()) if rc == 0 else []

    # On Windows the shim's own server is empty by construction, so "nothing else changed" is asked of the DEFAULT
    # server (the live one); elsewhere the shim's server is the only one the probe can reach.
    watched = default_sessions if os.name == "nt" else sessions
    before = watched()
    print("eye:  %s\ntmux: %s\nsessions on the watched server before: %d (the count, not the names)" % (" ".join(eye_cmd), tmux, len(before)))
    try:
        for name in (NAME_A, NAME_B):
            rc, out = run([tmux, "new-session", "-d", "-s", name], env)
            step("create session %s" % name, rc == 0, out.strip()[:120])
            if rc == 0:
                created.append(name)
                if not private["ok"]:
                    # the first session exists: prove the server it lives on is OURS before anything else
                    if os.name == "nt":
                        # PROOF without a socket path: a session made through the flags is invisible to the
                        # unflagged binary. A psmux that ignored -L would show it there, and nothing may be killed.
                        path = "visible to the default server" if name in default_sessions() else "invisible"
                        private["ok"] = name not in default_sessions()
                        step("the server is private (a session made through -L %s is invisible to the default server)"
                             % label, private["ok"], "it is %s: aborting, only %s removed, kill-server NOT run"
                             % (path, name))
                    else:
                        rc2, sock = run([tmux, "display-message", "-p", "-t", "=" + name, "#{socket_path}"], env)
                        path = sock.strip()
                        private["ok"] = rc2 == 0 and (os.path.basename(path) == label if label
                                                      else os.path.abspath(path).startswith(scratch))
                        step("the server is private (its own -L socket %s)" % (label or "under the scratch dir"),
                             private["ok"], "socket is %r: aborting, only %s removed" % (path, name))
                    if not private["ok"]:
                        return 1
        # THE GATE, before ANY eye call that changes anything (pin, add, slot, rm, release, hop --set): a sentinel
        # session exists on the private server and the eye about to be driven must LIST it through a read-only
        # `pick --list-only --all`. An older eye (an eye.cmd earlier on PATH than this checkout's) ignores
        # MINDSEYE_TMUX_SOCKET, reaches whatever server a bare tmux reaches, never sees the sentinel, and would run
        # its pin/add/slot against that server: refuse, exit 2, nothing else run. The listing itself is read-only.
        if label:
            import uuid as _uuid
            sentinel = "eyeprobe-g-%s" % _uuid.uuid4().hex[:4]       # <= 18 chars: eye clips a name there
            rc, out = run([tmux, "new-session", "-d", "-s", sentinel], env)
            if rc != 0:
                print("REFUSED  could not create the sentinel session on the private server: %s" % out.strip()[:120])
                return 2
            created.append(sentinel)
            rc, out = run(eye_cmd + ["pick", "--list-only", "--all"], env)
            if sentinel not in [l.split()[0] for l in out.splitlines() if l.split()]:
                print("REFUSED  %s did not list the sentinel session %s that exists on the private server: it is not "
                      "using this probe's server (an older eye that ignores MINDSEYE_TMUX_SOCKET?). Nothing was changed "
                      "by eye; only the probe's own sessions are removed. Output was: %r"
                      % (" ".join(eye_cmd), sentinel, out[:160]))
                return 2
            print("PASS  gate: eye lists the sentinel session, so it is on the private server")
        rc, out = run(eye_cmd + ["pick", "--list-only", "--all"], env)
        rows = [l.split() for l in out.splitlines() if l.strip()]
        names = [r[0] for r in rows if r]
        step("eye pick --list-only --all lists both, the non-ASCII name intact",
             rc == 0 and NAME_A in names and NAME_B in names, repr(out[:200]))
        has_state = all(len(r) > 2 and r[2] != "-" for r in rows if r and r[0].startswith(PREFIX))
        # ASSERTED ON EVERY OS NOW. On Windows the observer cannot walk processes and this scratch home has no index,
        # so a local row's state used to be `-` there (the real run at cb91bf61 showed it, and this step was INFO on
        # nt). eye's last resort now asks the multiplexer for #{session_attached} (cli._tmux_pick_rows: `attached` or
        # `running`), and real psmux answers it (sessions_win_job.py's `attached` line, PASS on the real Windows
        # machine at gb ad0af9c). So a `-` on Windows is a regression again, not a documented fallback.
        step("every listed row carries a state (not '-')", has_state, repr(out[:200]))
        print("INFO  the state column of the probe's own sessions: %s" % sorted(
            set(r[2] for r in rows if len(r) > 2 and r[0].startswith(PREFIX))))
        if label and "MINDSEYE_TMUX_SOCKET" in env:
            # THE POINT of MINDSEYE_TMUX_SOCKET: with NO shim anywhere on PATH (so a bare `tmux` is the real binary,
            # as on Windows) eye must still reach OUR server, because its own tmux calls carry -L. Read-only listing.
            env_bare = dict(env, PATH=clean_path([], real_tmux))
            rc, out = run(eye_cmd + ["pick", "--list-only", "--all"], env_bare)
            names_bare = [l.split()[0] for l in out.splitlines() if l.split()]
            step("eye reaches the private server through its own -L, with no tmux shim on PATH",
                 rc == 0 and NAME_A in names_bare and NAME_B in names_bare, repr(out[:200]))
            env_bare.pop("MINDSEYE_TMUX_SOCKET")
            rc, out = run(eye_cmd + ["pick", "--list-only", "--all"], env_bare) if os.name != "nt" else (0, "")
            if os.name != "nt":
                names_ctl = [l.split()[0] for l in out.splitlines() if l.split()]
                step("control: without the variable and with no shim the same call does NOT reach it",
                     NAME_A not in names_ctl, repr(out[:200]))
        rc, out = run(eye_cmd + ["cycle", "%s,%s" % (NAME_A, NAME_B)], env)
        step("eye cycle", rc == 0, out.strip()[:160])
        rc, out = run(eye_cmd + ["slots"], env)
        step("eye slots shows the cycle", rc == 0 and NAME_A in out and NAME_B in out, repr(out[:200]))
        rc, out = run(eye_cmd + ["hop", "--set", NAME_A], env)
        step("eye hop --set", rc == 0 and "hop -> " + NAME_A in out, repr(out[:160]))
        rc, out = run(eye_cmd + ["hop"], env)
        step("eye hop moves along the cycle to the non-ASCII session", rc == 0 and "hop -> " + NAME_B in out,
             repr(out[:160]))
        # row 33's other verbs: pin, add, slot, rm, release (all edit the layout; none needs a workspace attached)
        rc, out = run(eye_cmd + ["pin", NAME_A], env)
        step("eye pin", rc == 0, out.strip()[:160])
        rc, out = run(eye_cmd + ["slots"], env)
        step("eye slots shows the pin", rc == 0 and any(l.split()[:4] == ["pane", "0", "pinned", "session"]
             and NAME_A in l for l in out.splitlines()), repr(out[:200]))
        cmd = ["--cmd", sys.executable, "-c", "pass", NAME_B]          # a non-ASCII argument, through the shim
        rc, out = run(eye_cmd + ["add", "probe-notes"] + cmd, env)
        step("eye add a command slot (with a non-ASCII argument)", rc == 0 and "probe-notes" in out, out.strip()[:160])
        rc, out = run(eye_cmd + ["slots"], env)
        step("eye slots lists the new slot and its non-ASCII argument intact",
             rc == 0 and "probe-notes" in out and NAME_B in out, repr(out[:240]))
        rc, out = run(eye_cmd + ["slot", "probe-notes", "--cmd", sys.executable, "-c", "pass", NAME_A], env)
        step("eye slot repoints it", rc == 0, out.strip()[:160])
        rc, out = run(eye_cmd + ["rm", "probe-notes"], env)
        step("eye rm", rc == 0, out.strip()[:160])
        rc, out = run(eye_cmd + ["slots"], env)
        step("the removed slot is gone and the pin stays", rc == 0 and "probe-notes" not in out and NAME_A in out,
             repr(out[:200]))
        rc, out = run(eye_cmd + ["release"], env)
        step("eye release with no workspace is a clean no-op", rc == 0, out.strip()[:160])
        # SPLIT PERCENTAGES: what share does the NEW pane get from `-l N%` and `-p N`? eye builds its workspace
        # with `-l N%` (tmux 3.1+, and psmux, where it is said to behave exactly as -p N and to hand N to the
        # pane being SPLIT, not the new one: the inversion eye applies to a stacked split). On tmux this is a
        # hard check; on nt it is recorded as a finding (the share is printed) and passes either way.
        def share(flag, value, axis, top):
            sess = "eyeprobe-split-%s" % flag.strip("-")
            run([tmux, "kill-session", "-t", "=" + sess], env)
            rc, out = run([tmux, "new-session", "-d", "-x", "200", "-y", "50", "-s", sess], env)
            if rc != 0:
                return None, out.strip()[:100]
            created.append(sess)
            split = ["split-window", "-h" if axis == "w" else "-v"] + (["-b"] if top else []) + \
                    ["-t", sess, flag, value]
            rc, out = run([tmux] + split, env)
            if rc != 0:
                return None, out.strip()[:100]
            rc, out = run([tmux, "list-panes", "-t", "=" + sess, "-F", "#{pane_index} #{pane_width} #{pane_height}"], env)
            rows = [l.split() for l in out.splitlines() if l.strip()]
            if len(rows) != 2:
                return None, "expected 2 panes, got %r" % out
            total = sum(int(r[1 if axis == "w" else 2]) for r in rows)
            new = rows[0 if top else 1]
            return round(100.0 * int(new[1 if axis == "w" else 2]) / total), ""
        results_share = {}
        for label, flag, value, axis, top in (("-h -l 25%", "-l", "25%", "w", False), ("-h -p 25", "-p", "25", "w", False),
                                               ("-b -v -l 25%", "-l", "25%", "h", True)):
            pct, why = share(flag, value, axis, top)
            results_share[label] = pct
            if flag == "-p":
                # -p is what eye emits only on tmux older than 3.1; tmux 3.4 REFUSES it in a window no client is
                # attached to ("size missing"), which is why eye builds with -l N%. Recorded, never a failure.
                print("INFO  split %s: %s" % (label, ("the new pane got %s%%" % pct) if pct is not None else "refused: " + why))
            elif os.name == "nt":
                print("INFO  split %s: the new pane got %s%% (a finding; tmux gives it 25%%)%s" % (label, pct, why))
            else:
                step("split %s gives the new pane about 25%% (got %s%%)" % (label, pct),
                     pct is not None and 20 <= pct <= 30, why or "outside 20..30")
        if os.name == "nt":
            ok = all(v is not None for k, v in results_share.items() if "-l" in k)
            step("psmux accepted the split spelling eye emits on psmux (-l N%)", ok,
                 "a refused spelling: %r" % results_share)
        # ROW 34: eye pick resolves `stem-sessions` through its `.cmd` shim. A real shim named stem-sessions.cmd
        # (and NO extensionless twin, so eye must take its .cmd fallback) is put first on PATH; it prints a
        # one-session index only when called with exactly `--json`. The session belongs to the pinned local
        # node, is in no tmux server, and has a pane class: so it appears only if eye found the shim, ran it
        # with its arguments, parsed the index, and carried the pane class into the state column.
        idx = os.path.join(scratch, "idx")
        os.makedirs(idx)
        marker, node_name = "eyeprobe-idx-only", "probe-node"   # <= 18 chars: pick_line clips a name there
        with open(os.path.join(scratch, "state", "runner-name"), "w", encoding="utf-8") as f:
            f.write(node_name + "\n")
        fake = os.path.join(idx, "fake_index.py")
        with open(fake, "w", encoding="utf-8") as f:
            f.write("import json, sys\n"
                    "if sys.argv[1:] != ['--json']:\n    sys.exit(2)\n"
                    "print(json.dumps({'schema': 'sessions-index/1', 'snoozed': [], 'sessions': [{'id': '%s/%s', "
                    "'name': '%s', 'runner': '%s', 'state': 'started', 'live': 'confirmed', 'pane': 'prompt-idle', "
                    "'project': '', 'source': 'bus', 'ts': 0, 'kind': ''}]}))\n" % (node_name, marker, marker, node_name))
        shimfile = os.path.join(idx, "stem-sessions.cmd")
        with open(shimfile, "w", encoding="utf-8", newline="") as f:
            if os.name == "nt":
                f.write('@echo off\r\n"%s" "%s" %%*\r\n' % (sys.executable, fake))
            else:
                f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, fake))
        if os.name != "nt":
            os.chmod(shimfile, 0o755)
        env_idx = dict(env, PATH=idx + os.pathsep + env["PATH"])
        via_cmd = shutil.which("stem-sessions.cmd", path=env_idx["PATH"])
        bare = shutil.which("stem-sessions", path=env_idx["PATH"])
        same = lambda a, b: bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
        # eye asks for "stem-sessions" then "stem-sessions.cmd". On POSIX only the .cmd name can match; on
        # Windows PATHEXT lets the bare name match the .cmd too. Either way what resolves must be OUR shim.
        ours = same(via_cmd, shimfile) and (bare is None if os.name != "nt" else (bare is None or same(bare, shimfile)))
        step("stem-sessions resolves to the probe's own shim and to nothing else on the PATH", ours,
             "stem-sessions=%r stem-sessions.cmd=%r, wanted only %r" % (bare, via_cmd, shimfile))
        if ours:
            for extra, what in (([], "eye pick --list-only"), (["--all"], "eye pick --list-only --all")):
                rc, out = run(eye_cmd + ["pick", "--list-only"] + extra, env_idx)
                row = [l.split() for l in out.splitlines() if l.split()[:1] == [marker]]
                step("%s lists the session only the .cmd shim knows, with its pane class" % what,
                     rc == 0 and bool(row) and "prompt-idle" in row[0] and node_name in row[0], repr(out[:240]))
        else:
            print("SKIP  eye pick is not run: it would use a stem-sessions that is not the probe's shim")
        layout = [os.path.join(dp, f) for dp, _, fs in os.walk(os.path.join(scratch, "state"))
                  for f in fs if f.endswith(".json") and "layout" in f]
        ok = False
        if layout:
            with open(layout[0], "rb") as f:
                raw = f.read()
            try:
                import json
                ok = NAME_B in json.dumps(json.loads(raw.decode("utf-8")), ensure_ascii=False) \
                    and not raw.startswith(b"\xef\xbb\xbf")
            except ValueError:
                ok = False
        step("the layout file is UTF-8 JSON (no BOM) and holds the non-ASCII name", ok,
             "no layout file under the scratch state" if not layout else "")
    finally:
        for name in created:
            run([tmux, "kill-session", "-t", "=" + name], env)
        after = watched()
        step("the watched server's other sessions are untouched (before == after)", after == before,
             "before %d session(s), after %d (names not printed); the set differs" % (len(before), len(after)))
        if private["ok"] and label:
            run([real_tmux, "-L", label, "kill-server"], env)   # only a server PROVEN to be ours: its own -L label
        if not keep:
            shutil.rmtree(scratch, ignore_errors=True)
    ok = all(results) and results
    print("eye_probe: %s (%d steps)" % ("PASS" if ok else "FAIL", len(results)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
