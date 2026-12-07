#!/usr/bin/env python3
"""Build a tmux.exe that ENFORCES a private server: it runs the real multiplexer with `-L <label>` added
unless the caller's own global options already name a server (-L or -S). For the galaxy-brain suite job on
the real Windows machine (tools/check_windows_gb_suite.ps1), whose default psmux server may hold live
sessions: a test that runs a bare `tmux` must never reach it.

Why an .exe and not a .cmd: `shutil.which("tmux")` finds only PATHEXT names, and a .cmd puts cmd.exe in
front of every argument (it reinterprets | ^ % in tmux format strings, and the run at gb 9493f1b's .cmd
added a second -L to tests that pass their own). This is pip's console-script form: distlib's Windows
launcher (shipped inside pip as t64.exe), then a `#!"<python.exe>"` line, then a zip whose __main__.py is
the shim. The launcher runs `<python.exe> <this exe> <args>` with the argv intact, and the shim calls the
real binary with a list (CreateProcess, no shell). Nothing is installed: the exe is written to --out.

usage:
  python tools/make_tmux_shim.py --real C:\\...\\psmux.exe --label gbsuiteXXXX --out C:\\...\\bin
exit 0 and `shim=launcher` on success; exit 3 and `shim=unavailable <why>` when pip's launcher is not
there (the caller falls back and says so).
"""
import argparse
import io
import os
import platform
import struct
import sys
import zipfile

#: tmux's global options that take a value (`tmux [-2CDlNuVv] [-c cmd] [-f file] [-L name] [-S path]
#: [-T features] command ...`).
VALUED = ("-c", "-f", "-L", "-S", "-T")

SHIM = r'''import subprocess, sys
REAL = %(real)r
LABEL = %(label)r
VALUED = %(valued)r


def names_a_server(args):
    """True when the leading global options carry -L or -S (joined or separate)."""
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        a = args[i]
        if a in ("-L", "-S") or a[:2] in ("-L", "-S"):
            return True
        if a in VALUED:
            i += 2
            continue
        i += 1
    return False


def main(argv):
    args = list(argv)
    if not names_a_server(args):
        args = ["-L", LABEL] + args
    return subprocess.call([REAL] + args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


def shim_source(real, label):
    return SHIM % {"real": real, "label": label, "valued": VALUED}


def launcher():
    """distlib's console launcher bytes from pip's vendored copy, or None."""
    try:
        import pip._vendor.distlib as d
    except ImportError:
        return None
    bits = "64" if struct.calcsize("P") == 8 else "32"
    arm = "-arm" if "ARM" in platform.machine().upper() else ""
    path = os.path.join(os.path.dirname(d.__file__), "t%s%s.exe" % (bits, arm))
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        return f.read()


def build(real, label, python, head):
    """The exe bytes: launcher + shebang + zip(__main__.py)."""
    exe = '"%s"' % python if " " in python else python
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("__main__.py", shim_source(real, label))
    return head + ("#!%s\n" % exe).encode("utf-8") + buf.getvalue()


def selftest():
    """The shim's rule and the exe's layout, on any OS (the launcher head is faked)."""
    ns = {"__name__": "shim"}
    exec(compile(shim_source("C:\\x\\psmux.exe", "gbsuite1"), "shim", "exec"), ns)
    f = ns["names_a_server"]
    for args, want in ((["ls"], False), (["-L", "t", "ls"], True), (["-Lt", "ls"], True),
                       (["-S", "/s", "ls"], True), (["-Sx"], True), (["-f", "/dev/null", "ls"], False),
                       (["-f", "/dev/null", "-L", "t", "ls"], True), (["-V"], False),
                       (["list-sessions", "-F", "#{a}|#{b}"], False),
                       (["new-session", "-d", "-L", "x"], False),     # -L AFTER the command is not global
                       (["-c", "-L", "ls"], False), ([], False)):
        assert f(args) is want, (args, want)
    blob = build("C:\\x\\psmux.exe", "gbsuite1", "C:\\Program Files\\Python312\\python.exe", b"MZhead")
    assert blob.startswith(b'MZhead#!"C:\\Program Files\\Python312\\python.exe"\n'), blob[:60]
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        src = z.read("__main__.py").decode("utf-8")
    assert "gbsuite1" in src and "psmux.exe" in src
    print("make_tmux_shim selftest ok")
    return 0


def main(argv=None):
    if argv is None and sys.argv[1:] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser()
    ap.add_argument("--real", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--launcher", help=argparse.SUPPRESS)       # test seam: a file to use as the head
    a = ap.parse_args(argv)
    if not a.label.replace("-", "").replace("_", "").isalnum():
        print("shim=unavailable bad label")
        return 2
    if a.launcher:
        with open(a.launcher, "rb") as f:
            head = f.read()
    else:
        head = launcher()
    if head is None:
        print("shim=unavailable no distlib launcher in pip")
        return 3
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "tmux.exe"), "wb") as f:
        f.write(build(a.real, a.label, sys.executable, head))
    print("shim=launcher")
    return 0


if __name__ == "__main__":
    sys.exit(main())
