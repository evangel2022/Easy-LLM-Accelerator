"""Deterministic in-process backend used for Runtime/API tests without a GPU.

It is not a performance backend and is never used for product inference. Its
purpose is to prove that the Runtime and OpenAI API are not coupled to
llama.cpp and to make error/cancellation/queue tests fast and repeatable.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, AsyncIterator

from ..errors import BackendError, BackendUnavailableError
from .base import Backend, BackendLoadResult, BackendLoadSpec


def _oa_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:24]}"


class MockBackend(Backend):
    name = "mock"

    def __init__(self, *, load_delay_s: float = 0.0, generation_delay_s: float = 0.0,
                 fail_next_load: bool = False, fail_on_chat: bool = False):
        self.load_delay_s = load_delay_s
        self.generation_delay_s = generation_delay_s
        self.fail_next_load = fail_next_load
        self.fail_on_chat = fail_on_chat
        self._loaded: BackendLoadSpec | None = None
        self._started = False
        self.calls: list[dict[str, Any]] = []
        self.load_count = 0
        self.unload_count = 0

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        await self.unload()
        self._started = False

    async def health(self) -> dict[str, Any]:
        return {"status": "ok" if self._started and self._loaded else "unloaded" if self._started else "stopped",
                "backend": self.name, "loaded_model": self.loaded_model_id}

    async def load(self, spec: BackendLoadSpec) -> BackendLoadResult:
        t0 = time.perf_counter()
        if self.load_delay_s:
            await asyncio.sleep(self.load_delay_s)
        if self.fail_next_load:
            self.fail_next_load = False
            return BackendLoadResult(False, spec.model_id, time.perf_counter() - t0, "", error="mock load failure")
        self._loaded = spec
        self.load_count += 1
        return BackendLoadResult(
            True, spec.model_id, time.perf_counter() - t0, "mock://backend",
            pid=None, n_ctx=spec.n_ctx,
            offload={"offloaded_layers_line": "mock: 0/0 layers (not a GPU backend)"},
            buffers={}, props={"n_ctx": spec.n_ctx, "model_ftype": "MOCK", "build_info": "mock"},
            actual_gpu_used_mib=None,
        )

    async def unload(self) -> None:
        if self._loaded is not None:
            self.unload_count += 1
        self._loaded = None

    @property
    def loaded_model_id(self) -> str | None:
        return self._loaded.model_id if self._loaded else None

    @property
    def backend_pid(self) -> int | None:
        return None

    async def props(self) -> dict[str, Any]:
        if not self._loaded:
            raise BackendUnavailableError("mock backend has no loaded model")
        return {
            "model_ftype": "MOCK", "build_info": "mock",
            "default_generation_settings": {"n_ctx": self._loaded.n_ctx},
            "chat_template": "{{ messages }}",
            "chat_template_caps": {"supports_tools": True, "supports_tool_calls": True,
                                   "supports_reasoning_effort": False},
        }

    async def tokenize(self, text: str, add_special: bool = False) -> list[int]:
        return [abs(hash(w)) % 100000 for w in text.split()]

    async def detokenize(self, tokens: list[int]) -> str:
        return " ".join(str(t) for t in tokens)

    async def apply_template(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                             add_generation_prompt: bool = True) -> str:
        return json.dumps(messages, ensure_ascii=False) + (" [tools]" if tools else "")

    def _messages_for_prompt(self, payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        msgs = payload.get("messages") or []
        return " ".join(str(m.get("content") or "") for m in msgs if m.get("role") == "user"), msgs

    def _decide(self, payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]] | None]:
        text, msgs = self._messages_for_prompt(payload)
        tools = payload.get("tools") or []
        has_tool_result = any(m.get("role") == "tool" for m in msgs)
        if tools and "weather" in text.lower() and not has_tool_result:
            return "", [{
                "id": "call_mock_weather", "type": "function",
                "function": {"name": "get_weather", "arguments": json.dumps({"city": "Paris"})},
            }]
        if has_tool_result:
            return "It is 12 degrees Celsius and cloudy in Paris.", None
        return f"mock-response: {text[:200]}", None

    async def chat(self, payload: dict[str, Any], *, timeout: float = 600.0) -> dict[str, Any]:
        self.calls.append({"kind": "chat", "payload": payload})
        if not self._loaded:
            raise BackendUnavailableError("mock backend not loaded")
        if self.fail_on_chat:
            raise BackendError("mock chat failure")
        if self.generation_delay_s:
            await asyncio.sleep(self.generation_delay_s)
        content, tool_calls = self._decide(payload)
        msg: dict[str, Any] = {"role": "assistant", "content": content}
        finish = "stop"
        if tool_calls:
            msg["tool_calls"] = tool_calls
            finish = "tool_calls"
        prompt_tokens = max(1, len(self._messages_for_prompt(payload)[0].split()) + 8)
        completion_tokens = max(1, len(content.split()) + (12 if tool_calls else 0))
        return {
            "id": _oa_id("chatcmpl"), "object": "chat.completion", "created": int(time.time()),
            "model": payload.get("model"),
            "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                      "total_tokens": prompt_tokens + completion_tokens},
            "timings": {"prompt_n": prompt_tokens, "predicted_n": completion_tokens,
                        "prompt_ms": 1.0, "predicted_ms": 1.0,
                        "prompt_per_second": prompt_tokens * 1000.0, "predicted_per_second": completion_tokens * 1000.0,
                        "cache_n": 0},
        }

    async def _chat_chunks(self, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        if not self._loaded:
            raise BackendUnavailableError("mock backend not loaded")
        if self.fail_on_chat:
            raise BackendError("mock chat failure")
        content, tool_calls = self._decide(payload)
        cid = _oa_id("chatcmpl")
        created = int(time.time())
        base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": payload.get("model")}
        if tool_calls:
            yield {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [
                {"index": 0, "id": tool_calls[0]["id"], "type": "function",
                 "function": {"name": tool_calls[0]["function"]["name"],
                              "arguments": tool_calls[0]["function"]["arguments"]}}]}, "finish_reason": None}]}
            usage = {"prompt_tokens": 8, "completion_tokens": 12, "total_tokens": 20}
            yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                   "usage": usage, "timings": {"prompt_n": 8, "predicted_n": 12, "prompt_ms": 1.0, "predicted_ms": 1.0,
                                               "prompt_per_second": 8000.0, "predicted_per_second": 12000.0, "cache_n": 0}}
            return
        yield {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]}
        for token in content.split(" "):
            if self.generation_delay_s:
                await asyncio.sleep(self.generation_delay_s)
            yield {**base, "choices": [{"index": 0, "delta": {"content": token + " "}, "finish_reason": None}]}
            if self.fail_on_chat:
                raise BackendError("mock stream failure")
        prompt_tokens = max(1, len(self._messages_for_prompt(payload)[0].split()) + 8)
        completion_tokens = max(1, len(content.split()))
        yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
               "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                         "total_tokens": prompt_tokens + completion_tokens},
               "timings": {"prompt_n": prompt_tokens, "predicted_n": completion_tokens,
                           "prompt_ms": 1.0, "predicted_ms": 1.0,
                           "prompt_per_second": prompt_tokens * 1000.0, "predicted_per_second": completion_tokens * 1000.0,
                           "cache_n": 0}}

    def stream_chat(self, payload: dict[str, Any], *, timeout: float = 600.0) -> AsyncIterator[dict[str, Any]]:
        return self._chat_chunks(payload)

    async def completion(self, payload: dict[str, Any], *, timeout: float = 600.0) -> dict[str, Any]:
        self.calls.append({"kind": "completion", "payload": payload})
        if not self._loaded:
            raise BackendUnavailableError("mock backend not loaded")
        prompt = str(payload.get("prompt") or "")
        return {
            "id": _oa_id("cmpl"), "object": "text_completion", "created": int(time.time()),
            "model": payload.get("model"), "content": "mock completion",
            "choices": [{"index": 0, "text": "mock completion", "finish_reason": "stop"}],
            "stop_type": "limit",
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
            "timings": {"prompt_n": 4, "predicted_n": 2, "prompt_ms": 1.0, "predicted_ms": 1.0,
                        "prompt_per_second": 4000.0, "predicted_per_second": 2000.0, "cache_n": 0},
        }

    async def _completion_chunks(self, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        cid = _oa_id("cmpl")
        for token in ("mock", " completion"):
            yield {"id": cid, "object": "text_completion", "created": int(time.time()), "model": payload.get("model"),
                   "choices": [{"index": 0, "text": token, "finish_reason": None}]}
        yield {"id": cid, "object": "text_completion", "created": int(time.time()), "model": payload.get("model"),
               "choices": [{"index": 0, "text": "", "finish_reason": "stop"}], "stop_type": "limit",
               "timings": {"prompt_n": 4, "predicted_n": 2, "prompt_ms": 1.0, "predicted_ms": 1.0,
                           "prompt_per_second": 4000.0, "predicted_per_second": 2000.0, "cache_n": 0}}

    def stream_completion(self, payload: dict[str, Any], *, timeout: float = 600.0) -> AsyncIterator[dict[str, Any]]:
        return self._completion_chunks(payload)
