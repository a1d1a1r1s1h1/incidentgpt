<#
.SYNOPSIS
  Check a public tunnel to the gateway end to end, the way the hosted frontend will use it.

.DESCRIPTION
  Reads the gateway token from %LOCALAPPDATA%\IncidentGPT\gateway-token.txt (the file
  start-gateway.ps1 uses, so run this in the SAME terminal user that started the gateway) and sends
  it only as a bearer header. The token is never printed.

  It makes exactly ONE unauthenticated request, then only authenticated ones. It never sends a
  wrong token: the gateway locks a client out after 10 failed authentications in 60 s, and a
  lockout would stop this check (and your own curl) for a minute.

  Checks, in order:
    1. no token                      -> 401 with the gateway marker header
    2. the 7 approved GET routes     -> 200 with the expected top-level fields
    3. a write method                -> 405
    4. a path outside the whitelist  -> 404

.PARAMETER Url
  The tunnel URL, e.g. https://something.trycloudflare.com  (or http://127.0.0.1:8788 to test the
  gateway directly).
#>
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$Url)

$ErrorActionPreference = 'Stop'
$Url = $Url.TrimEnd('/')
$failed = 0

$file = Join-Path $env:LOCALAPPDATA 'IncidentGPT\gateway-token.txt'
if (-not (Test-Path $file)) { Write-Host "No gateway token at $file. Run start-gateway.ps1 first." -ForegroundColor Red; exit 1 }
$token = (Get-Content -Raw $file).Trim()
Write-Host "token file: $file ($($token.Length) characters, not shown)"

function Call([string]$Method, [string]$Path, [bool]$Auth) {
  $headers = @{}
  if ($Auth) { $headers['Authorization'] = "Bearer $token" }
  try {
    $r = Invoke-WebRequest -Uri "$Url$Path" -Method $Method -Headers $headers -UseBasicParsing -TimeoutSec 30
    return @{ Code = [int]$r.StatusCode; Body = $r.Content; Marker = $r.Headers['X-IncidentGPT-Gateway'] }
  } catch [System.Net.WebException] {
    $resp = $_.Exception.Response
    if (-not $resp) {
      Write-Host "    no HTTP response for $Method $Path : $($_.Exception.Message)" -ForegroundColor Yellow
      return @{ Code = 0; Body = ''; Marker = $null }
    }
    return @{ Code = [int]$resp.StatusCode; Body = ''; Marker = $resp.Headers['X-IncidentGPT-Gateway'] }
  }
}

function Expect([string]$Label, [bool]$Ok, [string]$Detail) {
  if ($Ok) { Write-Host ("  PASS  {0}  {1}" -f $Label, $Detail) -ForegroundColor Green }
  else { Write-Host ("  FAIL  {0}  {1}" -f $Label, $Detail) -ForegroundColor Red; $script:failed++ }
}

Write-Host "`n1. Without a token"
$r = Call 'GET' '/api/v1/status' $false
Expect 'status, no token' (($r.Code -eq 401) -and ($r.Marker -eq 'v1')) "HTTP $($r.Code), gateway marker '$($r.Marker)'"

Write-Host "`n2. Approved read-only routes, with the token"
$r = Call 'GET' '/api/v1/status' $true
Expect 'GET /status' ($r.Code -eq 200) "HTTP $($r.Code)"

$r = Call 'GET' '/api/v1/incidents?limit=5' $true
$list = $null
if ($r.Code -eq 200) { $list = $r.Body | ConvertFrom-Json }
$returned = 0
if ($list -and $list.items) { $returned = @($list.items).Count }
Expect 'GET /incidents' (($r.Code -eq 200) -and ($null -ne $list.items) -and ($null -ne $list.counts)) "HTTP $($r.Code), $returned item(s) returned"

$id = $null
if ($list -and @($list.items).Count -gt 0) { $id = $list.items[0].incident_id }
if ($id) {
  $r = Call 'GET' "/api/v1/incidents/$id" $true
  Expect 'GET /incidents/{id}' ($r.Code -eq 200) "HTTP $($r.Code)"
  $r = Call 'GET' "/api/v1/incidents/$id/events" $true
  Expect 'GET /incidents/{id}/events' ($r.Code -eq 200) "HTTP $($r.Code)"
  $r = Call 'GET' "/api/v1/incidents/$id/metrics" $true
  Expect 'GET /incidents/{id}/metrics' ($r.Code -eq 200) "HTTP $($r.Code)"
} else {
  Expect 'GET /incidents/{id}' $false 'no incident to open'
}

$r = Call 'GET' '/api/v1/infrastructure' $true
Expect 'GET /infrastructure' ($r.Code -eq 200) "HTTP $($r.Code)"
$r = Call 'GET' '/api/v1/metrics/resources?minutes=15' $true
Expect 'GET /metrics/resources' ($r.Code -eq 200) "HTTP $($r.Code)"

Write-Host "`n3. Things the gateway must refuse, even with the token"
$r = Call 'POST' '/api/v1/incidents' $true
Expect 'POST /incidents' ($r.Code -eq 405) "HTTP $($r.Code) (want 405)"
$r = Call 'GET' '/internal/anything' $true
Expect 'GET /internal/anything' ($r.Code -eq 404) "HTTP $($r.Code) (want 404)"
$r = Call 'GET' '/api/v1/approvals' $true
Expect 'GET /api/v1/approvals' ($r.Code -eq 404) "HTTP $($r.Code) (want 404)"

Write-Host ''
if ($failed -eq 0) { Write-Host 'All checks passed.' -ForegroundColor Green; exit 0 }
Write-Host "$failed check(s) failed." -ForegroundColor Red
exit 1
