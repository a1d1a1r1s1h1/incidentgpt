<#
.SYNOPSIS
  Run the shadow reasoning worker (ADR-007) with settings suited to a laptop.

.DESCRIPTION
  The worker runs BESIDE the pipeline and only appends reasoning_shadow / reasoning_shadow_failed events;
  it never writes a diagnosis, a status or a plan. Leave the window open; Ctrl-C stops it.

  Stop it before a live trial or the demo injection: a model run is heavy, and on this laptop it has coincided
  with fault-free incidents. Start it again afterwards and it picks up the new incident by itself.

  Bounded on purpose: one incident per poll, newest first, only incidents from the last 90 minutes, and a model
  call may take up to 900 s (a shared GPU made one call take 27 minutes). Override any of it with the
  INCIDENTGPT_* variables in docs/running-locally.md (they win over the defaults set here).

  Needs the Postgres port-forward on localhost:5432 (run-shadow.ps1 starts it) and Ollama with the model
  pulled (`ollama pull qwen2.5:7b-instruct`). To use Gemini Flash through the Lovable gateway instead, set
  INCIDENTGPT_LLM_PROVIDER=lovable and INCIDENTGPT_REASONING_PROXY_TOKEN (docs/adr/009-*.md): no local model.

.PARAMETER DryRun
  Reason about each eligible incident and print the result as JSON, write nothing.

.PARAMETER Once
  Process what is eligible now (up to INCIDENTGPT_REASONING_BATCH incidents), then exit instead of polling. Use
  it to light the cards for a few chosen incidents without a worker left running: a model run is heavy and can
  open fault-free incidents, which a polling worker would then pick up in turn.
#>
[CmdletBinding()]
param([switch]$DryRun, [switch]$Once)

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $repo

function Set-Default([string]$Name, [string]$Value) {
  if (-not (Test-Path "Env:$Name")) { Set-Item -Path "Env:$Name" -Value $Value }
}
Set-Default 'INCIDENTGPT_REASONING' 'shadow'
Set-Default 'INCIDENTGPT_REASONING_BATCH' '1'
Set-Default 'INCIDENTGPT_REASONING_POLL_SECONDS' '30'
Set-Default 'INCIDENTGPT_REASONING_LOOKBACK_MINUTES' '90'
# The local kind dev database, reached through the Postgres forward. This is the dev credential already
# documented in docs/running-locally.md (moving it into a Secret is a Sprint 5 hardening task); set
# DATABASE_URL yourself to use anything else.
Set-Default 'DATABASE_URL' 'postgresql://incidentgpt:incidentgpt-dev-password@localhost:5432/incidentgpt'

# Wakes the local Ollama server if it is not running (it does not start by itself after a reboot). Not
# `ollama list | Out-Null`: with the server down that CLI starts the Ollama app as a child that inherits the
# output pipe, so the pipe never closes and the script waits for it forever. Ask the API; if it is down, start
# the app detached and poll.
function Wake-Ollama {
  $url = 'http://127.0.0.1:11434/api/version'
  try { Invoke-RestMethod -Uri $url -TimeoutSec 3 | Out-Null; return } catch { }
  Start-Process -FilePath 'ollama' -ArgumentList 'list' -WindowStyle Hidden
  for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 2
    try { Invoke-RestMethod -Uri $url -TimeoutSec 3 | Out-Null; return } catch { }
  }
  throw 'Ollama did not start within a minute.'
}
# The Lovable proxy token: this window's variable, else the one saved for the user (a terminal opened before it
# was saved does not have it).
if ($env:INCIDENTGPT_LLM_PROVIDER -eq 'lovable' -and -not $env:INCIDENTGPT_REASONING_PROXY_TOKEN) {
  $saved = [Environment]::GetEnvironmentVariable('INCIDENTGPT_REASONING_PROXY_TOKEN', 'User')
  if ($saved) { $env:INCIDENTGPT_REASONING_PROXY_TOKEN = $saved }
}
# Only when Ollama is the provider (the default). With INCIDENTGPT_LLM_PROVIDER=lovable (ADR-009) the model
# runs in the cloud and nothing local needs waking.
if (-not $env:INCIDENTGPT_LLM_PROVIDER -or $env:INCIDENTGPT_LLM_PROVIDER -eq 'ollama') { Wake-Ollama }

$venv = Join-Path $repo '.venv\Scripts\python.exe'
$python = if (Test-Path $venv) { $venv } else { 'python' }
$flags = @()
if ($DryRun) { $flags += '--dry-run' }
if ($Once) { $flags += '--once' }
& $python -m incidentgpt.reasoning.shadow @flags
