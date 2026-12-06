$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$runDir = Join-Path $root ".local\run"
foreach ($file in @("backend.pid","frontend.pid")) {
    $path = Join-Path $runDir $file
    if (Test-Path $path) {
        $value = Get-Content $path -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($value -match '^\d+$') {
            & taskkill.exe /PID ([int]$value) /T /F 2>$null | Out-Null
        }
        Remove-Item $path -Force -ErrorAction SilentlyContinue
    }
}
Write-Host "Zavozu Byt! services stopped."
