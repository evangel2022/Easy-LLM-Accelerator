# FAQ & Troubleshooting

## Setup

**Start fails: Python/deps missing.** Installer exit 4/5 means Python <3.12 or missing `fastapi uvicorn httpx pydantic`; run `pip install -r requirements.txt` with the same Python. The installer never runs pip.

**Start fails: port in use.** `ela serve` / `start.ps1` fail fast (exit 2) with the bound port; choose `-Port 8766` and make sure your client uses the same port. Duplicate start on the same port is idempotent (prints "already running", exit 0) and must not start a second Runtime.

**Start fails: config invalid.** Run `ela config validate`; restore from `config/backups/` or fix JSON; invalid config fails fast instead of serving half-broken. Missing model file is a warning in normal mode, error with `--strict`.

**Model not listed / 404 model_not_found.** Check `ela models list`, `ela doctor`, path exists/readable; `ela models add`; restart after config changes. Model files are never auto-downloaded.

**llama-server not found / CUDA failed.** Set `ELA_LLAMA_SERVER` (or `backend.llama_server`) to your `llama-server.exe`; confirm CUDA DLLs (e.g. `cuda_v13`) beside it; test `llama-server --version`; check `logs/backend/*.log` for "CUDA"/"offloaded". CPU-only fallback only if explicitly enabled.

**Out of VRAM / 503 insufficient_vram.** Close background GPU users; prefer `low_vram`; check `/health.gpu_free_mib` and `/v1/system`. `auto` will not use `long_context`/`hybrid`/`q8`; select explicitly when needed. **`long_context` relies on `--fit on`**: actual offloaded layers are read from the backend log; look at `load.offload.offloaded_layers`; "success" does not always mean every layer is on GPU.

## Chat & API

**First reply is slow.** It includes model load: real-world cold first requests were ~4–6 s for Qwen2.5 on RTX 5050; first `long_context` load reached TTFT ~5.2 s. Warm requests were 0.5–1.9 s in the usage tests. Check `/health.state`/`loaded_model`.

**Long prompt → 400 context_length_exceeded.** `low_vram` n_ctx=2048, `full_gpu`/`long_context` n_ctx=4096. Shorten, select `long_context`, or raise `--ctx-size` only if you understand VRAM impact (>4096 untested). Prompt+max_tokens must fit.

**`scheduler_state` says `active` after completion.** Known 1.0.0 record-lifecycle limitation; `status=completed` and `finished_at` are correct and the UI uses `status`. Planned for a future release; **not** fixed in 1.0.0.

**Cancel did not stop generation immediately.** Queued cancel is immediate. Active streaming stops at the next backend event; active non-stream is best-effort and the HTTP call may still return 499 after generation. UI cancel during model load may legitimately produce no content. Client disconnect records `cancelled` but the sidecar may finish internally.

**Request ID unknown / duplicate.** Use `X-Request-Id` matching `^[A-Za-z0-9][A-Za-z0-9._-]{5,63}$`; duplicate returns 409, invalid 400. Without a client ID the request is only discoverable once running.

**Tool call fails / Llama ignores tool result.** Send `tools` again on every turn; use single tool call (parallel is rejected); `role:"tool"` with matching `tool_call_id`; Llama requires the shipped template; tools + stream are supported but tool calls arrive in deltas. Non-verified model families may need custom templates.

**Unsupported parameter → 400.** This Runtime intentionally rejects `n>1`, logprobs/top_logprobs, parallel_tool_calls, reasoning_effort/reasoning, audio/modalities, prediction, web_search_options, legacy functions/function_call and multimodal content. See API guide.

**Streaming usage is missing.** Add `stream_options: {"include_usage": true}`.

## Console / diagnostics

**Console shows GPU used high although Runtime idle.** GPU card is device-level, including desktop/games/other apps. Check the free figure and loaded model; not necessarily a leak. Use `ela status`, `/v1/system` for backend PID/buffers.

**Diagnostics safety.** Zip contains README, `diagnostics.json`, `config.redacted.json`, recent request summaries, tails of ela/runtime/request/backend logs; it excludes prompt/response text and redacts API key. It does contain local paths/log tails — review before sharing. Real test: 31.5 KB, 8 entries, secret prompt marker absent.

**PowerShell 5.1 Chinese output garbled.** Observed when capturing/redirecting script output (install/uninstall) in UTF-8 pipelines/non-GBK consoles; use Windows Terminal / PowerShell 7, or read JSON/files. A future release will set explicit UTF-8 console output encoding. Underlying operations are correct.

## Install / uninstall / data

**Uninstall refuses.** It requires a valid `.ela-install.json` matching the target dir; do not run against the source repo. Check `-InstallDir`.

**Will uninstall delete my models/data?** No. Default keeps `config/`, `logs/`, `runtime_data/`, `work/`, `backups/`; `-PurgeData` removes data/config but **never model files**; uninstall never follows junctions/symlinks. Original ZIP and documentation/assets are untouched.

**Config lost after upgrade?** Upgrade preserves config and verifies hash; backups are under `backups/`. If you used `-ForceConfig`, old config is in the upgrade backup.

**Stop left something running?** `stop.ps1` asks the API; if API is unreachable it terminates only a PID recorded by this product and verified by command line (`ela serve`); stale/non-ELA PIDs are not killed. Runtime holds a Job Object so a force-killed Runtime kills its sidecar. Check `tasklist | findstr llama-server` and `Get-NetTCPConnection -LocalPort 8765`.

**Logs/diagnostics location.** `logs/ela.log`, `logs/requests.jsonl`, `logs/runtime_events.jsonl`, `logs/backend/`; `ela diagnostics --output <path>` or console download.

