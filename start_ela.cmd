@echo off
setlocal EnableExtensions
rem Easy LLM Accelerator - start wrapper (double-click friendly).
rem Calls start.ps1 in this directory with Windows PowerShell, records the Python
rem interpreter from .ela-install.json as ELA_PYTHON (if present), then opens the Web UI
rem on the configured port (default 8765). Exit code is propagated.
rem Environment switches: ELA_NO_BROWSER=1 disables opening the browser.
set "ELA_HOME=%~dp0"
set "PSEXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PSEXE%" set "PSEXE=powershell.exe"
"%PSEXE%" -NoProfile -ExecutionPolicy Bypass -Command "& { $m = $null; try { $m = Get-Content -LiteralPath (Join-Path $env:ELA_HOME '.ela-install.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json } catch {}; if ($m -and $m.python -and (Test-Path -LiteralPath ([string]$m.python) -PathType Leaf)) { $env:ELA_PYTHON = [string]$m.python }; & (Join-Path $env:ELA_HOME 'start.ps1'); $rc = $LASTEXITCODE; if ($rc -ne 0) { exit $rc }; $port = 8765; try { $c = Get-Content -LiteralPath (Join-Path $env:ELA_HOME 'config\runtime.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json; if ($c.server -and $c.server.port) { $port = [int]$c.server.port } } catch {}; $url = 'http://127.0.0.1:' + $port + '/ui'; Write-Host ('UI: ' + $url); if (-not $env:ELA_NO_BROWSER) { try { Start-Process $url } catch { Write-Host ('Could not open browser: ' + $_.Exception.Message) } }; exit 0 }"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo [Easy LLM Accelerator] Start failed with exit code %RC%.
  echo Run start.ps1 from PowerShell to see the full error, or check logs\ela.log.
)
exit /b %RC%
