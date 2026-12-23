# Security & Privacy

**Threat model:** single-user local desktop tool on loopback (`127.0.0.1`). It is **not** a hardened multi-tenant or internet-facing service.

## Defaults & controls

| Topic | 1.0.0 behavior |
|---|---|
| Network exposure | Config and CLI enforce loopback (`127.0.0.1`/localhost/`::1`); default port 8765; no 0.0.0.0 binding; no UPnP |
| Authentication | Optional single `server.api_key`; Bearer on `/v1/*` and `/admin/*`; `/health`, `/ui`, `/docs`, `/` public; default **no key** (local-only assumption) |
| Secrets | `api_key` redacted in config show, diagnostics, `/v1/system`, logs; `ela config set server.api_key generate` prints once; plain text in config + `config/backups` (same ACL) |
| Prompts / outputs | Not written to request records (`requests.jsonl`/`/v1/requests` store metadata only); diagnostics **do not include prompt/response text**; verified in real diagnostics test (`SCENARIO_E_SECRET_MARKER` absent from zip) |
| Diagnostics | Includes local paths, config (redacted), recent request metadata, log tails (key redacted); may contain file paths/user names; review before sharing |
| Browser console | Single local file; no CDN/external fonts; dynamic text via `textContent`; no `innerHTML/eval`; API key in `sessionStorage` only (cleared on tab close) |
| Installer | No admin; no registry/service/scheduled task/env/driver changes; unsigned PowerShell; verifies copied file hashes; excludes non-runtime folders; plain-text config backups |
| Uninstall | Requires valid install marker; default keeps data; `-PurgeData` explicit; never deletes model files; refuses symlink/junction traversal |
| Model files | Never downloaded/copied/deleted by Runtime/installer; GGUF integrity not verified — use trusted files |
| Logs | Rotating; request metadata only; backend logs may contain paths/prompt fragments from llama.cpp at verbose log level — treat `logs/backend/` as potentially sensitive |
| Supply chain | No pip installs at runtime; three top-level Python deps + FastAPI stack; llama-server/CUDA/model are external; versions in `requirements.txt` |

## What we verified

- Real install chain: uninstall keeps config/logs/runtime_data, never deletes model, original ZIP/source unchanged; default user install untouched.
- Diagnostics: 31,539 B zip, 8 entries, no prompt marker, no API key; 401/400 paths and config redaction verified in 1.0.0 testing; `config set` invalid values not persisted; backups are bounded (last 10).
- Runtime protections: loopback enforcement, request-ID validation/409, parameter allow-list, API key middleware, config validation, path/taint checks for uploads aren't applicable (no uploads); no arbitrary file serving.
- Crash recovery: Job Object kills sidecar on Runtime force-kill; stale PID checks; stop verifies PID command line before fallback kill.

## Not provided (do not assume)

- TLS/HTTPS, reverse proxy hardening, CSRF tokens, CORS policy for hostile pages (loopback browser trust; UI uses same-origin; optional API key is the boundary), rate limiting, multiple users/roles/audit, secret vault, key rotation, encrypted config/backups, signed installer/MSI, sandboxing of model files, malware scanning, data retention controls, redaction of backend logs, enterprise SSO.
- Any internet exposure. Do not port-forward or bind publicly. For remote/team use, put behind an authenticated TLS reverse proxy and treat as unsupported.

## Privacy

- Local-first: models, prompts, responses stay on this machine; no telemetry/analytics/phone-home; no cloud calls in the verified flows.
- Third-party components (llama.cpp, Ollama binary, NVIDIA driver) follow their own policies; this project does not control them.
- Before sharing diagnostics/logs, remove local paths/hostnames if sensitive. Backups contain the API key — protect ACL/copies.

## Reporting a security issue

For the 1.0.0 RC, report privately to the project owner; do not include API keys, prompts or model data. This release is not a security certification or penetration test; independent security review is still a release reservation.

