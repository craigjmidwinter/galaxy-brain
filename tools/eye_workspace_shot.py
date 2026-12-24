#!/usr/bin/env python3
"""eye_workspace_shot.py: the Mind's Eye tmux workspace, photographed over an INVENTED fleet.

    python3 tools/eye_workspace_shot.py [OUT.png] [--cols 180 --rows 46] [--keep]

Default OUT is docs/img/tmux-workspace.png. A documentation tool, not part of CI: it needs `tmux`, and
`playwright` with its chromium (pip install playwright; playwright install chromium).

NOTHING HERE READS A REAL SESSION. Everything runs under a throwaway HOME, and on a PRIVATE tmux server by the fleet
rule of 2026-11-28 (`tmux -L <unique> -f /dev/null`, $TMUX cleared; TMUX_TMPDIR alone is the incident shape, see
minds-eye/tests/test_tmux_isolation.py). eye, `fab agents` and the attach all call a bare `tmux`, so a one-line `tmux`
shim first on PATH (the same device as minds-eye/tests/private_tmux.py) runs the real binary as
`tmux -L <label> -f /dev/null "$@"`; this script's own calls, `kill-server` included, name the label themselves.
TMUX_TMPDIR is a scratch directory as a second layer. Galaxy Brain gets a scratch state home (GB_STATE), and no live
~/.fabric is touched:

  * this machine is the invented node `laptop`, with three sessions on its private tmux server. Each runs
    `fake_agent()` below under the process name `claude`, which is exactly what the observer keys on
    (galaxybrain/tui/observe.py `classify_agent`), so the navigator lists them as real agent sessions.
    What each one prints is a canned, invented conversation, never a capture;
  * the nodes `farm-a` and `farm-b` exist only as rows in the scratch `observed.json`, the merged
    inventory a conductor's daemon writes, in the shape `galaxybrain/observed.py` writes it;
  * projects use the snapshot's placeholder names (orchard, harbor, meadow, willow).

Then the real `minds-eye/bin/eye` builds its workspace (the navigator running `fab agents`, and one
session panel holding `alpha`) and a real `tmux attach` client runs in a pty of the given size. Its byte
stream is emulated with Galaxy Brain's own `tui/vt.py`, and the grid is drawn to HTML in a dark palette and
screenshotted, so the picture is what a terminal of that size shows, borders, status line and all.
"""
import argparse
import fcntl
import html
import json
import os
import pty
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "galaxy-brain"))
from galaxybrain.tui import vt  # noqa: E402

LOCAL = [("alpha", "orchard"), ("beta", "harbor"), ("gamma", "meadow")]
REMOTE = [("farm-a", "delta", "willow", "running"), ("farm-a", "epsilon", "orchard", "idle"),
          ("farm-b", "zeta", "harbor", "running"), ("farm-b", "eta", "meadow", "running"),
          ("farm-b", "theta", "willow", "idle")]

# The open session's invented conversation, in the shape of an agent CLI's screen. {w} is the pane width.
CONVERSATION = [
    ("dim", "  alpha · ~/workspace/orchard"),
    ("", ""),
    ("user", "> the upload client gives up after one timeout; retry it with backoff"),
    ("", ""),
    ("bullet", "I'll look at how the client sends a chunk first."),
    ("", ""),
    ("tool", "Read(src/upload/client.py)"),
    ("dim", "  ⎿  Read 142 lines"),
    ("", ""),
    ("bullet", "`send_chunk` raises on the first timeout. I'll wrap it in a bounded retry:"),
    ("bullet2", "three attempts, doubling the wait from 0.5 s, and only for timeouts."),
    ("", ""),
    ("tool", "Update(src/upload/client.py)"),
    ("dim", "  ⎿  Updated src/upload/client.py with 14 additions and 2 removals"),
    ("del", "       41 -        return self._post(chunk)"),
    ("add", "       41 +        for attempt in range(RETRIES):"),
    ("add", "       42 +            try:"),
    ("add", "       43 +                return self._post(chunk)"),
    ("add", "       44 +            except TimeoutError:"),
    ("add", "       45 +                time.sleep(BACKOFF_S * 2 ** attempt)"),
    ("add", "       46 +        return self._post(chunk)"),
    ("", ""),
    ("tool", "Bash(python3 -m pytest tests/test_upload.py -q)"),
    ("dim", "  ⎿  18 passed in 0.41s"),
    ("", ""),
    ("bullet", "Done. Timeouts now retry three times with backoff; other errors still"),
    ("bullet2", "raise at once. I added a test for each case."),
]


def fake_agent(name):
    """What each invented session runs, as process `claude`. Redraws on resize; never exits by itself."""
    import signal

    titles = {"alpha": "✳ Retry uploads with backoff", "beta": "✳ Review the harbor docs",
              "gamma": "✳ Meadow release notes"}

    def draw(*_a):
        cols, rows = shutil.get_terminal_size((100, 40))
        # An agent CLI titles its pane with what the conversation is doing; eye shows it in the border.
        out = ["\x1b]2;%s\x07\x1b[2J\x1b[H" % titles.get(name, name)]
        body = CONVERSATION if name == "alpha" else [("dim", "  %s · idle" % name), ("", ""),
                                                      ("bullet", "Waiting for the next task.")]
        style = {"dim": "\x1b[38;5;245m", "user": "\x1b[38;5;252;48;5;236m", "bullet": "\x1b[0m",
                 "bullet2": "\x1b[0m", "tool": "\x1b[1m", "add": "\x1b[38;5;114;48;5;22m",
                 "del": "\x1b[38;5;217;48;5;52m", "": ""}
        for kind, text in body[:max(0, rows - 6)]:
            if kind == "bullet":
                text = "\x1b[38;5;252m⏺\x1b[0m " + text
            elif kind == "bullet2":
                text = "  " + text
            elif kind == "tool":
                text = "\x1b[38;5;114m⏺\x1b[0m \x1b[1m" + text
            elif kind == "user":
                text = text[:cols - 1].ljust(cols - 1)
            elif kind in ("add", "del"):
                text = text[:cols - 1].ljust(min(cols - 1, 64))
            out.append(style[kind] + text[:cols * 3] + "\x1b[0m\r\n")
        box = "─" * max(0, cols - 2)
        out.append("\x1b[%d;1H" % max(1, rows - 3))
        out.append("\x1b[38;5;240m╭%s╮\r\n│\x1b[0m > \x1b[38;5;240m%s│\r\n╰%s╯\x1b[0m\r\n"
                   % (box, " " * max(0, cols - 5), box))
        out.append("\x1b[38;5;245m  ? for shortcuts\x1b[0m")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    signal.signal(signal.SIGWINCH, draw)
    draw()
    while True:
        signal.pause()


#: The real tmux, resolved before the shim goes first on PATH, and this run's private server label.
REAL_TMUX = shutil.which("tmux") or "tmux"
LABEL = "eyeshot-%d-%s" % (os.getpid(), uuid.uuid4().hex[:8])


def tmux(*argv):
    """argv for this run's private server, never the default or a live one."""
    return [REAL_TMUX, "-L", LABEL, "-f", "/dev/null"] + list(argv)


def write_shim(home):
    """`<home>/shim/tmux`: every bare `tmux` that eye, fab and the client run lands on the private server."""
    d = os.path.join(home, "shim")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "tmux")
    with open(path, "w", encoding="utf-8") as f:
        f.write('#!/bin/sh\nexec "%s" -L %s -f /dev/null "$@"\n' % (REAL_TMUX, LABEL))
    os.chmod(path, 0o755)
    return d


def env_for(home):
    """The scratch environment. $TMUX and $TMUX_PANE are never copied (inside tmux they point every command at the
    live server): only PATH, LANG and TERM come from outside, and PATH gets the private-server shim first."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "TERM")}
    assert "TMUX" not in env
    env.update(HOME=home, USERPROFILE=home, GB_STATE=os.path.join(home, ".fabric"), TMUX_TMPDIR=os.path.join(home, "tmux"),
               FAB_WORKSPACE_ROOT=os.path.join(home, "workspace"), EYESHOT_NODE="laptop", LANG="C.UTF-8", LC_ALL="C.UTF-8",
               TERM="xterm-256color", COLORTERM="truecolor",
               PYTHONPATH=os.pathsep.join([os.path.join(home, "site"), os.path.join(ROOT, "minds-eye"),
                                           os.path.join(ROOT, "galaxy-brain")]),
               PATH=os.pathsep.join([os.path.join(home, "shim"), os.path.join(ROOT, "minds-eye", "bin"), os.path.join(ROOT, "galaxy-brain", "bin"),
                                     os.environ.get("PATH", "/usr/bin:/bin")]))
    return env


#: The photographed machine is `laptop`, not the host this runs on: Python's view of the hostname (fab's
#: header) is patched in the scratch site dir, and tmux's default pane title (the hostname, in every
#: border and status line) is replaced by `retitle()`.
SITECUSTOMIZE = """import os, socket
_n = os.environ.get("EYESHOT_NODE")
if _n:
    socket.gethostname = lambda: _n
"""


def retitle(env, node="laptop"):
    real = socket.gethostname()
    out = subprocess.run(tmux("list-panes", "-a", "-F", "#{pane_id}\t#{pane_title}"), env=env,
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        pane, _t, title = line.partition("\t")
        if title == real or title.split(".")[0] == real.split(".")[0]:
            subprocess.run(tmux("select-pane", "-t", pane, "-T", node), env=env, capture_output=True)


def stage(home):
    state = os.path.join(home, ".fabric")
    for d in (state, os.path.join(home, "tmux"), os.path.join(home, "site")):
        os.makedirs(d, mode=0o700, exist_ok=True)
    write_shim(home)
    with open(os.path.join(home, "site", "sitecustomize.py"), "w") as f:
        f.write(SITECUSTOMIZE)
    with open(os.path.join(state, "runner-name"), "w") as f:
        f.write("laptop\n")
    rows = []
    for node, name, project, st in REMOTE:
        rows.append({"node": node, "id": "%s:default:$%d" % (node, len(rows)), "label": name, "session_name": name,
                     "agent": "claude", "state": st, "attached": False, "project": project,
                     "cwd": "/home/you/workspace/" + project, "attach": {"socket": "", "target": name},
                     "windows": [{"index": "0", "name": "agent"}], "managed": False, "fsession": ""})
    with open(os.path.join(state, "observed.json"), "w") as f:
        json.dump({"sessions": rows}, f)
    with open(os.path.join(state, "mindseye-layout.json"), "w") as f:
        json.dump({"session": "eye", "slots": [{"id": "hop", "kind": "session", "target": "alpha", "node": "laptop",
                                                "cycle": [n for n, _p in LOCAL]}]}, f)
    env = env_for(home)
    for name, project in LOCAL:
        cwd = os.path.join(home, "workspace", project)
        os.makedirs(cwd, exist_ok=True)
        cmd = "exec -a claude %s %s --fake-agent %s" % (sys.executable, os.path.abspath(__file__), name)
        subprocess.run(tmux("new-session", "-d", "-s", name, "-c", cwd, "-x", "120", "-y", "40", "bash", "-c", cmd),
                       env=env, check=True)
    return env


def attach(env, rows, cols, settle=8.0, keys=None):
    """Run `eye` in a pty of rows x cols and return the emulated screen once output settles."""
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe("eye", ["eye"], env)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    screen = vt.Screen(rows, cols)
    end = time.time() + settle
    sent = False
    next_title = time.time() + 2.0
    while time.time() < end:
        r, _w, _x = select.select([fd], [], [], 0.2)
        if r:
            try:
                data = os.read(fd, 65536)
            except OSError:
                break
            if not data:
                break
            screen.feed(data)
        # Every second, not once: eye may still be adding panes, and each new pane starts titled with the hostname.
        if time.time() >= next_title:
            retitle(env)
            next_title = time.time() + 1.0
        if keys and not sent and time.time() > end - settle / 2:
            os.write(fd, keys)
            sent = True
    return pid, fd, screen


PALETTE16 = ["#1b1f27", "#e06c75", "#98c379", "#e5c07b", "#61afef", "#c678dd", "#56b6c2", "#abb2bf",
             "#5c6370", "#ef7b85", "#a8d48a", "#f0cd8a", "#7fc0f5", "#d38ee8", "#6cc9d4", "#e6e9ef"]
FG, BG = "#d7dae0", "#0f1218"


def colour(c, default):
    if c is None:
        return default
    if isinstance(c, tuple):
        return "#%02x%02x%02x" % c
    c = int(c)
    if c < 16:
        return PALETTE16[c]
    if c < 232:
        c -= 16
        lv = [0, 95, 135, 175, 215, 255]
        return "#%02x%02x%02x" % (lv[c // 36], lv[(c // 6) % 6], lv[c % 6])
    g = 8 + (c - 232) * 10
    return "#%02x%02x%02x" % (g, g, g)


def to_html(screen):
    lines = []
    for row in screen.grid:
        parts = []
        for cell in row:
            if cell.text == "":
                continue
            fg, bg = colour(cell.fg, FG), colour(cell.bg, BG)
            if cell.attrs & vt.A_REVERSE:
                fg, bg = bg, fg
            st = "color:%s" % fg
            if bg != BG:
                st += ";background:%s" % bg
            if cell.attrs & vt.A_BOLD:
                st += ";font-weight:700"
            if cell.attrs & vt.A_DIM:
                st += ";opacity:.6"
            if cell.attrs & vt.A_ITALIC:
                st += ";font-style:italic"
            if cell.attrs & vt.A_UNDERLINE:
                st += ";text-decoration:underline"
            wide = vt.char_width(cell.text[:1]) == 2
            box = 0x2500 <= ord(cell.text[:1] or " ") <= 0x257F
            parts.append('<span class="c%s%s" style="%s">%s</span>'
                         % (" w" if wide else "", " b" if box else "", st, html.escape(cell.text)))
        lines.append('<div class="r">%s</div>' % "".join(parts))
    return ("<!doctype html><meta charset=utf-8><style>html,body{margin:0;background:%s}"
            "#t{display:inline-block;padding:14px 16px;font:13.3px/%dpx 'DejaVu Sans Mono','Liberation Mono',"
            "'Noto Sans Mono',monospace;white-space:pre;background:%s}.r{height:%dpx;white-space:pre}"
            ".c{display:inline-block;width:%dpx;overflow:visible}.c.w{width:%dpx}.c.b{transform:scaleY(1.25)}</style><div id=t>%s</div>"
            % (BG, ROW_PX, BG, ROW_PX, CELL_PX, 2 * CELL_PX, "".join(lines)))


#: Fixed cell geometry, so the PNG's size is exact and does not depend on which monospace font is
#: installed: COLS * CELL_PX + 32 wide (176 columns -> 1440 px) and ROWS * ROW_PX + 28 high (49 rows -> 812 px).
CELL_PX = 8
#: Box-drawing glyphs are stretched to the row (class b) so borders are solid at any row height.
ROW_PX = 16


def shoot(page, out, cols, rows):
    """Screenshot `page` with playwright when it is importable, else with the chromium headless shell
    playwright already downloaded (the gate host has the browsers but not the Python package)."""
    w, h = cols * CELL_PX + 32, rows * ROW_PX + 28
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sync_playwright = None
    if sync_playwright is not None:
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
            pg.goto("file://" + page)
            pg.screenshot(path=out)
            b.close()
        return
    import glob
    shells = sorted(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/*/"
                                                 "chrome-headless-shell")))
    if not shells:
        raise SystemExit("no playwright and no cached chromium headless shell")
    subprocess.run([shells[-1], "--headless", "--no-sandbox", "--hide-scrollbars", "--disable-gpu",
                    "--force-device-scale-factor=1", "--window-size=%d,%d" % (w, h),
                    "--screenshot=%s" % os.path.abspath(out), "file://" + page],
                   check=True, capture_output=True, timeout=60)


def main(argv):
    if argv[:1] == ["--fake-agent"]:
        fake_agent(argv[1])
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default=os.path.join(ROOT, "docs", "img", "tmux-workspace.png"))
    ap.add_argument("--cols", type=int, default=176)
    ap.add_argument("--rows", type=int, default=49)
    ap.add_argument("--keep", action="store_true", help="leave the scratch HOME and its tmux server")
    a = ap.parse_args(argv)
    home = tempfile.mkdtemp(prefix="eyeshot-")
    env = stage(home)
    pid = fd = None
    try:
        time.sleep(1.0)
        pid, fd, screen = attach(env, a.rows, a.cols)
        page = os.path.join(home, "shot.html")
        with open(page, "w", encoding="utf-8") as f:
            f.write(to_html(screen))
        text = "\n".join(screen.lines()) + "\n"
        with open(os.path.splitext(a.out)[0] + ".txt", "w", encoding="utf-8") as f:
            f.write(text)
        real = socket.gethostname().split(".")[0]
        if real and real != "laptop" and real.lower() in text.lower():
            raise SystemExit("this host's own name is on the screen; no PNG written")
        shoot(page, a.out, a.cols, a.rows)
        print("wrote", a.out)
    finally:
        # The private server only: tmux("kill-server") is `tmux -L <this run's label> -f /dev/null kill-server`, with an
        # env_for() environment that carries no $TMUX.
        subprocess.run(tmux("kill-server"), env=env, capture_output=True)
        if fd is not None:
            os.close(fd)
        if pid:
            try:
                os.waitpid(pid, 0)
            except OSError:
                pass
        if not a.keep:
            shutil.rmtree(home, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
