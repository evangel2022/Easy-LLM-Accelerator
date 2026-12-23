# OpenAI-Compatible API Guide

Base URL (default): `http://127.0.0.1:8765` — loopback only. Auth: optional `Authorization: Bearer <server.api_key>` for `/v1/*` and `/admin/*`; `/health`, `/ui`, `/docs`, root JSON are public.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Runtime/backend/honest GPU free; public |
| GET | `/v1/models`, `/v1/models/{id}` | Model list/detail; `available`, path, metadata |
| POST | `/v1/chat/completions` | Chat, non-stream or SSE stream; tools; usage; `ela` metadata |
| POST | `/v1/completions` | Raw completions, non-stream/stream |
| GET | `/v1/requests?limit=30&status=` | Recent requests newest→oldest `{object:"list",data,count,limit}` |
| GET | `/v1/requests/{id}` | One request record (404 if unknown/removed) |
| POST | `/v1/requests/{id}/cancel` | Cancel queued or active request |
| POST | `/admin/load` | Synchronously load/switch model: `{model?, strategy?, force?}` |
| POST | `/admin/unload[?force=true]` | Unload model; 503 `service_busy` when busy unless force |
| POST | `/admin/shutdown` | Graceful shutdown (200 accepted; exits shortly) |
| GET | `/admin/diagnostics?format=zip\|json` | Redacted support bundle (no prompt, API key redacted) |
| GET | `/v1/system`, `/metrics` | Resources/load/strategy/stats; Prometheus text |
| GET | `/ui`, `/docs`, `/` | Console; Swagger; browser→console / API→JSON |

## Chat request (verified fields)

```json
{
  "model": "qwen2.5-7b-instruct-q4_k_m",
  "messages": [{"role": "user", "content": "Say ready."}],
  "max_tokens": 32,
  "temperature": 0,
  "stream": true,
  "stream_options": {"include_usage": true}
}
```

- `max_completion_tokens` accepted as alias for `max_tokens`; `developer` role maps to `system`.
- Tools: `tools` OpenAI function definitions, `tool_choice`; assistant `tool_calls` + `role:"tool"` result (with `tool_call_id`) on follow-up. **Send `tools` on every turn** (Llama 3.1 fix condition); single tool call only.
- Streaming: `data: {...}\n\n`, deltas in `choices[].delta`, final `[DONE]`; usage on final chunk when `include_usage=true`; `finish_reason` `stop`/`length`/`tool_calls`.
- `X-Request-Id`: optional client ID, regex `^[A-Za-z0-9][A-Za-z0-9._-]{5,63}$`; echoed in response header + request record; duplicate → 409 `request_id_conflict`; invalid → 400 `invalid_request_id`. It enables queued lookup/cancel; without it, ID is only known after slot acquisition.
- `X-ELA-Strategy`: `auto` (default), `full_gpu`, `low_vram`, `long_context`, `long_context_q8`, `max_perf`, `hybrid`, `cpu_only`. Explicit strategy applies to that request; the next `auto` request re-evaluates (max_perf/cpu_only/long_context*/hybrid are explicit-only; auto may reload). `auto` itself selects only `full_gpu`/`low_vram` (or `cpu_only` only if configured allow_cpu_fallback).
- Chat response includes `ela.request_id`, `strategy`, `profile`, `n_ctx`, `offloaded_layers`, `cache_prompt`, `cache_n`, `timings`; `usage` with cached tokens.
- Context: prompt + max_tokens beyond n_ctx → HTTP 400 `context_length_exceeded` before generation.

## Errors

```json
{"error":{"message":"...","type":"invalid_request_error","code":"context_length_exceeded","param":null,"details":{}}}
```

Observed codes: 400 `invalid_request_error`, `unsupported_parameter`, `context_length_exceeded`, `invalid_request_id`, `unsupported_strategy`; 404 `model_not_found`; 409 `request_id_conflict`; 429 `queue_full`; 499 non-stream cancel (`cancelled_error`); 502 backend; 503 `insufficient_vram`, `service_busy`; 504 `queue_timeout`.

Unsupported and explicitly rejected: `n>1`, `logprobs`, `top_logprobs`, `parallel_tool_calls=true`, `reasoning_effort`/`reasoning`, `audio`, `modalities`, `prediction`, `web_search_options`, legacy `functions`/`function_call`, non-string/multimodal content, invalid role, empty assistant without `tool_calls`.

## Copyable examples

See [[README](../README.md)](../demo/openai_client_example.py) for chat, streaming, tool roundtrip, request-ID cancel and 404 handling using only `httpx`.

```powershell
$h=@{'X-Request-Id'='demo-chat-0001';'Content-Type'='application/json'}
Invoke-RestMethod http://127.0.0.1:8765/v1/chat/completions -Method Post -Headers $h -Body '{"model":"qwen2.5-7b-instruct-q4_k_m","messages":[{"role":"user","content":"Say ready."}],"max_tokens":16,"temperature":0}'
```

```powershell
curl.exe -s -X POST http://127.0.0.1:8765/v1/chat/completions -H "Content-Type: application/json" -H "X-Request-Id: demo-chat-0002" -d "{\"model\":\"qwen2.5-7b-instruct-q4_k_m\",\"messages\":[{\"role\":\"user\",\"content\":\"Say ready.\"}],\"max_tokens\":16,\"temperature\":0}"
```

## Cancel semantics

- Queued: immediate; waiting POST returns 499; record may be removed (GET 404); stats `requests_cancelled` +1.
- Active streaming: flag set; stops at next backend event, sends SSE error then `[DONE]`; record `cancelled`.
- Active non-stream: best-effort — returns 499 after generation completes; no GPU-level abort.
- Client disconnect: record `cancelled`; slot released; sidecar may finish internally.



