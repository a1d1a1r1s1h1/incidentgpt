<#
.SYNOPSIS
  Start the shadow reasoning pieces in their OWN windows: the Postgres forward and the worker.

.DESCRIPTION
    1. kubectl port-forward to Postgres (localhost:5432, local only)
    2. shadow-worker.ps1 : the worker that polls for converged incidents (see its help for the settings)

  Separate windows keep them running if the terminal that launched them is closed. Close a window (or press
  Ctrl-C in it) to stop that part. Stop the worker before a live trial or the demo injection.
#>
param([ValidateSet('shadow', 'ai')][string]$Mode = 'ai')

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

Start-Process -FilePath powershell -WorkingDirectory $repo -ArgumentList '-NoProfile', '-NoExit', '-Command', 'kubectl -n incidentgpt port-forward svc/postgres 5432:5432'
Start-Sleep -Seconds 6
Start-Process -FilePath powershell -WorkingDirectory $repo -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-File', (Join-Path $PSScriptRoot 'shadow-worker.ps1'), '-Mode', $Mode
Write-Host "Started: Postgres forward, reasoning worker in '$Mode' mode (two windows). Leave them open."
if ($Mode -eq 'shadow') { Write-Host 'SHADOW MODE: its answers are NOT the diagnosis. Run without -Mode (or -Mode ai) for the AI to decide.' -ForegroundColor Yellow }
