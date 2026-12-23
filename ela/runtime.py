"""Easy LLM Accelerator Runtime: lifecycle, admission, scheduling, API orchestration."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import re
import shutil
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from . import __version__
from .backend import Backend, LlamaCppBackend, MockBackend
from .backend.base import BackendLoadResult, BackendLoadSpec
from .config import Config
from .errors import (
    BackendError, BackendUnavailableError, ContextLengthExceededError, ElaError,
    InsufficientVRAMError, InvalidRequestError, ModelLoadError, ModelNotFoundError,
    RequestCancelledError, ServiceBusyError,
)
from .models import ModelInfo, ModelRegistry
from .optimizer import SUPPORTED_STRATEGIES, PlanDecision, choose_profile
from .resources import ResourceMonitor, system_memory
from .scheduler import RequestScheduler, Ticket

log = logging.getLogger("ela.runtime")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{5,63}$")


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:24]}"


def validate_request_id(value: str | None) -> str | None:
    """Validate an optional client-supplied request id (used for early lookup/cancel)."""
    if value is None:
        return None
    s = str(value).strip()
    if not REQUEST_ID_RE.match(s):
        raise InvalidRequestError(
            "X-Request-Id must match ^[A-Za-z0-9][A-Za-z0-9._-]{5,63}$",
            code="invalid_request_id", details={"param": "X-Request-Id"})
    return s


def _rotate_if_needed(path: Path, max_bytes: int, backups: int) -> None:
    """Simple size-based rotation for JSONL logs (best effort; never raises)."""
    try:
        if max_bytes <= 0 or backups <= 0 or not path.is_file() or path.stat().st_size < max_bytes:
            return
        for i in range(backups, 0, -1):
            src = path if i == 1 else path.with_name(f"{path.name}.{i - 1}")
            dst = path.with_name(f"{path.name}.{i}")
            if dst.exists():
                dst.unlink()
            if src.exists():
                os.replace(src, dst)
    except OSError:
        return


def resolve_backend_paths(config: Config) -> tuple[str, str | None]:
    """Resolve llama-server and its CUDA directory without touching system config."""
    configured = config.backend.llama_server
    candidates: list[Path] = []
    if configured != "auto":
        candidates.append(Path(configured))
    else:
        env_exe = os.environ.get("ELA_LLAMA_SERVER")
        if env_exe:
            candidates.append(Path(env_exe))
        which = shutil.which("llama-server") or shutil.which("llama-server.exe")
        if which:
            candidates.append(Path(which))
        local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        candidates += [
            local / "Programs" / "Ollama" / "lib" / "ollama" / "llama-server.exe",
            config.root / "vendor" / "llama.cpp" / "llama-server.exe",
            config.root / "vendor" / "llama" / "llama-server.exe",
        ]
    exe = next((p for p in candidates if p.is_file()), None)
    if exe is None:
        raise BackendUnavailableError(
            "llama-server executable not found; set backend.llama_server in config or ELA_LLAMA_SERVER. "
            f"Tried: {', '.join(str(x) for x in candidates)}")
    cuda = config.backend.cuda_dir
    if cuda == "auto":
        guess = exe.parent / "cuda_v13"
        cuda_path = str(guess) if guess.is_dir() else None
    else:
        cuda_path = str(Path(cuda))
    return str(exe), cuda_path


def create_backend(config: Config) -> Backend:
    if config.backend.type == "mock":
        return MockBackend()
    if config.backend.type != "llama_cpp":
        raise InvalidRequestError(f"unsupported backend type: {config.backend.type!r}")
    exe, cuda = resolve_backend_paths(config)
    return LlamaCppBackend(server_exe=exe, cuda_dir=cuda, log_dir=config.runtime.log_dir / "backend")


@dataclass
class RequestRecord:
    id: str
    endpoint: str
    model: str | None
    stream: bool
    status: str = "new"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    strategy: str | None = None
    n_ctx: int | None = None
    queue_ms: float | None = None
    latency_ms: float | None = None
    ttft_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cache_n: int | None = None
    prompt_tps: float | None = None
    decode_tps: float | None = None
    error: str | None = None
    cancel_requested: bool = False
    ticket: Ticket | None = field(default=None, repr=False)
    _queue_position: int | None = None

    def to_dict(self) -> dict[str, Any]:
        keys = ("id", "endpoint", "model", "stream", "status", "created_at", "started_at",
                "finished_at", "strategy", "n_ctx", "queue_ms", "latency_ms", "ttft_ms",
                "prompt_tokens", "completion_tokens", "cache_n", "prompt_tps", "decode_tps",
                "error", "cancel_requested")
        out = {k: getattr(self, k) for k in keys}
        if self.ticket is not None:
            out["scheduler_state"] = self.ticket.state
            out["queue_position"] = self._queue_position
        return out


@dataclass
class StreamHandle:
    request_id: str
    ticket: Ticket
    endpoint: str
    model: str
    payload: dict[str, Any]
    prompt_tokens: int
    max_tokens: int
    include_usage: bool
    strategy: str
    n_ctx: int
    headers: dict[str, str]


class Runtime:
    def __init__(self, config: Config, *, backend: Backend | None = None,
                 registry: ModelRegistry | None = None, monitor: ResourceMonitor | None = None):
        self.config = config
        self.registry = registry or ModelRegistry(config)
        self.backend = backend or create_backend(config)
        self.monitor = monitor or ResourceMonitor(interval=config.runtime.monitor_interval_seconds)
        self.scheduler = RequestScheduler(max_queue=config.runtime.max_queue,
                                          queue_timeout_s=config.runtime.queue_timeout_seconds)
        self.state = "stopped"
        self.started_at: float | None = None
        self.stopped_at: float | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._idle_task: asyncio.Task | None = None
        self._shutdown_event = asyncio.Event()
        self._requests: dict[str, RequestRecord] = {}
        self._last_activity = time.time()
        self._loaded_decision: PlanDecision | None = None
        self._load_result: BackendLoadResult | None = None
        self._last_load_info: dict[str, Any] | None = None
        self._loaded_at: float | None = None
        self._loaded_n_ctx: int | None = None
        self._last_unload: dict[str, Any] | None = None
        self._startup_warning: str | None = None
        self._backend_error: str | None = None
        self.stats: dict[str, Any] = {
            "startups": 0, "loads": 0, "load_failures": 0, "unloads": 0, "idle_unloads": 0,
            "requests_total": 0, "requests_completed": 0, "requests_failed": 0,
            "requests_cancelled": 0, "requests_rejected": 0,
            "prompt_tokens_total": 0, "completion_tokens_total": 0,
        }
        self._req_log_lock = asyncio.Lock()
        self._obs_lock = asyncio.Lock()
        config.runtime.data_dir.mkdir(parents=True, exist_ok=True)
        config.runtime.log_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self.state in ("ready", "idle", "degraded"):
            return
        self.state = "starting"
        self.started_at = time.time()
        self._shutdown_event.clear()
        await self.backend.start()
        self.monitor.start()
        self._idle_task = asyncio.create_task(self._idle_watcher(), name="ela-idle-watcher")
        self.stats["startups"] += 1
        if self.config.runtime.preload_model:
            mid = self.registry.default_id()
            if mid:
                try:
                    await self.ensure_loaded(mid, None)
                except Exception as exc:  # noqa: BLE001
                    self._startup_warning = f"preload failed: {type(exc).__name__}: {exc}"
                    log.warning(self._startup_warning)
        self.state = "ready" if self.backend.loaded_model_id else "idle"
        log.info("runtime started: state=%s backend=%s", self.state, self.backend.name)

    async def stop(self) -> None:
        if self.state == "stopped":
            return
        self.state = "stopping"
        if self._idle_task:
            self._idle_task.cancel()
            try:
                await self._idle_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._idle_task = None
        try:
            await self.unload(reason="shutdown")
        except Exception as exc:  # noqa: BLE001
            log.warning("unload during shutdown failed: %s", exc)
        self.monitor.stop()
        try:
            await self.backend.stop()
        except Exception as exc:  # noqa: BLE001
            log.warning("backend stop failed: %s", exc)
        self.state = "stopped"
        self.stopped_at = time.time()
        self._shutdown_event.set()
        self.monitor.nvml.close()
        log.info("runtime stopped")

    def request_shutdown(self) -> None:
        self._shutdown_event.set()

    @property
    def shutdown_event(self) -> asyncio.Event:
        return self._shutdown_event

    async def wait_for_shutdown(self) -> None:
        await self._shutdown_event.wait()

    async def _idle_watcher(self) -> None:
        try:
            while True:
                idle_s = self.config.runtime.idle_unload_seconds
                await asyncio.sleep(max(0.5, min(5.0, idle_s / 2 if idle_s > 0 else 1.0)))
                if idle_s <= 0:
                    continue
                if self.backend.loaded_model_id is None:
                    continue
                if self.scheduler._active is not None or self.scheduler._queue:
                    continue
                if time.time() - self._last_activity < idle_s:
                    continue
                async with self._lifecycle_lock:
                    if (self.backend.loaded_model_id is not None and self.scheduler._active is None
                            and not self.scheduler._queue and time.time() - self._last_activity >= idle_s):
                        log.info("idle unload triggered after %.1fs", time.time() - self._last_activity)
                        try:
                            await self._unload_locked(reason="idle_timeout")
                            self.stats["idle_unloads"] += 1
                        except Exception as exc:  # noqa: BLE001
                            log.warning("idle unload failed: %s", exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("idle watcher crashed: %s", exc)

    # ------------------------------------------------------------------ model lifecycle
    @property
    def loaded_model_id(self) -> str | None:
        return self.backend.loaded_model_id

    @property
    def loaded_strategy(self) -> str | None:
        return self._loaded_decision.strategy if self._loaded_decision else None

    @property
    def n_ctx(self) -> int | None:
        return self._loaded_n_ctx

    async def _backend_is_healthy(self) -> tuple[bool, str]:
        try:
            h = await self.backend.health()
            return h.get("status") == "ok", str(h.get("status"))
        except Exception as exc:  # noqa: BLE001
            return False, f"{type(exc).__name__}: {exc}"

    async def _unload_locked(self, reason: str = "manual") -> dict[str, Any] | None:
        if self.backend.loaded_model_id is None and self._load_result is None:
            return None
        old_model = self.backend.loaded_model_id
        old_pid = self.backend.backend_pid
        self.state = "unloading"
        t0 = time.time()
        await self.backend.unload()
        self.monitor.set_backend_pid(None)
        self._loaded_decision = None
        self._load_result = None
        self._loaded_n_ctx = None
        self._loaded_at = None
        self.stats["unloads"] += 1
        self.state = "idle"
        result = {
            "unloaded": True, "model": old_model, "reason": reason,
            "elapsed_s": round(time.time() - t0, 3), "old_pid": old_pid,
            "gpu_after": self.monitor.gpu_now(),
        }
        self._last_unload = result
        self._append_event({"event": "unload", **result, "ts": time.time()})
        log.info("unloaded model=%s reason=%s elapsed=%.2fs", old_model, reason, time.time() - t0)
        return result

    async def unload(self, *, reason: str = "manual") -> dict[str, Any] | None:
        async with self._lifecycle_lock:
            return await self._unload_locked(reason=reason)

    async def ensure_loaded(self, model_id: str, strategy_override: str | None = None) -> PlanDecision:
        info = self.registry.require(model_id)
        requested = (strategy_override or self.config.runtime.default_strategy or "auto").strip().lower()
        if requested not in SUPPORTED_STRATEGIES:
            raise InvalidRequestError(
                f"unsupported strategy {requested!r}; allowed: {sorted(SUPPORTED_STRATEGIES)}",
                code="unsupported_strategy",
                details={"param": "X-ELA-Strategy", "allowed": sorted(SUPPORTED_STRATEGIES)})
        async with self._lifecycle_lock:
            current = self.backend.loaded_model_id
            if current == model_id and self._loaded_decision is not None:
                healthy, status = await self._backend_is_healthy()
                loaded_strategy = self._loaded_decision.strategy
                if requested == "auto":
                    # Once an explicit-only profile was used, a subsequent auto request
                    # returns to the resource-aware policy. Auto-compatible GPU profiles
                    # stay resident to avoid reload churn.
                    explicit_change = loaded_strategy in ("max_perf", "cpu_only", "long_context", "long_context_q8", "hybrid")
                else:
                    explicit_change = requested != loaded_strategy
                if healthy and not explicit_change:
                    self._last_activity = time.time()
                    return self._loaded_decision
                log.warning("backend unhealthy or strategy change (healthy=%s status=%s, override=%s); reloading",
                            healthy, status, strategy_override)
                await self._unload_locked(reason="health_recovery" if not healthy else "profile_change")
            elif current is not None:
                await self._unload_locked(reason="model_switch")
            self.state = "loading"
            gpu = self.monitor.gpu_now()
            free = gpu.get("free_mib") if gpu.get("available") else None
            mem = self.monitor.latest.get("system_ram") or system_memory() or {}
            ram_avail = mem.get("available_mib") if mem else None
            try:
                decision = choose_profile(info, self.config, gpu_free_mib=free, ram_available_mib=ram_avail,
                                          strategy_request=requested)
            except Exception:
                self.state = "idle" if self.backend.loaded_model_id is None else "ready"
                raise
            prof = self.config.profile(decision.profile_name)
            template = info.config.chat_template_file
            template_path = str(self.config.resolve_path(template)) if template else None
            spec = BackendLoadSpec(
                model_id=model_id, model_path=info.path, model_architecture=info.architecture,
                profile=decision.profile_name, n_ctx=decision.n_ctx,
                ngl=prof.get("ngl", "all"), fit=str(prof.get("fit", "off")),
                fit_target_mib=int(prof.get("fit_target_mib", 256)),
                batch_size=int(prof.get("batch_size", 512)), ubatch_size=int(prof.get("ubatch_size", 512)),
                threads=int(prof.get("threads", 10)), threads_batch=int(prof.get("threads_batch", 10)),
                cache_prompt=bool(prof.get("cache_prompt", True)), cache_ram_mib=int(prof.get("cache_ram_mib", 1024)),
                flash_attn=str(prof.get("flash_attn", "on")),
                cache_type_k=prof.get("cache_type_k"), cache_type_v=prof.get("cache_type_v"),
                chat_template_file=template_path,
                extra_args=list(self.config.backend.extra_args or []),
                startup_timeout_s=self.config.runtime.backend_startup_timeout_seconds,
                log_dir=str(self.config.runtime.log_dir / "backend"),
            )
            before_gpu = gpu
            try:
                result = await self.backend.load(spec)
            except Exception as exc:
                self.stats["load_failures"] += 1
                self.state = "error"
                self._backend_error = f"{type(exc).__name__}: {exc}"
                self._append_event({"event": "load_exception", "model": model_id, "strategy": decision.strategy,
                                    "error": self._backend_error, "ts": time.time()})
                try:
                    await self.backend.unload()
                except Exception:  # noqa: BLE001
                    pass
                raise ModelLoadError(f"failed to load model {model_id}: {self._backend_error}",
                                     details={"model": model_id, "strategy": decision.strategy}) from exc
            if not result.loaded:
                self.stats["load_failures"] += 1
                self.state = "error"
                self._backend_error = result.error
                self._append_event({"event": "load_failed", "model": model_id, "strategy": decision.strategy,
                                    "error": result.error, "ts": time.time()})
                try:
                    await self.backend.unload()
                except Exception:  # noqa: BLE001
                    pass
                raise ModelLoadError(
                    f"failed to load model {model_id}: {result.error}",
                    details={"model": model_id, "strategy": decision.strategy, "profile": decision.profile_name,
                             "log_path": result.log_path, "startup_s": result.startup_s},
                )
            after_gpu = self.monitor.gpu_now()
            self._loaded_decision = decision
            self._load_result = result
            self._last_load_info = None
            self._loaded_at = time.time()
            self._last_activity = time.time()
            self._loaded_n_ctx = int(result.n_ctx or decision.n_ctx)
            self._backend_error = None
            self.monitor.set_backend_pid(result.pid)
            self.monitor.reset_peaks()
            self.stats["loads"] += 1
            self.state = "ready"
            actual_delta = None
            if after_gpu.get("available") and before_gpu.get("available"):
                actual_delta = round(after_gpu["used_mib"] - before_gpu["used_mib"], 2)
            load_info = {
                "model": model_id, "profile": decision.profile_name, "strategy": decision.strategy,
                "requested_n_ctx": decision.n_ctx, "actual_n_ctx": self._loaded_n_ctx,
                "startup_s": round(result.startup_s, 3), "pid": result.pid,
                "gpu_used_before_mib": before_gpu.get("used_mib"),
                "gpu_used_after_mib": after_gpu.get("used_mib"),
                "gpu_free_after_mib": after_gpu.get("free_mib"),
                "actual_gpu_delta_mib": actual_delta,
                "offload": result.offload, "buffers": result.buffers,
                "cache_prompt": spec.cache_prompt, "cache_ram_mib": spec.cache_ram_mib,
                "fit": spec.fit, "fit_target_mib": spec.fit_target_mib,
                "threads": spec.threads, "batch_size": spec.batch_size, "ubatch_size": spec.ubatch_size,
                "cache_type_k": spec.cache_type_k, "cache_type_v": spec.cache_type_v,
                "log_path": result.log_path, "command": result.command,
                "decision_reason": decision.reason,
            }
            self._append_event({"event": "loaded", **load_info, "ts": time.time()})
            self._last_load_info = load_info
            await self._record_observation(load_info)
            log.info("loaded model=%s strategy=%s n_ctx=%s offload=%s startup=%.2fs", model_id,
                     decision.strategy, self._loaded_n_ctx,
                     result.offload.get("offloaded_layers_line"), result.startup_s)
            return decision

    async def _record_observation(self, load_info: dict[str, Any]) -> None:
        path = self.config.runtime.data_dir / "model_observations.json"
        async with self._obs_lock:
            try:
                data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"observations": []}
            except Exception:  # noqa: BLE001
                data = {"observations": []}
            obs = dict(load_info)
            obs["observed_at"] = time.time()
            data.setdefault("observations", []).append(obs)
            data["observations"] = data["observations"][-200:]
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)

    def _append_event(self, event: dict[str, Any]) -> None:
        try:
            path = self.config.runtime.log_dir / "runtime_events.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed(path, self.config.server.log_max_bytes, self.config.server.log_backup_count)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            log.warning("could not write runtime event: %s", exc)

    # ------------------------------------------------------------------ request preflight
    def _claim_request_id(self, request_id: str | None) -> str:
        rid = validate_request_id(request_id) or _new_id("req")
        if rid in self._requests:
            raise InvalidRequestError(
                f"request id already exists: {rid}", code="request_id_conflict", http_status=409,
                details={"param": "X-Request-Id", "request_id": rid})
        return rid

    def _select_model(self, requested: str | None) -> ModelInfo:
        model_id = requested or self.registry.default_id()
        if not model_id:
            raise InvalidRequestError("no model specified and no default model is configured", details={"param": "model"})
        info = self.registry.require(model_id)
        if not info.available:
            raise ModelNotFoundError(f"model {model_id!r} is configured but unavailable: {info.probe_error}",
                                     details={"param": "model", "model": model_id})
        return info

    async def _preflight_chat(self, req: dict[str, Any]) -> tuple[int, int]:
        info = self.registry.require(self._select_model(req.get("model")).id)
        n_ctx = self._loaded_n_ctx or self.config.profile(self.loaded_strategy or "full_gpu").get("n_ctx", 4096)
        prompt = await self.backend.apply_template(req["messages"], req.get("tools"), add_generation_prompt=True)
        prompt_tokens = len(await self.backend.tokenize(prompt, add_special=False))
        requested = req.get("max_tokens")
        explicitly_set = requested is not None
        if requested is None:
            requested = info.config.default_max_tokens
        try:
            max_tokens = int(requested)
        except (TypeError, ValueError) as exc:
            raise InvalidRequestError("max_tokens must be an integer", details={"param": "max_tokens"}) from exc
        if max_tokens < 0:
            raise InvalidRequestError("max_tokens must be non-negative", details={"param": "max_tokens"})
        reserve = 8
        available = max(0, int(n_ctx) - prompt_tokens - reserve)
        if max_tokens > available:
            if not explicitly_set:
                max_tokens = available
            else:
                raise ContextLengthExceededError(
                    f"prompt ({prompt_tokens} tokens) + max_tokens ({max_tokens}) exceeds context {n_ctx} (reserve {reserve})",
                    details={"prompt_tokens": prompt_tokens, "max_tokens": max_tokens, "n_ctx": n_ctx,
                             "available_for_generation": available})
        if max_tokens <= 0:
            raise ContextLengthExceededError(
                f"prompt ({prompt_tokens} tokens) leaves no room for generation in n_ctx={n_ctx}",
                details={"prompt_tokens": prompt_tokens, "n_ctx": n_ctx})
        return prompt_tokens, max_tokens

    async def _preflight_completion(self, req: dict[str, Any]) -> tuple[int, int]:
        info = self.registry.require(self._select_model(req.get("model")).id)
        n_ctx = self._loaded_n_ctx or self.config.profile(self.loaded_strategy or "full_gpu").get("n_ctx", 4096)
        prompt_tokens = len(await self.backend.tokenize(str(req.get("prompt") or ""), add_special=False))
        requested = req.get("max_tokens")
        explicitly_set = requested is not None
        if requested is None:
            requested = info.config.default_max_tokens
        try:
            max_tokens = int(requested)
        except (TypeError, ValueError) as exc:
            raise InvalidRequestError("max_tokens must be an integer", details={"param": "max_tokens"}) from exc
        if max_tokens < 0:
            raise InvalidRequestError("max_tokens must be non-negative", details={"param": "max_tokens"})
        reserve = 8
        available = max(0, int(n_ctx) - prompt_tokens - reserve)
        if max_tokens > available:
            if not explicitly_set:
                max_tokens = available
            else:
                raise ContextLengthExceededError(
                    f"prompt ({prompt_tokens} tokens) + max_tokens ({max_tokens}) exceeds context {n_ctx}",
                    details={"prompt_tokens": prompt_tokens, "max_tokens": max_tokens, "n_ctx": n_ctx})
        if max_tokens <= 0:
            raise ContextLengthExceededError("prompt does not leave room for generation",
                                             details={"prompt_tokens": prompt_tokens, "n_ctx": n_ctx})
        return prompt_tokens, max_tokens

    def _cache_enabled(self, req: dict[str, Any]) -> bool:
        if "cache_prompt" in req and isinstance(req["cache_prompt"], bool):
            return bool(req["cache_prompt"])
        if self._loaded_decision is not None:
            return bool(self.config.profile(self._loaded_decision.profile_name).get("cache_prompt", True))
        return True

    def _chat_payload(self, req: dict[str, Any], max_tokens: int) -> dict[str, Any]:
        allowed = ["temperature", "top_p", "top_k", "min_p", "seed", "stop", "tools", "tool_choice",
                   "presence_penalty", "frequency_penalty", "repeat_penalty", "response_format",
                   "chat_template_kwargs", "ignore_eos", "n_keep", "logit_bias"]
        payload: dict[str, Any] = {
            "model": req.get("model"), "messages": req["messages"], "max_tokens": max_tokens,
            "stream": bool(req.get("stream", False)), "cache_prompt": self._cache_enabled(req),
        }
        for k in allowed:
            if k in req and req[k] is not None:
                payload[k] = req[k]
        return payload

    def _completion_payload(self, req: dict[str, Any], max_tokens: int) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "prompt": str(req.get("prompt") or ""), "n_predict": max_tokens,
            "temperature": float(req.get("temperature", 0.8) if req.get("temperature") is not None else 0.8),
            "cache_prompt": self._cache_enabled(req), "stream": bool(req.get("stream", False)),
            "ignore_eos": bool(req.get("ignore_eos", False)),
        }
        for k in ("top_p", "top_k", "min_p", "seed", "stop", "repeat_penalty", "presence_penalty", "frequency_penalty"):
            if req.get(k) is not None:
                payload[k] = req[k]
        return payload

    # ------------------------------------------------------------------ accounting
    async def _finish_record(self, rec: RequestRecord, status: str, *, error: str | None = None,
                             timings: dict[str, Any] | None = None, usage: dict[str, Any] | None = None,
                             ttft_ms: float | None = None) -> None:
        rec.status = status
        rec.finished_at = time.time()
        rec.error = error
        if rec.started_at is not None:
            rec.latency_ms = round((rec.finished_at - rec.started_at) * 1000.0, 2)
        rec.ttft_ms = round(ttft_ms, 2) if ttft_ms is not None else rec.ttft_ms
        timings = timings or {}
        usage = usage or {}
        rec.prompt_tokens = usage.get("prompt_tokens") or rec.prompt_tokens or timings.get("prompt_n")
        rec.completion_tokens = usage.get("completion_tokens") or rec.completion_tokens or timings.get("predicted_n")
        rec.cache_n = timings.get("cache_n", rec.cache_n)
        rec.prompt_tps = timings.get("prompt_per_second", rec.prompt_tps)
        rec.decode_tps = timings.get("predicted_per_second", rec.decode_tps)
        if status == "completed":
            self.stats["requests_completed"] += 1
        elif status == "cancelled":
            self.stats["requests_cancelled"] += 1
        else:
            self.stats["requests_failed"] += 1
        if rec.prompt_tokens:
            self.stats["prompt_tokens_total"] += int(rec.prompt_tokens)
        if rec.completion_tokens:
            self.stats["completion_tokens_total"] += int(rec.completion_tokens)
        if self.config.runtime.log_requests:
            try:
                async with self._req_log_lock:
                    path = self.config.runtime.log_dir / "requests.jsonl"
                    _rotate_if_needed(path, self.config.server.log_max_bytes, self.config.server.log_backup_count)
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
            except Exception as exc:  # noqa: BLE001
                log.warning("could not write request log: %s", exc)

    def _prune_requests(self) -> None:
        if len(self._requests) <= 500:
            return
        old = sorted(self._requests.values(), key=lambda r: r.created_at)[:100]
        for r in old:
            if r.status not in ("queued", "running"):
                self._requests.pop(r.id, None)

    # ------------------------------------------------------------------ non-stream requests
    async def chat_completion(self, req: dict[str, Any], *, strategy_override: str | None = None,
                              request_id: str | None = None) -> dict[str, Any]:
        model = self._select_model(req.get("model"))
        rid = self._claim_request_id(request_id)
        ticket = Ticket(request_id=rid, model_id=model.id)
        rec = RequestRecord(id=rid, endpoint="chat.completions", model=model.id, stream=False, ticket=ticket,
                            created_at=ticket.created_at)
        self._requests[rid] = rec
        self._prune_requests()
        self.stats["requests_total"] += 1
        rec.status = "queued"
        try:
            await self.scheduler.acquire(ticket)
        except Exception as exc:
            rec.finished_at = time.time()
            if isinstance(exc, RequestCancelledError):
                rec.status = "cancelled"
                rec.error = exc.message
                self.stats["requests_cancelled"] += 1
            else:
                rec.status = ticket.state
                self.stats["requests_rejected"] += 1
            self._requests.pop(rid, None)
            raise
        rec.status = "running"
        rec.started_at = time.time()
        rec.queue_ms = round(ticket.wait_ms or 0.0, 2)
        try:
            decision = await self.ensure_loaded(model.id, strategy_override)
            rec.strategy = decision.strategy
            rec.n_ctx = self._loaded_n_ctx
            prompt_tokens, max_tokens = await self._preflight_chat(req)
            rec.prompt_tokens = prompt_tokens
            payload = self._chat_payload(req, max_tokens)
            payload["model"] = model.id
            result = await self.backend.chat(payload, timeout=self.config.runtime.request_timeout_seconds)
            if ticket.cancel_requested:
                raise RequestCancelledError("request cancelled by client", details={"request_id": rid})
            out = self._adapt_chat_response(result, model.id, rid, rec, decision)
            self._last_activity = time.time()
            await self._finish_record(rec, "completed", timings=out.get("timings"), usage=out.get("usage"))
            return out
        except ElaError as exc:
            if isinstance(exc, RequestCancelledError):
                await self._finish_record(rec, "cancelled", error=exc.message)
            else:
                await self._finish_record(rec, "failed", error=exc.message)
            if isinstance(exc, (BackendUnavailableError, BackendError)):
                self._backend_error = exc.message
                self._append_event({"event": "backend_error", "request": rid, "error": exc.message, "ts": time.time()})
            raise
        except Exception as exc:  # noqa: BLE001
            await self._finish_record(rec, "failed", error=f"{type(exc).__name__}: {exc}")
            log.exception("chat completion failed")
            raise
        finally:
            await self.scheduler.release(ticket)

    def _adapt_chat_response(self, result: dict[str, Any], model_id: str, rid: str, rec: RequestRecord,
                             decision: PlanDecision) -> dict[str, Any]:
        out = dict(result)
        out["id"] = _new_id("chatcmpl")
        out["object"] = "chat.completion"
        out["created"] = int(time.time())
        out["model"] = model_id
        timings = dict(out.get("timings") or {})
        out["timings"] = timings
        out["ela"] = {
            "request_id": rid, "strategy": decision.strategy, "profile": decision.profile_name,
            "n_ctx": self._loaded_n_ctx,
            "offloaded_layers": (self._load_result.offload.get("offloaded_layers_line") if self._load_result else None),
            "queue_ms": rec.queue_ms,
            "cache_prompt": self._cache_enabled_from_decision(decision),
            "cache_n": timings.get("cache_n"), "timings": timings,
        }
        return out

    def _cache_enabled_from_decision(self, decision: PlanDecision) -> bool:
        return bool(self.config.profile(decision.profile_name).get("cache_prompt", True))

    async def completion(self, req: dict[str, Any], *, strategy_override: str | None = None,
                         request_id: str | None = None) -> dict[str, Any]:
        model = self._select_model(req.get("model"))
        rid = self._claim_request_id(request_id)
        ticket = Ticket(request_id=rid, model_id=model.id)
        rec = RequestRecord(id=rid, endpoint="completions", model=model.id, stream=False, ticket=ticket,
                            created_at=ticket.created_at)
        self._requests[rid] = rec
        self._prune_requests()
        self.stats["requests_total"] += 1
        rec.status = "queued"
        try:
            await self.scheduler.acquire(ticket)
        except Exception as exc:
            rec.finished_at = time.time()
            if isinstance(exc, RequestCancelledError):
                rec.status = "cancelled"
                rec.error = exc.message
                self.stats["requests_cancelled"] += 1
            else:
                rec.status = ticket.state
                self.stats["requests_rejected"] += 1
            self._requests.pop(rid, None)
            raise
        rec.status = "running"
        rec.started_at = time.time()
        rec.queue_ms = round(ticket.wait_ms or 0.0, 2)
        try:
            decision = await self.ensure_loaded(model.id, strategy_override)
            rec.strategy = decision.strategy
            rec.n_ctx = self._loaded_n_ctx
            prompt_tokens, max_tokens = await self._preflight_completion(req)
            rec.prompt_tokens = prompt_tokens
            payload = self._completion_payload(req, max_tokens)
            result = await self.backend.completion(payload, timeout=self.config.runtime.request_timeout_seconds)
            if ticket.cancel_requested:
                raise RequestCancelledError("request cancelled by client", details={"request_id": rid})
            out = self._adapt_completion_response(result, model.id, rid, rec, decision, prompt_tokens)
            self._last_activity = time.time()
            await self._finish_record(rec, "completed", timings=out.get("timings"), usage=out.get("usage"))
            return out
        except ElaError as exc:
            if isinstance(exc, RequestCancelledError):
                await self._finish_record(rec, "cancelled", error=exc.message)
            else:
                await self._finish_record(rec, "failed", error=exc.message)
            if isinstance(exc, (BackendUnavailableError, BackendError)):
                self._backend_error = exc.message
            raise
        except Exception as exc:  # noqa: BLE001
            await self._finish_record(rec, "failed", error=f"{type(exc).__name__}: {exc}")
            log.exception("completion failed")
            raise
        finally:
            await self.scheduler.release(ticket)

    def _adapt_completion_response(self, result: dict[str, Any], model_id: str, rid: str, rec: RequestRecord,
                                   decision: PlanDecision, prompt_tokens: int) -> dict[str, Any]:
        timings = dict(result.get("timings") or {})
        p_n = int(timings.get("prompt_n") or prompt_tokens) + int(timings.get("cache_n") or 0)
        c_n = int(timings.get("predicted_n") or result.get("tokens_predicted") or 0)
        text = result.get("content", result.get("text", ""))
        stop_type = result.get("stop_type")
        finish = "length" if stop_type == "limit" else "stop"
        usage = {"prompt_tokens": p_n, "completion_tokens": c_n, "total_tokens": p_n + c_n}
        return {
            "id": _new_id("cmpl"), "object": "text_completion", "created": int(time.time()),
            "model": model_id,
            "choices": [{"text": text, "index": 0, "logprobs": None, "finish_reason": finish}],
            "usage": usage, "timings": timings,
            "ela": {
                "request_id": rid, "strategy": decision.strategy, "profile": decision.profile_name,
                "n_ctx": self._loaded_n_ctx,
                "offloaded_layers": (self._load_result.offload.get("offloaded_layers_line") if self._load_result else None),
                "queue_ms": rec.queue_ms,
                "cache_prompt": self._cache_enabled_from_decision(decision),
                "cache_n": timings.get("cache_n"), "stop_type": stop_type, "timings": timings,
            },
        }

    # ------------------------------------------------------------------ streaming preparation
    async def open_chat_stream(self, req: dict[str, Any], *, strategy_override: str | None = None,
                               request_id: str | None = None) -> StreamHandle:
        info = self._select_model(req.get("model"))
        rid = self._claim_request_id(request_id)
        ticket = Ticket(request_id=rid, model_id=info.id)
        rec = RequestRecord(id=rid, endpoint="chat.completions", model=info.id, stream=True, ticket=ticket,
                            created_at=ticket.created_at)
        self._requests[rid] = rec
        self._prune_requests()
        self.stats["requests_total"] += 1
        rec.status = "queued"
        try:
            await self.scheduler.acquire(ticket)
            rec.status = "running"
            rec.started_at = time.time()
            rec.queue_ms = round(ticket.wait_ms or 0.0, 2)
            decision = await self.ensure_loaded(info.id, strategy_override)
            rec.strategy = decision.strategy
            rec.n_ctx = self._loaded_n_ctx
            prompt_tokens, max_tokens = await self._preflight_chat(req)
            rec.prompt_tokens = prompt_tokens
            payload = self._chat_payload(req, max_tokens)
            payload["model"] = info.id
            stream_opts = req.get("stream_options") if isinstance(req.get("stream_options"), dict) else {}
            include_usage = bool(stream_opts.get("include_usage", False))
            headers = {
                "X-Request-Id": rid, "X-ELA-Strategy": decision.strategy,
                "X-ELA-Profile": decision.profile_name, "X-ELA-Model": info.id,
                "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
            }
            return StreamHandle(rid, ticket, "chat", info.id, payload, prompt_tokens, max_tokens,
                                include_usage, decision.strategy, self._loaded_n_ctx or 0, headers)
        except Exception as exc:
            if rec.started_at is None:
                if isinstance(exc, RequestCancelledError):
                    await self._finish_record(rec, "cancelled", error=exc.message)
                else:
                    rec.status = ticket.state
                    rec.finished_at = time.time()
                    self.stats["requests_rejected"] += 1
            else:
                await self._finish_record(rec, "cancelled" if isinstance(exc, RequestCancelledError) else "failed",
                                          error=getattr(exc, "message", str(exc)))
            self._requests.pop(rid, None)
            await self.scheduler.release(ticket)
            raise

    async def open_completion_stream(self, req: dict[str, Any], *, strategy_override: str | None = None,
                                     request_id: str | None = None) -> StreamHandle:
        info = self._select_model(req.get("model"))
        rid = self._claim_request_id(request_id)
        ticket = Ticket(request_id=rid, model_id=info.id)
        rec = RequestRecord(id=rid, endpoint="completions", model=info.id, stream=True, ticket=ticket,
                            created_at=ticket.created_at)
        self._requests[rid] = rec
        self._prune_requests()
        self.stats["requests_total"] += 1
        rec.status = "queued"
        try:
            await self.scheduler.acquire(ticket)
            rec.status = "running"
            rec.started_at = time.time()
            rec.queue_ms = round(ticket.wait_ms or 0.0, 2)
            decision = await self.ensure_loaded(info.id, strategy_override)
            rec.strategy = decision.strategy
            rec.n_ctx = self._loaded_n_ctx
            prompt_tokens, max_tokens = await self._preflight_completion(req)
            rec.prompt_tokens = prompt_tokens
            payload = self._completion_payload(req, max_tokens)
            stream_opts = req.get("stream_options") if isinstance(req.get("stream_options"), dict) else {}
            include_usage = bool(stream_opts.get("include_usage", False))
            headers = {
                "X-Request-Id": rid, "X-ELA-Strategy": decision.strategy,
                "X-ELA-Profile": decision.profile_name, "X-ELA-Model": info.id,
                "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
            }
            return StreamHandle(rid, ticket, "completion", info.id, payload, prompt_tokens, max_tokens,
                                include_usage, decision.strategy, self._loaded_n_ctx or 0, headers)
        except Exception as exc:
            if rec.started_at is None:
                if isinstance(exc, RequestCancelledError):
                    await self._finish_record(rec, "cancelled", error=exc.message)
                else:
                    rec.status = ticket.state
                    rec.finished_at = time.time()
                    self.stats["requests_rejected"] += 1
            else:
                await self._finish_record(rec, "cancelled" if isinstance(exc, RequestCancelledError) else "failed",
                                          error=getattr(exc, "message", str(exc)))
            self._requests.pop(rid, None)
            await self.scheduler.release(ticket)
            raise

    async def stream_sse(self, handle: StreamHandle) -> AsyncIterator[str]:
        rec = self._requests.get(handle.request_id)
        ticket = handle.ticket
        t0 = time.time()
        ttft: float | None = None
        timings: dict[str, Any] = {}
        usage: dict[str, Any] | None = None
        try:
            if rec is None:
                raise RequestCancelledError("request record disappeared", details={"request_id": handle.request_id})
            if handle.endpoint == "chat":
                async for ev in self.backend.stream_chat(handle.payload, timeout=self.config.runtime.request_timeout_seconds):
                    if ticket.cancel_requested:
                        raise RequestCancelledError("request cancelled by client", details={"request_id": handle.request_id})
                    if ev.get("timings"):
                        timings = dict(ev["timings"])
                    if ev.get("usage"):
                        usage = dict(ev["usage"])
                    out = self._adapt_chat_chunk(ev, handle.model)
                    if ttft is None and self._chunk_has_output(ev):
                        ttft = (time.time() - t0) * 1000.0
                    if out is not None:
                        yield "data: " + json.dumps(out, ensure_ascii=False) + "\n\n"
                if ttft is None:
                    ttft = (time.time() - t0) * 1000.0
                if handle.include_usage:
                    if usage is None:
                        usage = self._usage_from_timings(timings, handle.prompt_tokens)
                    chunk = {"id": _new_id("chatcmpl"), "object": "chat.completion.chunk",
                             "created": int(time.time()), "model": handle.model,
                             "choices": [], "usage": usage}
                    yield "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
                yield "data: [DONE]\n\n"
                rec.completion_tokens = usage.get("completion_tokens") if usage else timings.get("predicted_n")
                rec.prompt_tokens = usage.get("prompt_tokens") if usage else rec.prompt_tokens
                rec.cache_n = timings.get("cache_n")
                await self._finish_record(rec, "completed", timings=timings, usage=usage, ttft_ms=ttft)
            else:
                async for ev in self.backend.stream_completion(handle.payload, timeout=self.config.runtime.request_timeout_seconds):
                    if ticket.cancel_requested:
                        raise RequestCancelledError("request cancelled by client", details={"request_id": handle.request_id})
                    if ev.get("timings"):
                        timings = dict(ev["timings"])
                    out = self._adapt_completion_chunk(ev, handle.model, handle.request_id)
                    if ttft is None and (ev.get("content") or ""):
                        ttft = (time.time() - t0) * 1000.0
                    if out is not None:
                        yield "data: " + json.dumps(out, ensure_ascii=False) + "\n\n"
                if ttft is None:
                    ttft = (time.time() - t0) * 1000.0
                if handle.include_usage:
                    usage = self._usage_from_timings(timings, handle.prompt_tokens)
                    chunk = {"id": _new_id("cmpl"), "object": "text_completion", "created": int(time.time()),
                             "model": handle.model, "choices": [], "usage": usage}
                    yield "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
                yield "data: [DONE]\n\n"
                rec.completion_tokens = usage.get("completion_tokens") if usage else timings.get("predicted_n")
                rec.prompt_tokens = usage.get("prompt_tokens") if usage else rec.prompt_tokens
                rec.cache_n = timings.get("cache_n")
                await self._finish_record(rec, "completed", timings=timings, usage=usage, ttft_ms=ttft)
            self._last_activity = time.time()
        except RequestCancelledError as exc:
            rec.completion_tokens = rec.completion_tokens or timings.get("predicted_n")
            await self._finish_record(rec, "cancelled", error=exc.message, timings=timings, ttft_ms=ttft)
            yield "data: " + json.dumps({"error": {"message": "request cancelled", "type": "cancelled_error", "code": "request_cancelled"}}, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
        except (asyncio.CancelledError, GeneratorExit):
            if rec is not None:
                await self._finish_record(rec, "cancelled", error="client disconnected", timings=timings, ttft_ms=ttft)
            raise
        except ElaError as exc:
            await self._finish_record(rec, "failed", error=exc.message, timings=timings, ttft_ms=ttft)
            yield "data: " + json.dumps(exc.to_openai(), ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            log.exception("streaming request failed")
            await self._finish_record(rec, "failed", error=error, timings=timings, ttft_ms=ttft)
            yield "data: " + json.dumps({"error": {"message": error, "type": "server_error", "code": "stream_failed"}}, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            await self.scheduler.release(ticket)

    async def release_stream(self, handle: StreamHandle) -> None:
        """Idempotent safety net: release the backend slot even if a stream never started."""
        await self.scheduler.release(handle.ticket)

    @staticmethod
    def _usage_from_timings(timings: dict[str, Any], fallback_prompt: int) -> dict[str, int]:
        p = int(timings.get("prompt_n") or fallback_prompt or 0) + int(timings.get("cache_n") or 0)
        c = int(timings.get("predicted_n") or 0)
        return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}

    @staticmethod
    def _chunk_has_output(ev: dict[str, Any]) -> bool:
        for ch in ev.get("choices") or []:
            delta = ch.get("delta") or {}
            if delta.get("content") or delta.get("tool_calls") or delta.get("reasoning_content"):
                return True
        return False

    def _adapt_chat_chunk(self, ev: dict[str, Any], model_id: str) -> dict[str, Any] | None:
        out = dict(ev)
        out["model"] = model_id
        if out.get("id"):
            out["id"] = "chatcmpl-" + str(out["id"])[-24:]
        out["object"] = "chat.completion.chunk"
        out["created"] = int(time.time())
        return out

    def _adapt_completion_chunk(self, ev: dict[str, Any], model_id: str, request_id: str = "") -> dict[str, Any]:
        finish = None
        is_final = bool(ev.get("stop")) or any(ch.get("finish_reason") for ch in (ev.get("choices") or []))
        if is_final:
            finish = "length" if ev.get("stop_type") == "limit" else "stop"
        out = {
            "id": f"cmpl-{request_id[-12:]}" if request_id else "cmpl-stream",
            "object": "text_completion", "created": int(time.time()),
            "model": model_id,
            "choices": [{"index": 0, "text": ev.get("content") or "", "logprobs": None,
                         "finish_reason": finish}],
        }
        if ev.get("timings"):
            out["timings"] = ev["timings"]
        return out

    # ------------------------------------------------------------------ request introspection / cancellation
    def get_request(self, request_id: str) -> dict[str, Any] | None:
        rec = self._requests.get(request_id)
        if rec is None:
            return None
        if rec.ticket is not None:
            rec._queue_position = self.scheduler.position(rec.ticket)
        return rec.to_dict()

    async def cancel_request(self, request_id: str) -> dict[str, Any] | None:
        rec = self._requests.get(request_id)
        if rec is None or rec.ticket is None:
            return None
        result = await self.scheduler.cancel(rec.ticket)
        if result in ("cancelled_queued", "cancel_requested_active"):
            rec.cancel_requested = True
            if result == "cancelled_queued":
                rec.status = "cancelled"
                rec.finished_at = time.time()
        return {"request_id": request_id, "result": result, "state": rec.status}

    def list_requests(self, *, limit: int = 30, status: str | None = None) -> dict[str, Any]:
        limit = max(1, min(200, int(limit)))
        recs = sorted(self._requests.values(), key=lambda r: r.created_at, reverse=True)
        if status:
            recs = [r for r in recs if r.status == status]
        data = []
        for rec in recs[:limit]:
            if rec.ticket is not None:
                rec._queue_position = self.scheduler.position(rec.ticket)
            data.append(rec.to_dict())
        return {"object": "list", "data": data, "count": len(data), "limit": limit}

    async def admin_load(self, model_id: str | None = None, strategy: str | None = None, *,
                         force: bool = False) -> dict[str, Any]:
        """Explicitly load (or switch to) a model through the admin surface."""
        info = self._select_model(model_id)
        if not force and (self.scheduler._active is not None or self.scheduler._queue):
            raise ServiceBusyError(
                "cannot load/switch model while a request is active or queued; retry when idle or use force=true",
                details={"queue_depth": len(self.scheduler._queue),
                         "active_request_id": self.scheduler._active.request_id if self.scheduler._active else None})
        decision = await self.ensure_loaded(info.id, strategy)
        li = self._last_load_info or {}
        load = {k: li.get(k) for k in (
            "startup_s", "offload", "buffers", "actual_gpu_delta_mib", "gpu_used_before_mib",
            "gpu_used_after_mib", "gpu_free_after_mib", "actual_n_ctx", "cache_prompt",
            "cache_ram_mib", "cache_type_k", "cache_type_v", "fit", "fit_target_mib",
            "threads", "batch_size", "ubatch_size", "log_path")}
        return {"loaded": True, "model": info.id, "strategy": decision.strategy,
                "profile": decision.profile_name, "n_ctx": self._loaded_n_ctx,
                "decision": decision.to_dict(), "load": load, "health": await self.health()}

    async def diagnostics(self) -> dict[str, Any]:
        """Build a support bundle (JSON-serializable): state, config (redacted), logs tails.

        Never includes prompt text; API keys are redacted in config and log tails.
        """
        from .config_tools import read_raw, redact_config
        t0 = time.time()
        snap = await self.system_info(include_history=True)
        health = await self.health()
        try:
            raw = read_raw(self.config.path)
            cfg = redact_config(raw)
        except Exception as exc:  # noqa: BLE001
            cfg = {"error": f"could not read raw config: {type(exc).__name__}: {exc}"}
        secret = self.config.server.api_key or ""

        def _redact(text: str) -> str:
            if secret and len(secret) >= 6:
                text = text.replace(secret, "***REDACTED***")
            return text

        def _tail(path: Path, limit: int = 32768) -> dict[str, Any]:
            if not path.is_file():
                return {"path": str(path), "exists": False, "text": ""}
            try:
                size = path.stat().st_size
                with path.open("rb") as fh:
                    if size > limit:
                        fh.seek(-limit, os.SEEK_END)
                    data = fh.read()
                return {"path": str(path), "exists": True, "size_bytes": size,
                        "truncated": size > limit, "text": _redact(data.decode("utf-8", "replace"))}
            except Exception as exc:  # noqa: BLE001
                return {"path": str(path), "exists": path.is_file(), "error": f"{type(exc).__name__}: {exc}", "text": ""}

        log_dir = self.config.runtime.log_dir
        backend_logs = sorted((log_dir / "backend").glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True) if (log_dir / "backend").is_dir() else []
        logs = {
            "ela.log": _tail(log_dir / "ela.log"),
            "runtime_events.jsonl": _tail(log_dir / "runtime_events.jsonl"),
            "requests.jsonl": _tail(log_dir / "requests.jsonl"),
            "latest_backend.log": _tail(backend_logs[0]) if backend_logs else {"exists": False, "text": ""},
        }
        bundle = {
            "format": "ela-diagnostics/1",
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "service": "easy-llm-accelerator",
            "version": __version__,
            "environment": {
                "platform": platform.platform(), "python": sys.version.split()[0],
                "python_executable": sys.executable, "cpu_count": os.cpu_count(),
                "cwd": os.getcwd(),
                "relevant_env": {k: os.environ.get(k) for k in ("ELA_HOME", "ELA_CONFIG", "ELA_LLAMA_SERVER", "LOCALAPPDATA") if os.environ.get(k)},
            },
            "health": health,
            "system": snap,
            "config": cfg,
            "recent_requests": self.list_requests(limit=100)["data"],
            "logs": logs,
            "notes": [
                "Prompt text is never included in request records or this bundle.",
                "server.api_key is redacted from config and from log tails.",
                "GPU values are device-level (WDDM) and may include desktop/background applications.",
                "logs are tails (last ~32 KiB each).",
            ],
        }
        bundle["bundle_build_ms"] = round((time.time() - t0) * 1000.0, 1)
        return bundle

    # ------------------------------------------------------------------ status surfaces
    async def health(self) -> dict[str, Any]:
        backend_health = await self.backend.health()
        gpu = self.monitor.gpu_now()
        ok = self.state in ("ready", "idle", "degraded") and backend_health.get("status") in ("ok", "unloaded")
        if self.backend.loaded_model_id and backend_health.get("status") != "ok":
            ok = False
        return {
            "status": "ok" if ok else "degraded",
            "service": "easy-llm-accelerator", "version": __version__, "state": self.state,
            "loaded_model": self.backend.loaded_model_id, "backend": backend_health,
            "gpu_available": bool(gpu.get("available")), "gpu_free_mib": gpu.get("free_mib"),
            "queue_depth": len(self.scheduler._queue),
            "active_request_id": self.scheduler._active.request_id if self.scheduler._active else None,
            "startup_warning": self._startup_warning, "backend_error": self._backend_error,
        }

    async def system_info(self, *, include_history: bool = False) -> dict[str, Any]:
        health = await self.health()
        load = None
        if self._load_result is not None:
            load = {
                "startup_s": round(self._load_result.startup_s, 3),
                "offload": self._load_result.offload, "buffers": self._load_result.buffers,
                "log_path": self._load_result.log_path, "command": self._load_result.command,
            }
        return {
            "service": "easy-llm-accelerator", "version": __version__,
            "config_path": str(self.config.path), "root": str(self.config.root),
            "uptime_s": round(time.time() - self.started_at, 2) if self.started_at else 0,
            "health": health, "loaded_model": self.backend.loaded_model_id,
            "loaded_since": self._loaded_at,
            "strategy": self._loaded_decision.to_dict() if self._loaded_decision else None,
            "n_ctx": self._loaded_n_ctx, "load": load,
            "models": [m.to_api() for m in self.registry.list()],
            "scheduler": self.scheduler.snapshot(), "stats": dict(self.stats),
            "resources": self.monitor.snapshot(include_history=include_history),
            "runtime": {
                "python_threads": threading.active_count(),
                "idle_unload_seconds": self.config.runtime.idle_unload_seconds,
                "queue_timeout_seconds": self.config.runtime.queue_timeout_seconds,
                "max_queue": self.config.runtime.max_queue,
                "request_timeout_seconds": self.config.runtime.request_timeout_seconds,
                "default_strategy": self.config.runtime.default_strategy,
                "allow_partial_offload": self.config.runtime.allow_partial_offload,
                "allow_cpu_fallback": self.config.runtime.allow_cpu_fallback,
                "safety_margin_mib": self.config.runtime.safety_margin_mib,
                "last_activity": self._last_activity, "last_unload": self._last_unload,
            },
            "backend_name": self.backend.name,
            "server": {"host": self.config.server.host, "port": self.config.server.port},
        }
