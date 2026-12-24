<#
NO DOUBLE START, END TO END: two copies of the REAL windows-stack-supervisor.ps1 run at once for the
same user and the same state. The stack runs from ONE task (at startup, as the user, S4U); a second
copy is the case the guard exists for: a stray manual start, an old task left registered, or a copy
in someone's interactive logon. Neither copy may ever run a second gbd, a second stemd or a second
tunnel, in EITHER start order, and neither may stop or replace what the other runs. HEADLESS below
stands for the startup task's copy and LOGON for a second copy.

Everything is scratch: stub gbd, stemd and tunnel (python processes that only listen on a free
loopback port), a scratch StateRoot per order, free ports that are never 8787/7431/18787/18788,
unique instance-mutex names and a unique tunnel -R spec. The live stack is never adopted
(different ports and paths), never stopped (cleanup kills only processes whose command line
carries this run's random id) and its gbd pid list is checked unchanged at the end.

What this job CANNOT show: both supervisors run in THIS job's logon session. The two instance
mutexes have different names to stand for two sessions' Local\ namespaces, so the component locks
(the lock file and the Global\ mutex) and the adoption scan are what is exercised, but in one
session. Whether they hold across a non-interactive (S4U) session and an interactive one is
measured only by running the two real tasks on the real machine.

Orders:
  1. HEADLESS first (-NoStemd: gbd + tunnel), then LOGON (all three). LOGON must start stemd only
     and leave gbd/tunnel alone. Then HEADLESS dies (its children survive): LOGON must ADOPT gbd and
     the tunnel, same pids. Then the gbd dies: exactly one new gbd.
  2. LOGON first (all three), then HEADLESS. HEADLESS must start nothing. Then LOGON dies: HEADLESS
     must adopt gbd and the tunnel, same pids; a second LOGON must adopt the orphaned stemd.
  3. A foreign listener holds the gbd port: a supervisor must NOT start gbd, and must leave the
     listener running. On a loopback bind, trusted-networks seeded with a LAN entry and a task
     line carrying -TrustedNetwork 192.168.0.0/16 ends up exactly 127.0.0.1/32.
  4. Refusals: a tunnel args file anywhere but <state>\gb-tunnel.args, and a -TunnelMatch that is
     not an -R spec on the args line, each make the supervisor exit without starting anything.
  5. stemd on a loopback bind (-Scratch forces it): every stemd the supervisor starts in orders 1 and 2
     carries --loopback-only, and a stemd already running that listens on 0.0.0.0 is NOT adopted,
     NOT stopped and NOT doubled; the log names it once. Binding 0.0.0.0 here can raise a firewall
     prompt on a desktop whose python.exe has no rule yet; the job never answers one.
     -SkipWideBind skips order 5 (the job's ONLY non-loopback bind) and says so: one skipped= line and a
     verdict of "PASS (o5 SKIPPED ...)", never a bare PASS. Off by default. Every order asserts that no scratch
     process listens off loopback (Expect-NoWideBind), so with the switch the job is shown to bind loopback only.
     127.0.0.2 is not a substitute: all of 127/8 is loopback and the refusal would never run.
  6. The REAL brainstem\bin\stemd (not a stub) refuses to run as a second daemon on a scratch state home
     (its daemon lock), with NOTHING bound by the holder: (a) this job owns the Global\ mutex stemd keys
     on that state path (the supervisor's key derivation, the name Global\BrainstemStemd-<key>); (b) this
     job holds <state>\stemd.daemon.lock open with FileShare.None. Each time stemd must exit 3 within 60 s
     with one "already running" line and never listen on its port. It refuses before it reads tmux, and in
     case that ever regresses it runs FENCED (review N1 on acce96e7): USERPROFILE/HOME, GB_STATE/FABRIC_STATE
     and CC_COCKPIT_STATE point into scratch, GB_BUS/FABRIC_BUS/TMUX/TMUX_PANE/GB_TMUX are unset, and
     COCKPIT_TMUX names a scratch path that does not exist, so a stemd that did start could reach no live
     psmux server, no live bus and no live state. The fence is checked (Test-O6Fence) after it is set and
     before the first start, and also with psmux's own list-sessions where psmux is on PATH; if any part of
     it does not hold, order 6 is NOT run, says why, and the verdict is FAIL. Still ONE session: the
     cross-session (S4U session 0 vs interactive) case is measured only on the real machine.

usage (from the repository root, ELEVATED; Windows with python.exe and psmux; not elevated it prints
NEEDS-ADMIN and exits 3):
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\check_windows_stack_no_double_start.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\check_windows_stack_no_double_start.ps1 -SkipWideBind
Prints key=value lines and ends with verdict=PASS, verdict=SKIP <why> or verdict=FAIL <why>.
-TimeoutSec (default 600) bounds the run: past it, the scratch supervisors are stopped, the scratch
directory removed, and the verdict is FAIL with "timeout".
#>
[CmdletBinding()]
param(
    # Skip order 5, the one case that binds 0.0.0.0 (a firewall prompt on a desktop). Off by default.
    [switch] $SkipWideBind,
    # The whole run's limit; checked between steps and in every wait.
    [ValidateRange(1, 7200)] [int] $TimeoutSec = 600
)

$ErrorActionPreference = 'Continue'
$supervisor = Join-Path (Split-Path -Parent $PSScriptRoot) 'galaxy-brain\install\windows-stack-supervisor.ps1'
$id = [guid]::NewGuid().ToString('N').Substring(0, 8)
$scratch = Join-Path $env:TEMP "gb-ndst-$id"
$taskkill = Join-Path $env:SystemRoot 'System32\taskkill.exe'
$fails = @()
$sups = @{}

# Write-Host, not the pipeline: Say is called inside functions whose RETURN value is used
# (Start-Sup, Show, Expect-Counts), and pipeline output would be returned along with it.
function Say($k, $v) { Write-Host ("{0}={1}" -f $k, $v) }
function Fail($why) { $script:fails += $why; Say 'fail' $why }
function Scrub([string] $s) {
    if ($env:USERPROFILE) { $s = $s.Replace($env:USERPROFILE, '%USERPROFILE%') }
    return $s.Replace($scratch, '<scratch>')
}

if ($env:OS -ne 'Windows_NT') { Say 'verdict' 'SKIP not Windows'; exit 0 }
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$windowsPrincipal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $windowsPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Output 'NEEDS-ADMIN'
    exit 3
}
$deadline = (Get-Date).AddSeconds($TimeoutSec)
function Assert-InTime { if ((Get-Date) -gt $script:deadline) { throw "timeout: the run passed -TimeoutSec $TimeoutSec" } }
# every wait of the run goes through here (cleanup does not: it must always finish)
function Pause-InTime([int] $Seconds) {
    for ($i = 0; $i -lt $Seconds; $i++) { Assert-InTime; Start-Sleep -Seconds 1 }
}
$py = Get-Command python.exe -ErrorAction SilentlyContinue
if (-not $py) { Say 'verdict' 'SKIP no python.exe'; exit 0 }
$python = $py.Source
$mux = Get-Command tmux.exe -ErrorAction SilentlyContinue
if (-not $mux) { $mux = Get-Command psmux.exe -ErrorAction SilentlyContinue }
if (-not $mux) {
    $mux = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages') `
        -Filter 'marlocarlo.psmux_*' -Directory -ErrorAction SilentlyContinue | Select-Object -First 1
}
if (-not $mux) { Say 'verdict' 'SKIP no psmux (the supervisor requires it)'; exit 0 }
$pyName = Split-Path -Leaf $python

$taken = @(8787, 7431, 18787, 18788)
function Free-Port {
    for ($i = 0; $i -lt 80; $i++) {
        $p = Get-Random -Minimum 20000 -Maximum 29999
        if ($script:taken -contains $p) { continue }
        $l = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $p)
        try { $l.Start(); $l.Stop(); $script:taken += $p; return $p } catch { continue }
    }
    throw 'no free port'
}

function Live-Gbd {
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*\bin\gbd*' -and $_.CommandLine -notlike "*$id*" } |
        ForEach-Object { $_.ProcessId } | Sort-Object)
}

function Wait-Until([scriptblock] $Cond, [int] $Seconds) {
    $end = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $end) { if (& $Cond) { return $true }; Pause-InTime 1 }
    return [bool](& $Cond)
}

$stub = @'
import socket, sys, time
a = sys.argv
port = int(a[a.index('--port') + 1])
s = socket.socket()
s.bind(('127.0.0.1', port))
s.listen(5)
while True:
    time.sleep(3600)
'@

function New-Order([string] $Name) {
    $root = Join-Path $scratch $Name
    $o = @{
        Name = $Name; Root = $root; State = (Join-Path $root 'state')
        Gb = (Join-Path $root 'gb'); Bs = (Join-Path $root 'bs')
        GbdPort = (Free-Port); StemdPort = (Free-Port); TunPort = (Free-Port)
        RemotePort = (Free-Port)
    }
    # the tunnel is recognised by its -R spec; the stub carries one it never acts on
    $o.Spec = "127.0.0.1:$($o.RemotePort):127.0.0.1:$($o.GbdPort)"
    $o.Fabric = Join-Path $o.State '.fabric'
    New-Item -ItemType Directory -Force -Path (Join-Path $o.Gb 'bin'), (Join-Path $o.Bs 'bin'), $o.Fabric | Out-Null
    [IO.File]::WriteAllText((Join-Path $o.Gb 'bin\gbd'), $stub)
    [IO.File]::WriteAllText((Join-Path $o.Bs 'bin\stemd'), $stub)
    $code = "import socket,time;s=socket.socket();s.bind(('127.0.0.1',$($o.TunPort)));s.listen(5);time.sleep(86400)"
    $o.ArgsFile = Join-Path $o.Fabric 'gb-tunnel.args'
    [IO.File]::WriteAllText($o.ArgsFile, ("# scratch tunnel stub $id`r`n-c `"$code`" -L 127.0.0.1:$($o.TunPort):127.0.0.1:$($o.GbdPort) -R $($o.Spec) gb-ndst-$id`r`n"))
    return $o
}

function Start-Sup($o, [string] $Label, [switch] $NoStemd, [switch] $NoTunnel, [string] $ArgsFile = '',
                   [string] $Match = '', [string] $Trusted = '127.0.0.1/32') {
    Assert-InTime
    if (-not $ArgsFile) { $ArgsFile = $o.ArgsFile }
    if (-not $Match) { $Match = $o.Spec }
    $a = '-NoProfile -ExecutionPolicy Bypass -File "' + $supervisor + '" -Scratch' +
        ' -StateRoot "' + $o.State + '" -RunnerPort ' + $o.GbdPort + ' -MindseyePort ' + $o.StemdPort +
        ' -TrustedNetwork ' + $Trusted + ' -GalaxyRoot "' + $o.Gb + '" -BrainstemRoot "' + $o.Bs + '"' +
        ' -MutexName "Local\gb-ndst-' + $id + '-' + $o.Name + '-' + $Label + '"'
    if (-not $NoTunnel) { $a += ' -TunnelArgsFile "' + $ArgsFile + '" -TunnelMatch ' + $Match + ' -SshExe "' + $python + '"' }
    if ($NoStemd) { $a += ' -NoStemd' }
    $p = Start-Process -FilePath 'powershell.exe' -ArgumentList $a -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $o.Root "$Label.out") -RedirectStandardError (Join-Path $o.Root "$Label.err")
    $null = $p.Handle   # opened before the exit, or 5.1 reports ExitCode as $null
    $script:sups["$($o.Name)/$Label"] = $p
    Say "$($o.Name)_${Label}_pid" $p.Id
    return $p
}

function Kinds($o) {
    $rows = @(Get-CimInstance Win32_Process -Filter "Name='$pyName'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine })
    @{
        gbd    = @($rows | Where-Object { $_.CommandLine.Contains((Join-Path $o.Gb 'bin\gbd')) } | ForEach-Object { $_.ProcessId })
        stemd  = @($rows | Where-Object { $_.CommandLine.Contains((Join-Path $o.Bs 'bin\stemd')) } | ForEach-Object { $_.ProcessId })
        tunnel = @($rows | Where-Object { $_.CommandLine.Contains('-R ' + $o.Spec) } | ForEach-Object { $_.ProcessId })
    }
}

function Stemd-Lines($o) {
    @(Get-CimInstance Win32_Process -Filter "Name='$pyName'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains((Join-Path $o.Bs 'bin\stemd')) } |
        ForEach-Object { [string]$_.CommandLine })
}

function Expect-LoopbackOnly($o, [string] $Step) {
    $lines = Stemd-Lines $o
    if (-not $lines.Count) { Fail "$($o.Name) ${Step}: no stemd to read the arguments of"; return }
    foreach ($line in $lines) {
        if ($line -notlike '*"--loopback-only"*') { Fail "$($o.Name) ${Step}: stemd started without --loopback-only on a loopback bind" }
    }
    Say "$($o.Name)_${Step}_stemd_loopback_only" $lines.Count
}

function Show($o, [string] $Step) {
    $k = Kinds $o
    Say "$($o.Name)_${Step}" ('gbd={0} stemd={1} tunnel={2}' -f ($k.gbd -join ','), ($k.stemd -join ','), ($k.tunnel -join ','))
    return $k
}

function Expect-Counts($o, [string] $Step, [int] $G, [int] $S, [int] $T) {
    $k = Show $o $Step
    if ($k.gbd.Count -ne $G -or $k.stemd.Count -ne $S -or $k.tunnel.Count -ne $T) {
        Fail ("{0} {1}: want gbd={2} stemd={3} tunnel={4}, have {5}/{6}/{7}" -f $o.Name, $Step, $G, $S, $T,
            $k.gbd.Count, $k.stemd.Count, $k.tunnel.Count)
    }
    return $k
}

function Log-Lines($o, $Sup) {
    $log = Join-Path $o.Fabric 'stack-supervisor.log'
    if (-not (Test-Path -LiteralPath $log)) { return @() }
    @(Get-Content -LiteralPath $log | Where-Object { $_ -match (' supervisor=' + $Sup.Id + ' ') })
}

function Expect-Log($o, $Sup, [string] $Label, [string] $Pattern) {
    $hit = @(Log-Lines $o $Sup | Where-Object { $_ -like $Pattern })
    if (-not $hit.Count) { Fail "$($o.Name) ${Label}: no log line like '$Pattern'" }
}

function Expect-NoLog($o, $Sup, [string] $Label, [string] $Pattern) {
    $hit = @(Log-Lines $o $Sup | Where-Object { $_ -like $Pattern })
    if ($hit.Count) { Fail "$($o.Name) ${Label}: a log line like '$Pattern': $(Scrub $hit[0])" }
}

function Expect-Alive($o, $Sup, [string] $Label) {
    if ($Sup.HasExited) {
        $err = Join-Path $o.Root "$Label.err"
        $tail = if (Test-Path -LiteralPath $err) { (Get-Content -LiteralPath $err -Tail 5) -join ' | ' } else { '' }
        Fail "$($o.Name) supervisor $Label exited (code $($Sup.ExitCode)): $(Scrub $tail)"
    }
}

# Every listener a process of THIS run owns (its command line carries the run id) that is not loopback.
function Wide-Listeners {
    $mine = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($id) -and $_.ProcessId -ne $PID } |
        ForEach-Object { [int]$_.ProcessId })
    @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object {
        ($mine -contains [int]$_.OwningProcess) -and
        -not [System.Net.IPAddress]::IsLoopback([System.Net.IPAddress]::Parse([string]$_.LocalAddress))
    } | ForEach-Object { '{0}:{1} pid {2}' -f $_.LocalAddress, $_.LocalPort, $_.OwningProcess })
}

function Expect-NoWideBind([string] $Step) {
    $wide = Wide-Listeners
    Say "${Step}_wide_listeners" $wide.Count
    if ($wide.Count) { Fail "${Step}: a scratch process listens off loopback: $($wide -join '; ')" }
}

# ORDER 6'S FENCE, CHECKED (review N1 on acce96e7): '' when every fenced variable holds its scratch value, the
# no-tmux path does not exist, every value lies inside this run's scratch, the bus/tmux variables are unset, and
# (where psmux is on PATH) psmux under this environment lists no session; otherwise the first reason it does not.
function Test-O6Fence($Want) {
    # the scratch root itself must be absolute (review U3 on bda1201f): a relative %TEMP% would resolve
    # against whichever directory the reader or the child happens to be in
    if (-not [IO.Path]::IsPathRooted($scratch) -or [IO.Path]::GetFullPath($scratch) -ne $scratch) {
        return 'the scratch path is not absolute'
    }
    foreach ($k in $Want.Keys) {
        $have = [Environment]::GetEnvironmentVariable($k, 'Process')
        if ($have -ne $Want[$k]) { return "$k is not its scratch value" }
        if (-not ([IO.Path]::GetFullPath($have)).StartsWith([IO.Path]::GetFullPath($scratch) + '\', [StringComparison]::OrdinalIgnoreCase)) {
            return "$k is outside this run's scratch"
        }
    }
    foreach ($k in @('GB_BUS', 'FABRIC_BUS', 'TMUX', 'TMUX_PANE', 'GB_TMUX')) {
        if ([Environment]::GetEnvironmentVariable($k, 'Process')) { return "$k is still set" }
    }
    if (Test-Path -LiteralPath $Want.COCKPIT_TMUX) { return 'COCKPIT_TMUX names a file that exists' }
    if ($script:mux -is [System.Management.Automation.CommandInfo]) {
        $listed = @(& $script:mux.Source list-sessions 2>$null | Where-Object { "$_".Trim() })
        if ($LASTEXITCODE -eq 0 -and $listed.Count) { return "psmux still lists $($listed.Count) session(s) under the fence" }
    }
    return ''
}

function Kill-One([int] $ProcessId) { & $taskkill /F /PID $ProcessId 2>&1 | Out-Null }

function Same($a, $b) { return (($a | Sort-Object) -join ',') -eq (($b | Sort-Object) -join ',') }

$liveBefore = Live-Gbd
Say 'live_gbd_before' ($liveBefore -join ',')
Say 'run_id' $id
try {
    New-Item -ItemType Directory -Force -Path $scratch | Out-Null

    # ---- order 1: HEADLESS (gbd + tunnel) first, then LOGON (all three)
    $o = New-Order 'o1'
    Say 'o1_ports' ('gbd={0} stemd={1} tunnel={2}' -f $o.GbdPort, $o.StemdPort, $o.TunPort)
    $h = Start-Sup $o 'headless' -NoStemd
    [void](Wait-Until { $k = Kinds $o; $k.gbd.Count -ge 1 -and $k.tunnel.Count -ge 1 } 60)
    $k0 = Expect-Counts $o 'after_headless' 1 0 1
    $l = Start-Sup $o 'logon'
    [void](Wait-Until { (Kinds $o).stemd.Count -ge 1 } 60)
    Pause-InTime 25
    $k1 = Expect-Counts $o 'after_logon' 1 1 1
    if (-not (Same $k0.gbd $k1.gbd) -or -not (Same $k0.tunnel $k1.tunnel)) { Fail 'o1: gbd or tunnel pid changed when LOGON started' }
    Expect-LoopbackOnly $o 'after_logon'
    Expect-Alive $o $h 'headless'; Expect-Alive $o $l 'logon'
    Expect-Log $o $l 'logon' '*gbd: held by another supervisor*'
    Expect-Log $o $l 'logon' '*tunnel: held by another supervisor*'
    Kill-One $h.Id
    Say 'o1_killed_headless' $h.Id
    Pause-InTime 25
    $k2 = Expect-Counts $o 'after_headless_died' 1 1 1
    if (-not (Same $k1.gbd $k2.gbd) -or -not (Same $k1.tunnel $k2.tunnel) -or -not (Same $k1.stemd $k2.stemd)) {
        Fail 'o1: a pid changed after HEADLESS died (adopt, never replace)'
    }
    Expect-Log $o $l 'logon' '*gbd: running pid * (adopted)*'
    Expect-Log $o $l 'logon' '*tunnel: running pid * (adopted)*'
    foreach ($p in $k2.gbd) { Kill-One $p }
    Say 'o1_killed_gbd' ($k2.gbd -join ',')
    [void](Wait-Until { (Kinds $o).gbd.Count -ge 1 } 40)
    Pause-InTime 12
    $k3 = Expect-Counts $o 'after_gbd_died' 1 1 1
    if (Same $k2.gbd $k3.gbd) { Fail 'o1: gbd was not restarted' }
    Expect-Alive $o $l 'logon'
    Expect-NoWideBind 'o1'
    foreach ($line in (Log-Lines $o $l)) { Say 'o1_logon_log' (Scrub $line) }

    # ---- order 2: LOGON (all three) first, then HEADLESS (gbd + tunnel)
    $o = New-Order 'o2'
    Say 'o2_ports' ('gbd={0} stemd={1} tunnel={2}' -f $o.GbdPort, $o.StemdPort, $o.TunPort)
    $l = Start-Sup $o 'logon'
    [void](Wait-Until { $k = Kinds $o; $k.gbd.Count -ge 1 -and $k.stemd.Count -ge 1 -and $k.tunnel.Count -ge 1 } 60)
    $k0 = Expect-Counts $o 'after_logon' 1 1 1
    Expect-LoopbackOnly $o 'after_logon'
    $h = Start-Sup $o 'headless' -NoStemd
    Pause-InTime 25
    $k1 = Expect-Counts $o 'after_headless' 1 1 1
    if (-not (Same $k0.gbd $k1.gbd) -or -not (Same $k0.tunnel $k1.tunnel) -or -not (Same $k0.stemd $k1.stemd)) {
        Fail 'o2: a pid changed when HEADLESS started'
    }
    Expect-Alive $o $h 'headless'; Expect-Alive $o $l 'logon'
    Expect-Log $o $h 'headless' '*gbd: held by another supervisor*'
    Expect-Log $o $h 'headless' '*tunnel: held by another supervisor*'
    Kill-One $l.Id
    Say 'o2_killed_logon' $l.Id
    Pause-InTime 25
    $k2 = Expect-Counts $o 'after_logon_died' 1 1 1
    if (-not (Same $k1.gbd $k2.gbd) -or -not (Same $k1.tunnel $k2.tunnel) -or -not (Same $k1.stemd $k2.stemd)) {
        Fail 'o2: a pid changed after LOGON died (adopt, never replace)'
    }
    Expect-Log $o $h 'headless' '*gbd: running pid * (adopted)*'
    Expect-Log $o $h 'headless' '*tunnel: running pid * (adopted)*'
    $l2 = Start-Sup $o 'logon2'
    Pause-InTime 25
    $k3 = Expect-Counts $o 'after_logon2' 1 1 1
    if (-not (Same $k2.stemd $k3.stemd) -or -not (Same $k2.gbd $k3.gbd)) { Fail 'o2: a pid changed when LOGON2 started' }
    Expect-Log $o $l2 'logon2' '*stemd: running pid * (adopted)*'
    Expect-Log $o $l2 'logon2' '*gbd: held by another supervisor*'
    Expect-Alive $o $h 'headless'; Expect-Alive $o $l2 'logon2'
    Expect-NoWideBind 'o2'
    foreach ($line in (Log-Lines $o $h)) { Say 'o2_headless_log' (Scrub $line) }
    foreach ($line in (Log-Lines $o $l2)) { Say 'o2_logon2_log' (Scrub $line) }

    # ---- order 3: a foreign listener on the gbd port is never doubled and never stopped
    $o = New-Order 'o3'
    $foreignCode = "import socket,time;s=socket.socket();s.bind(('127.0.0.1',$($o.GbdPort)));s.listen(5);time.sleep(86400)"
    $foreign = Start-Process -FilePath $python -ArgumentList ('-c "' + $foreignCode + '" gb-ndst-foreign-' + $id) `
        -WindowStyle Hidden -PassThru
    Say 'o3_foreign_pid' $foreign.Id
    Pause-InTime 3
    $tn = Join-Path $o.Fabric 'trusted-networks'
    [IO.File]::WriteAllText($tn, "# seeded by the check`r`n192.168.0.0/16`r`n127.0.0.1/32`r`n")
    $s3 = Start-Sup $o 'solo' -NoStemd -NoTunnel -Trusted '192.168.0.0/16'
    Pause-InTime 25
    [void](Expect-Counts $o 'after_solo' 0 0 0)
    if ($foreign.HasExited) { Fail 'o3: the foreign listener was stopped' }
    Expect-Log $o $s3 'solo' "*gbd: not started: port $($o.GbdPort) already listening*"
    Expect-Log $o $s3 'solo' '*trusted-networks: loopback bind, removed 192.168.0.0/16*'
    $entries = @(Get-Content -LiteralPath $tn | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
    Say 'o3_trusted_networks' ($entries -join ',')
    if (($entries -join ',') -ne '127.0.0.1/32') { Fail "o3: trusted-networks is '$($entries -join ',')', want only 127.0.0.1/32" }
    Expect-Alive $o $s3 'solo'
    Expect-NoWideBind 'o3'
    foreach ($line in (Log-Lines $o $s3)) { Say 'o3_solo_log' (Scrub $line) }

    # ---- order 4: refusals. Each supervisor must exit at once and start nothing.
    $o = New-Order 'o4'
    $elsewhere = Join-Path $o.Root 'gb-tunnel.args'
    Copy-Item -LiteralPath $o.ArgsFile -Destination $elsewhere
    $cases = @(
        @{ Label = 'argsfile_elsewhere'; ArgsFile = $elsewhere; Match = ''; Want = '*the only accepted path is*' },
        @{ Label = 'match_not_r_spec'; ArgsFile = ''; Match = "gb-ndst-$id"; Want = '*must be the -R forward spec*' },
        @{ Label = 'match_not_on_line'; ArgsFile = ''; Match = "127.0.0.1:1:127.0.0.1:$($o.GbdPort)"; Want = '*not an -R forward on the tunnel argument line*' }
    )
    foreach ($c in $cases) {
        $p = Start-Sup $o $c.Label -ArgsFile $c.ArgsFile -Match $c.Match
        if (-not $p.WaitForExit(60000)) { Fail "o4 $($c.Label): supervisor still running after 60 s" }
        else { $p.WaitForExit() }
        $err = Join-Path $o.Root "$($c.Label).err"
        $out = Join-Path $o.Root "$($c.Label).out"
        $text = ((@($err, $out) | Where-Object { Test-Path -LiteralPath $_ } | ForEach-Object { Get-Content -LiteralPath $_ -Raw }) -join ' ')
        # console error text wraps at the window width, even mid-word: compare with no whitespace
        $flat = Scrub (($text -replace '\s+', ' ').Trim())
        if ($flat.Length -gt 240) { $flat = $flat.Substring(0, 240) }
        Say "o4_$($c.Label)" ('exit={0} {1}' -f $p.ExitCode, $flat)
        if (($text -replace '\s', '') -notlike ($c.Want -replace '\s', '')) { Fail "o4 $($c.Label): no refusal like '$($c.Want)'" }
        [void](Expect-Counts $o "after_$($c.Label)" 0 0 0)
    }

    # ---- order 5: on a loopback bind, a stemd already listening on 0.0.0.0 is refused adoption, never
    # stopped, never doubled. Its command line is one the supervisor would otherwise adopt (this
    # stack's bin\stemd and --port), so only the listener check stands between it and "(adopted)".
    if ($SkipWideBind) {
        Say 'skipped' 'o5 (-SkipWideBind): it binds 0.0.0.0; NOT run, NOT a pass'
    } else {
        $o = New-Order 'o5'
        $wideStub = $stub.Replace("s.bind(('127.0.0.1', port))", "s.bind(('0.0.0.0', port))")
        if ($wideStub -eq $stub) { throw 'o5: the wide stub did not change the bind' }
        [IO.File]::WriteAllText((Join-Path $o.Bs 'bin\stemd'), $wideStub)
        $wide = Start-Process -FilePath $python -ArgumentList ('"' + (Join-Path $o.Bs 'bin\stemd') + '" --port ' +
            $o.StemdPort + ' gb-ndst-wide-' + $id) -WindowStyle Hidden -PassThru
        Say 'o5_wide_stemd_pid' $wide.Id
        $wideUp = Wait-Until { @([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
            Where-Object { $_.Port -eq $o.StemdPort -and $_.Address.ToString() -eq '0.0.0.0' }).Count -ge 1 } 20
        if (-not $wideUp) { Fail 'o5: the wide stub never listened on 0.0.0.0' }
        $s5 = Start-Sup $o 'solo' -NoTunnel
        Pause-InTime 25
        $k5 = Expect-Counts $o 'after_solo' 1 1 0
        if (($k5.stemd -join ',') -ne [string]$wide.Id) { Fail "o5: stemd pids are '$($k5.stemd -join ',')', want only the wide one $($wide.Id)" }
        if ($wide.HasExited) { Fail 'o5: the wide stemd was stopped' }
        Expect-Log $o $s5 'solo' ("*stemd: REFUSED adoption: running pid $($wide.Id) listens on 0.0.0.0:$($o.StemdPort) and the bind is loopback*")
        Expect-NoLog $o $s5 'solo' '*stemd: running pid * (adopted)*'
        Expect-NoLog $o $s5 'solo' '*stemd: started pid*'
        Expect-Alive $o $s5 'solo'
        foreach ($line in (Log-Lines $o $s5)) { Say 'o5_solo_log' (Scrub $line) }
    }

    # ---- order 6: the real stemd's daemon lock (a Global\ mutex, then the lock file) refuses a second daemon.
    # FENCED (review N1 on acce96e7): every variable that could lead a started stemd to live state, the live
    # bus or a live psmux server points into scratch or is unset, and Test-O6Fence must pass before any start.
    $realStemd = Join-Path (Split-Path -Parent $PSScriptRoot) 'brainstem\bin\stemd'
    $fenceVars = @('USERPROFILE', 'HOME', 'GB_STATE', 'FABRIC_STATE', 'CC_COCKPIT_STATE', 'STEM_CONTROL_PORT',
                   'COCKPIT_TMUX', 'GB_BUS', 'FABRIC_BUS', 'TMUX', 'TMUX_PANE', 'GB_TMUX')
    $saved6 = @{}
    foreach ($v in $fenceVars) { $saved6[$v] = [Environment]::GetEnvironmentVariable($v, 'Process') }
    try {
        if (-not (Test-Path -LiteralPath $realStemd)) { throw "o6: no real stemd at $(Scrub $realStemd)" }
        $fence = Join-Path $scratch 'o6\fence'
        $st6 = Join-Path $scratch 'o6\state'
        $want6 = @{
            USERPROFILE = (Join-Path $fence 'home'); HOME = (Join-Path $fence 'home')
            GB_STATE = (Join-Path $fence 'fabric'); FABRIC_STATE = (Join-Path $fence 'fabric')
            CC_COCKPIT_STATE = $st6; COCKPIT_TMUX = (Join-Path $fence 'no-tmux.cmd')
        }
        New-Item -ItemType Directory -Force -Path $want6.USERPROFILE, $want6.GB_STATE, $st6 | Out-Null
        foreach ($k in $want6.Keys) { [Environment]::SetEnvironmentVariable($k, $want6[$k], 'Process') }
        foreach ($k in @('GB_BUS', 'FABRIC_BUS', 'TMUX', 'TMUX_PANE', 'GB_TMUX')) {
            [Environment]::SetEnvironmentVariable($k, $null, 'Process')
        }
        $fenceWhy = Test-O6Fence $want6
        Say 'o6_fence' $(if ($fenceWhy) { 'NOT HELD: ' + $fenceWhy } else { 'held' })
        if ($fenceWhy) { throw "o6: NOT RUN: the fence does not hold: $fenceWhy" }
        $key6 = [IO.Path]::GetFullPath($st6).TrimEnd('\').ToLowerInvariant()
        $sha6 = [Security.Cryptography.SHA256]::Create()
        try {
            $key6 = (($sha6.ComputeHash([Text.Encoding]::UTF8.GetBytes($key6))[0..7] |
                ForEach-Object { $_.ToString('x2') }) -join '')
        } finally { $sha6.Dispose() }
        $mutex6 = 'Global\BrainstemStemd-' + $key6
        Say 'o6_mutex' $mutex6
        $port6 = Free-Port
        $env:STEM_CONTROL_PORT = [string](Free-Port)
        $holds = @(
            @{ Label = 'mutex'; Want = '*already running: another stemd holds the daemon lock*' + $mutex6 + '*' },
            @{ Label = 'file'; Want = '*already running: another stemd holds the daemon lock*stemd.daemon.lock is open exclusively elsewhere*' }
        )
        foreach ($c in $holds) {
            $m = $null; $f = $null; $sp = $null
            try {
                if ($c.Label -eq 'mutex') {
                    $made = $false
                    $m = New-Object System.Threading.Mutex($false, $mutex6, [ref]$made)
                    if (-not $m.WaitOne(0)) { throw 'o6: could not own the scratch mutex' }
                } else {
                    $f = [IO.File]::Open((Join-Path $st6 'stemd.daemon.lock'), [IO.FileMode]::OpenOrCreate,
                        [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
                }
                # re-checked at every start: nothing between the first check and here may have moved it
                $fenceWhy = Test-O6Fence $want6
                if ($fenceWhy) { throw "o6 $($c.Label): NOT RUN: the fence does not hold: $fenceWhy" }
                $out6 = Join-Path $scratch "o6\$($c.Label).out"
                $err6 = Join-Path $scratch "o6\$($c.Label).err"
                $sp = Start-Process -FilePath $python -ArgumentList ('-X utf8 "' + $realStemd + '" --port ' + $port6 +
                    ' --loopback-only --no-nudge --no-watch') -WindowStyle Hidden -PassThru -RedirectStandardOutput $out6 -RedirectStandardError $err6
                $null = $sp.Handle   # as in Start-Sup: without it ExitCode is $null, never 3
                Say "o6_$($c.Label)_stemd_pid" $sp.Id
                if (-not $sp.WaitForExit(60000)) {
                    Fail "o6 $($c.Label): the real stemd did not exit while the daemon lock was held"
                } else {
                    $sp.WaitForExit()
                    $text = if (Test-Path -LiteralPath $err6) { (Get-Content -LiteralPath $err6 -Raw) } else { '' }
                    $flat = Scrub ((([string]$text) -replace '\s+', ' ').Trim())
                    Say "o6_$($c.Label)" ('exit={0} {1}' -f $sp.ExitCode, $flat)
                    if ($sp.ExitCode -ne 3) { Fail "o6 $($c.Label): exit $($sp.ExitCode), want 3" }
                    if ($flat -notlike $c.Want) { Fail "o6 $($c.Label): no refusal like '$($c.Want)'" }
                }
                $on6 = @([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
                    Where-Object { $_.Port -eq $port6 }).Count
                if ($on6) { Fail "o6 $($c.Label): something listens on the refused stemd's port $port6" }
            } finally {
                if ($sp -and -not $sp.HasExited) { Kill-One $sp.Id }
                if ($m) { try { $m.ReleaseMutex() } catch { }; $m.Dispose() }
                if ($f) { $f.Dispose() }
            }
        }
    } finally {
        foreach ($v in $fenceVars) { [Environment]::SetEnvironmentVariable($v, $saved6[$v], 'Process') }
    }
} catch {
    Fail ('exception: ' + (Scrub ([string]$_)))
} finally {
    $left = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($id) -and $_.ProcessId -ne $PID })
    foreach ($p in $left) { & $taskkill /F /T /PID $p.ProcessId 2>&1 | Out-Null }
    Start-Sleep -Seconds 2
    $still = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($id) -and $_.ProcessId -ne $PID })
    Say 'scratch_processes_left' $still.Count
    if ($still.Count) { Fail "scratch processes left: $(($still | ForEach-Object { $_.ProcessId }) -join ',')" }
    Remove-Item -LiteralPath $scratch -Recurse -Force -ErrorAction SilentlyContinue
    $liveAfter = Live-Gbd
    Say 'live_gbd_after' ($liveAfter -join ',')
    if (-not (Same $liveBefore $liveAfter)) { Fail 'THE LIVE gbd PROCESSES CHANGED' }
}

if ($fails.Count) { Say 'verdict' ('FAIL ' + ($fails -join '; ')); exit 1 }
if ($SkipWideBind) { Say 'verdict' 'PASS (o5 SKIPPED by -SkipWideBind: the wide-bind refusal was NOT exercised)'; exit 0 }
Say 'verdict' 'PASS'
exit 0
