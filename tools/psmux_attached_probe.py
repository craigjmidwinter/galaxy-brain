#!/usr/bin/env python3
"""psmux_attached_probe.py: with a psmux client attached to one session, do sends to a qualified target land where they say?

    python tools\\psmux_attached_probe.py [--tmux PATH]
    python3 tools/psmux_attached_probe.py --selftest

The fear (WN-04a): psmux resolves a target to the attached client's active pane, so text meant for an agent lands in the
operator's own pane. On a private `-L` server this makes two sessions, attaches a second psmux client to the first in a
HIDDEN console window, sends 20 marked lines to each (alternating) with `=SESSION:WINDOW.PANE` through psmux directly (not
stem-send, whose guard would refuse), and reads both panes back with capture-pane. It prints exactly one line:

    PASS psmux-attached 40/40
    FAIL psmux-attached landed=<n>/40 misrouted=<n>

`landed` counts the lines found in their own pane, `misrouted` the lines found in the other one. A FAIL that could not
measure at all says why in brackets after the counts. Exit 0 on PASS, 1 on FAIL; off Windows it prints SKIP and exits 0.
The operator creates the switch file `psmux-attached-ok` only after a PASS on the psmux version in use; this never does.

THE HOUSE RULES (as tools/psmux_send_probe.py): `kill-server` runs only on the probe's own -L label, and only after that
server is PROVEN private (its sessions are invisible to the unflagged binary); otherwise sessions are removed by name.
The binary is --tmux, else $COCKPIT_TMUX, else `tmux` or `psmux` on PATH.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

LINES = 20
TOTAL = 2 * LINES
# the stand-in in each pane: read lines and print nothing, so the console's own echo is the one copy on screen
READER = "import sys, time\nwhile sys.stdin.readline():\n    pass\ntime.sleep(3600)\n"


def mark(nonce, side, i):
    return "PA%s%s%02dZ" % (nonce, side, i)


def count(nonce, screens):
    """(landed, misrouted) from the captured text of the two panes, keyed "a" and "b"."""
    landed = misrouted = 0
    for side, other in (("a", "b"), ("b", "a")):
        for i in range(LINES):
            m = mark(nonce, side, i)
            landed += m in screens.get(side, "")
            misrouted += m in screens.get(other, "")
    return landed, misrouted


def verdict(landed, misrouted, why=""):
    if landed == TOTAL and misrouted == 0 and not why:
        return "PASS psmux-attached %d/%d" % (TOTAL, TOTAL)
    line = "FAIL psmux-attached landed=%d/%d misrouted=%d" % (landed, TOTAL, misrouted)
    return line + (" (%s)" % " ".join(why.split()) if why else "")


def run(argv, env):
    try:
        p = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def start_client(argv, env):
    """An attached client needs a real console: give it its own, hidden. No std handle is redirected."""
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0      # SW_HIDE
    return subprocess.Popen(argv, env=env, startupinfo=si, creationflags=subprocess.CREATE_NEW_CONSOLE)


def measure(real):
    """Run the fixture; return (landed, misrouted, why). `why` is non-empty when the run proves nothing."""
    nonce = uuid.uuid4().hex[:6]
    label = "paprobe-%d-%s" % (os.getpid(), nonce)
    names = {"a": "paprobe-%s-a" % nonce, "b": "paprobe-%s-b" % nonce}
    env = dict(os.environ)
    env.pop("TMUX", None)    # spelled out: minds-eye/tests/test_tmux_isolation.py reads the source for it
    for k in ("TMUX_PANE", "PSMUX_SESSION", "PSMUX_TARGET_SESSION"):
        env.pop(k, None)
    flags = [real, "-L", label, "-f", "NUL" if os.name == "nt" else "/dev/null"]
    scratch = tempfile.mkdtemp(prefix="paprobe-")
    reader = os.path.join(scratch, "reader.py")
    created, client, private = [], None, False
    landed, misrouted, why = 0, 0, ""

    def tm(*a):
        return run(flags + list(a), env)

    def attached(name):
        rc, out = tm("list-sessions", "-F", "#{session_name} #{session_attached}")
        rows = [l.split() for l in out.splitlines()] if rc == 0 else []
        return any(len(r) == 2 and r[0] == name and r[1].isdigit() and int(r[1]) > 0 for r in rows)

    try:
        with open(reader, "w", encoding="utf-8") as f:
            f.write(READER)
        command = '"%s" "%s"' % (sys.executable, reader)
        for side in ("a", "b"):
            new = ("new-session", "-d", "-s", names[side], "-x", "160", "-y", "50", command)
            rc, out = tm(*new)
            if rc != 0 and not created and "-f" in flags:     # as psmux_send_probe: retry without -f
                del flags[flags.index("-f"):]
                rc, out = tm(*new)
            if rc != 0:
                return 0, 0, "new-session failed: %s" % out.strip()[:120]
            created.append(names[side])
        rc, out = run([real, "list-sessions", "-F", "#{session_name}"], env)
        if rc == 0 and set(out.split()) & set(created):
            return 0, 0, "the -L server is not private"
        private = True

        rc, out = tm("list-panes", "-a", "-F", "#{session_name} #{window_index} #{pane_index}")
        rows = {r[0]: r[1:] for r in (l.split() for l in out.splitlines()) if len(r) == 3}
        if rc != 0 or not all(n in rows for n in names.values()):
            return 0, 0, "list-panes failed: %s" % out.strip()[:120]
        targets = {side: "=%s:%s.%s" % (n, rows[n][0], rows[n][1]) for side, n in names.items()}

        client = start_client(flags + ["attach-session", "-t", names["a"]], env)
        end = time.time() + 20
        while not attached(names["a"]):
            if time.time() > end:
                return 0, 0, "the client never attached (exit %s)" % client.poll()
            time.sleep(0.5)
        time.sleep(2)

        failed = 0
        for i in range(LINES):
            for side in ("a", "b"):
                rc1, _ = tm("send-keys", "-t", targets[side], "-l", mark(nonce, side, i))
                rc2, _ = tm("send-keys", "-t", targets[side], "Enter")
                failed += bool(rc1 or rc2)
                time.sleep(0.1)
        time.sleep(3)
        screens = {}
        for side in ("a", "b"):
            rc, out = tm("capture-pane", "-p", "-t", targets[side], "-S", "-200")
            if rc != 0:
                why = "capture-pane failed: %s" % out.strip()[:120]
            screens[side] = out if rc == 0 else ""
        landed, misrouted = count(nonce, screens)
        if not why and not attached(names["a"]):
            why = "the client did not stay attached"
        if failed and not why:
            why = "%d send-keys failed" % failed
    finally:
        for name in created:
            tm("kill-session", "-t", "=" + name)
        if private:
            run([real, "-L", label, "kill-server"], env)
        if client is not None:
            if client.poll() is None:
                client.kill()
            client.wait()
        shutil.rmtree(scratch, ignore_errors=True)
    return landed, misrouted, why


def selftest():
    n = "abc123"
    text = {s: "\n".join(mark(n, s, i) for i in range(LINES)) for s in "ab"}
    assert count(n, text) == (40, 0)
    assert verdict(40, 0) == "PASS psmux-attached 40/40"
    # everything typed into the attached pane "a"
    both = {"a": text["a"] + "\n" + text["b"], "b": ""}
    assert count(n, both) == (20, 20)
    assert verdict(*count(n, both)) == "FAIL psmux-attached landed=20/40 misrouted=20"
    assert count(n, {}) == (0, 0)
    # a line echoed in both panes landed AND misrouted: never a PASS
    dup = {"a": text["a"], "b": text["b"] + "\n" + mark(n, "a", 0)}
    assert count(n, dup) == (40, 1) and verdict(40, 1).startswith("FAIL")
    assert verdict(40, 0, "the client\ndid not stay attached") == \
        "FAIL psmux-attached landed=40/40 misrouted=0 (the client did not stay attached)"
    print("psmux_attached_probe selftest: ok")
    return 0


def main(argv):
    args = argv[:]
    if args == ["--selftest"]:
        return selftest()
    real = None
    if len(args) == 2 and args[0] == "--tmux":
        real, args = args[1], []
    if args:
        sys.stderr.write(__doc__)
        return 2
    if sys.platform != "win32":
        print("SKIP psmux-attached (not windows)")
        return 0
    real = real or os.environ.get("COCKPIT_TMUX") or shutil.which("tmux") or shutil.which("psmux")
    if not real:
        line = verdict(0, 0, "no tmux or psmux found")
    else:
        try:
            line = verdict(*measure(real))
        except OSError as exc:
            line = verdict(0, 0, "%s: %s" % (type(exc).__name__, exc))
    print(line)
    return 0 if line.startswith("PASS") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
