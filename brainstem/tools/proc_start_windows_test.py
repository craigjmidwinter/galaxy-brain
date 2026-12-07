#!/usr/bin/env python3
"""_stem.proc_start on Windows: the process creation FILETIME, as the decimal string Claude Code writes as procStart.

A real Windows run measured it on a real Windows machine (tools/procstart_probe.py at gb d6f5b86): `procStart` is the decimal STRING of the creation FILETIME
(100 ns ticks since 1601-01-01), equal to GetProcessTimes' lpCreationTime; `startedAt` is epoch milliseconds. This drives the Windows branch off Windows
through a fake kernel32 (the shape of the pid_alive test): the exact value, the access mask, the handle always closed, every failure is "", a bad pid
never opens anything, os.name picks the branch, and uuid_from_session_dirs matches a record only on that exact string (a reused pid has a different
creation time).
usage: proc_start_windows_test.py            exit 0 / 1
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bin"))
os.environ["CC_COCKPIT_STATE"] = tempfile.mkdtemp(prefix="proc-start-win-test-")
import _stem as C  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


MEASURED = 134403924515392838           # the value the real record held (decimal string "134403924515392838")


class Fake:
    """kernel32: pid -> creation FILETIME (an int); a pid not in the table cannot be opened."""

    def __init__(self, table, times_ok=True):
        self.table, self.times_ok, self.calls, self.open = dict(table), times_ok, [], set()

    def OpenProcess(self, access, inherit, pid):
        self.calls.append(("OpenProcess", access, inherit, pid))
        if pid not in self.table:
            return 0
        self.open.add(1000 + pid)
        return 1000 + pid

    def GetProcessTimes(self, handle, created, exited, kernel, user):
        self.calls.append(("GetProcessTimes", handle))
        if not self.times_ok:
            return 0
        ft = self.table[handle - 1000]
        created._obj.dwLowDateTime = ft & 0xFFFFFFFF
        created._obj.dwHighDateTime = ft >> 32
        return 1

    def CloseHandle(self, handle):
        self.calls.append(("CloseHandle", handle))
        self.open.discard(handle)
        return 1


k = Fake({4242: MEASURED})
check("the creation FILETIME comes back as the exact decimal string", C._proc_start_windows(4242, k) == "134403924515392838", C._proc_start_windows(4242, k))
check("the handle is opened with PROCESS_QUERY_LIMITED_INFORMATION only, and always closed",
      k.calls[0] == ("OpenProcess", 0x1000, False, 4242) and k.calls[-1] == ("CloseHandle", 5242) and not k.open, k.calls)
edge = (0x01D8FFFF << 32) | 0xFFFFFFFF
check("both halves are unsigned: a low word with the top bit set is not negative", C._proc_start_windows(7, Fake({7: edge})) == str(edge))
check("a numeric string is returned, not an int", isinstance(C._proc_start_windows(4242, Fake({4242: MEASURED})), str))

k = Fake({4242: MEASURED})
check("a pid that cannot be opened is empty", C._proc_start_windows(999, k) == "" and k.calls == [("OpenProcess", 0x1000, False, 999)])
k = Fake({4242: MEASURED}, times_ok=False)
check("a failed GetProcessTimes is empty, and the handle is still closed", C._proc_start_windows(4242, k) == "" and k.calls[-1] == ("CloseHandle", 5242) and not k.open, k.calls)
k = Fake({4242: MEASURED})
check("a bad pid never opens anything", [C._proc_start_windows(p, k) for p in ("x", None, 0, -5, "")] == [""] * 5 and k.calls == [], k.calls)
check("a string pid is accepted", C._proc_start_windows("4242", Fake({4242: MEASURED})) == "134403924515392838")

# os.name picks the branch: nt goes to the Windows reader and never touches /proc; anything else is unchanged (Linux: ticks since boot)
seen, real_name, real_w = [], os.name, C._proc_start_windows
C._proc_start_windows = lambda pid, k32=None: seen.append(pid) or "WIN"
os.name = "nt"
try:
    got = C.proc_start(4242)
finally:
    os.name, C._proc_start_windows = real_name, real_w
check("on nt proc_start is the Windows reader", got == "WIN" and seen == [4242], (got, seen))
if sys.platform.startswith("linux"):
    check("on Linux proc_start still reads /proc field 22 (ticks since boot)", C.proc_start(os.getpid()).isdigit() and C.proc_start(os.getpid()) != "")

# the match itself: a record's procStart against the live value, exactly
d = tempfile.mkdtemp(prefix="proc-start-win-dirs-")
os.makedirs(os.path.join(d, "sessions"))
uid = "0123456789abcdef0123456789abcdef0123"[:8] + "-0000-4000-8000-" + "0" * 12
for pid, ps in ((4242, "134403924515392838"), (4243, "134403924515392839"), (4244, 134403924515392838)):
    with open(os.path.join(d, "sessions", "%d.json" % pid), "w", encoding="utf-8") as f:
        json.dump({"procStart": ps, "sessionId": uid, "startedAt": 1796000000000}, f)
k = Fake({4242: MEASURED, 4243: MEASURED, 4244: MEASURED})
live = lambda p: C._proc_start_windows(p, k)
check("a record whose procStart equals the live creation FILETIME matches", C.uuid_from_session_dirs([4242], [d], start=live) == uid)
check("a record one tick off (a reused pid) does not", C.uuid_from_session_dirs([4243], [d], start=live) == "")
check("an integer procStart is compared as its decimal string", C.uuid_from_session_dirs([4244], [d], start=live) == uid)
check("an unreadable live process matches nothing", C.uuid_from_session_dirs([4242], [d], start=lambda p: C._proc_start_windows(p, Fake({}))) == "")

print("proc_start_windows_test: %s" % ("FAIL: " + ", ".join(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
