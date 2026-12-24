[CmdletBinding()]
param(
    # The tree this script lives in (its install\ directory's parent), so the supervisor and
    # the gbd it starts always come from ONE checkout. This was a hard-coded path to the
    # pre-monorepo clone; install-windows-stack.ps1 does not forward it, so a stack
    # re-registered from a monorepo clone ran the NEW supervisor against the OLD gbd — which
    # refuses `--bind lan` and crash-loops (found 2026-10-07 planning a machine's update).
    # Empty is resolved in the body: Windows PowerShell 5.1 has no script directory in param()
    # under `powershell -File` with [CmdletBinding()].
    [string] $GalaxyRoot = '',
    # Brainstem's tree: STEM_BRAINSTEM_ROOT if set, else the brainstem\ directory beside this
    # galaxy-brain\ one in the monorepo. Brainstem main serves stemd on Windows (a TCP control
    # transport where there is no AF_UNIX), so the same checkout supplies both. A fleet that
    # runs a different tree names it in STEM_BRAINSTEM_ROOT; one fleet's value is in
    # brainstem/examples/our-fleet/.
    [string] $BrainstemRoot = '',
    # The name this runner announces: GB_RUNNER_NAME if set, else this machine's name.
    [string] $RunnerName = $(if ($env:GB_RUNNER_NAME) { $env:GB_RUNNER_NAME }
        else { $env:COMPUTERNAME.ToLower() }),
    [int] $RunnerPort = 8787,
    [int] $MindseyePort = 7431,
    # Used only with -Bind lan: the network appended to trusted-networks. With the default
    # loopback bind it is IGNORED, and trusted-networks is held to 127.0.0.1/32 (below).
    [string] $TrustedNetwork = '192.168.0.0/16',
    # gbd's bind, and stemd's. LOOPBACK BY DEFAULT: peers reach a runner through an ssh tunnel, and
    # `lan` serves gbd on every local address inside trusted-networks. A LAN bind must be asked for
    # by name, so a task line that leaves this out can never reopen the LAN. stemd decides its own
    # bind from a credential (a lan-token in its state means 0.0.0.0, token required off loopback),
    # so on loopback it is started with --loopback-only, which can only narrow that and leaves the
    # token alone; with `lan` it is started without it and follows its token as before.
    [ValidateSet('127.0.0.1', 'lan')]
    [string] $Bind = '127.0.0.1',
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
    [switch] $Scratch,
    # An ssh tunnel this supervisor keeps alive, OFF unless -TunnelArgsFile is given. The file's
    # first line that is not blank or a # comment is the ssh argument line, passed to ssh as is,
    # so WHOEVER CAN WRITE IT RUNS CODE AS THIS USER (ProxyCommand, LocalCommand). It is
    # therefore accepted at ONE path only, <state>\gb-tunnel.args (by default
    # %USERPROFILE%\.fabric\gb-tunnel.args), inside the state directory this script restricts to
    # the user, SYSTEM and Administrators; any other path, or a link, is refused.
    # -TunnelMatch is the tunnel's REMOTE forward spec exactly as it follows -R on that line
    # ([bind:]port:host:hostport). A running ssh is adopted only if its command line carries
    # that same `-R <spec>` as a whole argument, never on a looser substring.
    [string] $TunnelArgsFile = '',
    [string] $TunnelMatch = '',
    [string] $SshExe = $(Join-Path $env:ProgramFiles 'OpenSSH\ssh.exe'),
    # Also keep `gb link watch --interval 60` running (the installer passes this once a link is
    # configured). Only when `gb link list` exits 0, so a tree without gb link is left alone.
    # Excludes -TunnelArgsFile: the two are two ways to run the same tunnels.
    [switch] $LinkWatch
)

$ErrorActionPreference = 'Stop'
if (-not $GalaxyRoot) { $GalaxyRoot = Split-Path -Parent $PSScriptRoot }
if (-not $BrainstemRoot) {
    $BrainstemRoot = $(if ($env:STEM_BRAINSTEM_ROOT) { $env:STEM_BRAINSTEM_ROOT }
        else { Join-Path (Split-Path -Parent $GalaxyRoot) 'brainstem' })
}
if ($LinkWatch -and $TunnelArgsFile) {
    throw '-LinkWatch and -TunnelArgsFile are mutually exclusive: give one of them'
}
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
# $bind is the -Bind parameter (PowerShell names ignore case); -Scratch forces loopback.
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
# -Append (stemd; review N6 on acce96e7): APPEND to <name>.log and <name>.error.log instead of truncating them.
# Start-Process -RedirectStandard* truncates, so a start that is refused (stemd exits 3 when another stemd holds
# its daemon lock) wiped the holder's log lines on every pass. With -Append the child itself opens both files
# O_APPEND and points fds 1 and 2 at them before it runs the script with runpy, as `python <script>` would
# (sys.argv[0] is the script and sys.path[0] its directory). The command line still carries \bin\stemd and
# --port N, so adoption (Test-Component) is unchanged, and the pid returned is the python that runs stemd.
# A LOG IT CANNOT OPEN IS NOT A REASON TO DIE (review U4 on bda1201f): a sharing violation (an older
# holder's truncating handle) used to end the launcher with a traceback and exit 1, which is not the lock's
# exit 3, so the back-off never armed and a twin was started every pass. Such a stream goes to the null
# device instead and stemd runs, so a refusal is still exit 3. (exec: a one-line -c has no try statement.)
$appendLauncher = "import os,sys,runpy;" +
    "exec('def o(p):\n try:\n  return os.open(p,os.O_WRONLY|os.O_CREAT|os.O_APPEND,0o600)\n" +
    " except OSError:\n  return os.open(os.devnull,os.O_WRONLY)');a=sys.argv;" +
    "[os.dup2(f,n) or os.close(f) for n,f in ((1,o(a[1])),(2,o(a[2])))];" +
    "sys.stdout=open(1,'w',encoding='utf-8',errors='replace',buffering=1,closefd=False);" +
    "sys.stderr=open(2,'w',encoding='utf-8',errors='backslashreplace',buffering=1,closefd=False);" +
    "s=a[3];sys.argv=a[3:];sys.path[0]=os.path.dirname(os.path.realpath(s));runpy.run_path(s,run_name='__main__')"
function Start-HiddenPython {
    param([string] $Script, [string[]] $Arguments, [string] $LogName, [switch] $Append)
    $stdout = Join-Path $state ($LogName + '.log')
    $stderr = Join-Path $state ($LogName + '.error.log')
    if ($Append) {
        $all = @('-X','utf8','-c',$appendLauncher,$stdout,$stderr,$Script) + $Arguments
    } else {
        $all = @('-X','utf8',$Script) + $Arguments
    }
    $argumentLine = (($all | ForEach-Object {
        '"' + ([string]$_).Replace('"', '\"') + '"'
    }) -join ' ')
    if ($Append) {
        return Start-Process -FilePath $python -ArgumentList $argumentLine -WindowStyle Hidden -PassThru
    }
    return Start-Process -FilePath $python -ArgumentList $argumentLine -WindowStyle Hidden `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
}

# -Bind lan: loopback plus every address inside trusted-networks, re-bound as the
# interfaces change. This used to pass the one LAN address present when the TASK
# started, so a dock or Wi-Fi change left gbd serving an address the machine no longer had
# until the next logon (2026-10-07).
# -Bind 127.0.0.1 (the default): trusted-networks is held to 127.0.0.1/32 and nothing else,
# WHATEVER -TrustedNetwork says. Appending the parameter's default here would trust a whole
# private LAN on a loopback-only runner, which is how a task line that merely omitted
# -TrustedNetwork would undo the move to tunnels. Comment lines are kept; any other entry is
# removed and named in the supervisor log.
$trusted = Join-Path $state 'trusted-networks'
$droppedTrusted = @()
if ($bind -eq 'lan') {
    if (-not (Test-Path -LiteralPath $trusted) -or
        -not (Select-String -LiteralPath $trusted -SimpleMatch $TrustedNetwork -Quiet)) {
        Add-Content -LiteralPath $trusted -Value $TrustedNetwork -Encoding ASCII
    }
} else {
    $comments = @()
    $entries = @()
    if (Test-Path -LiteralPath $trusted) {
        foreach ($line in @(Get-Content -LiteralPath $trusted)) {
            $t = ([string]$line).Trim()
            if (-not $t) { continue }
            if ($t.StartsWith('#')) { $comments += $line } else { $entries += $t }
        }
    }
    $droppedTrusted = @($entries | Where-Object { $_ -ne '127.0.0.1/32' })
    if ($droppedTrusted.Count -or $entries.Count -ne 1) {
        Set-Content -LiteralPath $trusted -Value (@($comments) + @('127.0.0.1/32')) -Encoding ASCII
    }
}

# NO DOUBLE START. The stack is meant to run from ONE task: on a machine that must survive a
# reboot nobody logs on after, that task runs at startup as the user with no stored password
# (S4U), in the non-interactive session 0. This guard is belt and braces against a SECOND copy
# anyway: a stray manual start, an old task left registered, an older supervisor still running,
# or a copy started inside someone's interactive logon. The instance mutex above is Local\ by
# default, so it only keeps ONE supervisor per logon session; it does not stop a copy in another
# session. What stops a second gbd, stemd or tunnel is, per component:
#   1. a component lock, held for as long as this supervisor runs: an exclusive lock FILE in the
#      state directory (both sessions open the same file, so it excludes across sessions by
#      construction) AND a Global\ named mutex keyed by that state directory. A supervisor
#      supervises a component only while it holds BOTH; otherwise it leaves that component to
#      whoever holds it, and tries again on every pass (so it takes over within one pass of the
#      holder exiting). The OS releases both when the holder dies.
#   2. under the lock, before every start: a running process of that component, from EITHER
#      session (Win32_Process lists every session), is ADOPTED by its command line, and nothing
#      is started. If the process list cannot be read, nothing is started that pass.
#   3. if nothing is adopted but the component's port is already listening (a gbd from another
#      tree, a command line that could not be read, anything else), it is NOT started either.
# Nothing here ever stops or replaces a running process. Two instances already running (left by
# an older supervisor) are reported in the log and left alone.
$stackKey = [IO.Path]::GetFullPath($state).TrimEnd('\').ToLowerInvariant()
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $stackKey = (($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($stackKey))[0..7] |
        ForEach-Object { $_.ToString('x2') }) -join '')
} finally { $sha.Dispose() }
$lockDir = Join-Path $state 'stack-locks'
New-Item -ItemType Directory -Force -Path $lockDir | Out-Null
$sessionId = (Get-Process -Id $PID).SessionId
$held = @{}

function Write-SupervisorLog {
    param([string] $Line)
    try {
        $log = Join-Path $state 'stack-supervisor.log'
        if ((Test-Path -LiteralPath $log) -and (Get-Item -LiteralPath $log).Length -gt 1MB) {
            Move-Item -LiteralPath $log -Destination ($log + '.1') -Force
        }
        $stamp = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
        Add-Content -LiteralPath $log -Encoding ASCII -Value (
            '{0} supervisor={1} session={2} {3}' -f $stamp, $PID, $sessionId, $Line)
    } catch { }
}

function Enter-ComponentLock {
    param([string] $Name)
    if ($held.ContainsKey($Name)) { return $true }
    try {
        $file = [IO.File]::Open((Join-Path $lockDir ($Name + '.lock')), [IO.FileMode]::OpenOrCreate,
            [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    } catch { return $false }
    $owned = $false
    $named = $null
    try {
        $made = $false
        $named = New-Object System.Threading.Mutex($false,
            ('Global\GalaxyBrainStack-' + $Name + '-' + $stackKey), [ref]$made)
        try { $owned = $named.WaitOne(0) } catch {
            # the holder died without releasing it: the mutex is now ours
            $e = $_.Exception
            while ($e) {
                if ($e -is [System.Threading.AbandonedMutexException]) { $owned = $true }
                $e = $e.InnerException
            }
        }
    } catch {
        # it exists and this token cannot open it: someone else made it, so it counts as held
        $owned = $false
    }
    if (-not $owned) {
        if ($named) { $named.Dispose() }
        $file.Dispose()
        return $false
    }
    $held[$Name] = @($file, $named)
    return $true
}

$tunnelArgs = ''
$tunnelPorts = @()
$tunnelPattern = ''
if ($TunnelArgsFile) {
    # one place only: the protected state directory (see the parameter's comment)
    $argsAt = [IO.Path]::GetFullPath((Join-Path $state 'gb-tunnel.args'))
    if (-not [string]::Equals([IO.Path]::GetFullPath($TunnelArgsFile), $argsAt,
            [StringComparison]::OrdinalIgnoreCase)) {
        throw "tunnel: refusing -TunnelArgsFile $TunnelArgsFile; the only accepted path is $argsAt"
    }
    if ((Get-Item -LiteralPath $argsAt -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "tunnel: refusing $argsAt, it is a link"
    }
    if ($TunnelMatch -notmatch '^(?:[^\s:]+:)?\d+:[^\s:]+:\d+$') {
        throw 'tunnel: -TunnelMatch must be the -R forward spec, [bind:]port:host:hostport'
    }
    $tunnelArgs = [string](Get-Content -LiteralPath $argsAt |
        Where-Object { $_.Trim() -and -not $_.TrimStart().StartsWith('#') } | Select-Object -First 1)
    $tunnelArgs = $tunnelArgs.Trim()
    if (-not $tunnelArgs) { throw "tunnel: no argument line in $argsAt" }
    $tunnelPattern = '(?:^|\s)"?-R"?\s*"?' + [regex]::Escape($TunnelMatch) + '"?(?=\s|$)'
    if ($tunnelArgs -cnotmatch $tunnelPattern) {
        throw 'tunnel: -TunnelMatch is not an -R forward on the tunnel argument line, so a running tunnel could never be adopted'
    }
    if ((Split-Path -Leaf $SshExe) -notmatch '^[A-Za-z0-9._-]+$') { throw "tunnel: unusable -SshExe name: $SshExe" }
    # its local forwards (-L [bind:]port:host:hostport) are the ports a second copy would fight over
    foreach ($m in [regex]::Matches($tunnelArgs, '-L\s*(?:[^\s:]+:)?(\d+):\S+:\d+')) {
        $tunnelPorts += [int]$m.Groups[1].Value
    }
}

$want = @('gbd')
if (-not $NoStemd) { $want += 'stemd' }
if ($tunnelArgs) { $want += 'tunnel' }
if ($LinkWatch) {
    # asked of the same bin\gb that would be started
    $probe = Start-HiddenPython -Script (Join-Path $GalaxyRoot 'bin\gb') `
        -Arguments @('link','list') -LogName 'gb-link-list'
    $null = $probe.Handle
    if ($probe.WaitForExit(30000) -and $probe.ExitCode -eq 0) {
        $want += 'linkwatch'
    } else {
        Write-SupervisorLog 'link watch: gb link not built in this version'
    }
}
$names = @('python.exe', 'pythonw.exe', (Split-Path -Leaf $python))
if ($tunnelArgs) { $names += (Split-Path -Leaf $SshExe) }
$processFilter = (@($names | Sort-Object -Unique) | ForEach-Object { "Name='" + $_ + "'" }) -join ' OR '

function Test-PortArgument {
    param([string] $CommandLine, [int] $Port)
    return [bool]($CommandLine -match ('--port"?\s+"?' + $Port + '(?![0-9])'))
}

function Test-Component {
    param([string] $Name, $Row)
    $line = [string]$Row.CommandLine
    if (-not $line) { return $false }
    switch ($Name) {
        'gbd'    { return ($Row.Name -like 'python*' -and $line -match '\\bin\\gbd(?![\w.-])' -and
                           (Test-PortArgument $line $RunnerPort)) }
        'stemd'  { return ($Row.Name -like 'python*' -and $line -match '\\bin\\stemd(?![\w.-])' -and
                           (Test-PortArgument $line $MindseyePort)) }
        'tunnel' { return ($Row.Name -eq (Split-Path -Leaf $SshExe) -and $line -cmatch $tunnelPattern) }
        'linkwatch' { return ($Row.Name -like 'python*' -and
                              $line -match '\\bin\\gb"?\s+"?link"?\s+"?watch(?![\w.-])') }
    }
    return $false
}

function Get-ComponentPorts {
    param([string] $Name)
    switch ($Name) {
        'gbd'    { return @($RunnerPort) }
        'stemd'  { return @($MindseyePort) }
        'tunnel' { return $tunnelPorts }
        'linkwatch' { return @() }
    }
}

function Start-Component {
    param([string] $Name)
    switch ($Name) {
        'gbd' {
            return Start-HiddenPython -Script (Join-Path $GalaxyRoot 'bin\gbd') `
                -Arguments @('--bind',$bind,'--port',[string]$RunnerPort,
                             '--name',$RunnerName,'--foreground') -LogName 'gbd'
        }
        'stemd' {
            $stemdArgs = @('--port',[string]$MindseyePort)
            if ($bind -ne 'lan') { $stemdArgs += '--loopback-only' }
            return Start-HiddenPython -Script (Join-Path $BrainstemRoot 'bin\stemd') `
                -Arguments $stemdArgs -LogName 'stemd' -Append
        }
        'tunnel' {
            return Start-Process -FilePath $SshExe -ArgumentList $tunnelArgs -WindowStyle Hidden `
                -RedirectStandardError (Join-Path $state 'gb-tunnel.error.log') `
                -RedirectStandardOutput (Join-Path $state 'gb-tunnel.log') -PassThru
        }
        'linkwatch' {
            return Start-HiddenPython -Script (Join-Path $GalaxyRoot 'bin\gb') `
                -Arguments @('link','watch','--interval','60') -LogName 'gb-link-watch'
        }
    }
}

# THE LISTENERS ON A COMPONENT'S PORTS THAT ARE NOT LOOPBACK (0.0.0.0, ::, an interface address),
# as address:port strings, possibly none; $null when the listener table cannot be read. The unary
# comma keeps an empty list a list, so "none" and "unreadable" stay two different answers.
function Get-OffLoopbackListeners {
    param([int[]] $Ports)
    try {
        $all = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    } catch { return $null }
    return ,([string[]]@($all | Where-Object {
        ($Ports -contains $_.Port) -and -not [System.Net.IPAddress]::IsLoopback($_.Address)
    } | ForEach-Object { $_.Address.ToString() + ':' + $_.Port }))
}

# THE DAEMON LOCK'S BACK-OFF (review N6 on acce96e7). stemd takes a single-instance lock on its state home
# (<cockpit>\stemd.daemon.lock, plus a Global\ mutex) and a second one exits 3 at once. When the holder is
# a process this supervisor does not adopt (another --port, another tree, a held mutex) and the port is free,
# every pass used to start a stemd that exited 3. Now: once a stemd this supervisor started has exited 3, it
# starts none while the lock FILE is held, says so once per change of state, and looks again only every
# $stemdLockRecheck seconds; when the file is free it starts one. A holder of the mutex alone is invisible to
# the probe, so it costs one refused start per interval, never one per pass. The probe opens the file
# shared and tries a 1-byte lock that it releases at once; it never holds the file.
$stemdLockRecheck = 60
$procs = @{}
$lockWait = @{}
$seenHolder = @{}
function Test-StemdLockHeld {
    $path = Join-Path $cockpit 'stemd.daemon.lock'
    if (-not (Test-Path -LiteralPath $path)) { return $false }
    try {
        $fs = [IO.File]::Open($path, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
    } catch { return $true }
    try {
        $fs.Lock(0, 1)
        $fs.Unlock(0, 1)
        return $false
    } catch {
        return $true
    } finally {
        $fs.Dispose()
    }
}

$said = @{}
function Write-ComponentState {
    param([string] $Name, [string] $Line)
    if ($said[$Name] -ne $Line) { $said[$Name] = $Line; Write-SupervisorLog ($Name + ': ' + $Line) }
}

$mine = @{}
Write-SupervisorLog ('start: supervising ' + ($want -join ',') + ' state-key ' + $stackKey + ' bind ' + $bind)
if ($droppedTrusted.Count) {
    Write-SupervisorLog ('trusted-networks: loopback bind, removed ' + ($droppedTrusted -join ','))
}
try {
    # psmux servers are session-owned and persistent; there is no separate mux
    # daemon to supervise. The long-lived processes are gbd, stemd and the tunnel or link watcher.
    while ($true) {
        $rows = $null
        foreach ($name in $want) {
            if (-not (Enter-ComponentLock $name)) {
                Write-ComponentState $name 'held by another supervisor: not supervising it'
                continue
            }
            if ($null -eq $rows) {
                try {
                    $rows = @(Get-CimInstance Win32_Process -Filter $processFilter -ErrorAction Stop)
                } catch {
                    Write-SupervisorLog ('process list unreadable, starting nothing this pass: ' + $_.Exception.Message)
                    break
                }
            }
            $running = @($rows | Where-Object { Test-Component $name $_ })
            if ($NoAdopt) {
                $running = @($running | Where-Object { $mine[$name] -and $_.ProcessId -eq $mine[$name] })
            }
            # THE BACK-OFF ENDS WHEN A HOLDER IS SEEN, AND THE GAP ENDS WHEN IT IS GONE (review U1 on bda1201f).
            # A twin refused with exit 3 used to stay in $procs through the holder's adoption, so when that
            # holder later really crashed, the stale exit 3 armed the 60 s wait and the restart came 60-70 s
            # late. Now: while any process of this component runs, the wait is dropped, and a refused twin
            # that is not among the running ones is forgotten. When the processes seen running are gone, that
            # is logged once and nothing delays the next start: a real crash restarts on the next pass.
            if ($running.Count -ge 1) {
                $lockWait.Remove($name)
                $pids = @($running | ForEach-Object { [int]$_.ProcessId })
                if ($procs[$name] -and -not ($pids -contains $procs[$name].Id)) { $procs.Remove($name) }
                $seenHolder[$name] = $pids
            } elseif ($seenHolder.ContainsKey($name)) {
                Write-SupervisorLog ($name + ': pid ' + ($seenHolder[$name] -join ',') +
                    ' is gone; the next start is not delayed')
                $seenHolder.Remove($name)
                $lockWait.Remove($name)
            }
            if ($running.Count -gt 1) {
                Write-ComponentState $name ('WARNING ' + $running.Count + ' running (pids ' +
                    (($running | ForEach-Object { $_.ProcessId }) -join ',') + '): starting none, stopping none')
                continue
            }
            if ($running.Count -eq 1) {
                # ON A LOOPBACK BIND, A stemd LISTENING OFF LOOPBACK IS NOT ADOPTED. It was started
                # without --loopback-only and holds a LAN token, so adopting it would report a LAN
                # surface as this loopback stack's own. It is not stopped and nothing is started in
                # its place (its port is taken): the no-double-start rules above, unchanged. The
                # line says so once, and adoption is tried again every pass.
                if ($name -eq 'stemd' -and $bind -ne 'lan') {
                    $wide = Get-OffLoopbackListeners (Get-ComponentPorts $name)
                    if ($null -eq $wide) {
                        Write-ComponentState $name ('NOT adopted: running pid ' + $running[0].ProcessId +
                            ', its listeners are unreadable and the bind is loopback: starting none, stopping none')
                        continue
                    }
                    if ($wide.Count) {
                        Write-ComponentState $name ('REFUSED adoption: running pid ' + $running[0].ProcessId +
                            ' listens on ' + ($wide -join ',') + ' and the bind is loopback: starting none, ' +
                            'stopping none (restart it with --loopback-only, or run this supervisor with -Bind lan)')
                        continue
                    }
                }
                $how = if ($mine[$name] -eq $running[0].ProcessId) { 'ours' } else { 'adopted' }
                Write-ComponentState $name ('running pid ' + $running[0].ProcessId + ' (' + $how + ')')
                continue
            }
            $listening = @([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
                ForEach-Object { $_.Port })
            $busy = @(Get-ComponentPorts $name | Where-Object { $listening -contains $_ })
            if ($busy.Count) {
                Write-ComponentState $name ('not started: port ' + ($busy -join ',') +
                    ' already listening and no process of ours to adopt')
                continue
            }
            if ($name -eq 'stemd') {
                $last = $procs[$name]
                if ($last -and $last.HasExited -and $last.ExitCode -eq 3) {
                    $procs.Remove($name)
                    $lockWait[$name] = [DateTime]::UtcNow.AddSeconds($stemdLockRecheck)
                    Write-ComponentState $name ('not started: pid ' + $last.Id + ' exited 3, refused by the daemon lock ' +
                        '(a holder this supervisor does not adopt); not retrying while it is held, re-checking every ' +
                        $stemdLockRecheck + ' s')
                    continue
                }
                if ($lockWait.ContainsKey($name)) {
                    if ([DateTime]::UtcNow -lt $lockWait[$name]) { continue }
                    if (Test-StemdLockHeld) {
                        $lockWait[$name] = [DateTime]::UtcNow.AddSeconds($stemdLockRecheck)
                        Write-ComponentState $name ('not started: the daemon lock is still held by a process this ' +
                            'supervisor does not adopt; re-checking every ' + $stemdLockRecheck + ' s')
                        continue
                    }
                    $lockWait.Remove($name)
                }
            }
            $proc = Start-Component $name
            $null = $proc.Handle            # keep the handle, so ExitCode is readable after the process exits
            $procs[$name] = $proc
            $mine[$name] = $proc.Id
            $said[$name] = $null
            Write-SupervisorLog ($name + ': started pid ' + $proc.Id)
        }
        Start-Sleep -Seconds 10
    }
} finally {
    foreach ($k in @($held.Keys)) {
        try { $held[$k][1].ReleaseMutex() } catch { }
        $held[$k][1].Dispose()
        $held[$k][0].Dispose()
    }
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
