# Model Onboarding (GGUF)

This release was verified with **Qwen2.5 7B Instruct Q4_K_M** and **Llama 3.1 8B Instruct Q4_K_M** only. Other models are not automatically supported or tested; do not download models as part of release verification.

## 1. Supported format/scope

- GGUF previous, single-shard, Q4_K_M verified; architecture/quant/context read from GGUF metadata by `ela models probe`.
- Not verified/not implemented: GGUF other quantizations, multi-shard, GGUF architectures outside verified Qwen2/Llama3.1 templates, Safetensors/HF, multimodal, embedding. Do not assume they work.
- Actual usable context is limited by Runtime profiles (`low_vram` 2048; `full_gpu`/`long_context` 4096) and 8 GB VRAM; `context_length` metadata is training context, not a guarantee. >8192 untested.

## 2. Probe and add a local model (offline; does not copy/move file)

```powershell
<PYTHON> -m ela models probe --file D:\models\my-model-q4_k_m.gguf
<PYTHON> -m ela models add --file D:\models\my-model-q4_k_m.gguf `
  --id my-model --name "My Model" [--template <chat-template.jinja>] `
  [--max-tokens 512] [--compute-estimate-mib 160]
<PYTHON> -m ela config validate --strict
```

- `models add` validates GGUF header, id, duplicates, template existence; adds an entry to `config/runtime.json` (atomic write + backup); sets `default_model` only if empty; **never copies/deletes model file**.
- Restart Runtime after config/model changes (`stop.ps1` then `start.ps1` / `ela serve`); config is not hot-reloaded.
- To remove an entry: `ela models remove --id my-model`; only the entry is removed, the GGUF stays on disk. Running Runtime should be restarted.

## 3. Chat template / tool compatibility

- Qwen2.5 uses its embedded ChatML template (verified).
- Llama 3.1 needs the runtime's compatibility template: `ela/templates/llama31_tool_fix.jinja`; the shipped config points Llama to it. It fixes (a) tool definitions injected into system once, (b) `tool` string content not JSON-encoded twice.
- **Standard tool-result roundtrip requires sending `tools` again on every turn** (standard OpenAI clients do). Sending only on the first turn does not guarantee Llama uses the result.
- Parallel tool calls are not supported (`parallel_tool_calls=true` → 400); single tool call verified. Other model families may need custom templates; not auto-selected.
- Qwen3/DeepSeek-R1-Distill-Qwen: **not available locally** in this project; not downloaded; no PASS claim. If later provided, use `models probe/add` + `ela models test --tools` before claiming compatibility.

## 4. Smoke-test a model through the running product

```powershell
# start service first, then:
<PYTHON> -m ela models test --model my-model --tools --output my_model_test.json
```

Checks: health, model configured, non-stream chat, streaming chat, optional tool_call + tool_result roundtrip. This is a smoke test, not a quality/security certification.

## 5. Model files are user assets

- Installer/upgrade/uninstall never copy/delete models; `models remove` does not delete files; uninstall default keeps data; `-PurgeData` protects model files.
- Model integrity is **not** verified by the Runtime; use trusted GGUFs. Not a downloader.
- Models are user assets and are **not bundled** in the release. Prepare a trusted local GGUF file (for example `C:\Models\qwen2.5-7b-instruct-q4_k_m.gguf`) and add it with `ela models add --file <path> --id <id>`.
- The public package ships placeholder model paths (`models/...`) and no provider API keys; configure your own local model paths after extraction or installation.
