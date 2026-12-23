<#
.SYNOPSIS
    Easy LLM Accelerator - in-place upgrade with backup and graceful service stop.

.DESCRIPTION
    Upgrades an existing, marked installation (InstallDir\.ela-install.json must exist)
    from SourceDir. Steps:
      1. validate install + new payload, compare versions (downgrade needs -Force);
      2. gracefully stop a running runtime (HTTP POST /admin/shutdown first, using
         runtime_state.json / runtime.pid; only a PID that was recorded there and whose
         command line is verified as this project's "python -m ela serve" may be
         force-terminated as a last resort; unrelated processes are never touched);
      3. back up the old program files, config, version.json and marker to
         InstallDir\backups\upgrade-<oldversion>-<timestamp>\ with backup_manifest.json;
      4. run install.ps1 in place (-Force), preserving config/logs/runtime_data/work/
         backups unless -ForceConfig is given;
      5. verify config preservation and record previous_version / upgrade_backup in
         .ela-install.json and version.json.

    No registry, service, scheduled task, environment variable or driver is modified.

.PARAMETER InstallDir
    Installed directory. Default: this script's directory if it is an installed tree
    (.ela-install.json present), otherwise %LOCALAPPDATA%\Programs\EasyLLMAccelerator.

.PARAMETER SourceDir
    New release payload directory. Default: this script's directory when it is a
    payload (project root) and not an installed tree; otherwise required.

.PARAMETER ForceConfig
    Overwrite the installed config with the payload config (a backup is taken).
    Default: preserve existing config files.

.PARAMETER SkipDoctor
    Passed to install.ps1: skip Python version / dependency checks.

.PARAMETER NoVerify
    Passed to install.ps1: skip SHA-256 verification of copied files.

.PARAMETER PythonPath
    Passed to install.ps1 when provided.

.PARAMETER Force
    Allow downgrade, and allow reusing a marker whose install_dir differs (moved
    portable install). Also passed to install.ps1.

.PARAMETER CreateShortcuts
    Passed to install.ps1 (opt-in; not used by tests).

.NOTES
    Exit codes:
      0  upgraded
      1  unexpected error / post-upgrade config check failed
      2  usage / not an ELA install / unsafe target / downgrade refused
      3  invalid source payload
      4  Python missing or too old (from install.ps1)
      5  dependencies missing (files upgraded; pip not run)
      6  post-copy verification failed
      8  could not stop the running runtime; nothing was modified

    Compatible with Windows PowerShell 5.1 and PowerShell 7+.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = '',
    [string]$SourceDir = '',
    [switch]$ForceConfig,
    [switch]$SkipDoctor,
    [switch]$NoVerify,
    [string]$PythonPath = '',
    [switch]$Force,
    [switch]$CreateShortcuts
)

$ErrorActionPreference = 'Stop'
$script:ProductName = 'easy-llm-accelerator'
$script:DisplayName = 'Easy LLM Accelerator'
$script:Timestamp = (Get-Date).ToString('yyyyMMdd-HHmmss')
$script:NowIso = (Get-Date).ToString('o')
$script:StrictUtf8 = New-Object System.Text.UTF8Encoding($false)
$script:SourceRoot = ''

function Write-Info { param([string]$Message) Write-Host $Message }
function Write-Step { param([string]$Message) Write-Host ''; Write-Host ("== " + $Message + " ==") -ForegroundColor Cyan }
function Write-Ok { param([string]$Message) Write-Host ("  [OK] " + $Message) -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host ("  [WARN] " + $Message) -ForegroundColor Yellow }
function Fail {
    param([int]$Code, [string]$Message)
    Write-Host ''
    Write-Host ("[ERROR] " + $Message) -ForegroundColor Red
    Write-Host ("Upgrade failed (exit code " + $Code + ").") -ForegroundColor Red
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
function Write-JsonFile {
    param([string]$Path, $Object)
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    [System.IO.File]::WriteAllText($Path, (($Object | ConvertTo-Json -Depth 12) + "`n"), $script:StrictUtf8)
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

function Get-SourceVersion {
    param([string]$Root)
    $vp = Join-Path $Root 'version.json'
    if (Test-Path -LiteralPath $vp -PathType Leaf) { $o = Read-JsonFile $vp; if ($o -and $o.version) { return [string]$o.version } }
    $cp = Join-Path $Root 'config\runtime.json'
    if (Test-Path -LiteralPath $cp -PathType Leaf) { $o = Read-JsonFile $cp; if ($o -and $o.version) { return [string]$o.version } }
    $pp = Join-Path $Root 'pyproject.toml'
    if (Test-Path -LiteralPath $pp -PathType Leaf) {
        try { $m = Select-String -LiteralPath $pp -Pattern '^\s*version\s*=\s*"([^"]+)"' -Encoding UTF8 | Select-Object -First 1; if ($m) { return [string]$m.Matches[0].Groups[1].Value } } catch { }
    }
    $ip = Join-Path $Root 'ela\__init__.py'
    if (Test-Path -LiteralPath $ip -PathType Leaf) {
        try { $m = Select-String -LiteralPath $ip -Pattern '__version__\s*=\s*"([^"]+)"' -Encoding UTF8 | Select-Object -First 1; if ($m) { return [string]$m.Matches[0].Groups[1].Value } } catch { }
    }
    return $null
}

function Get-InstalledVersion {
    param([string]$Root, $Marker)
    if ($Marker -and $Marker.version) { return [string]$Marker.version }
    $vp = Join-Path $Root 'version.json'
    if (Test-Path -LiteralPath $vp -PathType Leaf) { $o = Read-JsonFile $vp; if ($o -and $o.version) { return [string]$o.version } }
    return (Get-SourceVersion -Root $Root)
}

function Compare-VersionStrings {
    param([string]$A, [string]$B)
    try {
        $va = [version](($A -replace '^[vV]', '').Split('-')[0])
        $vb = [version](($B -replace '^[vV]', '').Split('-')[0])
        return $va.CompareTo($vb)
    } catch { return [string]::CompareOrdinal($A, $B) }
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

# ---------------------------------------------------------------------------
# Runtime stop helpers
# ---------------------------------------------------------------------------

function Get-RuntimeSettings {
    param([string]$Root)
    $res = [ordered]@{
        Host = '127.0.0.1'; Port = 8765; ApiKey = $null;
        DataDir = (Join-Path $Root 'runtime_data'); ConfigPath = (Join-Path $Root 'config\runtime.json'); ConfigOk = $false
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
            if ($cfg.runtime -and $cfg.runtime.data_dir) {
                $d = [string]$cfg.runtime.data_dir
                if ([System.IO.Path]::IsPathRooted($d)) { $res.DataDir = Resolve-FullPath $d } else { $res.DataDir = Resolve-FullPath (Join-Path $Root $d) }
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

# A PID is only considered "ours" when it is alive, recorded in this install's
# runtime_state.json / runtime.pid, its command line is an ELA "python -m ela serve"
# invocation, and (when available) its start time matches started_at.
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

    # Fallback: only PIDs recorded by this install AND re-verified right before the kill.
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
# Backup helpers
# ---------------------------------------------------------------------------

function Get-InstalledProgramFiles {
    param([string]$Root, $Marker)
    $dataDirs = @('config', 'logs', 'runtime_data', 'work', 'backups')
    $list = New-Object System.Collections.Generic.List[string]
    $seen = @{}
    if ($Marker -and $Marker.files) {
        foreach ($f in @($Marker.files)) {
            $rel = if ($f -is [string]) { $f } else { [string]$f.path }
            if (-not $rel) { continue }
            $rel = ([string]$rel).Replace('/', '\').TrimStart('\')
            if ($rel -match '(^|\\)\.\.(\\|$)') { continue }
            if (-not (Test-Path -LiteralPath (Join-Path $Root $rel) -PathType Leaf)) { continue }
            $isData = $false
            foreach ($d in $dataDirs) { if ($rel -ieq $d -or $rel.StartsWith($d + '\', [System.StringComparison]::OrdinalIgnoreCase)) { $isData = $true; break } }
            if ($isData) { continue }
            $key = $rel.ToLowerInvariant()
            if (-not $seen.ContainsKey($key)) { $seen[$key] = $true; $list.Add($rel) }
        }
    }
    foreach ($dirName in @('ela', 'docs', 'scripts', 'tests', 'bench', 'reports')) {
        $dp = Join-Path $Root $dirName
        if (-not (Test-Path -LiteralPath $dp -PathType Container)) { continue }
        if (Test-IsReparsePoint $dp) { continue }
        foreach ($f in @(Get-ChildItem -LiteralPath $dp -Recurse -File -Force -ErrorAction SilentlyContinue)) {
            $rel = $f.FullName.Substring($Root.Length).TrimStart('\')
            $key = $rel.ToLowerInvariant()
            if (-not $seen.ContainsKey($key)) { $seen[$key] = $true; $list.Add($rel) }
        }
    }
    foreach ($f in @(Get-ChildItem -LiteralPath $Root -File -Force -ErrorAction SilentlyContinue)) {
        $ext = $f.Extension.ToLowerInvariant()
        if (@('.md', '.txt', '.toml', '.ini', '.ps1', '.cmd') -contains $ext) {
            $rel = $f.Name
            $key = $rel.ToLowerInvariant()
            if (-not $seen.ContainsKey($key)) { $seen[$key] = $true; $list.Add($rel) }
        }
    }
    return @($list | Sort-Object)
}

function Add-BackupFile {
    param([string]$Root, [string]$Dest, [string]$Rel, $Manifest)
    $src = Join-Path $Root $Rel
    if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { return }
    $dst = Join-Path $Dest $Rel
    $dstDir = Split-Path -Parent $dst
    if ($dstDir -and -not (Test-Path -LiteralPath $dstDir)) { New-Item -ItemType Directory -Force -Path $dstDir | Out-Null }
    Copy-Item -LiteralPath $src -Destination $dst -Force
    $entry = [ordered]@{
        path = $Rel.Replace('\', '/')
        size = [long](Get-Item -LiteralPath $dst).Length
        sha256 = Get-Sha256 $dst
    }
    $Manifest.Add($entry)
}

function New-UpgradeBackup {
    param([string]$Root, [string]$OldVersion, $Marker)
    $backupsRoot = Join-Path $Root 'backups'
    if (-not (Test-Path -LiteralPath $backupsRoot)) { New-Item -ItemType Directory -Force -Path $backupsRoot | Out-Null }
    $safeVer = ($OldVersion -replace '[^0-9A-Za-z._-]', '_')
    if (-not $safeVer) { $safeVer = 'unknown' }
    $baseName = 'upgrade-' + $safeVer + '-' + $script:Timestamp
    $dest = Join-Path $backupsRoot $baseName
    $n = 2
    while (Test-Path -LiteralPath $dest) { $dest = Join-Path $backupsRoot ($baseName + '-' + $n); $n++ }
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $manifestFiles = New-Object System.Collections.Generic.List[object]
    $programRels = @(Get-InstalledProgramFiles -Root $Root -Marker $Marker)
    foreach ($rel in $programRels) { Add-BackupFile -Root $Root -Dest $dest -Rel ([string]$rel) -Manifest $manifestFiles }
    $configFiles = New-Object System.Collections.Generic.List[string]
    $configDir = Join-Path $Root 'config'
    if (Test-Path -LiteralPath $configDir -PathType Container) {
        foreach ($f in @(Get-ChildItem -LiteralPath $configDir -Recurse -File -Force -ErrorAction SilentlyContinue)) {
            $rel = $f.FullName.Substring($Root.Length).TrimStart('\')
            Add-BackupFile -Root $Root -Dest $dest -Rel $rel -Manifest $manifestFiles
            $configFiles.Add($rel.Replace('\', '/'))
        }
    }
    foreach ($extra in @('version.json', '.ela-install.json')) {
        if (Test-Path -LiteralPath (Join-Path $Root $extra) -PathType Leaf) {
            Add-BackupFile -Root $Root -Dest $dest -Rel $extra -Manifest $manifestFiles
        }
    }
    $manifest = [ordered]@{
        schema = 1
        kind = 'ela-upgrade-backup'
        product = $script:ProductName
        old_version = $OldVersion
        created_at = $script:NowIso
        install_dir = $Root
        source_for_upgrade = $script:SourceRoot
        program_file_count = $programRels.Count
        config_files = $configFiles.ToArray()
        files = $manifestFiles.ToArray()
        user_data_preserved = @('config', 'logs', 'runtime_data', 'work', 'backups')
        restore_hint = 'Copy the backed-up program files, config\, version.json and .ela-install.json back into InstallDir after stopping the runtime.'
    }
    Write-JsonFile -Path (Join-Path $dest 'backup_manifest.json') -Object $manifest
    return [ordered]@{
        dir = $dest
        rel = 'backups\' + (Split-Path -Leaf $dest)
        manifest_files = $manifestFiles.Count
        program_files = $programRels.Count
        config_files = $configFiles.Count
    }
}

function Add-MarkerNote {
    param([string]$Path, [hashtable]$Fields)
    $obj = Read-JsonFile $Path
    if (-not $obj) { return $false }
    foreach ($k in $Fields.Keys) {
        $obj | Add-Member -NotePropertyName $k -NotePropertyValue $Fields[$k] -Force
    }
    Write-JsonFile -Path $Path -Object $obj
    return $true
}

# ---------------------------------------------------------------------------

function Invoke-Upgrade {
    param([string]$InstallDir, [string]$SourceDir)

    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host (' ' + $script:DisplayName + ' - upgrade') -ForegroundColor Cyan
    Write-Host '============================================================' -ForegroundColor Cyan

    $markerPath = Join-Path $InstallDir '.ela-install.json'
    if (-not (Test-Path -LiteralPath $InstallDir -PathType Container)) { Fail 2 ("安装目录不存在: " + $InstallDir) }
    if (-not (Test-Path -LiteralPath $markerPath -PathType Leaf)) {
        Fail 2 ("目标目录缺少 .ela-install.json，不是由 install.ps1 安装的 Easy LLM Accelerator，拒绝升级: " + $InstallDir)
    }
    $marker = Read-JsonFile $markerPath
    if (-not $marker -or [string]$marker.product -ne $script:ProductName -or -not $marker.install_dir) {
        Fail 2 ("已有 .ela-install.json 无效或不属于 " + $script:DisplayName + ": " + $markerPath)
    }
    if (-not (Test-SamePath (Resolve-FullPath ([string]$marker.install_dir)) $InstallDir)) {
        if (-not $Force) {
            Fail 2 ("标记中的 install_dir（" + $marker.install_dir + "）与 -InstallDir 不一致。若确认是移动后的便携安装，请加 -Force；否则请使用正确的 -InstallDir。")
        }
        Write-Warn '标记中的 install_dir 与当前目标不同；因 -Force 继续。'
    }
    if (Test-IsReparsePoint $InstallDir) { Fail 2 ("InstallDir 是重解析点（junction/symlink），拒绝升级: " + $InstallDir) }
    if (-not $SourceDir) { Fail 2 '请指定新版发布包目录: -SourceDir <目录>。' }
    if (-not (Test-Path -LiteralPath $SourceDir -PathType Container)) { Fail 3 ("源目录不存在: " + $SourceDir) }
    $missing = @(Test-PayloadSource -Root $SourceDir)
    if ($missing.Count -gt 0) { Fail 3 ("源目录不是有效的发布包，缺少: " + ($missing -join ', ') + "（SourceDir=" + $SourceDir + "）") }
    $sourceConfig = Read-JsonFile (Join-Path $SourceDir 'config\runtime.json')
    if (-not $sourceConfig) { Fail 3 '源目录 config\runtime.json 无法解析。' }
    if ((Test-SamePath $InstallDir $SourceDir) -or (Test-ChildPath $SourceDir $InstallDir)) {
        Fail 2 ("SourceDir 必须位于 InstallDir 之外且不能等于 InstallDir: SourceDir=" + $SourceDir + ", InstallDir=" + $InstallDir)
    }

    $oldVersion = Get-InstalledVersion -Root $InstallDir -Marker $marker
    $newVersion = Get-SourceVersion -Root $SourceDir
    if (-not $oldVersion) { Fail 2 '无法确定已安装版本（.ela-install.json / version.json / config）。' }
    if (-not $newVersion) { Fail 3 '无法从新版发布包识别版本号。' }
    $cmp = Compare-VersionStrings $newVersion $oldVersion
    if ($cmp -lt 0 -and -not $Force) {
        Fail 2 ("拒绝降级: " + $oldVersion + " -> " + $newVersion + "。如确需降级请加 -Force。")
    }
    if ($cmp -lt 0) { Write-Warn ("降级: " + $oldVersion + " -> " + $newVersion + "（-Force）") }
    elseif ($cmp -eq 0) { Write-Host ("版本相同（" + $oldVersion + " -> " + $newVersion + "）：将执行修复/重装并创建备份。") }
    Write-Host ("安装目录: " + $InstallDir)
    Write-Host ("新版 source: " + $SourceDir)
    Write-Host ("版本:     " + $oldVersion + " -> " + $newVersion)

    # 1. stop service (graceful first, never kill unrelated PIDs)
    Write-Step '停止正在运行的 Runtime（如存在）'
    $stop = Stop-ElaRuntime -Root $InstallDir
    if (-not $stop.ok) {
        Fail 8 ("无法停止正在运行的 Runtime，升级中止（未修改任何文件）: " + $stop.detail)
    }
    if ($stop.status -eq 'not_running') { Write-Host ("  " + $stop.detail) }
    else { Write-Ok ("Runtime 已停止（" + $stop.status + "）: " + $stop.detail) }

    # 2. backup old program + config + version + marker
    Write-Step '备份旧版本程序与配置'
    $backup = New-UpgradeBackup -Root $InstallDir -OldVersion $oldVersion -Marker $marker
    Write-Ok ("备份目录: " + $backup.dir)
    Write-Host ("  已备份程序文件 " + $backup.program_files + " 个、配置 " + $backup.config_files + " 个，清单 backup_manifest.json（共 " + $backup.manifest_files + " 个文件）。")

    # 3. run install.ps1 (same logic, in place)
    Write-Step ('执行升级安装 ' + $oldVersion + ' -> ' + $newVersion)
    $installScript = Join-Path $PSScriptRoot 'install.ps1'
    if (-not (Test-Path -LiteralPath $installScript -PathType Leaf)) { $installScript = Join-Path $SourceDir 'install.ps1' }
    if (-not (Test-Path -LiteralPath $installScript -PathType Leaf)) { Fail 2 '找不到 install.ps1（应与 upgrade.ps1 同目录，或存在于新版发布包中）。' }
    # Hash-table splatting keeps named parameters/switches intact (array splatting
    # would pass "-SourceDir" as a positional token to a PowerShell script).
    $installParams = @{ InstallDir = $InstallDir; SourceDir = $SourceDir; Force = $true }
    if ($ForceConfig) { $installParams['ForceConfig'] = $true }
    if ($SkipDoctor) { $installParams['SkipDoctor'] = $true }
    if ($NoVerify) { $installParams['NoVerify'] = $true }
    if ($PythonPath) { $installParams['PythonPath'] = $PythonPath }
    if ($CreateShortcuts) { $installParams['CreateShortcuts'] = $true }

    $configPath = Join-Path $InstallDir 'config\runtime.json'
    $configHashBefore = $null
    if (Test-Path -LiteralPath $configPath -PathType Leaf) { $configHashBefore = Get-Sha256 $configPath }

    $installOutput = & $installScript @installParams *>&1 | Out-String
    $installCode = $LASTEXITCODE
    if ($installOutput -and $installOutput.Trim().Length -gt 0) { Write-Host $installOutput.TrimEnd() }

    # 4. annotate marker/version with upgrade provenance (also when deps exit 5,
    #    because the new version is installed and uninstall must remain possible).
    if ($installCode -eq 0 -or $installCode -eq 5) {
        $note = @{
            previous_version = $oldVersion
            upgrade_backup = $backup.rel
            upgraded_at = $script:NowIso
        }
        $m2 = Read-JsonFile $markerPath
        if ($m2 -and ([string]$m2.version -eq $newVersion)) {
            [void](Add-MarkerNote -Path $markerPath -Fields $note)
            [void](Add-MarkerNote -Path (Join-Path $InstallDir 'version.json') -Fields $note)
        }
    }

    if ($installCode -ne 0 -and $installCode -ne 5) {
        Write-Host ''
        Write-Host ("[ERROR] 升级安装步骤失败（install.ps1 exit " + $installCode + "）。旧版本备份保留在: " + $backup.dir) -ForegroundColor Red
        Write-Host '可先排查错误，再运行 install.ps1 重试；如需手工回滚，请将备份目录中的文件复制回安装目录。' -ForegroundColor Yellow
        exit $installCode
    }

    if ($installCode -eq 5) {
        Write-Host ''
        Write-Host ("[ERROR] 新版 " + $newVersion + " 的文件已就位并已备份旧版（" + $backup.rel + "），但 Python 依赖缺失；请按上面的 pip 指示安装后重试/启动。") -ForegroundColor Red
        exit 5
    }

    # 5. verify user config preservation
    if (-not $ForceConfig) {
        $configHashAfter = $null
        if (Test-Path -LiteralPath $configPath -PathType Leaf) { $configHashAfter = Get-Sha256 $configPath }
        if ($configHashBefore -and ($configHashBefore -ne $configHashAfter)) {
            Write-Host ''
            Write-Host "[ERROR] 升级后发现 config/runtime.json 被修改（默认应保留）。" -ForegroundColor Red
            Write-Host ("  旧版备份: " + $backup.dir + "（含 config 与程序文件）") -ForegroundColor Yellow
            Write-Host '  可用 -ForceConfig 明确覆盖配置，或从备份恢复 config 后重试。' -ForegroundColor Yellow
            exit 1
        }
        Write-Ok 'config/runtime.json 已保留（内容哈希未变）；logs/runtime_data/work/backups 未清理。'
    } else {
        $srcCfgHash = Get-Sha256 (Join-Path $SourceDir 'config\runtime.json')
        $dstCfgHash = Get-Sha256 $configPath
        if ($srcCfgHash -ne $dstCfgHash) {
            Write-Warn '使用 -ForceConfig 后安装配置与发布包配置哈希不一致，请检查。'
        } else {
            Write-Ok '已按 -ForceConfig 用发布包配置覆盖（旧配置已备份）。'
        }
    }

    $postMarker = Read-JsonFile $markerPath
    $postVersion = Read-JsonFile (Join-Path $InstallDir 'version.json')
    if (-not $postMarker -or ([string]$postMarker.version -ne $newVersion)) { Fail 1 ("升级后标记版本不是 " + $newVersion + "，请检查 " + $markerPath) }
    if (-not $postVersion -or ([string]$postVersion.version -ne $newVersion)) { Fail 1 ("升级后 version.json 版本不是 " + $newVersion) }

    $port = 8765
    $installedCfg = Read-JsonFile $configPath
    if ($installedCfg -and $installedCfg.server -and $installedCfg.server.port) { try { $port = [int]$installedCfg.server.port } catch { } }
    Write-Host ''
    Write-Host '============================================================' -ForegroundColor Green
    Write-Host (' ' + $script:DisplayName + ' 升级完成: ' + $oldVersion + ' -> ' + $newVersion) -ForegroundColor Green
    Write-Host '============================================================' -ForegroundColor Green
    Write-Host ("  安装目录: " + $InstallDir)
    Write-Host ("  旧版备份: " + $backup.rel)
    if ($ForceConfig) { Write-Host '  配置:     已用新版发布包覆盖（旧配置在升级备份与 config-*.json 中）' }
    else { Write-Host '  配置:     已保留原有 config（旧配置同时保存在升级备份中）' }
    Write-Host '  用户数据: logs/、runtime_data/、work/、backups/ 均保留'
    Write-Host ("  Web UI:   http://127.0.0.1:" + $port + "/ui")
    Write-Host ("  启动:     双击 """ + (Join-Path $InstallDir 'start_ela.cmd') + """，或运行  & """ + (Join-Path $InstallDir 'start.ps1') + """")
    Write-Host ("  健康检查: & """ + (Join-Path $InstallDir 'health.ps1') + """")
    Write-Host ("  卸载:     & """ + (Join-Path $InstallDir 'uninstall.ps1') + """")
    Write-Host ''
    Write-Host ("升级完成（exit 0）。")
}

try {
    $scriptDir = $PSScriptRoot
    $scriptIsInstalled = Test-Path -LiteralPath (Join-Path $scriptDir '.ela-install.json') -PathType Leaf
    if (-not $InstallDir) {
        if ($scriptIsInstalled) { $InstallDir = $scriptDir }
        else { $InstallDir = Join-Path $env:LOCALAPPDATA 'Programs\EasyLLMAccelerator' }
    }
    if (-not $SourceDir) {
        if (-not $scriptIsInstalled -and (Test-Path -LiteralPath (Join-Path $scriptDir 'ela\__main__.py') -PathType Leaf)) { $SourceDir = $scriptDir }
        else { Fail 2 '请指定新版发布包目录: -SourceDir <目录>。' }
    }
    $InstallDir = Resolve-FullPath $InstallDir
    $SourceDir = Resolve-FullPath $SourceDir
    $script:SourceRoot = $SourceDir
    Invoke-Upgrade -InstallDir $InstallDir -SourceDir $SourceDir
    exit 0
} catch {
    Write-Host ''
    Write-Host ("[ERROR] 未预期的升级错误: " + $_.Exception.Message) -ForegroundColor Red
    if ($_.ScriptStackTrace) { Write-Host $_.ScriptStackTrace -ForegroundColor DarkGray }
    exit 1
}
