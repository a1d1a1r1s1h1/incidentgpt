<#
.SYNOPSIS
  Reach the kind cluster's API server when Windows has reserved the port kind published for it.

.DESCRIPTION
  Symptom: `kubectl get nodes` says "connectex: No connection could be made because the target machine
  actively refused it" on 127.0.0.1:<port>, although Docker Desktop is running and the kind containers are
  up. Cause: Windows reserves ranges of TCP ports (they change on every reboot); when kind's randomly chosen
  API port falls inside one, Docker cannot publish it. Check with:

      docker port incidentgpt-control-plane 6443/tcp          # prints nothing when it is not published
      netsh int ipv4 show excludedportrange protocol=tcp      # is the port inside a listed range?

  What this does (no administrator rights, no Windows setting changed): starts a small container on the
  kind network that relays raw TCP to the API server and publishes it on 127.0.0.1:<HostPort> only, then
  adds a kubectl context that points at it (same credentials, the cluster's CA certificate embedded) and
  switches to it. Your original context is left alone. The container has no restart policy, so it does not
  survive a reboot (a clean port range makes it unnecessary then).

  -Remove undoes all of it.

.PARAMETER HostPort
  The free local port to publish. Default 58123.

.PARAMETER Force
  Start the forwarder even though Docker is publishing the API port.

.PARAMETER NoContext
  Do not touch kubeconfig (start or remove the container only).

.PARAMETER DryRun
  Run the checks and print the plan without changing anything.
#>
[CmdletBinding()]
param(
  [int]$HostPort = 58123,
  [string]$Cluster = 'incidentgpt',
  [string]$Name = 'kind-api-proxy',
  [string]$Image = 'incidentgpt/core:local',
  [switch]$Force,
  [switch]$NoContext,
  [switch]$Remove,
  [switch]$DryRun
)

# Native commands write to stderr for ordinary reasons, so errors are checked through $LASTEXITCODE.
$ErrorActionPreference = 'Continue'
function Fail([string]$Message) { Write-Host $Message -ForegroundColor Red; exit 1 }

$node = "$Cluster-control-plane"
$context = "kind-$Cluster"
$proxyContext = "kind-$Cluster-proxy"

if ($Remove) {
  cmd /c "docker rm -f $Name >nul 2>&1"
  if (-not $NoContext) {
    kubectl config use-context $context | Out-Null
    cmd /c "kubectl config delete-context $proxyContext >nul 2>&1"
    cmd /c "kubectl config delete-cluster $proxyContext >nul 2>&1"
  }
  Write-Host "Removed $Name$(if (-not $NoContext) { "; kubectl uses $context again" })."
  exit 0
}

$null = docker version --format '{{.Server.Version}}' 2>&1
if ($LASTEXITCODE -ne 0) { Fail 'Docker is not running. Start Docker Desktop first.' }
$state = docker inspect $node --format '{{.State.Status}}' 2>&1
if ($LASTEXITCODE -ne 0 -or "$state".Trim() -ne 'running') {
  Fail "The kind node '$node' is not running. Is the cluster '$Cluster' up?"
}
$null = docker image inspect $Image 2>&1
if ($LASTEXITCODE -ne 0) {
  Fail "Image '$Image' not found. It only needs to contain Python; build Core first (docs/running-locally.md, section 7) or pass -Image."
}

# Lists only the ports Docker really publishes (an unpublished port has a null binding), so nothing is
# printed, and nothing goes to stderr, when 6443 is not published.
$ports = (docker inspect $node --format '{{range $p, $conf := .NetworkSettings.Ports}}{{if $conf}}{{$p}}={{(index $conf 0).HostPort}} {{end}}{{end}}' | Out-String).Trim()
$published = if ($ports -match '6443/tcp=(\d+)') { "127.0.0.1:$($Matches[1])" } else { '' }
if ($published -and -not $Force) {
  Write-Host "Docker is publishing the API port ($published); kubectl should work without this forwarder."
  Write-Host 'If it still cannot connect, run again with -Force.'
  exit 0
}
if (-not $published) { Write-Host "Docker is NOT publishing the API port of $node (see the script's help for why)." }

Write-Host "Plan: container '$Name' on the 'kind' network -> $node`:6443, published on 127.0.0.1:$HostPort only$(if (-not $NoContext) { "; kubectl context '$proxyContext' (cluster CA embedded, same user as '$context')" })."
if ($DryRun) { Write-Host 'Dry run: nothing was changed.'; exit 0 }

$python = Get-Content -Raw -Path (Join-Path $PSScriptRoot 'kind_api_proxy.py')
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($python))
cmd /c "docker rm -f $Name >nul 2>&1"
docker run -d --name $Name --network kind -p "127.0.0.1:${HostPort}:58123" -e "UPSTREAM=$node" -e "PROXY_PY=$encoded" --entrypoint python $Image -c "import base64,os;exec(base64.b64decode(os.environ['PROXY_PY']).decode())" | Out-Null
if ($LASTEXITCODE -ne 0) { Fail "Could not start '$Name'. Is port $HostPort free? Try -HostPort <another port>." }

$ready = $false
foreach ($attempt in 1..20) {
  $code = curl.exe -sk -m 3 -o NUL -w '%{http_code}' "https://127.0.0.1:$HostPort/livez"
  if ($code -eq '200') { $ready = $true; break }
  Start-Sleep -Seconds 1
}
if (-not $ready) { Fail "The forwarder started but https://127.0.0.1:$HostPort/livez does not answer 200. See: docker logs $Name" }
Write-Host "API server reachable on https://127.0.0.1:$HostPort."

if ($NoContext) { exit 0 }

$ca = Join-Path $env:TEMP "$Cluster-ca.crt"
[IO.File]::WriteAllText($ca, ((docker exec $node cat /etc/kubernetes/pki/ca.crt) -join "`n") + "`n")
kubectl config set-cluster $proxyContext --server="https://127.0.0.1:$HostPort" --certificate-authority=$ca --embed-certs=true | Out-Null
kubectl config set-context $proxyContext --cluster=$proxyContext --user=$context | Out-Null
kubectl config use-context $proxyContext | Out-Null
Remove-Item -Path $ca -Force -ErrorAction SilentlyContinue

$nodes = @(kubectl get nodes --no-headers 2>&1)
if ($LASTEXITCODE -ne 0) { Fail "kubectl still cannot reach the cluster: $($nodes -join ' ')" }
Write-Host "kubectl now uses '$proxyContext': $($nodes.Count) node(s). Undo with: .\scripts\hosted\kind-api-proxy.ps1 -Remove"
