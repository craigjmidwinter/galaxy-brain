# win_job_psmux_servers.ps1 - is each gb session on its own psmux server (-L gb-<name>)?
#
# A gb COMMAND job for the Windows runner, run one at a time, from the root of a checkout at a pinned sha:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\win_job_psmux_servers.ps1
#
# It creates three gb sessions on the real psmux, checks that sessions.recorded_servers() names three servers
# and that `psmux -L <label> list-sessions` shows exactly one session on each, ends them, and checks that
# the server PROCESSES (and what ran in their panes) are gone: an empty list-sessions is not "gone", a
# running empty server answers the same. Leftovers are reported (servers-left=<n>) and killed by PID. Prints
# "PASS psmux-servers 3/3" or "FAIL psmux-servers ...". PURE ASCII.
#
# No CIM/WMI: a standard user over ssh is denied it. Each server's PID is psmux's own answer (#{pid}, and
# #{pane_pid} for its panes); parents and creation times come from a Toolhelp32 snapshot through ctypes.
# The output says pid_source=psmux, or pid_source=snapshot when psmux did not answer with a PID and the
# mux processes that appeared during the run are taken instead.
#
# THE HOUSE RULES:
#   * everything lives in ONE fresh temp directory: HOME, USERPROFILE, the gb/fabric state, the bus,
#     CC_COCKPIT_STATE and TMUX_TMPDIR all point inside it, and it is removed in `finally`;
#   * TMUX, PSMUX_*, and every backend or server-label override (GB_TMUX, GB_TMUX_SOCKET, GB_SESSION_BACKEND
#     and their FABRIC_ spellings) are cleared first, so the real detection and labels are what is measured;
#   * session names carry a random suffix, and cleanup only kills those names on their own -L labels. It never
#     runs kill-server; a process is killed by PID only when psmux named it on one of those labels, or it
#     descends from such a server (snapshot fallback: a mux process that was not running before the run, and
#     its descendants). The DEFAULT psmux server is listed read-only before and after and must not change.
#
# Exit code: 0 on PASS, 1 on FAIL, 2 when the job cannot start.

$ErrorActionPreference = 'Stop'
$repo = (Get-Location).Path
$package = Join-Path $repo 'galaxy-brain'
if (-not (Test-Path -LiteralPath (Join-Path $package 'galaxybrain\sessions.py'))) {
    Write-Output ('FAIL psmux-servers: run this from the checkout root; no galaxy-brain under ' + $repo)
    exit 2
}
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Output 'FAIL psmux-servers: no python on PATH'
    exit 2
}
$psmux = Get-Command psmux -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $psmux) {
    Write-Output 'FAIL psmux-servers: no psmux on PATH'
    exit 2
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ('wn10-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
$home2 = Join-Path $work 'home'
$state = Join-Path $work 'state'
New-Item -ItemType Directory -Path $work, $home2, $state | Out-Null

$probeSource = @'
import ctypes, os, subprocess, sys, time, uuid

sys.path.insert(0, sys.argv[1])
from galaxybrain import sessions

psmux, work = sys.argv[2], sys.argv[3]


def listed(label):
    argv = [psmux] + (["-L", label] if label else []) + ["list-sessions", "-F", "#{session_name}"]
    done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                          timeout=20)
    if done.returncode != 0:
        return []
    return sorted(line.strip() for line in done.stdout.decode("utf-8", "replace").splitlines() if line.strip())


MUX_NAMES = ("psmux.exe", "tmux.exe", "pmux.exe")


class Entry(ctypes.Structure):  # PROCESSENTRY32W
    _fields_ = [("size", ctypes.c_uint32), ("usage", ctypes.c_uint32), ("pid", ctypes.c_uint32),
                ("heap", ctypes.c_size_t), ("module", ctypes.c_uint32), ("threads", ctypes.c_uint32),
                ("parent", ctypes.c_uint32), ("priority", ctypes.c_int32), ("flags", ctypes.c_uint32),
                ("exe", ctypes.c_wchar * 260)]


def processes():
    """pid -> (parent pid, exe name, creation time or 0 when it cannot be read)."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, pointer = ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER
    k.CreateToolhelp32Snapshot.restype = handle
    k.CreateToolhelp32Snapshot.argtypes = [dword, dword]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [handle, pointer(Entry)]
    k.OpenProcess.restype = handle
    k.OpenProcess.argtypes = [dword, ctypes.c_int, dword]
    k.GetProcessTimes.argtypes = [handle] + [pointer(ctypes.c_uint64)] * 4
    k.CloseHandle.argtypes = [handle]

    def born(pid):
        process = k.OpenProcess(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return 0
        times = [ctypes.c_uint64() for _ in range(4)]
        ok = k.GetProcessTimes(process, *[ctypes.byref(t) for t in times])
        k.CloseHandle(process)
        return times[0].value if ok else 0

    snapshot = k.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot is None or snapshot == ctypes.c_void_p(-1).value:
        raise RuntimeError("process list unreadable")
    rows, entry = {}, Entry()
    entry.size = ctypes.sizeof(Entry)
    more = k.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        rows[entry.pid] = (entry.parent, entry.exe.lower(), born(entry.pid))
        more = k.Process32NextW(snapshot, ctypes.byref(entry))
    k.CloseHandle(snapshot)
    if not rows:
        raise RuntimeError("process list unreadable")
    return rows


def alive(rows, tracked):
    """The tracked pids still running: same creation time, so a reused pid is never taken for ours."""
    return sorted(pid for pid, born in tracked.items() if pid in rows and rows[pid][2] == born)


def grow(rows, tracked):
    """Add every descendant of a tracked process. A dead parent still counts (its children keep its
    pid); a child older than it, or one under a reused pid, does not."""
    while True:
        more = {}
        for pid, (parent, _, born) in rows.items():
            if pid in tracked or pid == os.getpid() or parent not in tracked or born < tracked[parent]:
                continue
            if parent in rows and rows[parent][2] != tracked[parent]:
                continue
            more[pid] = born
        if not more:
            return
        tracked.update(more)


def asked(label, args):
    """The PIDs `psmux -L <label> <args>` prints; [] when it prints none."""
    done = subprocess.run([psmux, "-L", label] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, timeout=20)
    if done.returncode != 0:
        return []
    return [int(word) for word in done.stdout.decode("utf-8", "replace").split() if word.isdigit()]


def main():
    print("tmux_path=%s is_psmux=%s" % (sessions.tmux_path(), sessions.is_psmux()))
    if not sessions.is_psmux():
        return ["is_psmux() is False on this box"]
    suffix = uuid.uuid4().hex[:6]
    names = ["wn10%s-%s" % (letter, suffix) for letter in "abc"]
    labels = ["gb-" + name for name in names]
    before = listed("")
    problems = []
    spec = {"kind": "pinned", "cwd": work,
            "command": [sys.executable, "-c", "import time; time.sleep(300)", "gbwn10-" + suffix]}
    servers, tracked = set(), {}  # tracked: pid -> creation time
    started = processes()
    fallback = []  # non-empty once psmux did not answer with a server PID

    def mux_since_start(rows):
        return [pid for pid, row in rows.items() if row[1] in MUX_NAMES
                and (pid not in started or started[pid][2] != row[2])]

    def look():
        rows = processes()
        if fallback:
            for pid in mux_since_start(rows):
                servers.add(pid)
                tracked[pid] = rows[pid][2]
        grow(rows, tracked)
        return rows

    def record(label):
        server = asked(label, ["display-message", "-p", "#{pid}"])
        panes = asked(label, ["list-panes", "-a", "-F", "#{pane_pid}"])
        rows = processes()
        # believed only when it is a running mux process
        if server and server[0] in rows and rows[server[0]][1] in MUX_NAMES:
            servers.add(server[0])
            tracked[server[0]] = rows[server[0]][2]
        elif not fallback:
            fallback.append(label)
        for pid in panes:
            if pid in rows and pid != os.getpid():
                tracked[pid] = rows[pid][2]
        look()

    try:
        for name, label in zip(names, labels):
            sessions.create("wn10", name, spec)
            record(label)
        recorded = sorted(sessions.recorded_servers())
        print("recorded_servers=%s" % (recorded,))
        if recorded != sorted(labels):
            problems.append("recorded_servers() is %s, not %s" % (recorded, sorted(labels)))
        for name, label in zip(names, labels):
            found = listed(label)
            print("-L %s list-sessions=%s" % (label, found))
            if found != [name]:
                problems.append("server %s lists %s, not exactly %s" % (label, found, name))
        look()  # again: whatever a server started since its session was created
        print("pid_source=%s" % ("snapshot" if fallback else "psmux",))
        print("server_pids=%s" % (sorted(servers),))
        if len(servers) < len(names):
            problems.append("found %d psmux server processes for %d sessions" % (len(servers), len(names)))
        for name in names:
            sessions.end(name, "wn10 probe")
        for label in labels:
            for _ in range(20):
                if not listed(label):
                    break
                time.sleep(0.5)
            if listed(label):
                problems.append("server %s still there after end: %s" % (label, listed(label)))
        deadline = time.monotonic() + 5
        while True:
            left = alive(look(), tracked)
            if not left or time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        if left:
            problems.append("servers-left=%d (processes left in their trees: %s)"
                            % (len(servers.intersection(left)), left))
        if sessions.recorded_servers():
            problems.append("recorded_servers() after end: %s" % (sessions.recorded_servers(),))
    finally:
        try:
            for name, label in zip(names, labels):
                if name in listed(label):
                    subprocess.run([psmux, "-L", label, "kill-session", "-t", "=" + name], timeout=20)
        finally:
            # nothing is left either way: kill what is still running, by pid, with its children
            try:
                doomed = alive(look(), tracked)
            except Exception as exc:
                print("cleanup: %s: %s" % (type(exc).__name__, exc))
                doomed = sorted(tracked)
            # os.kill (TerminateProcess) on each pid in the trees: taskkill is access-denied for a standard
            # user on the gate box, and its failure was swallowed while "killed" was printed (the gate box, 70fb91f6).
            refused = {}
            for pid in doomed:
                try:
                    os.kill(pid, 9)
                except OSError as exc:
                    refused[pid] = "%s: %s" % (type(exc).__name__, exc)
            survivors = list(doomed)
            deadline = time.monotonic() + 5
            while survivors and time.monotonic() < deadline:
                time.sleep(0.25)
                survivors = alive(look(), tracked)
            if survivors:
                print("cleanup: FAILED, still running: %s; kill errors: %s" % (survivors, refused))
                problems.append("cleanup-failed pids=%s" % (survivors,))
            elif doomed:
                print("cleanup: killed pids %s (verified gone)" % (doomed,))
    if listed("") != before:
        problems.append("the default psmux server changed: %s -> %s" % (before, listed("")))
    return problems


try:
    found_problems = main()
except Exception as exc:
    found_problems = ["%s: %s" % (type(exc).__name__, exc)]
if found_problems:
    print("FAIL psmux-servers " + "; ".join(found_problems))
    sys.exit(1)
print("PASS psmux-servers 3/3")
'@

$saved = @{}
$names = @('HOME', 'USERPROFILE', 'GB_STATE', 'FABRIC_STATE', 'GB_BUS', 'FABRIC_BUS', 'CC_COCKPIT_STATE',
           'TMUX_TMPDIR', 'TMUX', 'TMUX_PANE', 'PSMUX_SESSION', 'PSMUX_TARGET_SESSION', 'STEM_CONTROL_PORT',
           'GB_TMUX', 'FABRIC_TMUX', 'GB_TMUX_SOCKET', 'FABRIC_TMUX_SOCKET', 'GB_SESSION_BACKEND',
           'FABRIC_SESSION_BACKEND')
foreach ($n in $names) { $saved[$n] = [Environment]::GetEnvironmentVariable($n, 'Process') }
$code = 1
try {
    foreach ($n in $names) { Remove-Item -LiteralPath ('Env:' + $n) -ErrorAction SilentlyContinue }
    $env:HOME = $home2
    $env:USERPROFILE = $home2
    $env:GB_STATE = $state
    $env:FABRIC_STATE = $state
    $env:GB_BUS = Join-Path $state 'events.jsonl'
    $env:FABRIC_BUS = $env:GB_BUS
    $env:CC_COCKPIT_STATE = $state
    $env:TMUX_TMPDIR = $work
    # gb looks for `tmux`; a psmux install that ships no tmux.exe alias is named explicitly.
    if (-not (Get-Command tmux -ErrorAction SilentlyContinue)) { $env:GB_TMUX = $psmux.Source }
    $probe = Join-Path $work 'probe.py'
    Set-Content -LiteralPath $probe -Value $probeSource -Encoding Ascii
    Write-Output ('win_job_psmux_servers: scratch ' + $work)
    $ErrorActionPreference = 'Continue'      # a native command's stderr must not become a terminating error
    & $py.Source $probe $package $psmux.Source $work 2>&1 | ForEach-Object { Write-Output $_.ToString() }
    $code = $LASTEXITCODE
}
finally {
    foreach ($n in $names) {
        [Environment]::SetEnvironmentVariable($n, $saved[$n], 'Process')
    }
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Output ('win_job_psmux_servers: exit ' + $code)
exit $code
