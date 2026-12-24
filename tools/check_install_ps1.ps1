<#
    check_install_ps1.ps1 - the three native Windows installers, tested on Windows (tier 0, row 2).

    Git Bash running the POSIX install.sh is not a supported Windows path, so brainstem's
    run-tests.sh skips the install.sh entries on Windows and this script tests what Windows users
    actually run instead. Each installer runs in a child Windows PowerShell whose profile is a
    fresh scratch directory (USERPROFILE, HOME, GB_STATE, FABRIC_STATE, CC_COCKPIT_STATE all inside
    it), so nothing touches the runner's real profile. It needs python.exe on PATH, as the installers
    do. Windows PowerShell 5.1 syntax only. PURE ASCII, like the installers.

        powershell -NoProfile -ExecutionPolicy Bypass -File tools\check_install_ps1.ps1

    Exit 0 when every check passes, 1 otherwise; one PASS/FAIL line per check.
#>
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Version = (Get-Content -LiteralPath (Join-Path $Root 'VERSION') -TotalCount 1).Trim()
$script:pass = 0
$script:fail = 0
function Ok($m)  { $script:pass++; Write-Host "  PASS  $m" }
function Bad($m) { $script:fail++; Write-Host "  FAIL  $m" }
function Check($cond, $m) { if ($cond) { Ok $m } else { Bad $m } }

function New-Scratch {
    $t = Join-Path ([IO.Path]::GetTempPath()) ('ps1-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $t | Out-Null
    return $t
}

# Run one installer in a child powershell with the scratch profile. Returns @(exitcode, output).
function Invoke-Installer([string] $ScriptPath, [string[]] $ArgList, [string] $Scratch) {
    $saved = @{}
    $vars = @{
        USERPROFILE = $Scratch; HOME = $Scratch
        HOMEDRIVE = (Split-Path -Qualifier $Scratch); HOMEPATH = (Split-Path -NoQualifier $Scratch)
        GB_STATE = (Join-Path $Scratch '.fabric'); FABRIC_STATE = (Join-Path $Scratch '.fabric')
        CC_COCKPIT_STATE = (Join-Path $Scratch '.cockpit')
    }
    foreach ($k in $vars.Keys) {
        $saved[$k] = [Environment]::GetEnvironmentVariable($k, 'Process')
        [Environment]::SetEnvironmentVariable($k, $vars[$k], 'Process')
    }
    # Windows PowerShell 5.1 turns a native command's redirected stderr into a terminating error
    # under 'Stop'; a refusal or a warning must be captured, not thrown.
    $eap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ScriptPath @ArgList 2>&1 | Out-String
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $eap
        foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k], 'Process') }
    }
    return @($code, $out)
}

Write-Host "native install.ps1 checks (VERSION $Version)"

# 1. brainstem: one .cmd shim per Python command, and a shim that runs
$p = New-Scratch
try {
    $r = Invoke-Installer (Join-Path $Root 'brainstem\install.ps1') @() $p
    Check ($r[0] -eq 0) "brainstem install.ps1 exits 0"
    $bin = Join-Path $p '.local\bin'
    $shim = Join-Path $bin 'stem-status.cmd'
    Check (Test-Path -LiteralPath $shim) "brainstem: stem-status.cmd written to the profile's .local\bin"
    $count = @(Get-ChildItem -LiteralPath $bin -Filter '*.cmd' -ErrorAction SilentlyContinue).Count
    Check ($count -ge 20) "brainstem: a shim per Python command ($count)"
    if (Test-Path -LiteralPath $shim) {
        $body = Get-Content -LiteralPath $shim -Raw
        Check ($body -match 'brainstem\\bin\\stem-status') "brainstem: the shim points at this checkout's bin\stem-status"
        $ErrorActionPreference = 'Continue'
        & cmd.exe /c "`"$shim`" --help" 2>&1 | Out-Null
        $ErrorActionPreference = 'Stop'
        Check ($LASTEXITCODE -eq 0) "brainstem: stem-status.cmd --help runs (rc $LASTEXITCODE)"
    }
} finally { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue }

# 1b. brainstem: the installer installs the Claude Code hooks; a second run changes nothing
$hasMux = [bool]((Get-Command tmux.exe -ErrorAction SilentlyContinue) -or (Get-Command psmux.exe -ErrorAction SilentlyContinue))
if (-not $hasMux) {
    $packages = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    $hasMux = [bool](Get-ChildItem -Path $packages -Filter 'marlocarlo.psmux_*' -Directory -ErrorAction SilentlyContinue |
        Where-Object { (Test-Path -LiteralPath (Join-Path $_.FullName 'tmux.exe')) -or
                       (Test-Path -LiteralPath (Join-Path $_.FullName 'psmux.exe')) })
}
$p = New-Scratch
try {
    $brainstem = Join-Path $Root 'brainstem\install.ps1'
    $settings = Join-Path $p '.claude\settings.json'
    $r = Invoke-Installer $brainstem @() $p
    Check ($r[0] -eq 0) "brainstem install.ps1 with hooks exits 0"
    if ($hasMux) {
        Check (Test-Path -LiteralPath $settings) "brainstem: settings.json written in the scratch profile"
        if (Test-Path -LiteralPath $settings) {
            $hooks = (Get-Content -LiteralPath $settings -Raw | ConvertFrom-Json).hooks
            foreach ($event in @('UserPromptSubmit', 'Notification', 'Stop', 'SessionStart', 'PreToolUse')) {
                $commands = @($hooks.$event | ForEach-Object { $_.hooks } | ForEach-Object { $_.command })
                Check (($commands -join ' ') -match 'brainstem/bin/stem-hook') "brainstem: settings.json has the $event hook"
            }
            $before = [Convert]::ToBase64String([IO.File]::ReadAllBytes($settings))
            $r = Invoke-Installer $brainstem @() $p
            Check ($r[0] -eq 0) "brainstem install.ps1 a second time exits 0"
            $after = [Convert]::ToBase64String([IO.File]::ReadAllBytes($settings))
            Check ($after -ceq $before) "brainstem: settings.json is byte-identical after a second install"
        } else { Write-Host $r[1] }
    } else {
        Check ($r[1] -match 'hooks: skipped \(psmux not found\)') "brainstem: without psmux the hooks are skipped by name"
        Check (-not (Test-Path -LiteralPath $settings)) "brainstem: without psmux no settings.json"
    }
} finally { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue }

$p = New-Scratch
try {
    $r = Invoke-Installer (Join-Path $Root 'brainstem\install.ps1') @('-NoHooks') $p
    Check ($r[0] -eq 0) "brainstem install.ps1 -NoHooks exits 0"
    Check (-not (Test-Path -LiteralPath (Join-Path $p '.claude\settings.json'))) "brainstem: -NoHooks writes no settings.json"
} finally { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue }

# 2. galaxy-brain: code + gbd/gb shims under -Prefix, a protected state dir, -Uninstall removes the shims
$p = New-Scratch
try {
    $prefix = Join-Path $p '.local'
    $state = Join-Path $p '.fabric'
    $gbInstall = Join-Path $Root 'galaxy-brain\install\install.ps1'
    $r = Invoke-Installer $gbInstall @('-Prefix', $prefix, '-State', $state, '-NoPreflight') $p
    Check ($r[0] -eq 0) "galaxy-brain install.ps1 exits 0"
    if ($r[0] -ne 0) { Write-Host $r[1] }
    $gb = Join-Path $prefix 'bin\gb.cmd'
    Check (Test-Path -LiteralPath (Join-Path $prefix 'bin\gbd.cmd')) "galaxy-brain: gbd.cmd written"
    Check (Test-Path -LiteralPath $gb) "galaxy-brain: gb.cmd written"
    if (Test-Path -LiteralPath $gb) {
        $ErrorActionPreference = 'Continue'
        $v = (& cmd.exe /c "`"$gb`" --version" 2>&1 | Out-String)
        $ErrorActionPreference = 'Stop'
        Check ($v -match [regex]::Escape($Version)) "galaxy-brain: gb.cmd --version reports $Version"
    }
    # the state dir (fresh, so every ACE inherited) is still readable by its owner, with trusted ACEs only
    Check (Test-Path -LiteralPath $state) "galaxy-brain: the state dir exists"
    $readable = $true
    try { Get-ChildItem -LiteralPath $state -Force | Out-Null } catch { $readable = $false }
    Check $readable "galaxy-brain: the protected state dir is still readable by its owner (row 6)"
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($me, 'S-1-5-18', 'S-1-5-32-544')
    $others = @((Get-Acl -LiteralPath $state).Access | ForEach-Object {
        $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
    } | Where-Object { $trusted -notcontains $_ })
    Check ($others.Count -eq 0) "galaxy-brain: the state dir ACL holds only this user, SYSTEM and Administrators"
    $r = Invoke-Installer $gbInstall @('-Prefix', $prefix, '-State', $state, '-Uninstall') $p
    Check ($r[0] -eq 0) "galaxy-brain install.ps1 -Uninstall exits 0"
    Check (-not (Test-Path -LiteralPath $gb)) "galaxy-brain: -Uninstall removed gb.cmd"
    Check (Test-Path -LiteralPath $state) "galaxy-brain: -Uninstall left the state dir alone"
} finally { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue }

# 3. minds-eye: eye.cmd + perch.cmd with psmux; without it, a clean refusal that writes nothing
$p = New-Scratch
try {
    $hasPsmux = (Get-Command tmux.exe -ErrorAction SilentlyContinue) -or (Get-Command psmux.exe -ErrorAction SilentlyContinue)
    $r = Invoke-Installer (Join-Path $Root 'minds-eye\install.ps1') @() $p
    $eye = Join-Path $p '.local\bin\eye.cmd'
    if ($hasPsmux) {
        Check ($r[0] -eq 0) "minds-eye install.ps1 exits 0 (psmux present)"
        Check (Test-Path -LiteralPath $eye) "minds-eye: eye.cmd written"
        Check (Test-Path -LiteralPath (Join-Path $p '.local\bin\perch.cmd')) "minds-eye: perch.cmd written"
    } else {
        Check ($r[0] -ne 0) "minds-eye install.ps1 refuses without psmux (rc $($r[0]))"
        Check ($r[1] -match 'psmux is required') "minds-eye: the refusal names psmux and how to install it"
        Check (-not (Test-Path -LiteralPath $eye)) "minds-eye: no eye.cmd written without psmux"
    }
} finally { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue }

Write-Host ""
Write-Host "$($script:pass) passed, $($script:fail) failed"
if ($script:fail -gt 0) { exit 1 }
exit 0
