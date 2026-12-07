#!/usr/bin/env python3
"""tools/h1_send_win.py [N]: rubric row H1 / WINDOWS.md row 20, as a job a maintainer runs on a Windows host.

    python tools\\h1_send_win.py 20                    (psmux on PATH; or --tmux C:\\path\\to\\psmux.exe)
    python tools/h1_send_win.py 3 --tmux tmux          a dry run on Linux or macOS, real tmux

"stem-send delivers a 4 kB prompt byte-exact and submitted, N of N", the Python twin of
tools/h1_send_bench.sh, which needs bash, termios and exec -a and so cannot run on Windows.

EVERYTHING IS SCRATCH, and nothing can reach a real session (the house rules, a maintainer 2026-11-28):
  * a PRIVATE psmux/tmux server: every call goes through a wrapper (`<tmux> -L <unique>`; `-f <null>`
    on POSIX), reached by stemd through $COCKPIT_TMUX; TMUX/TMUX_PANE are unset and TMUX_TMPDIR,
    HOME/USERPROFILE and CC_COCKPIT_STATE point into scratch;
  * THE ISOLATION IS PROBED, not assumed. psmux's -L is not documented to me: right after the pane starts,
    the job asks the DEFAULT server (no -L) for its sessions. If the scratch session is there, the
    flag was ignored and the job is NOT private: it kills only the session it created (never
    kill-server on the default socket) and exits 3 without sending anything;
  * the pane runs tools/h1_fake_composer_win.py (msvcrt) under a copy of python named claude(.exe), so
    the pane's command is `claude` and stemd treats it as an agent. On POSIX the same copy runs the
    POSIX composer (tools/h1_fake_composer.py).
  * stemd runs with --no-http --no-nudge --no-watch and a scratch STEM_CONTROL_PORT (the tcp transport).

For run k it builds a distinct 4096-byte UTF-8 prompt (several lines, multi-byte characters), sends it
with `stem-send --wait` through stemd's queue and checks: stem-send exited 0, sub-<k>.bin exists, it
is byte-identical to the prompt, there is no sub-<k+1>.bin (no second Enter) and control.log is empty.
stemd spaces sends to one pane by 4.5 s, so N=20 takes about two minutes.

Exit 0 only when every run is byte-exact AND submitted. 2: could not set up (nothing measured).
3: the server was not private (nothing sent). H1_KEEP=1 keeps the scratch directory; H1_TMP picks its
parent (keep it short).
"""
import argparse
import os
import random
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BIN = os.path.join(ROOT, "bin")
NT = os.name == "nt"
SESSION = "h1bench"


def make_prompt(k):
    """Exactly 4096 bytes of UTF-8: several lines, multi-byte characters, no edge whitespace (stem-send
    strips it), no token starting with "--", no row starting with a prompt glyph or a box rule."""
    head, tail = "H1 bench run %02d: begin." % k, "H1 bench run %02d: end." % k
    words = ("café naïve über résumé — the quick brown fox jumps over the lazy dog; 0123456789 "
             "(parens) [brackets] {braces} 'quotes' \"double\" path/to/file.py:42 a+b=c 50% #hash "
             "@at ~tilde ^caret &amp |pipe").split()
    out, i, line = [head], 0, []
    while True:
        line.append(words[i % len(words)])
        i += 1
        if len(line) == 12:
            out.append(" ".join(line))
            line = []
        body = "\n".join(out + ([" ".join(line)] if line else []) + [tail])
        if len(body.encode("utf-8")) >= 4096 - 40:
            break
    body = "\n".join(out + ([" ".join(line)] if line else []))
    pad = 4096 - len((body + "\n" + tail).encode("utf-8")) - 1
    body = body + "\n" + "z" * pad + " " + tail
    raw = body.encode("utf-8")
    assert len(raw) == 4096 and body == body.strip(), len(raw)
    return raw


def run(cmd, env, timeout=60, **kw):
    return subprocess.run(cmd, env=env, capture_output=True, timeout=timeout, **kw)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("n", nargs="?", type=int, default=int(os.environ.get("H1_N", "20")))
    ap.add_argument("--tmux", default=None, help="psmux or tmux (default: psmux, then tmux, on PATH)")
    a = ap.parse_args(argv)
    tmux = a.tmux or shutil.which("psmux") or shutil.which("tmux")
    tmux = shutil.which(tmux) if tmux and not os.path.isabs(tmux) else tmux
    if not tmux or not os.path.exists(tmux):
        print("h1_send_win: no psmux or tmux found; nothing measured")
        return 2
    base = os.environ.get("H1_TMP") or ("C:\\Windows\\Temp" if NT and os.path.isdir("C:\\Windows\\Temp") else "/tmp")
    work = tempfile.mkdtemp(prefix="h1w.", dir=base)
    state, subs, wbin = (os.path.join(work, d) for d in ("state", "subs", "bin"))
    for d in (state, subs, wbin, os.path.join(work, "home"), os.path.join(work, "tmuxdir"), os.path.join(work, "runs")):
        os.makedirs(d, exist_ok=True)
    sock = "h1w-%d-%d" % (os.getpid(), random.randint(1000, 9999))
    # the wrapper stemd reaches tmux through (COCKPIT_TMUX): every call is on the private server
    if NT:
        wrapper = os.path.join(work, "tmux.cmd")
        with open(wrapper, "w") as f:
            f.write('@echo off\r\n"%s" -L %s %%*\r\n' % (tmux, sock))
    else:
        wrapper = os.path.join(work, "tmux")
        with open(wrapper, "w") as f:
            f.write('#!/bin/sh\nexec %s -L %s -f /dev/null "$@"\n' % (shlex.quote(tmux), sock))
        os.chmod(wrapper, 0o755)
    env = {k: v for k, v in os.environ.items() if k not in
           ("TMUX", "TMUX_PANE", "GB_BUS", "FABRIC_BUS", "GB_STATE", "FABRIC_STATE")}
    env.update(COCKPIT_TMUX=wrapper, CC_COCKPIT_STATE=state, HOME=os.path.join(work, "home"),
               TMUX_TMPDIR=os.path.join(work, "tmuxdir"),
               STEM_CONTROL_PORT=str(random.randint(20000, 49999)), PYTHONIOENCODING="utf-8")
    if NT:
        env["USERPROFILE"] = env["HOME"]
    stemd = None
    created = False
    code = 2

    def cleanup():
        if stemd is not None:
            stemd.terminate()
            try:
                stemd.wait(10)
            except subprocess.TimeoutExpired:
                stemd.kill()
        if created:                                    # the PRIVATE server only, through the wrapper
            run([wrapper, "kill-server"], env, timeout=20)
        if os.environ.get("H1_KEEP") == "1":
            print("h1_send_win: scratch kept at %s" % work)
        else:
            shutil.rmtree(work, ignore_errors=True)
    try:
        # the composer pane: a copy of python named claude(.exe), so the pane's command is `claude`
        exe = os.path.join(wbin, "claude.exe" if NT else "claude")
        shutil.copy(sys.executable, exe)
        composer = os.path.join(HERE, "h1_fake_composer_win.py" if NT else "h1_fake_composer.py")
        quote = subprocess.list2cmdline if NT else (lambda parts: " ".join(shlex.quote(p) for p in parts))
        pane_cmd = quote([exe, "-I", composer, subs]) if not NT else quote([exe, composer, subs])
        r = run([wrapper, "new-session", "-d", "-s", SESSION, "-x", "220", "-y", "60", pane_cmd], env)
        if r.returncode != 0:
            print("h1_send_win: could not start the private server: %s" % r.stderr.decode("utf-8", "replace")[:200])
            return 2
        created = True
        # THE ISOLATION PROBE: ask the DEFAULT server (no -L) for its sessions. Ours must not be there.
        probe = run([tmux, "list-sessions", "-F", "#{session_name}"], env)
        seen = probe.stdout.decode("utf-8", "replace").split()
        if SESSION in seen:
            print("h1_send_win: THE SERVER IS NOT PRIVATE: %s ignored -L (the default server lists %s)."
                  % (os.path.basename(tmux), SESSION))
            run([wrapper, "kill-session", "-t", SESSION], env)      # only what we created
            created = False
            return 3
        print("isolation: the default server does not list %s (private: ok)" % SESSION)
        cmd = ""
        for _ in range(50):
            r = run([wrapper, "display-message", "-p", "-t", SESSION, "#{pane_current_command}"], env)
            cmd = r.stdout.decode("utf-8", "replace").strip()
            if cmd.lower().replace(".exe", "") == "claude":
                break
            time.sleep(0.1)
        if cmd.lower().replace(".exe", "") != "claude":
            print("h1_send_win: the pane reports %r, not claude; stemd would not treat it as an agent" % cmd)
            return 2
        stemd = subprocess.Popen([sys.executable, os.path.join(BIN, "stemd"), "--no-http", "--no-nudge", "--no-watch"],
                                 env=env, stdout=open(os.path.join(work, "stemd.log"), "w"),
                                 stderr=subprocess.STDOUT)
        up = False
        for _ in range(100):
            if run([sys.executable, os.path.join(BIN, "stemd"), "--status"], env).returncode == 0:
                up = True
                break
            if stemd.poll() is not None:
                break
            time.sleep(0.1)
        if not up:
            print("h1_send_win: scratch stemd did not come up; its log:")
            print("".join("    " + l for l in open(os.path.join(work, "stemd.log"), errors="replace").readlines()[-20:]))
            return 2
        exact = submitted = 0
        for k in range(1, a.n + 1):
            raw = make_prompt(k)
            p = os.path.join(work, "runs", "prompt-%d.bin" % k)
            with open(p, "wb") as f:
                f.write(raw)
            r = run([sys.executable, os.path.join(BIN, "stem-send"), "--wait", "--wait-secs", "120", SESSION,
                     raw.decode("utf-8")], env, timeout=180)
            time.sleep(0.5)
            sub = os.path.join(subs, "sub-%d.bin" % k)
            is_sub = os.path.exists(sub)
            got = open(sub, "rb").read() if is_sub else b""
            is_exact = is_sub and got == raw
            ctl = os.path.join(subs, "control.log")
            extra = os.path.exists(os.path.join(subs, "sub-%d.bin" % (k + 1))) or \
                (os.path.exists(ctl) and os.path.getsize(ctl) > 0)
            ok = r.returncode == 0 and is_sub and is_exact and not extra
            submitted += is_sub
            exact += ok
            print("run %2d: stem-send rc %d, submitted %s, %s bytes received, byte-exact %s%s"
                  % (k, r.returncode, "yes" if is_sub else "NO", len(got) if is_sub else "-",
                     "yes" if is_exact else "NO", ", EXTRA input reached the composer" if extra else ""))
            if not ok:
                for l in r.stdout.decode("utf-8", "replace").splitlines()[-4:] + \
                        r.stderr.decode("utf-8", "replace").splitlines()[-4:]:
                    print("    | " + l[:240])
        print("H1 on %s: %d/%d byte-exact (submitted %d/%d)" % ("Windows" if NT else "this host (dry run)",
                                                               exact, a.n, submitted, a.n))
        code = 0 if exact == a.n else 1
        return code
    finally:
        cleanup()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
