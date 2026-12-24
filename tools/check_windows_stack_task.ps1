<#
Windows row 4: does install-windows-stack.ps1's scheduled task run, and come back when its
process dies? Run in SCRATCH, so a live stack is never touched.

What it does:
  1. It records the live stack's task state, its launcher hash and its firewall rule count.
  2. It registers a SCRATCH task through the real installer: a unique -TaskName, a stub
     supervisor that only appends a heartbeat line, -LauncherDir in scratch, -SkipFirewall.
     -StateRoot is scratch too. With -LogonType S4U (the default) it also passes -Elevated and
     -SkipSafeDirectory: ACLs change on the scratch state root only, and no git config changes.
     The live task, the live supervisor, %LOCALAPPDATA%\GalaxyBrain, the profile's
     state directories and the firewall rule are never touched.
  3. It waits for the task's first heartbeat (the task runs).
  4. It kills the stub's process and waits for a second heartbeat (the watchdog or the restart
     setting brings it back). -Quick skips this step, which can take up to 6 minutes.
  5. It reports the task's definition (logon type, triggers, restart settings).
  6. It uninstalls the scratch task with -SkipFirewall and shows the live state unchanged.

-LogonType S4U (the default here) registers the task to run whether or not the user is logged
on (session 0, no desktop, triggers at boot plus the watchdog), so the check works on a headless
box over ssh. -LogonType Interactive is the installer's default, for the machine a person sits
at: there the mux and agent sessions belong to the interactive desktop (docs/INSTALL.md), Task
Scheduler stops the task at logoff and its AtLogOn trigger starts it at the next logon, and this
check needs that user logged on at the desktop.

A LOGOFF IS NOT TESTED, deliberately. Logging off the user would end the live stack, and this
job must not touch it. Step 5 prints the logon type and the triggers. Proving a logoff by
experiment needs a human to log off and on (or a separate scratch user).

usage (from the repository root, ELEVATED; not elevated it prints NEEDS-ADMIN and exits 3):
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\check_windows_stack_task.ps1 [-Quick] [-LogonType S4U|Interactive]
Prints key=value lines and ends with verdict=PASS or verdict=FAIL <why>.
#>
[CmdletBinding()]
param(
    [switch] $Quick,
    # The task's logon type, passed to the installer. S4U needs no desktop logon (this check is run
    # elevated, possibly over ssh); Interactive needs the user logged on at the desktop.
    [ValidateSet('Interactive', 'S4U')] [string] $LogonType = 'S4U'
)

$ErrorActionPreference = 'Continue'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$windowsPrincipal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $windowsPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Output 'NEEDS-ADMIN'
    exit 3
}
$liveName = 'Galaxy Brain Native Stack'
$liveLauncher = Join-Path $env:LOCALAPPDATA 'GalaxyBrain\start-native-stack.vbs'
$firewallName = 'Galaxy Brain native stack (LAN)'
$installer = Join-Path (Split-Path -Parent $PSScriptRoot) 'galaxy-brain\install\install-windows-stack.ps1'
$id = [guid]::NewGuid().ToString('N').Substring(0, 8)
$taskName = "gb-scratch-stack-$id"
$scratch = Join-Path $env:TEMP "gb-stack-task-$id"
$beats = Join-Path $scratch 'beats.txt'
$fails = @()

function Say($k, $v) { Write-Output ("{0}={1}" -f $k, $v) }

function Live-State {
    $t = Get-ScheduledTask -TaskName $liveName -ErrorAction SilentlyContinue
    $state = 'absent'; $last = ''
    if ($t) {
        $state = [string]$t.State
        $info = Get-ScheduledTaskInfo -TaskName $liveName -ErrorAction SilentlyContinue
        if ($info) { $last = [string]$info.LastRunTime }
    }
    $hash = 'absent'
    if (Test-Path -LiteralPath $liveLauncher) { $hash = (Get-FileHash -LiteralPath $liveLauncher).Hash }
    $rules = @(Get-NetFirewallRule -DisplayName $firewallName -ErrorAction SilentlyContinue).Count
    # State can move between Ready and Running on its own (the live watchdog), so the comparison
    # is on what this job could change: the definition's existence, the launcher, the rule.
    return [pscustomobject]@{ exists = [bool]$t; state = $state; last = $last; launcher = $hash; rules = $rules }
}

function Beat-Count {
    if (Test-Path -LiteralPath $beats) { return @(Get-Content -LiteralPath $beats | Where-Object { $_ }).Count }
    return 0
}

function Wait-Beats($n, $seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if ((Beat-Count) -ge $n) { return $true }
        Start-Sleep -Seconds 5
    }
    return $false
}

Say 'check' 'windows-stack-task'
Say 'scratch_task' $taskName
Say 'logon_type' $LogonType
if ($taskName -eq $liveName) { Say 'verdict' 'FAIL scratch name equals the live name'; exit 1 }
if (-not (Test-Path -LiteralPath $installer)) { Say 'verdict' "FAIL no installer at $installer"; exit 1 }
$before = Live-State
Say 'live_before' ("exists={0} state={1} launcher={2} rules={3}" -f $before.exists, $before.state, $before.launcher.Substring(0, [Math]::Min(12, $before.launcher.Length)), $before.rules)

New-Item -ItemType Directory -Path $scratch | Out-Null
$stub = Join-Path $scratch 'stub-supervisor.ps1'
# The stub takes the supervisor's parameters (the installer passes them) and only beats.
Set-Content -LiteralPath $stub -Encoding ASCII -Value @(
    'param([int] $RunnerPort, [int] $MindseyePort, [string] $TrustedNetwork)',
    ('$beats = ''{0}''' -f $beats),
    # one instance only, as the real supervisor: the launcher returns at once, so the watchdog
    # starts another every 5 minutes, and only a killed stub may be replaced
    '$first = $false',
    ('$m = New-Object System.Threading.Mutex($true, ''Local\gb-scratch-stub-{0}'', [ref]$first)' -f $id),
    'if (-not $first) { exit 0 }',
    '$s = (Get-Process -Id $PID).SessionId',
    'Add-Content -LiteralPath $beats -Value ("beat {0} pid {1} session {2} ports {3},{4}" -f (Get-Date -Format o), $PID, $s, $RunnerPort, $MindseyePort)',
    'Start-Sleep -Seconds 900'
)

# S4U registration needs -Elevated; -SkipSafeDirectory keeps this run out of the user's git config
# (the ACL step of -Elevated only touches the scratch state root).
$logonArgs = @{ LogonType = $LogonType }
if ($LogonType -eq 'S4U') { $logonArgs.Elevated = $true; $logonArgs.SkipSafeDirectory = $true }

try {
    $out = & $installer -TaskName $taskName -Supervisor $stub -LauncherDir $scratch -SkipFirewall `
        -StateRoot $scratch @logonArgs 2>&1 | Out-String
    Say 'install_out' ((($out -split "`r?`n") | Where-Object { $_ }) -join ' | ')
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Say 'registered' ([bool]$task)
    if (-not $task) { $fails += 'not registered' } else {
        Say 'registered_logon_type' $task.Principal.LogonType
        Say 'run_level' $task.Principal.RunLevel
        Say 'triggers' ((@($task.Triggers | ForEach-Object { $_.CimClass.CimClassName -replace '^MSFT_Task', '' })) -join ',')
        Say 'restart' ("count={0} interval={1} multiple={2} time_limit={3}" -f $task.Settings.RestartCount, $task.Settings.RestartInterval, $task.Settings.MultipleInstances, $task.Settings.ExecutionTimeLimit)
        Say 'launcher_in_scratch' (Test-Path -LiteralPath (Join-Path $scratch 'start-native-stack.vbs'))

        $ran = Wait-Beats 1 90
        Say 'task_ran' $ran
        if (-not $ran) { $fails += 'no first heartbeat in 90s' }
        if ($ran) { Say 'beat1' (Get-Content -LiteralPath $beats | Select-Object -First 1) }

        if ($ran -and -not $Quick) {
            $pid1 = [int](((Get-Content -LiteralPath $beats | Select-Object -First 1) -split ' ')[3])
            Stop-Process -Id $pid1 -Force -ErrorAction SilentlyContinue
            Say 'killed_pid' $pid1
            $back = Wait-Beats 2 390
            Say 'came_back' $back
            if ($back) { Say 'beat2' (Get-Content -LiteralPath $beats | Select-Object -Index 1) }
            else { $fails += 'no heartbeat within 390s after the process was killed' }
        } elseif ($Quick) { Say 'came_back' 'SKIPPED -Quick' }
        Say 'logoff' 'NOT TESTED by design: needs the live user to log off (see the header)'
    }
} finally {
    # nested: an uninstall that throws ("Access denied") must not leave the scratch directory
    try {
        $u = & $installer -Uninstall -TaskName $taskName -LauncherDir $scratch -SkipFirewall 2>&1 | Out-String
        Say 'uninstall_out' ((($u -split "`r?`n") | Where-Object { $_ }) -join ' | ')
        if (Test-Path -LiteralPath $beats) {
            foreach ($line in Get-Content -LiteralPath $beats) {
                $p = [int](($line -split ' ')[3])
                $proc = Get-Process -Id $p -ErrorAction SilentlyContinue
                if ($proc -and $proc.ProcessName -like 'powershell*') { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
            }
        }
        $gone = -not (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)
        Say 'scratch_task_removed' $gone
        if (-not $gone) { $fails += 'scratch task still registered' }
    } finally {
        Remove-Item -Recurse -Force $scratch -ErrorAction SilentlyContinue
    }
}

$after = Live-State
Say 'live_after' ("exists={0} state={1} launcher={2} rules={3}" -f $after.exists, $after.state, $after.launcher.Substring(0, [Math]::Min(12, $after.launcher.Length)), $after.rules)
if ($after.exists -ne $before.exists -or $after.launcher -ne $before.launcher -or $after.rules -ne $before.rules) {
    $fails += 'THE LIVE STACK CHANGED'
}
if ($fails.Count) { Say 'verdict' ('FAIL ' + ($fails -join '; ')); exit 1 }
Say 'verdict' 'PASS'
exit 0
