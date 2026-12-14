param([ValidateSet('ngrok', 'cloudflare', 'local')][string]$Tunnel = 'ngrok')
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    & uv run --locked python scripts/local_runtime.py start --provider $Tunnel
    if ($LASTEXITCODE -ne 0) { throw 'CRATE startup failed. See data/runtime/startup.log.' }
} finally { Pop-Location }
