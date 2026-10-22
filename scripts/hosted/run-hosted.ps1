<#
.SYNOPSIS
  Start the hosted path (API forward, gateway, public tunnel) in their OWN windows.

.DESCRIPTION
  start-backend.ps1, start-gateway.ps1 and start-tunnel.ps1 each run in the foreground of one window.
  This opens all three in separate PowerShell windows, in order, so they keep running if the terminal that
  launched them (an editor or Claude terminal tab) is closed, which is what happened more than once.

    1. start-backend.ps1 : kubectl port-forward to the API (127.0.0.1:8000, local only)
    2. start-gateway.ps1 : the restricted read-only gateway (127.0.0.1:8788)
    3. start-tunnel.ps1  : a PUBLIC Cloudflare quick tunnel to the gateway only (never port 8000)

  Close a window (or press Ctrl-C in it) to stop that part. Closing the tunnel window takes the hosted app
  offline. The quick-tunnel address changes every run, so after each start put the new one in Lovable's
  INCIDENTGPT_API_URL secret and publish. Read it without any outside request:

      curl.exe http://127.0.0.1:20241/quicktunnel

  After a reboot, start Docker Desktop first. If kubectl cannot connect, see kind-api-proxy.ps1.
#>
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

function Open-Window([string]$Script) {
  Start-Process -FilePath powershell -WorkingDirectory $repo -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-File', (Join-Path $PSScriptRoot $Script)
}

Open-Window 'start-backend.ps1'
Start-Sleep -Seconds 10
Open-Window 'start-gateway.ps1'
Start-Sleep -Seconds 8
Open-Window 'start-tunnel.ps1'
Write-Host 'Started: API forward, gateway, tunnel (three windows). Leave them open.'
Write-Host 'The tunnel address: curl.exe http://127.0.0.1:20241/quicktunnel  (set it in Lovable as INCIDENTGPT_API_URL, then publish).'
