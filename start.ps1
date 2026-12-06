$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$runDir = Join-Path $root ".local\run"
$backendPidFile = Join-Path $runDir "backend.pid"
$frontendPidFile = Join-Path $runDir "frontend.pid"
$roles = Join-Path $root ".local\stage7\roles.json"
$db = Join-Path $root ".local\stage7\db"
$backendLog = Join-Path $runDir "backend.log"
$backendErr = Join-Path $runDir "backend.err.log"
$frontendLog = Join-Path $runDir "frontend.log"
$frontendErr = Join-Path $runDir "frontend.err.log"
$backendPort = 8765
$frontendPort = 5173
$url = "http://127.0.0.1:$frontendPort"

New-Item -ItemType Directory -Force -Path $runDir | Out-Null
if (-not (Test-Path $roles)) { Write-Host "First run setup.bat." -ForegroundColor Yellow; exit 1 }

function Test-Url {
    param([string]$Address)
    try { $response = Invoke-WebRequest -UseBasicParsing -Uri $Address -TimeoutSec 2; return $response.StatusCode -lt 400 } catch { return $false }
}

function Get-AlivePid {
    param([string]$File)
    if (-not (Test-Path $File)) { return $null }
    $value = (Get-Content $File -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($value -match '^\d+$') {
        $process = Get-Process -Id ([int]$value) -ErrorAction SilentlyContinue
        if ($process) { return [int]$value }
    }
    Remove-Item $File -Force -ErrorAction SilentlyContinue
    return $null
}

$backendAlive = Test-Url "http://127.0.0.1:$backendPort/health"
$frontendAlive = Test-Url $url
if ($backendAlive -and $frontendAlive) {
    Start-Process $url
    Write-Host "Zavozu Byt! is already running: $url"
    exit 0
}

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
$python = if (Test-Path $venvPython) { $venvPython } elseif (Get-Command python -ErrorAction SilentlyContinue) { "python" } else { $null }
if (-not $python) { Write-Host "Python environment missing. Run setup.bat first." -ForegroundColor Red; exit 1 }
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { Write-Host "Node.js/npm missing. Run setup.bat after installing Node.js." -ForegroundColor Red; exit 1 }

if (-not $backendAlive) {
    $backend = Start-Process -FilePath $python -ArgumentList @("-m","zavoz.service","serve-tenants","--port",$backendPort,"--tenant-tokens",$roles,"--state-dir",$db) -WorkingDirectory $root -PassThru -WindowStyle Hidden -RedirectStandardOutput $backendLog -RedirectStandardError $backendErr
    $backend.Id | Set-Content $backendPidFile
}
if (-not $frontendAlive) {
    $frontend = Start-Process -FilePath "npm.cmd" -ArgumentList @("--prefix","frontend","run","dev","--","--host","127.0.0.1","--port",$frontendPort) -WorkingDirectory $root -PassThru -WindowStyle Hidden -RedirectStandardOutput $frontendLog -RedirectStandardError $frontendErr
    $frontend.Id | Set-Content $frontendPidFile
}

for ($i = 0; $i -lt 60; $i++) {
    if ((Test-Url "http://127.0.0.1:$backendPort/health") -and (Test-Url $url)) {
        Start-Process $url
        Write-Host "Zavozu Byt! is running: $url"
        exit 0
    }
    Start-Sleep -Milliseconds 500
}
Write-Host "Services did not become ready. Run stop.bat, then setup.bat or start.bat again." -ForegroundColor Red
foreach ($log in @($backendLog,$backendErr,$frontendLog,$frontendErr)) {
    if (Test-Path $log) {
        Write-Host "Log: $log"
        Get-Content $log -Tail 40 -ErrorAction SilentlyContinue
    }
}
exit 1
