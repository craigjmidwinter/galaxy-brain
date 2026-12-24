<#
    ec2_windows_bootstrap.ps1 - make a fresh Windows box able to run tools\windows_gate.ps1.

    Runs as a STANDARD user: nothing here needs elevation. Idempotent: what is already there is left alone.
    Installs Python 3.12 (python.org's NuGet package, unpacked per user) and psmux (release zip, into
    %USERPROFILE%\.local\bin). Git is expected to be there already and is only verified. It installs no
    agent CLI and copies no credential.

    Every download is pinned: URL and sha256 are the constants below, and the hash is checked before the
    file is run or unpacked. There is no fallback to an unpinned source.

        powershell -NoProfile -ExecutionPolicy Bypass -File tools\ec2_windows_bootstrap.ps1

    Prints "OK <tool> <version>" or "MISSING <tool> (<why>)" for python, git and psmux; exit 1 if any is
    missing, else 0. Windows PowerShell 5.1 syntax only. PURE ASCII.
#>
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # 5.1's progress bar makes downloads many times slower

# python.org's own NuGet package, a plain zip: NO MSI. The per-user .exe installer cannot reach the Windows
# Installer service from a non-interactive session-0 logon such as ssh (measured on the EC2 gate box
# 2026-12-22: "MSI (c) Failed to connect to server. Error: 0x80070005", bootstrapper 0x80070641, exit 1601).
# The interpreter is tools\python.exe in the package. The nuget catalog publishes SHA512
# u9pNz2iKlCEbYtUJaKkbOPMF0LjR7NkCafdKhvigpPzrt8oWKgdTpHaR6z3wyWQAm9PYGUxv0Zr66NX9AeHMDw== ; the sha256 below
# is of the same file (checked on the gate box and on l2 independently).
$PythonVersion = '3.12.10'
$PythonUrl = 'https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg'
$PythonSha256 = '0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8'
# The release at github.com/marlocarlo/psmux, which now redirects to psmux/psmux. sha256 is the release
# asset's digest as GitHub publishes it, equal to the hash of the download.
$PsmuxVersion = '3.3.8'
$PsmuxUrl = 'https://github.com/psmux/psmux/releases/download/v3.3.8/psmux-v3.3.8-windows-x64.zip'
$PsmuxSha256 = '1ad127ba937194a890b933a73d9b023e297bd73dc742abd841bf159984c2effe'

$LocalBin = Join-Path $env:USERPROFILE '.local\bin'
$PythonDir = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312'
$PythonExe = Join-Path $PythonDir 'python.exe'
$PsmuxExe = Join-Path $LocalBin 'psmux.exe'

$why = @{}

function Get-Pinned($Url, $Sha256, $OutFile) {
    if ($Sha256 -notmatch '^[0-9a-f]{64}$') { throw 'hash not pinned' }
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing
    } catch { throw ('download failed: ' + $_.Exception.Message) }
    $got = (Get-FileHash -LiteralPath $OutFile -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($got -ne $Sha256) { throw ('sha256 mismatch: got ' + $got) }
}

# The first line an executable prints for its version arguments, or '' when it is absent or will not run.
function Get-VersionLine($Exe, $ArgList) {
    if (-not $Exe -or -not (Test-Path -LiteralPath $Exe)) { return '' }
    try { return [string](@(& $Exe @ArgList) | Select-Object -First 1) } catch { return '' }
}

function Get-PythonVersion($Exe) {
    return (Get-VersionLine $Exe @('-c', "import sys; print('%d.%d.%d' % sys.version_info[:3])")).Trim()
}

function Find-Git {
    $c = Get-Command git.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { return $c.Source }
    foreach ($root in @($env:ProgramFiles, (Join-Path $env:LOCALAPPDATA 'Programs'))) {
        $p = Join-Path $root 'Git\cmd\git.exe'
        if (Test-Path -LiteralPath $p) { return $p }
    }
    return $null
}

# Put the directories at the FRONT of the user PATH, then rebuild this process's PATH the way a new logon
# would. The value is read unexpanded and written REG_EXPAND_SZ, so %VAR% entries already there survive.
function Add-UserPath($Dirs) {
    $key = Get-Item -LiteralPath 'HKCU:\Environment'
    $old = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $keep = @($old -split ';' | Where-Object { $_ -and ($Dirs -notcontains $_.TrimEnd('\')) })
    $new = (@($Dirs) + $keep) -join ';'
    if ($new -ne $old) {
        Set-ItemProperty -LiteralPath 'HKCU:\Environment' -Name 'Path' -Value $new -Type ExpandString
        # deleting an absent user variable broadcasts the environment change to running programs
        [Environment]::SetEnvironmentVariable('GB_PATH_REFRESH', $null, 'User')
    }
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

$work = Join-Path $env:TEMP ('gb-bootstrap-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $work | Out-Null
try {
    # --- python ---
    try {
        if ((Get-PythonVersion $PythonExe) -notlike '3.12.*') {
            # Expand-Archive in 5.1 accepts only a .zip name, so the package is saved as one.
            $pkg = Join-Path $work ('python.' + $PythonVersion + '.zip')
            Get-Pinned $PythonUrl $PythonSha256 $pkg
            $unpacked = Join-Path $work 'python'
            Expand-Archive -LiteralPath $pkg -DestinationPath $unpacked
            $tools = Join-Path $unpacked 'tools'
            if (-not (Test-Path -LiteralPath (Join-Path $tools 'python.exe'))) { throw 'package holds no tools\python.exe' }
            New-Item -ItemType Directory -Path $PythonDir -Force | Out-Null
            Copy-Item -Path (Join-Path $tools '*') -Destination $PythonDir -Recurse -Force
            if ((Get-PythonVersion $PythonExe) -notlike '3.12.*') { throw ('unpacked ' + $PythonExe + ' does not run') }
        }
        # python.org ships no python3.exe, and brainstem's scripts and run-tests.sh call python3.
        $python3 = Join-Path $PythonDir 'python3.exe'
        if (-not (Test-Path -LiteralPath $python3)) { Copy-Item -LiteralPath $PythonExe -Destination $python3 }
    } catch { $why['python'] = $_.Exception.Message }

    # --- psmux ---
    try {
        if ((Get-VersionLine $PsmuxExe @('-V')) -notmatch [regex]::Escape($PsmuxVersion)) {
            $zip = Join-Path $work 'psmux.zip'
            Get-Pinned $PsmuxUrl $PsmuxSha256 $zip
            $unpacked = Join-Path $work 'psmux'
            Expand-Archive -LiteralPath $zip -DestinationPath $unpacked
            New-Item -ItemType Directory -Path $LocalBin -Force | Out-Null
            Copy-Item -Path (Join-Path $unpacked '*.exe') -Destination $LocalBin -Force
        }
    } catch { $why['psmux'] = $_.Exception.Message }
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}

# --- PATH ---
$git = Find-Git
$dirs = @($LocalBin, $PythonDir, (Join-Path $PythonDir 'Scripts'))
if ($git) { $dirs += (Split-Path -Parent $git) }
Add-UserPath $dirs

# --- verify what a command line now finds ---
$missing = 0
function Report($Tool, $Version, $Reason) {
    if ($Version) { Write-Output ("OK $Tool $Version") }
    else {
        $script:missing++
        if ($Reason) { Write-Output ("MISSING $Tool ($Reason)") } else { Write-Output ("MISSING $Tool") }
    }
}

$found = @{}
foreach ($n in @('python.exe', 'python3.exe')) {
    $c = Get-Command $n -ErrorAction SilentlyContinue | Select-Object -First 1
    $found[$n] = if ($c) { Get-PythonVersion $c.Source } else { '' }
}
$pyOk = ''
if ($found['python.exe'] -like '3.12.*' -and $found['python3.exe'] -like '3.12.*') { $pyOk = $found['python.exe'] }
elseif (-not $why['python']) {
    $why['python'] = "PATH gives python=$($found['python.exe']) python3=$($found['python3.exe']), need 3.12"
}
Report 'python' $pyOk $why['python']

$gitVersion = (Get-VersionLine $git @('--version')) -replace '^git version\s*', ''
Report 'git' $gitVersion $why['git']

$mux = Get-VersionLine $PsmuxExe @('-V')
$muxOk = if ($mux -match [regex]::Escape($PsmuxVersion)) { $PsmuxVersion } else { '' }
if (-not $muxOk -and -not $why['psmux']) { $why['psmux'] = "$PsmuxExe -V printed '$mux'" }
Report 'psmux' $muxOk $why['psmux']

if ($missing) { exit 1 }
exit 0
