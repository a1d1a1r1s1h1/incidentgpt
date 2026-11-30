<#
.SYNOPSIS
  Start the restricted gateway on http://127.0.0.1:8788 in front of the IncidentGPT API.

.DESCRIPTION
  The gateway is the ONLY thing the public tunnel exposes. It answers seven read-only routes
  (status, incident list, one incident, its events and metrics, infrastructure, resource usage), needs a bearer token for everything,
  and adds the API's own read token itself, so that token never leaves this machine.

  Two tokens are involved:
    * the GATEWAY token  - generated here, stored in
        %LOCALAPPDATA%\IncidentGPT\gateway-token.txt  (outside the repo, never committed).
        The hosted frontend sends it. Put it in Lovable as INCIDENTGPT_API_TOKEN.
    * the API's read token - read from the cluster's Secret `incidentgpt-core-secrets` (key
        INCIDENTGPT_API_TOKENS; it is no longer in the manifest), or taken from
        $env:INCIDENTGPT_UPSTREAM_TOKEN if you set it. It is passed to the gateway process only.

  Neither token is printed unless you pass -ShowToken.

.PARAMETER ShowToken
  Print the gateway token once, so you can paste it into Lovable's secrets. Do not share it.

.PARAMETER RotateToken
  Generate a new gateway token (the old one stops working). Update it in Lovable afterwards.

.PARAMETER DryRun
  Check everything and print the plan without starting the gateway.
#>
[CmdletBinding()]
param(
  [int]$Port = 8788,
  [string]$Upstream = 'http://127.0.0.1:8000',
  [string]$Python,
  # Where to read the API token from when $env:INCIDENTGPT_UPSTREAM_TOKEN is not set: the cluster's own kubeconfig
  # file (e.g. the AKS one) and/or a context. Default: whatever kubectl currently points at.
  [string]$Kubeconfig,
  [string]$Context,
  [switch]$ShowToken,
  [switch]$RotateToken,
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
function Fail([string]$Message) { Write-Host $Message -ForegroundColor Red; exit 1 }

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

if (-not $Python) {
  $venv = Join-Path $repo '.venv\Scripts\python.exe'
  $Python = if (Test-Path $venv) { $venv } else { 'python' }
}
& $Python -c 'import incidentgpt.gateway' 2>$null
if ($LASTEXITCODE -ne 0) {
  Fail "Python ($Python) cannot import incidentgpt.gateway. Use the repo's virtualenv, or pass -Python <path>."
}

# --- the gateway token (what the hosted frontend sends) -----------------------------------
$dir = Join-Path $env:LOCALAPPDATA 'IncidentGPT'
$file = Join-Path $dir 'gateway-token.txt'
if ($RotateToken -or -not (Test-Path $file)) {
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  $bytes = New-Object byte[] 32
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  $new = ($bytes | ForEach-Object { $_.ToString('x2') }) -join ''
  Set-Content -Path $file -Value $new -NoNewline -Encoding ascii
  Write-Host "Created a new gateway token in $file" -ForegroundColor Yellow
}
$gatewayToken = (Get-Content $file -Raw).Trim()
if ($gatewayToken.Length -lt 32) { Fail "The token in $file is too short. Run again with -RotateToken." }

# --- the API's own read token (never leaves this machine) ---------------------------------
$upstreamToken = $env:INCIDENTGPT_UPSTREAM_TOKEN
if (-not $upstreamToken) {
  # The token lives in the cluster's Secret (scripts\k8s\create-secrets.ps1), not in the manifest.
  $kubectl = @('kubectl')
  if ($Kubeconfig) { $kubectl += @('--kubeconfig', $Kubeconfig) }
  if ($Context) { $kubectl += @('--context', $Context) }
  # Windows PowerShell 5.1 turns a native command's stderr into a terminating error under 'Stop': this lookup runs
  # with 'Continue' and judges by the exit code, so a kubectl warning or a missing Secret does not abort it.
  $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try {
    $encoded = & $kubectl[0] @($kubectl[1..($kubectl.Count - 1)] + @('-n', 'incidentgpt', 'get', 'secret', 'incidentgpt-core-secrets', '-o', 'jsonpath={.data.INCIDENTGPT_API_TOKENS}')) 2>$null
    $code = $LASTEXITCODE
  } finally { $ErrorActionPreference = $previous }
  if ($code -eq 0 -and $encoded) {
    $entries = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded)) -split ','
    $read = $entries | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^read:([0-9a-fA-F]{32,})$' } | Select-Object -First 1
    if ($read) { $upstreamToken = $read.Substring('read:'.Length) }
  }
}
if (-not $upstreamToken) {
  Fail 'Could not find the API read token in the cluster Secret incidentgpt-core-secrets (pass -Kubeconfig / -Context if kubectl does not point at the right cluster). Or set $env:INCIDENTGPT_UPSTREAM_TOKEN to it, then run again.'
}

# --- is the API there? (the gateway still starts without it and answers 502 until it is) ---
try {
  $null = Invoke-WebRequest -Uri "$Upstream/health" -UseBasicParsing -TimeoutSec 3
  Write-Host "API reachable at $Upstream." -ForegroundColor Green
} catch {
  Write-Host "Warning: the API is not answering at $Upstream. Start scripts\hosted\start-backend.ps1 first; until then the gateway will answer 502." -ForegroundColor Yellow
}

if ($ShowToken) {
  Write-Host ''
  Write-Host 'Gateway token (paste into Lovable as INCIDENTGPT_API_TOKEN; do not share it):' -ForegroundColor Cyan
  Write-Host $gatewayToken
  Write-Host ''
}

if ($DryRun) {
  Write-Host "Dry run: would start  $Python -m incidentgpt.gateway --port $Port  (loopback only, upstream $Upstream)."
  exit 0
}

# Set for THIS process and its child only; nothing is written to the machine or user environment.
$env:INCIDENTGPT_GATEWAY_TOKENS = $gatewayToken
$env:INCIDENTGPT_UPSTREAM_TOKEN = $upstreamToken
$env:INCIDENTGPT_UPSTREAM_URL = $Upstream
Write-Host "Starting the gateway on http://127.0.0.1:$Port (Ctrl-C to stop). Point the tunnel at it, never at port 8000."
& $Python -m incidentgpt.gateway --host 127.0.0.1 --port $Port
