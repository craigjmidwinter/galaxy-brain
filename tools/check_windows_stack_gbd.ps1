<#
Windows row 4, gbd as a service, END TO END: the native-stack scheduled task, with the REAL supervisor,
starts a REAL gbd, and gbd answers /api/health. All in scratch, so a live stack on the same machine is
never touched. Written for a gb command job on the real Windows machine (one at a time).

What the supervisor touched outside scratch before its scratch parameters existed (each is now a
parameter whose default is the real stack, unchanged):
  * the fixed mutex Local\GalaxyBrainNativeStack: beside a live stack a second supervisor exits at once;
  * $HOME\.fabric and \.cockpit: re-ACLed, trusted-networks appended, gbd.log/stemd.log overwritten;
  * ADOPTION of any running gbd/stemd by command line: a health check would pass against the LIVE gbd;
  * stemd's fixed Windows control port;
  * and, as a runner: the machine's own runner name, `--bind lan`, and the logon environment's bus.

The real Windows machine's run conditions (FANOUT-grades, "Row 4 job: ... final"), each checked here:
  1. the task is created DISABLED with NO trigger (installer -ScratchRun); the job starts it ONCE and
     deletes it in finally, verified gone. Task Scheduler may refuse to run a disabled task: the job
     tries that first, and only if refused enables it, starts it, and disables it again at once (no
     trigger exists, so nothing else can fire it in that window). It prints which path it took.
  2. gbd binds 127.0.0.1 on a free port, never 8787 (supervisor -Scratch), with scratch HOME,
     USERPROFILE, GB_STATE and bus; the scratch state holds NO admitted-peers, runners or
     conductor.json, asserted before the start and after the stop (the supervisor refuses too).
  3. gbd is stopped by its OWN pid tree: the scratch supervisor (found by its unique mutex name) and
     every descendant, by taskkill /T, then checked gone.
  4. the live gbd pid list is unchanged, AND port 8787's listener is a live gbd before (else the job
     refuses to start) and the same live gbd after.
Also: -SkipFirewall on install and on uninstall (the live firewall rule is never touched), -NoAdopt,
-NoStemd, a unique mutex and task name, a scratch launcher dir.

usage (from the repository root, ELEVATED; not elevated it prints NEEDS-ADMIN and exits 3):
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\check_windows_stack_gbd.ps1 [-LogonType S4U|Interactive]
Prints key=value lines and ends with verdict=PASS or verdict=FAIL <why>.
#>
[CmdletBinding()]
param(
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
$installer = Join-Path (Split-Path -Parent $PSScriptRoot) 'galaxy-brain\install\install-windows-stack.ps1'
$id = [guid]::NewGuid().ToString('N').Substring(0, 8)
$taskName = "gb-scratch-gbd-$id"
$scratch = Join-Path $env:TEMP "gb-stack-gbd-$id"
$mutex = "Local\GalaxyBrainScratch-$id"
$taskkill = Join-Path $env:SystemRoot 'System32\taskkill.exe'
$fails = @()

function Say($k, $v) { Write-Output ("{0}={1}" -f $k, $v) }

function Free-Port {
    for ($i = 0; $i -lt 50; $i++) {
        $p = Get-Random -Minimum 20000 -Maximum 29999
        if ($p -eq 8787) { continue }
        $l = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $p)
        try { $l.Start(); $l.Stop(); return $p } catch { continue }
    }
    return 0
}

function Gbd-Processes {
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*galaxy-brain\bin\gbd*' })
}

function Supervisor-Processes {
    @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like ('*' + $mutex + '*') })
}

function Owner-8787 {
    $c = @(Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue)
    (@($c | ForEach-Object { $_.OwningProcess } | Sort-Object -Unique)) -join ','
}

function Peer-Files {
    $st = Join-Path $scratch '.fabric'
    @(@('admitted-peers', 'runners', 'conductor.json') | Where-Object { Test-Path -LiteralPath (Join-Path $st $_) })
}

Say 'check' 'windows-stack-gbd'
Say 'scratch_task' $taskName
Say 'logon_type' $LogonType
if (-not (Test-Path -LiteralPath $installer)) { Say 'verdict' "FAIL no installer at $installer"; exit 1 }
$port = Free-Port
if (-not $port -or $port -eq 8787) { Say 'verdict' 'FAIL no free loopback port other than 8787'; exit 1 }
Say 'port' $port
$portArg = '"--port" "' + $port + '"'
$liveBefore = @(Gbd-Processes | ForEach-Object { $_.ProcessId } | Sort-Object)
Say 'live_gbd_before' ($liveBefore -join ',')
$owner8787Before = Owner-8787
Say 'port_8787_owner_before' $owner8787Before
$owner8787IsLive = [bool]($owner8787Before -and ($liveBefore -contains [int]($owner8787Before -split ',')[0]))
Say 'port_8787_owner_before_is_live_gbd' $owner8787IsLive
if (-not $owner8787IsLive) { Say 'verdict' 'FAIL port 8787 is not owned by a live gbd before the run, so the run cannot show it untouched'; exit 1 }
New-Item -ItemType Directory -Path $scratch -Force | Out-Null

# S4U registration needs -Elevated; -SkipSafeDirectory keeps this run out of the user's git config
# (the ACL step of -Elevated only touches the scratch state root).
$logonArgs = @{ LogonType = $LogonType }
if ($LogonType -eq 'S4U') { $logonArgs.Elevated = $true; $logonArgs.SkipSafeDirectory = $true }

try {
    $out = & $installer -TaskName $taskName -LauncherDir $scratch -SkipFirewall `
        -StateRoot $scratch -MutexName $mutex -NoAdopt -NoStemd -ScratchRun `
        -RunnerPort $port -TrustedNetwork '127.0.0.1/32' @logonArgs 2>&1 | Out-String
    Say 'install_out' ((($out -split "`r?`n") | Where-Object { $_ }) -join ' | ')
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Say 'registered' ([bool]$task)
    $triggers = if ($task) { @($task.Triggers | Where-Object { $_ }).Count } else { -1 }
    Say 'task_triggers' $triggers
    Say 'task_state' $(if ($task) { $task.State } else { 'none' })
    $pre = Peer-Files
    Say 'peer_files_before' ($pre -join ',')
    if (-not $task) { $fails += 'not registered' }
    elseif ($triggers -ne 0) { $fails += "the scratch task has $triggers trigger(s); it must have none" }
    elseif ([string]$task.State -ne 'Disabled') { $fails += "the scratch task was registered $($task.State), not Disabled" }
    elseif ($pre.Count) { $fails += ('scratch state already holds ' + ($pre -join ',')) }
    else {
        Say 'task_args' $task.Actions[0].Arguments
        # started ONCE: as created (disabled) if Task Scheduler allows it, else enable-start-disable
        $path = 'disabled'
        Start-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        $ok = $?
        Start-Sleep -Seconds 3
        if (-not $ok -and -not (Supervisor-Processes).Count) {
            $path = 'enable-start-disable'
            Enable-ScheduledTask -TaskName $taskName | Out-Null
            Start-ScheduledTask -TaskName $taskName
            Disable-ScheduledTask -TaskName $taskName | Out-Null
        }
        Say 'start_path' $path
        Say 'task_state_after_start' (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue).State
        $health = $null
        $deadline = (Get-Date).AddSeconds(120)
        while ((Get-Date) -lt $deadline -and -not $health) {
            try {
                $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri ("http://127.0.0.1:{0}/api/health" -f $port)
                if ($r.StatusCode -eq 200) { $health = $r.Content }
            } catch { Start-Sleep -Seconds 3 }
        }
        Say 'health_ok' ([bool]$health)
        if ($health) { Say 'health_body' ($health.Substring(0, [Math]::Min(200, $health.Length))) }
        else {
            $fails += 'gbd never answered /api/health on the scratch port within 120s'
            $log = Join-Path $scratch '.fabric\gbd.error.log'
            if (Test-Path -LiteralPath $log) { Say 'gbd_error_tail' ((Get-Content -LiteralPath $log -Tail 5) -join ' | ') }
        }
        $listen = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
            ForEach-Object { $_.LocalAddress } | Sort-Object -Unique)
        Say 'scratch_listen' ($listen -join ',')
        if (@($listen | Where-Object { $_ -ne '127.0.0.1' }).Count) { $fails += 'the scratch gbd listens beyond 127.0.0.1' }
        $ours = @(Gbd-Processes | Where-Object { $_.CommandLine -like ('*' + $portArg + '*') })
        Say 'scratch_gbd_pids' (($ours | ForEach-Object { $_.ProcessId }) -join ',')
        $sup = @(Supervisor-Processes)
        Say 'scratch_supervisor_pids' (($sup | ForEach-Object { $_.ProcessId }) -join ',')
        Say 'scratch_gbd_parent_is_supervisor' ([bool]($ours.Count -and $sup.Count -and
            (@($ours | Where-Object { ($sup | ForEach-Object { $_.ProcessId }) -contains $_.ParentProcessId }).Count -eq $ours.Count)))
        Say 'scratch_state_used' (Test-Path -LiteralPath (Join-Path $scratch '.fabric'))
        # why the task stopped, if it did: its last result and the supervisor's own output (every
        # stream, written by the -ScratchRun action), with the profile path and user name masked
        $info = Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction SilentlyContinue
        if ($info) {
            Say 'task_last_result' ('0x{0:X8}' -f [uint32]$info.LastTaskResult)
            Say 'task_last_run' $info.LastRunTime.ToString('s')
        }
        $sout = Join-Path $scratch 'supervisor.out'
        if (Test-Path -LiteralPath $sout) {
            $tail = (Get-Content -LiteralPath $sout -Tail 12 | Where-Object { $_ }) -join ' | '
            $tail = $tail.Replace($env:USERPROFILE, '%USERPROFILE%').Replace($env:USERNAME, '<user>')
            Say 'supervisor_out_tail' $tail
        } else { Say 'supervisor_out_tail' '(no supervisor.out: the action never ran its redirect)' }
    }
} finally {
    # its OWN pid tree: the scratch supervisor (unique mutex) and every descendant, gbd included
    foreach ($p in @(Supervisor-Processes)) { & $taskkill /F /T /PID $p.ProcessId 2>&1 | Out-Null }
    $u = & $installer -Uninstall -TaskName $taskName -LauncherDir $scratch -SkipFirewall 2>&1 | Out-String
    Say 'uninstall_out' ((($u -split "`r?`n") | Where-Object { $_ }) -join ' | ')
    Start-Sleep -Seconds 12   # past the supervisor's 10 s loop: a surviving one would have restarted gbd
    $sup = @(Supervisor-Processes)
    Say 'scratch_supervisor_left' $sup.Count
    if ($sup.Count) { $fails += 'the scratch supervisor is still running' }
    $left = @(Gbd-Processes | Where-Object { $_.CommandLine -like ('*' + $portArg + '*') })
    Say 'scratch_gbd_left' $left.Count
    if ($left.Count) { $fails += 'the scratch gbd outlived its pid tree' }
    $gone = -not (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)
    Say 'scratch_task_removed' $gone
    if (-not $gone) { $fails += 'scratch task still registered' }
    $post = Peer-Files
    Say 'peer_files_after' ($post -join ',')
    if ($post.Count) { $fails += ('the scratch gbd wrote ' + ($post -join ',')) }
    Remove-Item -Recurse -Force $scratch -ErrorAction SilentlyContinue
}

$liveAfter = @(Gbd-Processes | ForEach-Object { $_.ProcessId } | Sort-Object)
Say 'live_gbd_after' ($liveAfter -join ',')
if (($liveBefore -join ',') -ne ($liveAfter -join ',')) { $fails += 'THE LIVE gbd PROCESSES CHANGED' }
$owner8787After = Owner-8787
Say 'port_8787_owner_after' $owner8787After
if ($owner8787After -ne $owner8787Before) { $fails += 'PORT 8787 CHANGED OWNER' }
elseif ($liveAfter -notcontains [int]($owner8787After -split ',')[0]) { $fails += 'PORT 8787 IS NOT OWNED BY A LIVE gbd AFTER THE RUN' }
if ($fails.Count) { Say 'verdict' ('FAIL ' + ($fails -join '; ')); exit 1 }
Say 'verdict' 'PASS'
exit 0
