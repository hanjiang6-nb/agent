# 故障注入验收：仅在本地专用学习环境运行，会强制结束当前 Worker 进程。
$ErrorActionPreference = 'Stop'
$projectDirectory = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $projectDirectory
$evidenceDirectory = Join-Path $projectDirectory ('var\verification\takeover-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $evidenceDirectory | Out-Null
$verifierName = 'agent-takeover-audit-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
$containerIds = @(docker compose ps -q worker)
if ($LASTEXITCODE -ne 0 -or $containerIds.Count -ne 1) { throw 'Exactly one running Worker is required' }
$workerContainer = $containerIds[0].Trim()
$process = $null
try {
    $arguments = @('compose', 'run', '--rm', '-T', '--no-deps', '--name', $verifierName,
                   '-v', "${evidenceDirectory}:/verification", 'api', 'python', '-m', 'tests.verify_takeover')
    $process = Start-Process -FilePath 'docker' -ArgumentList $arguments -WorkingDirectory $projectDirectory `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $evidenceDirectory 'observer.log') `
        -RedirectStandardError (Join-Path $evidenceDirectory 'observer-errors.log')
    $readyFile = Join-Path $evidenceDirectory 'ready.json'
    $deadline = [DateTime]::UtcNow.AddSeconds(180)
    while (-not (Test-Path -LiteralPath $readyFile)) {
        $process.Refresh()
        if ($process.HasExited) { throw 'Observer exited before interruption point; inspect evidence logs' }
        if ([DateTime]::UtcNow -gt $deadline) { throw 'Timed out waiting for interruption point' }
        Start-Sleep -Milliseconds 100
    }
    $ready = Get-Content -Raw -LiteralPath $readyFile | ConvertFrom-Json
    Write-Output "Checkpoint ready; interrupting task $($ready.run_id)"
    docker kill --signal KILL $workerContainer
    if ($LASTEXITCODE -ne 0) { throw 'Worker kill failed' }
    $state = docker inspect --format '{{json .State}}' $workerContainer | ConvertFrom-Json
    @{ exit_code = $state.ExitCode; container = $workerContainer; finished_at = $state.FinishedAt } |
        ConvertTo-Json | Set-Content -Encoding utf8 -LiteralPath (Join-Path $evidenceDirectory 'killed.tmp')
    Move-Item -LiteralPath (Join-Path $evidenceDirectory 'killed.tmp') -Destination (Join-Path $evidenceDirectory 'killed.json')
    docker compose up -d worker
    if ($LASTEXITCODE -ne 0) { throw 'Worker restart failed' }
    Write-Output 'New Worker started; waiting for the original database lease to expire naturally.'
    $deadline = [DateTime]::UtcNow.AddSeconds(210)
    while (-not $process.HasExited) {
        if ([DateTime]::UtcNow -gt $deadline) { throw 'Takeover verification timed out' }
        Start-Sleep -Milliseconds 500
        $process.Refresh()
    }
    $process.WaitForExit()
    $reportPath = Join-Path $evidenceDirectory 'report.json'
    if (-not (Test-Path -LiteralPath $reportPath)) { throw 'Observer did not produce a report' }
    $report = Get-Content -Raw -LiteralPath $reportPath | ConvertFrom-Json
    if (-not $report.passed) { throw "Takeover failed; inspect $reportPath" }
    Write-Output "Takeover verification passed: $reportPath"
} finally {
    docker compose up -d worker
    $auditContainer = docker ps -q --filter "name=^/${verifierName}$"
    if ($auditContainer) { docker stop $auditContainer | Out-Null }
    docker compose logs --no-color --no-log-prefix worker | Set-Content -Encoding utf8 -LiteralPath (Join-Path $evidenceDirectory 'worker.jsonl')
    $evidenceDirectory | Set-Content -Encoding utf8 -LiteralPath (Join-Path $projectDirectory 'var\verification\latest-takeover.txt')
}
