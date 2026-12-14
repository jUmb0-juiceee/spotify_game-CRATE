param([switch]$StopDatabase)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    $runtimeArgs = @('run', '--locked', 'python', 'scripts/local_runtime.py', 'stop')
    if ($StopDatabase) { $runtimeArgs += '--stop-database' }
    & uv @runtimeArgs
    if ($LASTEXITCODE -ne 0) { throw 'CRATE shutdown failed.' }
} finally { Pop-Location }
