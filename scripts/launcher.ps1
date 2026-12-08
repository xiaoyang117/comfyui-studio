param(
    [switch]$Stop,
    [switch]$NoBrowser,
    [string]$PublicUrl = '',
    [ValidateRange(1,65535)][int]$Port = 8818
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

if (-not $Stop -and -not (Test-Path -LiteralPath (Join-Path $projectRoot '.venv\Scripts\python.exe'))) {
    Write-Host '首次运行，正在自动安装运行依赖...' -ForegroundColor Cyan
    & (Join-Path $PSScriptRoot 'start.ps1') -Setup
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

& (Join-Path $PSScriptRoot 'public-workbench.ps1') -Stop:$Stop -NoBrowser:$NoBrowser -Port $Port -PublicUrl $PublicUrl
exit $LASTEXITCODE
