<#
    install-service.ps1 - RETIRED. It registered a gbd-only Scheduled Task; the native stack
    (install-windows-stack.ps1) is the one supervision installer now.

    Without arguments it says so and exits 2. -Uninstall still removes what an earlier release
    of this script left: the 'gbd' task, its launcher, its gbd process and its firewall rule
    (removing the rule needs an elevated PowerShell).

    Usage:
      powershell -ExecutionPolicy Bypass -File install\install-service.ps1 -Uninstall
#>
# No [CmdletBinding()]: an old command line with -Bind or -Port must reach the message.
param(
    [switch] $Uninstall
)
$ErrorActionPreference = 'Stop'

if (-not $Uninstall) {
    Write-Host 'install-service.ps1 is retired: use install-windows-stack.ps1'
    exit 2
}

$taskName = 'gbd'
$fwName   = 'agent-fabric fabricd (LAN)'
Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
Get-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue |
    Remove-NetFirewallRule -ErrorAction SilentlyContinue
Remove-Item -LiteralPath (Join-Path $env:ProgramData 'agent-fabric\gbd-launch.cmd') `
    -Force -ErrorAction SilentlyContinue
# Only the gbd the old launcher started (the installed copy): the native stack's runs from a checkout.
$entry = Join-Path $HOME '.local\lib\galaxybrain\bin\gbd'
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { ([string]$_.CommandLine).Contains($entry) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
if (Get-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue) {
    Write-Host 'NEEDS-ELEVATION firewall'
}
Write-Host "removed scheduled task '$taskName' (state untouched)"
exit 0
