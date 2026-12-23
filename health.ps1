param([int]$Port = 0, [string]$BaseUrl = "")
$ErrorActionPreference = "Stop"
if (-not $BaseUrl) {
    if ($Port -le 0) {
        $portFile = Join-Path $PSScriptRoot "runtime_data\runtime_state.json"
        if (Test-Path $portFile) {
            try { $Port = [int](Get-Content $portFile -Raw | ConvertFrom-Json).port } catch { $Port = 8765 }
        } else { $Port = 8765 }
    }
    $BaseUrl = "http://127.0.0.1:$Port"
}
try {
    $h = Invoke-RestMethod -Uri "$BaseUrl/health" -TimeoutSec 5
    $h | ConvertTo-Json -Depth 6
    if ($h.status -eq "ok") { exit 0 } else { exit 2 }
} catch {
    Write-Error "Health check failed for $BaseUrl : $($_.Exception.Message)"
    exit 1
}
