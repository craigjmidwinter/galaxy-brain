#!/usr/bin/env python3
"""Windows row 21's one gap, measured: does a mouse click answer a decision that is NOT the first one,
in stem-board-tui's curses pane on real Windows (the optional windows-curses package, PDCurses)?

The plain Windows pane's keys answer only the FIRST open decision; any other decision, and dismissing a
pin, needs a click, and a click needs curses. b7cce08 makes stem-board-tui take its full curses pane on
Windows whenever `import curses` works. Whether a real click then lands has never been measured: that is
the one thing keeping row 21 partial. This job measures it without a human and without touching any live
pane:

  1. a venv in TEMP, `pip install --only-binary :all: windows-curses==2.4.2` into it (one pinned
     version, a wheel, nothing installed globally);
  2. a scratch profile and cockpit state (HOME, USERPROFILE, CC_COCKPIT_STATE, GB_STATE, the bus in TEMP;
     TMUX, TMUX_PANE, STEM_CONTROL_PORT and PSMUX_* cleared) with two decisions pinned by `stem-board
     decide`;
  3. stem-board-tui started in its OWN new console window (CREATE_NEW_CONSOLE), not in psmux and not in
     any existing pane;
  4. the job attaches to THAT console only and writes one left-button press and release
     (WriteConsoleInputW, MOUSE_EVENT records) at the screen row of option 2 of the decision the keys
     CANNOT answer (they answer the first open one),
     the row computed by stem-board-tui's own frame()/_fit() at that console's size;
  5. the scratch board must then record exactly that choice, with the first decision still open.
The TUI is terminated, the venv and scratch state removed. Printed: key=value lines only (no board text
beyond the two scratch questions this job wrote).

Scope: the pane's half of the mouse. Under psmux a click also needs psmux to forward it (mouse on), which
is the workspace's job and a separate measurement.

usage (from the repository root, on Windows; a gb command job, one at a time):
  python tools/check_windows_board_mouse.py
  python tools/check_windows_board_mouse.py --dry-run   # any OS: seed + compute the target row, no console
"""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TUI = os.path.join(REPO, "brainstem", "bin", "stem-board-tui")
BOARD = os.path.join(REPO, "brainstem", "bin", "stem-board")
Q1, Q2 = "row21 scratch question one", "row21 scratch question two"
WINDOWS_CURSES = "2.4.2"      # pinned: the one version this job installs into its scratch venv


def say(k, v):
    print("%s=%s" % (k, v), flush=True)


def scratch_env(t):
    env = dict(os.environ)
    for k in list(env):
        if k in ("TMUX", "TMUX_PANE", "STEM_CONTROL_PORT") or k.startswith("PSMUX_"):
            del env[k]
    env.update({"HOME": t, "USERPROFILE": t, "CC_COCKPIT_STATE": os.path.join(t, "state"),
                "GB_STATE": os.path.join(t, "gb"), "FABRIC_STATE": os.path.join(t, "gb"),
                "GB_BUS": os.path.join(t, "bus.jsonl"), "FABRIC_BUS": os.path.join(t, "bus.jsonl"),
                "PYTHONUTF8": "1"})
    return env


def load_tui():
    sys.path.insert(0, os.path.dirname(TUI))
    loader = importlib.machinery.SourceFileLoader("stem_board_tui", TUI)
    spec = importlib.util.spec_from_loader("stem_board_tui", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


def target(m, cols, rows):
    """(y, keyboard decision id, other decision id): the row of option 2 of the decision the keyboard
    CANNOT answer (the keys answer the first open decision in list order, key_action), as the TUI lays
    it out at cols x rows."""
    asks, decisions, pins = m.load()
    first = next((d["id"] for d in decisions if d.get("choice") is None), None)
    fitted = m._fit(m.frame(asks, pins, cols, now=time.time(), flash="", decisions=decisions), rows, cols)
    for y, r in enumerate(fitted):
        h = r.get("hit")
        if h and h[0] == "opt" and h[1] != first and h[2] == 1:
            return y, first, h[1]
    return None, first, None


def choices(m, id1, id2):
    _asks, decisions, _pins = m.load()
    by = {d["id"]: d.get("choice") for d in decisions}
    return by.get(id1), by.get(id2)


def click(pid, m):
    """Attach to the TUI's console, compute the target at its size, write press + release there."""
    import ctypes
    from ctypes import wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class SMALL_RECT(ctypes.Structure):
        _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                    ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]

    class CSBI(ctypes.Structure):
        _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD), ("wAttributes", W.WORD),
                    ("srWindow", SMALL_RECT), ("dwMaximumWindowSize", COORD)]

    class KEY_EVENT_RECORD(ctypes.Structure):
        _fields_ = [("bKeyDown", W.BOOL), ("wRepeatCount", W.WORD), ("wVirtualKeyCode", W.WORD),
                    ("wVirtualScanCode", W.WORD), ("uChar", W.WCHAR), ("dwControlKeyState", W.DWORD)]

    class MOUSE_EVENT_RECORD(ctypes.Structure):
        _fields_ = [("dwMousePosition", COORD), ("dwButtonState", W.DWORD),
                    ("dwControlKeyState", W.DWORD), ("dwEventFlags", W.DWORD)]

    class _EVENT(ctypes.Union):
        _fields_ = [("KeyEvent", KEY_EVENT_RECORD), ("MouseEvent", MOUSE_EVENT_RECORD)]

    class INPUT_RECORD(ctypes.Structure):
        _fields_ = [("EventType", W.WORD), ("Event", _EVENT)]

    k32.CreateFileW.restype = W.HANDLE
    k32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    invalid = W.HANDLE(-1).value
    k32.FreeConsole()
    if not k32.AttachConsole(W.DWORD(pid)):
        return "attach failed (error %d)" % ctypes.get_last_error()
    try:
        rw, share, existing = 0xC0000000, 0x3, 3
        conin = k32.CreateFileW("CONIN$", rw, share, None, existing, 0, None)
        conout = k32.CreateFileW("CONOUT$", rw, share, None, existing, 0, None)
        if conin in (None, invalid) or conout in (None, invalid):
            return "console handles failed (error %d)" % ctypes.get_last_error()
        csbi = CSBI()
        if not k32.GetConsoleScreenBufferInfo(W.HANDLE(conout), ctypes.byref(csbi)):
            return "screen buffer info failed (error %d)" % ctypes.get_last_error()
        win = csbi.srWindow
        cols, rows = win.Right - win.Left + 1, win.Bottom - win.Top + 1
        mode = W.DWORD()
        k32.GetConsoleMode(W.HANDLE(conin), ctypes.byref(mode))
        say("console_cols_rows", "%dx%d" % (cols, rows))
        say("console_input_mode", "0x%x (ENABLE_MOUSE_INPUT=0x10 %s)"
            % (mode.value, "set" if mode.value & 0x10 else "NOT set"))
        y, id1, id2 = target(m, cols, rows)
        say("target_row", y)
        if y is None:
            return "no target row (option 2 of a decision the keys cannot reach) at %dx%d" % (cols, rows)
        recs = (INPUT_RECORD * 2)()
        for i, buttons in enumerate((0x1, 0x0)):          # FROM_LEFT_1ST_BUTTON_PRESSED, then released
            recs[i].EventType = 0x2                         # MOUSE_EVENT
            recs[i].Event.MouseEvent.dwMousePosition = COORD(win.Left + 6, win.Top + y)
            recs[i].Event.MouseEvent.dwButtonState = buttons
        written = W.DWORD()
        if not k32.WriteConsoleInputW(W.HANDLE(conin), recs, 2, ctypes.byref(written)):
            return "WriteConsoleInputW failed (error %d)" % ctypes.get_last_error()
        say("mouse_records_written", written.value)
        k32.CloseHandle(W.HANDLE(conin))
        k32.CloseHandle(W.HANDLE(conout))
        return (id1, id2)
    finally:
        k32.FreeConsole()


def inner(dry):
    m = load_tui()
    try:
        import curses  # noqa: F401
        have = True
    except ImportError:
        have = False
    say("curses_imports", have)
    say("tui_takes_curses_pane", bool(have and m.curses_available()))
    for q, opts in ((Q1, ("a1", "a2")), (Q2, ("b1", "b2"))):
        r = subprocess.run([sys.executable, "-X", "utf8", BOARD, "decide", q,
                            "--option", opts[0], "--option", opts[1]],
                           capture_output=True, text=True, timeout=60)
        if r.returncode:
            say("verdict", "FAIL stem-board decide rc %d: %s" % (r.returncode, r.stderr.strip()[-200:]))
            return 1
    # the seeding, shown: the two scratch decision ids and their state (a fresh board: both open)
    _asks, seeded, _pins = m.load()
    say("seeded", ",".join("%s:%s" % (d["id"], "open" if d.get("choice") is None else d.get("choice"))
                           for d in seeded) or "none")
    if sum(1 for d in seeded if d.get("choice") is None) < 2:
        say("verdict", "FAIL seeding did not leave two open decisions on the scratch board")
        return 1
    if dry:
        y, id1, id2 = target(m, 120, 30)
        say("target_row_at_120x30", y)
        say("keyboard_decision", id1)
        say("target_decision", id2)
        say("verdict", "DRY ok" if y is not None else "DRY FAIL no target row")
        return 0 if y is not None else 1
    if not have:
        say("verdict", "FAIL curses does not import in the venv (windows-curses not installed?)")
        return 1
    tui = subprocess.Popen([sys.executable, "-X", "utf8", TUI],
                           creationflags=subprocess.CREATE_NEW_CONSOLE)
    try:
        time.sleep(5)
        say("tui_running", tui.poll() is None)
        if tui.poll() is not None:
            say("verdict", "FAIL stem-board-tui exited rc %s before the click" % tui.returncode)
            return 1
        got = click(tui.pid, m)
        if not isinstance(got, tuple):
            say("verdict", "FAIL " + got)
            return 1
        id1, id2 = got
        c1, c2 = None, None
        for _ in range(20):
            time.sleep(0.5)
            c1, c2 = choices(m, id1, id2)
            if c2 is not None:
                break
        say("keyboard_decision_choice", c1)
        say("other_decision_choice", c2)
        if c2 == 1 and c1 is None:
            say("verdict", "PASS a click answered option 2 of a decision the keys cannot reach; the keyboard one stays open")
            return 0
        say("verdict", "FAIL the click did not land as option 2 of the other decision")
        return 1
    finally:
        if tui.poll() is None:
            tui.terminate()
            try:
                tui.wait(10)
            except subprocess.TimeoutExpired:
                pass


def main(argv):
    if "--inner" in argv:
        return inner("--dry-run" in argv)
    dry = "--dry-run" in argv
    say("check", "windows-board-mouse")
    if os.name != "nt" and not dry:
        say("verdict", "FAIL not Windows (use --dry-run elsewhere)")
        return 2
    t = tempfile.mkdtemp(prefix="w3board-")
    try:
        os.makedirs(os.path.join(t, "state"))
        if dry:
            vpy = sys.executable
        else:
            v = os.path.join(t, "venv")
            subprocess.run([sys.executable, "-m", "venv", v], check=True, timeout=300)
            vpy = os.path.join(v, "Scripts", "python.exe")
            # ONE exact version, wheels only (2.4.2, 2026-03-31: cp36-cp314 wheels), never an
            # unpinned install and never a source build on the machine
            r = subprocess.run([vpy, "-m", "pip", "install", "--quiet", "--only-binary", ":all:",
                                "windows-curses==" + WINDOWS_CURSES],
                               capture_output=True, text=True, timeout=600)
            say("rc_pip", r.returncode)
            if r.returncode:
                say("pip_tail", " | ".join(r.stderr.strip().splitlines()[-2:]))
                say("verdict", "FAIL windows-curses did not install into the scratch venv")
                return 1
        args = [vpy, "-X", "utf8", os.path.abspath(__file__), "--inner"] + (["--dry-run"] if dry else [])
        # through a PIPE: the inner process detaches from its console to attach to the TUI's, so its
        # output must never be a console handle
        r = subprocess.run(args, env=scratch_env(t), cwd=REPO, timeout=900,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                           errors="replace")
        sys.stdout.write(r.stdout)
        return r.returncode
    finally:
        shutil.rmtree(t, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
