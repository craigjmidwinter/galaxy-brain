<#
    install.ps1 - Galaxy Brain on native Windows.

    PURE ASCII, DELIBERATELY. Not one byte above 0x7F in this file, while install.sh
    has dozens. A Windows console still runs a legacy code page in plenty of setups,
    and a UTF-8 em dash in a refusal message renders as mojibake exactly when someone
    is reading an error. It also keeps docs/ERRORS.md's quotes greppable against what
    was really printed. Do not paste punctuation in from install.sh; a test enforces
    this.

    ###################################################################################
    #  MEASURED ON NATIVE WINDOWS 2026-09-13.                                         #
    #                                                                                 #
    #  Installation, psmux interactive sessions, gbd jobs, process-tree              #
    #  cancellation, supervised restart/adoption, and a real Codex artifact job       #
    #  have run successfully on a Windows host without WSL. Brainstem's Windows           #
    #  selftest and the guarded LAN web control surface also pass.                    #
    #                                                                                 #
    #  This base installer still only lays down code and shims. The companion          #
    #  install-windows-stack.ps1 registers the limited interactive-user Scheduled     #
    #  Task that supervises gbd and stemd alongside persistent psmux sessions.         #
    #  Keeping registration explicit means reinstalling code cannot silently replace  #
    #  an operator's running supervision policy.                                      #
    ###################################################################################

    What this installs:
      - the galaxybrain package to  $HOME\.local\lib\galaxybrain
      - .cmd shims for gbd / gb in  $HOME\.local\bin
      - nothing else. No service, no scheduled task, no auto-start.

    Native Windows platform choices:

      sessions     psmux provides tmux-compatible persistent sessions on Windows.
                   The same session, pane, popup, and provenance model runs everywhere.

      supervision  no launchd, no systemd --user. `install-windows-stack.ps1` registers
                   an at-logon Scheduled Task in the interactive user's session. Its
                   single-instance supervisor adopts existing daemon children and keeps
                   the exact conductor identity instead of recreating it. A Windows
                   SERVICE is deliberately not used: it has no interactive console, and
                   no console means no CTRL_BREAK graceful cancellation stage
                   (CONTRACT 17.1).

      symlinks     creating a symlink on Windows needs Developer Mode or an elevated
                   shell. install.sh symlinks; this writes .cmd shims instead. Same
                   effect, different mechanism, one code copy.

    Requirements: PowerShell 5.1+ and python 3.8+ on PATH. This script installs neither,
    and it never installs tailscale - joining a tailnet needs an auth key and that key is
    the operator's (see docs/INSTALL.md).

    Usage:
      powershell -ExecutionPolicy Bypass -File install\install.ps1
      powershell -ExecutionPolicy Bypass -File install\install.ps1 -Uninstall
#>

#Requires -Version 5.1

[CmdletBinding()]
param(
    # Install root for code and shims. Mirrors install.sh's --prefix so the two platforms
    # describe themselves the same way in docs.
    [string] $Prefix = (Join-Path $HOME '.local'),

    # State directory. Same resolution order as galaxybrain.state_home():
    # $env:GB_STATE, else $env:FABRIC_STATE, else ~/.fabric.
    [string] $State = $(if ($env:GB_STATE) { $env:GB_STATE } elseif ($env:FABRIC_STATE) { $env:FABRIC_STATE } else { Join-Path $HOME '.fabric' }),

    # Python interpreter to record. Detected when omitted.
    [string] $Python = '',

    [switch] $NoPreflight,

    # Removes code and shims. NEVER removes state.
    [switch] $Uninstall
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$LibDir = Join-Path $Prefix 'lib\galaxybrain'
$BinDir = Join-Path $Prefix 'bin'
$RequiredBins = @('gbd', 'gb', 'fab')
$OptionalBins = @('gb-mcp')

function Write-Step { param([string] $Text) Write-Host ''; Write-Host "== $Text" }
function Write-Ok   { param([string] $Text) Write-Host "ok   $Text" }
function Write-Warn { param([string] $Text) Write-Warning $Text }

function Protect-StateDirectory {
    # Grant FIRST, then strip inheritance (Windows tier 0, row 6): stripping first left a state dir
    # whose ACEs were all inherited with an EMPTY DACL, the owner locked out and this installer
    # aborted. An orphaned SID cannot be removed by icacls /remove (1332), so then the ACL is reset
    # and granted again. Every path ends by reading the ACL back. Same rule as
    # galaxybrain/proc.py restrict_windows_acl.
    param([Parameter(Mandatory=$true)][string] $Path)
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($me, 'S-1-5-18', 'S-1-5-32-544')
    $grant = {
        & icacls.exe $Path '/grant:r' ("*" + $me + ':(OI)(CI)(F)') `
            '*S-1-5-18:(OI)(CI)(F)' '*S-1-5-32-544:(OI)(CI)(F)' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "could not protect Windows state ACL: $Path" }
        & icacls.exe $Path '/inheritance:r' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "could not remove ACL inheritance: $Path" }
    }
    $untrusted = {
        @((Get-Acl -LiteralPath $Path).Access | ForEach-Object {
            $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        } | Where-Object { $trusted -notcontains $_ })
    }
    & $grant
    $stuck = $false
    foreach ($sid in (& $untrusted)) {
        & icacls.exe $Path '/remove' ("*" + $sid) | Out-Null
        if ($LASTEXITCODE -ne 0) { $stuck = $true }
    }
    if ($stuck) {
        & icacls.exe $Path '/reset' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "could not reset the ACL to drop an orphaned SID: $Path" }
        & $grant
    }
    if (@(& $untrusted).Count -ne 0) { throw "an untrusted ACL entry remains: $Path" }
}

Write-Host 'install.ps1 - native Windows runner with psmux interactive sessions.'

# The source tree: this script lives in <root>\install\.
$Src = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
if (-not (Test-Path (Join-Path $Src 'galaxybrain\__init__.py'))) {
    throw "$Src does not look like a Galaxy Brain checkout (no galaxybrain\__init__.py)"
}

# ---------------------------------------------------------------------------
# uninstall - first, so a machine whose python is the problem can still undo this
# ---------------------------------------------------------------------------

if ($Uninstall) {
    Write-Step 'uninstalling'
    Write-Host 'State is NOT touched.'

    foreach ($b in ($RequiredBins + $OptionalBins)) {
        $shim = Join-Path $BinDir "$b.cmd"
        if (Test-Path $shim) {
            # Only remove a shim we generated. The marker is the same string install.sh
            # uses for its fallback wrappers, and for the same reason: never delete a
            # stranger's file that happens to share a name.
            if ((Get-Content -LiteralPath $shim -Raw) -match 'generated by install\.ps1') {
                Remove-Item -LiteralPath $shim -Force
                Write-Ok "removed $shim"
            } else {
                Write-Warn "left in place (not generated by us): $shim"
            }
        }
    }

    if ((Test-Path $LibDir) -and -not (Get-Item -LiteralPath $LibDir).LinkType) {
        Remove-Item -LiteralPath $LibDir -Recurse -Force
        Write-Ok "removed $LibDir"
    } else {
        Write-Host "no installed code at $LibDir"
    }

    Write-Host ''
    Write-Host "Deliberately kept, at ${State}:"
    Write-Host '  peer\            this machine identity (key, pub, fingerprint)'
    Write-Host '  token            the bearer token'
    Write-Host '  admitted-peers   operator-edited admissions (C-6)'
    Write-Host '  runners          operator-verified inventory (D-20)'
    Write-Host '  runner.env       third-party credentials (C-5)'
    Write-Host '  jobs\            claims, done records, logs, worktrees'
    Write-Host '  federation\, peers\   cursors'
    Write-Host ''
    Write-Host 'Uninstall removes code and shims. It does not remove identity, credentials,'
    Write-Host "or job history, and there is no flag that makes it. Remove $State by hand if"
    Write-Host 'you mean it.'
    exit 0
}

# ---------------------------------------------------------------------------
# python - floor 3.8, because host-a is 3.8.10 and the package is written to it
# ---------------------------------------------------------------------------

Write-Step 'checking python'

if (-not $Python) {
    foreach ($c in @('python', 'python3', 'py')) {
        $found = Get-Command $c -ErrorAction SilentlyContinue
        if ($found) { $Python = $found.Source; break }
    }
}
if (-not $Python) {
    throw @'
no python on PATH.
  Galaxy Brain is stdlib-only and needs python 3.8 or newer (CONTRACT section 0.1).
  Install python yourself. This script does not download anything.
  Note: a Microsoft Store python stub named `python.exe` that opens the Store when run
  is a known Windows trap; if that happens, install a real python and pass -Python.
'@
}

# NOTE: no embedded double-quotes in this -c argument. PowerShell 5.1 mangles embedded
# double-quotes when it builds the argv for a native exe, so `print("%d.%d.%d" % ...)`
# reached python as `print(%d.%d.%d % ...)` and raised SyntaxError, leaving $verText blank.
# `sys.version.split()[0]` needs no quotes and no % and passes through clean.
$verText = (& $Python -c 'import sys; print(sys.version.split()[0])').Trim()
& $Python -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 8) else 1)'
if ($LASTEXITCODE -ne 0) {
    throw @"
python at $Python is $verText; Galaxy Brain requires 3.8 or newer.
  3.8 is the floor because it is what the oldest runner measured actually runs (3.8.10), and
  every module is written to 3.8 syntax. On 3.7 the failure would be an ImportError
  inside a daemon rather than a line here. Install a newer python and pass -Python.
"@
}
Write-Ok "$Python is $verText (floor is 3.8)"

foreach ($b in $RequiredBins) {
    if (-not (Test-Path (Join-Path $Src "bin\$b"))) {
        throw "missing $Src\bin\$b - this checkout is incomplete"
    }
}

# ---------------------------------------------------------------------------
# Interactive substrate. psmux supplies the tmux protocol natively on Windows.
# ---------------------------------------------------------------------------

Write-Step 'sessions'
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
$PsmuxPath = if ($psmux.PSObject.Properties['Source']) { $psmux.Source } else { $psmux.FullName }
Write-Ok "psmux found at $PsmuxPath"

# ---------------------------------------------------------------------------
# state directory
# ---------------------------------------------------------------------------

Write-Step 'state directory'
if (-not (Test-Path $State)) {
    New-Item -ItemType Directory -Path $State -Force | Out-Null
    Write-Ok "created $State"
} else {
    Write-Ok "$State exists (contents untouched)"
}
Protect-StateDirectory -Path $State
Write-Ok "$State ACL is explicit: current user, SYSTEM, and Administrators"

# ONE BUS FROM THE FIRST EVENT (Windows rows 10 and 15). With the default state dir,
# galaxybrain's bus_path() writes the cockpit's events.jsonl whenever the cockpit directory
# exists, and ~/.fabric's otherwise, and it decides per call. A gbd installed here before
# anything made that directory wrote ~/.fabric\events.jsonl and then moved, mid-run, the
# moment a brainstem tool or the stack installer created it. So it exists before gbd starts,
# exactly as windows-stack-supervisor.ps1 makes it, with the same ACL.
$defaultState = Join-Path $HOME '.fabric'
if ([IO.Path]::GetFullPath($State).TrimEnd('\') -ieq [IO.Path]::GetFullPath($defaultState).TrimEnd('\')) {
    $Cockpit = if ($env:CC_COCKPIT_STATE) { $env:CC_COCKPIT_STATE } else { Join-Path $HOME '.cockpit' }
    if (-not (Test-Path $Cockpit)) {
        New-Item -ItemType Directory -Path $Cockpit -Force | Out-Null
        Write-Ok "created $Cockpit (the bus lives here from the first event)"
    } else {
        Write-Ok "$Cockpit exists (contents untouched)"
    }
    Protect-StateDirectory -Path $Cockpit
} else {
    Write-Ok "custom state dir: the bus stays inside $State"
}

# ---------------------------------------------------------------------------
# copy the code
# ---------------------------------------------------------------------------

Write-Step "installing code to $LibDir"

# Staged swap, same reasoning as install.sh: copying over the top leaves modules that were
# deleted upstream, and removing first leaves nothing behind if the copy fails.
$stage = "$LibDir.new"
$old   = "$LibDir.old"
foreach ($p in @($stage, $old)) {
    if (Test-Path $p) { Remove-Item -LiteralPath $p -Recurse -Force }
}
New-Item -ItemType Directory -Path $stage -Force | Out-Null

Copy-Item -Path (Join-Path $Src 'galaxybrain') -Destination (Join-Path $stage 'galaxybrain') -Recurse
Copy-Item -Path (Join-Path $Src 'bin')         -Destination (Join-Path $stage 'bin')         -Recurse
foreach ($d in @('docs', 'install')) {
    $p = Join-Path $Src $d
    if (Test-Path $p) { Copy-Item -Path $p -Destination (Join-Path $stage $d) -Recurse }
}
foreach ($f in @('README.md', 'PLAN.md', 'PROPOSALS-OQ1-3.md', 'OPEN-QUESTIONS.md')) {
    $p = Join-Path $Src $f
    if (Test-Path $p) { Copy-Item -LiteralPath $p -Destination (Join-Path $stage $f) }
}

# Never ship bytecode compiled by another interpreter version.
Get-ChildItem -LiteralPath $stage -Recurse -Force -Directory -Filter '__pycache__' |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
Get-ChildItem -LiteralPath $stage -Recurse -Force -File -Filter '*.pyc' |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }

if (Test-Path $LibDir) {
    Move-Item -LiteralPath $LibDir -Destination $old
    Move-Item -LiteralPath $stage  -Destination $LibDir
    Remove-Item -LiteralPath $old -Recurse -Force
    Write-Ok "replaced $LibDir"
} else {
    Move-Item -LiteralPath $stage -Destination $LibDir
    Write-Ok "installed $LibDir"
}

# ---------------------------------------------------------------------------
# shims
# ---------------------------------------------------------------------------

Write-Step "writing shims into $BinDir"
New-Item -ItemType Directory -Path $BinDir -Force | Out-Null

foreach ($b in ($RequiredBins + $OptionalBins)) {
    $target = Join-Path $LibDir "bin\$b"
    if (-not (Test-Path $target)) { continue }
    $shim = Join-Path $BinDir "$b.cmd"
    if ((Test-Path $shim) -and -not ((Get-Content -LiteralPath $shim -Raw) -match 'generated by install\.ps1')) {
        Write-Warn "left in place (not generated by us): $shim"
        continue
    }
    # PYTHONPATH is set explicitly rather than relying on the entry point resolving its own
    # location: bin/gbd and bin/gb are written for POSIX and their path handling on
    # Windows is exactly what OPEN-QUESTIONS #9 flags as unverified. Being explicit here
    # removes one variable from a path that already has too many.
    $lines = @(
        '@echo off',
        'rem generated by install.ps1 - Galaxy Brain native Windows entry point',
        'set "PYTHONUTF8=1"',
        'set "GB_SESSION_BACKEND=tmux"',
        "set ""GB_TMUX=$PsmuxPath""",
        "set ""PYTHONPATH=$LibDir;%PYTHONPATH%""",
        "set ""GB_STATE=$State""",
        "`"$Python`" `"$target`" %*"
    )
    Set-Content -LiteralPath $shim -Value $lines -Encoding ASCII
    Write-Ok "$shim -> $Python $target"
}

# ---------------------------------------------------------------------------
# PATH
# ---------------------------------------------------------------------------

Write-Step 'PATH'
if (($env:PATH -split ';') -contains $BinDir) {
    Write-Ok "$BinDir is on PATH"
} else {
    # No backticks in this string: a backtick is PowerShell's escape character inside a
    # double-quoted string, so "`gb`" would silently become a form feed.
    Write-Warn "$BinDir is NOT on PATH. gbd and gb will not be found by name.
     Add it for your user (affects new shells, not this one):
       [Environment]::SetEnvironmentVariable('PATH', ""`$env:PATH;$BinDir"", 'User')
     This script does not edit your PATH for you."
}

# ---------------------------------------------------------------------------
# supervision: a separate, explicit step (install-service.ps1)
# ---------------------------------------------------------------------------

Write-Step 'service'
Write-Host 'This script installs NO supervision; laying down code and starting it remain explicit.'
Write-Host 'To supervise gbd and stemd alongside persistent psmux sessions:'
Write-Host "  powershell -ExecutionPolicy Bypass -File $(Join-Path $Src 'install\install-windows-stack.ps1')"
Write-Host 'Or start the daemon by hand, in a console you can read:'
Write-Host "  $(Join-Path $BinDir 'gbd.cmd')"
Write-Host "Daemon log on the other two targets is $State\gbd.log; started by hand here the"
Write-Host 'console IS the log unless you redirect it yourself (the stack supervisor writes gbd.log).'
Write-Host ''
Write-Host 'AND THE CONSOLE IS NOT AN ACCIDENT. Cancelling a job gracefully on Windows means'
Write-Host 'CTRL_BREAK_EVENT (CONTRACT 17.1), which is GenerateConsoleCtrlEvent, which delivers'
Write-Host 'only within the CALLER''S console. A daemon with no console cannot do stage 1 at'
Write-Host 'all: every cancel becomes taskkill /T /F with no chance for the agent to flush its'
Write-Host 'log. The runner records which stage ended each job in job-cancelled, so if you see'
Write-Host 'kill_stage=forceful on every single cancel, this is why. Read the design note in'
Write-Host 'this script before choosing a supervisor.'

<#
    SERVICE INSTALLATION: A DESIGN NOTE, DELIBERATELY NOT CODE.
    ==========================================================
    W17 was asked to ship an `install.ps1` path that installs `gbd` as a Windows service
    "only if it can be done without guessing at behaviour that cannot be tested". It cannot,
    and the reason is not timidity - it is a finding, and it changes the recommendation:

    A Windows SERVICE runs in session 0 with NO CONSOLE. `GenerateConsoleCtrlEvent` - which is
    what `os.kill(pid, CTRL_BREAK_EVENT)` calls, and the only graceful cancellation win32 has
    (CONTRACT 17.1) - delivers to a process group *within the caller's console*. A daemon with
    no console therefore has no stage 1. Installing gbd as a service silently downgrades
    every cancellation and every timeout on that machine to `TerminateProcess` of the tree:
    unblockable, no flush, and the job log truncated at whatever the agent had written. The
    log is the only record of what the agent was doing, so this is a real loss, not a nicety.

    That makes the two candidates NOT equivalent:

      (a) SCHEDULED TASK, at logon, as the interactive user. Runs inside a user session, so
          the daemon has (or can have) a console and CTRL_BREAK works. This is the recommended
          shape. Untested sketch, to be run BY HAND on the box first and only then wrapped in
          a script:

            $action  = New-ScheduledTaskAction -Execute "$BinDir\gbd.cmd"
            $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
            $set     = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
                         -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 `
                         -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
            Register-ScheduledTask -TaskName 'gbd' -Action $action -Trigger $trigger `
                         -Settings $set -RunLevel Limited

          Open questions that must be ANSWERED ON THE BOX, not guessed:
            - does the task get a console at all, or does Task Scheduler run it windowless?
              (If windowless means no console, stage 1 is dead here too and this option loses
              its only advantage over (b). The test is: start a job, cancel it, read
              `kill_stage` out of `job-cancelled`. That field exists for this question.)
            - does `-ExecutionTimeLimit 0` really mean "no limit" on this Windows build?
            - what does a half-registered task look like after a failed Register, and can it
              be removed without an elevated shell? (An unremovable half-state on a machine
              reachable only by RDP is the failure mode that made this a note.)

      (b) A REAL SERVICE via `sc.exe create` or NSSM. Survives logoff and starts before any
          user logs in, which is genuinely better for an unattended runner - at the cost of
          stage 1 above, plus a python process is not a service binary (it never answers the
          SCM, so `sc start` reports 1053 "did not respond in a timely fashion" unless it is
          wrapped in something that does). Both facts are why this is not a two-line addition.
          If (b) is chosen anyway, the honest thing is to say in the install output that
          cancellation is forceful-only on this machine.

      (c) A third option, if (a) proves windowless: have `gbd` allocate its own console
          (`kernel32!AllocConsole` via `ctypes`) at startup on win32. That would make stage 1
          work under any supervisor. It is not written because untested `ctypes` in the
          cancellation path is exactly the trade CONTRACT 17 tells us not to make, and because
          it cannot be exercised from the machine this was authored on.

    NOTHING ABOVE HAS BEEN RUN. It is written down so the first session on the box is a
    verification session rather than a design session.
#>

# ---------------------------------------------------------------------------
# preflight
# ---------------------------------------------------------------------------

if (-not $NoPreflight) {
    Write-Step 'gb preflight'
    Write-Host 'Expect it to report psmux as the native interactive session backend.'
    Write-Host ''
    $pf = Join-Path $BinDir 'gb.cmd'
    if (Test-Path $pf) {
        & $pf preflight --fresh-install
        if ($LASTEXITCODE -ne 0) {
            Write-Host ''
            Write-Host "Install completed. Preflight exited $LASTEXITCODE - read its lines"
            Write-Host 'above; each failing one names the human action.'
        }
    } else {
        Write-Warn "no $pf to run"
    }
} else {
    Write-Step 'gb preflight'
    Write-Host 'skipped (-NoPreflight). Run it before starting the daemon: gb preflight'
}

Write-Host ''
Write-Host '== installed (native Windows)'
Write-Host "  code     $LibDir"
Write-Host "  shims    $BinDir\gbd.cmd, $BinDir\gb.cmd"
Write-Host "  state    $State (explicit current-user/SYSTEM/Administrators ACL)"
Write-Host "  python   $Python ($verText)"
Write-Host '  service  none, by design'
Write-Host "  sessions psmux ($PsmuxPath)"
Write-Host ''
Write-Host '== not done for you, on purpose'
Write-Host '  tailnet     `tailscale up` needs an auth key. That key is the operator''s.'
Write-Host "  admission   appending a fingerprint to $State\admitted-peers is C-6."
Write-Host "  credentials $State\runner.env is C-5. The first proof needs only agent auth."
Write-Host "  conductor   ``gb conductor set --name <c> --host <addr> --token-stdin`` writes"
Write-Host "              $State\conductor.json - whose bus this runner pulls (CONTRACT 16.22)."
Write-Host '              It carries the conductor''s bearer token, so it is pasted, not installed.'
Write-Host '  start       the daemon. Read preflight first.'
exit 0
