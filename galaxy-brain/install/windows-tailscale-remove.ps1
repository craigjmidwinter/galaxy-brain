# Remove tailscale from the Windows desktop. Paste into an admin PowerShell. Idempotent.
#
# WHY: the operator ruled tailscale OUT of the stack entirely - *"I just really wanted to avoid tailscale
# as part of the stack, to be honest."* It was installed on this box earlier today (fix2) and never
# joined a tailnet, so removing it costs nothing and leaves no orphaned state. The fabric's v1
# transport is SSH reverse tunnels; this box needs no VPN (CONTRACT section 16.1).
#
# This ONLY removes tailscale. It does not touch sshd, the firewall rule, or the authorized key.

& {
  function Say($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }

  # Stop the service and the tray app first, so the uninstaller is not blocked.
  Get-Service -Name Tailscale -ErrorAction SilentlyContinue | Stop-Service -Force -ErrorAction SilentlyContinue
  Get-Process -Name tailscale, tailscale-ipn -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

  $removed = $false

  # Preferred: winget, if it knows the package (it installed it).
  if (Get-Command winget -ErrorAction SilentlyContinue) {
    Say 'trying winget uninstall...' 'Yellow'
    & winget uninstall -e --id tailscale.tailscale --silent 2>&1 | ForEach-Object { Say ("  | " + $_) }
    if ($LASTEXITCODE -eq 0) { $removed = $true }
  }

  # Fallback: the MSI's own uninstall string from the registry (works even if winget forgot it).
  if (-not $removed) {
    Say 'winget did not remove it -> registry uninstall string' 'Yellow'
    $keys = @(
      'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
      'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )
    $app = Get-ItemProperty $keys -ErrorAction SilentlyContinue |
           Where-Object { $_.DisplayName -like 'Tailscale*' } | Select-Object -First 1
    if ($app -and $app.PSChildName -match '^\{.*\}$') {
      Say ("  msiexec /x " + $app.PSChildName) 'Yellow'
      Start-Process msiexec.exe -ArgumentList '/x', $app.PSChildName, '/quiet', '/norestart' -Wait
      $removed = $true
    } elseif ($app -and $app.UninstallString) {
      Say ("  " + $app.UninstallString) 'Yellow'
      Start-Process cmd.exe -ArgumentList '/c', $app.UninstallString, '/quiet', '/norestart' -Wait -ErrorAction SilentlyContinue
      $removed = $true
    } else {
      Say '  no Tailscale uninstall entry found - it may already be gone' 'Green'
    }
  }

  # Leftover network interface, if the uninstaller left it.
  Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object { $_.InterfaceDescription -like '*Tailscale*' } |
    ForEach-Object { Say ("leftover adapter: " + $_.Name + " (Windows removes it on the next reboot)") 'Yellow' }

  Write-Host ''
  Write-Host '================= REPORT BACK =================' -ForegroundColor Cyan
  Write-Host ("tailscale binary  : " + (Test-Path 'C:\Program Files\Tailscale\tailscale.exe'))
  Write-Host ("tailscale service : " + $(if (Get-Service -Name Tailscale -ErrorAction SilentlyContinue) { 'still present' } else { 'gone' }))
  Write-Host ("sshd (untouched)  : " + $(if ($s = Get-Service sshd -ErrorAction SilentlyContinue) { "$($s.Status) / $($s.StartType)" } else { 'NOT REGISTERED' }))
  Write-Host '===============================================' -ForegroundColor Cyan
  Write-Host 'tailscale removal done. sshd and the firewall rule are untouched.' -ForegroundColor Green
}
