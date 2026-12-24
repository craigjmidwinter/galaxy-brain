<#
Does the native-stack scheduled task show a console window when it starts? Run in SCRATCH.

It registers a scratch task through the real installer (-ScratchRun: disabled, no trigger), then
-Runs times enables and starts it and, for 10 s, samples every 50 ms the conhost, OpenConsole,
powershell, pwsh, python and cmd processes started after the trigger that own a window. The real
supervisor runs with -Scratch and starts a real gbd on a free loopback port (no stemd), with its
own mutex, state and launcher directory; -SkipFirewall. It is stopped after each run, by its own
pid tree, so every run is a full start. The live task and stack are never touched.

A run in which the supervisor never appears, or appears in another logon session (whose windows
this process cannot see), is a FAIL, not a pass.

-LogonType S4U (the default) runs the task in session 0: run it over ssh (also session 0), and
read visible=0 as "nothing reached a desktop", not as a measurement of what a desktop user sees.
That measurement is -LogonType Interactive, run in the logged-on desktop session. S4U run from a
desktop session fails as supervisor-in-another-session.

usage (from the repository root, ELEVATED):
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\check_windows_console_flash.ps1 [-Runs 3] [-LogonType S4U|Interactive]
Ends with PASS console-flash ... (exit 0) or FAIL console-flash ... (exit 1); not elevated it
prints NEEDS-ADMIN and exits 3.
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 20)] [int] $Runs = 3,
    # The task's logon type, passed to the installer. S4U needs no desktop logon (this check is run
    # elevated, possibly over ssh); Interactive needs the user logged on at the desktop.
    [ValidateSet('Interactive', 'S4U')] [string] $LogonType = 'S4U'
)

$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$windowsPrincipal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $windowsPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Output 'NEEDS-ADMIN'
    exit 3
}

$installer = Join-Path (Split-Path -Parent $PSScriptRoot) 'galaxy-brain\install\install-windows-stack.ps1'
$id = [guid]::NewGuid().ToString('N').Substring(0, 8)
$taskName = "gb-scratch-flash-$id"
$scratch = Join-Path $env:TEMP "gb-console-flash-$id"
$mutex = "Local\GalaxyBrainScratch-$id"
$taskkill = Join-Path $env:SystemRoot 'System32\taskkill.exe'
$watched = @('conhost', 'OpenConsole', 'powershell', 'pwsh', 'python', 'cmd')
$mySession = (Get-Process -Id $PID).SessionId
$visible = @{}
$problem = ''

function Get-ScratchSupervisor {
    @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like ('*' + $mutex + '*') })
}

function Stop-ScratchSupervisor {
    foreach ($p in @(Get-ScratchSupervisor)) {
        $ErrorActionPreference = 'Continue'
        & $taskkill /F /T /PID $p.ProcessId 2>&1 | Out-Null
    }
}

function Wait-TaskReady {
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline) {
        if ([string](Get-ScheduledTask -TaskName $taskName).State -eq 'Ready') { return $true }
        Start-Sleep -Milliseconds 200
    }
    return $false
}

$port = 0
for ($i = 0; $i -lt 50 -and -not $port; $i++) {
    $candidate = Get-Random -Minimum 20000 -Maximum 29999
    if ($candidate -eq 8787) { continue }
    $l = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $candidate)
    try { $l.Start(); $l.Stop(); $port = $candidate } catch { }
}
if (-not $port) {
    Write-Output 'FAIL console-flash visible=0 names=no-free-port'
    exit 1
}

Write-Output ('logon_type=' + $LogonType)
if ($LogonType -eq 'S4U') {
    Write-Output 'note=S4U runs the task in session 0: visible=0 only proves nothing reached a desktop; measure with -LogonType Interactive from a desktop logon'
}
# S4U registration needs -Elevated; -SkipSafeDirectory keeps this run out of the user's git config
# (the ACL step of -Elevated only touches the scratch state root).
$logonArgs = @{ LogonType = $LogonType }
if ($LogonType -eq 'S4U') { $logonArgs.Elevated = $true; $logonArgs.SkipSafeDirectory = $true }

try {
    New-Item -ItemType Directory -Path $scratch -Force | Out-Null
    & $installer -TaskName $taskName -LauncherDir $scratch -SkipFirewall -StateRoot $scratch `
        -MutexName $mutex -NoAdopt -NoStemd -ScratchRun -RunnerPort $port `
        -TrustedNetwork '127.0.0.1/32' @logonArgs | Out-Null

    for ($run = 1; $run -le $Runs -and -not $problem; $run++) {
        Enable-ScheduledTask -TaskName $taskName | Out-Null
        $trigger = Get-Date
        Start-ScheduledTask -TaskName $taskName
        $seenSupervisor = $false
        $lastLook = $trigger
        $deadline = $trigger.AddSeconds(10)
        while ((Get-Date) -lt $deadline) {
            foreach ($p in @(Get-Process -Name $watched -ErrorAction SilentlyContinue)) {
                try {
                    if ($p.MainWindowHandle -ne [IntPtr]::Zero -and $p.StartTime -gt $trigger) {
                        $visible[$p.Id] = $p.ProcessName
                    }
                } catch { }   # it exited between the listing and the read
            }
            # the CIM query is slow, so it runs once a second, not on every sample
            if (-not $seenSupervisor -and ((Get-Date) - $lastLook).TotalSeconds -ge 1) {
                $lastLook = Get-Date
                foreach ($s in @(Get-ScratchSupervisor)) {
                    $seenSupervisor = $true
                    if ($s.SessionId -ne $mySession) { $problem = 'supervisor-in-another-session' }
                }
            }
            Start-Sleep -Milliseconds 50
        }
        if (-not $seenSupervisor) { $problem = 'supervisor-never-started' }
        if (-not (Wait-TaskReady)) { $problem = 'task-not-ready' }
        Stop-ScratchSupervisor
    }
} catch {
    $problem = 'error'
    Write-Output ('error=' + [string]$_)
} finally {
    Stop-ScratchSupervisor
    try {
        & $installer -Uninstall -TaskName $taskName -LauncherDir $scratch -SkipFirewall | Out-Null
    } catch { Write-Output ('uninstall_error=' + [string]$_) }
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { $problem = 'scratch-task-left' }
    Remove-Item -Recurse -Force $scratch -ErrorAction SilentlyContinue
}

if ($visible.Count -or $problem) {
    $names = @($visible.Values)
    if ($problem) { $names += $problem }
    Write-Output ('FAIL console-flash visible={0} names={1}' -f $visible.Count, ($names -join ','))
    exit 1
}
Write-Output ('PASS console-flash visible=0 runs={0}' -f $Runs)
exit 0
