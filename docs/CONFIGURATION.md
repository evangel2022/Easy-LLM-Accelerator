# Configuration (1.0.0)

Config file: `config/runtime.json` (relative to project/install root). Changes are **not hot-reloaded**; restart Runtime after editing. Use CLI for safe persistence:

```powershell
<PYTHON> -m ela config show            # redacts api_key
<PYTHON> -m ela config validate [--strict] [--json]
<PYTHON> -m ela config set server.port 8766
<PYTHON> -m ela config set runtime.idle_unload_seconds 300
<PYTHON> -m ela config set runtime.default_strategy auto
<PYTHON> -m ela config set server.api_key generate   # prints once
<PYTHON> -m ela config set server.api_key null
```

- `set` validates type/range/strategy, writes atomically, backs up to `config/backups/runtime.<ts>.json` (last 10), never writes invalid values. Missing model files are warnings (`--strict` fails); other structural errors fail `load_config`.
- `server.api_key` is redacted in `config show`, diagnostics, `/v1/system`, logs; backups/config file contain it in plain text (same ACL).

## Key sections

| Key | Default | Notes |
|---|---|---|
| `server.host` | `127.0.0.1` | Loopback only (config and CLI `--host` enforce 127.0.0.1/localhost/::1) |
| `server.port` | 8765 | 1–65535; `--port` override; duplicate start/port conflict preflight |
| `server.api_key` | null | Optional Bearer for `/v1/*`, `/admin/*`; ≥8 chars or null |
| `server.log_max_bytes` / `log_backup_count` | 5 MiB / 3 | Rotates `ela.log` + requests/events JSONL |
| `runtime.default_model` | Qwen id | Must be configured; null → first configured |
| `runtime.default_strategy` | `auto` | One of supported strategies |
| `runtime.idle_unload_seconds` | 300 | 0 disables idle unload; no active/queued request required |
| `runtime.max_queue` / `queue_timeout_seconds` | 8 / 120 | Queue limits; queue full 429, timeout 504 |
| `runtime.allow_partial_offload` | true | low_vram/long_context/q8/hybrid require; explicit cpu fallback gated by allow_cpu_fallback + enable_cpu_only |
| `runtime.safety_margin_mib` / `host_overhead_estimate_mib` / `compute_estimate_mib` | 384 / 256 / 160 | Admission estimate (conservative) |
| `backend.llama_server` | `auto` | Auto: `ELA_LLAMA_SERVER`, PATH, Ollama bundled, vendor dirs |
| `backend.cuda_dir` | `auto` | Usually `<llama-server parent>/cuda_v13` |
| `models[]` | Qwen/Llama | `id`, `path` (absolute or root-relative), `display_name`, `architecture`, `context_length` (metadata), `default_max_tokens`, `compute_estimate_mib`, optional `chat_template_file` |

## Profiles / strategies (actual 1.0.0 defaults)

| Strategy/profile | n_ctx | GPU/offload | KV | Use |
|---|---:|---|---|---|
| `full_gpu` | 4096 | fit off, all layers; requires safety-margin free | f16 | Preferred if VRAM free enough |
| `low_vram` | 2048 | fit on; actual layers from log; requires free ≥1536 MiB | f16 | Default headroom option on 8GB |
| `long_context` | 4096 | fit on; explicit | f16 | Long inputs on 8GB |
| `long_context_q8` | 4096 | fit on; explicit; requires flash_attn on | q8_0 | Save KV (slower ~2–4%) |
| `max_perf` | 2048 | fit on; batch 2048/ub 1024; explicit experiment | f16 | Not default; 1.0.0 A/B not stable gain |
| `hybrid` | 2048 | ngl=16, fit off; explicit; RAM admission | f16 | Capacity experiment; slow; not default |
| `cpu_only` | 2048 | ngl 0; explicit or configured fallback | f16 | No GPU; slow |

`auto`: full_gpu if estimated free sufficient; else low_vram if free ≥ `min_free_for_partial_mib`; else cpu_only only if `allow_cpu_fallback=true` and `enable_cpu_only=true`; else 503. `fit on` may reduce layers; actual offload is always read from logs and exposed.

## Files & logs

- `runtime_data/`: `runtime.pid`, `runtime_state.json`, `model_observations.json`; diagnostics default output.
- `logs/`: `ela.log`, `requests.jsonl`, `runtime_events.jsonl`, `backend/` logs + launch JSON.
- `config/backups/`: config history (plain text; protect ACL).
- `work/`, `evidence*/`, `release/`: development/audit assets; installer excludes them.

Security defaults: loopback only; no default API key (local single-user assumption); never expose to network. See [SECURITY_AND_PRIVACY.md](SECURITY_AND_PRIVACY.md).

