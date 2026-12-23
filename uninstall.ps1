<#
.SYNOPSIS
    Easy LLM Accelerator - safe uninstaller (keeps user data by default).

.DESCRIPTION
    Safety rules:
      * InstallDir MUST contain a valid .ela-install.json written by install.ps1.
        Missing/invalid marker => refuse and exit 2 (even with -Force). Nothing is
        deleted in that case.
      * The marker's install_dir must match InstallDir; a mismatch is refused unless
        -Force is given (moved portable install) and the directory still looks like an
        ELA installation.
      * A running runtime is stopped gracefully first: HTTP POST /admin/shutdown is
        attempted for a verified recorded Runtime; as a last resort only a PID recorded
        in this install's runtime_state.json / runtime.pid AND verified as this
        project's "python -m ela serve" process may be terminated (with its child
        tree). Unrelated processes are never killed.
      * By default only installed program files/dirs are removed. User data
        (config/, logs/, runtime_data/, work/, backups/) is preserved.
      * -PurgeData additionally removes those data directories (plus custom
        runtime.data_dir / runtime.log_dir when they resolve inside InstallDir).
      * Model paths configured in config/runtime.json are NEVER deleted, even with
        -PurgeData, even when they live inside InstallDir. Model-like files
        (*.gguf, *.ggml, *.safetensors, *.bin, *.pt, *.pth, *.onnx) under the purged
        trees are also protected. Paths outside InstallDir are never touched.
      * Reparse points (junctions/symlinks) inside InstallDir are never followed and
        are not deleted, so external targets cannot be reached.
      * Only files listed in the marker manifest, known program dirs
        (ela/, docs/, scripts/, tests/, bench/, reports/) and root program files
        (*.md, *.txt, *.toml, *.ini, *.ps1, *.cmd) are removed.

.PARAMETER InstallDir
    Installed directory. Default: this script's directory when it contains
    .ela-install.json, otherwise %LOCALAPPDATA%\Programs\EasyLLMAccelerator.

.PARAMETER KeepData
    Default true. Kept for explicitness; -KeepData:$false requires -PurgeData.

.PARAMETER PurgeData
    Also delete user data directories (config, logs, runtime_data, work, backups,
    custom in-install data/log dirs). Configured model paths stay untouched.

.PARAMETER Force
    Allow uninstalling when the marker's install_dir differs from InstallDir (moved
    portable install) and the directory still looks like an ELA install. Does NOT
    bypass the .ela-install.json requirement.

.NOTES
    Exit codes:
      0  uninstalled
      1  some files could not be removed (marker kept so uninstall can be retried)
      2  refused: no/invalid marker, mismatched install_dir without -Force, unsafe path
      8  could not stop the running runtime; nothing was deleted

    Compatible with Windows PowerShell 5.1 and PowerShell 7+.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = '',
    [switch]$KeepData = $true,
    [switch]$PurgeData,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$script:ProductName = 'easy-llm-accelerator'
$script:DisplayName = 'Easy LLM Accelerator'
$script:StrictUtf8 = New-Object System.Text.UTF8Encoding($false)
$script:ProtectedPaths = New-Object System.Collections.Generic.List[string]
$script:DeletedFiles = New-Object System.Collections.Generic.List[string]
$script:DeletedDirs = New-Object System.Collections.Generic.List[string]
$script:ProtectedSkipped = New-Object System.Collections.Generic.List[string]
$script:ReparseSkipped = New-Object System.Collections.Generic.List[string]
$script:DeleteErrors = New-Object System.Collections.Generic.List[string]
$script:PurgedDirs = New-Object System.Collections.Generic.List[string]
$script:KeptDataDirs = New-Object System.Collections.Generic.List[string]
$script:IsPurge = $false

function Write-Info { param([string]$Message) Write-Host $Message }
function Write-Step { param([string]$Message) Write-Host ''; Write-Host ("== " + $Message + " ==") -ForegroundColor Cyan }
function Write-Ok { param([string]$Message) Write-Host ("  [OK] " + $Message) -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host ("  [WARN] " + $Message) -ForegroundColor Yellow }
function Fail {
    param([int]$Code, [string]$Message)
    Write-Host ''
    Write-Host ("[ERROR] " + $Message) -ForegroundColor Red
    Write-Host ("Uninstall failed/refused (exit code " + $Code + ").") -ForegroundColor Red
    exit $Code
}

function Resolve-FullPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    $expanded = [Environment]::ExpandEnvironmentVariables($Path)
    if (-not [System.IO.Path]::IsPathRooted($expanded)) { $expanded = Join-Path (Get-Location).Path $expanded }
    $full = [System.IO.Path]::GetFullPath($expanded)
    $root = [System.IO.Path]::GetPathRoot($full)
    if ($full.Length -gt $root.Length) { $full = $full.TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar) }
    return $full
}
function Test-SamePath { param([string]$A, [string]$B) if (-not $A -or -not $B) { return $false }; return [string]::Equals($A, $B, [System.StringComparison]::OrdinalIgnoreCase) }
function Test-ChildPath {
    param([string]$Child, [string]$Parent)
    if (-not $Child -or -not $Parent) { return $false }
    $prefix = $Parent; if (-not $prefix.EndsWith('\')) { $prefix = $prefix + '\' }
    return $Child.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
}
function Test-IsReparsePoint {
    param([string]$Path)
    try { $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop; return (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) } catch { return $false }
}
function Read-JsonFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try { return (Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json) } catch { return $null }
}
function Get-Sha256 { param([string]$Path) return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }

# ---------------------------------------------------------------------------
# Runtime stop helpers (same verified logic as upgrade.ps1)
# ---------------------------------------------------------------------------

function Get-RuntimeSettings {
    param([string]$Root)
    $res = [ordered]@{
        Host = '127.0.0.1'; Port = 8765; ApiKey = $null;
        DataDir = (Join-Path $Root 'runtime_data'); LogDir = (Join-Path $Root 'logs');
        ConfigPath = (Join-Path $Root 'config\runtime.json'); ConfigOk = $false
    }
    if (Test-Path -LiteralPath $res.ConfigPath -PathType Leaf) {
        try {
            $cfg = Get-Content -LiteralPath $res.ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $res.ConfigOk = $true
            if ($cfg.server) {
                if ($cfg.server.host) { $res.Host = [string]$cfg.server.host }
                if ($cfg.server.port) { $res.Port = [int]$cfg.server.port }
                if ($cfg.server.api_key) { $res.ApiKey = [string]$cfg.server.api_key }
            }
            if ($cfg.runtime) {
                if ($cfg.runtime.data_dir) {
                    $d = [string]$cfg.runtime.data_dir
                    if ([System.IO.Path]::IsPathRooted($d)) { $res.DataDir = Resolve-FullPath $d } else { $res.DataDir = Resolve-FullPath (Join-Path $Root $d) }
                }
                if ($cfg.runtime.log_dir) {
                    $d = [string]$cfg.runtime.log_dir
                    if ([System.IO.Path]::IsPathRooted($d)) { $res.LogDir = Resolve-FullPath $d } else { $res.LogDir = Resolve-FullPath (Join-Path $Root $d) }
                }
            }
        } catch { $res.ConfigOk = $false }
    }
    return $res
}

function Get-RuntimeState {
    param([string]$DataDir)
    $state = $null
    $statePid = $null
    $pidFilePid = $null
    $statePath = Join-Path $DataDir 'runtime_state.json'
    $pidFilePath = Join-Path $DataDir 'runtime.pid'
    if (Test-Path -LiteralPath $statePath -PathType Leaf) {
        try { $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $state = $null }
    }
    if ($state -and $state.pid) { try { $statePid = [int]$state.pid } catch { $statePid = $null } }
    if (Test-Path -LiteralPath $pidFilePath -PathType Leaf) {
        try { $t = (Get-Content -LiteralPath $pidFilePath -Raw -Encoding UTF8).Trim(); if ($t -match '^\d+$') { $pidFilePid = [int]$t } } catch { }
    }
    $cands = New-Object System.Collections.Generic.List[int]
    if ($statePid -and $statePid -gt 0) { $cands.Add($statePid) }
    if ($pidFilePid -and $pidFilePid -gt 0 -and -not $cands.Contains($pidFilePid)) { $cands.Add($pidFilePid) }
    return [ordered]@{
        State = $state; StatePid = $statePid; PidFilePid = $pidFilePid;
        PidFileExists = (Test-Path -LiteralPath $pidFilePath -PathType Leaf); Candidates = $cands.ToArray()
    }
}

function Get-VerifiedRuntimeProcess {
    param([int]$ProcessId, $State)
    $out = [ordered]@{ pid = $ProcessId; verified = $false; alive = $false; reason = ''; process = $null; command_line = '' }
    if ($ProcessId -le 0) { $out.reason = 'invalid pid'; return $out }
    if ($ProcessId -eq $PID) { $out.reason = 'current process'; return $out }
    $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $p) { $out.reason = 'not running'; return $out }
    $out.alive = $true
    $cim = $null
    try { $cim = Get-CimInstance -ClassName Win32_Process -Filter ("ProcessId = " + $ProcessId) -ErrorAction Stop } catch { $out.reason = 'process details unavailable: ' + $_.Exception.Message; return $out }
    if (-not $cim) { $out.reason = 'process details unavailable'; return $out }
    $cmd = [string]$cim.CommandLine
    $out.command_line = $cmd
    $isEla = ($cmd -match '(?i)(^|\s)-m\s+ela(\s|$)') -or ($cmd -match '(?i)\bela(\.exe)?\s+serve(\s|$)')
    if (-not $isEla) { $out.reason = 'command line is not an ELA runtime'; return $out }
    if ($State -and $State.started_at) {
        try {
            $started = [DateTimeOffset]::FromUnixTimeSeconds([long]$State.started_at).LocalDateTime
            $delta = [Math]::Abs(($p.StartTime - $started).TotalSeconds)
            if ($delta -gt 120) { $out.reason = ("process start time differs from runtime_state by {0:N0}s" -f $delta); return $out }
        } catch { $out.reason = 'start time check failed: ' + $_.Exception.Message; return $out }
    }
    $out.verified = $true
    $out.process = $p
    return $out
}

function Invoke-ElaHttp {
    param([string]$Url, [string]$Method = 'Get', [hashtable]$Headers = @{}, [int]$TimeoutSec = 3)
    $oldEap = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        if ($Method -eq 'Post') {
            return Invoke-RestMethod -Uri $Url -Method Post -Headers $Headers -TimeoutSec $TimeoutSec -UseBasicParsing -ErrorAction Stop
        }
        return Invoke-RestMethod -Uri $Url -Method Get -Headers $Headers -TimeoutSec $TimeoutSec -UseBasicParsing -ErrorAction Stop
    } catch { return $null } finally { $ErrorActionPreference = $oldEap }
}

function Stop-ElaRuntime {
    param([string]$Root)
    $result = [ordered]@{
        ok = $true; status = 'not_running'; detail = ''; api_attempted = $false; api_result = 'not-attempted';
        verified_pids = @(); killed_pids = @(); unverified_pids = @()
    }
    $settings = Get-RuntimeSettings -Root $Root
    $rs = Get-RuntimeState -DataDir $settings.DataDir
    $verified = New-Object System.Collections.Generic.List[object]
    foreach ($cand in @($rs.Candidates)) {
        $v = Get-VerifiedRuntimeProcess -ProcessId ([int]$cand) -State $rs.State
        if ($v.verified) { $verified.Add($v) }
        elseif ($v.alive) {
            $result.unverified_pids += [int]$cand
            Write-Warn ("记录中的 PID " + $cand + " 正在运行，但未通过 ELA Runtime 校验（" + $v.reason + "）；不会结束该进程。")
        }
    }
    if ($verified.Count -eq 0) {
        $result.status = 'not_running'
        if ($rs.PidFileExists -or $rs.State) { $result.detail = 'no verified ELA runtime process is running (stale or unrelated record ignored)' }
        else { $result.detail = 'no runtime state found; nothing to stop' }
        return $result
    }
    $result.verified_pids = @($verified | ForEach-Object { [int]$_.pid })
    Write-Host ("  检测到记录在案的 ELA Runtime 进程 PID: " + ($result.verified_pids -join ', '))

    $urlHost = $settings.Host
    if ($urlHost -eq '::1') { $urlHost = '[::1]' }
    if ($urlHost -eq '0.0.0.0' -or $urlHost -eq '::') { $urlHost = '127.0.0.1' }
    $base = 'http://' + $urlHost + ':' + $settings.Port
    $result.api_attempted = $true
    $identified = $false
    $rootInfo = Invoke-ElaHttp -Url ($base + '/') -TimeoutSec 3
    if ($rootInfo -and $rootInfo.service -eq $script:ProductName) { $identified = $true }
    if ($identified) {
        $headers = @{}
        if ($settings.ApiKey) { $headers['Authorization'] = 'Bearer ' + $settings.ApiKey }
        $resp = Invoke-ElaHttp -Url ($base + '/admin/shutdown') -Method 'Post' -Headers $headers -TimeoutSec 5
        if ($resp -and $resp.status -eq 'shutting_down') {
            $result.api_result = 'accepted'
            Write-Host ("  已通过 API 请求优雅停止: POST " + $base + "/admin/shutdown")
        } else {
            $result.api_result = 'rejected'
            Write-Warn ("优雅停止 API 未返回预期响应（" + $base + "）；仅在 PID 校验通过后回退结束该进程树。")
        }
    } else {
        $result.api_result = 'service-not-identified'
        Write-Warn ("未在 " + $base + " 识别到 Easy LLM Accelerator 服务；跳过 API 关闭，仅在 PID 校验通过后回退结束该进程树。")
    }

    $allGone = $false
    if ($result.api_result -eq 'accepted') {
        $deadline = (Get-Date).AddSeconds(20)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Milliseconds 500
            $aliveNow = 0
            foreach ($v in $verified) { if (Get-Process -Id ([int]$v.pid) -ErrorAction SilentlyContinue) { $aliveNow++ } }
            if ($aliveNow -eq 0) { $allGone = $true; break }
        }
    }
    if ($allGone) {
        $result.status = 'stopped_api'
        $result.detail = 'stopped gracefully via POST /admin/shutdown'
        return $result
    }

    Write-Warn '优雅停止未在时限内完成；对已记录且重新校验通过的 Runtime PID 执行回退结束（含其子进程）。'
    $killed = New-Object System.Collections.Generic.List[int]
    foreach ($v in $verified) {
        $re = Get-VerifiedRuntimeProcess -ProcessId ([int]$v.pid) -State $rs.State
        if (-not $re.verified) {
            if ($re.alive) { Write-Warn ("PID " + $v.pid + " 重新校验未通过（" + $re.reason + "），不会结束它。") }
            continue
        }
        $oldEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            & taskkill.exe /PID ([int]$v.pid) /T /F 2>$null | Out-Null
        } catch { } finally { $ErrorActionPreference = $oldEap }
        $killed.Add([int]$v.pid)
    }
    $result.killed_pids = $killed.ToArray()
    $waitUntil = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $waitUntil) {
        Start-Sleep -Milliseconds 400
        $still = 0
        foreach ($id in $result.verified_pids) { if (Get-Process -Id ([int]$id) -ErrorAction SilentlyContinue) { $still++ } }
        if ($still -eq 0) { break }
    }
    $stillAlive = @()
    foreach ($id in $result.verified_pids) { if (Get-Process -Id ([int]$id) -ErrorAction SilentlyContinue) { $stillAlive += [int]$id } }
    if ($stillAlive.Count -eq 0) {
        $result.status = 'stopped_fallback'
        $result.detail = 'stopped via verified PID fallback (recorded runtime PID + command line/start-time re-verification)'
        return $result
    }
    $result.ok = $false
    $result.status = 'failed'
    $result.detail = 'ELA runtime still alive after graceful API and verified PID fallback: ' + ($stillAlive -join ', ')
    return $result
}

# ---------------------------------------------------------------------------
# Safe deletion helpers
# ---------------------------------------------------------------------------

function Test-InsideProtected {
    param([string]$Path)
    foreach ($p in $script:ProtectedPaths) {
        if ((Test-SamePath $Path $p) -or (Test-ChildPath $Path $p)) { return $true }
    }
    return $false
}

function Test-IsModelLikeFile {
    param([string]$Path)
    return ($Path -match '(?i)\.(gguf|ggml|safetensors|bin|pt|pth|onnx)$')
}

function Remove-SafeFile {
    param([string]$Path, [string]$Root, [bool]$Purge)
    if (-not (Test-ChildPath $Path $Root)) { return }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    if (Test-InsideProtected $Path) {
        if (-not ($script:ProtectedSkipped -contains $Path)) { $script:ProtectedSkipped.Add($Path) }
        return
    }
    if ($Purge -and (Test-IsModelLikeFile $Path)) {
        if (-not ($script:ProtectedSkipped -contains $Path)) { $script:ProtectedSkipped.Add($Path) }
        return
    }
    if (Test-IsReparsePoint $Path) {
        if (-not ($script:ReparseSkipped -contains $Path)) { $script:ReparseSkipped.Add($Path) }
        return
    }
    try {
        Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
        if (-not ($script:DeletedFiles -contains $Path)) { $script:DeletedFiles.Add($Path) }
    } catch {
        $script:DeleteErrors.Add($Path + ': ' + $_.Exception.Message)
    }
}

function Remove-SafeTree {
    param([string]$Path, [string]$Root, [bool]$Purge)
    if (-not (Test-ChildPath $Path $Root)) { return }
    if (-not (Test-Path -LiteralPath $Path)) { return }
    if (Test-InsideProtected $Path) {
        if (-not ($script:ProtectedSkipped -contains $Path)) { $script:ProtectedSkipped.Add($Path) }
        return
    }
    if (Test-IsReparsePoint $Path) {
        if (-not ($script:ReparseSkipped -contains $Path)) { $script:ReparseSkipped.Add($Path) }
        return
    }
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if (-not $item) { return }
    if ($item.PSIsContainer) {
        foreach ($child in @(Get-ChildItem -LiteralPath $Path -Force -ErrorAction SilentlyContinue)) {
            Remove-SafeTree -Path $child.FullName -Root $Root -Purge $Purge
        }
        try {
            $remaining = @(Get-ChildItem -LiteralPath $Path -Force -ErrorAction SilentlyContinue | Select-Object -First 1)
            if ($remaining.Count -eq 0) {
                Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
                if (-not ($script:DeletedDirs -contains $Path)) { $script:DeletedDirs.Add($Path) }
            }
        } catch {
            $script:DeleteErrors.Add($Path + ': ' + $_.Exception.Message)
        }
    } else {
        Remove-SafeFile -Path $Path -Root $Root -Purge $Purge
    }
}

function Remove-EmptyDir {
    param([string]$Dir, [string]$Root)
    if (-not (Test-ChildPath $Dir $Root)) { return }
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { return }
    if (Test-IsReparsePoint $Dir) { return }
    if (Test-InsideProtected $Dir) { return }
    try {
        $remaining = @(Get-ChildItem -LiteralPath $Dir -Force -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($remaining.Count -eq 0) {
            Remove-Item -LiteralPath $Dir -Force -ErrorAction Stop
            if (-not ($script:DeletedDirs -contains $Dir)) { $script:DeletedDirs.Add($Dir) }
        }
    } catch { }
}

# ---------------------------------------------------------------------------

function Invoke-Uninstall {
    param([string]$InstallDir)

    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host (' ' + $script:DisplayName + ' - uninstall') -ForegroundColor Cyan
    Write-Host '============================================================' -ForegroundColor Cyan

    if (-not (Test-Path -LiteralPath $InstallDir -PathType Container)) {
        Fail 2 ("安装目录不存在，且没有 .ela-install.json 标记；拒绝卸载: " + $InstallDir)
    }
    $markerPath = Join-Path $InstallDir '.ela-install.json'
    if (-not (Test-Path -LiteralPath $markerPath -PathType Leaf)) {
        Fail 2 ("未找到 .ela-install.json 标记，拒绝删除任何文件（-Force 也不能绕过该检查）: " + $InstallDir + "。请确认 -InstallDir 指向由 install.ps1 安装的目录。")
    }
    $marker = Read-JsonFile $markerPath
    if (-not $marker -or [string]$marker.product -ne $script:ProductName -or -not $marker.install_dir) {
        Fail 2 ("已有 .ela-install.json 无效或不属于 " + $script:DisplayName + "，拒绝删除: " + $markerPath)
    }
    if (Test-SamePath $InstallDir ([System.IO.Path]::GetPathRoot($InstallDir))) {
        Fail 2 ("拒绝卸载磁盘根目录: " + $InstallDir)
    }
    $dangerous = @($env:USERPROFILE, $env:LOCALAPPDATA, $env:APPDATA, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:SystemRoot, $env:windir)
    foreach ($d in $dangerous) {
        if ($d -and (Test-SamePath $InstallDir (Resolve-FullPath $d))) {
            Fail 2 ("拒绝卸载系统/用户根目录: " + $InstallDir)
        }
    }
    if (Test-IsReparsePoint $InstallDir) { Fail 2 ("InstallDir 是重解析点（junction/symlink），拒绝卸载: " + $InstallDir) }

    $markerDir = Resolve-FullPath ([string]$marker.install_dir)
    if (-not (Test-SamePath $markerDir $InstallDir)) {
        if (-not $Force) {
            Fail 2 ("标记中的 install_dir（" + $markerDir + "）与 -InstallDir 不一致，拒绝删除。若确认是移动后的便携安装，请加 -Force；否则请使用正确的 -InstallDir。")
        }
        # Moved portable install: require positive evidence that this really is an ELA tree.
        $looksLike = (Test-Path -LiteralPath (Join-Path $InstallDir 'ela\__main__.py') -PathType Leaf) -or
                     (Test-Path -LiteralPath (Join-Path $InstallDir 'start.ps1') -PathType Leaf) -or
                     (Test-Path -LiteralPath (Join-Path $InstallDir 'version.json') -PathType Leaf)
        if (-not $looksLike -and $marker.files) {
            foreach ($f in @($marker.files)) {
                $rel = if ($f -is [string]) { $f } else { [string]$f.path }
                if ($rel -and (Test-Path -LiteralPath (Join-Path $InstallDir $rel) -PathType Leaf)) { $looksLike = $true; break }
            }
        }
        if (-not $looksLike) {
            Fail 2 ("标记中的 install_dir 与当前目录不同，且目录不像 ELA 安装；即使 -Force 也拒绝删除: " + $InstallDir)
        }
        Write-Warn ("标记中的 install_dir（" + $markerDir + "）与当前目录不同；因 -Force 继续从 " + $InstallDir + " 卸载。")
    }

    if (-not $PurgeData -and -not $KeepData) {
        Fail 2 '仅 -KeepData:$false 不会删除数据；删除用户数据请明确使用 -PurgeData。'
    }
    $script:IsPurge = [bool]$PurgeData

    $root = $InstallDir
    $configPath = Join-Path $root 'config\runtime.json'
    $configExists = Test-Path -LiteralPath $configPath -PathType Leaf
    $config = $null
    if ($configExists) { $config = Read-JsonFile $configPath }
    if ($PurgeData -and $configExists -and -not $config) {
        Fail 2 'config/runtime.json 无法解析，无法读取模型路径；为保护模型文件，拒绝 -PurgeData。请修复/备份配置后重试，或先使用不带 -PurgeData 的卸载。'
    }

    # ---- protect configured model paths ---------------------------------------
    $modelPaths = New-Object System.Collections.Generic.List[string]
    if ($config -and $config.models) {
        foreach ($m in @($config.models)) {
            if (-not $m) { continue }
            $mp = [string]$m.path
            if (-not $mp) { continue }
            $full = $null
            if ([System.IO.Path]::IsPathRooted($mp)) { $full = Resolve-FullPath $mp } else { $full = Resolve-FullPath (Join-Path $root $mp) }
            if ($full -and -not ($modelPaths -contains $full)) { $modelPaths.Add($full) }
        }
    }
    foreach ($p in $modelPaths) { $script:ProtectedPaths.Add($p) }

    # ---- stop runtime ---------------------------------------------------------
    Write-Step '停止正在运行的 Runtime（如存在）'
    $stop = Stop-ElaRuntime -Root $root
    if (-not $stop.ok) {
        Fail 8 ("无法停止正在运行的 Runtime，卸载中止（未删除任何文件）: " + $stop.detail)
    }
    if ($stop.status -eq 'not_running') { Write-Host ("  " + $stop.detail) }
    else { Write-Ok ("Runtime 已停止（" + $stop.status + "）: " + $stop.detail) }

    # ---- remove program files -------------------------------------------------
    Write-Step '删除已安装程序文件（保留用户数据）'
    $standardDataDirs = @('config', 'logs', 'runtime_data', 'work', 'backups')
    # $dataDirs = top-level names treated as data (used to avoid deleting a program
    # dir that happens to contain a custom data dir); $dataPrefixes = exact relative
    # dir prefixes preserved by default and purged by -PurgeData.
    $dataDirs = New-Object System.Collections.Generic.List[string]
    foreach ($d in $standardDataDirs) { $dataDirs.Add($d) }
    $dataPrefixes = New-Object System.Collections.Generic.List[string]
    foreach ($d in $standardDataDirs) { $dataPrefixes.Add($d) }
    $customDataRels = New-Object System.Collections.Generic.List[string]
    # Custom in-install data/log dirs configured in runtime.json are also data.
    $settings = Get-RuntimeSettings -Root $root
    foreach ($candidate in @($settings.DataDir, $settings.LogDir)) {
        if (-not $candidate) { continue }
        $full = $null
        try { $full = Resolve-FullPath ([string]$candidate) } catch { $full = $null }
        if ($full -and (Test-ChildPath $full $root)) {
            $rel = $full.Substring($root.Length).TrimStart('\')
            if (-not $rel) { continue }
            $top = ($rel.Split([char]'\'))[0]
            if ($top -and -not ($dataDirs -contains $top)) { $dataDirs.Add($top) }
            if (-not ($standardDataDirs -contains $top) -and -not ($dataPrefixes -contains $rel)) {
                $dataPrefixes.Add($rel)
                $customDataRels.Add($rel)
            }
        } elseif ($full -and -not (Test-SamePath $full $root)) {
            Write-Warn ("配置的数据/日志目录在安装目录之外，不会删除也不会访问: " + $full)
        }
    }
    $dataDirArray = $dataPrefixes.ToArray()

    function Test-UnderDataDir {
        param([string]$Rel)
        foreach ($d in $dataDirArray) {
            if ($Rel -ieq $d -or $Rel.StartsWith($d + '\', [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
        }
        return $false
    }

    $manifestRels = New-Object System.Collections.Generic.List[string]
    if ($marker.files) {
        foreach ($f in @($marker.files)) {
            $rel = if ($f -is [string]) { $f } else { [string]$f.path }
            if (-not $rel) { continue }
            $rel = ([string]$rel).Replace('/', '\').TrimStart('\')
            if ([System.IO.Path]::IsPathRooted($rel)) { continue }
            if ($rel -match '(^|\\)\.\.(\\|$)') { continue }
            if (-not ($manifestRels -contains $rel)) { $manifestRels.Add($rel) }
        }
    }

    $deletedBefore = $script:DeletedFiles.Count
    foreach ($rel in $manifestRels) {
        if (Test-UnderDataDir $rel) { continue }
        if ($rel -ieq '.ela-install.json' -or $rel -ieq 'version.json') { continue }
        $full = Join-Path $root $rel
        if (Test-ChildPath $full $root) { Remove-SafeFile -Path $full -Root $root -Purge $false }
    }

    foreach ($dirName in @('ela', 'docs', 'scripts', 'tests', 'bench', 'reports')) {
        if ($dataDirs -contains $dirName) { continue }
        $dp = Join-Path $root $dirName
        if (Test-Path -LiteralPath $dp -PathType Container) { Remove-SafeTree -Path $dp -Root $root -Purge $false }
        elseif (Test-Path -LiteralPath $dp -PathType Leaf) { Remove-SafeFile -Path $dp -Root $root -Purge $false }
    }

    foreach ($f in @(Get-ChildItem -LiteralPath $root -File -Force -ErrorAction SilentlyContinue)) {
        $ext = $f.Extension.ToLowerInvariant()
        if (@('.md', '.txt', '.toml', '.ini', '.ps1', '.cmd') -contains $ext) {
            Remove-SafeFile -Path $f.FullName -Root $root -Purge $false
        }
    }

    # Remove now-empty directories that were part of the installed manifest
    # (excluding user data dirs and the install root itself).
    $parentDirs = @{}
    foreach ($rel in $manifestRels) {
        if (Test-UnderDataDir $rel) { continue }
        $parent = Split-Path -Parent $rel
        while ($parent -and $parent -ne '.' -and $parent -ne '') {
            $full = Join-Path $root $parent
            if (Test-ChildPath $full $root) { $parentDirs[$full] = $true }
            $next = Split-Path -Parent $parent
            if ($next -eq $parent) { break }
            $parent = $next
        }
    }
    foreach ($d in @($parentDirs.Keys | Sort-Object -Property Length -Descending)) { Remove-EmptyDir -Dir ([string]$d) -Root $root }

    # ---- optionally purge data -------------------------------------------------
    if ($PurgeData) {
        Write-Step '清理用户数据（-PurgeData；受保护的模型路径不会被删除）'
        $purgeTargets = New-Object System.Collections.Generic.List[string]
        foreach ($d in $standardDataDirs) { $purgeTargets.Add($d) }
        foreach ($rel in $customDataRels) { $purgeTargets.Add($rel) }
        foreach ($d in $purgeTargets) {
            $dp = Join-Path $root $d
            if (Test-Path -LiteralPath $dp) {
                $before = $script:DeletedFiles.Count
                Remove-SafeTree -Path $dp -Root $root -Purge $true
                $script:PurgedDirs.Add($d)
                Write-Host ("  清理: " + $d + "\ （删除文件 " + ($script:DeletedFiles.Count - $before) + " 个）")
            }
        }
        # If only a nested custom data dir was purged (e.g. data\ela), remove now-empty
        # parent directories such as data\ when nothing else remains there.
        foreach ($rel in $customDataRels) {
            $parent = Split-Path -Parent $rel
            while ($parent -and $parent -ne '.' -and $parent -ne '') {
                $pfull = Join-Path $root $parent
                if ((Test-ChildPath $pfull $root) -and -not ($dataPrefixes -contains $parent)) { Remove-EmptyDir -Dir $pfull -Root $root }
                $next = Split-Path -Parent $parent
                if ($next -eq $parent) { break }
                $parent = $next
            }
        }
        foreach ($p in $script:ProtectedPaths) {
            if ((Test-SamePath $p $root) -or (Test-ChildPath $p $root)) { Write-Warn ("模型路径受保护，保留: " + $p) }
        }
    } else {
        foreach ($d in $dataDirArray) {
            if (Test-Path -LiteralPath (Join-Path $root $d)) { $script:KeptDataDirs.Add($d) }
        }
        Write-Host ("  已保留用户数据目录: " + (($script:KeptDataDirs | ForEach-Object { $_ + '\' }) -join ', '))
    }

    # ---- marker/version/root cleanup ------------------------------------------
    $canFinalize = ($script:DeleteErrors.Count -eq 0)
    if ($canFinalize) {
        foreach ($f in @('version.json', '.ela-install.json')) {
            $fp = Join-Path $root $f
            if (Test-Path -LiteralPath $fp -PathType Leaf) { Remove-SafeFile -Path $fp -Root $root -Purge $false }
        }
        if ($script:DeleteErrors.Count -eq 0) {
            $remaining = @(Get-ChildItem -LiteralPath $root -Force -ErrorAction SilentlyContinue)
            if ($remaining.Count -eq 0) {
                try { Remove-Item -LiteralPath $root -Force -ErrorAction Stop; Write-Ok ("安装目录已清空并移除: " + $root) } catch { Write-Warn ("安装目录为空但无法移除: " + $_.Exception.Message) }
            }
        }
    }

    # ---- summary ---------------------------------------------------------------
    $remainingTop = @()
    if (Test-Path -LiteralPath $root -PathType Container) { $remainingTop = @(Get-ChildItem -LiteralPath $root -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.Name } | Sort-Object) }

    Write-Host ''
    Write-Host '============================================================' -ForegroundColor Green
    Write-Host (' ' + $script:DisplayName + ' 卸载' + $(if ($script:DeleteErrors.Count -eq 0) { '完成' } else { '未完全完成' })) -ForegroundColor $(if ($script:DeleteErrors.Count -eq 0) { 'Green' } else { 'Yellow' })
    Write-Host '============================================================' -ForegroundColor Green
    Write-Host ("  安装目录:       " + $root)
    Write-Host ("  删除程序文件:   " + $script:DeletedFiles.Count + " 个；删除目录: " + $script:DeletedDirs.Count + " 个")
    if ($PurgeData) {
        Write-Host ("  已清理数据目录: " + (($script:PurgedDirs | ForEach-Object { $_ + '\' }) -join ', '))
    } else {
        Write-Host ("  保留用户数据:   " + (($script:KeptDataDirs | ForEach-Object { $_ + '\' }) -join ', '))
        Write-Host '                  （需要连同数据一起清理时使用: uninstall.ps1 -PurgeData）'
    }
    if ($script:ProtectedSkipped.Count -gt 0) {
        Write-Host ("  受保护未删除:   " + $script:ProtectedSkipped.Count + " 项（模型路径/模型类文件）") -ForegroundColor Yellow
        foreach ($p in ($script:ProtectedSkipped | Select-Object -First 12)) { Write-Host ("    - " + $p) }
        if ($script:ProtectedSkipped.Count -gt 12) { Write-Host ("    ... 共 " + $script:ProtectedSkipped.Count + " 项") }
    }
    if ($script:ReparseSkipped.Count -gt 0) {
        Write-Host ("  重解析点未跟随/未删除: " + $script:ReparseSkipped.Count + " 项") -ForegroundColor Yellow
        foreach ($p in ($script:ReparseSkipped | Select-Object -First 8)) { Write-Host ("    - " + $p) }
    }
    if ($remainingTop.Count -gt 0) {
        Write-Host ("  安装目录仍保留: " + ($remainingTop -join ', '))
    } else {
        Write-Host '  安装目录已不存在（已完全移除）。'
    }
    if ($script:DeleteErrors.Count -gt 0) {
        Write-Host ''
        Write-Host ("[ERROR] 有 " + $script:DeleteErrors.Count + " 项无法删除；为便于重试已保留 .ela-install.json / version.json（若仍存在）。") -ForegroundColor Red
        foreach ($e in ($script:DeleteErrors | Select-Object -First 12)) { Write-Host ("    - " + $e) -ForegroundColor Red }
        exit 1
    }
    Write-Host ''
    Write-Host ("卸载完成（exit 0）。")
}

try {
    $scriptDir = $PSScriptRoot
    $scriptIsInstalled = Test-Path -LiteralPath (Join-Path $scriptDir '.ela-install.json') -PathType Leaf
    if (-not $InstallDir) {
        if ($scriptIsInstalled) { $InstallDir = $scriptDir }
        else { $InstallDir = Join-Path $env:LOCALAPPDATA 'Programs\EasyLLMAccelerator' }
    }
    $InstallDir = Resolve-FullPath $InstallDir
    Invoke-Uninstall -InstallDir $InstallDir
    exit 0
} catch {
    Write-Host ''
    Write-Host ("[ERROR] 未预期的卸载错误: " + $_.Exception.Message) -ForegroundColor Red
    if ($_.ScriptStackTrace) { Write-Host $_.ScriptStackTrace -ForegroundColor DarkGray }
    exit 1
}
