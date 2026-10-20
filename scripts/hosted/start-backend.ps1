<#
.SYNOPSIS
  Make the IncidentGPT API reachable on http://127.0.0.1:8000 (Windows / PowerShell).

.DESCRIPTION
  The API is a ClusterIP service in the local kind cluster, so reaching it means a
  `kubectl port-forward`. This checks Docker, the kind nodes and the deployment first, then
  keeps the forward alive (kubectl does not reconnect when a pod restarts), the same way
  scripts/host.sh does. Only the API is forwarded: not Grafana, Chaos Mesh or Postgres.

  Run it in its own terminal and leave it open. Ctrl-C stops it.

.PARAMETER Cluster
  The kind cluster name. Default: incidentgpt.

.PARAMETER DryRun
  Run the checks and print what would be forwarded, without starting the forward.
#>
[CmdletBinding()]
param(
  [string]$Cluster = 'incidentgpt',
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

function Fail([string]$Message) { Write-Host $Message -ForegroundColor Red; exit 1 }

foreach ($tool in 'kubectl', 'docker') {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { Fail "$tool was not found on PATH." }
}

& docker info *> $null
if ($LASTEXITCODE -ne 0) { Fail 'Docker is not running. Start Docker Desktop, then run this again.' }

$nodes = & docker ps --filter "label=io.x-k8s.kind.cluster=$Cluster" --format '{{.Names}}'
if (-not $nodes) {
  Fail "No running kind nodes for cluster '$Cluster'. Start them with:`n  docker start $Cluster-control-plane $Cluster-worker $Cluster-worker2"
}
Write-Host "kind nodes running: $($nodes -join ', ')"

& kubectl get nodes *> $null
if ($LASTEXITCODE -ne 0) { Fail 'The Kubernetes API did not answer. `kubectl cluster-info` will say more.' }

& kubectl -n incidentgpt rollout status deploy/incidentgpt-core --timeout=120s *> $null
if ($LASTEXITCODE -ne 0) {
  Fail 'incidentgpt-core is not ready. Check: kubectl -n incidentgpt logs deploy/incidentgpt-core'
}
Write-Host 'incidentgpt-core is ready.' -ForegroundColor Green

if ($DryRun) {
  Write-Host 'Dry run: would run  kubectl -n incidentgpt port-forward svc/incidentgpt-core 8000:8000  (kept alive).'
  exit 0
}

Write-Host 'Forwarding http://127.0.0.1:8000 -> svc/incidentgpt-core. Ctrl-C to stop.'
while ($true) {
  & kubectl -n incidentgpt port-forward svc/incidentgpt-core 8000:8000
  Write-Host 'The forward dropped (pod restart?); reconnecting in 2 s...' -ForegroundColor Yellow
  Start-Sleep -Seconds 2
}
