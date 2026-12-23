param([int]$Port = 0)
$ErrorActionPreference = "Continue"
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
if (-not $python) { Write-Error "Python not found. Set ELA_PYTHON."; exit 1 }
if ($Port -gt 0) { & $python -m ela stop --port $Port } else { & $python -m ela stop }
exit $LASTEXITCODE
