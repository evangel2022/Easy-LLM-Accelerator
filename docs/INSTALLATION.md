# Windows Install, Upgrade & Uninstall (1.0.0)

## 1. What the installer does (and does not do)

`install.ps1` is a **portable, no-admin** installer:

- Copies program files (`ela/`, `config/`, `docs/`, scripts/reports, etc.) from a release payload to an install directory (default `%LOCALAPPDATA%\Programs\EasyLLMAccelerator`).
- Excludes `release/`, `work/`, `logs/`, `runtime_data/`, `backups/`, `.git/`, `__pycache__/`, `*.zip` and other non-runtime folders.
- Checks Python ≥3.12 and imports `fastapi`, `uvicorn`, `httpx`, `pydantic`; **does not run pip or download anything**. Missing deps → exit 5 with `pip install -r requirements.txt` guidance.
- Writes `.ela-install.json` (install_id, install_dir, version, Python, doctor/verification) and `version.json`; verifies copied file hashes.
- Preserves existing config; backs up to `backups/config-<timestamp>.json`; `-ForceConfig` overwrites.
- **No** registry, Windows service, scheduled task, environment variable, driver, or all-user shortcut changes. `-CreateShortcuts` (off by default) creates only per-user Desktop/Start Menu shortcuts.
- Never copies, deletes, or modifies model files or `llama-server.exe`/CUDA binaries.

Parameters: `-InstallDir`, `-SourceDir`, `-PythonPath`, `-Force`, `-ForceConfig`, `-CreateShortcuts`, `-SkipDoctor`, `-NoVerify`.

## 2. Install

```powershell
cd C:\EasyLLMAccelerator
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 `
  -SourceDir <extracted>\easy-llm-accelerator-1.0.0 `
  -InstallDir "$env:LOCALAPPDATA\Programs\EasyLLMAccelerator" `
  -PythonPath <PYTHON>
```

Exit codes: 0 ok; 1 unexpected; 2 unsafe target/usage; 3 invalid payload; 4 Python missing/<3.12; 5 deps missing (files installed, run pip manually); 6 verification failed. Tests used paths with spaces; non-ASCII/long paths are not verified.

Then:

```powershell
cd "$env:LOCALAPPDATA\Programs\EasyLLMAccelerator"
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -OpenUi
# UI http://127.0.0.1:8765/ui ; stop: .\stop.ps1
```

`start_ela.cmd` / `stop_ela.cmd` are double-click wrappers; `ELA_NO_BROWSER=1` suppresses browser opening.

## 3. Upgrade

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\upgrade.ps1 `
  -SourceDir <new-release-folder> -PythonPath <PYTHON>
```

- Requires a valid `.ela-install.json`; stops the running service via API/recorded PID first (does not kill unrelated processes).
- Backs up old program/config/version/marker to `backups/upgrade-<oldver>-<timestamp>/` with SHA256 manifest; preserves `config/`, `logs/`, `runtime_data/`, `work/`, `backups/`.
- Calls `install.ps1 -Force`; verifies config hash unchanged; records `previous_version`/`upgrade_backup`.
- Downgrade refused unless `-Force`. No automatic rollback: restore from backup manually if needed.
- Not tested: non-ASCII/long install paths; `-CreateShortcuts`; actual upgrade from an older installed version other than the 0.3.0/1.0.0 fixtures.

## 4. Uninstall

```powershell
cd "$env:LOCALAPPDATA\Programs\EasyLLMAccelerator"
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1
```

- **Refuses (exit 2) if `.ela-install.json` is missing/invalid or its install_dir does not match** — even with `-Force`.
- Stops the service via API/verified PID; removes program files/dirs, root scripts, marker, version. **Keeps** `config/`, `logs/`, `runtime_data/`, `work/`, `backups/` by default.
- `-PurgeData` removes data/config; **never deletes model files** (even if located under the install dir), model-like files, junctions/symlinks, or out-of-install paths.
- `-KeepData:$false` is refused to force explicit `-PurgeData`.
- Safety: do not run uninstall against the source repo root; use the installed directory (marker required).

## 5. Verified in this release

- Installer smoke (PS 5.1): 126/126; working-tree 1.0.0: 125/125; pwsh 7: 126/126; **real 1.0.0 release**: 125/125; real extract→install→start→health/UI→real Qwen chat→doctor→stop→uninstall: **16/16**; final ZIP install-chain verification T01–T13 **PASS**.
- 1.0.0 installer verification: install exit 0; marker valid; uninstall keeps user data; model size/mtime unchanged; original release archive unchanged.

## 6. Notes & limitations

- Chinese output from Windows PowerShell 5.1 may look garbled when captured by UTF-8 pipes/non-GBK consoles (observed in 1.0.0 testing). The underlying operations and file-system results are correct; a V1.1 plan proposes explicit UTF-8 console encoding.
- PowerShell execution policy may require `-ExecutionPolicy Bypass` (as documented); scripts are unsigned.
- Installer is not an MSI; no system-wide uninstall entry; no automatic rollback; no `-CreateShortcuts` test.
- Verification used an isolated test path; the default user install target was not modified.

