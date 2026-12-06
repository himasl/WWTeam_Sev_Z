$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
Write-Host "Zavozu Byt! setup" -ForegroundColor Cyan

function Resolve-Python {
    $commands = @("py -3.12", "python3.12", "python3.11", "python")
    foreach ($command in $commands) {
        try {
            $exe = $command.Split(" ")[0]
            $args = @()
            if ($command.StartsWith("py ")) { $args = @("-3.12", "-c", "import sys; print(sys.executable)") } else { $args = @("-c", "import sys; print(sys.executable)") }
            $output = & $exe @args 2>$null
            if ($LASTEXITCODE -eq 0 -and $output) { return $output.Trim() }
        } catch {}
    }
    throw "Python 3.11 or 3.12 not found. Install Python 3.12 from python.org and enable Add Python to PATH."
}

try { $python = Resolve-Python } catch { Write-Host $_.Exception.Message -ForegroundColor Red; exit 1 }
Write-Host "Python: $python"
if (-not (Test-Path ".venv")) { & $python -m venv .venv }
$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) { throw "Virtual environment was not created correctly." }

& $venvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip update failed." }
& $venvPython -m pip install -r (Join-Path $root "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Python dependency installation failed." }

if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw "Node.js/npm not found. Install Node.js 24 LTS and reopen setup.bat." }
Push-Location (Join-Path $root "frontend")
& npm.cmd ci
$npmExit = $LASTEXITCODE
Pop-Location
if ($npmExit -ne 0) { throw "Frontend dependency installation failed." }

$roles = Join-Path $root ".local\stage7\roles.json"
if (-not (Test-Path $roles)) {
    New-Item -ItemType Directory -Force -Path (Join-Path $root ".local\stage7") | Out-Null
    & $venvPython -m zavoz.service init-tenants --organization lorp --organization demo_river_b --tenant-tokens $roles
    if ($LASTEXITCODE -ne 0) { throw "Could not create local role credentials." }
} else {
    Write-Host "Existing role file preserved: $roles"
}

$required = @(
    "data\yana\schedule.json",
    "data\demo_river_b\schedule.json",
    "frontend\package.json",
    "requirements.txt"
)
foreach ($file in $required) {
    if (-not (Test-Path (Join-Path $root $file))) { throw "Required project file is missing: $file" }
}
Write-Host "Setup complete. Run start.bat." -ForegroundColor Green
