"""Process identity and spawning — the two mechanics that make a claim reuse-proof.

Two facts drive everything in this module.

**A bare pid is not an identity.** Pids recycle. A claim that records only a pid will,
after a reboot or a busy week, find *some other* process wearing that number and conclude
the job is still running — or worse, conclude a dead job is alive and never report it, or
attach a result to a stranger's process. So a claim records `(pid, pid_start)` and
`alive()` demands both match. Linux reads field 22 (`starttime`) of `/proc/<pid>/stat`;
darwin reads `ps -o lstart=`; win32 asks PowerShell for `Win32_Process.CreationDate`
(CONTRACT §17.2 — there is no `/proc` and no `ps -o lstart=` there, and without a real
start-time on Windows at-most-one-attempt has no reuse-proof identity to stand on).
PROPOSALS §1.3 says to name that platform difference now rather than discover the Mac case
during the second proof, so all three branches live here and all three are injectable — the
runner ships to Ubuntu 20.04 and to a Windows desktop while this is developed on darwin, and
a branch that cannot be exercised is a branch that is not tested.

**The child's output must be in a file from the first instant, never a pipe we hold.**
This is the requirement PLAN D-10 leaves implicit and CONTRACT §4.3 makes explicit. After a
runner-daemon restart the surviving child is reparented to init and is no longer waitable;
adoption is then "poll pid+pid_start, read the child's own output file, emit exactly one
result". If the output had been in the dead daemon's pipe, that pipe died with it, adoption
would be unimplementable, and D-18's acceptance chain could only ever be satisfied by the
failure branch. Hence `spawn_to_file`, `start_new_session=True` (win32:
`CREATE_NEW_PROCESS_GROUP`, §17.2), and mode 0600 on the log (§6: the log is the one surface
where a `needs:` value could linger).

WHAT ON WIN32 HAS NEVER RUN ON WIN32
------------------------------------
Everything Windows-specific in this module was written on darwin and is reachable from a
darwin test only through the injection seams (`platform=`, `win32_reader=`,
`popen_factory=`, `runner=`). The lines that cannot be faked — `CreateProcess` honouring
`creationflags`, PowerShell actually existing, `taskkill.exe` actually walking a tree — are
listed in the W17 report. The seams exist so the *parse* and the *control flow* are tested
now and only the syscall is left to confirm on the box.
"""
from __future__ import annotations

import datetime
import os
import re
import shutil
import subprocess
import sys
import types

# /proc/<pid>/stat field numbers are 1-based in proc(5): 1=pid, 2=comm, 3=state, ...,
# 22=starttime. Field 2 is the only one that can contain spaces and parentheses, so
# everything from field 3 onward is parsed relative to the LAST ')' — see
# starttime_from_proc_stat.
STARTTIME_FIELD = 22
_FIRST_FIELD_AFTER_COMM = 3

# --- win32 (CONTRACT §17) ----------------------------------------------------
#
# Everything below is named here rather than inline at each use site so that `labels.py` and
# `runner.py` share ONE definition of "how this fabric talks to win32". Two copies of a
# `taskkill` invocation is two things to fix when the first real box disagrees with us.

#: `subprocess.CREATE_NEW_PROCESS_GROUP`, with the literal bit as the fallback because the
#: attribute does not exist in the POSIX build of `subprocess` — and this module is developed
#: on darwin, where reading it directly would be an AttributeError at import time. 0x00000200
#: is the documented value of the win32 process-creation flag of that name. The flag is what
#: makes the child's pid *also* a process-group id, which is the only reason
#: `os.kill(pid, CTRL_BREAK_EVENT)` can reach the tree (§17.1) — so it belongs at spawn time,
#: not at cancel time.
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)

#: The native constants exist only in CPython's win32 build.  Keep their documented literal
#: values as fallbacks so the injected win32 branch remains testable on POSIX, just like
#: `CREATE_NEW_PROCESS_GROUP` above.
STARTF_USESHOWWINDOW = getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
SW_HIDE = getattr(subprocess, "SW_HIDE", 0)

#: Spelled WITH the `.exe`, and that is not decoration: `CreateProcess` does not apply
#: `PATHEXT`, so a bare `"powershell"` in an argv that never goes through a shell does not
#: resolve. (The same fact is why `argv[0] = "claude"` is a problem on win32 — see
#: `spawn_to_file`.) `-NoProfile` because a profile can add a second of startup and can redefine
#: cmdlets; `-NonInteractive` so a mis-typed script can never sit waiting for input in a daemon
#: that has no console to be waiting on.
POWERSHELL = "powershell.exe"
POWERSHELL_FLAGS = ("-NoProfile", "-NonInteractive", "-Command")

#: The start-time question, asked so the ANSWER'S FORMAT IS OURS AND NOT THE LOCALE'S.
#:
#: `$d.ToString()` on a machine set to de-DE prints `17.08.2026 16:53:01`; on en-US
#: `8/17/2026 4:53:01 PM`. Comparing two readings of the same process across a daemon restart
#: that changed nothing but the culture would then look like a pid reuse, and a pid reuse
#: means `alive()` says False and reconciliation reports a running job failed. So the format
#: is forced with the round-trip specifier ('o') under `InvariantCulture`, after
#: `ToUniversalTime()` so a DST boundary cannot renumber a live process's start.
#:
#: CIM first, `Get-Process` second: `Get-CimInstance Win32_Process` is the documented source
#: (§17.2) and works for another user's process when elevated, but it needs the WMI service
#: up. `(Get-Process -Id N).StartTime` needs no service and is the honest fallback; it throws
#: for a process whose start-time this token cannot read, which lands as "" — the conservative
#: answer, because "" is never alive and an unidentifiable process must not be adopted.
#:
#: `exit 1` for "no such process" keeps a missing pid a *normal* answer with an empty stdout,
#: matching `run_ps_lstart`'s contract rather than inventing a second one.
WIN32_START_SCRIPT = (
    "$ErrorActionPreference='Stop'; $d=$null; "
    "try { $p = Get-CimInstance Win32_Process -Filter 'ProcessId=%(pid)d' -ErrorAction Stop; "
    "if ($p) { $d = $p.CreationDate } } catch { $d = $null }; "
    "if (-not $d) { try { $d = (Get-Process -Id %(pid)d -ErrorAction Stop).StartTime } "
    "catch { $d = $null } }; "
    "if (-not $d) { exit 1 }; "
    "[Console]::Out.Write($d.ToUniversalTime().ToString('o', "
    "[System.Globalization.CultureInfo]::InvariantCulture))"
)

#: PowerShell's cold start is hundreds of milliseconds and can be seconds on a box that is
#: busy running the job we are asking about. Ten (the `ps` timeout) would turn a slow answer
#: into "" — i.e. into "that job is dead" — so this one is deliberately longer. It is still
#: bounded: reconciliation must finish.
WIN32_START_TIMEOUT_S = 20

#: `taskkill /T /F /PID n`: /T the tree, /F no-questions. §17.1 prefers a Job Object because
#: membership is inherited and cannot be escaped, while /T walks a *snapshot* and can miss a
#: process spawned during the walk — but a Job Object needs `ctypes` against kernel32, and
#: `ctypes` code that has never run is worse than a documented race in code that has at least
#: been parsed everywhere. The race is real and stated: see `taskkill_tree`.
TASKKILL = "taskkill.exe"
TASKKILL_TIMEOUT_S = 20
WIN32_ACL_TIMEOUT_S = 20

#: `SUCCESS: The process with PID 4242 (child process of PID 1000) has been terminated.`
#: The FIRST pid on the line is the process that died; the second is only its parent, so a
#: naive findall would credit `taskkill` with killing pids it merely mentioned.
_TASKKILL_PID_RE = re.compile(r"\bPID[:\s]+\"?(\d+)")

#: `2026-08-17T16:53:01.1234567Z`, `2026-08-17T09:53:01.1234567-07:00`, and the space-separated
#: shape a `Get-Date -Format` variant could produce.
_WIN32_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?"
    r"(Z|[+-]\d{2}:?\d{2})?$")

#: WMI/DMTF: `yyyymmddHHMMSS.mmmmmm±UUU`, where UUU is the offset from UTC in MINUTES (not
#: hours) — `20260817095301.123456-420` is 09:53 local at UTC-7. `Get-WmiObject` and `wmic`
#: return this shape verbatim, so a runner whose PowerShell is old enough to hand us DMTF is
#: still understood rather than silently compared byte-for-byte against an ISO reading.
_WIN32_DMTF_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\.(\d{1,6}))?([+-]\d{3,4})$")

#: The canonical form this module emits. Recognised on the way IN too, so re-canonicalising a
#: value already read out of a claim record is a no-op rather than a corruption.
_WIN32_CANON_RE = re.compile(r"^\d{8}T\d{6}\.\d{6}Z$")

# Popen objects for children we spawned, keyed by pid. They are kept alive on purpose:
# subprocess reaps garbage-collected-but-still-running children opportunistically inside
# later Popen() calls, and a reaped child is a child the runner daemon can no longer
# waitpid() for. Holding the reference keeps the wait status ours until someone collects it.
_SPAWNED = {}


def current_platform():
    """`sys.platform`, wrapped so tests can talk about a platform they are not running on.

    Every dispatch in this module takes the platform as an argument defaulting to this, so
    the Linux branch is exercised on darwin and vice versa. The alternative — trusting that
    the untested branch works because it looks right — is how the runner gets written
    Linux-only by accident.
    """
    return sys.platform


def is_windows(platform=None):
    """True for native win32; deliberately False for cygwin, msys and WSL.

    CONTRACT §17 opens by saying WSL is not Windows coverage: it is a Linux kernel with
    `/proc`, real signals, process groups and `/bin/sh`, and `sys.platform` there is `linux`.
    cygwin and msys report `cygwin`/`msys` and also provide `/proc`, so the prefix test below
    correctly leaves them on the POSIX branch — a cygwin python reading `Win32_Process` would
    be answering a question it did not need to ask.

    `startswith("win")` rather than `== "win32"` so that a hypothetical `win64` platform string
    and a test spelling it `windows` both land where they mean to.
    """
    plat = current_platform() if platform is None else platform
    return str(plat).lower().startswith("win")


def group_spawn_kwargs(platform=None):
    """The `Popen` kwargs that put a child in its own signallable group, per platform.

    One function, two callers (`spawn_to_file` here, `labels._probe_ok`), because the two
    must not drift: POSIX gets `start_new_session=True`, win32 gets
    `creationflags=CREATE_NEW_PROCESS_GROUP` and a hidden `STARTUPINFO`.

    THE TWO MISTAKES ARE NOT SYMMETRIC, and this is why the dispatch had to be explicit rather
    than "pass both and let the platform ignore what it does not want" (measured against
    CPython's `subprocess`, 2026-08-17):

    * a non-zero `creationflags` on POSIX raises `ValueError("creationflags is only supported
      on Windows platforms")` — loud, immediate, obvious;
    * `start_new_session=True` on win32 is **silently ignored**. CPython's win32
      `_execute_child` receives it as a parameter literally named `unused_start_new_session`.

    So the old code did not fail on Windows; it *worked* while giving the child no new process
    group at all. That is the worse of the two failures, because `CTRL_BREAK_EVENT` then has
    nothing to reach and the only kill available is `TerminateProcess` on a single process out
    of the agent's tree (§17.1) — a cancellation that appears to work and leaves grandchildren
    holding the worktree.

    Returned as a fresh dict every time: the caller `update()`s it into its own kwargs and
    a shared constant would be one careless mutation away from a child with no group at all.
    """
    if is_windows(platform):
        # STARTUPINFO and its constants are exposed by subprocess only on win32.  The
        # SimpleNamespace fallback preserves this module's deliberate POSIX injection seam;
        # a real Windows spawn always receives the native subprocess.STARTUPINFO instance.
        # Do not replace this with CREATE_NO_WINDOW: detaching from the console would make
        # the CTRL_BREAK cancellation path unable to reach the process group.
        startupinfo_type = getattr(subprocess, "STARTUPINFO", types.SimpleNamespace)
        startupinfo = startupinfo_type()
        startupinfo.dwFlags = STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = SW_HIDE
        return {
            "creationflags": CREATE_NEW_PROCESS_GROUP,
            "startupinfo": startupinfo,
        }
    return {"start_new_session": True}


def windows_spawn_argv(argv, which=None, environ=None):
    """Resolve PATHEXT and safely wrap .cmd/.bat entry points for CreateProcess.

    CreateProcess does not resolve `codex` to `codex.cmd`, and it cannot execute a batch
    file even when the extension is explicit.  Executables are resolved to their concrete
    path; batch entry points go through the system command processor with every argument
    quoted so cmd metacharacters in an agent prompt remain data.
    """
    argv = [str(a) for a in argv]
    if not argv:
        return argv
    find = which or shutil.which
    resolved = find(argv[0]) or argv[0]
    command = [resolved] + argv[1:]
    if resolved.lower().endswith((".cmd", ".bat")):
        def cmd_quote(value):
            rendered = subprocess.list2cmdline([str(value)])
            if not rendered.startswith('"'):
                rendered = '"' + rendered.replace('"', '\\"') + '"'
            return rendered
        env = environ or os.environ
        comspec = env.get("COMSPEC") or r"C:\Windows\System32\cmd.exe"
        # Passing the command after /c as a list element makes CPython escape its quotes
        # with backslashes while constructing CreateProcess' command line.  cmd.exe does
        # not use backslash as its quote escape, so it then looks for a program literally
        # named \"path\".  Hand CreateProcess the complete command line instead; the extra
        # outer quote pair is cmd.exe's documented /s /c boundary around a quoted command.
        payload = " ".join(cmd_quote(a) for a in command)
        return subprocess.list2cmdline([comspec, "/d", "/s", "/c"]) + " \"" + payload + "\""
    return command


def _canonical_win32(year, month, day, hour, minute, second, micro, offset_minutes):
    """`20260817T165301.123456Z` — one comparable spelling of one instant.

    Normalising to UTC is what lets a CIM reading and a `Get-Process` reading, or a reading
    taken before and after a DST change, compare equal. `datetime` is used only for the
    offset arithmetic (borrowing across a month or year boundary is not something to hand-roll)
    and never for anything the value's opacity depends on.
    """
    try:
        stamp = datetime.datetime(year, month, day, hour, minute, second, micro)
    except ValueError:
        return ""
    stamp = stamp - datetime.timedelta(minutes=offset_minutes)
    return "%04d%02d%02dT%02d%02d%02d.%06dZ" % (
        stamp.year, stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second,
        stamp.microsecond)


def _micros(digits):
    """Fractional seconds -> whole microseconds, truncated, never rounded.

    Truncation is the point, not laziness. `.ToString('o')` prints 100-nanosecond ticks (seven
    digits) while DMTF carries six, and truncating the seventh is exactly the relationship
    between the two: `ticks // 10 == microseconds`. Rounding would make the same process read
    as two different processes depending on which source answered — i.e. as a pid reuse.
    """
    if not digits:
        return 0
    return int((digits + "000000")[:6])


def starttime_from_filetime(low, high):
    """A Windows FILETIME pair -> the same canonical UTC identity used by CIM.

    FILETIME is an unsigned 64-bit count of 100ns ticks since 1601-01-01 UTC. Python's
    datetime carries microseconds, so the sub-microsecond remainder is deliberately
    truncated just like `_micros` truncates CIM's seventh fractional digit.
    """
    try:
        ticks = (int(high) << 32) | int(low)
        if ticks <= 0:
            return ""
        stamp = datetime.datetime(1601, 1, 1) + datetime.timedelta(
            microseconds=ticks // 10)
    except (TypeError, ValueError, OverflowError):
        return ""
    return "%04d%02d%02dT%02d%02d%02d.%06dZ" % (
        stamp.year, stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second,
        stamp.microsecond)


def win32_start_from_handle(process):
    """Creation identity from a retained Popen handle, or "" if unavailable.

    Unlike a PID lookup, the handle remains queryable after a very short-lived child exits.
    That closes the spawn/query race without weakening reuse-proof identity.
    """
    handle = getattr(process, "_handle", None)
    if handle is None:
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        created = wintypes.FILETIME()
        exited = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        ok = ctypes.windll.kernel32.GetProcessTimes(
            int(handle), ctypes.byref(created), ctypes.byref(exited),
            ctypes.byref(kernel), ctypes.byref(user))
        if not ok:
            return ""
        return starttime_from_filetime(created.dwLowDateTime, created.dwHighDateTime)
    except (AttributeError, OSError, TypeError, ValueError):
        return ""


def starttime_from_win32(text):
    """A win32 `CreationDate`/`StartTime` string -> one canonical UTC stamp, or "".

    Accepts three shapes, because three are real:

    * the round-trip ISO this module's own script forces (`2026-08-17T16:53:01.1234567Z`);
    * ISO with a numeric offset, which is what `.ToString('o')` prints when somebody drops the
      `ToUniversalTime()` — accepted rather than rejected because the offset makes it
      unambiguous, and refusing it would turn a cosmetic script edit into "every Windows job
      is dead";
    * WMI/DMTF `20260817095301.123456-420`, which `Get-WmiObject` and `wmic` return verbatim.

    Anything else comes back merely whitespace-normalised rather than dropped: an unrecognised
    format still compares equal to *itself*, so an unknown PowerShell build degrades to "works
    as long as nothing changes" instead of to "no job on this machine can ever be adopted".
    That is a deliberate asymmetry — the failure mode of returning "" here is a live job
    reported failed, and the failure mode of passing the text through is a mixed-format
    comparison that only occurs if the source changes mid-flight.

    A NOTE ON `pid_start`'S "OPAQUE, NOTHING MAY PARSE THESE VALUES" RULE. This function parses
    one, so the rule is now narrower than it was: nothing *outside* this module may parse or
    order a start-time, and win32 is the platform where this module must, because CIM, WMI and
    a dropped `ToUniversalTime()` spell one instant three ways. linux jiffies and darwin's
    `lstart` need no such treatment because each platform has exactly one spelling. The value
    handed to a caller remains opaque and equality-only.
    """
    raw = normalize_start(text)
    if not raw:
        return ""
    if _WIN32_CANON_RE.match(raw):
        return raw
    match = _WIN32_ISO_RE.match(raw)
    if match:
        year, month, day, hour, minute, second, frac, zone = match.groups()
        offset = 0
        if zone and zone not in ("Z", "z"):
            sign = -1 if zone[0] == "-" else 1
            body = zone[1:].replace(":", "")
            offset = sign * (int(body[:2]) * 60 + int(body[2:4]))
        return _canonical_win32(int(year), int(month), int(day), int(hour), int(minute),
                                int(second), _micros(frac), offset)
    match = _WIN32_DMTF_RE.match(raw)
    if match:
        year, month, day, hour, minute, second, frac, zone = match.groups()
        # DMTF's offset is in MINUTES. Reading it as hours puts a US-Pacific process seven
        # hours' worth of days away from itself.
        offset = int(zone)
        return _canonical_win32(int(year), int(month), int(day), int(hour), int(minute),
                                int(second), _micros(frac), offset)
    return raw


def run_powershell_start(pid, runner=None):
    """win32's start-time via PowerShell, or "" when the pid is gone (§17.2).

    `runner` takes `(argv, timeout_s)` and returns `(returncode, stdout_text)`. It exists so a
    darwin test can drive this function with a real captured Windows answer instead of
    skipping it: there is no `powershell.exe` here, and a branch that only runs in production
    is a branch nobody has read carefully.

    A non-zero exit is "" — no such process — not an exception, for the same reason
    `run_ps_lstart` treats it that way: reconciliation asks about processes precisely because
    they may have died.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    argv = [POWERSHELL]
    argv.extend(POWERSHELL_FLAGS)
    argv.append(WIN32_START_SCRIPT % {"pid": pid})
    run = runner or _run_captured
    code, out = run(argv, WIN32_START_TIMEOUT_S)
    if code != 0:
        return ""
    return starttime_from_win32(out)


def _run_captured(argv, timeout_s):
    """`(returncode, stdout_text)`; `(-1, "")` if the command could not run at all.

    stderr is discarded rather than captured: the only two commands routed through here are
    the start-time query and `taskkill`, and neither has anything to say that this daemon
    should be putting in a log next to a job's identity.
    """
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, timeout=timeout_s)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return -1, ""
    return completed.returncode, completed.stdout.decode("utf-8", "replace")


def taskkill_terminated_pids(text):
    """The pids `taskkill` said it terminated, from its own stdout.

    `SUCCESS: The process with PID 4242 (child process of PID 1000) has been terminated.`
    carries two pids and only the first died, so this reads the first per SUCCESS line and
    ignores ERROR lines entirely (`ERROR: The process "4242" not found.` is the normal answer
    for a tree that already collapsed).

    This is evidence for the `job-cancelled` payload, NOT proof: it is the killer's own report,
    and §17.1 requires the *test* to confirm the tree died by independent enumeration. What it
    buys is a human reading the bus being able to see that four processes went down rather than
    one, which is the difference between a cancelled agent and a cancelled agent's orphans.
    """
    pids = []
    for line in str(text or "").splitlines():
        if not line.strip().upper().startswith("SUCCESS"):
            continue
        match = _TASKKILL_PID_RE.search(line)
        if match:
            pids.append(int(match.group(1)))
    return pids


def taskkill_tree(pid, runner=None):
    """`taskkill /T /F /PID <pid>` — stage 2 of §17.1. Returns `(returncode, [pids])`.

    Kills the tree, because `TerminateProcess` (which is what both `Popen.terminate()` and
    `Popen.kill()` reach on win32) kills exactly one process and `claude` spawns children. A
    naive port of the POSIX habit leaves grandchildren holding a worktree open, and on Windows
    an open handle means the worktree cannot even be deleted.

    KNOWN RACE, stated rather than hidden: /T walks a snapshot of the tree, so a process
    spawned by a descendant *during* the walk is not in the snapshot and survives. A Job Object
    (`TerminateJobObject`) has no such hole because membership is inherited — §17.1 names it as
    the more correct mechanism and it is the intended successor here. It is not what ships
    today because it requires `ctypes` calls into kernel32 that cannot be exercised from this
    laptop at all, and untested `ctypes` in the cancellation path is a worse trade than a
    documented race in a command line.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return -1, []
    if pid <= 0:
        return -1, []
    run = runner or _run_captured
    code, out = run([TASKKILL, "/T", "/F", "/PID", str(pid)], TASKKILL_TIMEOUT_S)
    return code, taskkill_terminated_pids(out)


def _forget_collected():
    """Drop registry entries whose status somebody has already collected.

    Deliberately does NOT poll: polling reaps, a child's wait status can only be read once,
    and stealing it from the runner daemon would turn a finished job into an unexplainable
    one. So an entry is released only after its owner has read `returncode` itself. A daemon
    that never collects its children leaks entries here — and leaks zombies, which is the
    louder symptom of the same bug.
    """
    for pid in [p for p, obj in list(_SPAWNED.items()) if obj.returncode is not None]:
        _SPAWNED.pop(pid, None)


def normalize_start(text):
    """Collapse a start-time string to a single canonical form.

    darwin's `ps -o lstart=` pads the day of month ("Sun Aug  3 ..." vs "Sun Aug 17 ..."),
    so byte-equality of two readings of the same process can fail on whitespace alone. Every
    value that enters a claim record and every value compared against one passes through
    here, so the padding can never masquerade as a pid reuse.
    """
    if not text:
        return ""
    return " ".join(str(text).split())


def starttime_from_proc_stat(text):
    """Field 22 of a `/proc/<pid>/stat` line, or "" if it cannot be read.

    Parsed from the LAST ')' rather than by splitting on whitespace, because field 2 is the
    executable's `comm` in parentheses and comm may itself contain spaces and parentheses —
    a process named `my ) prog` shifts every later field if you split naively. This is a
    real bug, not a hypothetical: any interpreter or wrapper is free to set such a comm, and
    the failure mode is a silently wrong start-time, which means a claim that never matches
    and a job reported failed while it runs.
    """
    if not text:
        return ""
    close = text.rfind(")")
    if close < 0:
        return ""
    fields = text[close + 1:].split()
    index = STARTTIME_FIELD - _FIRST_FIELD_AFTER_COMM
    if len(fields) <= index:
        return ""
    return normalize_start(fields[index])


def read_proc_stat(pid):
    """The raw `/proc/<pid>/stat` line, or "" when the pid is gone or /proc is absent.

    A missing pid is the normal answer, not an error: reconciliation asks about processes
    precisely because they may have died.
    """
    try:
        with open("/proc/%d/stat" % int(pid), "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except (OSError, ValueError, TypeError):
        return ""


def run_ps_lstart(pid):
    """darwin's start-time: `ps -o lstart= -p <pid>`, or "" when the pid is gone.

    `lstart` is the absolute start time ("Sun Aug 17 09:53:01 2026"); `etime`/`start` are
    relative or truncated and cannot be compared across a daemon restart. A non-zero exit
    means no such process, which is a "" answer, not an exception.
    """
    try:
        proc = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=10)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return normalize_start(proc.stdout.decode("utf-8", "replace"))


def pid_start(pid, platform=None, procfs_reader=None, ps_reader=None, win32_reader=None):
    """An opaque, comparable start-time string for `pid`; "" if the pid is gone.

    Opaque on purpose: nothing may parse or order these values. They exist for one
    operation — equality against the value stored in a claim record — and the three platforms
    produce entirely different text ("8675309" jiffies, "Sun Aug 17 09:53:01 2026",
    "20260817T165301.123456Z").

    Three branches, one rule. linux reads `/proc`, win32 asks PowerShell (§17.2), and
    everything else falls through to `ps`, which is POSIX enough for darwin and the BSDs. A
    platform where none works returns "", which reads as "not alive" — the conservative
    answer, because `alive()` licenses *adoption*, and adopting a process we cannot identify
    means attaching a job's result to whatever now holds that pid.

    The win32 branch is checked BEFORE the `ps` fallthrough and not after: `ps` is absent on
    win32, so the old fallthrough silently produced "" for every pid, which reads as "every
    Windows job is already dead". That is a wrong answer that looks like a safe one, and it is
    precisely what §17.2 named.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    plat = current_platform() if platform is None else platform
    if str(plat).startswith("linux"):
        reader = procfs_reader or read_proc_stat
        return starttime_from_proc_stat(reader(pid))
    if is_windows(plat):
        reader = win32_reader or run_powershell_start
        # Canonicalised again on the way through: `run_powershell_start` already did it, and
        # an injected reader handing back a raw `CreationDate` should get the same treatment.
        # `starttime_from_win32` is idempotent, so the double call is free.
        return starttime_from_win32(reader(pid))
    reader = ps_reader or run_ps_lstart
    return normalize_start(reader(pid))


def alive(pid, want_start, start_reader=None):
    """True only if `pid` exists AND its start-time equals `want_start`.

    The AND is the whole point (CONTRACT §4.3): a matching pid with a different start-time
    is a *recycled* pid — a different process — and calling that "alive" is exactly how a
    dead job looks alive and a job silently runs twice or never gets reported.

    An empty `want_start` is never alive. A claim that failed to record a start-time cannot
    be verified, and an unverifiable claim must not be adopted; reconciliation will report
    it failed with the missing evidence stated, which is an honest answer a human can read.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    want = normalize_start(want_start)
    if not want:
        return False
    reader = start_reader or pid_start
    return normalize_start(reader(pid)) == want


def restrict_windows_acl(path, runner=None, environ=None):
    """Replace inheritance with an explicit owner/SYSTEM/Administrators ACL.

    `/grant:r` alone is insufficient because it replaces rules only for the named principal
    and leaves pre-existing untrusted ACEs intact. So the script GRANTS the three trusted SIDs
    FIRST, then removes inheritance, then removes every untrusted principal.

    THE ORDER IS THE FIX (Windows tier 0, row 6; katra 2026-10-04 "windows ACL hardening
    bricks..."). Removing inheritance first emptied the DACL of any path whose ACEs were all
    inherited (a fresh ~/.fabric, the token `gb identity` writes), and the owner was locked out:
    the token re-bricked on every `gb identity`. Granted first, the explicit ACEs survive
    `/inheritance:r`.

    AN ORPHANED SID (an ACE left by a decommissioned machine) cannot be removed by
    `icacls /remove` (ERROR_NONE_MAPPED, 1332). Then the script resets the ACL (`/reset`) and
    grants and strips inheritance again.

    EVERY PATH ENDS VERIFIED (the gate reviewer's C1): after the removals, or after the reset, the
    ACL is read back and the script exits 5 if any untrusted ACE remains.

    THE PARENT DIRECTORY IS PROTECTED FIRST (C2), by the same routine, with the trusted grants made
    inheritable ((OI)(CI)) there. So a `/reset` on the file can only ever inherit trusted ACEs, and
    the directory holding the file (~/.fabric, a jobs dir) is owner-only too.

    PowerShell receives the path and ACL metadata only, never log contents. Failure is
    reported to the caller; a secret-bearing child must not start behind a weak log ACL.
    """
    quoted = str(path).replace("'", "''")
    script = (
        "$ErrorActionPreference='Stop'; $p='%s'; "
        "$me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        "$trusted=@($me,'S-1-5-18','S-1-5-32-544'); "
        "function Get-Untrusted($t) { $a=Get-Acl -LiteralPath $t; @($a.Access | ForEach-Object { "
        "$_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } | "
        "Where-Object { $trusted -notcontains $_ }) }; "
        # the three trusted SIDs FIRST (inheritable on a directory, so its children inherit only them),
        # then the inheritance strip: the DACL is never empty (the docstring)
        "function Grant-Trusted($t) { $f=''; if(Test-Path -LiteralPath $t -PathType Container){$f='(OI)(CI)'}; "
        "& icacls.exe $t '/grant:r' ('*'+$me+':'+$f+'(F)') ('*S-1-5-18:'+$f+'(F)') "
        "('*S-1-5-32-544:'+$f+'(F)') | Out-Null; if($LASTEXITCODE -ne 0){exit 6}; "
        "& icacls.exe $t '/inheritance:r' | Out-Null; if($LASTEXITCODE -ne 0){exit 4} }; "
        # one routine for the parent and the path: grant first, owner check, remove the untrusted, an
        # orphaned SID falls back to /reset + grant, and EVERY path ends verified (C1)
        "function Protect-Path($t) { Grant-Trusted $t; "
        "$acl=Get-Acl -LiteralPath $t; "
        "$owner=(New-Object Security.Principal.NTAccount($acl.Owner)).Translate("
        "[Security.Principal.SecurityIdentifier]).Value; if($trusted -notcontains $owner){exit 2}; "
        "$stuck=$false; foreach($sid in (Get-Untrusted $t)){ "
        "& icacls.exe $t '/remove' ('*'+$sid) | Out-Null; if($LASTEXITCODE -ne 0){$stuck=$true} }; "
        "if($stuck){ & icacls.exe $t '/reset' | Out-Null; if($LASTEXITCODE -ne 0){exit 5}; Grant-Trusted $t }; "
        "if((Get-Untrusted $t).Count -ne 0){exit 5} }; "
        # the parent FIRST (C2), so a /reset on the path can only ever inherit trusted ACEs
        "$parent=Split-Path -Parent $p; if($parent){ Protect-Path $parent }; "
        "Protect-Path $p" % quoted)
    argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script]
    run = runner or subprocess.run
    try:
        result = run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, timeout=WIN32_ACL_TIMEOUT_S)
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _make_log_private(fd, path, platform=None, win32_acl=None):
    """0600 the log we just opened, by fd where that means anything.

    `os.fchmod` does not exist on win32 — not "fails", *is absent* — so a bare
    `try: os.fchmod(...) except OSError` would raise AttributeError there and take the whole
    spawn with it. Hence `getattr`.

    On win32 `os.chmod` can only toggle the read-only bit; it cannot express "owner only".
    The native path therefore replaces inheritance with an explicit current-user, SYSTEM,
    and Administrators ACL before the child is created. Failure returns False so spawn can
    fail closed rather than write a credential-bearing log with broader access.
    """
    if is_windows(platform):
        harden = win32_acl or restrict_windows_acl
        return bool(harden(path))
    fchmod = getattr(os, "fchmod", None)
    if fchmod is not None:
        try:
            fchmod(fd, 0o600)
            return True
        except OSError:
            return False
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return False


def spawn_to_file(argv, cwd, env, log_path, platform=None, popen_factory=None,
                  win32_reader=None, win32_acl=None):
    """Start `argv` detached, with stdout+stderr going to `log_path`. Returns (pid, pid_start).

    Every property here is load-bearing:

    * **stdout and stderr are the same regular file, opened O_APPEND before the fork.** Not
      a pipe. See the module docstring: adoption after a daemon restart depends on the
      child's output surviving the daemon, and O_APPEND means a restarted daemon can reopen
      and keep reading without racing the child's offset. §17.2 is explicit that this rule
      holds on **every** platform, win32 included, because adoption depends on it everywhere.
    * **private before spawn.** POSIX requires mode 0600. Windows replaces inheritance with
      an explicit current-user/SYSTEM/Administrators ACL. CONTRACT §6 names the job log as
      the one place a credential value could linger, so either hardening failure aborts
      before the child exists.
    * **its own signallable group.** POSIX: `start_new_session=True`, so a SIGINT/SIGHUP aimed
      at the daemon (or its terminal going away) does not take the job with it. win32:
      `creationflags=CREATE_NEW_PROCESS_GROUP` (§17.2), which additionally makes the child's
      pid a process-group id — **the prerequisite for CTRL_BREAK cancellation** (§17.1). The
      flag has to be chosen here, at spawn time; there is no way to add a process to a new
      group afterwards, so a child spawned without it can only ever be killed with
      `TerminateProcess`, i.e. with no chance to flush its log.
    * **stdin is /dev/null.** A headless `claude -p` that inherits a terminal can block on a
      prompt forever; a job that hangs invisibly is worse than one that fails.

    `pid_start` is read immediately after the fork. A child that exits within that window
    yields "", and the claim then records "" — which `alive()` reports as not-alive, so
    reconciliation reports the job failed and cites the empty evidence. That is correct: a
    child that vanished before it could be identified was never adoptable.

    TWO WIN32 CAVEATS a reader will otherwise meet on the box:

    1. `O_APPEND` on win32 is a CRT emulation, not the kernel-atomic POSIX guarantee, and an
       inherited raw stdout handle does not necessarily use the CRT append wrapper. The fd
       is therefore explicitly positioned at EOF before CreateProcess. This is sufficient
       because a job log has exactly one writer; it would not be sufficient for concurrent
       writers.
    2. `CreateProcess` does not apply `PATHEXT`. `windows_spawn_argv` therefore resolves the
       concrete entry point and wraps `.cmd`/`.bat` shims in one carefully quoted `cmd /c`
       command line. This is exercised by unit tests and by a real native Codex job.

    `platform`, `popen_factory` and `win32_reader` are the injection seams that make the win32
    branch reachable from a darwin test — the same reason `pid_start` takes readers.
    """
    argv = [str(a) for a in argv]
    if not argv:
        raise ValueError("spawn_to_file needs a non-empty argv")
    plat = current_platform() if platform is None else platform
    if is_windows(plat):
        argv = windows_spawn_argv(argv)
    parent = os.path.dirname(os.path.abspath(log_path))
    if parent:
        try:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        except OSError:
            pass
    _forget_collected()
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        private = _make_log_private(fd, log_path, plat, win32_acl=win32_acl)
        if not private:
            raise PermissionError("refusing to spawn: could not make job log private")
        # Windows' CRT implements O_APPEND in its own write wrapper. The child inherits a
        # raw stdout handle and does not necessarily pass through that wrapper, so its first
        # write can start at offset zero and overwrite a prior daemon incarnation's log.
        # Put the shared file position at EOF before CreateProcess; POSIX O_APPEND still
        # supplies its stronger per-write guarantee after this harmless initial seek.
        os.lseek(fd, 0, os.SEEK_END)
        kwargs = {
            "cwd": cwd or None,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": fd,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        kwargs.update(group_spawn_kwargs(plat))
        factory = popen_factory or subprocess.Popen
        proc = factory(argv, **kwargs)
    finally:
        os.close(fd)
    _SPAWNED[proc.pid] = proc
    if is_windows(plat):
        started = win32_start_from_handle(proc)
        if not started:
            started = pid_start(proc.pid, platform=plat, win32_reader=win32_reader)
    else:
        started = pid_start(proc.pid, platform=plat, win32_reader=win32_reader)
    return proc.pid, started


def spawned_popen(pid):
    """The Popen for a child this process spawned, or None.

    Exists so the runner daemon can `.poll()`/`.wait()` a child it still owns without
    fighting subprocess's own reaping (see `_SPAWNED`). After a daemon restart this always
    returns None — the surviving child belongs to init by then, and the only way to follow
    it is `alive(pid, pid_start)` plus its log file. That asymmetry is the design, not a gap.
    """
    return _SPAWNED.get(pid)
