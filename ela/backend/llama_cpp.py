"""llama.cpp HTTP backend adapter (llama-server build bundled with Ollama).

The Runtime only talks to this adapter through the Backend contract. The
adapter owns its own sidecar process, binds to loopback, authenticates nothing
by default on loopback, and never touches the Ollama daemon or its frontend.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from ..errors import BackendError, BackendUnavailableError
from .base import Backend, BackendLoadResult, BackendLoadSpec

log = logging.getLogger("ela.backend.llama_cpp")

# Public 1.0.0-sanitized credential isolation: local inference never needs provider API credentials.
# Do not pass provider keys/tokens inherited from the user's environment to the llama.cpp sidecar.
_SENSITIVE_ENV_NAMES = {
    "DEEPSEEK_API_KEY", "NEWBOT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
    "AZURE_OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY",
    "MISTRAL_API_KEY", "OPENROUTER_API_KEY", "COHERE_API_KEY", "TOGETHER_API_KEY",
    "FIREWORKS_API_KEY", "PERPLEXITY_API_KEY",
}
_SENSITIVE_ENV_SUFFIXES = ("_API_KEY", "_SECRET", "_PASSWORD", "_TOKEN", "_PRIVATE_KEY")


def _backend_env(base: dict | None = None) -> dict:
    """Return a copy of the environment without external-provider credentials for the sidecar."""
    src = os.environ if base is None else base
    out = {}
    for key, value in src.items():
        upper = str(key).upper()
        if upper in _SENSITIVE_ENV_NAMES or upper.endswith(_SENSITIVE_ENV_SUFFIXES):
            continue
        out[key] = value
    return out


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _extract_log(text: str) -> dict[str, Any]:
    def first(pattern: str) -> str | None:
        m = re.search(pattern, text)
        return m.group(0) if m else None

    def number(pattern: str) -> float | None:
        m = re.search(pattern, text)
        if not m:
            return None
        try:
            return float(m.group(1))
        except (TypeError, ValueError):
            return None

    offloaded = first(r"offloaded \d+/\d+ layers to GPU")
    total_layers = None
    offloaded_layers = None
    if offloaded:
        m = re.search(r"offloaded (\d+)/(\d+) layers", offloaded)
        if m:
            offloaded_layers, total_layers = int(m.group(1)), int(m.group(2))
    cuda_model = number(r"CUDA0 model buffer size =\s*([\d.]+) MiB")
    cpu_mapped = number(r"CPU_Mapped model buffer size =\s*([\d.]+) MiB")
    kv = number(r"CUDA0 KV buffer size =\s*([\d.]+) MiB")
    compute = number(r"CUDA0 compute buffer size =\s*([\d.]+) MiB")
    host_compute = number(r"CUDA_Host compute buffer size =\s*([\d.]+) MiB")
    host_output = number(r"CUDA_Host  output buffer size =\s*([\d.]+) MiB")
    actual_n_ctx = None
    m = re.search(r"n_ctx_seq\s*=\s*(\d+)", text)
    if m:
        actual_n_ctx = int(m.group(1))
    n_layer = None
    m = re.search(r"print_info: n_layer\s*=\s*(\d+)", text)
    if m:
        n_layer = int(m.group(1))
    arch = None
    m = re.search(r"print_info: arch\s*=\s*(\S+)", text)
    if m:
        arch = m.group(1)
    fit_lines = [line for line in text.splitlines() if "common_params_fit" in line or "common_fit_params" in line]
    gpu_layers_requested = None
    m = re.search(r"n_gpu_layers\s*=\s*(\S+)", text)
    if m:
        gpu_layers_requested = m.group(1)
    return {
        "offloaded_layers_line": offloaded,
        "offloaded_layers": offloaded_layers,
        "total_layers": total_layers,
        "cuda_model_buffer_mib": cuda_model,
        "cpu_mapped_buffer_mib": cpu_mapped,
        "kv_cache_mib": kv,
        "cuda_compute_buffer_mib": compute,
        "host_compute_buffer_mib": host_compute,
        "host_output_buffer_mib": host_output,
        "actual_n_ctx_from_log": actual_n_ctx,
        "n_layer_from_log": n_layer,
        "architecture_from_log": arch,
        "fit_lines": fit_lines[-4:],
        "flash_attn_enabled": "flash_attn            = enabled" in text or "flash_attn = enabled" in text or "flash_attn            = on" in text,
        "gpu_layers_requested": gpu_layers_requested,
    }


class LlamaCppBackend(Backend):
    name = "llama_cpp"

    def __init__(self, *, server_exe: str, cuda_dir: str | None = None, log_dir: str | Path,
                 max_health_attempts: int = 300):
        self.server_exe = Path(server_exe).resolve()
        self.cuda_dir = Path(cuda_dir).resolve() if cuda_dir else None
        self.log_dir = Path(log_dir)
        self.max_health_attempts = max_health_attempts
        self._client: httpx.AsyncClient | None = None
        self._proc: subprocess.Popen | None = None
        self._console_file = None
        self._spec: BackendLoadSpec | None = None
        self._base_url: str | None = None
        self._log_path: str | None = None
        self._console_path: str | None = None
        self._started = False
        self._job: int | None = None

    async def start(self) -> None:
        if self._started:
            return
        if not self.server_exe.is_file():
            raise BackendError(f"llama-server executable not found: {self.server_exe}")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._client = httpx.AsyncClient(trust_env=False, limits=httpx.Limits(max_connections=4, max_keepalive_connections=2))
        self._started = True

    async def stop(self) -> None:
        await self.unload()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._started = False

    async def health(self) -> dict[str, Any]:
        proc = self._proc
        if not self._started or proc is None:
            return {"status": "unloaded", "backend": self.name, "loaded_model": None,
                    "pid": None, "process_alive": False}
        alive = proc.poll() is None
        status = "error"
        detail = None
        if alive and self._base_url and self._client is not None:
            try:
                r = await self._client.get(f"{self._base_url}/health", timeout=2.0)
                data = r.json() if r.status_code == 200 else {}
                st = data.get("status")
                status = "ok" if st == "ok" else ("loading" if st == "loading" else "error")
            except Exception as exc:  # noqa: BLE001
                detail = f"{type(exc).__name__}: {exc}"
        elif not alive:
            status = "error"
            detail = f"backend process exited with code {proc.returncode}"
        return {"status": status, "backend": self.name, "loaded_model": self.loaded_model_id,
                "pid": proc.pid if alive else None, "process_alive": alive, "detail": detail}

    @property
    def loaded_model_id(self) -> str | None:
        return self._spec.model_id if self._spec is not None else None

    @property
    def backend_pid(self) -> int | None:
        return self._proc.pid if self._proc is not None and self._proc.poll() is None else None

    def _command(self, spec: BackendLoadSpec, port: int, log_path: Path) -> list[str]:
        args: list[str] = [
            str(self.server_exe),
            "-m", spec.model_path,
            "-c", str(spec.n_ctx),
            "-ngl", str(spec.ngl),
            "-b", str(spec.batch_size),
            "-ub", str(spec.ubatch_size),
            "-t", str(spec.threads),
            "-tb", str(spec.threads_batch),
            "--flash-attn", str(spec.flash_attn),
            "-np", "1",
            "--no-webui",
            "--host", "127.0.0.1",
            "--port", str(port),
            "--metrics",
            "--fit", str(spec.fit),
            "--cache-ram", str(int(spec.cache_ram_mib if spec.cache_prompt else 0)),
            "--cache-prompt" if spec.cache_prompt else "--no-cache-prompt",
            "--log-verbosity", "4",
            "--log-colors", "off",
            "--log-file", str(log_path),
        ]
        if str(spec.fit) == "on":
            args += ["--fit-target", str(int(spec.fit_target_mib))]
        if spec.cache_type_k:
            args += ["--cache-type-k", str(spec.cache_type_k)]
        if spec.cache_type_v:
            args += ["--cache-type-v", str(spec.cache_type_v)]
        if spec.chat_template_file:
            args += ["--chat-template-file", str(spec.chat_template_file)]
        args += list(spec.extra_args or [])
        return args

    async def load(self, spec: BackendLoadSpec) -> BackendLoadResult:
        if not self._started:
            await self.start()
        t0 = time.perf_counter()
        await self.unload()
        assert self._client is not None
        model_path = Path(spec.model_path)
        if not model_path.is_file():
            return BackendLoadResult(False, spec.model_id, 0.0, "", error=f"model file not found: {model_path}")
        port = _free_port()
        self._base_url = f"http://127.0.0.1:{port}"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", spec.model_id)
        log_path = self.log_dir / f"backend_{safe_id}_{stamp}_{port}.log"
        console_path = self.log_dir / f"backend_{safe_id}_{stamp}_{port}.console.log"
        command = self._command(spec, port, log_path)
        launch_path = self.log_dir / f"backend_{safe_id}_{stamp}_{port}.launch.json"
        launch_path.write_text(json.dumps({
            "model_id": spec.model_id, "profile": spec.profile, "port": port,
            "command": command, "cwd": str(self.cuda_dir), "started_at": time.time(),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        env = _backend_env()
        path_parts = []
        if self.cuda_dir and self.cuda_dir.is_dir():
            path_parts.append(str(self.cuda_dir))
        path_parts.append(str(self.server_exe.parent))
        env["PATH"] = ";".join(path_parts) + ";" + env.get("PATH", "")
        cwd = str(self.cuda_dir) if self.cuda_dir and self.cuda_dir.is_dir() else str(self.server_exe.parent)
        self._log_path = str(log_path)
        self._console_path = str(console_path)
        console = open(console_path, "wb")
        try:
            proc = subprocess.Popen(
                command, cwd=cwd, env=env, stdout=console, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
            )
        except Exception as exc:  # noqa: BLE001
            console.close()
            return BackendLoadResult(False, spec.model_id, time.perf_counter() - t0, self._base_url,
                                     log_path=str(log_path), console_path=str(console_path), command=command,
                                     error=f"spawn failed: {type(exc).__name__}: {exc}")
        self._proc = proc
        try:
            from ..winjob import create_kill_on_close_job
            self._job = create_kill_on_close_job(proc)
            if self._job is None:
                log.warning("sidecar job-object guard unavailable; normal terminate/taskkill cleanup still applies")
        except Exception:  # noqa: BLE001
            self._job = None
        self._console_file = console
        healthy = False
        last_health = None
        deadline = time.monotonic() + spec.startup_timeout_s
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                r = await self._client.get(f"{self._base_url}/health", timeout=1.5)
                if r.status_code == 200:
                    data = r.json()
                    last_health = data.get("status")
                    if last_health == "ok":
                        healthy = True
                        break
            except Exception as exc:  # noqa: BLE001
                last_health = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(0.4)
        startup_s = time.perf_counter() - t0
        if not healthy:
            exit_code = proc.poll()
            await self._terminate_process()
            self._close_console()
            tail = self._read_tail(log_path)
            return BackendLoadResult(
                False, spec.model_id, startup_s, self._base_url,
                log_path=str(log_path), console_path=str(console_path), command=command,
                error=f"backend did not become healthy in {spec.startup_timeout_s:.0f}s "
                      f"(exit={exit_code}, last_health={last_health}); log_tail={tail[-1200:]}",
            )
        # Healthy: collect props and log evidence.
        try:
            props_r = await self._client.get(f"{self._base_url}/props", timeout=10.0)
            props = props_r.json() if props_r.status_code == 200 else {}
        except Exception:  # noqa: BLE001
            props = {}
        # Give the log a moment to flush.
        await asyncio.sleep(0.15)
        text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        offload = _extract_log(text)
        actual_n_ctx = None
        try:
            actual_n_ctx = int((props.get("default_generation_settings") or {}).get("n_ctx"))
        except (TypeError, ValueError):
            actual_n_ctx = offload.get("actual_n_ctx_from_log") or spec.n_ctx
        self._spec = spec
        buffers = {
            "cuda_model_mib": offload.get("cuda_model_buffer_mib"),
            "cpu_mapped_mib": offload.get("cpu_mapped_buffer_mib"),
            "kv_mib": offload.get("kv_cache_mib"),
            "cuda_compute_mib": offload.get("cuda_compute_buffer_mib"),
            "host_compute_mib": offload.get("host_compute_buffer_mib"),
            "host_output_mib": offload.get("host_output_buffer_mib"),
        }
        return BackendLoadResult(
            True, spec.model_id, startup_s, self._base_url, pid=proc.pid, n_ctx=actual_n_ctx,
            offload=offload, buffers=buffers, props=props,
            log_path=str(log_path), console_path=str(console_path), command=command,
        )

    async def _terminate_process(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            for _ in range(30):
                if proc.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            if proc.poll() is None:
                await asyncio.to_thread(
                    subprocess.run, ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                try:
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    pass
        self._proc = None
        try:
            from ..winjob import close_job
            close_job(self._job)
        except Exception:  # noqa: BLE001
            pass
        self._job = None

    def _close_console(self) -> None:
        if self._console_file is not None:
            try:
                self._console_file.close()
            except Exception:  # noqa: BLE001
                pass
            self._console_file = None

    async def unload(self) -> None:
        await self._terminate_process()
        self._close_console()
        self._spec = None
        self._base_url = None
        self._log_path = None
        self._console_path = None

    @staticmethod
    def _read_tail(path: Path, n_chars: int = 4000) -> str:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            return text[-n_chars:]
        except Exception:  # noqa: BLE001
            return ""

    def _require_loaded(self) -> None:
        if self._spec is None or self._params is None or self._base_url is None or self._client is None:
            raise BackendUnavailableError("llama.cpp backend has no loaded model")
        if self._proc is None or self._proc.poll() is not None:
            raise BackendUnavailableError(
                f"llama.cpp backend process is not alive (exit={self._proc.returncode if self._proc else 'none'})",
                details={"backend_pid": self._proc.pid if self._proc else None},
            )

    @property
    def _params(self) -> Any:
        return self._spec

    async def props(self) -> dict[str, Any]:
        self._require_loaded()
        assert self._client is not None and self._base_url is not None
        r = await self._client.get(f"{self._base_url}/props", timeout=10.0)
        if r.status_code != 200:
            raise BackendError(f"backend /props HTTP {r.status_code}: {r.text[:500]}")
        return r.json()

    async def tokenize(self, text: str, add_special: bool = False) -> list[int]:
        self._require_loaded()
        assert self._client is not None and self._base_url is not None
        r = await self._client.post(f"{self._base_url}/tokenize", json={"content": text, "add_special": bool(add_special)}, timeout=30.0)
        if r.status_code != 200:
            raise BackendError(f"backend /tokenize HTTP {r.status_code}: {r.text[:500]}")
        return list(r.json().get("tokens", []))

    async def detokenize(self, tokens: list[int]) -> str:
        self._require_loaded()
        assert self._client is not None and self._base_url is not None
        r = await self._client.post(f"{self._base_url}/detokenize", json={"tokens": tokens}, timeout=30.0)
        if r.status_code != 200:
            raise BackendError(f"backend /detokenize HTTP {r.status_code}: {r.text[:500]}")
        return str(r.json().get("content", ""))

    async def apply_template(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                             add_generation_prompt: bool = True) -> str:
        self._require_loaded()
        assert self._client is not None and self._base_url is not None
        payload: dict[str, Any] = {"messages": messages, "add_generation_prompt": bool(add_generation_prompt)}
        if tools is not None:
            payload["tools"] = tools
        r = await self._client.post(f"{self._base_url}/apply-template", json=payload, timeout=30.0)
        if r.status_code != 200:
            raise BackendError(f"backend /apply-template HTTP {r.status_code}: {r.text[:500]}",
                               details={"backend_status": r.status_code})
        return str(r.json().get("prompt", ""))

    @staticmethod
    def _error_from_response(r: httpx.Response, body: str) -> BackendError:
        message = body[:1000]
        try:
            j = json.loads(body)
            if isinstance(j, dict) and isinstance(j.get("error"), dict):
                message = str(j["error"].get("message") or message)
            elif isinstance(j, str):
                message = j
        except Exception:  # noqa: BLE001
            pass
        return BackendError(f"llama.cpp backend HTTP {r.status_code}: {message}",
                            details={"backend_status": r.status_code, "backend_body": body[:2000]})

    async def _post(self, path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        self._require_loaded()
        assert self._client is not None and self._base_url is not None
        try:
            r = await self._client.post(f"{self._base_url}{path}", json=payload,
                                        timeout=httpx.Timeout(timeout, connect=5.0, write=60.0, pool=5.0))
        except httpx.TimeoutException as exc:
            raise BackendError(f"backend {path} timed out after {timeout:.0f}s") from exc
        except httpx.HTTPError as exc:
            raise BackendUnavailableError(f"backend {path} transport error: {type(exc).__name__}: {exc}") from exc
        if r.status_code != 200:
            raise self._error_from_response(r, r.text)
        return r.json()

    async def chat(self, payload: dict[str, Any], *, timeout: float = 600.0) -> dict[str, Any]:
        return await self._post("/v1/chat/completions", payload, timeout)

    async def completion(self, payload: dict[str, Any], *, timeout: float = 600.0) -> dict[str, Any]:
        return await self._post("/completion", payload, timeout)

    async def _stream_sse(self, path: str, payload: dict[str, Any], timeout: float) -> AsyncIterator[dict[str, Any]]:
        self._require_loaded()
        assert self._client is not None and self._base_url is not None
        try:
            async with self._client.stream("POST", f"{self._base_url}{path}", json=payload,
                                           timeout=httpx.Timeout(timeout, connect=5.0, write=60.0, pool=5.0)) as r:
                if r.status_code != 200:
                    body = (await r.aread()).decode("utf-8", "replace")
                    raise self._error_from_response(r, body)
                async for line in r.aiter_lines():
                    if not line:
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("data:"):
                        data = line[5:].strip()
                    else:
                        data = line.strip()
                    if not data:
                        continue
                    if data == "[DONE]":
                        break
                    try:
                        ev = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    yield ev
        except (BackendError, BackendUnavailableError):
            raise
        except httpx.TimeoutException as exc:
            raise BackendError(f"backend {path} stream timed out after {timeout:.0f}s") from exc
        except httpx.HTTPError as exc:
            raise BackendUnavailableError(f"backend {path} stream transport error: {type(exc).__name__}: {exc}") from exc

    async def stream_chat(self, payload: dict[str, Any], *, timeout: float = 600.0) -> AsyncIterator[dict[str, Any]]:
        async for ev in self._stream_sse("/v1/chat/completions", payload, timeout):
            yield ev

    async def stream_completion(self, payload: dict[str, Any], *, timeout: float = 600.0) -> AsyncIterator[dict[str, Any]]:
        async for ev in self._stream_sse("/completion", payload, timeout):
            yield ev
