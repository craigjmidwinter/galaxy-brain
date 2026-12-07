# win_job_console.ps1 - the Windows operator-console job (Console slice D): the console against a REAL scratch stemd.
#
# A gb COMMAND job for the Windows runner, run one at a time, from the root of a checkout at a pinned sha:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\win_job_console.ps1
#
# It runs tools\console_win_check.py: a throwaway stemd in a temp state home with NO tmux at all, the four /ui/console
# files fetched, EVERY route console.js requests fetched with GET (the list is read from console.js), /events checked
# by its headers, tools\console_check.py, and the node model test when node is installed. READ-ONLY: it makes no POST
# and writes nothing outside its temp directory. PURE ASCII.
#
# THE HOUSE RULES: one fresh temp directory holds HOME, USERPROFILE, the gb/fabric state, the bus,
# CC_COCKPIT_STATE and TMUX_TMPDIR, and is removed in `finally`; TMUX, TMUX_PANE, PSMUX_SESSION,
# PSMUX_TARGET_SESSION, STEM_CONTROL_PORT, PYTHONUTF8, COCKPIT_TMUX, MINDSEYE_TMUX and MINDSEYE_TMUX_SOCKET are cleared
# first and restored after. The scratch stemd listens on 127.0.0.1 on a free port and is stopped, tree and all, by the
# checker whatever happened. It touches no live supervisor, stemd, gbd, psmux session or ~/.cockpit.
#
# Exit code: the checker's (0 = every step passed).

$ErrorActionPreference = 'Stop'
$repo = (Get-Location).Path
$probe = Join-Path $repo 'tools\console_win_check.py'
if (-not (Test-Path -LiteralPath $probe)) {
    Write-Output ('win_job_console: run this from the checkout root; no ' + $probe)
    exit 2
}
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Output 'win_job_console: no python on PATH'
    exit 2
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ('console-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
$home2 = Join-Path $work 'home'
$state = Join-Path $work 'state'
New-Item -ItemType Directory -Path $work, $home2, $state | Out-Null

$saved = @{}
$names = @('HOME', 'USERPROFILE', 'GB_STATE', 'FABRIC_STATE', 'GB_BUS', 'FABRIC_BUS', 'CC_COCKPIT_STATE',
           'TMUX_TMPDIR', 'TMUX', 'TMUX_PANE', 'PSMUX_SESSION', 'PSMUX_TARGET_SESSION', 'STEM_CONTROL_PORT',
           'PYTHONUTF8', 'COCKPIT_TMUX', 'MINDSEYE_TMUX', 'MINDSEYE_TMUX_SOCKET')
foreach ($n in $names) { $saved[$n] = [Environment]::GetEnvironmentVariable($n, 'Process') }
$code = 1
try {
    foreach ($n in @('TMUX', 'TMUX_PANE', 'PSMUX_SESSION', 'PSMUX_TARGET_SESSION', 'STEM_CONTROL_PORT', 'PYTHONUTF8', 'COCKPIT_TMUX', 'MINDSEYE_TMUX', 'MINDSEYE_TMUX_SOCKET')) {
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
    Write-Output ('win_job_console: scratch ' + $work)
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
Write-Output ('win_job_console: exit ' + $code)
exit $code
