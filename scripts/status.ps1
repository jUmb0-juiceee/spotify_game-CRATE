$ErrorActionPreference = 'Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    & uv run --locked python scripts/local_runtime.py status
    if ($LASTEXITCODE -ne 0) { throw 'CRATE is not ready. See data/runtime/startup.log.' }
} finally { Pop-Location }
