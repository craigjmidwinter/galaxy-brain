# win_job_install.ps1 - the Windows row 2 job: do the three native install.ps1 scripts work on real Windows?
#
# A gb COMMAND job for the Windows runner, run one at a time, from the root of a checkout at a pinned sha:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File tools\win_job_install.ps1
#
# It runs tools\check_install_ps1.ps1, which runs brainstem\install.ps1, galaxy-brain\install\install.ps1 (and its
# -Uninstall) and minds-eye\install.ps1 EACH in a child Windows PowerShell whose profile is a fresh scratch directory
# (USERPROFILE, HOME, GB_STATE, FABRIC_STATE and CC_COCKPIT_STATE all inside it), then checks what was written there: the
# .cmd shims and that they run, the protected state directory's ACL, and that the minds-eye installer either installs or
# refuses by name when psmux is missing. The installers do not edit PATH or register a task (they print the command and
# leave it to the user), so nothing here reaches outside the scratch profiles. It has only ever run in CI, where its
# step is still non-blocking; this is its first real run. PURE ASCII.
#
# THE HOUSE RULES: one fresh temp directory is this job's own HOME/USERPROFILE/state/bus/CC_COCKPIT_STATE/TMUX_TMPDIR
# (the installers' children get their own per-check scratch on top), removed in `finally`; TMUX, TMUX_PANE,
# PSMUX_SESSION, PSMUX_TARGET_SESSION, STEM_CONTROL_PORT, PYTHONUTF8, COCKPIT_TMUX, MINDSEYE_TMUX and
# MINDSEYE_TMUX_SOCKET are cleared first and restored after. No daemon is started and no psmux session is touched.
#
# Exit code: the check's (0 = every check passed).

$ErrorActionPreference = 'Stop'
$repo = (Get-Location).Path
$probe = Join-Path $repo 'tools\check_install_ps1.ps1'
if (-not (Test-Path -LiteralPath $probe)) {
    Write-Output ('win_job_install: run this from the checkout root; no ' + $probe)
    exit 2
}
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Output 'win_job_install: no python on PATH'
    exit 2
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ('install-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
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
    Write-Output ('win_job_install: scratch ' + $work)
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $ErrorActionPreference = 'Continue'      # a native command's stderr must not become a terminating error
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $probe 2>&1 | ForEach-Object { Write-Output $_.ToString() }
    $code = $LASTEXITCODE
}
finally {
    foreach ($n in $names) {
        [Environment]::SetEnvironmentVariable($n, $saved[$n], 'Process')
    }
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Output ('win_job_install: exit ' + $code)
exit $code
