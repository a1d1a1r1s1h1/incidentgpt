<#
.SYNOPSIS
  Create the Kubernetes Secrets IncidentGPT needs, with generated values.

.DESCRIPTION
  No credential is committed to the repo. This script generates them per cluster and creates:

    namespace incidentgpt   postgres-credentials, incidentgpt-core-secrets, watcher-secrets
    namespace monitoring    alertmanager-internal-token, grafana-admin        (unless -SkipMonitoring)

  Run it BEFORE applying the manifests or installing the Helm charts: the Core, Watcher and Postgres pods do
  not start without their Secrets.

  Careful by design:
    * A Secret that already exists is left alone, never silently replaced. -Rotate replaces the console
      password, session secret, API token, internal token and Grafana's admin password with new values (the pods
      that use them must be restarted afterwards).
    * The DATABASE password is never changed by this script. A fresh cluster gets a generated one. A cluster that
      already has `postgres-credentials` keeps it (the script reads it so Core's DATABASE_URL matches the
      database). Changing the password of an initialised database needs `ALTER ROLE incidentgpt PASSWORD ...`
      inside Postgres first; then run this with -DatabasePassword <the new value>.
    * Values are generated here and sent to `kubectl apply` on its standard input. They are never written to
      disk, put on a command line or printed. Only -ShowOperatorPassword prints one value: the console login.

.PARAMETER Kubeconfig
  A kubeconfig file to use (e.g. the AKS one). Default: whatever kubectl currently points at.

.PARAMETER Context
  A kubeconfig context to use.

.PARAMETER SkipMonitoring
  Do not create the Secrets in the `monitoring` namespace (Alertmanager's token, Grafana's admin login).

.PARAMETER Rotate
  Replace the generated tokens and passwords with new ones (not the database password).

.PARAMETER DatabasePassword
  Use this as the database password (after changing it inside Postgres). Letters, digits and . _ ~ - only.

.PARAMETER ShowOperatorPassword
  Print the console login (user and password) once, so you can sign in. Do not share it.

.PARAMETER DryRun
  Validate against the API server (kubectl --dry-run=server) and create nothing.
#>
[CmdletBinding()]
param(
  [string]$Kubeconfig,
  [string]$Context,
  [switch]$SkipMonitoring,
  [switch]$Rotate,
  [string]$DatabasePassword,
  [switch]$ShowOperatorPassword,
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
function Fail([string]$Message) { Write-Host $Message -ForegroundColor Red; exit 1 }

if (-not (Get-Command kubectl -ErrorAction SilentlyContinue)) { Fail 'kubectl was not found on PATH.' }
if ($DatabasePassword -and $DatabasePassword -notmatch '^[A-Za-z0-9._~-]{8,}$') {
  Fail '-DatabasePassword must be at least 8 characters from letters, digits and . _ ~ - (it goes into a URL).'
}

$base = @()
if ($Kubeconfig) { $base += @('--kubeconfig', $Kubeconfig) }
if ($Context) { $base += @('--context', $Context) }

function New-Hex([int]$Bytes) {
  $buffer = New-Object byte[] $Bytes
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try { $rng.GetBytes($buffer) } finally { $rng.Dispose() }
  return (($buffer | ForEach-Object { $_.ToString('x2') }) -join '')
}

# Windows PowerShell 5.1 turns a native command's stderr into a terminating error under
# $ErrorActionPreference = 'Stop', and "NotFound" is an ordinary answer for these lookups: so they run with
# 'Continue' and judge by the exit code instead.
function Secret-Exists([string]$Namespace, [string]$Name) {
  $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { & kubectl @base -n $Namespace get secret $Name -o name 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) }
  finally { $ErrorActionPreference = $previous }
}

# One key of an existing Secret, or $null.
function Read-Key([string]$Namespace, [string]$Name, [string]$Key) {
  $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { $encoded = & kubectl @base -n $Namespace get secret $Name -o "jsonpath={.data.$Key}" 2>$null; $code = $LASTEXITCODE }
  finally { $ErrorActionPreference = $previous }
  if ($code -ne 0 -or -not $encoded) { return $null }
  return [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded))
}

function Namespace-Exists([string]$Name) {
  $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { & kubectl @base get namespace $Name -o name 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) }
  finally { $ErrorActionPreference = $previous }
}

function Ensure-Namespace([string]$Name) {
  if (Namespace-Exists $Name) { return $true }
  if ($DryRun) { Write-Host "  would create namespace $Name"; return $false }
  & kubectl @base create namespace $Name | Out-Null
  return $true
}

# Sends the Secret to kubectl on stdin: the values never touch the disk or a command line.
function Apply-Secret([string]$Namespace, [string]$Name, [System.Collections.Specialized.OrderedDictionary]$Data) {
  $lines = @('apiVersion: v1', 'kind: Secret', 'metadata:', "  name: $Name", "  namespace: $Namespace", 'type: Opaque', 'stringData:')
  foreach ($key in $Data.Keys) { $lines += ('  {0}: "{1}"' -f $key, $Data[$key]) }
  $kubectlArgs = @('apply', '-f', '-')
  if ($DryRun) { $kubectlArgs += '--dry-run=server' }
  ($lines -join "`n") | & kubectl @base @kubectlArgs | Out-Null
  if ($LASTEXITCODE -ne 0) { Fail "kubectl could not apply the Secret $Namespace/$Name." }
}

$summary = New-Object System.Collections.Generic.List[string]
function Note([string]$Text) { $summary.Add($Text); Write-Host "  $Text" }

Write-Host ('Cluster: ' + $(if ($Kubeconfig) { $Kubeconfig } else { (& kubectl @base config current-context) }))
if ($DryRun) { Write-Host 'Dry run: validating against the API server; nothing is created.' -ForegroundColor Yellow }

$haveIncidentgpt = Ensure-Namespace 'incidentgpt'
$haveMonitoring = $true
if (-not $SkipMonitoring) { $haveMonitoring = Ensure-Namespace 'monitoring' }

# ---- the database password: kept, supplied, or generated for a fresh cluster -----------------------------------
$pgExists = $haveIncidentgpt -and (Secret-Exists 'incidentgpt' 'postgres-credentials')
if ($DatabasePassword) { $dbPassword = $DatabasePassword }
elseif ($pgExists) {
  $dbPassword = Read-Key 'incidentgpt' 'postgres-credentials' 'POSTGRES_PASSWORD'
  if (-not $dbPassword) { Fail 'postgres-credentials exists but has no POSTGRES_PASSWORD. Fix it, or pass -DatabasePassword.' }
} else { $dbPassword = New-Hex 24 }
$databaseUrl = "postgresql://incidentgpt:$dbPassword@postgres.incidentgpt.svc.cluster.local:5432/incidentgpt"

if ($pgExists -and -not $DatabasePassword) {
  Note 'incidentgpt/postgres-credentials: kept (the database password is never changed here)'
} else {
  $pg = [ordered]@{ POSTGRES_USER = 'incidentgpt'; POSTGRES_PASSWORD = $dbPassword; POSTGRES_DB = 'incidentgpt' }
  Apply-Secret 'incidentgpt' 'postgres-credentials' $pg
  Note ('incidentgpt/postgres-credentials: ' + $(if ($pgExists) { 'updated to the supplied password' } else { 'created' }))
}

# ---- Core's Secret: console login, session secret, API token, internal token --------------------------------------
$coreExists = $haveIncidentgpt -and (Secret-Exists 'incidentgpt' 'incidentgpt-core-secrets')
$keep = $coreExists -and -not $Rotate
function Core-Value([string]$Key, [scriptblock]$Generate) {
  if ($keep) { $existing = Read-Key 'incidentgpt' 'incidentgpt-core-secrets' $Key; if ($existing) { return $existing } }
  return (& $Generate)
}
$operatorUser = Core-Value 'INCIDENTGPT_OPERATOR_USER' { 'operator' }
$operatorPassword = Core-Value 'INCIDENTGPT_OPERATOR_PASSWORD' { New-Hex 16 }
$sessionSecret = Core-Value 'INCIDENTGPT_SESSION_SECRET' { New-Hex 32 }
$apiTokens = Core-Value 'INCIDENTGPT_API_TOKENS' { 'read:' + (New-Hex 24) }
$internalToken = Core-Value 'INCIDENTGPT_INTERNAL_TOKEN' { New-Hex 32 }

if ($keep -and -not $DatabasePassword) {
  Note 'incidentgpt/incidentgpt-core-secrets: kept'
} else {
  $core = [ordered]@{
    DATABASE_URL                  = $databaseUrl
    INCIDENTGPT_OPERATOR_USER     = $operatorUser
    INCIDENTGPT_OPERATOR_PASSWORD = $operatorPassword
    INCIDENTGPT_SESSION_SECRET    = $sessionSecret
    INCIDENTGPT_API_TOKENS        = $apiTokens
    INCIDENTGPT_INTERNAL_TOKEN    = $internalToken
  }
  Apply-Secret 'incidentgpt' 'incidentgpt-core-secrets' $core
  Note ('incidentgpt/incidentgpt-core-secrets: ' + $(if ($coreExists) { if ($Rotate) { 'rotated' } else { 'database URL updated' } } else { 'created' }))
}

# ---- the Watcher's Secret: the same database URL and the same internal token ---------------------------------------
$watcherExists = $haveIncidentgpt -and (Secret-Exists 'incidentgpt' 'watcher-secrets')
if ($watcherExists -and -not $Rotate -and -not $DatabasePassword) {
  Note 'incidentgpt/watcher-secrets: kept'
} else {
  Apply-Secret 'incidentgpt' 'watcher-secrets' ([ordered]@{ DATABASE_URL = $databaseUrl; INCIDENTGPT_INTERNAL_TOKEN = $internalToken })
  Note ('incidentgpt/watcher-secrets: ' + $(if ($watcherExists) { 'updated' } else { 'created' }))
}

# ---- Alertmanager's token (the same internal token) and Grafana's admin login -----------------------------------------
if (-not $SkipMonitoring) {
  if (-not $haveMonitoring) {
    Note 'monitoring/alertmanager-internal-token, monitoring/grafana-admin: would be created with the namespace'
  } else {
    $amExists = Secret-Exists 'monitoring' 'alertmanager-internal-token'
    if ($amExists -and -not $Rotate) { Note 'monitoring/alertmanager-internal-token: kept' }
    else {
      Apply-Secret 'monitoring' 'alertmanager-internal-token' ([ordered]@{ token = $internalToken })
      Note ('monitoring/alertmanager-internal-token: ' + $(if ($amExists) { 'rotated' } else { 'created' }))
    }
    $grafanaExists = Secret-Exists 'monitoring' 'grafana-admin'
    if ($grafanaExists -and -not $Rotate) { Note 'monitoring/grafana-admin: kept' }
    else {
      Apply-Secret 'monitoring' 'grafana-admin' ([ordered]@{ 'admin-user' = 'admin'; 'admin-password' = (New-Hex 16) })
      Note ('monitoring/grafana-admin: ' + $(if ($grafanaExists) { 'rotated' } else { 'created' }))
    }
  }
}

if ($ShowOperatorPassword -and -not $DryRun) {
  Write-Host ''
  Write-Host 'Console login (do not share it):' -ForegroundColor Cyan
  Write-Host "  user:     $operatorUser"
  Write-Host "  password: $operatorPassword"
}

Write-Host ''
if ($DryRun) {
  Write-Host 'Nothing was created (dry run).' -ForegroundColor Yellow
} else {
  Write-Host 'Done. Pods that read these Secrets only see changes after a restart, e.g.:'
  Write-Host '  kubectl -n incidentgpt rollout restart deploy/incidentgpt-core deploy/watcher'
  Write-Host 'The Alertmanager webhook and the evaluation harness need the internal token too:'
  Write-Host '  the Alertmanager Secret was written above; for the harness set $env:INCIDENTGPT_INTERNAL_TOKEN.'
}
