<#
Names the galaxy-brain test the Windows CI cell tolerates (tools/windows-baseline.json:
galaxy-brain max_failures 1, "one timing-dependent job test (ask id not found)", from a CI run whose
log no one on fabric can read). Runs the galaxy-brain suite ONCE on the real Windows machine, in a
scratch profile, and prints ONLY the unittest FAIL:/ERROR: lines and the Ran/OK/FAILED tail: the test
names, nothing from the machine's state.

Scratch only:
- HOME, USERPROFILE, GB_STATE, FABRIC_STATE, CC_COCKPIT_STATE, GB_BUS, FABRIC_BUS and TMUX_TMPDIR
  point into a new temp directory, removed at the end;
- GB_TMUX_SOCKET and FABRIC_TMUX_SOCKET name one private server label (-L);
- TMUX, STEM_CONTROL_PORT and every PSMUX_* variable are cleared;
- a tmux.exe first on PATH, and named by GB_TMUX, that ENFORCES a private server
  (tools/make_tmux_shim.py: pip's console-script launcher + a Python shim, so no cmd.exe parses any
  argument): it adds -L <label> unless the caller's global options already name a server (-L/-S), so a
  test's OWN private label passes through and a bare tmux can never reach the default server. If pip's
  launcher is missing (mux_shim=unavailable) the suite runs only when the default server holds no
  session but __warm__; otherwise the job stops with verdict=DEFERRED (exit 3) and runs nothing.
  (The run at 9493f1b used a tmux.cmd: it gave tests
  that pass their own -L a second one and put cmd.exe in front of | ^ % in format strings.)
- each failure is printed as test=<FAIL/ERROR line>, why=<its first exception line> and why_end=<the
  block's last line, where a test's own message lands>, masked;
- the default server's session list is read (list-sessions, read-only) before and after, the AFTER
  read with the original environment restored (HOME, USERPROFILE, TMUX_TMPDIR, PATH, TMUX...), and the
  run prints the BEFORE count, then only "unchanged" or how many names appeared or vanished, never
  the names, and FAILS if any did.
- a CRASH is its own verdict: python's real exit code is printed as python_exit=<code> (a native
  access violation is 0xC0000005, printed signed), and when it is neither 0 nor 1 (unittest's own
  codes) or unittest printed no "Ran N tests" result, the run prints verdict=CRASHED, the
  faulthandler dump (-X faulthandler) masked as fault= lines, and exits 4 (DEFERRED is 3).
Isolation from the live server: the enforcing shim, each test's own -L, GB_TMUX_SOCKET for the code
under test, and the before/after check.
A gb command job, one at a time.

usage (from the repository root):
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\check_windows_gb_suite.ps1
#>
$ErrorActionPreference = 'Continue'
"check=windows-gb-suite"
$py = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
if (-not $py) { "verdict=FAIL no python.exe on PATH"; exit 1 }
"python_version=" + (& $py -c "import sys; print(sys.version.split()[0])")
# the real multiplexer, resolved BEFORE the copy goes on PATH
$mux = $null
foreach ($n in @('psmux.exe', 'tmux.exe')) {
    $c = Get-Command $n -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { $mux = $c.Source; break }
}
"mux=" + $(if ($mux) { Split-Path -Leaf $mux } else { 'none' })
function Get-DefaultSessions {
    if (-not $mux) { return @() }
    $o = & $mux list-sessions -F '#{session_name}' 2>$null
    if ($LASTEXITCODE -ne 0) { return @() }   # no default server running: an empty list
    return @($o | Where-Object { $_ } | Sort-Object)
}
$before = Get-DefaultSessions
# the count only (never names), so a read that saw no default server (0) is visible, not a blind "unchanged"
"default_server_sessions_before=" + $before.Count
# the whole original environment, restored before the AFTER read so it sees the same server as BEFORE
$saved = @{}
Get-ChildItem Env: | ForEach-Object { $saved[$_.Name] = $_.Value }
$id = [guid]::NewGuid().ToString('N').Substring(0, 8)
$label = 'gbsuite' + $id
$t = Join-Path $env:TEMP ('gb-suite-' + $id)
New-Item -ItemType Directory -Path $t | Out-Null
New-Item -ItemType Directory -Path "$t\bin", "$t\tmux" | Out-Null
$env:HOME = $t; $env:USERPROFILE = $t
$env:GB_STATE = "$t\gb"; $env:FABRIC_STATE = "$t\gb"; $env:CC_COCKPIT_STATE = "$t\state"
$env:GB_BUS = "$t\bus.jsonl"; $env:FABRIC_BUS = "$t\bus.jsonl"
$env:TMUX_TMPDIR = "$t\tmux"
$env:GB_TMUX_SOCKET = $label; $env:FABRIC_TMUX_SOCKET = $label
foreach ($v in @('TMUX', 'TMUX_PANE', 'STEM_CONTROL_PORT')) { Remove-Item "Env:$v" -ErrorAction SilentlyContinue }
Get-ChildItem Env: | Where-Object { $_.Name -like 'PSMUX_*' } | ForEach-Object { Remove-Item ("Env:" + $_.Name) }
$deferred = $false
$crashed = $false
if ($mux) {
    # an ENFORCING tmux.exe (adds -L unless the caller names a server). Without it nothing enforces the
    # private server, so the suite runs ONLY if the default server holds no session but __warm__ (the
    # BEFORE list, read moments ago with the original environment); otherwise DEFERRED, nothing run.
    $mk = & $py (Join-Path (Get-Location).Path 'tools\make_tmux_shim.py') --real $mux --label $label --out "$t\bin" 2>&1
    if ($LASTEXITCODE -eq 0) { "mux_shim=enforcing" }
    else {
        "mux_shim=unavailable (" + (($mk | Select-Object -Last 1) -join ' ') + ")"
        $live = @($before | Where-Object { $_ -ne '__warm__' }).Count
        "default_server_live_sessions=" + $live
        if ($live -gt 0) { $deferred = $true }
        Copy-Item -LiteralPath $mux -Destination "$t\bin\tmux.exe"
    }
    $env:PATH = "$t\bin;" + $env:PATH
    $env:GB_TMUX = "$t\bin\tmux.exe"
    "mux_version_via_bin=" + ((& "$t\bin\tmux.exe" -V 2>&1) -join ' ')
    Remove-Item Env:FABRIC_TMUX -ErrorAction SilentlyContinue
}
try {
  if ($deferred) {
    "verdict=DEFERRED no enforcing tmux shim and the default server holds live sessions: nothing run"
  } else {
    Push-Location galaxy-brain
    # -X faulthandler: a native crash prints which threads were where (to stderr, captured here)
    $o = & $py -X faulthandler -m unittest discover -s tests 2>&1 | Out-String
    $rc = $LASTEXITCODE
    Pop-Location
    "rc=" + $rc
    "python_exit=" + $rc
    $lines = $o -split "`r?`n"
    $named = @($lines | Where-Object { $_ -match '^(FAIL|ERROR): ' })
    "failures_named=" + $named.Count
    # each failure's FIRST exception line (e.g. "AssertionError: ... != ..."): why, not just which.
    # Masked with the ORIGINAL profile path, user and machine names ($saved: the environment here is
    # still the scratch one) and the scratch dir; at most 300 characters.
    $real = @($saved['USERPROFILE'], $t, $saved['USERNAME'], $saved['COMPUTERNAME']) | Where-Object { $_ }
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -notmatch '^(FAIL|ERROR): ') { continue }
        "test=" + $lines[$i]
        $why = ''; $end = ''
        for ($j = $i + 1; $j -lt $lines.Count; $j++) {
            $x = $lines[$j]
            if ($x -match '^(======|FAIL: |ERROR: )' -or ($x -match '^------' -and $why)) { break }
            if (-not $why -and $x -match '^[A-Za-z_][\w.]*: ' -and $x -notmatch '^Traceback') { $why = $x }
            if ($why -and $x.Trim()) { $end = $x }
        }
        # why= is the first exception line; why_end= the block's last line, where unittest puts a
        # test's own message after a multi-line diff (e.g. "... : owner=<me> aces=[...]")
        foreach ($pair in @(@('why', $why), @('why_end', $end))) {
            $v = [string]$pair[1]
            if (-not $v -or ($pair[0] -eq 'why_end' -and $v -eq $why)) { continue }
            foreach ($r in $real) { $v = $v.Replace([string]$r, '<masked>') }
            if ($v.Length -gt 300) { $v = $v.Substring(0, 300) }
            $pair[0] + "=" + $v
        }
    }
    "tail=" + ((($lines | Where-Object { $_ -match '^(Ran \d+ tests|OK|FAILED \()' }) | Select-Object -Last 3) -join ' | ')
    # unittest exits 0 or 1 and prints "Ran N tests"; anything else is python dying under the suite
    $ran = @($lines | Where-Object { $_ -match '^Ran \d+ tests' }).Count
    if (($rc -ne 0 -and $rc -ne 1) -or $ran -eq 0) {
        $crashed = $true
        "verdict=CRASHED python exit " + $rc + " (unittest exits 0 or 1 and prints Ran N tests)"
        $faults = @($lines | Where-Object { $_ -match '^(python(\.exe)? : )?(Windows fatal exception|Fatal Python error|Current thread|Thread 0x|Stack \(most|  File |  <no Python frame>)' }) | Select-Object -First 80
        foreach ($x in $faults) {
            $v = [string]$x
            foreach ($r in $real) { $v = $v.Replace([string]$r, '<masked>') }
            if ($v.Length -gt 300) { $v = $v.Substring(0, 300) }
            "fault=" + $v
        }
    }
  }
} finally {
    # the PRIVATE server only, while the scratch TMUX_TMPDIR it was started under is still set
    if ($mux) { & $mux -L $label kill-server 2>$null | Out-Null }
    Get-ChildItem Env: | Where-Object { -not $saved.ContainsKey($_.Name) } | ForEach-Object { Remove-Item ("Env:" + $_.Name) }
    foreach ($k in $saved.Keys) { Set-Item -Path ("Env:" + $k) -Value $saved[$k] }
    Remove-Item -Recurse -Force $t -ErrorAction SilentlyContinue
}
$after = Get-DefaultSessions
# names compared, never printed: "unchanged", or how many names appeared or vanished
$gone = @($before | Where-Object { $after -notcontains $_ }).Count
$new = @($after | Where-Object { $before -notcontains $_ }).Count
if (($gone + $new) -eq 0) { "default_server_sessions=unchanged" }
else {
    "default_server_sessions=CHANGED appeared=$new vanished=$gone"
    "verdict=FAIL the default server's session names changed during the run"; exit 1
}
if ($deferred) { exit 3 }
if ($crashed) { exit 4 }
