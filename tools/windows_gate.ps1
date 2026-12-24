<#
    windows_gate.ps1 - the Windows gate: every layer's tests, judged by tools\windows_ratchet.py.

    Run from a checkout root, on a box prepared by tools\ec2_windows_bootstrap.ps1:

        powershell -NoProfile -ExecutionPolicy Bypass -File tools\windows_gate.ps1 [-Sha <sha>] [-Baseline <json>]

    Logs: %TEMP%\gb-windows-gate\<sha>\ (G.log galaxy-brain, B.log brainstem, M.log minds-eye, X.log
    boundaries), each ending in "exit=<code>". The last line is "WINDOWS-GATE PASS <sha>" (exit 0) or
    "WINDOWS-GATE FAIL <sha>" (exit 1). -Sha defaults to HEAD; the gate tests the working tree, so a sha
    that is not HEAD fails. galaxy-brain's job script exits 3 when DEFERRED and 4 when python CRASHED under
    the suite (printed as "galaxy-brain: CRASHED (exit <python's code>)"); either fails the layer.
    Windows PowerShell 5.1 syntax only. PURE ASCII.
#>
param(
    [string] $Sha = '',
    [string] $Baseline = 'tools\windows-baseline.json'
)
$ErrorActionPreference = 'Continue'

function Stop-Gate($Reason) {
    Write-Output "windows-gate: $Reason"
    Write-Output ("WINDOWS-GATE FAIL " + $(if ($Sha) { $Sha } else { 'unknown' }))
    exit 1
}

$root = (Get-Location).Path
if (-not (Test-Path -LiteralPath (Join-Path $root 'tools\windows_ratchet.py'))) { Stop-Gate 'run from the root of a checkout' }
if (-not (Test-Path -LiteralPath $Baseline)) { Stop-Gate "no baseline at $Baseline" }
$git = (Get-Command git.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $git) { Stop-Gate 'no git.exe on PATH' }
$py = (Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $py) { Stop-Gate 'no python.exe on PATH' }
$head = [string](& $git rev-parse HEAD)
if ($LASTEXITCODE -ne 0 -or -not $head) { Stop-Gate 'git rev-parse HEAD failed' }
if ($Sha) {
    $want = [string](& $git rev-parse --verify --quiet ($Sha + '^{commit}'))
    if ($want -ne $head) { Stop-Gate "-Sha $Sha is not the checked-out HEAD $head" }
}
$Sha = $head

# Git Bash, found from git itself. Never "bash" from PATH: System32\bash.exe is WSL's.
$bash = $null
$execPath = [string](& $git --exec-path)   # <Git>/mingw64/libexec/git-core
if ($execPath) {
    $gitRoot = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent ($execPath -replace '/', '\')))
    $candidate = Join-Path $gitRoot 'bin\bash.exe'
    if (Test-Path -LiteralPath $candidate) { $bash = $candidate }
}
if (-not $bash) { Stop-Gate 'Git Bash (bin\bash.exe beside git) not found' }

$logDir = Join-Path $env:TEMP ('gb-windows-gate\' + $Sha)
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$logs = @{}
foreach ($n in @('G', 'B', 'M', 'X')) {
    $logs[$n] = Join-Path $logDir ($n + '.log')
    Remove-Item -LiteralPath $logs[$n] -Force -ErrorAction SilentlyContinue   # a stale log must never be judged
}
Write-Output "windows-gate: sha=$Sha logs=$logDir"

# One step, its output written to the log as the raw bytes the child printed (PowerShell 5.1 pipelines would
# re-encode them, and the ratchet splits brainstem's summary on a non-ASCII separator). Returns the exit code.
# WaitForExit, not -Wait: -Wait also waits for any background process a test left behind.
function Invoke-Step($Log, $Exe, $Arguments, $Dir) {
    $errLog = $Log + '.err'
    try {
        $p = Start-Process -FilePath $Exe -ArgumentList $Arguments -WorkingDirectory $Dir -NoNewWindow -PassThru -RedirectStandardOutput $Log -RedirectStandardError $errLog -ErrorAction Stop
        $null = $p.Handle   # without this 5.1 loses ExitCode
        $p.WaitForExit()
        $code = $p.ExitCode
    } catch {
        Write-Host ("windows-gate: could not run " + $Exe + ": " + $_.Exception.Message)
        $code = 127
    }
    if (Test-Path -LiteralPath $errLog) {
        $bytes = [IO.File]::ReadAllBytes($errLog)
        $stream = [IO.File]::Open($Log, [IO.FileMode]::Append)
        try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Close() }
        Remove-Item -LiteralPath $errLog -Force -ErrorAction SilentlyContinue
    }
    return $code
}

function Add-LogLine($Log, $Line) { [IO.File]::AppendAllText($Log, "`n" + $Line + "`n") }

# Scratch state for every layer: no test writes a live state home or bus.
$saved = @{}
Get-ChildItem Env: | ForEach-Object { $saved[$_.Name] = $_.Value }
$scratch = Join-Path $env:TEMP ('gbg-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $scratch | Out-Null
$galaxyFailed = $false
try {
    $env:GB_STATE = "$scratch\gb"; $env:FABRIC_STATE = "$scratch\gb"; $env:CC_COCKPIT_STATE = "$scratch\state"
    $env:GB_BUS = "$scratch\bus.jsonl"; $env:FABRIC_BUS = "$scratch\bus.jsonl"
    foreach ($v in @('TMUX', 'TMUX_PANE', 'STEM_CONTROL_PORT')) { Remove-Item "Env:$v" -ErrorAction SilentlyContinue }

    # galaxy-brain, through the job script (its own scratch profile and private psmux server)
    Write-Output 'windows-gate: galaxy-brain'
    $shell = Join-Path $PSHOME 'powershell.exe'
    if (-not (Test-Path -LiteralPath $shell)) { $shell = Join-Path $PSHOME 'pwsh.exe' }
    $code = Invoke-Step $logs['G'] $shell '-NoProfile -ExecutionPolicy Bypass -File tools\check_windows_gb_suite.ps1' $root
    if ($code -eq 0) {
        # The job script prints unittest's result on one "tail=" line; the ratchet wants "OK" or "FAILED (...)"
        # at the start of a line. Only on exit 0: a non-zero exit must leave the layer without a result.
        $tail = @(Get-Content -LiteralPath $logs['G'] | Where-Object { $_ -like 'tail=Ran *' }) | Select-Object -Last 1
        if ($tail) { foreach ($part in ($tail.Substring(5) -split ' \| ')) { Add-LogLine $logs['G'] $part } }
    } else {
        $galaxyFailed = $true
        if ($code -eq 3) { Write-Output 'galaxy-brain: DEFERRED (exit 3)' }
        elseif ($code -eq 4) {
            # the job script's own crash verdict: python's real exit code (0xC0000005 is an access violation)
            $pyLine = @(Get-Content -LiteralPath $logs['G'] | Where-Object { $_ -like 'python_exit=*' }) | Select-Object -Last 1
            $pyExit = if ($pyLine) { $pyLine.Substring(12) } else { 'unknown' }
            Write-Output "galaxy-brain: CRASHED (exit $pyExit), see the fault= lines in G.log"
        }
        else { Write-Output "galaxy-brain: the suite job failed (exit $code), see G.log" }
    }
    Add-LogLine $logs['G'] "exit=$code"

    Write-Output 'windows-gate: brainstem'
    $env:PYTHONUTF8 = '1'
    $code = Invoke-Step $logs['B'] $bash '-c "exec bash brainstem/run-tests.sh 2>&1"' $root
    Add-LogLine $logs['B'] "exit=$code"
    if ($saved.ContainsKey('PYTHONUTF8')) { $env:PYTHONUTF8 = $saved['PYTHONUTF8'] } else { Remove-Item Env:PYTHONUTF8 }

    Write-Output 'windows-gate: minds-eye'
    $code = Invoke-Step $logs['M'] $py '-m unittest discover -s tests -q' (Join-Path $root 'minds-eye')
    Add-LogLine $logs['M'] "exit=$code"

    Write-Output 'windows-gate: boundaries'
    $code = Invoke-Step $logs['X'] $py 'tools\boundaries.py check . --map docs\BOUNDARIES.md' $root
    Add-LogLine $logs['X'] "exit=$code"
} finally {
    Get-ChildItem Env: | Where-Object { -not $saved.ContainsKey($_.Name) } | ForEach-Object { Remove-Item ("Env:" + $_.Name) }
    foreach ($k in $saved.Keys) { Set-Item -Path ("Env:" + $k) -Value $saved[$k] }
    Remove-Item -LiteralPath $scratch -Recurse -Force -ErrorAction SilentlyContinue
}

& $py tools\windows_ratchet.py --baseline $Baseline --brainstem $logs['B'] --galaxy-brain $logs['G'] --minds-eye $logs['M'] --boundary $logs['X']
$ratchet = $LASTEXITCODE
if ($ratchet -eq 0 -and -not $galaxyFailed) { Write-Output "WINDOWS-GATE PASS $Sha"; exit 0 }
Write-Output "WINDOWS-GATE FAIL $Sha"
exit 1
