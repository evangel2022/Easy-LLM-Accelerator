# Changelog

## 1.0.0 — Windows Release Candidate / Public Sanitized Build (2026-12-23)

Public release: **Easy LLM Accelerator 1.0.0 — Windows Local AI Inference Runtime & Optimization Platform**.

### Highlights

- Independent Python Runtime managing its own `llama.cpp` CUDA sidecar (not an Ollama frontend, not a forwarding proxy).
- OpenAI-compatible local API: chat/completions, streaming SSE + usage, tools, `X-Request-Id`, request lookup/cancel, admin load/unload, diagnostics, `/v1/system`, metrics.
- Self-contained Web console: GPU/RAM cards, model/strategy controls, streaming chat/cancel, recent requests, diagnostics, optional session API key.
- Resource admission and lifecycle: `auto` → `full_gpu`/`low_vram`; explicit `long_context`, `long_context_q8`, `hybrid`, `max_perf`, `cpu_only`; idle unload; backend crash/degraded/reload; actual offload/buffers read from logs.
- Windows packaging: no-admin install, upgrade with backup, data-preserving uninstall, start/stop wrappers, `ela doctor`, rotating logs, config validation/backups, model probe/add/remove without touching model files.
- Reliability: bounded serial scheduler/queue, duplicate-start idempotence, port-conflict fast fail, Windows Job Object sidecar cleanup, graceful stop, stale-PID guards.

### Public sanitized build

- Built from a clean whitelist of runtime files, scripts, public docs and public assets; the historical internal archive is not included or uploaded.
- **Zero preconfigured external API credentials:** no DeepSeek/NewBot/OpenAI keys are included; no environment dumps, evidence, QA logs, local paths or internal reports are present.
- Sidecar launcher strips provider API-key-style environment variables (`DEEPSEEK_API_KEY`, `NEWBOT_API_KEY`, `OPENAI_API_KEY`, etc.) from the child environment; local inference needs no external provider credentials.
- Default model paths are placeholders (`models/...`) — supply your own trusted GGUF; models and `llama-server.exe`/CUDA are not bundled.

### Verified

- Clean sanitized ZIP hash and file-list verification; content/path/credential scan.
- Isolated install → start → health → Web console → real Qwen2.5 7B GPU chat → streaming/tools/cancel → model switch → diagnostics → stop → uninstall → data protection.
- Real GPU evidence: `llama_cpp` backend, `llama-server.exe`, 29/29 layers offloaded, CUDA log markers, GPU memory change, request `completed`.
- Public README files, images and links checked.

### Known limitations in 1.0.0

- Single-user, single active request; no continuous batching/multi-user/multi-GPU; no TLS or rate limiting; unsigned PowerShell installer; loopback only.
- Verified only on Windows 11 + RTX 5050 8 GB + Qwen2.5 7B / Llama 3.1 8B Q4_K_M; Qwen3/DeepSeek/other models and >8192 context untested.
- No custom CUDA kernels; no universal/20% speedup claim. Prefix cache is llama.cpp's native capability; shared prefixes benefit, unique prompts do not.
- Known minor issues: completed record may retain `scheduler_state=active` (`status=completed` correct); PowerShell 5.1 Chinese stdout may garble when captured/non-GBK; no UI model onboarding wizard or prompt-token counter; device-level GPU card can include other apps. These are planned for V1.1 and are **not** part of this 1.0.0 release.

## 0.3.0 and earlier — Historical internal development

The 0.3.0 Windows MVP and earlier audits are historical internal milestones; their evidence and reports are not part of this public repository. This public repository starts from the sanitized 1.0.0 baseline.

