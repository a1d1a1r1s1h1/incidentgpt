<#
.SYNOPSIS
  Bring the local stack up after a shutdown: Docker, the kind cluster, and optionally the hosted path
  and the shadow worker. Safe to run when everything is already up (it changes nothing then).

.DESCRIPTION
  The stack lives on this laptop, so every shutdown takes the cluster, the gateway, the tunnel and the model
  with it. In order, this:

    1. starts Docker Desktop if the engine is not running, and waits for it;
    2. waits for the kind node;
    3. makes kubectl work: uses the normal context if it reaches the cluster; otherwise, when Windows has
       reserved the API port after a reboot, starts the workaround (kind-api-proxy.ps1) and uses its context;
    4. waits for 3 Ready nodes and for all pods to be Running;
    5. with -Hosted: starts the API forward, the gateway and a PUBLIC tunnel (run-hosted.ps1) and prints the
       tunnel address to put in Lovable (INCIDENTGPT_API_URL, then publish). If a tunnel is already up it
       prints its address and starts nothing;
    6. with -Shadow: starts the shadow worker (run-shadow.ps1). It is heavy: not before a trial or the demo.

  Nothing public is started unless you pass -Hosted. After a boot, wait at least 12 minutes before a trial:
  the first minutes tend to open fault-free incidents on the demo cluster.

.PARAMETER Hosted
  Also start the hosted path (a public quick tunnel to the read-only gateway).

.PARAMETER Shadow
  Also start the shadow reasoning worker.

.PARAMETER TimeoutMinutes
  How long to wait for the cluster to come up. Default 10.

.PARAMETER DryRun
  Look at the current state and print what would be done; start nothing.
#>
[CmdletBinding()]
param(
  [switch]$Hosted,
  [switch]$Shadow,
  [string]$Cluster = 'incidentgpt',
  [int]$TimeoutMinutes = 10,
  [switch]$DryRun
)

# Native commands write to stderr for ordinary reasons, so errors are checked through $LASTEXITCODE.
$ErrorActionPreference = 'Continue'
$node = "$Cluster-control-plane"
$context = "kind-$Cluster"
$proxyContext = "kind-$Cluster-proxy"
$script:deadline = (Get-Date).AddMinutes($TimeoutMinutes)

function Step([string]$Text) { Write-Host "`n== $Text" -ForegroundColor Cyan }
function Fail([string]$Message) { Write-Host $Message -ForegroundColor Red; exit 1 }
function WaitFor([string]$What, [scriptblock]$Test) {
  while ((Get-Date) -lt $script:deadline) {
    if (& $Test) { return }
    Start-Sleep -Seconds 3
  }
  Fail "Timed out waiting for $What."
}
function DockerUp { $null = docker info 2>&1; return ($LASTEXITCODE -eq 0) }
function NodeState { return ((docker inspect $node --format '{{.State.Status}}' 2>&1) | Out-String).Trim() }
function KubeOk([string]$Ctx) { $null = kubectl --context $Ctx get nodes --no-headers --request-timeout=5s 2>&1; return ($LASTEXITCODE -eq 0) }
# True when Docker really publishes the API port (an unpublished port has a null binding).
function ApiPortPublished {
  $ports = (docker inspect $node --format '{{range $p, $conf := .NetworkSettings.Ports}}{{if $conf}}{{$p}}={{(index $conf 0).HostPort}} {{end}}{{end}}' | Out-String)
  return ($ports -match '6443/tcp=\d+')
}
function TunnelAddress {
  try { return (Invoke-RestMethod -Uri 'http://127.0.0.1:20241/quicktunnel' -TimeoutSec 3).hostname } catch { return $null }
}

# --- 1. Docker ----------------------------------------------------------------------------------
Step 'Docker'
if (DockerUp) {
  Write-Host 'Docker is running.'
} else {
  $exe = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
  if (-not (Test-Path $exe)) { Fail "Docker is not running and Docker Desktop was not found at $exe. Start it yourself." }
  if ($DryRun) { Write-Host 'Would start Docker Desktop and wait for the engine.' }
  else {
    Write-Host 'Starting Docker Desktop...'
    Start-Process -FilePath $exe
    WaitFor 'the Docker engine' { DockerUp }
    Write-Host 'Docker is running.'
  }
}
if ($DryRun -and -not (DockerUp)) { Write-Host "`nDry run: Docker is down, so the later steps cannot be checked."; exit 0 }

# --- 2. The kind node ---------------------------------------------------------------------------
Step "kind cluster '$Cluster'"
docker inspect $node 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Fail "There is no kind node '$node'. Is the cluster called '$Cluster'? (kind get clusters)" }
if ((NodeState) -ne 'running') {
  if ($DryRun) { Write-Host "Would wait for $node to run." }
  else { WaitFor "the kind node $node" { (NodeState) -eq 'running' } }
}
Write-Host "$node is $(NodeState)."

# --- 3. kubectl ---------------------------------------------------------------------------------
Step 'kubectl'
if (-not (ApiPortPublished)) {
  Write-Host 'Docker is NOT publishing the API port (Windows may have reserved it after a reboot).'
} else {
  # The API server needs a moment after the node starts.
  $until = (Get-Date).AddSeconds(90)
  while ((Get-Date) -lt $until -and -not (KubeOk $context)) { if ($DryRun) { break }; Start-Sleep -Seconds 5 }
}
if (KubeOk $context) {
  Write-Host "kubectl reaches the cluster through '$context'."
  if ("$(kubectl config current-context)".Trim() -ne $context) {
    if ($DryRun) { Write-Host "Would switch kubectl back to '$context'." }
    else { kubectl config use-context $context | Out-Null; Write-Host "Switched kubectl back to '$context'." }
  }
} elseif (KubeOk $proxyContext) {
  Write-Host "kubectl reaches the cluster through the forwarder context '$proxyContext'."
  if ("$(kubectl config current-context)".Trim() -ne $proxyContext -and -not $DryRun) { kubectl config use-context $proxyContext | Out-Null }
} else {
  Write-Host 'kubectl cannot connect. Starting the API-port workaround (kind-api-proxy.ps1).'
  if ($DryRun) { Write-Host 'Would run kind-api-proxy.ps1.' }
  else {
    & (Join-Path $PSScriptRoot 'kind-api-proxy.ps1') -Cluster $Cluster -Force
    if (-not (KubeOk $proxyContext)) { Fail "kubectl still cannot reach the cluster. See docs/hosted-frontend.md, 'After a reboot'." }
  }
}

# --- 4. Nodes and pods --------------------------------------------------------------------------
Step 'Nodes and pods'
if ($DryRun) {
  Write-Host "Nodes Ready: $(@(kubectl get nodes --no-headers 2>&1 | Where-Object { $_ -match ' Ready' }).Count) of 3"
  Write-Host "Pods not Running: $(@(kubectl get pods -A --no-headers 2>&1 | Where-Object { $_ -notmatch 'Running|Completed' }).Count)"
} else {
  WaitFor '3 Ready nodes' { @(kubectl get nodes --no-headers 2>&1 | Where-Object { $_ -match ' Ready' }).Count -ge 3 }
  WaitFor 'all pods to be Running' {
    $pods = @(kubectl get pods -A --no-headers 2>&1)
    ($pods.Count -gt 20) -and (@($pods | Where-Object { $_ -notmatch 'Running|Completed' }).Count -eq 0)
  }
  Write-Host '3 nodes Ready, all pods Running.'
}
kubectl -n incidentgpt get pods --no-headers 2>&1 | ForEach-Object { Write-Host "  $_" }

# --- 5. The hosted path (public) ----------------------------------------------------------------
if ($Hosted) {
  Step 'Hosted path (a PUBLIC tunnel to the read-only gateway)'
  $address = TunnelAddress
  if ($address) {
    Write-Host "A tunnel is already running (nothing was started)."
  } elseif ($DryRun) {
    Write-Host 'Would run run-hosted.ps1 (API forward, gateway, tunnel) and print the tunnel address.'
  } else {
    & (Join-Path $PSScriptRoot 'run-hosted.ps1')
    $script:deadline = (Get-Date).AddMinutes(3)
    WaitFor 'the tunnel address' { $script:found = TunnelAddress; [bool]$script:found }
    $address = $script:found
  }
  if ($address) {
    Write-Host "`nTunnel address:  https://$address" -ForegroundColor Green
    Write-Host 'Put it in Lovable (Cloud, Secrets, INCIDENTGPT_API_URL), then publish. It changes on every start.'
  }
}

# --- 6. The shadow worker -----------------------------------------------------------------------
if ($Shadow) {
  Step 'Shadow reasoning worker'
  $running = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'reasoning.shadow' })
  if ($running.Count -gt 0) { Write-Host 'The worker is already running (nothing was started).' }
  elseif ($DryRun) { Write-Host 'Would run run-shadow.ps1 (Postgres forward and the worker).' }
  else { & (Join-Path $PSScriptRoot 'run-shadow.ps1') }
  Write-Host 'It is heavy: stop it before a trial or the demo injection.'
}

Write-Host "`nDone. Wait at least 12 minutes after a boot before any trial: fault-free incidents often open in the first minutes." -ForegroundColor Cyan
