# win_job_psmux_send.ps1 - the Windows row 19 TOOL-LEVEL job: do stem-send, stem-stop and the stemd channels reach the named session on psmux?
#
# A gb COMMAND job for the Windows runner, run one at a time, from the root of a checkout at a pinned sha:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\win_job_psmux_send.ps1
#
# It runs tools\psmux_send_probe.py: several sessions that share window and pane ids on a private psmux server, a send,
# a stop, a queued send and a key press to each, and a read of where each landed. Run it only after the lifts are on origin;
# the job prints the sha it measured. Plan: katra/tasks/2026-11-29-job-plan-stem-send-to-two-sessions-on-a-private-psmux-after-the-lifts.md.
# PURE ASCII (a legacy code page garbles anything else).
#
# THE HOUSE RULES, in the order they are applied:
#   * everything lives in ONE fresh temp directory: HOME, USERPROFILE, the gb/fabric state, the bus,
#     CC_COCKPIT_STATE and TMUX_TMPDIR all point inside it, and it is removed in `finally`;
#   * TMUX, TMUX_PANE, PSMUX_SESSION, PSMUX_TARGET_SESSION, STEM_CONTROL_PORT and PYTHONUTF8 are cleared first
#     (the probe sets PYTHONUTF8 itself), so nothing here can reach a live supervisor, stemd, gbd or session;
#   * the probe lists the DEFAULT psmux server read-only before and after and FAILS if it changed. It only
#     runs `kill-server` on its own -L label, and only after it has PROVEN that server is not the default
#     (a session made through its flags is invisible to the unflagged psmux). If psmux ignores -L, the
#     probe stops at that step and kills nothing. Report that line: it is the finding.
#
# Exit code: the probe's (0 = every step passed).

$ErrorActionPreference = 'Stop'
$repo = (Get-Location).Path
$probe = Join-Path $repo 'tools\psmux_send_probe.py'
if (-not (Test-Path -LiteralPath $probe)) {
    Write-Output ('win_job_psmux_send: run this from the checkout root; no ' + $probe)
    exit 2
}
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Output 'win_job_psmux_send: no python on PATH'
    exit 2
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ('send-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
$scratch = Join-Path $work 'probe'          # the probe makes this one itself: it must not exist yet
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
    Write-Output ('win_job_psmux_send: scratch ' + $work)
    # PowerShell decodes a native command's output with [Console]::OutputEncoding (the OEM page by default) and
    # writes the job log with it: both must be UTF-8 or a dash and U+00B7 come out as single bytes (U+FFFD).
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $ErrorActionPreference = 'Continue'      # a native command's stderr must not become a terminating error
    & $py.Source $probe $scratch 2>&1 | ForEach-Object { Write-Output $_.ToString() }
    $code = $LASTEXITCODE
}
finally {
    foreach ($n in $names) {
        [Environment]::SetEnvironmentVariable($n, $saved[$n], 'Process')
    }
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Output ('win_job_psmux_send: exit ' + $code)
exit $code
