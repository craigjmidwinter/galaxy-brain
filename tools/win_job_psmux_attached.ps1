# win_job_psmux_attached.ps1 - the Windows row 20 job: with a psmux client attached, does a send to a qualified target stay there?
#
# A gb COMMAND job for the Windows runner, run one at a time, from the root of a checkout at a pinned sha:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\win_job_psmux_attached.ps1
#
# It runs tools\psmux_attached_probe.py, which attaches a client in a hidden window to one of two sessions on a private
# psmux server, sends 20 marked lines to each and counts where they landed. It prints one line, "PASS psmux-attached 40/40"
# or "FAIL psmux-attached landed=<n>/40 misrouted=<n>". Either is a finding (docs/WINDOWS.md row 20). It never creates the
# switch file psmux-attached-ok: a person does that, only after a PASS. PURE ASCII (a legacy code page garbles anything else).
#
# THE HOUSE RULES, in the order they are applied:
#   * everything lives in ONE fresh temp directory: HOME, USERPROFILE, the gb/fabric state, the bus,
#     CC_COCKPIT_STATE and TMUX_TMPDIR all point inside it, and it is removed in `finally`;
#   * TMUX, TMUX_PANE, PSMUX_SESSION, PSMUX_TARGET_SESSION, STEM_CONTROL_PORT and PYTHONUTF8 are cleared first.
#     COCKPIT_TMUX is KEPT: it names the psmux binary to measure (else tmux or psmux on PATH);
#   * the probe only runs `kill-server` on its own -L label, and only after it has PROVEN that server is not the
#     default. Otherwise it removes its own sessions by name.
#
# Exit code: the probe's (0 = PASS).

$ErrorActionPreference = 'Stop'
$repo = (Get-Location).Path
$probe = Join-Path $repo 'tools\psmux_attached_probe.py'
if (-not (Test-Path -LiteralPath $probe)) {
    Write-Output ('win_job_psmux_attached: run this from the checkout root; no ' + $probe)
    exit 2
}
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Output 'win_job_psmux_attached: no python on PATH'
    exit 2
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ('row20-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
$home2 = Join-Path $work 'home'
$state = Join-Path $work 'state'
New-Item -ItemType Directory -Path $work, $home2, $state | Out-Null

$saved = @{}
$names = @('HOME', 'USERPROFILE', 'GB_STATE', 'FABRIC_STATE', 'GB_BUS', 'FABRIC_BUS', 'CC_COCKPIT_STATE',
           'TMUX_TMPDIR', 'TMUX', 'TMUX_PANE', 'PSMUX_SESSION', 'PSMUX_TARGET_SESSION', 'STEM_CONTROL_PORT',
           'PYTHONUTF8')
foreach ($n in $names) { $saved[$n] = [Environment]::GetEnvironmentVariable($n, 'Process') }
$code = 1
try {
    foreach ($n in @('TMUX', 'TMUX_PANE', 'PSMUX_SESSION', 'PSMUX_TARGET_SESSION', 'STEM_CONTROL_PORT', 'PYTHONUTF8')) {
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
    Write-Output ('win_job_psmux_attached: scratch ' + $work)
    # PowerShell decodes a native command's output with [Console]::OutputEncoding (the OEM page by default) and
    # writes the job log with it: both must be UTF-8 or a dash and U+00B7 come out as single bytes (U+FFFD).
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
Write-Output ('win_job_psmux_attached: exit ' + $code)
exit $code
