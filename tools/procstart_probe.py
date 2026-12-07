#!/usr/bin/env python3
"""procstart_probe.py: what does Claude Code write as `procStart` in <config>/sessions/<pid>.json on THIS OS,
and which way of reading a process's start time reproduces it?

    python3 tools/procstart_probe.py [CONFIG_DIR ...]        (default: $CLAUDE_CONFIG_DIR or ~/.claude)

brainstem matches a session to a Claude process by comparing the record's procStart with the live process's start
time (_stem.uuid_from_session_dirs). `_stem.proc_start` reads /proc/<pid>/stat field 22 (clock ticks since boot),
which is measured equal on Linux and does not exist on macOS or Windows, so there the match never happens. This
measures what to compare with instead, from real records, before any code is written.
Since brainstem reads Windows too, it also prints brainstem's own reader (`_stem.proc_start`, the value stem-accounts compares) next to each live record
with its MATCH verdict, and a closing line: how many live records brainstem's reader matches. On macOS that reader is the empty string, so no record matches there.

READ-ONLY, and it prints only what it needs: for each record whose pid is a LIVE process it prints the pid, the
record's procStart (value, type), startedAt's type and the digit count of startedAt, pidDomain's shape (its hash is redacted), and every candidate start
time this OS offers next to a MATCH / near / no verdict. It never prints sessionId, cwd, name or any other field,
never opens a *.key file, and writes nothing. Exit 0 always (it is a measurement, not a test); it says what it found.
"""
import glob
import json
import os
import re
import subprocess
import sys
import time

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass


BRAINSTEM_READER = "brainstem _stem.proc_start (what stem-accounts compares with)"


def brainstem_value(pid):
    """What brainstem's own reader says for `pid`, or None when brainstem cannot be imported from here (a bare copy of this file)."""
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "brainstem", "bin"))
        import _stem
        return _stem.proc_start(pid)
    except Exception:                                    # noqa: BLE001 - a measurement tool: say nothing rather than crash
        return None


def candidates(pid):
    """{name: value} start-time spellings this OS can give for `pid` (strings or ints; absent when unavailable)."""
    out = {}
    mine = brainstem_value(pid)
    if mine is not None:
        out[BRAINSTEM_READER] = mine                    # "" means brainstem reads nothing here (macOS, or an unreadable pid)
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/%d/stat" % pid) as f:
                st = f.read()
            out["linux /proc stat field 22 (ticks since boot)"] = st[st.rindex(")") + 2:].split()[19]
        except (OSError, ValueError, IndexError):
            pass
    if sys.platform == "darwin":
        for name, fmt in (("darwin ps lstart", "lstart="), ("darwin ps etime", "etime="), ("darwin ps start", "start=")):
            try:
                v = subprocess.run(["ps", "-o", fmt, "-p", str(pid)], capture_output=True, text=True,
                                   timeout=10).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                continue
            if v:
                out[name] = v
                if fmt == "lstart=":
                    try:
                        t = time.mktime(time.strptime(re.sub(r"\s+", " ", v), "%a %b %d %H:%M:%S %Y"))
                        out["darwin lstart as epoch seconds"] = int(t)
                        out["darwin lstart as epoch ms"] = int(t) * 1000
                    except ValueError:
                        pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                try:
                    c, e, k, u = (wintypes.FILETIME() for _ in range(4))
                    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
                    if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                        ft = (c.dwHighDateTime << 32) | c.dwLowDateTime
                        out["windows creation FILETIME (100 ns since 1601)"] = ft
                        out["windows creation as epoch ms"] = (ft - 116444736000000000) // 10000
                        out["windows creation as epoch seconds"] = (ft - 116444736000000000) // 10000000
                finally:
                    k32.CloseHandle(h)
        except (OSError, AttributeError, ImportError):
            pass
    return out


def alive(pid):
    if os.name == "nt":
        return bool(candidates(pid))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def shape(domain):
    """pidDomain's SHAPE only: it embeds a machine-identifying hash, so a long hex run is printed as <hash>."""
    if not isinstance(domain, str):
        return repr(domain)
    return re.sub(r"[0-9a-fA-F]{12,}", "<hash>", domain)


def verdict(ps, cand):
    if str(ps) == str(cand):
        return "MATCH"
    try:
        a, b = float(ps), float(cand)
        if a and b and 0.5 < a / b < 2:
            return "near (ratio %.4f)" % (a / b)
    except (TypeError, ValueError):
        pass
    return "no"


def main(argv):
    dirs = argv or [os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")]
    print("os=%s platform=%s python=%s" % (os.name, sys.platform, sys.version.split()[0]))
    seen = 0
    hits = {"n": 0}
    for d in dirs:
        files = sorted(glob.glob(os.path.join(d, "sessions", "*.json")))
        print("config dir has %d session record(s)" % len(files))
        for path in files:
            name = os.path.basename(path)
            if not re.match(r"^[0-9]+\.json$", name):
                continue
            pid = int(name[:-5])
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(fd, encoding="utf-8") as f:
                    rec = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict) or not alive(pid):
                continue
            seen += 1
            ps, sa = rec.get("procStart"), rec.get("startedAt")
            print("pid %d: procStart=%r (%s)  startedAt type=%s digits=%s  pidDomain=%s"
                  % (pid, ps, type(ps).__name__, type(sa).__name__,
                     len(str(sa)) if isinstance(sa, (int, float)) else "n/a", shape(rec.get("pidDomain"))))
            cand = candidates(pid)
            if not cand:
                print("  no start-time source on this OS was readable for this pid")
            for k, v in cand.items():
                vd = verdict(ps, v)
                if k == BRAINSTEM_READER and vd == "MATCH" and v != "":
                    hits["n"] += 1
                print("  %-52s %-34r %s" % (k, v, vd))
    if seen:
        print("brainstem proc_start equals the live record's procStart for %d of %d live record(s)%s"
              % (hits["n"], seen, "" if hits["n"] == seen else "  <-- the match in uuid_from_session_dirs would FAIL for the rest"))
    print("probe: %d live record(s) examined%s" % (seen, "" if seen else
          " (none: start Claude Code in this account, then run again; nothing was measured)"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
