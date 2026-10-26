<#
.SYNOPSIS
  Replay the stored trials against the local Ollama model, one pipeline configuration after another.

.DESCRIPTION
  Each configuration is `python -m evaluation.cli replay <configuration> --provider ollama`. It is safe to stop
  and start again: a finished trial is kept, and a trial that failed on the model (a timeout, the laptop asleep)
  is tried again. Records go to apps/evaluation/replay_trials/<configuration>/ and each one names the model that
  produced it. Claude results need their own folder (`--replay-dir`); the replay command refuses to mix them.

  A configuration takes about two hours on this laptop (about two minutes a trial), so the script
    * waits for AC power before it starts and before each pass (a GPU run flattens the battery in under an hour),
    * keeps the laptop awake while it runs (the screen may still turn off),
    * stops cleanly on Ctrl-C.
  Do not run a trial or the demo at the same time: on this laptop a model run has coincided with fault-free
  incidents. Needs the Ollama model pulled (`ollama pull qwen2.5:7b-instruct`).

.PARAMETER Configurations
  The rows to run, in order. The default does the cheap ones first: llm_only and rules_llm only need the trials
  that have no record yet (minutes), then llm_rag and full (about two hours each). ml_llm is not built.

.PARAMETER Model
  The Ollama model tag. Changing it starts a new set of results: records from another model are refused, so
  point --replay-dir elsewhere (run the replay command by hand).

.PARAMETER AllowBattery
  Run on battery too. Not recommended.

.PARAMETER MaxPasses
  How many times to retry a configuration that still has trials failed on the model (default 3).

.PARAMETER DryRun
  Print what would run, and the power and model checks, and run nothing.
#>
[CmdletBinding()]
param(
  [string[]]$Configurations = @('llm_only', 'rules_llm', 'llm_rag', 'full'),
  [string]$Model = 'qwen2.5:7b-instruct',
  [switch]$AllowBattery,
  [int]$MaxPasses = 3,
  [switch]$DryRun
)

# `powershell -File replay-ollama.ps1 -Configurations a,b` delivers one string, "a,b": split it.
$Configurations = @($Configurations | ForEach-Object { $_ -split ',' } | Where-Object { $_ })

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $repo
$venv = Join-Path $repo '.venv\Scripts\python.exe'
$python = if (Test-Path $venv) { $venv } else { 'python' }

function Test-OnAcPower {
  $battery = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue
  if (-not $battery) { return $true }   # no battery: a desktop
  # 2 on AC, 3 fully charged, 6-9 charging; 1, 4, 5, 10, 11 are discharging or low.
  return [bool](@($battery | Where-Object { $_.BatteryStatus -in 2, 3, 6, 7, 8, 9 }).Count)
}

function Wait-ForPower {
  if ($AllowBattery) { return }
  $said = $false
  while (-not (Test-OnAcPower)) {
    if (-not $said) { Write-Host 'On battery: waiting for AC power (Ctrl-C to stop).'; $said = $true }
    Start-Sleep -Seconds 30
  }
}

function Get-ProviderFailures([string]$Configuration) {
  $dir = Join-Path $repo "apps\evaluation\replay_trials\$Configuration"
  if (-not (Test-Path $dir)) { return 0 }
  return @(Get-ChildItem $dir -Filter 'REPLAY-*.json' | Where-Object {
      ((Get-Content $_.FullName -Raw | ConvertFrom-Json).excluded_reason) -like 'LLM provider request failed*'
    }).Count
}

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
Wake-Ollama
$present = (ollama list | Out-String) -match [regex]::Escape($Model)

Write-Host "Model: $Model ($(if ($present) { 'pulled' } else { 'NOT PULLED: run  ollama pull ' + $Model }))"
$serverVersion = try { (Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/version' -TimeoutSec 5).version } catch { 'unknown' }
Write-Host "Ollama server: $serverVersion (docs/experiments/evaluation-validity.md, section 8: a change of version splits a row)"
Write-Host "Rows:  $($Configurations -join ', ')"
Write-Host "Power: $(if (Test-OnAcPower) { 'AC' } else { 'battery' })"
if ($DryRun) { Write-Host 'Dry run: nothing started.'; return }
if (-not $present) { throw "Model $Model is not pulled. Run: ollama pull $Model" }

if (-not ('IncidentGpt.Power' -as [type])) {
  Add-Type -Namespace IncidentGpt -Name Power -MemberDefinition '[System.Runtime.InteropServices.DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags);'
}
# ES_CONTINUOUS | ES_SYSTEM_REQUIRED: the laptop does not sleep while this runs. Decimal on purpose: Windows
# PowerShell 5.1 reads 0x80000001 as a negative Int32, which will not convert to the UInt32 the call takes.
$awake = [IncidentGpt.Power]::SetThreadExecutionState([uint32]2147483649)
if ($awake -eq 0) { Write-Warning 'Could not stop the laptop sleeping; keep it awake yourself.' }
try {
  foreach ($configuration in $Configurations) {
    for ($pass = 1; $pass -le $MaxPasses; $pass++) {
      Wait-ForPower
      Write-Host ("[{0}] {1}, pass {2}" -f (Get-Date -Format 'HH:mm'), $configuration, $pass)
      & $python -m evaluation.cli replay $configuration --provider ollama --ollama-model $Model
      if ($LASTEXITCODE -ne 0) { throw "replay $configuration stopped with exit code $LASTEXITCODE" }
      $failed = Get-ProviderFailures $configuration
      if ($failed -eq 0) { break }
      Write-Host "$failed trial(s) failed on the model; trying them again."
    }
  }
  & $python -m evaluation.cli compare
  Write-Host "Done. New records are in apps\evaluation\replay_trials\ (not committed)."
}
finally {
  [void][IncidentGpt.Power]::SetThreadExecutionState([uint32]2147483648)
}
