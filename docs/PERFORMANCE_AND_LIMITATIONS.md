# Performance Results & Known Limitations

All numbers are **measurements**, not guarantees. Hardware: RTX 5050 8 GB (8151 MiB), i5-14600KF, 32 GiB RAM, Windows 11, driver 621.14, llama.cpp CUDA v13 `b1-22089e2be`. Background desktop/game load was present during the 1.0.0 measurements; absolute latencies vary and are not comparable across runs by simple subtraction. The README and performance chart summarize the measured results.

## 1. What is optimized (and what is not)

- **Enabled/observed: llama.cpp prefix cache** (serialized KV reuse for shared prompt prefixes). This is a capability of llama.cpp, not a custom kernel.
- **Configured/tested:** long context via `--fit on` (c=4096), KV cache quantization q8_0, hybrid partial offload.
- **Not present:** self-developed CUDA kernels, FlashAttention implementation, speculative decoding, continuous batching, multi-slot concurrency, custom allocator, model downloader. **No general speedup / 20% claim.**

## 2. 1.0.0 A/B benchmark (14 configurations, 96 runtime requests, 0 runtime errors)

| Measurement | Result |
|---|---|
| Prefix cache (1,027-token prompt, `long_context`) | prompt_ms **548.0 → 30.6 (−94.4%)**; TTFT **0.801 → 0.268 s (−66.5%)**; wall **3.484 → 2.983 s (−14.4%)**; cache_n 1,009; decode ≈47 tok/s unchanged |
| Long context c=4096 | Qwen 29/29 layers, Llama 33/33 layers; Qwen 2,740-token prompt: prompt_ms 1,487, prefill ≈1,842.5 tok/s, decode ≈45.3 tok/s, TTFT 1.773 s |
| Qwen 3,030-token audit probe | long_context succeeded in memory-exp audit (separate from 2,740-token bench) |
| `long_context_q8` | Qwen KV 224→119 MiB; Llama 512→272 MiB; ≈2–4% slower than f16 — capacity trade-off, not speed |
| `hybrid` (Llama) | 16/33 layers, decode 8.92 tok/s, wall 17.29 s, CPU peak ~100%; Qwen RAM admission rejected — capacity experiment only |
| `low_vram` | Llama low_vram had a wall-time outlier (3.948 s vs raw 3.230 s); long_context/q8 were close to raw; needs retest; no speed claim |

## 3. Real-world scenario results (1.0.0, Qwen2.5 test run)

| Scenario | Result |
|---|---|
| A Local knowledge (3,000-char local docs, 2 turns, long_context) | 2/2 OK; 6.46 s cold incl. load; 0.90 s follow-up; answers grounded in local material |
| B Programming (code + explanation, 2 turns) | 2/2 OK; 6.02 s cold incl. load; 1.13 s follow-up; generated `def dedupe` code; O(n)/O(n) explanation |
| C Long-text summary (cache off; 1,500/3,500/6,000 chars → 818/1,757/3,144 tokens) | TTFT 0.488/0.878/1.509 s; prefill 359.7/753.8/1,383.4 ms; decode 57.4/55.8/54.4 tok/s; wall 2.15/2.58/3.26 s; GPU used ≈7,363–7,379 MiB (device-level); RAM available ≈4,360–4,390 MiB |
| C admission (`low_vram`, 3,144 tokens) | HTTP 400 `context_length_exceeded` as designed |
| D Third-party API | basic, stream (TTFT 0.161 s, wall 0.32 s), tool roundtrip (12°C/cloudy), active cancel (partial 224 chars; record cancelled), after-cancel, unknown-model 404: all PASS |
| E Continuous use | 5-turn chat 0.94–1.86 s each (cache_n 5→489); 8 sequential requests 0.54–0.56 s each; diagnostics 31,539 B; stop/restart OK; Qwen→Llama 33/33 → Qwen full_gpu OK |

**Measurement note:** prefix-cache hits and prompt length must be reported together with latency. A probe that relies on a shared prefix can show a small uncached `prompt_n` even when the total prompt is long; the controlled cache-off run above (818/1,757/3,144 tokens) is the basis for the long-context numbers.

## 4. Known limitations / not tested

- **Models:** only Qwen2.5 7B Q4_K_M and Llama 3.1 8B Q4_K_M verified. Qwen3, DeepSeek-R1-Distill-Qwen: no local model → `NOT_AVAILABLE/NOT_TESTED`. Other architectures/quants/multi-shard untested; native Thinking and parallel tool calls unsupported/untested.
- **Context:** >8192 untested; long_context relies on fit-on; layer offload must be checked from logs; low_vram c=2048. No automatic context-size adjustment.
- **Concurrency:** single active slot + finite FIFO queue; queued requests wait; no batching, continuous batching, multi-user, multi-GPU; no throughput claims under concurrency. `max_perf` experiment not shown to be a stable gain.
- **Stability:** no 24h/soak test; no disk-full/corrupt-GGUF/log-exclusive injection; backend crash/degraded/reload tested; WDDM/TDR behavior not stressed.
- **Performance:** small n, non-random order, background load; absolute numbers vary; decode dominated by llama.cpp/model/quantization; wrapper overhead is small relative to generation but not separately micro-benchmarked; cold load 4–6 s; model switch ~4–6 s.
- **Kernel/profiling:** custom CUDA kernel, ncu/nsys: **BLOCKED** (no CUDA Toolkit/nvcc/ncu/nsys); no 20% claim.
- **Known 1.0.0 UX limitations:** `scheduler_state=active` on completed records; PowerShell 5.1 output encoding when captured; no UI token counter/model-onboarding wizard; device-level GPU card may confuse; limited error remediation text. Planned for a future release; **not** changed in 1.0.0.
- **Security:** loopback only, optional single API key, no TLS/rate limiting/multi-user/audit; config backups plain text; unsigned installer; model integrity not verified; see `SECURITY_AND_PRIVACY.md`.
