# Architecture

Easy LLM Accelerator 1.0.0 is a local-first Windows control plane around an existing `llama.cpp` CUDA sidecar. It does not replace or reimplement inference kernels.

```
Web console (/ui) · OpenAI-compatible clients · CLI · Swagger (/docs)
                              │  HTTP 127.0.0.1:8765 (loopback)
                              ▼
FastAPI app (ela/api.py): auth/validation, /health, /v1/*, /admin/*, diagnostics, SSE
                              ▼
Runtime (ela/runtime.py): serial scheduler + queue, admission, model lifecycle,
                          idle unload, request records, cancellation, diagnostics
          ┌───────────────────┴────────────────────┐
          ▼                                        ▼
Resource monitor + strategy                Backend adapter
(NVML/Win32, GGUF metadata,                (ela/backend/llama_cpp.py)
 optimizer profiles)                       spawns/supervises llama-server.exe
                                           Job Object (ela/winjob.py)
                                                    ▼
                                    llama.cpp CUDA sidecar (loopback, internal port)
                                                    ▼
                                    User-owned GGUF model (not bundled)
```

## Major components

| Component | Responsibility |
|---|---|
| `ela/api.py` | FastAPI routes: health/models, chat/completions, requests, cancel, admin load/unload/shutdown, diagnostics, `/ui`, `/v1/system`, `/metrics`, auth, parameter allow-list, SSE adapters |
| `ela/runtime.py` | Request lifecycle: admission → queue → generation → record/JSONL; streaming; load/switch; idle unload; cancellation; diagnostics/redaction; model observations |
| `ela/scheduler.py` | Serial FIFO scheduler with `max_queue`, queue timeouts, active/queued cancellation, queue/active stats |
| `ela/optimizer.py` | Strategy/profile selection and parameters (`full_gpu`, `low_vram`, `long_context`, `long_context_q8`, `hybrid`, `max_perf`, `cpu_only`) |
| `ela/models.py`, `ela/resources.py`, `ela/gguf_inspect.py` | GGUF metadata, model registry/estimates, NVML/Win32 monitoring |
| `ela/backend/llama_cpp.py`, `ela/winjob.py` | Spawn/supervise `llama-server.exe`, CUDA environment, log parsing (actual offload/context), cancel/health, Windows Job Object cleanup; strips provider API credentials from child env |
| `ela/config.py`, `ela/config_tools.py` | Typed validation, atomic config edits/backups/redaction, model probe/add/remove |
| `ela/cli.py` | `serve`, `chat`, `status`, `doctor`, `load`, `models`, `config`, `requests`, `cancel`, `diagnostics`, `stop` |
| `ela/static/index.html` | Self-contained console (vanilla JS, textContent rendering, no external assets, sessionStorage API key) |
| `install.ps1`, `upgrade.ps1`, `uninstall.ps1`, `start.ps1`, `stop.ps1`, `health.ps1` | Windows packaging/lifecycle; UTF-8 BOM for PS 5.1 Chinese parsing |

## Trust boundaries and limits

- Loopback only; optional single API key; no TLS, multi-user auth, rate limiting, audit log or tenant isolation.
- Single active slot + bounded FIFO queue; no continuous batching or multi-slot concurrency in 1.0.0.
- NVIDIA CUDA only; no ROCm/Vulkan/Linux/macOS path verified. Multi-GPU is not implemented/verified.
- No custom CUDA kernels, no profiler integration, no speculative decoding. Prefix cache/KV cache/kernels are llama.cpp capabilities.
- Models, `llama-server.exe` and CUDA are external user-supplied components and are not integrity-checked.
- Diagnostics exclude prompt/response text and redact API keys, but include local paths and log tails; review before sharing.

## Data and processes

- `config/runtime.json` (atomic `ela config set`, backups under `config/backups/`, last 10); `runtime_data/` state/PID/observations; `logs/ela.log`, `requests.jsonl`, `runtime_events.jsonl`, `logs/backend/`.
- Request records store metadata only (`log_prompts: false`); prompt/response text is not persisted by default.
- Runtime owns the sidecar process; `stop.ps1` shuts down via API; Job Object with kill-on-close removes the sidecar if Runtime is force-terminated.
- Model files are never downloaded, copied or deleted by Runtime/installer/uninstaller (`-PurgeData` does not remove models; uninstall refuses missing marker and does not follow symlinks/junctions).

See [API_GUIDE.md](API_GUIDE.md), [CONFIGURATION.md](CONFIGURATION.md), [SECURITY_AND_PRIVACY.md](SECURITY_AND_PRIVACY.md).

