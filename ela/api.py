"""OpenAI-compatible HTTP API for the Easy LLM Accelerator Runtime."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from . import __version__
from .errors import ElaError, InvalidRequestError, ServiceBusyError, UnsupportedParameterError
from .runtime import Runtime

log = logging.getLogger("ela.api")


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str | None = None
    messages: list[dict[str, Any]]
    stream: bool = False
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    max_tokens: int | None = None
    max_completion_tokens: int | None = None
    seed: int | None = None
    stop: str | list[str] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any = None
    stream_options: dict[str, Any] | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    repeat_penalty: float | None = None
    response_format: dict[str, Any] | None = None
    cache_prompt: bool | None = None
    ignore_eos: bool | None = None
    n: int | None = None
    logprobs: bool | None = None
    parallel_tool_calls: bool | None = None


class CompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str | None = None
    prompt: str
    stream: bool = False
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    max_tokens: int | None = None
    seed: int | None = None
    stop: str | list[str] | None = None
    stream_options: dict[str, Any] | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    repeat_penalty: float | None = None
    cache_prompt: bool | None = None
    ignore_eos: bool | None = None
    n: int | None = None


class LoadRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    model: str | None = None
    strategy: str | None = None
    force: bool = False


def _static_dir() -> Path:
    return Path(__file__).resolve().parent / "static"


def _ui_html() -> str:
    p = _static_dir() / "index.html"
    if p.is_file():
        return p.read_text(encoding="utf-8")
    return "<!doctype html><meta charset='utf-8'><title>Easy LLM Accelerator</title><p>UI not installed; API docs: <a href='/docs'>/docs</a></p>"


def _payload(req: BaseModel, *, completion: bool = False) -> dict[str, Any]:
    d = req.model_dump(exclude_none=True)
    if d.get("n") not in (None, 1):
        raise UnsupportedParameterError("n > 1 is not supported in MVP", details={"param": "n"})
    d.pop("n", None)
    if d.get("logprobs"):
        raise UnsupportedParameterError("logprobs is not supported in MVP", details={"param": "logprobs"})
    if d.get("top_logprobs") is not None:
        raise UnsupportedParameterError("top_logprobs is not supported in MVP", details={"param": "top_logprobs"})
    if d.get("parallel_tool_calls"):
        # llama 3.1 template supports only one tool call at a time; do not advertise it silently.
        raise UnsupportedParameterError("parallel_tool_calls=true is not supported by verified templates",
                                        details={"param": "parallel_tool_calls"})
    d.pop("parallel_tool_calls", None)
    for unsupported in ("functions", "function_call", "audio", "modalities", "prediction",
                        "web_search_options", "reasoning", "reasoning_effort"):
        if d.get(unsupported) is not None:
            raise UnsupportedParameterError(
                f"{unsupported} is not supported by the verified Qwen2.5/Llama3.1 models or this runtime",
                details={"param": unsupported})
    if not completion:
        if d.get("max_tokens") is None and d.get("max_completion_tokens") is not None:
            d["max_tokens"] = d["max_completion_tokens"]
        d.pop("max_completion_tokens", None)
        if not d.get("messages"):
            raise InvalidRequestError("messages must be a non-empty list", details={"param": "messages"})
        for m in d["messages"]:
            if isinstance(m, dict) and m.get("role") == "developer":
                m["role"] = "system"
        for i, m in enumerate(d["messages"]):
            if not isinstance(m, dict):
                raise InvalidRequestError(f"messages[{i}] must be an object", details={"param": f"messages[{i}]"})
            role = m.get("role")
            if role not in ("system", "user", "assistant", "tool", "developer"):
                raise InvalidRequestError(f"messages[{i}].role is invalid: {role!r}",
                                          details={"param": f"messages[{i}].role"})
            content = m.get("content")
            if content is not None and not isinstance(content, str):
                raise UnsupportedParameterError(
                    "multimodal / structured message content is not supported; provide a string content",
                    details={"param": f"messages[{i}].content"})
            if role == "assistant" and not content and not m.get("tool_calls"):
                raise InvalidRequestError(f"assistant message {i} has neither content nor tool_calls",
                                          details={"param": f"messages[{i}]"})
        if d.get("tools") is not None and not isinstance(d["tools"], list):
            raise InvalidRequestError("tools must be a list", details={"param": "tools"})
    else:
        if d.get("prompt") is None:
            raise InvalidRequestError("prompt is required", details={"param": "prompt"})
    return d


def _prometheus(snapshot: dict[str, Any]) -> str:
    lines = []
    r = snapshot.get("resources", {})
    latest = r.get("latest", {})
    gpu = latest.get("gpu", {}) or {}
    mem = latest.get("system_ram", {}) or {}
    stats = snapshot.get("stats", {})
    sched = snapshot.get("scheduler", {})
    def metric(name, value, help_text, labels=""):
        if value is None or not isinstance(value, (int, float)):
            return
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        lines.append(f"{name}{labels} {value}")
    metric("ela_gpu_memory_used_mib", gpu.get("used_mib"), "Device-level GPU memory used (MiB, includes desktop)")
    metric("ela_gpu_memory_free_mib", gpu.get("free_mib"), "Device-level GPU memory free (MiB)")
    metric("ela_gpu_utilization_pct", gpu.get("gpu_util_pct"), "GPU utilization percent")
    metric("ela_gpu_temperature_c", gpu.get("temperature_c"), "GPU temperature Celsius")
    metric("ela_gpu_power_w", gpu.get("power_w"), "GPU power draw Watts")
    metric("ela_system_ram_used_mib", mem.get("used_mib"), "System RAM used (MiB)")
    metric("ela_system_ram_available_mib", mem.get("available_mib"), "System RAM available (MiB)")
    metric("ela_cpu_percent", latest.get("cpu_pct"), "System CPU utilization percent")
    metric("ela_queue_depth", sched.get("queue_depth"), "Requests waiting in queue")
    for k, v in stats.items():
        if isinstance(v, (int, float)):
            lines.append(f"# HELP ela_stat_{k} Runtime counter")
            lines.append(f"# TYPE ela_stat_{k} counter")
            lines.append(f"ela_stat_{k} {v}")
    return "\n".join(lines) + "\n"


def create_app(runtime: Runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await runtime.start()
        yield
        await runtime.stop()

    app = FastAPI(title="Easy LLM Accelerator", version=__version__, lifespan=lifespan,
                  description="Independent local LLM runtime with OpenAI-compatible API, resource admission and llama.cpp CUDA backend.")
    app.state.runtime = runtime

    async def require_auth(request: Request):
        key = runtime.config.server.api_key
        if not key:
            return
        auth = request.headers.get("authorization", "")
        if auth != f"Bearer {key}":
            raise InvalidRequestError("invalid or missing API key", code="invalid_api_key",
                                      http_status=401, error_type="authentication_error")

    @app.exception_handler(ElaError)
    async def ela_error_handler(request: Request, exc: ElaError):
        return JSONResponse(status_code=exc.http_status, content=exc.to_openai())

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=400, content={
            "error": {"message": "request validation failed", "type": "invalid_request_error",
                      "code": "invalid_request_error", "param": None,
                      "details": {"errors": exc.errors()[:8]}}})

    @app.get("/", include_in_schema=False)
    async def root(request: Request):
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            return HTMLResponse(_ui_html())
        h = await runtime.health()
        return {"service": "easy-llm-accelerator", "version": __version__, "status": h["status"],
                "loaded_model": h["loaded_model"], "docs": "/docs", "health": "/health",
                "ui": "/ui", "api": ["/v1/models", "/v1/chat/completions", "/v1/completions", "/v1/system"]}

    @app.get("/ui", include_in_schema=False)
    @app.get("/ui/", include_in_schema=False)
    async def ui():
        return HTMLResponse(_ui_html())

    @app.get("/favicon.svg", include_in_schema=False)
    async def favicon():
        p = _static_dir() / "favicon.svg"
        if p.is_file():
            return FileResponse(p, media_type="image/svg+xml")
        raise InvalidRequestError("favicon not found", code="not_found", http_status=404)

    @app.get("/health")
    async def health():
        return await runtime.health()

    @app.get("/v1/models", dependencies=[Depends(require_auth)])
    async def models():
        return {"object": "list", "data": [m.to_api() for m in runtime.registry.list()]}

    @app.get("/v1/models/{model_id}", dependencies=[Depends(require_auth)])
    async def model(model_id: str):
        info = runtime.registry.require(model_id)
        return info.to_api()

    @app.post("/v1/chat/completions", dependencies=[Depends(require_auth)])
    async def chat_completions(req: ChatCompletionRequest, request: Request):
        payload = _payload(req)
        strategy = request.headers.get("x-ela-strategy")
        request_id = request.headers.get("x-request-id")
        if payload.get("stream"):
            handle = await runtime.open_chat_stream(payload, strategy_override=strategy, request_id=request_id)
            return StreamingResponse(runtime.stream_sse(handle), media_type="text/event-stream", headers=handle.headers,
                                     background=BackgroundTask(runtime.release_stream, handle))
        result = await runtime.chat_completion(payload, strategy_override=strategy, request_id=request_id)
        ela = result.get("ela", {})
        return JSONResponse(result, headers={
            "X-Request-Id": ela.get("request_id", ""),
            "X-ELA-Strategy": str(ela.get("strategy", "")),
            "X-ELA-Model": str(result.get("model", "")),
        })

    @app.post("/v1/completions", dependencies=[Depends(require_auth)])
    async def completions(req: CompletionRequest, request: Request):
        payload = _payload(req, completion=True)
        strategy = request.headers.get("x-ela-strategy")
        request_id = request.headers.get("x-request-id")
        if payload.get("stream"):
            handle = await runtime.open_completion_stream(payload, strategy_override=strategy, request_id=request_id)
            return StreamingResponse(runtime.stream_sse(handle), media_type="text/event-stream", headers=handle.headers,
                                     background=BackgroundTask(runtime.release_stream, handle))
        result = await runtime.completion(payload, strategy_override=strategy, request_id=request_id)
        ela = result.get("ela", {})
        return JSONResponse(result, headers={
            "X-Request-Id": ela.get("request_id", ""),
            "X-ELA-Strategy": str(ela.get("strategy", "")),
            "X-ELA-Model": str(result.get("model", "")),
        })

    @app.get("/v1/system", dependencies=[Depends(require_auth)])
    async def system(history: bool = False):
        return await runtime.system_info(include_history=history)

    @app.get("/v1/requests", dependencies=[Depends(require_auth)])
    async def list_requests(limit: int = 30, status: str | None = None):
        return runtime.list_requests(limit=limit, status=status)

    @app.get("/v1/requests/{request_id}", dependencies=[Depends(require_auth)])
    async def get_request(request_id: str):
        rec = runtime.get_request(request_id)
        if rec is None:
            raise InvalidRequestError(f"request not found: {request_id}", code="request_not_found", http_status=404)
        return rec

    @app.post("/v1/requests/{request_id}/cancel", dependencies=[Depends(require_auth)])
    async def cancel_request(request_id: str):
        result = await runtime.cancel_request(request_id)
        if result is None:
            raise InvalidRequestError(f"request not found: {request_id}", code="request_not_found", http_status=404)
        return result

    @app.post("/admin/unload", dependencies=[Depends(require_auth)])
    async def unload(force: bool = False):
        if not force and (runtime.scheduler._active is not None or runtime.scheduler._queue):
            raise ServiceBusyError(
                "cannot unload while a request is active or queued; retry when idle or use force=true",
                details={"queue_depth": len(runtime.scheduler._queue),
                         "active_request_id": runtime.scheduler._active.request_id if runtime.scheduler._active else None})
        result = await runtime.unload(reason="admin")
        return {"unloaded": result is not None, "result": result}

    @app.post("/admin/load", dependencies=[Depends(require_auth)])
    async def load(req: LoadRequest):
        return await runtime.admin_load(req.model, req.strategy, force=req.force)

    @app.get("/admin/diagnostics", dependencies=[Depends(require_auth)])
    async def diagnostics(format: str = "zip"):
        fmt = (format or "zip").strip().lower()
        if fmt not in ("zip", "json"):
            raise InvalidRequestError("format must be 'zip' or 'json'", details={"param": "format"})
        bundle = await runtime.diagnostics()
        if fmt == "json":
            return JSONResponse(bundle)
        buf = io.BytesIO()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("README.txt",
                        "Easy LLM Accelerator diagnostics bundle\n"
                        "Prompt text is not included. API key is redacted.\n"
                        "Files: diagnostics.json (full bundle), config.redacted.json, recent_requests.json, logs/*.tail.txt\n")
            zf.writestr("diagnostics.json", json.dumps(bundle, ensure_ascii=False, indent=2))
            zf.writestr("config.redacted.json", json.dumps(bundle.get("config", {}), ensure_ascii=False, indent=2))
            zf.writestr("recent_requests.json", json.dumps(bundle.get("recent_requests", []), ensure_ascii=False, indent=2))
            for name, info in (bundle.get("logs") or {}).items():
                if isinstance(info, dict) and info.get("text"):
                    safe = str(name).replace("/", "_").replace("\\", "_")
                    zf.writestr(f"logs/{safe}.tail.txt", info["text"])
        data = buf.getvalue()
        return StreamingResponse(
            io.BytesIO(data), media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="ela-diagnostics-{stamp}.zip"',
                     "Content-Length": str(len(data))})

    async def _shutdown_later():
        await asyncio.sleep(0.25)
        runtime.request_shutdown()

    @app.post("/admin/shutdown", dependencies=[Depends(require_auth)])
    async def shutdown():
        asyncio.create_task(_shutdown_later())
        return {"status": "shutting_down"}

    @app.get("/metrics", dependencies=[Depends(require_auth)])
    async def metrics():
        snap = await runtime.system_info(include_history=False)
        return PlainTextResponse(_prometheus(snap), media_type="text/plain; version=0.0.4")

    return app
