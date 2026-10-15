<#
.SYNOPSIS
  Expose the gateway (and ONLY the gateway) to the internet with a Cloudflare quick tunnel.

.DESCRIPTION
  THIS MAKES A LOCAL SERVICE PUBLIC. Anyone on the internet can reach the tunnel URL; what
  protects the data is the gateway behind it: a bearer token on every request, four
  read-only routes, no /internal, no console, no writes, rate limiting and lockout.

  Before it starts the tunnel it proves the port really is the gateway: an unauthenticated
  request must get 401 WITH the gateway's marker header. Pointing it at the API itself
  (port 8000) or at anything else is refused.

  A quick tunnel needs no Cloudflare account, but its URL (https://<random>.trycloudflare.com)
  changes every run, so update INCIDENTGPT_API_URL in Lovable each time. A named tunnel with
  Cloudflare Access (see docs/hosted-frontend.md) gives a stable URL and an extra gate.

  Closing this window (Ctrl-C) takes the app offline: the hosted frontend then shows
  "disconnected", never demo data.

.PARAMETER Port
  The gateway's port (default 8788). Never 8000.

.PARAMETER DryRun
  Run the safety checks and print the command, without starting a tunnel.
#>
[CmdletBinding()]
param(
  [int]$Port = 8788,
  [string]$Cloudflared,
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
function Fail([string]$Message) { Write-Host $Message -ForegroundColor Red; exit 1 }

if (-not $Cloudflared) {
  $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
  if ($cmd) { $Cloudflared = $cmd.Source }
  elseif (Test-Path "${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe") { $Cloudflared = "${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe" }
  else { Fail 'cloudflared was not found. Install it (winget install Cloudflare.cloudflared) or pass -Cloudflared <path>.' }
}

if ($Port -eq 8000) { Fail 'Port 8000 is the API itself. Never tunnel it: point the tunnel at the gateway (8788).' }

# --- prove the target is the gateway, and that it is closed to the unauthenticated ----------
$target = "http://127.0.0.1:$Port"
try {
  $response = Invoke-WebRequest -Uri "$target/api/v1/status" -UseBasicParsing -TimeoutSec 5 -ErrorAction Stop
  Fail "$target answered an unauthenticated request with HTTP $($response.StatusCode). That is not a protected gateway; refusing to expose it."
} catch [System.Net.WebException] {
  $http = $_.Exception.Response
  if (-not $http) { Fail "Nothing is listening on $target. Start scripts\hosted\start-gateway.ps1 first." }
  $marker = $http.Headers['X-IncidentGPT-Gateway']
  if ([int]$http.StatusCode -ne 401 -or $marker -ne 'v1') {
    Fail "$target is not the IncidentGPT gateway (HTTP $([int]$http.StatusCode), marker '$marker'); refusing to expose it."
  }
}
Write-Host "$target is the gateway and rejects unauthenticated requests. OK to expose." -ForegroundColor Green

$arguments = @('tunnel', '--no-autoupdate', '--url', $target)
if ($DryRun) {
  Write-Host "Dry run: would start  $Cloudflared $($arguments -join ' ')"
  exit 0
}

Write-Host ''
Write-Host 'Starting a PUBLIC tunnel to the gateway. Copy the https://...trycloudflare.com URL it prints' -ForegroundColor Yellow
Write-Host 'into Lovable as INCIDENTGPT_API_URL. Ctrl-C takes the app offline.' -ForegroundColor Yellow
& $Cloudflared @arguments
