[CmdletBinding()]
param(
    # The tree this script lives in (its install\ directory's parent), so the supervisor and
    # the gbd it starts always come from ONE checkout. This was a hard-coded path to the
    # pre-monorepo clone; install-windows-stack.ps1 does not forward it, so a stack
    # re-registered from a monorepo clone ran the NEW supervisor against the OLD gbd — which
    # refuses `--bind lan` and crash-loops (found 2026-10-07 planning a machine's update).
    [string] $GalaxyRoot = (Split-Path -Parent $PSScriptRoot),
    # Brainstem's tree: STEM_BRAINSTEM_ROOT if set, else the brainstem\ directory beside this
    # galaxy-brain\ one in the monorepo. Brainstem main serves stemd on Windows (a TCP control
    # transport where there is no AF_UNIX), so the same checkout supplies both. A fleet that
    # runs a different tree names it in STEM_BRAINSTEM_ROOT; one fleet's value is in
    # brainstem/examples/our-fleet/.
    [string] $BrainstemRoot = $(if ($env:STEM_BRAINSTEM_ROOT) { $env:STEM_BRAINSTEM_ROOT }
        else { Join-Path (Split-Path -Parent $GalaxyRoot) 'brainstem' }),
    # The name this runner announces: GB_RUNNER_NAME if set, else this machine's name.
    [string] $RunnerName = $(if ($env:GB_RUNNER_NAME) { $env:GB_RUNNER_NAME }
        else { $env:COMPUTERNAME.ToLower() }),
    [int] $RunnerPort = 8787,
    [int] $MindseyePort = 7431,
    [string] $TrustedNetwork = '192.168.0.0/16',
    # SCRATCH RUNS (Windows row 4's job). The defaults are the real stack, unchanged. A scratch
    # run must not touch a live one, and as written it touched it four ways: the fixed mutex
    # (a second supervisor exits at once), $HOME\.fabric and \.cockpit (re-ACLed, its
    # trusted-networks appended, its gbd.log/stemd.log overwritten), adoption of any running
    # gbd/stemd by command line (a health check would pass against the LIVE gbd), and stemd's
    # fixed Windows control port.
    [string] $StateRoot = $HOME,
    [string] $MutexName = 'Local\GalaxyBrainNativeStack',
    [switch] $NoAdopt,
    [switch] $NoStemd,
    # Row 4's scratch gbd, which must neither collide with nor pose as the live runner (the real
    # Windows machine's run conditions): refuses unless StateRoot is not the profile and the port
    # is not 8787, and unless the scratch state holds no admitted-peers, runners or conductor.json;
    # sets HOME, USERPROFILE, the state and the bus to scratch (a scheduled task gets the LOGON
    # environment, not its caller's), clears GB_CONDUCTOR/FABRIC_CONDUCTOR, names the runner
    # scratch-<port> and binds gbd to 127.0.0.1 instead of lan.
    [switch] $Scratch
)

$ErrorActionPreference = 'Stop'
$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, $MutexName, [ref]$createdNew)
if (-not $createdNew) { exit 0 }

$psmux = Get-Command tmux.exe -ErrorAction SilentlyContinue
if (-not $psmux) { $psmux = Get-Command psmux.exe -ErrorAction SilentlyContinue }
if (-not $psmux) {
    $packageRoot = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    $package = Get-ChildItem -Path $packageRoot -Filter 'marlocarlo.psmux_*' -Directory `
        -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
    if ($package) {
        $candidate = Join-Path $package.FullName 'tmux.exe'
        if (-not (Test-Path -LiteralPath $candidate)) {
            $candidate = Join-Path $package.FullName 'psmux.exe'
        }
        if (Test-Path -LiteralPath $candidate) { $psmux = Get-Item -LiteralPath $candidate }
    }
}
if (-not $psmux) {
    throw 'psmux is required. Install it with: winget install --id marlocarlo.psmux --exact'
}
$env:GB_SESSION_BACKEND = 'tmux'
$env:GB_TMUX = if ($psmux.PSObject.Properties['Source']) {
    $psmux.Source
} else {
    $psmux.FullName
}
# Brainstem's stemd must survey the SAME terminal the sessions live in. On Windows
# it falls back to the GUI-multiplexer backend whenever that binary exists and
# COCKPIT_TMUX is unset (brainstem bin/_stem.py terminal_backend), and that
# backend only sees gb-<session>-<12 hex> workspaces. (Named without its product
# name on purpose: test_supervisor_does_not_create_a_competing_local_conductor
# forbids that word anywhere in this file.) Measured on a Windows host 2026-09-28
# (galaxy-brain job 20260928-033010-390810): the conductor and eye in psmux, and
# the live stemd reporting 0 agents after 52,972 surveys - blind. Naming psmux
# here keeps stemd on tmux, where the sessions are.
$env:COCKPIT_TMUX = $env:GB_TMUX
$env:GB_RUNNER_NAME = $RunnerName
$env:PYTHONUTF8 = '1'
$state = Join-Path $StateRoot '.fabric'
$cockpit = Join-Path $StateRoot '.cockpit'
New-Item -ItemType Directory -Force -Path $state,$cockpit | Out-Null
# The children read their state from these, not from HOME: with the default StateRoot they are
# the same ~/.fabric and ~/.cockpit gbd and stemd used before; with a scratch one, only scratch.
$env:GB_STATE = $state
$env:CC_COCKPIT_STATE = $cockpit
$bind = 'lan'
if ($Scratch) {
    if ($StateRoot -eq $HOME -or $RunnerPort -eq 8787) {
        throw 'scratch: refusing: -Scratch needs a StateRoot other than the profile and a port other than 8787'
    }
    foreach ($f in @('admitted-peers', 'runners', 'conductor.json')) {
        if (Test-Path -LiteralPath (Join-Path $state $f)) { throw "scratch: refusing: $f exists in $state" }
    }
    $env:HOME = $StateRoot; $env:USERPROFILE = $StateRoot
    $env:GB_STATE = $state; $env:FABRIC_STATE = $state   # both spellings: GB_STATE wins, the legacy one for older readers
    $env:GB_BUS = Join-Path $state 'bus.jsonl'; $env:FABRIC_BUS = $env:GB_BUS
    Remove-Item Env:GB_CONDUCTOR, Env:FABRIC_CONDUCTOR -ErrorAction SilentlyContinue
    $RunnerName = 'scratch-' + $RunnerPort
    $env:GB_RUNNER_NAME = $RunnerName
    $bind = '127.0.0.1'
}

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

Protect-StateDirectory -Path $state
Protect-StateDirectory -Path $cockpit

$python = (Get-Command python.exe -ErrorAction Stop).Source
function Start-HiddenPython {
    param([string] $Script, [string[]] $Arguments, [string] $LogName)
    $stdout = Join-Path $state ($LogName + '.log')
    $stderr = Join-Path $state ($LogName + '.error.log')
    $all = @('-X','utf8',$Script) + $Arguments
    $argumentLine = (($all | ForEach-Object {
        '"' + ([string]$_).Replace('"', '\"') + '"'
    }) -join ' ')
    return Start-Process -FilePath $python -ArgumentList $argumentLine -WindowStyle Hidden `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
}

# gbd binds `lan`: loopback plus every address inside trusted-networks, re-bound as the
# interfaces change. This used to pass the one LAN address present when the TASK
# started, so a dock or Wi-Fi change left gbd serving an address the machine no longer had
# until the next logon (2026-10-07).
$trusted = Join-Path $state 'trusted-networks'
if (-not (Test-Path -LiteralPath $trusted) -or
    -not (Select-String -LiteralPath $trusted -SimpleMatch $TrustedNetwork -Quiet)) {
    Add-Content -LiteralPath $trusted -Value $TrustedNetwork -Encoding ASCII
}

try {
    # psmux servers are session-owned and persistent; there is no separate mux
    # daemon to supervise. Adopt only the two long-lived application daemons.
    $managed = if ($NoAdopt) { @() } else {
        Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
            Where-Object { $_.CommandLine -match 'galaxy-brain\\bin\\gbd|brainstem-main\\bin\\stemd' }
    }
    $gbdRow = $managed | Where-Object CommandLine -match 'galaxy-brain\\bin\\gbd' |
        Select-Object -First 1
    $stemdRow = $managed | Where-Object CommandLine -match 'brainstem-main\\bin\\stemd' |
        Select-Object -First 1
    $gbd = if ($gbdRow) { Get-Process -Id $gbdRow.ProcessId } else { $null }
    $stemd = if ($stemdRow) { Get-Process -Id $stemdRow.ProcessId } else { $null }
    while ($true) {
        if (-not $gbd -or $gbd.HasExited) {
            $gbd = Start-HiddenPython -Script (Join-Path $GalaxyRoot 'bin\gbd') `
                -Arguments @('--bind',$bind,'--port',[string]$RunnerPort,
                             '--name',$RunnerName,'--foreground') -LogName 'gbd'
        }
        if (-not $NoStemd -and (-not $stemd -or $stemd.HasExited)) {
            $stemd = Start-HiddenPython -Script (Join-Path $BrainstemRoot 'bin\stemd') `
                -Arguments @('--port',[string]$MindseyePort) -LogName 'stemd'
        }
        Start-Sleep -Seconds 10
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
