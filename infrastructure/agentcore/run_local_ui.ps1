# Start the CostLens web UI on this machine.
# Uses the AWS CLI profile and scoped Athena data-lake configuration. The in-process runtime
# avoids stale or unavailable deployed AgentCore artifacts while keeping all cloud reports connected.
# Uses the AWS CLI profile from var/finops-lake.json.
#   powershell -ExecutionPolicy Bypass -File infrastructure/agentcore/run_local_ui.ps1 [-Port 8765] [-MonthlyTokens 2000000]
param([int]$Port = 8765, [int]$MonthlyTokens = 2000000)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$config = Get-Content (Join-Path $root "var\finops-lake.json") -Raw | ConvertFrom-Json
$env:COSTLENS_BACKEND = "cloud"
$env:COSTLENS_RUNTIME = "local"
$env:COSTLENS_ATHENA_SCOPE_FILE = (Join-Path $root "var\athena-scope.json")
$env:COSTLENS_CE_CACHE_DIR = (Join-Path $root "var\ce-cache")  # keeps paid Cost Explorer answers and the call count
$env:COSTLENS_AWS_PROFILE = $config.profile
$env:AWS_PROFILE = $config.profile
$env:COSTLENS_AGENT_MONTHLY_TOKENS = "$MonthlyTokens"
if ($config.pricing) {
    # List prices for the cost estimate on Agent runs; update them if the models or AWS pricing change.
    $env:COSTLENS_MODEL_PRICES = ($config.pricing.models | ConvertTo-Json -Compress -Depth 5)
    $env:COSTLENS_DEFAULT_PRICE_MODEL = "$($config.pricing.default_model)"
    $env:COSTLENS_ATHENA_PRICE_PER_TB = "$($config.pricing.athena_per_tb)"
}
Set-Location (Join-Path $root "application")
Write-Host "CostLens UI: http://127.0.0.1:$Port  (runtime: local Athena)"
python -m costlens serve --db (Join-Path $root "var\costlens-ui.sqlite") --host 127.0.0.1 --port $Port
