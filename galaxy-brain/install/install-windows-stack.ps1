[CmdletBinding()]
param(
    [string] $TaskName = 'Galaxy Brain Native Stack',
    [string] $TrustedNetwork = '192.168.0.0/16',
    # Passed to the supervisor only when given. Its default is a LOOPBACK gbd (and then
    # -TrustedNetwork reaches only the firewall rule); 'lan' must be asked for by name.
    [ValidateSet('127.0.0.1', 'lan')]
    [string] $Bind = '',
    [int] $RunnerPort = 8787,
    [int] $MindseyePort = 7431,
    # What the supervisor runs, baked into the launcher as absolute values at install time so it
    # never depends on where its own file is (a moved checkout used to crash-loop). Defaults: the
    # galaxy-brain tree this script sits in; STEM_BRAINSTEM_ROOT, else the brainstem\ directory
    # beside it; GB_RUNNER_NAME, else the machine name (the supervisor's own defaults, read here).
    # A default here cannot use the script's own directory: Windows PowerShell 5.1 leaves it empty
    # in param() under `powershell -File` with [CmdletBinding()]. '' is resolved in the body.
    [string] $GalaxyRoot = '',
    [string] $BrainstemRoot = '',
    [string] $RunnerName = $(if ($env:GB_RUNNER_NAME) { $env:GB_RUNNER_NAME }
        else { $env:COMPUTERNAME.ToLower() }),
    # The next three exist so a scratch run cannot touch a live stack (Windows row 4, and
    # tools/check_windows_stack_task.ps1). The defaults are the real install: this tree's
    # supervisor, the launcher under %LOCALAPPDATA%\GalaxyBrain, and the firewall rule.
    [string] $Supervisor = '',
    [string] $LauncherDir = (Join-Path $env:LOCALAPPDATA 'GalaxyBrain'),
    # Neither adds nor removes the firewall rule, on install or -Uninstall. The rule is found
    # by its display name alone, so without this a scratch -Uninstall would remove the live one.
    [switch] $SkipFirewall,
    # Leaves the user's git config alone even with -Elevated. For the scratch checks in tools/,
    # which need -Elevated to register an S4U task.
    [switch] $SkipSafeDirectory,
    # StateRoot is always baked in (omitted: the profile, the supervisor's own default). The other
    # three are passed through to the supervisor for a scratch run (see its parameters).
    [string] $StateRoot = '',
    [string] $MutexName = '',
    [switch] $NoAdopt,
    [switch] $NoStemd,
    # A scratch run (Windows row 4's job): register the task DISABLED and with NO trigger, so it
    # can never fire by itself (no logon, no watchdog), without StartWhenAvailable or
    # restart-on-failure and with a 30-minute run limit, and pass -Scratch to the supervisor
    # (127.0.0.1, scratch profile/state/bus, no peers/runners/conductor, never port 8787). The
    # caller starts it once; a leftover task is inert. Omitted, the real install is unchanged.
    [switch] $ScratchRun,
    # THE ONE ELEVATED STEP. Needs an administrator PowerShell (of the same user: the task and the
    # git setting are written for whoever runs this). Every step prints DONE <step> or
    # SKIP <step> (<why>). Without it, only what needs no elevation is done and the rest prints
    # NEEDS-ELEVATION <step>.
    [switch] $Elevated,
    # How the task's principal logs on. Interactive (the default, the home machine): the task runs
    # only while the user is logged on, so the mux and agent sessions are on their desktop.
    # S4U (a headless or server box administered over ssh): it runs whether or not the user is
    # logged on, with no stored password, in session 0 (no desktop) and with no network
    # credentials. Registering it needs -Elevated.
    [ValidateSet('Interactive', 'S4U')]
    [string] $LogonType = 'Interactive',
    [switch] $Uninstall
)

$ErrorActionPreference = 'Stop'
# The path defaults, in dependency order, before anything uses them.
if (-not $GalaxyRoot) { $GalaxyRoot = Split-Path -Parent $PSScriptRoot }
if (-not $BrainstemRoot) {
    $BrainstemRoot = $(if ($env:STEM_BRAINSTEM_ROOT) { $env:STEM_BRAINSTEM_ROOT }
        else { Join-Path (Split-Path -Parent $GalaxyRoot) 'brainstem' })
}
if (-not $Supervisor) { $Supervisor = Join-Path $PSScriptRoot 'windows-stack-supervisor.ps1' }
# $Supervisor and $LauncherDir are the parameters above (PowerShell names ignore case).
$launcher = Join-Path $launcherDir 'start-native-stack.vbs'
# What earlier releases wrote; nothing runs it now, so it is removed.
$oldLauncher = Join-Path $launcherDir 'start-native-stack.cmd'
$firewallName = 'Galaxy Brain native stack (LAN)'

# This invocation, as typed, for the messages that ask for another one.
function Get-RerunCommand($Bound) {
    $again = 'powershell -ExecutionPolicy Bypass -File "{0}"' -f $PSCommandPath
    foreach ($entry in $Bound.GetEnumerator()) {
        if ($entry.Value -is [System.Management.Automation.SwitchParameter]) {
            if ($entry.Value.IsPresent) { $again += ' -' + $entry.Key }
        } else {
            $again += ' -{0} "{1}"' -f $entry.Key, $entry.Value
        }
    }
    return $again
}

# Checked before anything is touched.
if ($LogonType -eq 'S4U' -and -not $Elevated -and -not $Uninstall) {
    Write-Host "-LogonType S4U needs -Elevated. Nothing was changed. Open PowerShell with 'Run as administrator' and run:"
    Write-Host "  $(Get-RerunCommand $PSBoundParameters) -Elevated"
    exit 1
}
if ($Elevated) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $windowsPrincipal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $windowsPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        $again = Get-RerunCommand $PSBoundParameters
        Write-Host "-Elevated needs an administrator. Nothing was changed. Open PowerShell with 'Run as administrator' and run:"
        Write-Host "  $again"
        exit 1
    }
}

# The same function as in windows-stack-supervisor.ps1 (a test holds the two identical).
function Protect-StateDirectory {
    param([Parameter(Mandatory=$true)][string] $Path)
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($me, 'S-1-5-18', 'S-1-5-32-544')
    & icacls.exe $Path '/inheritance:r' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "could not remove ACL inheritance: $Path" }
    $acl = Get-Acl -LiteralPath $Path
    foreach ($rule in $acl.Access) {
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]).Value
        if ($trusted -notcontains $sid) {
            & icacls.exe $Path '/remove' ("*" + $sid) | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "could not remove untrusted ACL: $Path" }
        }
    }
    & icacls.exe $Path '/grant:r' ("*" + $me + ':(OI)(CI)(F)') `
        '*S-1-5-18:(OI)(CI)(F)' '*S-1-5-32-544:(OI)(CI)(F)' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "could not protect Windows state ACL: $Path" }
}

# The task's action (wscript) starts the supervisor and returns at once, so stopping the task no
# longer stops the supervisor. Stop the one the launcher on disk started, and only that one: a
# powershell whose command line ends with that launcher's argument line (quoting aside). gbd and
# stemd are left running; the next supervisor adopts them.
function Stop-LaunchedSupervisor {
    $none = 'SKIP stop-old-supervisor (none running)'
    if (-not (Test-Path -LiteralPath $launcher)) { Write-Host $none; return }
    $text = [string](Get-Content -LiteralPath $launcher -Raw)
    if ($text -notmatch 'conhost\.exe --headless powershell\.exe (.*)", 0, False') {
        Write-Host "FAILED stop-old-supervisor (no command found in $launcher; nothing stopped)"
        $script:failed = $true
        return
    }
    $wanted = ($Matches[1].Replace('""', '"') -replace '"', '' -replace '\s+', ' ').Trim().ToLowerInvariant()
    # An empty or cut-off argument text would be the tail of every command line: kill nothing
    # unless it names a script and the runner port, as every launcher written here does.
    if ($wanted -notmatch '\.ps1.* -runnerport \d') {
        Write-Host "FAILED stop-old-supervisor (unrecognised argument text in $launcher; nothing stopped)"
        $script:failed = $true
        return
    }
    $found = 0
    $rows = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue)
    foreach ($row in $rows) {
        $line = ([string]$row.CommandLine -replace '"', '' -replace '\s+', ' ').Trim().ToLowerInvariant()
        if ($row.ProcessId -ne $PID -and $line.EndsWith($wanted)) {
            $found++
            try {
                Stop-Process -Id $row.ProcessId -Force -ErrorAction Stop
                Write-Host "DONE stop-old-supervisor (pid $($row.ProcessId))"
            } catch {
                Write-Host "FAILED stop-old-supervisor (pid $($row.ProcessId): $($_.Exception.Message))"
                $script:failed = $true
            }
        }
    }
    if (-not $found) { Write-Host $none }
}

function Remove-LauncherFile([string] $Step, [string] $Path) {
    if (-not (Test-Path -LiteralPath $Path)) { Write-Host "SKIP $Step (not there)"; return }
    try {
        Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
        Write-Host "DONE $Step"
    } catch {
        Write-Host "FAILED $Step ($($_.Exception.Message))"
        $script:failed = $true
    }
}

$failed = $false
if ($Uninstall) {
    # One line per item. "Not found" is SKIP; any other error is FAILED, never DONE.
    try {
        Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop | Out-Null
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
        Write-Host 'DONE remove-task'
    } catch {
        if ($_.CategoryInfo.Category -eq 'ObjectNotFound') {
            Write-Host 'SKIP remove-task (not registered)'
        } else {
            Write-Host "FAILED remove-task ($($_.Exception.Message))"
            $failed = $true
        }
    }
    Stop-LaunchedSupervisor
    Remove-LauncherFile 'remove-launcher' $launcher
    Remove-LauncherFile 'remove-old-launcher' $oldLauncher
    if ($SkipFirewall) {
        Write-Host 'SKIP remove-firewall (-SkipFirewall)'
    } else {
        try {
            Get-NetFirewallRule -DisplayName $firewallName -ErrorAction Stop |
                Remove-NetFirewallRule -ErrorAction Stop
            Write-Host 'DONE remove-firewall'
        } catch {
            if ($_.CategoryInfo.Category -eq 'ObjectNotFound') {
                Write-Host 'SKIP remove-firewall (no rule)'
            } else {
                Write-Host "FAILED remove-firewall (needs an administrator? $($_.Exception.Message))"
                $failed = $true
            }
        }
    }
    if ($failed) {
        Write-Host "uninstall of '$TaskName' is incomplete: see the FAILED lines; sessions and state were left intact"
        exit 1
    }
    Write-Host "removed scheduled task '$TaskName'; sessions and state were left intact"
    exit 0
}

# A scratch run names its own directory: never the profile by default.
if ($ScratchRun -and -not $StateRoot) { throw '-ScratchRun needs -StateRoot (the scratch directory)' }
if (-not $StateRoot) { $StateRoot = $HOME }
function Resolve-Absolute([string] $Path) {
    $full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
    # a trailing backslash would escape the closing quote on the command line
    if ($full.Length -gt 3) { $full = $full.TrimEnd('\') }
    return $full
}
$GalaxyRoot = Resolve-Absolute $GalaxyRoot
$BrainstemRoot = Resolve-Absolute $BrainstemRoot
$StateRoot = Resolve-Absolute $StateRoot
$supervisor = Resolve-Absolute $supervisor
$launcherDir = Resolve-Absolute $launcherDir
$launcher = Join-Path $launcherDir 'start-native-stack.vbs'
$oldLauncher = Join-Path $launcherDir 'start-native-stack.cmd'

$who = "{0}\{1}" -f $env:COMPUTERNAME, $env:USERNAME
$actionArguments = ('-NoProfile -ExecutionPolicy Bypass -File "{0}" ' +
                    '-RunnerPort {1} -MindseyePort {2} -TrustedNetwork "{3}"') -f `
                    $supervisor,$RunnerPort,$MindseyePort,$TrustedNetwork
$actionArguments += (' -GalaxyRoot "{0}" -BrainstemRoot "{1}" -RunnerName "{2}" -StateRoot "{3}"' -f `
                     $GalaxyRoot,$BrainstemRoot,$RunnerName,$StateRoot)
if ($Bind) { $actionArguments += (' -Bind "{0}"' -f $Bind) }
if ($MutexName) { $actionArguments += (' -MutexName "{0}"' -f $MutexName) }
if ($NoAdopt) { $actionArguments += ' -NoAdopt' }
if ($NoStemd) { $actionArguments += ' -NoStemd' }
# A link has been configured (gb link add): the supervisor also keeps the link watcher running.
$state = Join-Path $StateRoot '.fabric'
$linkWatch = @(Get-ChildItem -LiteralPath (Join-Path $state 'links') -Filter '*.json' `
    -ErrorAction SilentlyContinue).Count -gt 0
if ($linkWatch) { $actionArguments += ' -LinkWatch' }
if ($ScratchRun) {
    # A scratch run must say why it stopped: the launcher runs the supervisor through -Command with
    # EVERY stream redirected to <StateRoot>\supervisor.out (a parameter-binding error and a throw
    # included), every value single-quoted so the outer double quotes stay intact. The real
    # install keeps its -File line above. (The real Windows run at gb 6a74f9c3: the task ran, no
    # supervisor or gbd appeared, and nothing recorded why.)
    function Quote-Single([string] $v) { "'" + $v.Replace("'", "''") + "'" }
    $inner = ('& {0} -RunnerPort {1} -MindseyePort {2} -TrustedNetwork {3} -StateRoot {4}' -f `
        (Quote-Single $supervisor), $RunnerPort, $MindseyePort, (Quote-Single $TrustedNetwork),
        (Quote-Single $StateRoot))
    $inner += ' -GalaxyRoot {0} -BrainstemRoot {1} -RunnerName {2}' -f `
        (Quote-Single $GalaxyRoot), (Quote-Single $BrainstemRoot), (Quote-Single $RunnerName)
    if ($MutexName) { $inner += ' -MutexName ' + (Quote-Single $MutexName) }
    if ($NoAdopt) { $inner += ' -NoAdopt' }
    if ($NoStemd) { $inner += ' -NoStemd' }
    if ($linkWatch) { $inner += ' -LinkWatch' }
    $inner += ' -Scratch *> ' + (Quote-Single (Join-Path $StateRoot 'supervisor.out'))
    $actionArguments = '-NoProfile -ExecutionPolicy Bypass -Command "' + $inner + '"'
}

# THE LAUNCHER. -WindowStyle Hidden alone still flashes a console on every watchdog start, so the
# task runs wscript (no console), which starts powershell under a headless console host, hidden.
# One VBScript statement; a double quote inside its string is written twice.
$command = 'conhost.exe --headless powershell.exe ' + $actionArguments
$statement = 'CreateObject("WScript.Shell").Run "' + $command.Replace('"', '""') + '", 0, False'
if ($statement -match '[^\x20-\x7E]') {
    throw "the launcher must be ASCII: a path or name holds another character: $statement"
}
New-Item -ItemType Directory -Force -Path $launcherDir | Out-Null
# ORDER: nothing of a previous install is touched until the new task is registered. The new
# launcher is written beside the old one, the task is replaced in place (-Force), and only then is
# the old supervisor stopped (found through the OLD .vbs) and the new .vbs moved over it. A failed
# registration leaves the old task, launcher and supervisor as they were.
# Without -Elevated a standard user may be denied the ScheduledTasks cmdlets (they go through
# CIM): that is reported as NEEDS-ELEVATION and the other steps still run. The .new file never
# outlives this block.
$newLauncher = $launcher + '.new'
$registered = $false
try {
    [IO.File]::WriteAllText($newLauncher, $statement + "`r`n", [Text.Encoding]::ASCII)
    try {
        $action = New-ScheduledTaskAction -Execute 'wscript.exe' `
            -Argument ('//B //Nologo "{0}"' -f $launcher) `
            -WorkingDirectory $launcherDir
        # Interactive starts at the user's logon. S4U needs no logon, so it starts at boot instead (an
        # AtLogOn trigger would add nothing there). Both keep the five-minute watchdog.
        if ($LogonType -eq 'S4U') {
            $startTrigger = New-ScheduledTaskTrigger -AtStartup
        } else {
            $startTrigger = New-ScheduledTaskTrigger -AtLogOn -User $who
        }
        $watchdog = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
            -RepetitionInterval (New-TimeSpan -Minutes 5) `
            -RepetitionDuration (New-TimeSpan -Days 3650)
        $principal = New-ScheduledTaskPrincipal -UserId $who -LogonType $LogonType -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
            -MultipleInstances IgnoreNew -StartWhenAvailable

        if ($ScratchRun) {
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
                -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
                -MultipleInstances IgnoreNew -Disable
        }

        if ($ScratchRun) {
            Register-ScheduledTask -TaskName $TaskName -Action $action -Force -ErrorAction Stop `
                -Principal $principal -Settings $settings | Out-Null
            Write-Host "registered '$TaskName' DISABLED with no trigger (-ScratchRun)"
        } else {
            Register-ScheduledTask -TaskName $TaskName -Action $action -Force -ErrorAction Stop `
                -Trigger @($startTrigger,$watchdog) -Principal $principal -Settings $settings | Out-Null
        }
        $registered = $true
    } catch {
        $denied = $_.CategoryInfo.Category -eq 'PermissionDenied' -or
            $_.Exception.GetType().FullName -match 'Cim|UnauthorizedAccess' -or
            $_.FullyQualifiedErrorId -match 'Cim|0x80070005|0x80041003'
        if ($Elevated -or -not $denied) {
            Write-Host 'FAILED register-task (the previous task, launcher and supervisor were left as they were)'
            throw
        }
        $reason = ([string]$_.Exception.Message -split "`r?`n")[0].Trim()
        Write-Host "NEEDS-ELEVATION register-task ($reason)"
    }

    if ($registered) {
        Write-Host "DONE register-task ($LogonType)"

        # A supervisor from the previous install holds the instance mutex: stop it before the start below.
        # Stop-ScheduledTask ends a task instance that is still running (the older .cmd launcher's).
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Stop-LaunchedSupervisor
        Move-Item -LiteralPath $newLauncher -Destination $launcher -Force
        Write-Host 'DONE write-launcher'
        Remove-LauncherFile 'remove-old-launcher' $oldLauncher
    }
} finally {
    if (Test-Path -LiteralPath $newLauncher) {
        Remove-Item -LiteralPath $newLauncher -Force -ErrorAction SilentlyContinue
    }
}

# Keep one stack-specific rule rather than depending on Windows' broad interactive
# "Allow Python" prompt, and never rewrite that unrelated user/application rule.
# A loopback stack (the default) listens to nothing from outside and needs no rule.
$admin = [bool]$Elevated    # -Elevated without an administrator stopped at the top
if ($SkipFirewall) {
    Write-Host 'SKIP firewall (-SkipFirewall)'
} elseif ($Bind -ne 'lan') {
    Write-Host 'SKIP firewall (loopback bind needs no rule; -Bind lan adds one)'
} elseif ($admin) {
    $python = (Get-Command python.exe -ErrorAction Stop).Source
    Get-NetFirewallRule -DisplayName $firewallName -ErrorAction SilentlyContinue |
        Remove-NetFirewallRule -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName $firewallName -Direction Inbound -Action Allow `
        -Protocol TCP -LocalPort @($RunnerPort,$MindseyePort) -RemoteAddress $TrustedNetwork `
        -Program $python -Profile Any | Out-Null
    Write-Host ("firewall: TCP {0},{1} from {2} for {3}" -f `
        $RunnerPort,$MindseyePort,$TrustedNetwork,$python)
    Write-Host 'DONE firewall'
} else {
    Write-Host 'NEEDS-ELEVATION firewall'
    Write-Warning ("firewall rule not changed: rerun this installer with -Elevated to allow " +
        "TCP $RunnerPort,$MindseyePort from $TrustedNetwork")
}

# Part of the elevated step. Without it nothing is lost at run time: the supervisor creates and
# restricts both directories on every start.
if ($Elevated) {
    foreach ($dir in @($state, (Join-Path $StateRoot '.cockpit'))) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        Protect-StateDirectory -Path $dir
    }
    Write-Host 'DONE icacls'
} else {
    Write-Host 'NEEDS-ELEVATION icacls'
}

# git refuses a checkout owned by another account ("dubious ownership"), which is what an
# elevated or service-side git sees. git compares forward-slash paths.
$checkout = $GalaxyRoot
while ($checkout -and -not (Test-Path -LiteralPath (Join-Path $checkout '.git'))) {
    $checkout = Split-Path -Parent $checkout
}
$git = Get-Command git.exe -ErrorAction SilentlyContinue
if ($ScratchRun) {
    Write-Host 'SKIP safe-directory (-ScratchRun leaves the user git config alone)'
} elseif ($SkipSafeDirectory) {
    Write-Host 'SKIP safe-directory (-SkipSafeDirectory)'
} elseif (-not $Elevated) {
    Write-Host 'NEEDS-ELEVATION safe-directory'
} elseif (-not $git) {
    Write-Host 'SKIP safe-directory (git not found)'
} elseif (-not $checkout) {
    Write-Host "SKIP safe-directory (no git checkout at or above $GalaxyRoot)"
} else {
    $safe = $checkout.Replace('\', '/')
    $listed = @(& $git.Source config --global --get-all safe.directory)
    if ($listed -ccontains $safe) {
        Write-Host "SKIP safe-directory (already listed: $safe)"
    } else {
        & $git.Source config --global --add safe.directory $safe
        if ($LASTEXITCODE -ne 0) { throw "could not add git safe.directory: $safe" }
        Write-Host 'DONE safe-directory'
    }
}

if (-not $registered) {
    Write-Host "'$TaskName' was not registered and nothing was started (see NEEDS-ELEVATION register-task)"
    exit 0
}
if ($ScratchRun) {
    Write-Host "registered '$TaskName' for $who, NOT started (-ScratchRun: the caller starts it once)"
} else {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "registered and started '$TaskName' for $who"
}
Write-Host "launcher: $launcher"
