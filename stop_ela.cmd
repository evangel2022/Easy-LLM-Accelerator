@echo off
setlocal EnableExtensions
rem Easy LLM Accelerator - stop wrapper (double-click friendly).
rem Calls stop.ps1 in this directory with Windows PowerShell and uses the Python
rem interpreter recorded in .ela-install.json as ELA_PYTHON (if present).
rem If stop.ps1 fails but the service is not answering on the configured port, the
rem service is reported as already stopped (exit 0). Otherwise the exit code is
rem propagated.
set "ELA_HOME=%~dp0"
set "PSEXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PSEXE%" set "PSEXE=powershell.exe"
"%PSEXE%" -NoProfile -ExecutionPolicy Bypass -Command "& { $m = $null; try { $m = Get-Content -LiteralPath (Join-Path $env:ELA_HOME '.ela-install.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json } catch {}; if ($m -and $m.python -and (Test-Path -LiteralPath ([string]$m.python) -PathType Leaf)) { $env:ELA_PYTHON = [string]$m.python }; & (Join-Path $env:ELA_HOME 'stop.ps1'); $rc = $LASTEXITCODE; if ($rc -eq 0) { exit 0 }; $port = 8765; try { $c = Get-Content -LiteralPath (Join-Path $env:ELA_HOME 'config\runtime.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json; if ($c.server -and $c.server.port) { $port = [int]$c.server.port } } catch {}; $alive = $false; try { $h = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $port + '/health') -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop; if ($h -and $h.status) { $alive = $true } } catch {}; if (-not $alive) { Write-Host 'Service is not running (already stopped).'; exit 0 }; Write-Host ('Stop failed; the service is still responding on port ' + $port + '. Exit code: ' + $rc); exit $rc }"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo [Easy LLM Accelerator] Stop failed with exit code %RC%.
  echo Run stop.ps1 from PowerShell for details, or check the Web UI / logs.
)
exit /b %RC%
