param(
    [int]$Port = 0,
    [double]$IdleUnload = 300,
    [switch]$Foreground,
    [switch]$Preload,
    [switch]$OpenUi,
    [string]$Config = "config/runtime.json"
)
$ErrorActionPreference = "Stop"
$root = if (Test-Path (Join-Path $PSScriptRoot "ela\__main__.py")) { $PSScriptRoot } else { Split-Path $PSScriptRoot -Parent }
Set-Location $root
$python = $env:ELA_PYTHON
if (-not $python -and (Test-Path (Join-Path $root ".ela-install.json"))) {
    try {
        $marker = Get-Content (Join-Path $root ".ela-install.json") -Raw | ConvertFrom-Json
        if ($marker.python -and (Test-Path $marker.python)) { $python = $marker.python }
    } catch { }
}
if (-not $python) { $python = (Get-Command python -ErrorAction SilentlyContinue).Source }
if (-not $python -or -not (Test-Path $python)) { Write-Error "Python not found. Set ELA_PYTHON to a Python 3.14 executable."; exit 1 }
$effectivePort = $Port
if ($effectivePort -le 0) {
    try {
        $cfgPath = if ([System.IO.Path]::IsPathRooted($Config)) { $Config } else { Join-Path $root $Config }
        $cfgObj = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfgObj.server -and $cfgObj.server.port) { $effectivePort = [int]$cfgObj.server.port }
    } catch { }
    if ($effectivePort -le 0) { $effectivePort = 8765 }
}
$base = "http://127.0.0.1:$effectivePort"
try {
    $h = Invoke-RestMethod -Uri "$base/health" -TimeoutSec 2
    if ($h.status) {
        Write-Host "Easy LLM Accelerator is already running: $base (loaded=$($h.loaded_model), state=$($h.state))"
        Write-Host "UI: $base/ui"
        if ($OpenUi) { Start-Process "$base/ui" }
        exit 0
    }
} catch { }
$logDir = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$serveArgs = @("-m", "ela", "serve", "--config", $Config, "--idle-unload", "$IdleUnload")
if ($Port -gt 0) { $serveArgs += @("--port", "$Port") }
if ($Preload) { $serveArgs += "--preload" }
if ($Foreground) {
    & $python @serveArgs
    exit $LASTEXITCODE
}
$p = Start-Process -FilePath $python -ArgumentList $serveArgs -WorkingDirectory $root -WindowStyle Hidden -PassThru
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if ($p.HasExited) { Write-Error "Runtime exited early (code=$($p.ExitCode)). See logs\ela.log"; exit 1 }
    try {
        $h = Invoke-RestMethod -Uri "$base/health" -TimeoutSec 2
        if ($h.status) {
            Write-Host "Easy LLM Accelerator started: $base (pid=$($p.Id), state=$($h.state))"
            Write-Host "UI: $base/ui"
            if ($OpenUi) { Start-Process "$base/ui" }
            exit 0
        }
    } catch { }
}
Write-Error "Runtime did not become healthy within 30s. See logs\ela.log"
exit 1
