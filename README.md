# Easy LLM Accelerator

### Windows Local AI Inference Runtime & Optimization Platform

**Run local models on Windows without hand-tuning llama.cpp flags, guessing VRAM limits, or losing track of model processes.**

**Author: Lei Meng** · **Email: [evangel2022@163.com](mailto:evangel2022@163.com)**  
Version 1.0.0 · Windows 11 · NVIDIA CUDA · [简体中文 README](README_zh-CN.md)

**Release 1.0.0** · **Windows 11** · **Python Runtime + llama.cpp CUDA** · **Local-first, no telemetry** · [Download](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/download/v1.0.0/Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip)

![Easy LLM Accelerator Web console](docs/assets/console_overview.png)

*Real Easy LLM Accelerator 1.0.0 console with Qwen2.5 7B loaded on an RTX 5050 8 GB — GPU/RAM cards, model/strategy controls, request history and diagnostics.*

> **Download:** [Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/download/v1.0.0/Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip) · **Release notes:** [v1.0.0](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/tag/v1.0.0)  
> The public package ships **no API keys**, no models and no CUDA binaries. See [What is (and is not) bundled](#what-is-and-is-not-bundled).

---

## Why Easy LLM Accelerator?

Running a model locally on Windows is easy until something goes wrong: the model eats VRAM, the sidecar stays alive after the app closes, a request silently queues, or you cannot tell whether the GPU is actually being used. Easy LLM Accelerator wraps an existing llama.cpp CUDA backend in a **real local runtime** that manages those problems.

| Pain point | What Easy LLM Accelerator does |
|---|---|
| Local model setup is fiddly: flags, ports, sidecars, environment | One entry point: `install.ps1` / `start.ps1` / `stop.ps1`, Web console, CLI and OpenAI-compatible API |
| Model lifecycle is hard to control | Runtime loads, switches, unloads, idle-unloads and recovers the backend; shows the loaded model and actual offload layers |
| 8 GB GPUs hit resource conflicts | Live GPU/RAM observation, free-VRAM admission, explainable strategies (`auto` → `full_gpu`/`low_vram`; explicit `long_context`, `long_context_q8`, `hybrid`, `cpu_only`) |
| VRAM stays occupied after use | Idle unload; explicit unload; stop releases Runtime and sidecar; Windows Job Object kills the sidecar if Runtime is force-killed |
| Local services are hard to recover after crashes | Sidecar monitoring → degraded state → reload on next request; idempotent start/stop; stale PID and port checks |
| API calls are opaque | Client `X-Request-Id`, request list/query/cancel, queue/active state, latency/token/cache metrics, structured errors |
| Integrating local models is repetitive | OpenAI-compatible chat/completions, SSE streaming with usage, tool calls, ready-to-run client examples |
| Local failures are hard to diagnose | One-click redacted diagnostics zip, rotating logs, `/health`, `/v1/system`, `/metrics`, `ela doctor` |

**Honest scope:** Easy LLM Accelerator does not claim to solve every deployment problem. It is a single-user, single-stream local runtime. It does not implement its own CUDA kernels and does not promise a universal “20% faster” result.

---

## What makes it different?

- **An independent Python Runtime, not an Ollama frontend.** It talks HTTP to its own `llama-server.exe` sidecar, launched from a local llama.cpp build (for example the Ollama-bundled binary). It never calls the Ollama daemon or uses Ollama's API/UI.
- **Not a thin API forwarding proxy.** The Runtime owns model lifecycle, admission, scheduling, queueing, cancellation, crash recovery, diagnostics and Windows process cleanup.
- **Configuration over flags.** Strategy profiles select GPU layers, context, KV cache type and fit-on behavior; actual offloaded layers and buffers are read back from backend logs and exposed in `/v1/system`.
- **A product surface around the engine.** Console, installer/uninstaller, config backups, model management, log rotation, request IDs and support bundles are included.
- **Prefix cache is llama.cpp’s native capability**, enabled and observed by the Runtime. Shared prefixes improve TTFT substantially; unique prompts do not. No custom kernel or universal speedup is claimed.

![Runtime architecture](docs/assets/architecture.svg)

*Architecture: clients → FastAPI control plane → Runtime/scheduler/admission → llama.cpp CUDA sidecar → user-owned GGUF model.*

---

## Core features

| Area | Capability |
|---|---|
| OpenAI-compatible API | `/v1/models`, `/v1/chat/completions`, `/v1/completions`, SSE streaming + usage, tool calls, `X-Request-Id`, `/v1/requests`, cancel, `/admin/load`, `/admin/unload`, `/admin/diagnostics`, `/v1/system`, `/metrics`, Swagger `/docs` |
| Resource management | NVML GPU used/free/util/temp/power, Win32 RAM/CPU; admission before load; actual offload and buffers; idle unload; backend crash detection/reload |
| Models | GGUF metadata probe, add/remove without touching model files, template selection, `ela models test --tools`; verified with Qwen2.5 7B Q4_K_M and Llama 3.1 8B Q4_K_M |
| Console | Self-contained `/ui` with no external assets: GPU/RAM, model/strategy cards, load/unload, chat streaming/cancel, recent requests, diagnostics, optional session API key |
| Windows packaging | No-admin install, upgrade with backup, data-preserving uninstall, `start_ela.cmd`/`stop_ela.cmd`, `ela doctor`, log rotation, redacted diagnostics |
| Reliability | Serial scheduler + bounded queue, cancellation, duplicate-start idempotence, port-conflict fast fail, Job Object sidecar cleanup, graceful stop, stale-PID guards |
| Privacy | Local-first, no telemetry; request records store metadata not prompts; diagnostics redact API key and exclude prompt text; loopback-only binding |

---

## Real screenshots

### Console overview and model management

![Console overview](docs/assets/console_overview.png)

GPU/RAM cards, loaded model, strategy/context, queue state, model management and recent requests — from a real 1.0.0 run with Qwen2.5 7B.

### Real chat in the Web console

![Real chat](docs/assets/real_chat.png)

A real Qwen2.5 reply through the installed Runtime (`low_vram`, 29/29 layers offloaded to GPU, 2048 context, request completed).

### GPU and resource evidence

![GPU memory and offload](docs/assets/gpu_memory_summary.svg)

*Left: GPU memory before/after loading Qwen2.5 (`nvidia-smi`, device-level, includes desktop apps). Right: real backend evidence — `llama_cpp`, `llama-server.exe`, 29/29 layers offloaded, CUDA log markers.*

### Measured performance

![Shared-prefix cache performance](docs/assets/performance_prefix_cache.svg)

*1.0.0 A/B (RTX 5050 8 GB, Qwen2.5 7B Q4_K_M, 1,027-token shared prefix): prompt processing **548.0 → 30.6 ms (−94.4%)**, TTFT **0.801 → 0.268 s (−66.5%)**, wall **3.484 → 2.983 s (−14.4%)**. Decode unchanged (~47 tok/s). This is llama.cpp prompt caching, not a universal speedup.*

---

## Hardware and verified environment

**Verified configuration (the only fully verified environment):**

| Component | Verified value |
|---|---|
| OS | Windows 11 x64 |
| GPU | NVIDIA GeForce RTX 5050, 8 GB (8151 MiB), driver 621.14, CUDA UMD 13.5 |
| CPU / RAM | Intel Core i5-14600KF / 32 GiB |
| Python | 3.14.4 (64-bit) |
| Backend | Existing `llama-server.exe` from an Ollama-bundled llama.cpp CUDA v13 build (`b1-22089e2be`); **not bundled** |
| Verified models | Qwen2.5 7B Instruct Q4_K_M; Llama 3.1 8B Instruct Q4_K_M — local GGUF files, **not bundled** |

**Requirements:** Windows 11 x64, an NVIDIA CUDA-capable GPU (8 GB class or larger recommended; only RTX 5050 8GB verified), Python 3.12+ (3.14.4 verified) with `fastapi`, `uvicorn`, `httpx`, `pydantic`, an existing `llama-server.exe` + CUDA DLLs, and a local GGUF model. AMD/Intel GPUs, Linux/macOS, >8 GB cards, multi-GPU, models other than the two above, and context >8192 are **not verified**.

**Not bundled:** model weights, `llama-server.exe`, CUDA runtime/toolkit, API keys, or external provider credentials. Only the Runtime, scripts, public docs and assets are in the package.

---

## Quick start

### 1. Download and verify

1. Download [`Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip`](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/download/v1.0.0/Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip) and the release `SHA256SUMS.txt` from the [v1.0.0 Release](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/tag/v1.0.0).
2. Verify in PowerShell: `Get-FileHash .\Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip -Algorithm SHA256` and compare it with the release SHA256 / `SHA256SUMS.txt`.
3. Extract, for example to `C:\EasyLLMAccelerator`. The extracted folder contains `ela\`, `config\`, `docs\`, README files, scripts and a `SHA256SUMS.txt`.

### 2. Prepare Python, backend and model

Install Python 3.12+ and the dependencies (use the same Python you will pass to the installer):

```powershell
<PYTHON> -m pip install -r requirements.txt
```

`<PYTHON>` is your Python executable (verified with Python 3.14.4). The installer does **not** run pip or download anything.

**Backend:** Easy LLM Accelerator looks for `llama-server.exe` via `ELA_LLAMA_SERVER`, `PATH`, the Ollama-bundled location, or `backend.llama_server` in `config\runtime.json`. If auto-detection does not find it, set `ELA_LLAMA_SERVER` to the full path of your existing `llama-server.exe`.

**Model:** use a trusted local GGUF. The public config ships placeholder paths:

```json
"path": "models/qwen2.5-7b-instruct-q4_k_m.gguf"
```

Either place your GGUF at that path, edit the path in `config\runtime.json`, or register it with the CLI (does not copy or delete the model):

```powershell
<PYTHON> -m ela models probe --file C:\Models\qwen2.5-7b-instruct-q4_k_m.gguf
<PYTHON> -m ela models add --file C:\Models\qwen2.5-7b-instruct-q4_k_m.gguf --id qwen2.5-7b-instruct-q4_k_m
```

> If the model id already exists, remove the placeholder entry first (`<PYTHON> -m ela models remove --id qwen2.5-7b-instruct-q4_k_m`) or edit `config\runtime.json` directly. Restart the Runtime after config/model changes. Offline checks: `ela config validate` and `ela doctor`.

### 3. Install (optional) or run directly

**Install without administrator rights** (default target `%LOCALAPPDATA%\Programs\EasyLLMAccelerator`):

```powershell
cd C:\EasyLLMAccelerator\easy-llm-accelerator-1.0.0
$python = "C:\Path\To\python.exe"
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -SourceDir . -PythonPath $python
```

Or skip installation and run from the extracted folder. The installer never touches the registry, Windows services, environment variables or drivers, never downloads models/dependencies, and excludes any `evidence*`/`work`/`release` folders (none are present in the public package).

### 4. Start, open the console, stop

From the installed directory (or extracted payload directory):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -OpenUi
# Console: http://127.0.0.1:8765/ui
# Health:  http://127.0.0.1:8765/health
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop.ps1
```

`start_ela.cmd` and `stop_ela.cmd` are double-click wrappers. Default port is `8765`; use `-Port 8766` if occupied (and use the same port in API calls). A second start on the same port is idempotent; a port conflict fails clearly. `start.ps1` prints the Runtime PID and UI URL. `stop.ps1` asks the Runtime to shut down; the sidecar exits and the port is released.

### 5. First chat in the Web console

1. Open `http://127.0.0.1:8765/ui`.
2. Choose **Qwen2.5 7B Instruct Q4_K_M** and strategy **`auto`** (or `low_vram` on an 8 GB card with other GPU apps running); click **Load model**.
3. Wait for the model card to show **Ready** and for `/health` to report `state=ready`, `backend=llama_cpp`. A cold load takes roughly **4–6 seconds** on the verified machine; background GPU load changes this.
4. Type a prompt and send with streaming enabled. First token may include model load; subsequent replies are faster.
5. Check **Recent requests** for request ID/status; **Diagnostics & settings** downloads a redacted support zip.

**Actual first-run latency:** in the 1.0.0 real-world test, the first Qwen request (including cold load) took 6.46 s for local knowledge Q&A and 6.02 s for code generation; a warm follow-up took 0.90–1.13 s. Long-context first TTFT was ~5.2 s; controlled cache-off 818/1,757/3,144-token summaries had TTFT 0.488/0.878/1.509 s and decode 57.4/55.8/54.4 tok/s (RTX 5050 8GB, background load present).

---

## API usage

Base URL: `http://127.0.0.1:8765` (loopback). Auth is optional and disabled by default (`server.api_key: null`). If configured, send `Authorization: Bearer <key>`.

### Non-streaming chat (PowerShell)

```powershell
$body = @{
  model = "qwen2.5-7b-instruct-q4_k_m"
  messages = @(@{ role = "user"; content = "Reply with the single word: ready" })
  max_tokens = 16
  temperature = 0
} | ConvertTo-Json -Depth 5
Invoke-RestMethod -Uri http://127.0.0.1:8765/v1/chat/completions -Method Post `
  -ContentType 'application/json' -Headers @{ 'X-Request-Id' = 'demo-chat-0001'; 'X-ELA-Strategy' = 'auto' } -Body $body
```

### Streaming chat (Python + httpx)

```python
import json, httpx
with httpx.Client(timeout=300) as c:
    with c.stream("POST", "http://127.0.0.1:8765/v1/chat/completions",
                  headers={"X-Request-Id": "demo-stream-0001"},
                  json={"model": "qwen2.5-7b-instruct-q4_k_m",
                        "messages": [{"role": "user", "content": "Count 1 to 5, one number per line."}],
                        "max_tokens": 40, "temperature": 0, "stream": True,
                        "stream_options": {"include_usage": True}}) as r:
        for line in r.iter_lines():
            if line.startswith("data:") and line.strip() != "data: [DONE]":
                ev = json.loads(line[5:])
                for ch in ev.get("choices", []):
                    print((ch.get("delta") or {}).get("content") or "", end="", flush=True)
```

Optional headers/fields:

- `X-Request-Id` — client-supplied ID for lookup/cancel (`^[A-Za-z0-9][A-Za-z0-9._-]{5,63}$`; duplicate → 409).
- `X-ELA-Strategy` — `auto` (default), `full_gpu`, `low_vram`, `long_context`, `long_context_q8`, `hybrid`, `max_perf`, `cpu_only`. `auto` only chooses `full_gpu`/`low_vram`; explicit profiles are not auto-selected.
- `tools` / `tool_choice` — OpenAI-style function tools; single tool call; **send `tools` again on each turn**; `role:"tool"` with `tool_call_id`. Parallel tool calls are rejected in 1.0.0.
- `stream_options: {"include_usage": true}` — includes usage in the final SSE chunk.
- `max_completion_tokens` accepted as alias for `max_tokens`; `developer` role maps to `system`.

Other useful endpoints: `GET /v1/models`, `GET /v1/requests?limit=30`, `GET /v1/requests/{id}`, `POST /v1/requests/{id}/cancel`, `POST /admin/load` (`{"model": "...", "strategy": "auto"}`), `POST /admin/unload`, `GET /v1/system`, `GET /admin/diagnostics?format=zip`, `GET /docs` (Swagger). Full details: [docs/API_GUIDE.md](docs/API_GUIDE.md).

**Cancel:** queued cancel is immediate; active streaming stops at the next backend event (partial text may be kept); active non-stream cancel is best-effort and returns 499 after generation; cancel during model load yields no content. See [docs/FAQ_AND_TROUBLESHOOTING.md](docs/FAQ_AND_TROUBLESHOOTING.md).

### External APIs are optional — no credentials are preconfigured

This package is built for **local inference** and ships **zero external provider credentials**. It does **not** read or require DeepSeek, NewBot or any other provider API keys for local Qwen/Llama inference. The Runtime strips provider API-key-style environment variables (including `DEEPSEEK_API_KEY`, `NEWBOT_API_KEY`, `OPENAI_API_KEY`, etc.) from the `llama-server` child environment, and diagnostics only collect an allow-list of `ELA_*`/local-path variables.

If you later integrate external APIs in **your own client or tooling**, configure those credentials yourself outside this product. No external API is required for installation, startup, model loading, chat, streaming, tools, cancellation or diagnostics. There is no built-in DeepSeek/NewBot proxy or credential UI in 1.0.0.

---

## Models and configuration

- **Verified models:** Qwen2.5 7B Instruct Q4_K_M (29/29 layers on GPU at c=4096; full_gpu/low_vram/long_context) and Llama 3.1 8B Instruct Q4_K_M (33/33 layers in full_gpu/low_vram; tool roundtrip uses the shipped `ela/templates/llama31_tool_fix.jinja` template).
- **Not verified / not bundled:** Qwen3, DeepSeek-R1-Distill-Qwen, other quantizations or architectures, multi-shard GGUF, multimodal/embedding models, >8192 context.
- **Config:** `config\runtime.json`; edit atomically/with backups via `ela config set`, validate with `ela config validate --strict`. Key settings: port, `runtime.default_strategy`, `idle_unload_seconds`, `max_queue`, `backend.llama_server`, `models[]`. Full reference: [docs/CONFIGURATION.md](docs/CONFIGURATION.md).
- **Profiles:** `auto` → `full_gpu` or `low_vram`; `long_context` (c=4096, fit on), `long_context_q8` (KV q8_0, slower but less memory), `hybrid` (partial offload experiment, slow), `max_perf` (experimental), `cpu_only` (slow). `low_vram` uses c=2048; longer prompts correctly return `context_length_exceeded`.
- **Trusted models only:** model files are not integrity-checked by the Runtime, and are never downloaded, copied or deleted by installer/runtime/uninstaller.

---

## Performance and limitations

### What is measured

- **Prefix cache (shared prefix only):** prompt processing −94.4%, TTFT −66.5%, wall −14.4% on a 1,027-token repeated prefix; decode unchanged. Source: 1.0.0 benchmark on RTX 5050 8 GB; raw values in the release documentation and chart above.
- **Long context:** Qwen 2,740-token benchmark prompt completed at c=4096; real-world 3,144-token summary completed with TTFT 1.51 s and 54.4 tok/s decode. `low_vram` correctly rejected 3,144 tokens with 400 `context_length_exceeded`.
- **KV q8:** saves ~105 MiB (Qwen) / ~240 MiB (Llama) KV cache; roughly 2–4% slower — a capacity option, not acceleration.
- **Hybrid:** Llama 16/33 layers at 8.92 tok/s; Qwen rejected under RAM pressure — capacity experiment only.
- **No custom CUDA kernel, no universal speedup, no “20% faster” promise.** Prefix cache is a native llama.cpp feature enabled/observed by the Runtime.

### Known limitations

- **Single user, single active request**, bounded FIFO queue; no continuous batching, no multi-user, no multi-GPU.
- **Verified only on Windows 11 + RTX 5050 8 GB + Qwen2.5 7B / Llama 3.1 8B Q4_K_M.** Other GPUs/models/longer contexts are untested.
- **No TLS, no multi-user login, no rate limiting**; loopback-only; optional single API key. Config backups contain the API key in plain text (same ACL as config). Installer is unsigned PowerShell; no MSI.
- **Models/backend/CUDA are external**: you supply `llama-server.exe`, CUDA DLLs and trusted GGUF files; not bundled.
- **8 GB is tight:** background desktop/game usage can leave <1 GiB free; `long_context` uses fit-on and actual offload must be checked from logs/`/v1/system`.
- **Known 1.0.0 minor issues:** a completed request record may retain `scheduler_state=active` while `status=completed` is correct; PowerShell 5.1 Chinese stdout may garble in non-GBK/captured contexts; no UI model-onboarding wizard or prompt-token counter; GPU card is device-level (includes other apps). Planned for V1.1 — **not patched in this V1.0.0 release**.
- **Diagnostics** exclude prompt text and redact API key, but include local paths and log tails — review before sharing.
- No long-duration soak testing, disk-full/corrupt-model injection, or prompt-injection/security certification.

More: [docs/PERFORMANCE_AND_LIMITATIONS.md](docs/PERFORMANCE_AND_LIMITATIONS.md), [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md), [docs/HARDWARE_COMPATIBILITY.md](docs/HARDWARE_COMPATIBILITY.md).

---

## Troubleshooting

| Symptom | What to do |
|---|---|
| `model_not_found` / model unavailable | Run `ela doctor`, `ela models list`; ensure the GGUF path exists and is registered; restart Runtime after config changes |
| Model load failed / 503 `insufficient_vram` | Close GPU apps; use `low_vram`; check `/health` `gpu_free_mib`; verify `llama-server`/CUDA DLLs; inspect `logs\backend\*` |
| `llama-server` not found | Set `ELA_LLAMA_SERVER` to your existing `llama-server.exe`; verify it runs with `--version`; ensure CUDA DLLs are beside it |
| Port in use | Use `start.ps1 -Port 8766` (and API base `:8766`); duplicate start on same port should report already running |
| 400 `context_length_exceeded` | Prompt + `max_tokens` exceeds n_ctx (2048 low_vram / 4096 full_gpu/long_context); shorten or select `long_context` |
| First reply seems stuck | Model cold load can take 4–6 s; check `state=ready`, loaded model, backend process; wait for first token |
| Garbled Chinese in PowerShell 5.1 | Use Windows Terminal/PowerShell 7 or read logs/files; known 1.0.0 encoding limitation (planned fix) |
| Request cancel behaves unexpectedly | Streaming cancels at next backend event; non-stream is best-effort; queued cancels immediately; cancel during load produces no content |
| Service left running | `stop.ps1`; check `tasklist | findstr llama-server` and `Get-NetTCPConnection -LocalPort 8765`; stale/non-product PIDs are not killed |
| Installer refuses | It needs `README.md`, `docs\`, `ela\`, `config\`, scripts; verify you extracted the full ZIP; do not run uninstall against the source folder |

Full FAQ: [docs/FAQ_AND_TROUBLESHOOTING.md](docs/FAQ_AND_TROUBLESHOOTING.md). Installation details: [docs/INSTALLATION.md](docs/INSTALLATION.md). Model onboarding: [docs/MODEL_ONBOARDING.md](docs/MODEL_ONBOARDING.md).

---

## What is (and is not) bundled

| Included | Not included |
|---|---|
| Python Runtime (`ela/`), default placeholder config, install/start/stop/health/upgrade/uninstall scripts, `.cmd` wrappers | `llama-server.exe`, CUDA toolkit/runtime, NVIDIA driver |
| Console assets, public user docs, README files, license and notices | GGUF/Qwen/Llama model weights; model cache |
| Release `SHA256SUMS.txt` and sanitized package manifest | API keys, environment dumps, diagnostics, evidence, internal QA/design/task documents |

The public package is built from a clean whitelist; the original internal archive is not part of this repository or Release.

---

## Security and privacy

- Local-first: prompts, outputs and model data stay on this machine; no telemetry/analytics/phone-home.
- Loopback-only binding; optional single API key; prompt/response text is not stored in request records; diagnostics exclude prompts and redact API keys.
- No provider credentials are preconfigured or required; sidecar environment strips provider API-key-style variables; diagnostics collect only `ELA_*`/local-path variables.
- Do not expose the Runtime to the internet; no TLS/multi-user/rate limiting; config backups and backend logs may contain sensitive local paths/log tails.
- Review [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md) before deployment.

---

## Uninstall and data protection

From the installed directory:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1
```

- Uninstall requires the install marker; it removes program files/scripts/marker and **keeps** `config\`, `logs\`, `runtime_data\`, `work\`, `backups\` by default.
- `-PurgeData` explicitly removes config/data; **model files are never deleted**, and symlinks/junctions are not followed.
- The installer/upgrader creates config backups; upgrade preserves config and verifies hashes.
- Stop the Runtime before uninstalling; uninstall refuses to run against the source/extracted folder without an install marker.

Details: [docs/INSTALLATION.md](docs/INSTALLATION.md).

---

## Documentation

| Document | Contents |
|---|---|
| [docs/INSTALLATION.md](docs/INSTALLATION.md) | Install, upgrade, uninstall, port/Python checks, data protection |
| [docs/MODEL_ONBOARDING.md](docs/MODEL_ONBOARDING.md) | GGUF probe/add/remove, templates, tool requirements, verified models |
| [docs/API_GUIDE.md](docs/API_GUIDE.md) | Endpoints, request fields, streaming, tools, cancel, errors |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Config keys, profile/strategy table, admission, logging |
| [docs/FAQ_AND_TROUBLESHOOTING.md](docs/FAQ_AND_TROUBLESHOOTING.md) | Common errors, recovery, diagnostics, cancel semantics |
| [docs/HARDWARE_COMPATIBILITY.md](docs/HARDWARE_COMPATIBILITY.md) | Verified hardware/models and untested combinations |
| [docs/PERFORMANCE_AND_LIMITATIONS.md](docs/PERFORMANCE_AND_LIMITATIONS.md) | Measured results, conditions, limitations |
| [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md) | Threat model, boundaries, privacy |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Runtime architecture and component map |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Public roadmap and non-goals |
| [CHANGELOG.md](CHANGELOG.md) | Version history |
| [LICENSE](LICENSE) / [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | License and third-party notices |

The source in this repository is the V1.0.0 public baseline. V1.1 improvements (scheduler state lifecycle, PowerShell encoding, actionable errors, etc.) are being developed separately and are not part of this release.

---

## Author & contact

**Author: Lei Meng**  
**Email: [evangel2022@163.com](mailto:evangel2022@163.com)**

Built for Windows local AI users who want control, visibility and honest performance. Bug reports, integration feedback and model-compatibility results are welcome via email — please do not include API keys, prompts or private data in reports. For security issues, contact the author privately first.

If Easy LLM Accelerator saves you time, a GitHub star or a short note about your hardware/model results helps guide the roadmap.

---

## License

MIT License — see [LICENSE](LICENSE). Third-party components and models remain under their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). This project is independent and is not affiliated with or endorsed by Ollama, llama.cpp, Qwen, Meta or NVIDIA.

*Easy LLM Accelerator 1.0.0 — local inference, managed honestly.*
