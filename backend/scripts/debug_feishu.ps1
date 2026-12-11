param(
    [ValidateRange(1, 1440)][int]$Minutes = 120,
    [switch]$NoBreak
)
$ErrorActionPreference = 'Stop'
$backendDirectory = Split-Path -Parent $PSScriptRoot
$debugFile = Join-Path $PSScriptRoot 'debug_feishu.py'
Push-Location $backendDirectory
try {
    # Reuse the installed image/config; mount only this read-only debugging entry.
    # The normal feishu service remains running. This container is removed on exit.
    $dockerArguments = @('compose', 'run', '--rm', '--no-deps')
    if ($NoBreak) { $dockerArguments += '-T' }
    $dockerArguments += @('--volume', "${debugFile}:/app/scripts/debug_feishu.py:ro",
                         'feishu', 'python', '-m', 'scripts.debug_feishu', '--minutes', "$Minutes")
    if ($NoBreak) { $dockerArguments += '--no-break' }
    & docker @dockerArguments
    if ($LASTEXITCODE -ne 0) { throw '真实飞书调试未完成，请查看上方错误。' }
} finally {
    Pop-Location
}
