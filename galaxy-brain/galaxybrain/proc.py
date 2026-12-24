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
import threading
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
#: process spawned during the walk. Since fix/runner-orphan-after-spawn every native win32 child
#: is put in a Job Object at spawn (`assign_job_object`) and the forceful cancel stage is
#: `TerminateJobObject`; `taskkill` is the FALLBACK, by pid only and never by image name, for a
#: child whose assignment failed or that this daemon did not spawn (an adopted one).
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

# --- win32 Job Objects (§17.1) -------------------------------------------------
#
# Written against the documented kernel32 ABI and driven on POSIX through the `kernel32=`
# seam (a fake that records calls), the same way the rest of this module's win32 branch is
# tested.
#
# THE JOB IS A GROUPING FOR CANCEL ONLY, WITH NO LIMITS AT ALL. In particular it is NEVER given
# JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: this daemon holds the only handle, so that flag would make
# every gbd exit, crash or restart kill every job it spawned, and adoption across a daemon
# restart (a long-running watcher job re-adopted by pid and start time) is relied on. A process
# outlives its job handle; the job object lives on while it has members. After a restart the
# handle is gone and cancel falls back to `taskkill /T /F /PID` with the identity verified first.

#: The limit flags a job is created with. Zero: no SetInformationJobObject call is made at all.
JOB_OBJECT_LIMIT_FLAGS = 0
#: Named so a test can assert it is NOT in JOB_OBJECT_LIMIT_FLAGS.
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
#: The exit code TerminateJobObject gives every process in the job: 1, the same as `taskkill /F`.
JOB_OBJECT_TERMINATE_EXIT_CODE = 1

# pid -> job handle (an int) for children spawned into a Job Object; pid -> why not, for a win32
# child whose assignment failed. Both are this process's only: a restarted daemon has neither.
_JOBS = {}
_JOB_PROBLEMS = {}


def _real_kernel32():
    """kernel32 with HANDLE-sized return and argument types. A default `c_int` restype would
    truncate a 64-bit HANDLE, which is the classic way untested ctypes code fails on the box."""
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, bool_ = ctypes.c_void_p, ctypes.c_int
    k32.CreateJobObjectW.restype = handle
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k32.AssignProcessToJobObject.restype = bool_
    k32.AssignProcessToJobObject.argtypes = [handle, handle]
    k32.OpenProcess.restype = handle
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.GetExitCodeProcess.restype = bool_
    k32.GetExitCodeProcess.argtypes = [handle, ctypes.c_void_p]
    k32.GetProcessTimes.restype = bool_
    k32.GetProcessTimes.argtypes = [handle, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                    ctypes.c_void_p]
    k32.TerminateJobObject.restype = bool_
    k32.TerminateJobObject.argtypes = [handle, ctypes.c_uint32]
    k32.CloseHandle.restype = bool_
    k32.CloseHandle.argtypes = [handle]
    return k32


def _last_error():
    try:
        import ctypes
        return ctypes.get_last_error()
    except (ImportError, AttributeError):
        return 0


def assign_job_object(process, kernel32=None):
    """Put a just-spawned win32 child in a new Job Object. Returns `(handle, problem)`.

    `handle` is the job's handle on success, else None with `problem` saying which call failed.
    Never raises: a child that could not be put in a job still has a working (if racier)
    cancel, `taskkill /T /F /PID`, so a failure here is a warning for the caller to record,
    never a reason to lose track of a process that is already running.

    KNOWN WINDOW, stated: the child is assigned after CreateProcess returns, so a grandchild it
    spawns in that first instant is outside the job. `subprocess.Popen` closes the primary
    thread handle, so CREATE_SUSPENDED + ResumeThread is not available without reimplementing
    CreateProcess; `taskkill /T` (the fallback) has the same class of race. `claude`/`node`
    take far longer than one syscall to start anything.
    """
    handle_value = getattr(process, "_handle", None)
    if handle_value is None:
        return None, "the child has no process handle"
    try:
        k32 = kernel32 if kernel32 is not None else _real_kernel32()
    except (ImportError, OSError, AttributeError) as exc:
        return None, "kernel32 unavailable: %s" % (exc,)
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None, "CreateJobObjectW failed (error %s)" % _last_error()
    # No SetInformationJobObject: JOB_OBJECT_LIMIT_FLAGS is 0 (see the section comment).
    if not k32.AssignProcessToJobObject(job, int(handle_value)):
        problem = "AssignProcessToJobObject failed (error %s)" % _last_error()
        k32.CloseHandle(job)
        return None, problem
    return job, ""


def job_object_problem(pid):
    """Why the win32 child `pid` is NOT in a Job Object, or "" (in one, or not a win32 spawn)."""
    return _JOB_PROBLEMS.get(pid, "")


def has_job_object(pid):
    return pid in _JOBS


def terminate_job_object(pid, kernel32=None):
    """TerminateJobObject on `pid`'s job: the whole tree, membership inherited, no snapshot race.

    True if the call succeeded; False when `pid` has no job here (adopted after a restart, or
    the assignment failed) or the call failed, and the caller falls back to `taskkill_tree`.
    """
    job = _JOBS.get(pid)
    if not job:
        return False
    try:
        k32 = kernel32 if kernel32 is not None else _real_kernel32()
        return bool(k32.TerminateJobObject(job, JOB_OBJECT_TERMINATE_EXIT_CODE))
    except (ImportError, OSError, AttributeError):
        return False


def release_job_object(pid, kernel32=None):
    """Close this daemon's handle on `pid`'s job, once the job is decided.

    Closing kills nothing (the job has no KILL_ON_JOB_CLOSE); it only stops this daemon holding a
    handle per finished job. Never raises.
    """
    _JOB_PROBLEMS.pop(pid, None)
    job = _JOBS.pop(pid, None)
    if not job:
        return False
    try:
        k32 = kernel32 if kernel32 is not None else _real_kernel32()
        return bool(k32.CloseHandle(job))
    except (ImportError, OSError, AttributeError):
        return False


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
        # This module's own kernel32 with declared prototypes (HANDLE-sized handle, BOOL result),
        # never ctypes' process-wide shared loader instance: undeclared, the call passed the
        # handle as a C int, and its prototypes are state any other module could change.
        ok = _real_kernel32().GetProcessTimes(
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
    (`TerminateJobObject`) has no such hole because membership is inherited, which is why it is
    the first forceful mechanism now (`terminate_job_object`) and this is the fallback for a
    child with no job. Always BY PID (`/PID n`), never by image name (`/IM`): a name would kill
    every process of that name on the machine, other jobs' and the operator's included.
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


#: The three answers to "is this pid running?" (fix/runner-orphan-after-spawn). GONE only on a
#: DEFINITIVE "no such process"; a timeout, an error, or a process whose start time cannot be read
#: is UNKNOWN, and a caller deciding to fail a job or delete its worktree must treat UNKNOWN as
#: running. (`pid_start` and `alive` keep their old two-valued answers for their old callers.)
PID_ALIVE, PID_GONE, PID_UNKNOWN = "alive", "gone", "unknown"

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ERROR_INVALID_PARAMETER = 87          # OpenProcess on a pid that names no process
STILL_ACTIVE = 259                    # GetExitCodeProcess of a running process


def _k32_error(k32):
    getter = getattr(k32, "get_last_error", None)       # the test fake's
    return getter() if callable(getter) else _last_error()


def win32_native_pid_state(pid, kernel32=None):
    """`(state, start)` for a win32 pid by OpenProcess + GetExitCodeProcess + GetProcessTimes, or
    None when kernel32 cannot be loaded (not win32). No PowerShell, so no 20 s timeout.

    * OpenProcess fails with ERROR_INVALID_PARAMETER: no such process, GONE.
    * OpenProcess fails otherwise (ERROR_ACCESS_DENIED: it exists, another user's): UNKNOWN.
    * the handle opens but the process has exited (a handle elsewhere keeps the object): GONE.
    * otherwise the creation FILETIME, canonicalised exactly as `win32_start_from_handle` does
      at spawn, so it compares equal to the start time recorded in the claim: ALIVE.
    """
    try:
        import ctypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

        k32 = kernel32 if kernel32 is not None else _real_kernel32()
    except (ImportError, OSError, AttributeError):
        return None
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        if _k32_error(k32) == ERROR_INVALID_PARAMETER:
            return PID_GONE, ""
        return PID_UNKNOWN, ""
    try:
        code = ctypes.c_uint32(0)
        if k32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != STILL_ACTIVE:
            return PID_GONE, ""
        created, exited, kernel, user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                   ctypes.byref(kernel), ctypes.byref(user)):
            return PID_UNKNOWN, ""
        start = starttime_from_filetime(created.dwLowDateTime, created.dwHighDateTime)
        return (PID_ALIVE, start) if start else (PID_UNKNOWN, "")
    finally:
        k32.CloseHandle(handle)


def pid_state(pid, platform=None, procfs_reader=None, ps_reader=None, win32_reader=None,
              win32_native=None):
    """`(PID_ALIVE, start)`, `(PID_GONE, "")` or `(PID_UNKNOWN, "")` for `pid`. Never raises.

    linux reads /proc: ENOENT is GONE, any other read error UNKNOWN. win32 asks kernel32 first
    (`win32_native_pid_state`); only when that says UNKNOWN or is unavailable does it ask
    PowerShell, which can confirm ALIVE but never GONE, so its timeout or error is UNKNOWN.
    Elsewhere `ps`, then `os.kill(pid, 0)` for ESRCH.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return PID_GONE, ""
    if pid <= 0:
        return PID_GONE, ""
    plat = current_platform() if platform is None else platform
    try:
        if str(plat).startswith("linux"):
            if procfs_reader is not None:
                start = starttime_from_proc_stat(procfs_reader(pid))
                return (PID_ALIVE, start) if start else (PID_GONE, "")
            try:
                with open("/proc/%d/stat" % pid, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except (FileNotFoundError, ProcessLookupError):
                return PID_GONE, ""
            except OSError:
                return PID_UNKNOWN, ""
            start = starttime_from_proc_stat(text)
            return (PID_ALIVE, start) if start else (PID_UNKNOWN, "")
        if is_windows(plat):
            native = (win32_native or win32_native_pid_state)(pid)
            if native is not None and native[0] != PID_UNKNOWN:
                return native
            start = starttime_from_win32((win32_reader or run_powershell_start)(pid))
            return (PID_ALIVE, start) if start else (PID_UNKNOWN, "")
        start = normalize_start((ps_reader or run_ps_lstart)(pid))
        if start:
            return PID_ALIVE, start
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return PID_GONE, ""
        except OSError:
            return PID_UNKNOWN, ""
        return PID_UNKNOWN, ""
    except Exception:                                     # noqa: BLE001 - an answer, never a crash
        return PID_UNKNOWN, ""


def alive_state(pid, want_start, state_reader=None):
    """PID_ALIVE (running, with the recorded start time), PID_GONE (no such process, or a
    DIFFERENT start time: a reused pid), or PID_UNKNOWN (could not tell, or nothing recorded to
    compare against)."""
    state, start = (state_reader or pid_state)(pid)
    if state == PID_GONE:
        return PID_GONE
    if state != PID_ALIVE:
        return PID_UNKNOWN
    want = normalize_start(want_start)
    if not want:
        return PID_UNKNOWN
    return PID_ALIVE if normalize_start(start) == want else PID_GONE


def restrict_windows_acl(path, runner=None, environ=None):
    """Make `path` owner-only (current user, SYSTEM, Administrators). True on success.

    The boolean is the verdict callers act on; `acl_error_detail()` gives this thread's reason
    for the last failure (timeout, rc and its meaning, access denied, first stderr line), and
    the capped stderr is also written to this process's stderr (gbd.error.log). The routine is
    `protect_windows_path`; see it for the security argument.
    """
    ok, _reason = protect_windows_path(path, runner=runner, environ=environ)
    return ok


#: The exit codes of the ACL script, named for error text. 1 is PowerShell's own for an
#: uncaught error under `$ErrorActionPreference='Stop'` (e.g. an owner that cannot be translated).
ACL_EXIT_MEANINGS = {
    1: "script error",
    2: "owner is not trusted",
    4: "icacls /inheritance:r failed",
    5: "an untrusted ACE remains",
    6: "icacls /grant failed",
    7: "the cached parent directory is no longer protected",
}
#: At most this much of the helper's stderr goes into a log line.
ACL_STDERR_CAP = 400

#: Directories this process has verified owner-only, as (normalised path, owner SID of this
#: process). A protected write into one of them only READS the directory's ACL (exit 7 if it is
#: no longer right) and never re-applies it. See `protect_windows_path`.
_VERIFIED_DIRS = set()
_VERIFIED_LOCK = threading.Lock()
_ME_SID = {"sid": ""}


def _dir_key(path):
    import ntpath
    return ntpath.normcase(ntpath.normpath(str(path)))


def forget_verified_dirs():
    """Drop the verified-directory cache (tests; and the place to call if a caller ever needs
    the next write to re-check and repair rather than only check)."""
    with _VERIFIED_LOCK:
        _VERIFIED_DIRS.clear()
        _ME_SID["sid"] = ""


def windows_acl_script(path, parent_check_only=False):
    """The PowerShell script `protect_windows_path` runs. Separate so the tests can read it."""
    quoted = str(path).replace("'", "''")
    if parent_check_only:
        # VERIFIED EARLIER IN THIS PROCESS: read and compare only. A directory whose ACL is no
        # longer right is NOT repaired here (that would re-propagate through its whole tree on
        # a hot path); the write fails closed with exit 7 and the cache entry is dropped, so the
        # next write re-checks and, if needed, repairs once.
        parent_part = "if($parent){ if(-not (Test-Protected $parent)){exit 7} }; "
    else:
        # FIRST USE IN THIS PROCESS: check, and apply (with inheritable grants) only if wrong.
        # An already-correct directory is not touched, so nothing propagates through its tree.
        parent_part = ("if($parent){ if(-not (Test-Protected $parent)){ Protect-Path $parent; "
                       "if(-not (Test-Protected $parent)){exit 5} } }; ")
    return (
        "$ErrorActionPreference='Stop'; $p='" + quoted + "'; "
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
        # READ-ONLY: Protect-Path's postcondition, checked without writing anything. Inheritance
        # disabled, a trusted owner, no untrusted ACE, and this user's Allow FullControl (on a
        # directory, inheritable to both files and subdirectories, as Grant-Trusted grants it).
        "function Test-Protected($t) { $a=Get-Acl -LiteralPath $t; "
        "if(-not $a.AreAccessRulesProtected){return $false}; "
        "$o=(New-Object Security.Principal.NTAccount($a.Owner)).Translate("
        "[Security.Principal.SecurityIdentifier]).Value; if($trusted -notcontains $o){return $false}; "
        "if((Get-Untrusted $t).Count -ne 0){return $false}; "
        "$c=Test-Path -LiteralPath $t -PathType Container; "
        "$full=[Security.AccessControl.FileSystemRights]::FullControl; "
        "$mine=@($a.Access | Where-Object { $_.AccessControlType -eq 'Allow' -and "
        "$_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -eq $me -and "
        "(($_.FileSystemRights -band $full) -eq $full) -and ((-not $c) -or ((([int]$_.InheritanceFlags) -band 3) -eq 3)) }); "
        "return ($mine.Count -gt 0) }; "
        # the parent FIRST (C2), so a /reset on the path can only ever inherit trusted ACEs
        "$parent=Split-Path -Parent $p; " + parent_part +
        # the path itself: a FILE always gets its own explicit ACL (a file has no children, so this
        # propagates nowhere); a DIRECTORY is checked and repaired only if wrong, like the parent
        "if(Test-Path -LiteralPath $p -PathType Container){ if(-not (Test-Protected $p)){ Protect-Path $p; "
        "if(-not (Test-Protected $p)){exit 5} } } else { Protect-Path $p }; "
        "[Console]::Out.Write($me)")


def protect_windows_path(path, runner=None, environ=None):
    """Make `path` owner-only. Returns `(ok, reason)`; reason is "" on success.

    THE SECURITY RESULT IS THE ONE THE OLD HELPER GAVE, at a cost that no longer grows with the
    jobs tree (fix/runner-orphan-after-spawn, the 2026-12-10 Windows-runner slowdown):

    * every call ends with the same postcondition on BOTH the parent directory and the path:
      inheritance disabled, a trusted owner, no untrusted ACE, trusted grants in place
      (inheritable on a directory). The script exits non-zero, and this returns False, if it
      does not hold. Nothing is ever written with a weaker ACL than before;
    * what changed is HOW the parent gets there. The old script re-applied the parent's ACL on
      every protected write: `icacls /grant:r ...(OI)(CI)` and `/inheritance:r` on `.fabric\\jobs`,
      which Windows answers by re-propagating inheritable ACEs through every file under it
      (every job's worktree), so each write slowed as the tree grew until the 20 s timeout. Now
      the parent is READ and compared (`Test-Protected`) and re-applied only when it is wrong,
      the first time this process uses it; after that it is only read, and a parent found wrong
      fails the write closed (exit 7) instead of being silently re-propagated on the hot path;
    * a FILE is still always given its own explicit ACL (grant first, strip inheritance, remove
      the untrusted, verify), exactly as before; a file has no children, so nothing propagates.

    The cache is per process and keyed by (directory, this process's user SID), the SID being
    what the script itself reports, so it can never vouch for a directory under another identity.
    """
    parent = ""
    try:
        import ntpath
        parent = ntpath.dirname(str(path))
    except (TypeError, ValueError):
        parent = ""
    key = _dir_key(parent) if parent else ""
    with _VERIFIED_LOCK:
        sid = _ME_SID["sid"]
        cached = bool(key and sid and (key, sid) in _VERIFIED_DIRS)
    argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
            windows_acl_script(path, parent_check_only=cached)]
    run = runner or subprocess.run
    _ACL_ERROR.text = ""
    try:
        result = run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE, timeout=WIN32_ACL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return _acl_failed(path, "timeout after %ss" % WIN32_ACL_TIMEOUT_S, "")
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        return _acl_failed(path, "could not run the helper: %s" % type(exc).__name__, "")
    code = result.returncode
    if code != 0:
        if code == 7 and key:
            with _VERIFIED_LOCK:
                _VERIFIED_DIRS.discard((key, sid))
        stderr = getattr(result, "stderr", b"") or b""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        reason = "rc=%s: %s" % (code, ACL_EXIT_MEANINGS.get(code, "failed"))
        if "access is denied" in stderr.lower() or "access denied" in stderr.lower():
            reason += "; access denied"
        first = _first_line(stderr)
        if first:
            reason += "; stderr: %s" % first
        return _acl_failed(path, reason, stderr)
    out = getattr(result, "stdout", b"") or b""
    if isinstance(out, bytes):
        out = out.decode("utf-8", "replace")
    me = out.strip()
    if key and re.match(r"^S-1-[0-9-]+$", me):
        with _VERIFIED_LOCK:
            _ME_SID["sid"] = me
            _VERIFIED_DIRS.add((key, me))
    return True, ""


def _acl_failed(path, reason, stderr):
    _ACL_ERROR.text = reason
    try:
        tail = ""
        if stderr and stderr.strip():
            tail = "; stderr (capped): %s" % " | ".join(
                line.strip() for line in stderr.strip().splitlines() if line.strip())[:ACL_STDERR_CAP]
        sys.stderr.write("gb acl: could not protect %s: %s%s\n" % (path, reason, tail))
        sys.stderr.flush()
    except Exception:                                     # noqa: BLE001 - a log line never breaks a verdict
        pass
    return False, reason


#: The last ACL failure's reason, per thread: timeout, rc and its meaning, access denied, the
#: first stderr line. Diagnostic text only; the verdict is the boolean.
_ACL_ERROR = threading.local()


def _first_line(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    for line in str(raw or "").splitlines():
        line = line.strip()
        if line:
            return line[:200]
    return ""


def acl_error_detail():
    """`" (rc=5: ...; stderr: ...)"` for the last failed `restrict_windows_acl` on this thread, or ""."""
    text = getattr(_ACL_ERROR, "text", "")
    return " (%s)" % text if text else ""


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
                  win32_reader=None, win32_acl=None, job_object_fn=None):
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
        # Into a Job Object first, before anything slow, so the window in which a grandchild can
        # escape the job is one syscall wide. A failure is recorded, not raised: the child exists.
        assign = job_object_fn or assign_job_object
        try:
            job, problem = assign(proc)
        except Exception as exc:                     # noqa: BLE001 - never lose a spawned child
            job, problem = None, "Job Object assignment raised %s: %s" % (type(exc).__name__, exc)
        if job:
            _JOBS[proc.pid] = job
            _JOB_PROBLEMS.pop(proc.pid, None)
        else:
            _JOB_PROBLEMS[proc.pid] = problem or "no Job Object"
        started = win32_start_from_handle(proc)
        if not started:
            started = pid_start(proc.pid, platform=plat, win32_reader=win32_reader)
    else:
        _JOB_PROBLEMS.pop(proc.pid, None)            # a recycled pid inherits no stale win32 note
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
