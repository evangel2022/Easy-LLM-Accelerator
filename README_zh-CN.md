# Easy LLM Accelerator

### 面向 Windows 本地 AI 的统一推理运行时与资源优化平台

**在 Windows 上跑本地大模型，不必再手调 llama.cpp 参数、猜显存上限，或追踪失控的后台进程。**

**Author: Lei Meng** · **邮箱：[evangel2022@163.com](mailto:evangel2022@163.com)**  
版本 1.0.0 · Windows 11 · NVIDIA CUDA · [English README](README.md)

**Release 1.0.0** · **Windows 11** · **Python Runtime + llama.cpp CUDA** · **本地优先，无遥测** · [下载](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/download/v1.0.0/Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip)

![Easy LLM Accelerator Web 控制台](docs/assets/console_overview.png)

*真实 Easy LLM Accelerator 1.0.0 控制台：RTX 5050 8GB 上加载 Qwen2.5 7B；GPU/内存卡、模型与策略控制、最近请求、诊断一屏可见。*

> **下载：** [Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/download/v1.0.0/Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip) · **发布说明：** [v1.0.0](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/tag/v1.0.0)  
> 公开包**不预置任何 API Key**，不包含模型、`llama-server.exe` 或 CUDA 二进制；详见[公开包包含什么](#公开包包含什么不包含什么)。

---

## 为什么需要 Easy LLM Accelerator？

在 Windows 上启动一个本地模型并不难；难的是它出问题时：显存被占满、关掉应用后 sidecar 还在跑、请求排队却看不到状态、或者根本不知道 GPU 到底有没有被用上。Easy LLM Accelerator 把一个已有的 llama.cpp CUDA 后端封装成**真正有管理能力的本地运行时**。

| 用户痛点 | Easy LLM Accelerator 的解决方式 |
|---|---|
| 本地部署门槛高：参数、端口、sidecar、环境变量 | 统一入口：`install.ps1` / `start.ps1` / `stop.ps1`、Web 控制台、CLI 与 OpenAI 兼容 API |
| 模型运行生命周期难管理 | Runtime 统一加载、切换、卸载、空闲卸载、异常恢复；显示当前模型与实际 GPU offload 层数 |
| 8GB 显存容易资源冲突 | 实时 GPU/内存观测、空闲显存准入、可解释策略（`auto` → `full_gpu`/`low_vram`；显式 `long_context`、`long_context_q8`、`hybrid`、`cpu_only`） |
| 模型占用显存后难释放 | 空闲卸载、显式卸载；停止时 Runtime 与 sidecar 一起退出；Runtime 被强杀时 Windows Job Object 清理 sidecar |
| 本地服务异常后恢复困难 | sidecar 进程监测 → degraded 状态 → 下一请求重载；启动/停止幂等；过期 PID 与端口检查 |
| API 调用过程不透明 | 客户端 `X-Request-Id`、请求列表/查询/取消、排队/活动状态、延迟/token/缓存指标、结构化错误 |
| 本地模型接入与客户端集成麻烦 | OpenAI 兼容 chat/completions、SSE 流式+usage、工具调用，以及可直接复制的客户端示例 |
| 本地部署问题难排查 | 一键脱敏诊断包、轮转日志、`/health`、`/v1/system`、`/metrics`、`ela doctor` |

**诚实边界：** 本产品不宣称解决所有模型部署问题。它是**单用户、单活动请求**的本地运行时；没有自研 CUDA Kernel，也不承诺“普遍快 20%”。

---

## 与 Ollama 前端 / 简单 API 代理的区别

- **独立 Python Runtime，不是 Ollama 前端。** Runtime 自己通过 HTTP 管理一个单独启动的 `llama-server.exe` sidecar（例如 Ollama 附带的 llama.cpp CUDA 二进制）；不调用 Ollama 守护进程、不使用 Ollama API/UI。
- **不是简单 API 转发代理。** 模型生命周期、显存准入、串行调度与队列、取消、崩溃恢复、诊断与 Windows 进程清理都由 Runtime 自己负责。
- **配置代替手写参数。** 策略 profile 统一控制 GPU 层数、上下文、KV 类型与 fit-on；实际 offload 层数和缓冲区从后端日志回读并显示在 `/v1/system`。
- **完整产品外壳。** 安装/卸载、配置备份、模型管理、日志轮转、请求 ID 与诊断包均已内置。
- **Prefix Cache 是 llama.cpp 原生能力**，由 Runtime 启用和观测：共享前缀能明显降低 TTFT，唯一 prompt 无收益；没有自研 Kernel 或普遍加速声明。

![运行时架构](docs/assets/architecture.svg)

*架构：客户端 → FastAPI 控制面 → Runtime/调度/准入 → llama.cpp CUDA sidecar → 用户自有 GGUF 模型。*

---

## 核心功能

| 模块 | 能力 |
|---|---|
| OpenAI 兼容 API | `/v1/models`、`/v1/chat/completions`、`/v1/completions`、SSE 流式+usage、工具调用、`X-Request-Id`、`/v1/requests`、取消、`/admin/load`、`/admin/unload`、`/admin/diagnostics`、`/v1/system`、`/metrics`、Swagger `/docs` |
| 资源管理 | NVML GPU 已用/空闲/利用率/温度/功耗、Win32 内存/CPU；加载前准入；实际 offload/buffer；空闲卸载；sidecar 崩溃检测与重载 |
| 模型管理 | GGUF 元数据探测、添加/移除（不动模型文件）、模板选择、`ela models test --tools`；已验证 Qwen2.5 7B Q4_K_M 与 Llama 3.1 8B Q4_K_M |
| Web 控制台 | 零外部依赖 `/ui`：GPU/内存卡、模型/策略、加载/卸载、流式聊天/取消、最近请求、诊断、可选会话 API Key |
| Windows 产品化 | 免管理员安装、带备份升级、保留数据卸载、`start_ela.cmd`/`stop_ela.cmd`、`ela doctor`、日志轮转、脱敏诊断 |
| 可靠性 | 串行调度+有界队列、取消、重复启动幂等、端口冲突快速失败、Job Object 清理、优雅停止、过期 PID 保护 |
| 隐私 | 本地优先、无遥测；请求记录只存元数据不存 prompt；诊断脱敏且不含 prompt；仅 loopback 绑定 |

---

## 真实产品截图

### 控制台首页与模型管理

![控制台首页](docs/assets/console_overview.png)

GPU/内存卡、已加载模型、策略/上下文、队列、模型管理与最近请求——来自 1.0.0 + Qwen2.5 7B 的真实运行。

### 真实聊天界面

![真实聊天](docs/assets/real_chat.png)

经安装后的 Runtime 得到的真实 Qwen2.5 回复（`low_vram`，29/29 层 offload 到 GPU，2048 上下文，请求 completed）。

### GPU 与资源证据

![GPU 显存与 offload](docs/assets/gpu_memory_summary.svg)

*左：加载 Qwen2.5 前后 GPU 显存（`nvidia-smi`，设备级，包含桌面程序）；右：真实后端证据——`llama_cpp`、`llama-server.exe`、29/29 层 offload、CUDA 日志标记。*

### 实测性能

![共享前缀缓存性能](docs/assets/performance_prefix_cache.svg)

*1.0.0 A/B（RTX 5050 8GB、Qwen2.5 7B Q4_K_M、1,027-token 共享前缀）：prompt 处理 **548.0 → 30.6 ms（−94.4%）**、TTFT **0.801 → 0.268 s（−66.5%）**、端到端 **3.484 → 2.983 s（−14.4%）**；decode 基本不变（约 47 tok/s）。这是 llama.cpp 前缀缓存，不是普遍加速。*

---

## 硬件与已验证环境

**已验证配置（唯一完整验证环境）：**

| 组件 | 已验证值 |
|---|---|
| 操作系统 | Windows 11 x64 |
| GPU | NVIDIA GeForce RTX 5050 8GB（8151 MiB），驱动 621.14，CUDA UMD 13.5 |
| CPU / 内存 | Intel Core i5-14600KF / 32 GiB |
| Python | 3.14.4（64 位） |
| 后端 | 既有 Ollama 附带的 llama.cpp CUDA v13 `llama-server.exe`（`b1-22089e2be`）；**不随包分发** |
| 已验证模型 | Qwen2.5 7B Instruct Q4_K_M；Llama 3.1 8B Instruct Q4_K_M — 本机 GGUF 文件，**不随包分发** |

**环境要求：** Windows 11 x64；NVIDIA CUDA 显卡（建议 8GB 级及以上，仅 RTX 5050 8GB 验证）；Python 3.12+（已验证 3.14.4）及 `fastapi`、`uvicorn`、`httpx`、`pydantic`；既有 `llama-server.exe` + CUDA DLL；本地 GGUF 模型。AMD/Intel GPU、Linux/macOS、>8GB 显卡、多 GPU、上述两款之外的模型、>8192 上下文均**未验证**。

**不随包分发：** 模型权重、`llama-server.exe`、CUDA 运行时/工具链、API Key 或任何外部服务凭据。包内只有 Runtime、脚本、公开文档与素材。

---

## 快速开始

### 1. 下载与校验

1. 从 [v1.0.0 Release](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/tag/v1.0.0) 下载 [`Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip`](https://github.com/evangel2022/Easy-LLM-Accelerator/releases/download/v1.0.0/Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip) 与 `SHA256SUMS.txt`。
2. 在 PowerShell 中执行 `Get-FileHash .\Easy-LLM-Accelerator-1.0.0-win64-sanitized.zip -Algorithm SHA256`，与 Release 页面/SHA256SUMS 核对。
3. 解压，例如 `C:\EasyLLMAccelerator`。解压后应包含 `ela\`、`config\`、`docs\`、中英文 README、安装/启停脚本及 `SHA256SUMS.txt`。

### 2. 准备 Python、后端与模型

安装 Python 3.12+ 并安装依赖（使用你稍后传给安装器的同一个 Python）：

```powershell
<PYTHON> -m pip install -r requirements.txt
```

`<PYTHON>` 为你的 Python 可执行文件（本机验证使用 Python 3.14.4）。安装器**不会**运行 pip，也不会下载任何东西。

**后端：** Runtime 会依次尝试 `ELA_LLAMA_SERVER`、`PATH`、Ollama 附带位置、`config\runtime.json` 的 `backend.llama_server` 来寻找 `llama-server.exe`。自动查找失败时，将 `ELA_LLAMA_SERVER` 设为现有 `llama-server.exe` 完整路径。

**模型：** 使用可信的本地 GGUF。公开配置的模型路径为占位符：

```json
"path": "models/qwen2.5-7b-instruct-q4_k_m.gguf"
```

可以把 GGUF 放到该路径、修改 `config\runtime.json`，或用 CLI 注册（不会复制或删除模型）：

```powershell
<PYTHON> -m ela models probe --file C:\Models\qwen2.5-7b-instruct-q4_k_m.gguf
<PYTHON> -m ela models add --file C:\Models\qwen2.5-7b-instruct-q4_k_m.gguf --id qwen2.5-7b-instruct-q4_k_m
```

> 若模型 id 已存在，请先移除占位条目（`<PYTHON> -m ela models remove --id qwen2.5-7b-instruct-q4_k_m`）或直接编辑 `config\runtime.json`。修改配置/模型后需重启 Runtime。离线检查：`ela config validate`、`ela doctor`。

### 3. 安装（可选）或直接运行

**免管理员安装**（默认目录 `%LOCALAPPDATA%\Programs\EasyLLMAccelerator`）：

```powershell
cd C:\EasyLLMAccelerator\easy-llm-accelerator-1.0.0
$python = "C:\Path\To\python.exe"
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -SourceDir . -PythonPath $python
```

也可以不解压安装，直接在解压目录运行。安装器不写注册表、不建服务、不改环境变量/驱动、不下载模型或依赖；公开包本身不含 `evidence*`/`work`/`release` 目录。

### 4. 启动、打开控制台、停止

在安装目录（或解压目录）执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -OpenUi
# 控制台：http://127.0.0.1:8765/ui
# 健康检查：http://127.0.0.1:8765/health
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop.ps1
```

`start_ela.cmd` / `stop_ela.cmd` 可双击。默认端口 `8765`；被占用时用 `-Port 8766`（API 也用同一端口）。同一端口重复启动幂等；端口冲突会明确失败。`start.ps1` 会打印 Runtime PID 与控制台地址；`stop.ps1` 通过 API 请求停止，sidecar 退出、端口释放。

### 5. 第一次聊天

1. 打开 `http://127.0.0.1:8765/ui`。
2. 模型选择 **Qwen2.5 7B Instruct Q4_K_M**，策略先用 **`auto`**（8GB 且后台有 GPU 占用时可用 `low_vram`）；点击“加载模型”。
3. 等待模型卡显示“就绪”，`/health` 为 `state=ready`、`backend=llama_cpp`。在验证机上冷加载约 **4–6 秒**，受后台 GPU 占用影响。
4. 输入问题并发送（可勾选流式）。首 token 可能包含模型加载；后续更快。
5. “最近请求”可看请求 ID/状态；“诊断与设置”可下载脱敏诊断 zip。

**真实首轮延迟：** 1.0.0 真实场景中，首次 Qwen 请求（含冷加载）本地知识问答 6.46 s、代码生成 6.02 s；热身后追问 0.90–1.13 s。长上下文首 TTFT 约 5.2 s；关闭缓存的 818/1,757/3,144-token 总结 TTFT 为 0.488/0.878/1.509 s，decode 57.4/55.8/54.4 tok/s（RTX 5050 8GB，存在后台负载）。

---

## API 使用

Base URL：`http://127.0.0.1:8765`（仅本机回环）。默认不启用认证（`server.api_key: null`）；如已配置，则发送 `Authorization: Bearer <key>`。

### 普通聊天（PowerShell）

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

### 流式聊天（Python + httpx）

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

可选请求头/字段：

- `X-Request-Id` — 客户端自定义 ID，用于查询/取消（`^[A-Za-z0-9][A-Za-z0-9._-]{5,63}$`；重复返回 409）。
- `X-ELA-Strategy` — `auto`（默认）、`full_gpu`、`low_vram`、`long_context`、`long_context_q8`、`hybrid`、`max_perf`、`cpu_only`。`auto` 只选 `full_gpu`/`low_vram`；显式 profile 不会被自动选中。
- `tools` / `tool_choice` — OpenAI 风格函数工具；仅单个工具调用；**每一轮都需重新发送 `tools`**；工具结果用 `role:"tool"` 与 `tool_call_id` 回传。并行工具调用在 1.0.0 被拒绝。
- `stream_options: {"include_usage": true}` — 在最终 SSE chunk 返回 usage。
- `max_completion_tokens` 可作为 `max_tokens` 别名；`developer` 角色映射为 `system`。

其他常用接口：`GET /v1/models`、`GET /v1/requests?limit=30`、`GET /v1/requests/{id}`、`POST /v1/requests/{id}/cancel`、`POST /admin/load`（`{"model": "...", "strategy": "auto"}`）、`POST /admin/unload`、`GET /v1/system`、`GET /admin/diagnostics?format=zip`、`GET /docs`（Swagger）。详见 [docs/API_GUIDE.md](docs/API_GUIDE.md)。

**取消语义：** 排队取消立即生效；活动流式在下一次后端事件停止（可能保留部分文本）；活动非流式是 best-effort，生成完成后返回 499；模型加载阶段取消不会产生内容。详见 [docs/FAQ_AND_TROUBLESHOOTING.md](docs/FAQ_AND_TROUBLESHOOTING.md)。

### 外部 API 是可选能力——本包不预置任何凭据

本产品用于**本地推理**，公开包**不包含任何外部服务商凭据**。本地 Qwen/Llama 推理**不读取、不依赖** DeepSeek、NewBot 或其他外部 API Key。Runtime 在启动 `llama-server` 子进程时会剥离 `DEEPSEEK_API_KEY`、`NEWBOT_API_KEY`、`OPENAI_API_KEY` 等 provider API Key 形态的环境变量；诊断只收集 `ELA_*`/本地路径白名单变量。

如果你在自己的客户端或工具中额外接入外部 API，请自行在外部配置凭据。安装、启动、加载模型、聊天、流式、工具调用、取消或诊断都不需要任何外部 API。1.0.0 没有内置 DeepSeek/NewBot 代理，也没有外部凭据配置界面。

---

## 模型与配置

- **已验证模型：** Qwen2.5 7B Instruct Q4_K_M（c=4096 时 29/29 层上 GPU；full_gpu/low_vram/long_context）与 Llama 3.1 8B Instruct Q4_K_M（full_gpu/low_vram 33/33 层；工具回传使用随包 `ela/templates/llama31_tool_fix.jinja` 模板）。
- **未验证/不随包：** Qwen3、DeepSeek-R1-Distill-Qwen、其他量化或架构、多分片 GGUF、多模态/embedding、>8192 上下文。
- **配置：** `config\runtime.json`；建议用 `ela config set` 原子写入并保留备份，用 `ela config validate --strict` 校验。关键项：端口、`runtime.default_strategy`、`idle_unload_seconds`、`max_queue`、`backend.llama_server`、`models[]`。完整说明：[docs/CONFIGURATION.md](docs/CONFIGURATION.md)。
- **Profile：** `auto` → `full_gpu`/`low_vram`；`long_context`（c=4096, fit on）、`long_context_q8`（KV q8_0，略慢但省显存）、`hybrid`（部分 offload 实验，慢）、`max_perf`（实验）、`cpu_only`（慢）。`low_vram` 为 c=2048；更长 prompt 会正确返回 `context_length_exceeded`。
- **只用可信模型：** Runtime 不校验模型完整性；安装器/Runtime/卸载器永不下载、复制或删除模型文件。

---

## 性能与限制

### 实测（非承诺）

- **共享前缀缓存（仅共享前缀）：** prompt 处理 −94.4%、TTFT −66.5%、端到端 −14.4%（1,027-token 重复前缀）；decode 不变。数据来自 1.0.0 在 RTX 5050 8GB 上的 A/B；见上方图表。
- **长上下文：** Qwen 2,740-token 基准 prompt 在 c=4096 完成；真实场景 3,144-token 总结成功，TTFT 1.51 s、decode 54.4 tok/s；`low_vram` 对 3,144 tokens 正确返回 400 `context_length_exceeded`。
- **KV q8：** 约省 105 MiB（Qwen）/240 MiB（Llama）KV，慢约 2–4%——容量选项，不是加速。
- **hybrid：** Llama 16/33 层、8.92 tok/s；Qwen 在 RAM 压力下被拒——仅容量实验。
- **没有自研 CUDA Kernel、没有普遍加速、没有“快 20%”承诺。** Prefix Cache 是 llama.cpp 原生能力，由 Runtime 启用/观测。

### 已知限制

- **单用户、单活动请求** + 有界 FIFO 队列；无连续批处理、无多用户、无多 GPU。
- **仅在 Windows 11 + RTX 5050 8GB + Qwen2.5 7B / Llama 3.1 8B Q4_K_M 上完整验证。** 其他 GPU/模型/更长上下文未测。
- **无 TLS、无多用户登录、无限速**；仅 loopback 绑定；可选单 API Key。配置备份明文含 API Key（同 config ACL）；安装器是未签名 PowerShell，无 MSI。
- **模型/后端/CUDA 均为外部依赖**：需自备 `llama-server.exe`、CUDA DLL 与可信 GGUF；不随包分发。
- **8GB 余量很紧**：桌面/游戏占用后可能不足 1 GiB；`long_context` 依赖 fit-on，实际 offload 需查看日志/`/v1/system`。
- **1.0.0 已知小问题：** 已完成请求记录 `scheduler_state` 可能仍为 `active`（`status=completed` 正确）；PowerShell 5.1 中文输出在非 GBK/捕获环境可能乱码；无 UI 模型向导与 prompt token 估算；GPU 卡为设备级（含其他程序）。计划在 V1.1 修复——**本 V1.0.0 发布未包含这些修复**。
- **诊断包**不含 prompt 文本且 API Key 已脱敏，但含本机路径与日志尾部，分享前请检查。
- 未做长稳压测、磁盘满/损坏模型注入、安全认证或提示注入评测。

详见 [docs/PERFORMANCE_AND_LIMITATIONS.md](docs/PERFORMANCE_AND_LIMITATIONS.md)、[docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md)、[docs/HARDWARE_COMPATIBILITY.md](docs/HARDWARE_COMPATIBILITY.md)。

---

## 常见问题

| 现象 | 处理 |
|---|---|
| `model_not_found` / 模型不可用 | 运行 `ela doctor`、`ela models list`；确认 GGUF 路径存在并已注册；改配置后重启 Runtime |
| 模型加载失败 / 503 `insufficient_vram` | 关闭 GPU 占用程序；改用 `low_vram`；查看 `/health` `gpu_free_mib`；检查 `llama-server`/CUDA DLL；查看 `logs\backend\*` |
| 找不到 `llama-server` | 设置 `ELA_LLAMA_SERVER` 指向现有 `llama-server.exe`；用 `--version` 验证；确保 CUDA DLL 在同目录 |
| 端口被占用 | 使用 `start.ps1 -Port 8766`（API 也用 `:8766`）；同端口重复启动应提示已在运行 |
| 400 `context_length_exceeded` | prompt + `max_tokens` 超出 n_ctx（low_vram 2048 / full_gpu、long_context 4096）；缩短输入或改用 `long_context` |
| 首次回复像卡住 | 冷加载需 4–6 秒；检查 `state=ready`、模型与后端进程；等待首 token |
| PowerShell 5.1 中文乱码 | 使用 Windows Terminal/PowerShell 7，或读取日志/文件；这是 1.0.0 已知编码限制（计划 V1.1 修复） |
| 取消行为不符预期 | 流式在下一次后端事件停止；非流式 best-effort；排队立即取消；加载阶段取消无内容 |
| 服务仍在运行 | 执行 `stop.ps1`；检查 `tasklist | findstr llama-server` 与 `Get-NetTCPConnection -LocalPort 8765`；不会误杀非本产品 PID |
| 安装器拒绝 | 需完整 `README.md`、`docs\`、`ela\`、`config\` 与脚本；确认解压完整；不要在源/解压目录直接运行卸载 |

完整排查：[docs/FAQ_AND_TROUBLESHOOTING.md](docs/FAQ_AND_TROUBLESHOOTING.md)。安装细节：[docs/INSTALLATION.md](docs/INSTALLATION.md)。模型接入：[docs/MODEL_ONBOARDING.md](docs/MODEL_ONBOARDING.md)。

---

## 公开包包含什么 / 不包含什么

| 包含 | 不包含 |
|---|---|
| Python Runtime（`ela/`）、占位默认配置、安装/启停/升级/卸载脚本、`.cmd` 包装 | `llama-server.exe`、CUDA 工具链/运行时、NVIDIA 驱动 |
| 控制台资源、公开用户文档、中英文 README、许可证与声明 | GGUF/Qwen/Llama 模型权重、模型缓存 |
| Release `SHA256SUMS.txt` 与脱敏包清单 | API Key、环境转储、诊断数据、evidence、内部 QA/设计文档等非公开材料 |

公开包由干净白名单构建；原始内部归档不在本仓库，也不作为 Release 资产。

---

## 安全与隐私

- 本地优先：prompt、输出与模型数据留在本机；无遥测/分析/回传。
- 仅 loopback 绑定；可选单 API Key；请求记录不保存 prompt/响应文本；诊断不含 prompt 并脱敏 API Key。
- 不预置、不要求外部服务商凭据；sidecar 环境剥离 provider API Key 形态变量；诊断仅采集 `ELA_*`/本地路径白名单。
- 不要把 Runtime 暴露到公网；无 TLS/多用户/限速；配置备份与后端日志可能含本机路径/日志尾部。
- 部署前请阅读 [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md)。

---

## 卸载与数据保护

在安装目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1
```

- 卸载需要安装标记；默认删除程序文件/脚本/标记，**保留** `config\`、`logs\`、`runtime_data\`、`work\`、`backups\`。
- `-PurgeData` 才会清理配置/数据；**永不删除模型文件**，不跟随符号链接/junction。
- 安装器/升级器生成配置备份；升级保留配置并校验哈希。
- 建议先停止 Runtime 再卸载；无安装标记的源/解压目录会被拒绝卸载。

详见 [docs/INSTALLATION.md](docs/INSTALLATION.md)。

---

## 文档

| 文档 | 内容 |
|---|---|
| [docs/INSTALLATION.md](docs/INSTALLATION.md) | 安装、升级、卸载、Python/端口检查、数据保护 |
| [docs/MODEL_ONBOARDING.md](docs/MODEL_ONBOARDING.md) | GGUF probe/add/remove、模板、工具条件、已验证模型 |
| [docs/API_GUIDE.md](docs/API_GUIDE.md) | 接口、请求字段、流式、工具、取消、错误 |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | 配置项、profile/策略、准入、日志 |
| [docs/FAQ_AND_TROUBLESHOOTING.md](docs/FAQ_AND_TROUBLESHOOTING.md) | 常见错误、恢复、诊断、取消语义 |
| [docs/HARDWARE_COMPATIBILITY.md](docs/HARDWARE_COMPATIBILITY.md) | 已验证硬件/模型与未测组合 |
| [docs/PERFORMANCE_AND_LIMITATIONS.md](docs/PERFORMANCE_AND_LIMITATIONS.md) | 实测数据、条件、限制 |
| [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md) | 威胁模型、边界、隐私 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 运行时架构与组件 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 公开路线图与非目标 |
| [CHANGELOG.md](CHANGELOG.md) | 版本历史 |
| [LICENSE](LICENSE) / [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | 许可证与第三方声明 |

本仓库代码是 V1.0.0 公开基线。V1.1 改进（调度状态生命周期、PowerShell 编码、错误可行动化等）在独立工作区开发，**不属于本次发布**。

---

## 作者与联系

**Author: Lei Meng**  
**邮箱：[evangel2022@163.com](mailto:evangel2022@163.com)**

面向希望掌控、看清并诚实评估本地推理的 Windows 用户。欢迎通过邮件反馈问题、集成体验与模型兼容性结果——请勿在邮件中包含 API Key、prompt 或私人数据。安全问题请先私下联系作者。

如果 Easy LLM Accelerator 帮你节省了时间，欢迎点一个 GitHub Star，或分享你的硬件/模型实测结果，帮助确定后续路线图。

---

## 许可证

MIT License — 见 [LICENSE](LICENSE)。第三方组件与模型遵循各自许可；见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。本项目为独立项目，与 Ollama、llama.cpp、Qwen、Meta、NVIDIA 无隶属或背书关系。

*Easy LLM Accelerator 1.0.0 — 本地推理，诚实管理。*
