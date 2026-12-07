# win_job_pid_alive.ps1 - the Windows row 28 job: does stem-accounts' pid_alive tell the truth on real Windows?
#
# A gb COMMAND job for the Windows runner, run one at a time, from the root of a checkout at a pinned sha:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\win_job_pid_alive.ps1
#
# It runs tools\pid_alive_probe.py: real child processes only (a sleeping python, the F3 wait in execute(), a pid
# that cannot exist, pid 4 = System). It is the first real run of the ctypes OpenProcess + GetExitCodeProcess path,
# which had only run against a fake kernel32. PURE ASCII.
#
# THE HOUSE RULES: one fresh temp directory holds HOME, USERPROFILE, the gb/fabric state, the bus,
# CC_COCKPIT_STATE and TMUX_TMPDIR, and is removed in `finally`; TMUX, TMUX_PANE, PSMUX_SESSION,
# PSMUX_TARGET_SESSION, STEM_CONTROL_PORT, PYTHONUTF8 and COCKPIT_TMUX are cleared first and restored after. The
# probe starts no tmux, no daemon and no network; it ends only its own children.
#
# Exit code: the probe's (0 = every step passed).

$ErrorActionPreference = 'Stop'
$repo = (Get-Location).Path
$probe = Join-Path $repo 'tools\pid_alive_probe.py'
if (-not (Test-Path -LiteralPath $probe)) {
    Write-Output ('win_job_pid_alive: run this from the checkout root; no ' + $probe)
    exit 2
}
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Output 'win_job_pid_alive: no python on PATH'
    exit 2
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ('row28-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
$home2 = Join-Path $work 'home'
$state = Join-Path $work 'state'
New-Item -ItemType Directory -Path $work, $home2, $state | Out-Null

$saved = @{}
$names = @('HOME', 'USERPROFILE', 'GB_STATE', 'FABRIC_STATE', 'GB_BUS', 'FABRIC_BUS', 'CC_COCKPIT_STATE',
           'TMUX_TMPDIR', 'TMUX', 'TMUX_PANE', 'PSMUX_SESSION', 'PSMUX_TARGET_SESSION', 'STEM_CONTROL_PORT',
           'PYTHONUTF8', 'COCKPIT_TMUX')
foreach ($n in $names) { $saved[$n] = [Environment]::GetEnvironmentVariable($n, 'Process') }
$code = 1
try {
    foreach ($n in @('TMUX', 'TMUX_PANE', 'PSMUX_SESSION', 'PSMUX_TARGET_SESSION', 'STEM_CONTROL_PORT', 'PYTHONUTF8', 'COCKPIT_TMUX')) {
        Remove-Item -LiteralPath ('Env:' + $n) -ErrorAction SilentlyContinue
    }
    $env:HOME = $home2
    $env:USERPROFILE = $home2
    $env:GB_STATE = $state
    $env:FABRIC_STATE = $state
    $env:GB_BUS = Join-Path $state 'events.jsonl'
    $env:FABRIC_BUS = $env:GB_BUS
    $env:CC_COCKPIT_STATE = $state
    $env:TMUX_TMPDIR = $work
    Write-Output ('win_job_pid_alive: scratch ' + $work)
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $ErrorActionPreference = 'Continue'      # a native command's stderr must not become a terminating error
    & $py.Source $probe 2>&1 | ForEach-Object { Write-Output $_.ToString() }
    $code = $LASTEXITCODE
}
finally {
    foreach ($n in $names) {
        [Environment]::SetEnvironmentVariable($n, $saved[$n], 'Process')
    }
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Output ('win_job_pid_alive: exit ' + $code)
exit $code
