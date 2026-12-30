#!/usr/bin/env python3
"""tui_play.py: drive a real terminal program with real keystrokes in tmux and photograph it.

    python3 tools/tui_play.py --steps FILE --out DIR [--size 160x48 ...] -- COMMAND [ARG...]

The program runs in a detached session of a PRIVATE tmux server (`tmux -L <unique> -f /dev/null`, $TMUX
cleared), once per size, and only that server is ever killed. Every `shot` writes DIR/<size>/<name>.txt (plain),
.ansi (as tmux gives it, styles included) and .svg (the picture). No Python package is needed.

Steps, one per line, `#` starts a comment line:
    key NAME...       tmux key names: Enter Escape Tab Up Down PageDown C-c
    type TEXT         literal text
    wait SECONDS      let time pass
    until TEXT        wait up to 15 s for TEXT; FAIL if it never comes
    want TEXT         TEXT is on the screen now (after it settles); FAIL if not
    not TEXT          TEXT is not on the screen
    shot NAME         photograph the screen
    exits             the program ends within 10 s; FAIL if not
    NxM? STEP         the step only when the terminal is at least N wide and M high (`100x24? want foo`)

One line per check, `PASS|FAIL <size> line <n>: <step>`, then `TUI-PLAY PASS|FAIL <passed> <failed>`. A run with no
checks is a FAIL: it proved nothing.
"""
import argparse
import html
import os
import re
import shlex
import subprocess
import sys
import time
import unicodedata
import uuid

SETTLE = 0.25   # the screen must hold still this long
SETTLE_MAX = 3  # but a live screen is photographed anyway

BASE16 = ["#1c1c1c", "#d75f5f", "#87af5f", "#d7af5f", "#5f87d7", "#af87d7", "#5fafaf", "#d0d0d0",
          "#767676", "#ff8787", "#afd787", "#ffd787", "#87afff", "#d7afff", "#87d7d7", "#ffffff"]
FG, BG = "#d0d0d0", "#121212"


def colour(n):
    if n < 16:
        return BASE16[n]
    if n < 232:
        n -= 16
        level = [0, 95, 135, 175, 215, 255]
        return "#%02x%02x%02x" % (level[n // 36], level[n // 6 % 6], level[n % 6])
    g = 8 + 10 * (n - 232)
    return "#%02x%02x%02x" % (g, g, g)


def sgr(state, params):
    """Apply one SGR sequence's parameters to state, a dict of fg bg bold dim ul inv."""
    p = [int(x) if x else 0 for x in re.split("[;:]", params)] if params else [0]
    i = 0
    while i < len(p):
        n = p[i]
        if n == 0:
            state.clear()
        elif n in (1, 2, 4, 7):
            state[{1: "bold", 2: "dim", 4: "ul", 7: "inv"}[n]] = True
        elif n == 22:
            state.pop("bold", None)
            state.pop("dim", None)
        elif n in (24, 27):
            state.pop({24: "ul", 27: "inv"}[n], None)
        elif 30 <= n <= 37:
            state["fg"] = colour(n - 30)
        elif 40 <= n <= 47:
            state["bg"] = colour(n - 40)
        elif 90 <= n <= 97:
            state["fg"] = colour(n - 82)
        elif 100 <= n <= 107:
            state["bg"] = colour(n - 92)
        elif n in (39, 49):
            state.pop("fg" if n == 39 else "bg", None)
        elif n in (38, 48):
            key = "fg" if n == 38 else "bg"
            if p[i + 1:i + 2] == [5] and len(p) > i + 2:
                state[key] = colour(p[i + 2])
                i += 2
            elif p[i + 1:i + 2] == [2] and len(p) > i + 4:
                state[key] = "#%02x%02x%02x" % tuple(p[i + 2:i + 5])
                i += 4
        i += 1


def cells(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def svg(ansi, cols, rows):
    """The captured screen as an SVG. tmux carries a style from one line to the next, so state is kept."""
    cw, chh, pad = 8.4, 18, 8
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%g" height="%g" font-family="DejaVu Sans Mono,Consolas,'
           'monospace" font-size="14">' % (cols * cw + 2 * pad, rows * chh + 2 * pad),
           '<rect width="100%%" height="100%%" fill="%s"/>' % BG]
    state = {}
    for y, line in enumerate(ansi.split("\n")[:rows]):
        x = 0
        for part in re.split(r"(\x1b\[[0-9;:]*m)", line):
            m = re.fullmatch(r"\x1b\[([0-9;:]*)m", part)
            if m:
                sgr(state, m.group(1))
                continue
            part = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|[\x00-\x1f\x7f]", "", part)
            if not part:
                continue
            n = sum(cells(c) for c in part)
            fg, bg = state.get("fg", FG), state.get("bg")
            if state.get("inv"):
                fg, bg = bg or BG, fg
            left, top = pad + x * cw, pad + y * chh
            if bg:
                out.append('<rect x="%g" y="%g" width="%g" height="%g" fill="%s"/>' % (left, top, n * cw, chh, bg))
            if part.strip():
                style = ' font-weight="bold"' if state.get("bold") else ""
                style += ' opacity="0.6"' if state.get("dim") else ""
                style += ' text-decoration="underline"' if state.get("ul") else ""
                out.append('<text x="%g" y="%g" xml:space="preserve" textLength="%g" fill="%s"%s>%s</text>'
                           % (left, top + 14, n * cw, fg, style, html.escape(part)))
            x += n
    return "\n".join(out + ["</svg>", ""])


class Term:
    """One program in one private tmux server."""

    def __init__(self, argv, cols, rows):
        self.label = "tui-play-" + uuid.uuid4().hex[:10]
        self.cols, self.rows = cols, rows
        self.env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "NO_COLOR")}
        self.env.update(COLORTERM="truecolor", LC_ALL=self.env.get("LC_ALL", "C.UTF-8"))
        self.tmux("new-session", "-d", "-s", "play", "-x", str(cols), "-y", str(rows),
                  "exec " + shlex.join(argv), ";", "set", "-g", "status", "off", ";",
                  "set", "-g", "remain-on-exit", "on", ";", "set", "-s", "escape-time", "0")
        self.tmux("resize-window", "-t", "play", "-x", str(cols), "-y", str(rows))

    def tmux(self, *args):
        r = subprocess.run(["tmux", "-L", self.label, "-f", "/dev/null", *args], env=self.env,
                           capture_output=True, text=True, timeout=20)
        if r.returncode:
            raise RuntimeError("tmux %s: %s" % (args[0], r.stderr.strip()))
        return r.stdout

    def text(self):
        return self.tmux("capture-pane", "-p", "-t", "play")

    def ansi(self):
        return self.tmux("capture-pane", "-e", "-p", "-t", "play")

    def settle(self):
        end = time.time() + SETTLE_MAX
        last, since = self.text(), time.time()
        while time.time() < end:
            time.sleep(0.05)
            now = self.text()
            if now != last:
                last, since = now, time.time()
            elif time.time() - since >= SETTLE:
                break
        return last

    def dead(self):
        return self.tmux("display-message", "-p", "-t", "play", "#{pane_dead}").strip() == "1"

    def close(self):
        try:
            self.tmux("kill-server")
        except (RuntimeError, subprocess.TimeoutExpired):
            pass


def poll(check, seconds):
    end = time.time() + seconds
    while True:
        if check():
            return True
        if time.time() >= end:
            return False
        time.sleep(0.1)


def play(steps, argv, cols, rows, out):
    """Run the steps at one size. Returns (passed, failed)."""
    size = "%dx%d" % (cols, rows)
    where = os.path.join(out, size)
    os.makedirs(where, exist_ok=True)
    passed = failed = 0

    def save(name):
        t.settle()
        plain, styled = t.text(), t.ansi()
        for ext, data in (("txt", plain), ("ansi", styled), ("svg", svg(styled, cols, rows))):
            with open(os.path.join(where, "%s.%s" % (name, ext)), "w", encoding="utf-8") as f:
                f.write(data)

    t = Term(argv, cols, rows)
    try:
        for n, line in enumerate(steps, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"(\d+)x(\d+)\? +(.*)", line)
            if m:
                if cols < int(m.group(1)) or rows < int(m.group(2)):
                    continue
                line = m.group(3)
            verb, _, arg = line.partition(" ")
            if verb == "key":
                for k in arg.split():
                    t.tmux("send-keys", "-t", "play", k)
                    time.sleep(0.1)
                continue
            if verb == "type":
                t.tmux("send-keys", "-t", "play", "-l", "--", arg)
                continue
            if verb == "wait":
                time.sleep(float(arg))
                continue
            if verb == "shot":
                save(arg)
                continue
            if verb == "until":
                ok = poll(lambda: arg in t.text(), 15)
            elif verb == "want":
                ok = arg in t.settle()
            elif verb == "not":
                ok = arg not in t.settle()
            elif verb == "exits":
                ok = poll(t.dead, 10)
            else:
                raise SystemExit("tui_play: line %d: unknown step %r" % (n, verb))
            print("%s %s line %d: %s" % ("PASS" if ok else "FAIL", size, n, line), flush=True)
            passed, failed = passed + ok, failed + (not ok)
            if not ok:
                save("FAIL-line-%d" % n)
    finally:
        t.close()
    return passed, failed


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--steps", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--size", action="append", help="COLSxROWS, repeatable; default 160x48")
    p.add_argument("command", nargs="+")
    a = p.parse_args()
    with open(a.steps, encoding="utf-8") as f:
        steps = f.read().splitlines()
    passed = failed = 0
    for size in a.size or ["160x48"]:
        cols, rows = map(int, size.split("x"))
        ok, bad = play(steps, a.command, cols, rows, a.out)
        passed, failed = passed + ok, failed + bad
    good = passed > 0 and failed == 0
    print("TUI-PLAY %s %d %d" % ("PASS" if good else "FAIL", passed, failed))
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
