# Real Feishu + isolated real PostgreSQL audit, then running deployment HTTP checks.
# Requires an authorized text message sent within the last hour. No fake fallback.
$ErrorActionPreference = 'Stop'
$backendDirectory = Split-Path -Parent $PSScriptRoot
$names = @('FEISHU_APP_ID', 'FEISHU_APP_SECRET', 'FEISHU_ALLOWED_CHAT_IDS', 'FEISHU_PROXY')
$previous = @{}
foreach ($name in $names) { $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
Push-Location $backendDirectory
try {
    foreach ($line in Get-Content -LiteralPath '.env') {
        if ($line -match '^([^#=]+)=(.*)$' -and $names -contains $Matches[1].Trim()) {
            [Environment]::SetEnvironmentVariable($Matches[1].Trim(), $Matches[2].Trim().Trim('"').Trim("'"), 'Process')
        }
    }
    docker compose config --quiet
    if ($LASTEXITCODE -ne 0) { throw 'Compose configuration validation failed' }
    $auditOutput = @(docker compose run --rm -T -e FEISHU_APP_ID -e FEISHU_APP_SECRET -e FEISHU_ALLOWED_CHAT_IDS -e FEISHU_PROXY migrate python -m tests.verify_feishu)
    if ($LASTEXITCODE -ne 0) { throw 'Real Feishu replay audit failed' }
    $audit = $auditOutput[-1] | ConvertFrom-Json
    if ($audit.status -ne 'passed') { throw 'Replay audit did not report success' }
    $directory = Join-Path $backendDirectory 'var/verification/feishu-day1'
    New-Item -ItemType Directory -Force -Path $directory | Out-Null
    $audit | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $directory 'replay.json') -Encoding utf8
    Write-Output $auditOutput[-1]
    python scripts/verify_feishu_http.py
    if ($LASTEXITCODE -ne 0) { throw 'Running deployment HTTP verification failed' }
} finally {
    foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process') }
    Pop-Location
}
