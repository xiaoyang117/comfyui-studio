param(
    [switch]$Stop,
    [switch]$Force,
    [switch]$NoBrowser,
    [string]$PublicUrl = '',
    [ValidateRange(1,65535)][int]$Port = 8818
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$statePath = Join-Path $projectRoot 'data\public-workbench.json'
$logRoot = Join-Path $projectRoot 'data\logs'
$stateDirectory = Split-Path -Parent $statePath
New-Item -ItemType Directory -Force -Path $stateDirectory | Out-Null
# Prevent two simultaneous launches or a start/stop race from replacing each
# other's ownership records. The operating system releases this on exit.
$launchLock = [System.IO.File]::Open((Join-Path $stateDirectory 'public-launch.lock'), [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)

function Find-OwnedProcess($record) {
    if (-not $record) { return $null }
    try {
        $candidate = Get-Process -Id $record.pid -ErrorAction SilentlyContinue
        if (-not $candidate) { return $null }
        if ($candidate.StartTime.ToUniversalTime().Ticks.ToString() -ne $record.started -or
            $candidate.Path -ne $record.path) { return $null }
        return $candidate
    } catch { return $null }
}

function Stop-OwnedProcess($record) {
    $candidate = Find-OwnedProcess $record
    if (-not $candidate) { return }
    # The venv launcher may have one Python child. Stop only descendants of
    # this verified process, never unrelated Python or cloudflared instances.
    $inventory = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    $descendants = New-Object System.Collections.Generic.List[object]
    $visited = New-Object 'System.Collections.Generic.HashSet[int]'
    [void]$visited.Add($candidate.Id)
    $parents = @($candidate.Id)
    while ($parents.Count -gt 0) {
        $next = @($inventory | Where-Object { $_.ParentProcessId -in $parents })
        $accepted = @()
        foreach ($item in $next) {
            if (-not $visited.Add([int]$item.ProcessId)) { continue }
            try {
                $process = Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue
                if ($process -and $item.ExecutablePath -and $item.CreationDate -and
                $process.Path -eq $item.ExecutablePath -and $process.StartTime -ge $candidate.StartTime -and
                [Math]::Abs(($process.StartTime.ToUniversalTime() - $item.CreationDate.ToUniversalTime()).TotalMilliseconds) -lt 1) {
                    $descendants.Add((Process-Record $process))
                    $accepted += [int]$item.ProcessId
                }
            } catch { }
        }
        $parents = $accepted
    }
    for ($index = $descendants.Count - 1; $index -ge 0; $index--) {
        $child = Find-OwnedProcess $descendants[$index]
        if ($child) { try { $child.Kill() } catch { } }
    }
    try { $candidate.Kill() } catch { }
}

function Process-Record($process) {
    return @{pid=$process.Id; path=$process.Path; started=$process.StartTime.ToUniversalTime().Ticks.ToString()}
}

function Save-State($webRecord, $stage) {
    $temporaryPath = Join-Path $stateDirectory ('public-workbench.' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        @{web=$webRecord;public_url=$PublicUrl;port=$Port;stage=$stage} | ConvertTo-Json -Depth 3 | Set-Content -Encoding UTF8 -LiteralPath $temporaryPath
        Move-Item -LiteralPath $temporaryPath -Destination $statePath -Force
    } finally {
        if (Test-Path -LiteralPath $temporaryPath) { Remove-Item -LiteralPath $temporaryPath }
    }
}

try {
$state = if (Test-Path -LiteralPath $statePath) { Get-Content -Raw -LiteralPath $statePath | ConvertFrom-Json } else { $null }
if ($Stop) {
    $runningWeb = Find-OwnedProcess $state.web
    if ($runningWeb) {
        $managementUrl = "http://127.0.0.1:$($state.port)"
        $browserSession = New-Object Microsoft.PowerShell.Commands.WebRequestSession
        try {
            $bootstrap = Invoke-WebRequest -UseBasicParsing -Uri "$managementUrl/api/bootstrap" -WebSession $browserSession -TimeoutSec 3
            $token = ($bootstrap.Content | ConvertFrom-Json).token
            Invoke-WebRequest -UseBasicParsing -Uri "$managementUrl/api/server/stop" -Method Post -WebSession $browserSession -TimeoutSec 5 -ContentType 'application/json' -Headers @{'Origin'=$managementUrl;'X-Studio-Session'=$token} -Body (@{force=[bool]$Force} | ConvertTo-Json -Compress) | Out-Null
        } catch {
            if (-not $Force) { throw 'The workbench could not stop safely. Wait for active tasks, or use -Stop -Force.' }
        }
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            Start-Sleep -Milliseconds 200
            if (-not (Find-OwnedProcess $state.web)) { break }
        }
        if ((Find-OwnedProcess $state.web) -and -not $Force) {
            throw 'The workbench is still shutting down. Run stop again shortly.'
        }
    }
    Stop-OwnedProcess $state.web
    if (Test-Path -LiteralPath $statePath) { Remove-Item -LiteralPath $statePath }
    Write-Host 'Workbench stopped. ComfyUI and the tunnel were not touched.'
    exit 0
}

$webProcess = Find-OwnedProcess $state.web
if ($webProcess) {
    if ($state.port -ne $Port) { throw "The workbench is already running on port $($state.port)." }
    $localUrl = "http://127.0.0.1:$Port/"
    Write-Host "Workbench is already running: $localUrl"
    if (-not $NoBrowser) { Start-Process $localUrl }
    exit 0
}

if ($PublicUrl) {
    $publicUri = [Uri]$PublicUrl
    if ($publicUri.Scheme -notin @('http','https') -or $publicUri.AbsolutePath -ne '/' -or $publicUri.Query -or $publicUri.UserInfo) {
        throw 'PublicUrl must be a complete http/https origin without a path.'
    }
}
if (([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq $Port }).Count -gt 0) {
    throw "Port $Port is already occupied; the existing service was not stopped."
}
New-Item -ItemType Directory -Force -Path $logRoot | Out-Null
$webProcess = $null
$webRecord = $null
try {
    $webArgs = @('main.py','--host','0.0.0.0','--port',$Port.ToString(),'--no-browser')
    if ($PublicUrl) { $webArgs += @('--public-url',$PublicUrl) }
    $webProcess = Start-Process -FilePath $pythonPath -ArgumentList $webArgs -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logRoot 'public-web.stdout.log') -RedirectStandardError (Join-Path $logRoot 'public-web.stderr.log')
    $webRecord = Process-Record $webProcess
    Save-State $webRecord 'starting'
    $ready = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        Start-Sleep -Milliseconds 200
        $webProcess.Refresh()
        if ($webProcess.HasExited) { throw 'The workbench did not start. See data/logs/public-web.stderr.log.' }
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/" -TimeoutSec 2
            if ($response.StatusCode -eq 200) { $ready = $true; break }
        } catch { }
    }
    if (-not $ready) { throw 'The workbench did not become ready.' }
    Save-State $webRecord 'running'
    $localUrl = "http://127.0.0.1:$Port/"
    Write-Host "Local management: $localUrl"
    Write-Host 'The workbench does not start or stop the tunnel.'
    if (-not $NoBrowser) { Start-Process $localUrl }
} catch {
    if ($webRecord) { Stop-OwnedProcess $webRecord }
    if (Test-Path -LiteralPath $statePath) { Remove-Item -LiteralPath $statePath }
    throw
}
} finally {
    $launchLock.Dispose()
}
