#!/usr/bin/env python3
"""h1_remote_real_check.py RUNDIR [N]: H1's remote half over the REAL federation, on one machine (two loopback addresses).

brainstem/tools/h1_remote_bench.sh measures the remote send with a file relay standing in for the mirror. This runs the same thing
through the real path, on tools/keystrokes.py's two-machine rig (A the conductor, B a runner: two gbd, two stemd, the real mirror and
the real runner tail, per-node credentials and bearer=lan-http, the README's pairing):

  A: `stem-send --host bnode --wait`  ->  A's stemd writes send-requested  ->  B's gbd (the runner tail) takes it in  [intake]
  B: its stemd reads the line, checks its allow file, enqueues, types it into a fake composer pane, writes the verdict as an outcome
  B's outcome line -> A's conductor mirror -> A's bus  ->  A's `--wait` exits 0 only on it

Setup it does itself, on B only: `remote-send-intake` (the runner's switch, OFF by default) and `send-hosts` naming the conductor
and the one target session (`anode h1target`: since remote-send sha #1 a bare host allows nothing).
For N distinct 4096-byte multi-byte prompts it requires exit 0, a byte-identical submission at the composer and no second Enter. Then
the negatives on the real path: a sender not in send-hosts is refused with the target's reason code `host-not-allowed` (exit 2),
and with the intake switch off the target refuses it `switched-off` (exit 2, nothing typed). The end-to-end seconds per send are printed: this is the real mirror's delay.

RUNDIR must be short, must not exist, and is deleted. Nothing here touches a real session: every process runs in scratch states on a
private tmux server (the rig's own shims), and nothing is killed but the rig's own processes.
usage: python3 tools/h1_remote_real_check.py /tmp/h1rr [N]       exit 0 = every check passed
"""
import os
import shutil
import subprocess
import sys
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import keystrokes as k  # noqa: E402

ROOT = k.ROOT
COMPOSER = os.path.join(ROOT, "brainstem", "tools", "h1_fake_composer.py")


SESSION_WAIT = 300      # seconds for the target session to appear on B
REFUSED_MARK = "remote send refused: "


def refusal_code(r):
    """The target's reason code from a refused `stem-send --host` (its stderr ends `...: remote send refused: <code>`), or "" when
    the send was not refused that way. A negative compares it for EQUALITY with the one code it expects, so any other refusal
    (session-not-allowed, unsigned, a timeout's exit 3) fails the check."""
    tail = (r.stderr or "").strip().splitlines()[-1:] or [""]
    return tail[0].rsplit(REFUSED_MARK, 1)[1].strip() if REFUSED_MARK in tail[0] else ""


def diagnose(run, name):
    """What the placement and the runner saw, printed when the target session never showed on B: B's stem-status as it stands,
    A's federation row, the session's bus lines on both machines, B's tmux sessions and the tail of both gbd logs."""
    def show(title, text):
        print("--- %s ---" % title)
        print((text or "(nothing)").rstrip()[-2500:])
    show("B stem-status", k.on(run, "B", "stem-status").stdout)
    show("B stem-status --why", k.on(run, "B", "stem-status", "--why").stdout)
    sess, why = k.federation_row(run, name)
    show("A's /api/federation row for %s" % name, repr(sess) if sess is not None else why)
    for m in "AB":
        rows = [e for e in k.bus_m(run, m) if name in str(e.get("session", "")) or name in str(e.get("msg", ""))]
        show("%s's bus, lines about %s (last 8)" % (m, name),
             "\n".join("%s %s %s" % (e.get("state"), e.get("source"), str(e.get("msg") or e.get("sess") or "")[:160]) for e in rows[-8:]))
    show("B's tmux sessions", k.on(run, "B", "tmux", "ls").stdout + k.on(run, "B", "tmux", "ls").stderr)
    for m in "AB":
        try:
            show("gbd-%s.log (tail)" % m, "".join(open(os.path.join(run, "gbd-%s.log" % m), encoding="utf-8", errors="replace").readlines()[-15:]))
        except OSError as exc:
            show("gbd-%s.log" % m, str(exc))


def make_prompt(i):
    head = "H1 real-rig run %02d: begin." % i
    tail = "H1 real-rig run %02d: end." % i
    words = ("café naïve über résumé — the quick brown fox jumps over the lazy dog; 0123456789 (parens) "
             "[brackets] {braces} 'quotes' path/to/file.py:42 a+b=c 50% #hash @at ~tilde ^caret |pipe").split()
    out, j, line = [head], 0, []
    while True:
        line.append(words[j % len(words)])
        j += 1
        if len(line) == 12:
            out.append(" ".join(line))
            line = []
        body = "\n".join(out + ([" ".join(line)] if line else []) + [tail])
        if len(body.encode("utf-8")) >= 4096 - 40:
            break
    body = "\n".join(out + ([" ".join(line)] if line else []))
    pad = 4096 - len((body + "\n" + tail).encode("utf-8")) - 1
    return (body + "\n" + "z" * pad + " " + tail).encode("utf-8")


#: The two format characters the target's cleaning KEEPS: brainstem/docs/REMOTE-SEND.md:125-126 ("Floors no configuration can
#: lower", the text's cleaning line): "the two joiners ZWNJ U+200C and ZWJ U+200D are text and are kept", as
#: _stem_remote_send.JOINERS and _no_format_chars do. Every other Cf character is removed.
JOINERS = "\u200c\u200d"


def expected_submission(prompt):
    """What the target's composer must receive for `prompt`, byte for byte. brainstem/docs/REMOTE-SEND.md's refusal table: "after
    cleaning (no ESC, CR/LF/TAB/U+2028/U+2029 become a space, no other control byte, no Unicode format character)", the joiners
    excepted (JOINERS). The prompt's lines are joined with LF, so each LF becomes one space.

    HARD GUARD, step for step against _stem_remote_send.clean: ESC sequences removed (_ESC_SEQ); a run of CR/LF/TAB/VT/FF/U+2028/
    U+2029 becomes ONE space (_SPACE); any other C0, DEL or C1 removed (_CONTROL); every Cf but the joiners removed
    (_no_format_chars); runs of ASCII spaces folded; then str.strip(), which trims Unicode white space too (U+00A0, U+3000, ...).
    So the prompt may hold none of: ESC, CR, TAB, VT, FF, U+2028, U+2029, any other Cc, any Cf but ZWNJ/ZWJ; and after its LFs
    become spaces, no run of ASCII spaces and no leading or trailing white space by str.strip(). A later change to make_prompt
    that the cleaning would alter raises here instead of silently masking a real mismatch."""
    text = prompt.decode("utf-8")
    for ch in text:
        if ch == "\n":
            continue
        cat = unicodedata.category(ch)
        if ch in "\r\t\v\f\u2028\u2029\x1b" or cat == "Cc" or (cat == "Cf" and ch not in JOINERS):
            raise AssertionError("make_prompt holds U+%04X, which the target's cleaning changes" % ord(ch))
    joined = text.replace("\n", " ")
    if "  " in joined:
        raise AssertionError("make_prompt's text would have a run of spaces folded by the target's cleaning")
    if joined != joined.strip():
        raise AssertionError("make_prompt's text has leading or trailing white space (str.strip, Unicode included) that the "
                             "target's cleaning trims")
    return joined.encode("utf-8")


def main(argv):
    if not 1 <= len(argv) <= 2:
        sys.stderr.write(__doc__)
        return 2
    run = os.path.abspath(argv[0])
    n = int(argv[1]) if len(argv) == 2 else 5
    if os.path.exists(run):
        sys.stderr.write("h1_remote_real_check: %s exists; give a path that does not\n" % run)
        return 2
    k.CONFIG["legacy"] = False          # the README's pairing: per-node credentials ...
    k.CONFIG["bearer_label"] = True     # ... and bearer=lan-http on the runners line
    fails = []

    def check(name, ok, detail=""):
        print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + str(detail)[:400]) if detail and not ok else ""))
        if not ok:
            fails.append(name)
    procs, notes = k.build_remote(run)
    try:
        if notes is None:
            print("h1_remote_real_check: the two-machine rig did not come up (see %s)" % run)
            return 1
        subs = os.path.join(run, "subs")
        os.makedirs(subs)
        st_b = os.path.join(run, "B")
        # the target's side, by the operator's own files: the intake switch and the allow file (the conductor's name, as B knows it)
        open(os.path.join(st_b, "remote-send-intake"), "w").close()
        hosts = os.path.join(st_b, "send-hosts")
        # the documented format, brainstem/docs/REMOTE-SEND.md "Narrower or different peers": "Each line is a sending machine's name
        # and the exact sessions it may type into"; a bare host allows nothing (_stem_remote_send's module docstring)
        with open(hosts, "w") as f:
            f.write("anode h1target\n")
        os.chmod(hosts, 0o600)
        # the target session: a process named claude running the fake composer, placed on B through the real session request
        wrapper = os.path.join(run, "bin", "h1t", "claude")
        os.makedirs(os.path.dirname(wrapper))
        with open(wrapper, "w") as f:
            f.write('#!/bin/bash\nexec -a claude python3 -I "%s" "%s"\n' % (COMPOSER, subs))
        os.chmod(wrapper, 0o755)
        req = k.on(run, "A", "gb", "session", "request", "h1target", "--select", "os=linux", "--", wrapper)
        check("the target session is requested on B", req.returncode == 0, req.stderr or req.stdout)
        # polled to a deadline, not a fixed 60 s: placement, the runner's tail and the tmux session all wait on the machine's load
        # (a fabric at load 6 to 8 missed 60 s twice), and what the wait saw is printed when it ends
        ok = k.wait(lambda: any(r.split()[:1] == ["h1target"] for r in k.on(run, "B", "stem-status").stdout.splitlines()),
                    SESSION_WAIT)
        check("B's stem-status lists the target session (waited up to %d s)" % SESSION_WAIT, ok)
        if not ok:
            diagnose(run, "h1target")
            return 1
        time.sleep(3)
        secs = []
        for i in range(1, n + 1):
            prompt = make_prompt(i)
            expected = expected_submission(prompt)
            t0 = time.time()
            r = k.on(run, "A", "stem-send", "--host", "bnode", "--wait", "--wait-secs", "150", "h1target", prompt.decode("utf-8"))
            dt = time.time() - t0
            time.sleep(0.5)
            sub = os.path.join(subs, "sub-%d.bin" % i)
            got = open(sub, "rb").read() if os.path.exists(sub) else None
            extra = os.path.exists(os.path.join(subs, "sub-%d.bin" % (i + 1)))
            good = r.returncode == 0 and got == expected and not extra
            check("run %d: exit %d, submitted %s, byte-exact %s (expected %d B, got %s B), %.1f s"
                  % (i, r.returncode, got is not None, got == expected, len(expected), len(got) if got is not None else "-", dt),
                  good, (r.stdout + r.stderr)[-300:])
            if good:
                secs.append(dt)
        if secs:
            secs.sort()
            print("end-to-end seconds per send over the real mirror: min %.1f, median %.1f, max %.1f"
                  % (secs[0], secs[len(secs) // 2], secs[-1]))
        before = len([f for f in os.listdir(subs) if f.startswith("sub-")])
        # exactly one submission per positive: a late duplicate of the LAST run (a second Enter landing after that run's 0.5 s
        # `extra` look) shows here as one file too many (the review's P1 on 71d1aa3c)
        check("exactly %d submission(s) before the negatives, one per positive run" % n, before == n, (before, n))
        # NEGATIVE: the sender is not in send-hosts: refused with the target's reason, nothing typed
        with open(hosts, "w") as f:
            f.write("somebody-else\n")
        time.sleep(6.5)
        r = k.on(run, "A", "stem-send", "--host", "bnode", "--wait", "--wait-secs", "90", "h1target", "from nobody")
        check("a sender not in send-hosts is refused with the target's reason (exit 2)",
              r.returncode == 2 and refusal_code(r) == "host-not-allowed", (r.returncode, r.stderr[-300:]))
        with open(hosts, "w") as f:
            f.write("anode h1target\n")
        time.sleep(6.5)
        # NEGATIVE: the intake switch off: the target refuses it with its reason code (exit 2), nothing typed
        os.unlink(os.path.join(st_b, "remote-send-intake"))
        r = k.on(run, "A", "stem-send", "--host", "bnode", "--wait", "--wait-secs", "25", "h1target", "intake is off")
        check("with the intake switch off the target refuses it switched-off (exit 2)",
              r.returncode == 2 and refusal_code(r) == "switched-off", (r.returncode, r.stderr[-300:]))
        time.sleep(2)
        after = len([f for f in os.listdir(subs) if f.startswith("sub-")])
        check("and nothing was typed in either negative", before == after, (before, after))
    finally:
        k.teardown_remote(run, procs)
        shutil.rmtree(run, ignore_errors=True)
    print("h1_remote_real_check: %s" % ("PASS" if not fails else "FAIL (%s)" % "; ".join(fails)))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
