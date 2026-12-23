# Public Roadmap

This is a short, user-facing roadmap. It is not a commitment or delivery date; priorities may change with feedback and evidence. V1.0.0 is the current release.

## Near-term (V1.1 focus)

- **Trustworthy request state:** fix `scheduler_state` so completed/cancelled records end as `done`/`cancelled` consistently across in-memory records and JSONL logs.
- **Better Windows console output:** consistent Chinese/UTF-8 output in PowerShell 5.1 and PowerShell 7, without changing system-wide encoding.
- **Actionable errors:** clear cause + next step for model/config/VRAM/context/port/backend errors, without leaking credentials, prompts or private paths.
- **First-run experience:** clearer model-loading vs generating state, prompt-token/context feedback, device-level vs Runtime memory attribution and model onboarding.
- **Diagnostics and docs:** safer sharing options, clearer model/backend setup guidance.

## Under evaluation (data first)

- Prefix-cache visibility and fixed benchmarks (today's evidence: shared-prefix TTFT −66.5% on RTX 5050; no benefit for unique prompts).
- Model loading/wrapper overhead and safe small optimizations.
- Limited concurrency experiments on 8 GB GPUs — only if latency/stability do not regress; default remains single-stream.
- More model families/GGUF quantizations — only after local models are supplied and tested; Qwen3/DeepSeek are **not tested** in 1.0.0.

## Explicit non-goals for now

- Custom CUDA kernels / FlashAttention or a universal “20% faster” promise.
- Speculative decoding, training/fine-tuning, model downloader.
- Enterprise multi-user/SSO/audit/billing suite; TLS/rate limiting are not built in.
- Large UI framework rewrite or backend migration.
- Model bundling; `llama-server`/CUDA bundling.

## Feedback

Please report your hardware, model file/quantization, strategy, prompt length and whether the prompt prefix was shared — these determine whether performance observations generalize. Do not include API keys, prompts or private data in reports. Contact: Lei Meng, [evangel2022@163.com](mailto:evangel2022@163.com).

