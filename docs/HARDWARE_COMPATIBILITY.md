# Hardware Compatibility

## Verified reference machine (the only verified configuration)

| Component | Value |
|---|---|
| OS | Windows 11 x64 |
| GPU | NVIDIA GeForce RTX 5050, 8 GB (8151 MiB), compute capability 12.0, driver 621.14, CUDA UMD 13.5, 130 W limit |
| CPU | Intel Core i5-14600KF |
| RAM | 32 GiB |
| Python | 3.14.4 64-bit (`<PYTHON>`) |
| Backend | Ollama-bundled `llama-server.exe` (llama.cpp CUDA v13, build `b1-22089e2be`) |
| Model runtime | CUDA 13 build; edge case in 1.0.0: cudart/cublas 13.0 + nvcuda 580.88/13.0 works via driver UMD |

## Compatibility matrix

| Area | Status | Notes |
|---|---|---|
| NVIDIA CUDA GPU / Windows 11 | **Verified only RTX 5050 8GB** | Other NVIDIA models/driver versions untested; CPU/RAM/VRAM admission is estimated |
| AMD / Intel GPU | Not supported/verified | No ROCm/Vulkan path validated |
| Windows 10 | Not verified | Scripts target Windows PowerShell 5.1 + pwsh 7 (pwsh 7 tested for installer) |
| Linux/macOS | Not supported | Windows-specific Job Object, PowerShell, Win32 monitoring |
| 8 GB VRAM | Verified | `low_vram` usually loads; `long_context` works via fit-on; headroom sensitive to desktop load |
| >8 GB VRAM | Not tested | `full_gpu` fit-off may still be used only when admission estimate fits; no claims |
| <8 GB VRAM | Not tested | low_vram may partially offload; admission rejects when too little free |
| CPU-only | Implemented | `cpu_only` explicit/configured fallback; slow; not a performance recommendation; verified structurally only |
| Hybrid CPU/GPU | Explicit experiment | Llama 16/33 layers, 8.92 tok/s in 1.0.0; Qwen rejected under RAM pressure; not default |
| Context >8192 | Not tested | Profiles c=2048/4096; metadata context is not usable-context guarantee |
| Multi-GPU | Not supported/verified | No tensor split configuration tested |
| RAM | 32 GiB verified | Hybrid/admission uses estimates; 16 GiB untested |

## Verified models

| Model | GGUF Q4_K_M | Result |
|---|---|---|
| Qwen2.5 7B Instruct | 4.36 GiB | 29/29 layers GPU; chat, tools 6/6, long context, UI, install-chain **PASS** |
| Llama 3.1 8B Instruct | 4.58 GiB | 33/33 layers GPU (full_gpu/low_vram); tools 6/6 with shipped template; long_context 33/33; hybrid 16/33 experiment |
| Qwen3 / DeepSeek-R1-Distill-Qwen | none locally | **NOT_AVAILABLE / NOT_TESTED**; not downloaded |

No GPU memory figure should be interpreted as "Runtime uses X": task manager/nvidia-smi totals include desktop and other apps. Use `/v1/system` backend buffers + `/health.gpu_free_mib` + logs for attribution.

## Toolchain limits

- No CUDA Toolkit `nvcc`, no ncu/nsys on the verified machine → custom kernel/profiling work `BLOCKED`; no CUDA Toolkit install attempted.
- Python 3.14.4 verified; Python 3.12 is the stated minimum in installer; older versions untested.
- `llama-server`/CUDA DLLs/models are external; not bundled. Missing/unsupported binaries are user-supplied.

