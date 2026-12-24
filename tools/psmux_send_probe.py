#!/usr/bin/env python3
"""psmux_send_probe.py: do the stem write tools reach the NAMED session when window and pane ids repeat? (WINDOWS.md row 19, tool level.)

    python3 tools/psmux_send_probe.py SCRATCH_DIR [--tmux PATH] [--unique-ids-ok]

The row 19 probes proved the ADDRESSING on a real psmux: `=SESSION:INDEX` and `=SESSION:INDEX.PANE` reach the named session's
own pane and a bare id does not. This proves the TOOLS that use it: `stem-send`, `stem-stop`, and stemd's queue (`/api/send`)
and key channel (`/api/press`), against several sessions that share `@1` and `%1`. Plan: katra/tasks/2026-11-29-job-plan-stem-send-to-two-sessions-on-a-private-psmux-after-the-lifts.md.

The fixture. Every session runs a stand-in process NAMED `claude` that paints one of brainstem's recorded pane fixtures (an idle
prompt, a working footer, a permission dialog), then reads its input in RAW mode and appends every character to a log file in
SCRATCH, and shows typed text in the composer when the fixture has a bare one. The receipt of a send is that file, not the pane: it
does not depend on how the terminal draws keystrokes.

    psprobe-a, psprobe-b    idle prompt        stem-send --no-daemon, and stemd /api/send
    psprobe-wa, psprobe-wb  working footer     stem-stop on wa: one Escape reaches wa only
    psprobe-h               idle prompt        its stand-in hides typed text: stem-send --no-daemon holds Enter, exit 3
    psprobe-da, psprobe-db  permission dialog  stemd /api/press key 1 on da: reaches da only
    psprobe-c               ONE window, TWO panes, neither reading as an agent (no usable single pane)

Steps (one PASS/FAIL line each): 1 the ids repeat (recorded; a server whose ids do not repeat stops here, exit 3, unless
`--unique-ids-ok`, the Linux dry run, which then expects the unique-id behaviour of tmux: no `target` on bus events); 2 stem-send;
3 stem-stop; 4 stemd queue and press; 5 no step sent to a bare id (read from a log of every send-keys the tmux shim saw);
6 the two-pane window is refused with nothing typed; 7 the CONTROL, recorded only: MARK_BARE typed at a bare pane id straight
through the shim; 8 the default server is unchanged and the scratch is removed.

THE HOUSE RULES (the same as tools/psmux_state_probe.py): the server is `-L <unique> -f NUL|/dev/null` behind a shim, PROVEN
private before any step (a session made through the flags is invisible to the unflagged binary) and `kill-server` runs only on
that label; the default server's session COUNT (never names) is printed before and after and must be equal; HOME, USERPROFILE,
CC_COCKPIT_STATE, GB_STATE, FABRIC_STATE, the bus are inside SCRATCH; STEM_CONTROL_PORT, TMUX, PSMUX_SESSION and
PSMUX_TARGET_SESSION are cleared; the scratch stemd is loopback on a free port and is stopped, as a tree, in `finally`.
The shim hops through a tiny Python logger (it records the arguments of every `send-keys`, then runs the real binary unchanged).
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "brainstem", "fixtures", "panes")
BIN = os.path.join(ROOT, "brainstem", "bin")
NT = os.name == "nt"
SESSIONS = (("psprobe-a", "prompt-idle-orchard"), ("psprobe-b", "prompt-idle-orchard"),
            ("psprobe-wa", "working-tool-call"), ("psprobe-wb", "working-tool-call"),
            ("psprobe-da", "dialog-trust-folder"), ("psprobe-db", "dialog-trust-folder"),
            ("psprobe-h", "prompt-idle-orchard"))
HIDES = "psprobe-h"         # its stand-in never shows what is typed

# the stand-in agent: paint the fixture, then log every raw character typed into it (one per line, its code point). Where the
# fixture has a bare composer the typed text shows there, as an agent's does: stem-send presses Enter only on text it can see.
AGENT = r'''import os, sys, time
fixture, log = sys.argv[1], sys.argv[2]
rows = open(fixture, encoding="utf-8").read().split("\n")
sys.stdout.write("\n".join(rows))
sys.stdout.flush()
bare = [i for i, r in enumerate(rows) if r.strip() == "\u276f"] if sys.argv[3:] != ["hide"] else []
line = ""
def record(ch):
    global line
    with open(log, "a", encoding="utf-8") as f:
        f.write("%d\n" % ord(ch))
    if not bare or not (ch.isprintable() or ch == "\r"):
        return
    line = "" if ch == "\r" else line + ch
    shown = rows[:bare[-1]] + ["\u276f " + line] + rows[bare[-1] + 1:]
    sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(shown))
    sys.stdout.flush()
if sys.platform == "win32":
    import msvcrt
    os.system("")            # turns escape sequences on in a Windows console
    while True:
        record(msvcrt.getwch())
else:
    import termios, tty
    fd = sys.stdin.fileno()
    tty.setraw(fd)
    while True:
        data = sys.stdin.buffer.read1(64) if hasattr(sys.stdin.buffer, "read1") else sys.stdin.buffer.read(1)
        if not data:
            time.sleep(100000)
        for ch in data.decode("utf-8", "replace"):
            record(ch)
'''
# the shim's logger: append the argv of every send-keys to a file, then run the real binary unchanged
HOP = r'''import json, subprocess, sys
real_and_flags_len = int(sys.argv[1])
cmd, args = sys.argv[2:2 + real_and_flags_len], sys.argv[2 + real_and_flags_len:]
if "send-keys" in args:
    with open(sys.argv[0] + ".log", "a", encoding="utf-8") as f:
        f.write(json.dumps(args) + "\n")
sys.exit(subprocess.call(cmd + args))
'''


def run(argv, env, timeout=60):
    p = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http(port, path, body=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data,
                                 headers={"Content-Type": "application/json", "X-Stem-Client": "console"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return None, ""


def stop_tree(p):
    if p.poll() is not None:
        return
    try:
        if NT:
            tk = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe")
            subprocess.run([tk, "/F", "/T", "/PID", str(p.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        else:
            os.killpg(p.pid, 15)
    except (OSError, subprocess.SubprocessError):
        p.kill()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def main(argv):
    args = argv[:]
    real = None
    unique_ok = "--unique-ids-ok" in args
    if unique_ok:
        args.remove("--unique-ids-ok")
    if "--tmux" in args:
        i = args.index("--tmux")
        real = args[i + 1]
        del args[i:i + 2]
    if len(args) != 1:
        sys.stderr.write(__doc__)
        return 2
    scratch = os.path.abspath(args[0])
    if os.path.exists(scratch):
        sys.stderr.write("psmux_send_probe: %s exists; give a path that does not\n" % scratch)
        return 2
    real = real or shutil.which("tmux") or shutil.which("tmux.exe")
    if not real:
        sys.stderr.write("psmux_send_probe: no tmux (psmux) found; pass --tmux PATH\n")
        return 2
    for d in ("bin", "home", "state", "logs"):
        os.makedirs(os.path.join(scratch, d))
    label = "psprobe-%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])
    env = dict(os.environ)
    env.pop("TMUX", None)            # never reach a live tmux through an inherited $TMUX
    for k in ("TMUX_PANE", "PSMUX_SESSION", "PSMUX_TARGET_SESSION", "STEM_CONTROL_PORT", "GB_BUS", "FABRIC_BUS"):
        env.pop(k, None)
    st = os.path.join(scratch, "state")
    env.update(HOME=os.path.join(scratch, "home"), USERPROFILE=os.path.join(scratch, "home"), TMUX_TMPDIR=scratch,
               CC_COCKPIT_STATE=st, GB_STATE=st, FABRIC_STATE=st, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    shim = os.path.join(scratch, "bin", "tmux.cmd" if NT else "tmux")
    hop = os.path.join(scratch, "bin", "tmuxhop.py")
    sendlog = hop + ".log"
    with open(hop, "w", encoding="utf-8") as f:
        f.write(HOP)
    results, created = [], []
    state = {"default_before": None, "private": False, "stemd": None}

    def step(name, ok, detail=""):
        results.append(bool(ok))
        print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + detail) if detail and not ok else ""))

    def write_shim(flags):
        pre = [real] + flags.split()
        if NT:
            text = '@echo off\r\n"%s" "%s" %d %s %%*\r\n' % (sys.executable, hop, len(pre),
                                                         " ".join('"%s"' % p for p in pre))
        else:
            text = '#!/bin/sh\nexec "%s" "%s" %d %s "$@"\n' % (sys.executable, hop, len(pre),
                                                            " ".join('"%s"' % p for p in pre))
        with open(shim, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        if not NT:
            os.chmod(shim, 0o755)

    def tm(*a):
        return run([shim] + list(a), env)

    def sessions(binary, extra=()):
        rc, out = run([binary] + list(extra) + ["list-sessions", "-F", "#{session_name}"], env)
        return sorted(x.strip() for x in out.splitlines() if x.strip()) if rc == 0 else []

    def typed(sess):
        """What the stand-in of this session received, as text (one code point per log line)."""
        path = os.path.join(scratch, "logs", sess + ".txt")
        try:
            return "".join(chr(int(x)) for x in open(path, encoding="utf-8").read().split())
        except (OSError, ValueError):
            return ""

    def wait_typed(sess, needle, secs=30):
        end = time.time() + secs
        while time.time() < end:
            if needle in typed(sess):
                return True
            time.sleep(0.5)
        return False

    def sends():
        try:
            return [json.loads(l) for l in open(sendlog, encoding="utf-8").read().splitlines() if l.strip()]
        except (OSError, ValueError):
            return []

    def bus():
        try:
            return [json.loads(l) for l in open(os.path.join(st, "events.jsonl"), encoding="utf-8")
                    if l.strip().startswith("{")]
        except (OSError, ValueError):
            return []

    def stem(tool, *a, timeout=90):
        return run([sys.executable, os.path.join(BIN, tool)] + list(a), env, timeout=timeout)

    qualified = re.compile(r"^=psprobe-[a-z]+:\d+(\.\d+)?$")
    try:
        rc, ver = run([real, "-V"], env)
        print("tmux:  %s  (%s)" % (real, ver.strip()))
        sha = run(["git", "-C", ROOT, "rev-parse", "HEAD"], env)[1].strip()
        print("gb sha: %s" % sha)
        state["default_before"] = sessions(real)
        print("the default server's session COUNT before (untouched, listed only; names are not printed): %d"
              % len(state["default_before"]))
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
        in_default = "psprobe-flagcheck" in sessions(real)
        private_empty = sessions(shim) == ["psprobe-flagcheck"] and not in_default
        step("the private server holds only our session and the default server cannot see it", private_empty,
             "through the shim %s; the default server %s it" % (sessions(shim), "SEES" if in_default else "does not see"))
        if not private_empty:
            return 1
        state["private"] = True
        env["COCKPIT_TMUX"] = shim

        # the stand-in agent, a process NAMED claude
        stand = os.path.join(scratch, "bin", "claude.exe" if NT else "claude")
        agent_py = os.path.join(scratch, "bin", "agent.py")
        with open(agent_py, "w", encoding="utf-8") as f:
            f.write(AGENT)
        py = sys.executable
        try:
            if NT:
                shutil.copy(sys.executable, stand)
                py = stand if run([stand, "-c", "print(1)"], env)[0] == 0 else sys.executable
            else:
                os.symlink(sys.executable, stand)
                py = stand
        except OSError as exc:
            print("stand-in agent process: none (%s)" % exc)
        print("stand-in agent process: %s" % os.path.basename(py))

        def agent_cmd(fx, name):
            return '"%s" "%s" "%s" "%s"%s' % (py, agent_py, os.path.join(FIX, fx + ".txt"),
                                              os.path.join(scratch, "logs", name + ".txt"), " hide" if name == HIDES else "")
        for name, fx in SESSIONS:
            rc, out = tm("new-session", "-d", "-s", name, "-x", "160", "-y", "50", agent_cmd(fx, name))
            step("create %s" % name, rc == 0, out.strip()[:160])
            if rc == 0:
                created.append(name)
        # psprobe-c: one window, two panes, neither an agent (a plain python that logs its input)
        plain = '"%s" "%s" "%s" "%s"' % (sys.executable, agent_py, os.path.join(FIX, "never-started-shell.txt"),
                                         os.path.join(scratch, "logs", "psprobe-c.txt"))
        rc, out = tm("new-session", "-d", "-s", "psprobe-c", "-x", "160", "-y", "50", plain)
        rc2, out2 = tm("split-window", "-t", "=psprobe-c:", plain)
        step("create psprobe-c with two panes", rc == 0 and rc2 == 0, (out + out2).strip()[:160])
        if rc == 0:
            created.append("psprobe-c")
        time.sleep(4)

        # 1. the ids repeat
        wl = tm("list-windows", "-a", "-F", "#{session_name} #{window_index} #{window_id}")[1]
        pl = tm("list-panes", "-a", "-F", "#{session_name} #{window_id} #{pane_id} #{pane_index}")[1]
        mine = [l.split() for l in wl.splitlines() if l.startswith("psprobe-") and len(l.split()) >= 3]
        pmine = [l.split() for l in pl.splitlines() if l.startswith("psprobe-") and len(l.split()) >= 4]
        wids = [r[2] for r in mine]
        pids = [r[2] for r in pmine]
        collide = len(wids) != len(set(wids)) or len(pids) != len(set(pids))
        print("ID FACTS list-windows -a: %s" % "; ".join(" ".join(r) for r in mine))
        print("ID FACTS list-panes -a: %s" % "; ".join(" ".join(r) for r in pmine))
        print("ID FACTS window_id repeats across sessions: %s; pane_id repeats across sessions: %s"
              % (len(wids) != len(set(wids)), len(pids) != len(set(pids))))
        print("%s  1. the ids repeat across sessions (recorded)" % ("INFO" if collide else "INFO NO"))
        if not collide and not unique_ok:
            print("psmux_send_probe: the ids do NOT repeat on this server, so nothing below is a collision test; stopping "
                  "(--unique-ids-ok runs the Linux dry run with the unique-id expectations)")
            return 3
        expect_target = collide

        def event_for(needle):
            """The newest bus event whose text mentions needle."""
            hits = [e for e in bus() if needle in json.dumps(e)]
            return hits[-1] if hits else None

        def target_ok(ev):
            if ev is None:
                return False
            has = bool(ev.get("target"))
            return (has and qualified.match(ev["target"]) is not None) if expect_target else not has

        # 2. stem-send --no-daemon to each of two sessions
        for sess, mark in (("psprobe-a", "MARK_A"), ("psprobe-b", "MARK_B")):
            enters = {o: typed(o).count("\r") for o, _fx in SESSIONS if o != sess}
            rc, out = stem("stem-send", "--no-daemon", sess, mark)
            landed = wait_typed(sess, mark + "\r", 15)      # the text AND its Enter
            others = [o for o in enters if mark in typed(o) or typed(o).count("\r") != enters[o]]
            ev = event_for(mark)
            step("2. stem-send --no-daemon %s: %s and Enter typed there and nowhere else; target on the bus: %s"
                 % (sess, mark, (ev or {}).get("target", "none")), rc == 0 and landed and not others and target_ok(ev),
                 "rc %s, landed %s, also in %s, event %s; output %r" % (rc, landed, others, ev, out[-200:]))

        # 2. the hold: text that never shows in the composer gets no Enter
        rc, out = stem("stem-send", "--no-daemon", HIDES, "MARK_H")
        landed = wait_typed(HIDES, "MARK_H", 15)
        time.sleep(1)
        ev = event_for("MARK_H") or {}
        step("2. stem-send --no-daemon %s, whose composer never shows the text: exit 3, MARK_H typed, no Enter" % HIDES,
             rc == 3 and landed and "\r" not in typed(HIDES) and ev.get("state") == "send-unsubmitted"
             and ev.get("enter_withheld") is True,
             "rc %s, typed %r, event %s; output %r" % (rc, typed(HIDES), ev, out[-200:]))

        # 3. stem-stop on psprobe-wa: one Escape, to wa only
        rc, out = stem("stem-stop", "--why", "psmux send probe", "psprobe-wa")
        wa, wb = typed("psprobe-wa"), typed("psprobe-wb")
        ev = event_for("esc pressed")
        step("3. stem-stop psprobe-wa: one Escape reached psprobe-wa (%d) and psprobe-wb got none (%d); target: %s"
             % (wa.count("\x1b"), wb.count("\x1b"), (ev or {}).get("target", "none")),
             wa.count("\x1b") == 1 and wb.count("\x1b") == 0 and target_ok(ev),
             "rc %s, output %r, event %s" % (rc, out[-300:], ev))

        # 4. through a scratch stemd: the queue and the human key channel
        port = free_port()
        slog = open(os.path.join(scratch, "stemd.log"), "wb")
        kw = {"start_new_session": True} if not NT else {}
        denv = dict(env)
        p = subprocess.Popen([sys.executable, os.path.join(BIN, "stemd"), "--port", str(port)], env=denv, cwd=scratch,
                             stdin=subprocess.DEVNULL, stdout=slog, stderr=subprocess.STDOUT, **kw)
        state["stemd"] = p
        up = False
        for _ in range(150):
            if p.poll() is not None:
                break
            if http(port, "/api/health", timeout=2)[0] == 200:
                up = True
                break
            time.sleep(0.2)
        step("4. a scratch stemd comes up on 127.0.0.1:%d" % port, up, "exit %r; log tail %r"
             % (p.poll(), open(os.path.join(scratch, "stemd.log"), "rb").read()[-300:]))
        if up:
            s1, b1 = http(port, "/api/send", {"session": "psprobe-a", "text": "MARK_A2"})
            landed = wait_typed("psprobe-a", "MARK_A2", 40)
            others = [o for o, _fx in SESSIONS if o != "psprobe-a" and "MARK_A2" in typed(o)]
            step("4. stemd /api/send psprobe-a MARK_A2: typed in psprobe-a only (HTTP %s)" % s1,
                 s1 == 200 and landed and not others, "landed %s, also in %s, reply %r" % (landed, others, b1[:200]))
            s2, b2 = http(port, "/api/press", {"session": "psprobe-da", "key": "1"})
            time.sleep(2)
            da, db = typed("psprobe-da"), typed("psprobe-db")
            step("4. stemd /api/press psprobe-da key 1: reached psprobe-da (%d) and not psprobe-db (%d) (HTTP %s)"
                 % (da.count("1"), db.count("1"), s2), s2 == 200 and da.count("1") == 1 and db.count("1") == 0,
                 "reply %r" % b2[:200])
            for needle in ("MARK_A2", "pressed"):
                ev = event_for(needle)
                print("INFO  bus event mentioning %r: target %s" % (needle, (ev or {}).get("target", "none") if ev else "no event"))
        stop_tree(p)
        state["stemd"] = None

        # 5. no step above sent to a bare id
        bare = re.compile(r"^[@%]\d+$")
        targets = []
        for a in sends():
            if "-t" in a and a.index("-t") + 1 < len(a):
                targets.append(a[a.index("-t") + 1])
        bares = [t for t in targets if bare.match(t)]
        print("INFO  every send-keys target the shim saw (%d): %s" % (len(targets), sorted(set(targets))))
        if collide:
            step("5. no step sent keys to a bare @N/%%N id (%d send-keys seen)" % len(targets), targets and not bares,
                 "bare targets: %s" % bares)
        else:
            print("INFO  5. unique ids (tmux): bare ids are expected here (%d of %d)" % (len(bares), len(targets)))

        # 6. the two-pane window is refused, with nothing typed
        before = typed("psprobe-c")
        rc, out = stem("stem-send", "--no-daemon", "psprobe-c", "MARK_C")
        time.sleep(1)
        if collide:
            step("6. stem-send --no-daemon psprobe-c (one window, two panes) is refused and nothing was typed",
                 rc == 2 and "MARK_C" not in typed("psprobe-c"), "rc %s, typed %r, output %r"
                 % (rc, typed("psprobe-c")[len(before):], out[-300:]))
        else:
            print("INFO  6. unique ids (tmux): rc %s, MARK_C typed: %s (the window refusal is for repeating ids only)"
                  % (rc, "MARK_C" in typed("psprobe-c")))

        # 7. the CONTROL, recorded only: a marker at the bare pane id, straight through the shim
        row = next((r for r in pmine if r[0] == "psprobe-a"), None)
        if row:
            tm("send-keys", "-t", row[2], "-l", "MARK_BARE")
            time.sleep(1)
            where = [o for o, _fx in SESSIONS if "MARK_BARE" in typed(o)]
            print("INFO  7. CONTROL: MARK_BARE typed at bare %s (psprobe-a's pane id) landed in %s" % (row[2], where or "nowhere"))
    finally:
        if state["stemd"] is not None:
            stop_tree(state["stemd"])
        for name in created:
            tm("kill-session", "-t", "=" + name)
        if state["private"]:
            run([real, "-L", label, "kill-server"], env)
        else:
            print("kill-server NOT run: the server was not proven private (our sessions were removed by name)")
        if state["default_before"] is not None:
            after = sessions(real)
            step("8. the default server's sessions are unchanged (before == after)", after == state["default_before"],
                 "before %d session(s), after %d (names not printed); the set differs" % (len(state["default_before"]), len(after)))
        shutil.rmtree(scratch, ignore_errors=True)
    ok = bool(results) and all(results)
    print("psmux_send_probe: %s (%d steps)" % ("PASS" if ok else "FAIL", len(results)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
