<#
.SYNOPSIS
    Easy LLM Accelerator - portable installer (no administrator rights required).

.DESCRIPTION
    Copies a release payload (SourceDir) into a portable install directory (InstallDir),
    verifies the copy, checks Python/dependencies, writes version.json and the
    .ela-install.json ownership marker, and prints next steps.

    Nothing is installed outside InstallDir. No registry entries, services, scheduled
    tasks, environment variables or drivers are created or modified. Existing user data
    (config/, logs/, runtime_data/, work/, backups/) is preserved by default and no
    payload copy of those directories is ever copied from the source tree.

    Existing config is backed up to InstallDir\backups\config-<timestamp>.json and then
    preserved unless -ForceConfig is given.

.PARAMETER InstallDir
    Target directory. Default: %LOCALAPPDATA%\Programs\EasyLLMAccelerator.
    Tests must pass a directory inside the project (e.g. work\install_test\...).

.PARAMETER SourceDir
    Release payload directory. Default: the directory containing this script.
    It must contain ela\, config\runtime.json, start.ps1, stop.ps1, health.ps1,
    requirements.txt, README.md and docs\.

.PARAMETER PythonPath
    Python 3.12+ interpreter to record and verify. If omitted, the installer probes
    config (python_path / install.python_path), the existing install marker,
    ELA_PYTHON and finally "python" on PATH. Nothing is installed via pip.

.PARAMETER Force
    Allow installing into a non-empty directory that is not an ELA install, and allow
    reusing an existing .ela-install.json whose install_dir does not match InstallDir
    (e.g. after moving a portable install).

.PARAMETER ForceConfig
    Overwrite existing config\* files with the payload versions (a backup is taken
    first). By default existing config files are preserved and new config files are
    added.

.PARAMETER CreateShortcuts
    Opt-in only (never enabled by tests): create per-user Desktop / Start Menu
    shortcuts for start/stop. No all-users shortcuts are created.

.PARAMETER SkipDoctor
    Skip Python version and dependency checks. Useful for preparing files first and
    running "pip install -r requirements.txt" afterwards.

.PARAMETER NoVerify
    Skip SHA-256 verification of copied files (required files are still checked).

.NOTES
    Exit codes:
      0  installed successfully
      1  unexpected error
      2  unsafe target / usage error / invalid existing marker
      3  invalid source payload
      4  Python missing or older than 3.12
      5  required Python dependencies are missing (files are installed; pip not run)
      6  post-copy verification failed

    Compatible with Windows PowerShell 5.1 and PowerShell 7+.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = '',
    [string]$SourceDir = '',
    [string]$PythonPath = '',
    [switch]$Force,
    [switch]$ForceConfig,
    [switch]$CreateShortcuts,
    [switch]$SkipDoctor,
    [switch]$NoVerify
)

$ErrorActionPreference = 'Stop'
$script:ProductName = 'easy-llm-accelerator'
$script:DisplayName = 'Easy LLM Accelerator'
$script:Schema = 1
$script:Timestamp = (Get-Date).ToString('yyyyMMdd-HHmmss')
$script:NowIso = (Get-Date).ToString('o')
$script:StrictUtf8 = New-Object System.Text.UTF8Encoding($false)
$script:RepairMode = $false
$script:ConfigBackupRel = $null
$script:HadExistingConfig = $false
$script:PreservedConfig = $false
$script:FileHashesVerified = 0

function Write-Info {
    param([string]$Message)
    Write-Host $Message
}

function Write-Step {
    param([string]$Message)
    Write-Host ''
    Write-Host ("== " + $Message + " ==") -ForegroundColor Cyan
}

function Write-Ok {
    param([string]$Message)
    Write-Host ("  [OK] " + $Message) -ForegroundColor Green
}

function Write-Warn {
    param([string]$Message)
    Write-Host ("  [WARN] " + $Message) -ForegroundColor Yellow
}

function Fail {
    param([int]$Code, [string]$Message)
    Write-Host ''
    Write-Host ("[ERROR] " + $Message) -ForegroundColor Red
    Write-Host ("Install failed (exit code " + $Code + ").") -ForegroundColor Red
    exit $Code
}

function Resolve-FullPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    $expanded = [Environment]::ExpandEnvironmentVariables($Path)
    if (-not [System.IO.Path]::IsPathRooted($expanded)) {
        $expanded = Join-Path (Get-Location).Path $expanded
    }
    $full = [System.IO.Path]::GetFullPath($expanded)
    $root = [System.IO.Path]::GetPathRoot($full)
    if ($full.Length -gt $root.Length) {
        $full = $full.TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
    }
    return $full
}

function Test-SamePath {
    param([string]$A, [string]$B)
    if (-not $A -or -not $B) { return $false }
    return [string]::Equals($A, $B, [System.StringComparison]::OrdinalIgnoreCase)
}

function Test-ChildPath {
    param([string]$Child, [string]$Parent)
    if (-not $Child -or -not $Parent) { return $false }
    $prefix = $Parent
    if (-not $prefix.EndsWith('\')) { $prefix = $prefix + '\' }
    return $Child.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
}

function Test-IsReparsePoint {
    param([string]$Path)
    try {
        $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
        return (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
    } catch { return $false }
}

function Read-JsonFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try {
        return (Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json)
    } catch { return $null }
}

function Write-JsonFile {
    param([string]$Path, $Object)
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $json = ($Object | ConvertTo-Json -Depth 12) + "`n"
    [System.IO.File]::WriteAllText($Path, $json, $script:StrictUtf8)
}

function Get-Sha256 {
    param([string]$Path)
    # .NET implementation avoids Get-FileHash module-autoload failures when
    # Windows PowerShell 5.1 inherits a PowerShell 7 PSModulePath from a parent shell.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        try { $hashBytes = $sha.ComputeHash($stream) } finally { $stream.Dispose() }
    } finally {
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($hashBytes) -replace '-', '').ToLowerInvariant()
}

# Version precedence for a payload / install dir: version.json, config/runtime.json,
# pyproject.toml, ela/__init__.py. The installed config may be an older preserved
# config, so installed version is always read from the marker first by the caller.
function Get-SourceVersion {
    param([string]$Root)
    $vp = Join-Path $Root 'version.json'
    if (Test-Path -LiteralPath $vp -PathType Leaf) {
        $o = Read-JsonFile $vp
        if ($o -and $o.version) { return [string]$o.version }
    }
    $cp = Join-Path $Root 'config\runtime.json'
    if (Test-Path -LiteralPath $cp -PathType Leaf) {
        $o = Read-JsonFile $cp
        if ($o -and $o.version) { return [string]$o.version }
    }
    $pp = Join-Path $Root 'pyproject.toml'
    if (Test-Path -LiteralPath $pp -PathType Leaf) {
        try {
            $m = Select-String -LiteralPath $pp -Pattern '^\s*version\s*=\s*"([^"]+)"' -Encoding UTF8 | Select-Object -First 1
            if ($m) { return [string]$m.Matches[0].Groups[1].Value }
        } catch { }
    }
    $ip = Join-Path $Root 'ela\__init__.py'
    if (Test-Path -LiteralPath $ip -PathType Leaf) {
        try {
            $m = Select-String -LiteralPath $ip -Pattern '__version__\s*=\s*"([^"]+)"' -Encoding UTF8 | Select-Object -First 1
            if ($m) { return [string]$m.Matches[0].Groups[1].Value }
        } catch { }
    }
    return $null
}

function Test-PayloadSource {
    param([string]$Root)
    $missing = New-Object System.Collections.Generic.List[string]
    foreach ($rel in @('ela\__main__.py', 'config\runtime.json', 'start.ps1', 'stop.ps1', 'health.ps1', 'requirements.txt', 'README.md')) {
        if (-not (Test-Path -LiteralPath (Join-Path $Root $rel) -PathType Leaf)) { $missing.Add($rel) }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $Root 'docs') -PathType Container)) { $missing.Add('docs\') }
    return $missing.ToArray()
}

function Test-PayloadExcludedDir {
    param([string]$Name)
    if ($Name -like 'evidence*') { return $true }
    $blocked = @('release', 'work', 'logs', 'runtime_data', 'backups', '.git', '.pytest_cache', '__pycache__', '.venv', 'venv', '.mypy_cache', '.ruff_cache', 'node_modules')
    return ($blocked -contains $Name.ToLowerInvariant())
}

# Enumerate payload files, excluding large/non-runtime directories and any nested
# InstallDir (so a target inside the payload source can never be copied into itself).
function Get-PayloadFiles {
    param([string]$Root, [string]$ExcludeRoot)
    $list = New-Object System.Collections.Generic.List[string]
    $items = @(Get-ChildItem -LiteralPath $Root -Recurse -File -Force -ErrorAction Stop)
    foreach ($f in $items) {
        $rel = $f.FullName.Substring($Root.Length).TrimStart('\')
        if (-not $rel) { continue }
        $parts = $rel.Split([char]'\')
        $skip = $false
        if ($parts.Length -gt 1) {
            for ($i = 0; $i -lt ($parts.Length - 1); $i++) {
                if (Test-PayloadExcludedDir $parts[$i]) { $skip = $true; break }
            }
        }
        if ($skip) { continue }
        if ($ExcludeRoot) {
            if ((Test-SamePath $f.FullName $ExcludeRoot) -or (Test-ChildPath $f.FullName $ExcludeRoot)) { continue }
        }
        $leaf = $parts[$parts.Length - 1]
        if ($leaf -like '*.zip' -or $leaf -like '*.pyc' -or $leaf -like '*.pyo') { continue }
        if ($parts.Length -eq 1) {
            if ($leaf -ieq '.ela-install.json' -or $leaf -ieq 'version.json') { continue }
        }
        $list.Add($rel)
    }
    return @($list | Sort-Object)
}

function Get-PythonInfo {
    param([string]$Candidate)
    $res = [ordered]@{
        ok = $false; path = $null; invoked = $null; version = $null; version_string = $null;
        executable = $null; implementation = $null; origin = ''; error = $null
    }
    if ([string]::IsNullOrWhiteSpace($Candidate)) { $res.error = 'empty Python path'; return $res }
    $p = $Candidate.Trim().Trim('"')
    if (-not [System.IO.Path]::IsPathRooted($p)) {
        $cmd = Get-Command $p -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd -and $cmd.Source) { $p = $cmd.Source } else { $res.error = "command not found: " + $Candidate; return $res }
    }
    $p = Resolve-FullPath $p
    $res.invoked = $p
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { $res.error = "file not found: " + $p; return $res }
    $code = "import json,sys; sys.stdout.write(json.dumps({'version': list(sys.version_info[:3]), 'version_string': sys.version.split()[0], 'executable': sys.executable, 'implementation': sys.implementation.name}))"
    $oldEap = $ErrorActionPreference
    $raw = $null
    $rc = -1
    try {
        $ErrorActionPreference = 'Continue'
        $raw = & $p -c $code 2>$null
        $rc = $LASTEXITCODE
    } catch {
        $res.error = 'failed to run Python: ' + $_.Exception.Message
    } finally {
        $ErrorActionPreference = $oldEap
    }
    if ($null -eq $raw -and -not $res.error) {
        if ($rc -ne 0) { $res.error = 'python exited with code ' + $rc }
    }
    if ($res.error) { return $res }
    if ($rc -ne 0) { $res.error = 'python exited with code ' + $rc; return $res }
    $lines = @($raw | ForEach-Object { [string]$_ } | Where-Object { $_.Trim().StartsWith('{') })
    if ($lines.Count -eq 0) { $res.error = 'unexpected Python output'; return $res }
    try {
        $info = $lines[$lines.Count - 1].Trim() | ConvertFrom-Json
    } catch {
        $res.error = 'cannot parse Python version output: ' + $_.Exception.Message
        return $res
    }
    $v = @($info.version)
    if ($v.Count -lt 3) { $res.error = 'cannot parse Python version tuple'; return $res }
    $res.version = ("" + $v[0] + "." + $v[1] + "." + $v[2])
    $res.major = [int]$v[0]
    $res.minor = [int]$v[1]
    $res.version_string = [string]$info.version_string
    $res.executable = [string]$info.executable
    $res.implementation = [string]$info.implementation
    if ($res.executable -and (Test-Path -LiteralPath $res.executable -PathType Leaf)) { $res.path = $res.executable } else { $res.path = $p }
    $res.ok = $true
    return $res
}

function Test-PythonVersionSupported {
    param($Info)
    if (-not $Info -or -not $Info.ok) { return $false }
    $major = [int]$Info.major
    $minor = [int]$Info.minor
    if ($major -gt 3) { return $true }
    if ($major -eq 3 -and $minor -ge 12) { return $true }
    return $false
}

function Get-DependencyReport {
    param([string]$Python)
    $code = @'
import importlib, json
out = {}
for name in ("fastapi", "uvicorn", "httpx", "pydantic"):
    try:
        mod = importlib.import_module(name)
        out[name] = {"ok": True, "version": str(getattr(mod, "__version__", "unknown"))}
    except Exception as exc:
        out[name] = {"ok": False, "error": type(exc).__name__ + ": " + str(exc)}
print(json.dumps(out))
'@
    # Windows PowerShell 5.1 cannot pass a multi-line string as a native argument,
    # so ship the probe as base64 and exec() it from a single ASCII line.
    $encoded = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($code))
    $runner = "import base64; exec(base64.b64decode('" + $encoded + "').decode('utf-8'))"
    $oldEap = $ErrorActionPreference
    $raw = $null
    $rc = -1
    try {
        $ErrorActionPreference = 'Continue'
        $raw = & $Python -c $runner 2>$null
        $rc = $LASTEXITCODE
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $oldEap
    }
    if ($rc -ne 0) { return $null }
    $lines = @($raw | ForEach-Object { [string]$_ } | Where-Object { $_.Trim().StartsWith('{') })
    if ($lines.Count -eq 0) { return $null }
    try {
        return ($lines[$lines.Count - 1].Trim() | ConvertFrom-Json)
    } catch { return $null }
}

function Get-ConfigPythonCandidate {
    param($Config)
    if (-not $Config) { return $null }
    foreach ($field in @('python_path', 'python')) {
        $val = $Config.$field
        if ($val) { return [string]$val }
    }
    if ($Config.install) {
        foreach ($field in @('python_path', 'python')) {
            $val = $Config.install.$field
            if ($val) { return [string]$val }
        }
    }
    return $null
}

function Select-PythonInfo {
    param([string]$Explicit, [string]$ExistingMarkerPython, $ExistingConfig, $SourceConfig)
    if ($Explicit) {
        $info = Get-PythonInfo -Candidate $Explicit
        $info.origin = 'parameter'
        if (-not $info.ok) { Fail 4 ("-PythonPath 指定的解释器不可用: " + $info.error) }
        if (-not (Test-PythonVersionSupported $info)) { Fail 4 ("Python 版本过低: " + $info.version + "（需要 >= 3.12），来自 -PythonPath: " + $info.path) }
        return $info
    }
    $candidates = New-Object System.Collections.Generic.List[object]
    $fromExistingConfig = Get-ConfigPythonCandidate $ExistingConfig
    if ($fromExistingConfig) { $candidates.Add(@{ path = $fromExistingConfig; origin = 'existing config' }) }
    $fromSourceConfig = Get-ConfigPythonCandidate $SourceConfig
    if ($fromSourceConfig) { $candidates.Add(@{ path = $fromSourceConfig; origin = 'source config' }) }
    if ($ExistingMarkerPython) { $candidates.Add(@{ path = $ExistingMarkerPython; origin = 'existing install marker' }) }
    if ($env:ELA_PYTHON) { $candidates.Add(@{ path = $env:ELA_PYTHON; origin = 'env ELA_PYTHON' }) }
    $cmd = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) { $candidates.Add(@{ path = $cmd.Source; origin = 'PATH python' }) }
    $seen = @{}
    $errors = New-Object System.Collections.Generic.List[string]
    foreach ($cand in $candidates) {
        $key = ([string]$cand.path).ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $info = Get-PythonInfo -Candidate ([string]$cand.path)
        $info.origin = [string]$cand.origin
        if (-not $info.ok) { $errors.Add(($cand.origin + ': ' + $info.error)); continue }
        if (-not (Test-PythonVersionSupported $info)) { $errors.Add(($cand.origin + ': Python ' + $info.version + ' is older than 3.12')); continue }
        return $info
    }
    if ($SkipDoctor) {
        if ($errors.Count -gt 0) { Write-Warn ("未找到可用的 Python 3.12+（已跳过检查）: " + ($errors -join '; ')) }
        else { Write-Warn '未找到 Python（已通过 -SkipDoctor 跳过检查）。' }
        return $null
    }
    $detail = '请安装 Python 3.12+ 并确保 "python" 在 PATH 中，或使用 -PythonPath 指定解释器。'
    if ($errors.Count -gt 0) { $detail = $detail + ' 已尝试: ' + ($errors -join '; ') }
    Fail 4 ($detail)
}

function Get-PortFromConfig {
    param([string]$ConfigPath, [int]$DefaultPort = 8765)
    $cfg = Read-JsonFile $ConfigPath
    if ($cfg -and $cfg.server -and $cfg.server.port) { try { return [int]$cfg.server.port } catch { } }
    return $DefaultPort
}

function New-ShortcutFile {
    param([string]$LinkPath, [string]$TargetPath, [string]$Arguments = '', [string]$WorkingDirectory = '', [string]$Description = '')
    $dir = Split-Path -Parent $LinkPath
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($LinkPath)
    $sc.TargetPath = $TargetPath
    if ($Arguments) { $sc.Arguments = $Arguments }
    if ($WorkingDirectory) { $sc.WorkingDirectory = $WorkingDirectory }
    if ($Description) { $sc.Description = $Description }
    $sc.Save()
}

function New-UserShortcuts {
    param([string]$Root)
    $created = New-Object System.Collections.Generic.List[string]
    $desktop = [Environment]::GetFolderPath('Desktop')
    $programs = [Environment]::GetFolderPath('Programs')
    $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    if (-not (Test-Path -LiteralPath $psExe)) { $psExe = 'powershell.exe' }
    try {
        if ($desktop) {
            $lnk = Join-Path $desktop 'Easy LLM Accelerator.lnk'
            New-ShortcutFile -LinkPath $lnk -TargetPath (Join-Path $Root 'start_ela.cmd') -WorkingDirectory $Root -Description 'Start Easy LLM Accelerator'
            $created.Add($lnk)
        }
        if ($programs) {
            $folder = Join-Path $programs 'Easy LLM Accelerator'
            $startLnk = Join-Path $folder 'Start Easy LLM Accelerator.lnk'
            New-ShortcutFile -LinkPath $startLnk -TargetPath (Join-Path $Root 'start_ela.cmd') -WorkingDirectory $Root -Description 'Start Easy LLM Accelerator'
            $created.Add($startLnk)
            $stopLnk = Join-Path $folder 'Stop Easy LLM Accelerator.lnk'
            New-ShortcutFile -LinkPath $stopLnk -TargetPath (Join-Path $Root 'stop_ela.cmd') -WorkingDirectory $Root -Description 'Stop Easy LLM Accelerator'
            $created.Add($stopLnk)
            $uninstallLnk = Join-Path $folder 'Uninstall Easy LLM Accelerator.lnk'
            $unArgs = '-NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $Root 'uninstall.ps1') + '"'
            New-ShortcutFile -LinkPath $uninstallLnk -TargetPath $psExe -Arguments $unArgs -WorkingDirectory $Root -Description 'Uninstall Easy LLM Accelerator (keeps user data)'
            $created.Add($uninstallLnk)
        }
    } catch {
        Write-Warn ("创建快捷方式失败（不影响安装）: " + $_.Exception.Message)
    }
    return $created.ToArray()
}

function Test-ElaServiceListening {
    param([int]$Port)
    $oldEap = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $r = Invoke-RestMethod -Uri ("http://127.0.0.1:" + $Port + "/") -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
        return ($r -and $r.service -eq $script:ProductName)
    } catch { return $false } finally { $ErrorActionPreference = $oldEap }
}

function Invoke-Install {
    param([string]$InstallDir, [string]$SourceDir)

    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host (' ' + $script:DisplayName + ' - installer') -ForegroundColor Cyan
    Write-Host '============================================================' -ForegroundColor Cyan

    if (-not $SourceDir) { Fail 3 '未指定 SourceDir。' }
    if (-not (Test-Path -LiteralPath $SourceDir -PathType Container)) { Fail 3 ("源目录不存在: " + $SourceDir) }
    $missing = @(Test-PayloadSource -Root $SourceDir)
    if ($missing.Count -gt 0) {
        Fail 3 ("源目录不是有效的 Easy LLM Accelerator 发布包，缺少: " + ($missing -join ', ') + "（SourceDir=" + $SourceDir + "）")
    }
    $sourceConfig = Read-JsonFile (Join-Path $SourceDir 'config\runtime.json')
    if (-not $sourceConfig) { Fail 3 ("源目录 config\runtime.json 无法解析: " + (Join-Path $SourceDir 'config\runtime.json')) }
    $sourceVersion = Get-SourceVersion -Root $SourceDir
    if (-not $sourceVersion) { Fail 3 '无法从源目录识别版本号（version.json / config/runtime.json / pyproject.toml / ela/__init__.py 均不可用）。' }
    Write-Host ("源目录:  " + $SourceDir)
    Write-Host ("目标目录:" + $InstallDir)
    Write-Host ("源版本:  " + $sourceVersion)

    # ---- target safety checks -------------------------------------------------
    $driveRoot = [System.IO.Path]::GetPathRoot($InstallDir)
    if (Test-SamePath $InstallDir $driveRoot) { Fail 2 ("拒绝安装到磁盘根目录: " + $InstallDir) }
    $dangerous = @($env:USERPROFILE, $env:LOCALAPPDATA, $env:APPDATA, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:SystemRoot, $env:windir)
    foreach ($d in $dangerous) {
        if ($d -and (Test-SamePath $InstallDir (Resolve-FullPath $d))) {
            Fail 2 ("拒绝安装到系统/用户根目录: " + $InstallDir + "（请使用其下的子目录，例如默认的 Programs\EasyLLMAccelerator）。")
        }
    }
    if (Test-SamePath $InstallDir $SourceDir) {
        $markerHere = Join-Path $InstallDir '.ela-install.json'
        if (-not (Test-Path -LiteralPath $markerHere -PathType Leaf)) {
            Fail 2 ("InstallDir 不能等于 SourceDir（" + $InstallDir + "）。这样会污染源码目录/发布包；请指定单独的 -InstallDir。")
        }
        $script:RepairMode = $true
    }
    if (Test-ChildPath $SourceDir $InstallDir) {
        Fail 2 ("InstallDir 不能是 SourceDir 的上级目录（" + $InstallDir + " 包含 " + $SourceDir + "）；请使用单独的安装目录。")
    }

    $markerPath = Join-Path $InstallDir '.ela-install.json'
    $existingMarker = $null
    if (Test-Path -LiteralPath $markerPath -PathType Leaf) {
        $existingMarker = Read-JsonFile $markerPath
        if (-not $existingMarker -or [string]$existingMarker.product -ne $script:ProductName -or -not $existingMarker.install_dir) {
            Fail 2 ("已有 .ela-install.json 无效或不属于 " + $script:DisplayName + ": " + $markerPath + "。请先手动检查；不会覆盖未知标记。")
        }
        $markerDir = Resolve-FullPath ([string]$existingMarker.install_dir)
        if (-not (Test-SamePath $markerDir $InstallDir)) {
            if (-not $Force) {
                Fail 2 ("已有标记属于另一个安装目录（" + $markerDir + "）。若确认是移动后的便携安装，请加 -Force 重新绑定；否则请使用正确的 -InstallDir。")
            }
            Write-Warn ("标记中的 install_dir（" + $markerDir + "）与当前目标不同；因 -Force 继续并重新绑定到 " + $InstallDir + "。")
        }
    }

    if (Test-Path -LiteralPath $InstallDir -PathType Leaf) { Fail 2 ("InstallDir 是一个文件，不是目录: " + $InstallDir) }
    if (Test-Path -LiteralPath $InstallDir -PathType Container) {
        if (Test-IsReparsePoint $InstallDir) { Fail 2 ("InstallDir 是重解析点（junction/symlink），拒绝写入: " + $InstallDir) }
        if (-not $script:RepairMode) {
            $existingChildren = @(Get-ChildItem -LiteralPath $InstallDir -Force -ErrorAction SilentlyContinue | Select-Object -First 1)
            if ($existingChildren.Count -gt 0 -and -not $existingMarker) {
                $looksLikeEla = (Test-Path -LiteralPath (Join-Path $InstallDir 'ela\__main__.py') -PathType Leaf) -and (Test-Path -LiteralPath (Join-Path $InstallDir 'start.ps1') -PathType Leaf)
                # Reinstalling after a default uninstall: user data (config/logs/runtime_data/work/backups)
                # remains but the program and marker are gone. Allow that case without -Force.
                $topNames = @(Get-ChildItem -LiteralPath $InstallDir -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.Name })
                $dataOnly = ($topNames.Count -gt 0) -and (@($topNames | Where-Object { @('config', 'logs', 'runtime_data', 'work', 'backups') -notcontains $_ }).Count -eq 0)
                $looksLikeOrphanData = $dataOnly -or (Test-Path -LiteralPath (Join-Path $InstallDir 'config\runtime.json') -PathType Leaf) -or (Test-Path -LiteralPath (Join-Path $InstallDir 'version.json') -PathType Leaf) -or (Test-Path -LiteralPath (Join-Path $InstallDir 'runtime_data\runtime_state.json') -PathType Leaf)
                if (-not $looksLikeEla -and -not $looksLikeOrphanData -and -not $Force) {
                    Fail 2 ("目标目录非空，且不是 Easy LLM Accelerator 安装（缺少 .ela-install.json），也不是卸载后保留的用户数据目录。为避免覆盖无关文件已拒绝；确认无误可加 -Force: " + $InstallDir)
                }
                if ($looksLikeOrphanData -and -not $looksLikeEla) {
                    Write-Warn '目标目录包含上次卸载保留的用户数据（无安装标记）；将保留 config/logs/runtime_data/work/backups 并重新安装程序。'
                } elseif (-not $looksLikeEla) {
                    Write-Warn '目标目录非空且不像 ELA 安装；因 -Force 继续（不会删除其中任何文件）。'
                }
            }
        }
    } else {
        New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    }
    if ($script:RepairMode) {
        Write-Host '检测到 SourceDir == InstallDir 且已有有效标记：进入修复/校验模式（不复制文件，不修改配置）。'
    }

    # ---- config backup / preservation flags -----------------------------------
    $configDir = Join-Path $InstallDir 'config'
    $targetConfigPath = Join-Path $configDir 'runtime.json'
    $script:HadExistingConfig = Test-Path -LiteralPath $targetConfigPath -PathType Leaf
    $existingConfig = $null
    if ($script:HadExistingConfig) { $existingConfig = Read-JsonFile $targetConfigPath }
    $script:PreservedConfig = ($script:HadExistingConfig -and -not $ForceConfig)

    if ($script:HadExistingConfig -and -not $script:RepairMode) {
        $backupsDir = Join-Path $InstallDir 'backups'
        if (-not (Test-Path -LiteralPath $backupsDir)) { New-Item -ItemType Directory -Force -Path $backupsDir | Out-Null }
        $backupName = 'config-' + $script:Timestamp + '.json'
        $backupPath = Join-Path $backupsDir $backupName
        $n = 2
        while (Test-Path -LiteralPath $backupPath) {
            $backupName = 'config-' + $script:Timestamp + '-' + $n + '.json'
            $backupPath = Join-Path $backupsDir $backupName
            $n++
        }
        Copy-Item -LiteralPath $targetConfigPath -Destination $backupPath -Force
        $script:ConfigBackupRel = 'backups\' + $backupName
    }

    # ---- Python / dependency checks (no network, no pip) ----------------------
    $markerPython = $null
    if ($existingMarker -and $existingMarker.python) { $markerPython = [string]$existingMarker.python }
    $python = Select-PythonInfo -Explicit $PythonPath -ExistingMarkerPython $markerPython -ExistingConfig $existingConfig -SourceConfig $sourceConfig
    $depsReport = $null
    $missingDeps = New-Object System.Collections.Generic.List[string]
    $doctorState = 'skipped'
    if ($python -and -not $SkipDoctor) {
        $doctorState = 'passed'
        $depsReport = Get-DependencyReport -Python ([string]$python.path)
        if ($null -eq $depsReport) {
            $doctorState = 'failed'
            $missingDeps.Add('(dependency probe failed to run)')
        } else {
            foreach ($name in @('fastapi', 'uvicorn', 'httpx', 'pydantic')) {
                $entry = $depsReport.$name
                if (-not $entry -or -not $entry.ok) { $missingDeps.Add($name) }
            }
            if ($missingDeps.Count -gt 0) { $doctorState = 'failed' }
        }
        if ($doctorState -eq 'passed') { Write-Ok ("Python " + $python.version + " 可用；依赖导入正常。") }
        else { Write-Warn ("Python 依赖缺失: " + ($missingDeps -join ', ')) }
    } elseif ($SkipDoctor) {
        Write-Host '已按 -SkipDoctor 跳过 Python 版本与依赖检查。'
    }

    # ---- copy payload ----------------------------------------------------------
    $copyPairs = New-Object System.Collections.Generic.List[object]
    $copiedRels = New-Object System.Collections.Generic.List[string]
    $preservedConfigRels = New-Object System.Collections.Generic.List[string]
    $fallbackToolRels = New-Object System.Collections.Generic.List[string]
    $payloadFiles = @()
    $installedRels = New-Object System.Collections.Generic.List[string]
    $toolNames = @('install.ps1', 'upgrade.ps1', 'uninstall.ps1', 'start_ela.cmd', 'stop_ela.cmd')

    if ($script:RepairMode) {
        Write-Host '修复模式：跳过文件复制。'
        if ($existingMarker.files) {
            foreach ($f in @($existingMarker.files)) {
                $rel = if ($f -is [string]) { $f } else { [string]$f.path }
                if ($rel) { $installedRels.Add([string]$rel) }
            }
        }
        if ($installedRels.Count -eq 0) {
            $payloadFiles = @(Get-PayloadFiles -Root $InstallDir -ExcludeRoot $null)
            foreach ($rel in $payloadFiles) { $installedRels.Add([string]$rel) }
        }
    } else {
        Write-Step '复制发布 payload'
        $payloadFiles = @(Get-PayloadFiles -Root $SourceDir -ExcludeRoot $InstallDir)
        if ($payloadFiles.Count -eq 0) { Fail 3 '源目录中没有可复制的文件。' }
        $copiedCount = 0
        $skippedConfig = 0
        foreach ($rel in $payloadFiles) {
            $rel = [string]$rel
            $src = Join-Path $SourceDir $rel
            $dst = Join-Path $InstallDir $rel
            $isConfig = ($rel -ieq 'config') -or $rel.StartsWith('config\', [System.StringComparison]::OrdinalIgnoreCase)
            $exists = Test-Path -LiteralPath $dst -PathType Leaf
            if ($isConfig -and $exists -and -not $ForceConfig) {
                $preservedConfigRels.Add($rel)
                $installedRels.Add($rel)
                $skippedConfig++
                continue
            }
            $dstDir = Split-Path -Parent $dst
            if ($dstDir -and -not (Test-Path -LiteralPath $dstDir)) { New-Item -ItemType Directory -Force -Path $dstDir | Out-Null }
            if ($exists) {
                try {
                    $attr = (Get-Item -LiteralPath $dst -Force).Attributes
                    if (($attr -band [System.IO.FileAttributes]::ReadOnly) -ne 0) { (Get-Item -LiteralPath $dst -Force).Attributes = ($attr -band (-bnot [System.IO.FileAttributes]::ReadOnly)) }
                } catch { }
            }
            Copy-Item -LiteralPath $src -Destination $dst -Force
            $copyPairs.Add(@{ rel = $rel; src = $src })
            $copiedRels.Add($rel)
            $installedRels.Add($rel)
            $copiedCount++
        }
        # Installer tooling must be available in the installed tree even when the
        # payload predates it (e.g. installing the V3 release with V4 tooling).
        foreach ($t in $toolNames) {
            $srcInPayload = Join-Path $SourceDir $t
            if (Test-Path -LiteralPath $srcInPayload -PathType Leaf) { continue }
            $fallback = Join-Path $PSScriptRoot $t
            if (-not (Test-Path -LiteralPath $fallback -PathType Leaf)) { continue }
            $dstTool = Join-Path $InstallDir $t
            if (Test-SamePath $fallback $dstTool) { continue }
            Copy-Item -LiteralPath $fallback -Destination $dstTool -Force
            $copyPairs.Add(@{ rel = $t; src = $fallback })
            $copiedRels.Add($t)
            $fallbackToolRels.Add($t)
            $installedRels.Add($t)
        }
        Write-Ok ("已复制 " + $copiedCount + " 个文件；保留已有配置 " + $skippedConfig + " 个" + $(if ($fallbackToolRels.Count -gt 0) { "；补充安装工具 " + $fallbackToolRels.Count + " 个" } else { '' }))
        if ($fallbackToolRels.Count -gt 0) { Write-Host ("  补充的安装工具: " + ($fallbackToolRels -join ', ')) }
    }

    # Old program files that remain on disk stay recorded in the manifest so a later
    # uninstall can remove them too.
    if ($existingMarker -and $existingMarker.files) {
        foreach ($f in @($existingMarker.files)) {
            $rel = if ($f -is [string]) { $f } else { [string]$f.path }
            if (-not $rel) { continue }
            if ($existingMarker -and -not $script:RepairMode -and -not ($installedRels -contains $rel)) {
                if (Test-Path -LiteralPath (Join-Path $InstallDir $rel) -PathType Leaf) { $installedRels.Add([string]$rel) }
            }
        }
    }
    $allInstalled = @($installedRels | Sort-Object -Unique)

    # ---- verification ----------------------------------------------------------
    $verifyOk = $true
    $requiredInstalled = @('ela\__main__.py', 'config\runtime.json', 'start.ps1', 'stop.ps1', 'health.ps1', 'requirements.txt', 'README.md', 'docs')
    $missingInstalled = New-Object System.Collections.Generic.List[string]
    foreach ($rel in $requiredInstalled) {
        if (-not (Test-Path -LiteralPath (Join-Path $InstallDir $rel))) { $missingInstalled.Add($rel) }
    }
    if ($missingInstalled.Count -gt 0) {
        $verifyOk = $false
        Write-Warn ("安装后缺少必要文件: " + ($missingInstalled -join ', '))
    }
    if (-not $NoVerify -and -not $script:RepairMode) {
        $bad = New-Object System.Collections.Generic.List[string]
        foreach ($pair in $copyPairs) {
            $rel = [string]$pair.rel
            $dst = Join-Path $InstallDir $rel
            if (-not (Test-Path -LiteralPath $dst -PathType Leaf)) { $bad.Add($rel + ' (missing)'); continue }
            $srcHash = Get-Sha256 ([string]$pair.src)
            $dstHash = Get-Sha256 $dst
            if ($srcHash -ne $dstHash) { $bad.Add($rel + ' (sha256 mismatch)') }
            else { $script:FileHashesVerified++ }
        }
        if ($bad.Count -gt 0) {
            $verifyOk = $false
            Write-Warn ("复制校验失败（" + $bad.Count + " 个文件）: " + (($bad | Select-Object -First 10) -join '; '))
        } else {
            Write-Ok ("复制校验通过: " + $script:FileHashesVerified + " 个文件 SHA-256 一致。")
        }
    } elseif ($NoVerify -and -not $script:RepairMode) {
        Write-Host '已按 -NoVerify 跳过 SHA-256 校验（必要文件仍已检查）。'
    }

    # ---- marker + version.json -------------------------------------------------
    $installedAt = $script:NowIso
    $installId = [guid]::NewGuid().ToString()
    $previousVersion = $null
    if ($existingMarker) {
        if ($existingMarker.installed_at) { $installedAt = [string]$existingMarker.installed_at }
        if ($existingMarker.install_id) { $installId = [string]$existingMarker.install_id }
        if ($existingMarker.version -and ([string]$existingMarker.version -ne $sourceVersion)) { $previousVersion = [string]$existingMarker.version }
    }
    $verificationState = if ($NoVerify -or $script:RepairMode) { 'skipped' } else { if ($verifyOk) { 'passed' } else { 'failed' } }

    $markerObject = [ordered]@{
        product = $script:ProductName
        schema = $script:Schema
        install_id = $installId
        install_dir = $InstallDir
        version = $sourceVersion
        previous_version = $previousVersion
        installed_at = $installedAt
        updated_at = $script:NowIso
        source = $SourceDir
        python = $(if ($python) { [string]$python.path } else { $null })
        python_version = $(if ($python) { [string]$python.version } else { $null })
        python_origin = $(if ($python) { [string]$python.origin } else { 'not-found' })
        doctor = $doctorState
        verification = $verificationState
        verified_files = $script:FileHashesVerified
        config_preserved = [bool]$script:PreservedConfig
        config_backup = $script:ConfigBackupRel
        repair_mode = [bool]$script:RepairMode
        file_count = $allInstalled.Count
        files = $allInstalled
    }
    $versionObject = [ordered]@{
        product = $script:ProductName
        name = $script:DisplayName
        version = $sourceVersion
        previous_version = $previousVersion
        installed_at = $installedAt
        updated_at = $script:NowIso
        install_dir = $InstallDir
        source = $SourceDir
        python = $(if ($python) { [string]$python.path } else { $null })
        python_version = $(if ($python) { [string]$python.version } else { $null })
        config_preserved = [bool]$script:PreservedConfig
        file_count = $allInstalled.Count
    }
    if ($depsReport) {
        $markerObject['dependencies'] = $depsReport
        $versionObject['dependencies'] = $depsReport
    }
    Write-JsonFile -Path $markerPath -Object $markerObject
    Write-JsonFile -Path (Join-Path $InstallDir 'version.json') -Object $versionObject
    Write-Ok ("已写入标记 .ela-install.json 与 version.json（版本 " + $sourceVersion + "，记录 " + $allInstalled.Count + " 个文件）。")

    if (-not $verifyOk) {
        Write-Host ''
        Write-Host ("校验失败；文件已写入但可能不完整。标记已写入以便可以卸载/重装。备份位置: " + $script:ConfigBackupRel) -ForegroundColor Red
        exit 6
    }

    # ---- shortcuts (opt-in) ----------------------------------------------------
    $shortcutPaths = @()
    if ($CreateShortcuts) {
        $shortcutPaths = @(New-UserShortcuts -Root $InstallDir)
        if ($shortcutPaths.Count -gt 0) { Write-Ok ("已创建当前用户快捷方式 " + $shortcutPaths.Count + " 个。") }
    }

    # ---- dependency failure exit (after files + marker are in place) ----------
    if ($missingDeps.Count -gt 0) {
        Write-Host ''
        Write-Host '安装文件已复制并写入标记，但缺少 Python 运行依赖。脚本不会自动联网安装。' -ForegroundColor Yellow
        Write-Host '请手动执行（需要网络或本地 wheel 源）:'
        Write-Host ('  & "' + [string]$python.path + '" -m pip install -r "' + (Join-Path $InstallDir 'requirements.txt') + '"')
        Write-Host '安装完成后重新运行本脚本（或直接 start_ela.cmd）即可。'
        exit 5
    }

    # ---- next steps ------------------------------------------------------------
    $port = Get-PortFromConfig -ConfigPath $targetConfigPath -DefaultPort 8765
    $uiUrl = 'http://127.0.0.1:' + $port + '/ui'
    $startPs = Join-Path $InstallDir 'start.ps1'
    $healthPs = Join-Path $InstallDir 'health.ps1'
    $stopPs = Join-Path $InstallDir 'stop.ps1'
    $uninstallPs = Join-Path $InstallDir 'uninstall.ps1'
    $upgradePs = Join-Path $InstallDir 'upgrade.ps1'
    Write-Host ''
    Write-Host '============================================================' -ForegroundColor Green
    Write-Host (' ' + $script:DisplayName + ' ' + $sourceVersion + ' 安装完成') -ForegroundColor Green
    Write-Host '============================================================' -ForegroundColor Green
    Write-Host ("  安装目录: " + $InstallDir)
    Write-Host ("  版本:     " + $sourceVersion + $(if ($previousVersion) { "（原版本 " + $previousVersion + "）" } else { '' }))
    if ($script:PreservedConfig) {
        Write-Host ("  配置:     已保留原有 config（备份: " + $script:ConfigBackupRel + "）")
    } elseif ($ForceConfig -and $script:HadExistingConfig) {
        Write-Host ("  配置:     已用发布包配置覆盖（备份: " + $script:ConfigBackupRel + "）")
    } else {
        Write-Host '  配置:     已使用发布包配置'
    }
    if ($python) { Write-Host ("  Python:   " + $python.path + " (" + $python.version + ")") }
    if ($doctorState -eq 'skipped') { Write-Host '  依赖:     已跳过检查（-SkipDoctor）' }
    $dataNote = '保留 config/logs/runtime_data/work/backups'
    if ($ForceConfig) { $dataNote = 'config 已覆盖，其余数据保留' }
    Write-Host ("  用户数据: " + $dataNote)
    Write-Host ''
    Write-Host '下一步:'
    Write-Host ("  启动:      双击 """ + (Join-Path $InstallDir 'start_ela.cmd') + """，或运行  & """ + $startPs + """")
    Write-Host ("  健康检查:  & """ + $healthPs + """")
    Write-Host ("  Web UI:    " + $uiUrl)
    Write-Host ("  停止:      双击 """ + (Join-Path $InstallDir 'stop_ela.cmd') + """，或运行  & """ + $stopPs + """")
    Write-Host ("  升级:      & """ + $upgradePs + """ -SourceDir ""<新版发布包目录>""")
    Write-Host ("  卸载:      & """ + $uninstallPs + """            （默认保留用户数据；-PurgeData 删除数据）")
    if ($CreateShortcuts -and $shortcutPaths.Count -gt 0) {
        Write-Host ("  快捷方式:  " + ($shortcutPaths -join '; '))
    }
    if (Test-ElaServiceListening -Port $port) {
        Write-Host ''
        Write-Host ("  [提示] 检测到端口 " + $port + " 上已有 ELA 服务在运行；请先停止并重新启动，新版本才会生效。") -ForegroundColor Yellow
    }
    Write-Host ''
    Write-Host ("安装完成（exit 0）。")
}

try {
    if (-not $SourceDir) { $SourceDir = $PSScriptRoot }
    $SourceDir = Resolve-FullPath $SourceDir
    if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA 'Programs\EasyLLMAccelerator' }
    $InstallDir = Resolve-FullPath $InstallDir
    Invoke-Install -InstallDir $InstallDir -SourceDir $SourceDir
    exit 0
} catch {
    Write-Host ''
    Write-Host ("[ERROR] 未预期的安装错误: " + $_.Exception.Message) -ForegroundColor Red
    if ($_.ScriptStackTrace) { Write-Host $_.ScriptStackTrace -ForegroundColor DarkGray }
    exit 1
}
