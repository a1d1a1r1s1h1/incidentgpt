<#
.SYNOPSIS
  Check the Lovable reasoning proxy (ADR-009) end to end. Sends nothing about any incident.

.DESCRIPTION
  Three calls to the Lovable app's /api/reason route, each reported PASS or FAIL:
    1. GET: the pinned model, and which Gemini models the gateway lists. Finds a wrong model id before a run.
    2. POST a tiny prompt ("Reply with the single word OK."): the token, the gateway key, the model and
       the credits all work.
    3. POST a tiny tool-calling prompt: the gateway accepts a function schema and returns a tool call, which
       is what the reasoning engine depends on.
  Only a fixed test prompt is sent. It needs INCIDENTGPT_REASONING_PROXY_TOKEN in the environment (it is
  never printed) and the route published with the same secret set in Lovable.

.PARAMETER Url
  The route. Defaults to INCIDENTGPT_LOVABLE_URL, then https://incidentgpt.lovable.app/api/reason.

.PARAMETER Model
  The model to ask for. Default google/gemini-3.8-flash.
#>
[CmdletBinding()]
param(
  [string]$Url = $(if ($env:INCIDENTGPT_LOVABLE_URL) { $env:INCIDENTGPT_LOVABLE_URL } else { 'https://incidentgpt.lovable.app/api/reason' }),
  [string]$Model = 'google/gemini-3.8-flash'
)

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
# This window's variable first; else the one saved for the user, so a terminal opened before it was saved works.
$token = if ($env:INCIDENTGPT_REASONING_PROXY_TOKEN) { $env:INCIDENTGPT_REASONING_PROXY_TOKEN } else { [Environment]::GetEnvironmentVariable('INCIDENTGPT_REASONING_PROXY_TOKEN', 'User') }
if (-not $token) {
  Write-Host 'INCIDENTGPT_REASONING_PROXY_TOKEN is not set in this window. Set it first (docs/hosted-frontend.md, "Gemini Flash through the Lovable gateway").' -ForegroundColor Red
  exit 2
}

function Invoke-Proxy([string]$Method, [object]$Body) {
  $started = Get-Date
  $arguments = @{
    Uri = $Url; Method = $Method; UseBasicParsing = $true; TimeoutSec = 120
    Headers = @{ Authorization = "Bearer $token" }
  }
  if ($Body) { $arguments.Body = ($Body | ConvertTo-Json -Depth 12 -Compress); $arguments.ContentType = 'application/json' }
  try {
    $response = Invoke-WebRequest @arguments
    return @{ Status = [int]$response.StatusCode; Text = $response.Content; Seconds = ((Get-Date) - $started).TotalSeconds }
  } catch {
    $status = 0; $text = $_.Exception.Message
    if ($_.Exception.Response) {
      $status = [int]$_.Exception.Response.StatusCode
      try { $text = (New-Object IO.StreamReader($_.Exception.Response.GetResponseStream())).ReadToEnd() } catch { }
    }
    return @{ Status = $status; Text = $text; Seconds = ((Get-Date) - $started).TotalSeconds }
  }
}

function Show([string]$Name, [bool]$Ok, [string]$Detail) {
  Write-Host ('{0,-5} {1}: {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

$failed = 0
Write-Host "Route: $Url   Model asked for: $Model"

# 1. The setup check.
$r = Invoke-Proxy 'GET' $null
if ($r.Status -eq 200) {
  $info = $r.Text | ConvertFrom-Json
  $listed = if ($null -eq $info.gateway_models) { "the gateway would not list its models ($($info.models_error))" } else { "gateway lists: $($info.gateway_models -join ', ')" }
  Show 'setup' $true "pinned $($info.model); $listed"
  if ($null -ne $info.gateway_models -and $info.gateway_models -notcontains $Model) {
    Write-Host "      '$Model' is NOT in that list. Use one of them: --lovable-model / INCIDENTGPT_LLM_MODEL." -ForegroundColor Yellow
  }
} else {
  Show 'setup' $false "HTTP $($r.Status): $(($r.Text -replace '\s+', ' ').Substring(0, [Math]::Min(200, $r.Text.Length)))"
  if ($r.Status -eq 401) { Write-Host '      The token here does not match the secret in Lovable.' -ForegroundColor Yellow }
  if ($r.Status -eq 503) { Write-Host '      The route has no secret yet, or the new version is not published.' -ForegroundColor Yellow }
  if ($r.Status -eq 404) { Write-Host '      The route does not exist: merge the frontend branch and publish.' -ForegroundColor Yellow }
  exit 1
}

# 2. A tiny prompt.
$r = Invoke-Proxy 'POST' @{ model = $Model; max_tokens = 20; messages = @(@{ role = 'user'; content = 'Reply with the single word OK.' }) }
if ($r.Status -eq 200) {
  $data = $r.Text | ConvertFrom-Json
  $reply = ($data.choices[0].message.content -replace '\s+', ' ').Trim()
  Show 'prompt' $true ("{0:N1}s, replied '{1}', tokens {2} in / {3} out" -f $r.Seconds, $reply, $data.usage.prompt_tokens, $data.usage.completion_tokens)
} else {
  $failed++
  Show 'prompt' $false "HTTP $($r.Status): $(($r.Text -replace '\s+', ' ').Substring(0, [Math]::Min(240, $r.Text.Length)))"
  if ($r.Status -eq 402) { Write-Host '      Out of Lovable AI credits.' -ForegroundColor Yellow }
  if ($r.Status -eq 429) { Write-Host '      Rate limited: wait a minute.' -ForegroundColor Yellow }
}

# 3. A tiny tool call.
$tool = @{ type = 'function'; function = @{ name = 'record_word'; description = 'Record a word.'; parameters = @{ type = 'object'; properties = @{ word = @{ type = 'string' } }; required = @('word') } } }
$r = Invoke-Proxy 'POST' @{ model = $Model; max_tokens = 60; tools = @($tool); tool_choice = 'auto'; messages = @(@{ role = 'user'; content = 'Call record_word with the word ok.' }) }
if ($r.Status -eq 200) {
  $data = $r.Text | ConvertFrom-Json
  $call = $data.choices[0].message.tool_calls | Select-Object -First 1
  if ($call -and $call.function.name -eq 'record_word') {
    Show 'tool call' $true ("{0:N1}s, called {1}({2})" -f $r.Seconds, $call.function.name, $call.function.arguments)
  } else {
    $failed++
    Show 'tool call' $false 'the model answered in text and made no tool call; the reasoning engine needs one'
  }
} else {
  $failed++
  Show 'tool call' $false "HTTP $($r.Status): $(($r.Text -replace '\s+', ' ').Substring(0, [Math]::Min(240, $r.Text.Length)))"
}

if ($failed -eq 0) { Write-Host 'The proxy works. Set INCIDENTGPT_LLM_PROVIDER=lovable to use it.' -ForegroundColor Green; exit 0 }
Write-Host "$failed check(s) failed." -ForegroundColor Red
exit 1
