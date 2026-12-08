param(
    [switch]$Offline,
    [switch]$Check,
    [switch]$CheckComfy,
    [switch]$Setup,
    [switch]$NoBrowser,
    [string]$HostAddress = '127.0.0.1',
    [string]$PublicUrl = '',
    [ValidateRange(1,65535)][int]$Port = 8189
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$sourcePath = Join-Path $projectRoot 'main.py'
if (-not (Test-Path -LiteralPath $sourcePath)) { throw 'The Web UI source (main.py) is missing.' }

if ($Setup) {
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        if (-not (Get-Command py -ErrorAction SilentlyContinue)) { throw 'Install Python 3.12 with the Windows Python launcher, then run setup again.' }
        & py -3.12 -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
    }
    $requirements = 'requirements-web.txt'
    & $pythonPath -m pip install -r $requirements
    if ($LASTEXITCODE -ne 0) { throw 'Installing dependencies failed; review the pip error above.' }
    Write-Host 'Setup complete. Double-click the launcher to open ComfyStudio Web.'
    exit 0
}
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Run setup first: powershell -ExecutionPolicy Bypass -File scripts/start.ps1 -Setup' }
if (-not ($Check -or $CheckComfy) -and (Get-Process -Name ComfyStudio -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq (Join-Path $projectRoot 'ComfyStudio.exe') })) {
    throw 'Exit the old ComfyStudio app from its tray menu first; do not run both interfaces with the same data.'
}
$launchArgs = @('main.py', '--port', $Port, '--host', $HostAddress)
if ($PublicUrl) { $launchArgs += @('--public-url', $PublicUrl) }
if ($CheckComfy) { $launchArgs += '--check-comfy' }
elseif ($Check) { $launchArgs += '--check' }
elseif ($Offline) { $launchArgs += '--offline' }
if ($NoBrowser) { $launchArgs += '--no-browser' }
& $pythonPath @launchArgs
exit $LASTEXITCODE
