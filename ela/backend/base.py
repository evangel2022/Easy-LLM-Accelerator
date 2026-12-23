"""Backend interface shared by llama.cpp and future Safetensors/HF backends."""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from ..errors import BackendUnavailableError


@dataclass
class BackendLoadSpec:
    model_id: str
    model_path: str
    model_architecture: str | None
    profile: str
    n_ctx: int
    ngl: str | int = "all"
    fit: str = "off"
    fit_target_mib: int = 256
    batch_size: int = 512
    ubatch_size: int = 512
    threads: int = 10
    threads_batch: int = 10
    cache_prompt: bool = True
    cache_ram_mib: int = 1024
    flash_attn: str = "on"
    cache_type_k: str | None = None
    cache_type_v: str | None = None
    chat_template_file: str | None = None
    extra_args: list[str] = field(default_factory=list)
    startup_timeout_s: float = 180.0
    log_dir: str | None = None


@dataclass
class BackendLoadResult:
    loaded: bool
    model_id: str
    startup_s: float
    base_url: str
    pid: int | None = None
    n_ctx: int | None = None
    offload: dict[str, Any] = field(default_factory=dict)
    buffers: dict[str, Any] = field(default_factory=dict)
    props: dict[str, Any] = field(default_factory=dict)
    log_path: str | None = None
    console_path: str | None = None
    command: list[str] = field(default_factory=list)
    actual_gpu_used_mib: float | None = None
    error: str | None = None
    started_at: float = field(default_factory=time.time)


class Backend(ABC):
    name = "abstract"

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def health(self) -> dict[str, Any]: ...

    @abstractmethod
    async def load(self, spec: BackendLoadSpec) -> BackendLoadResult: ...

    @abstractmethod
    async def unload(self) -> None: ...

    @property
    @abstractmethod
    def loaded_model_id(self) -> str | None: ...

    @property
    @abstractmethod
    def backend_pid(self) -> int | None: ...

    @abstractmethod
    async def props(self) -> dict[str, Any]: ...

    @abstractmethod
    async def tokenize(self, text: str, add_special: bool = False) -> list[int]: ...

    @abstractmethod
    async def detokenize(self, tokens: list[int]) -> str: ...

    @abstractmethod
    async def apply_template(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                             add_generation_prompt: bool = True) -> str: ...

    @abstractmethod
    async def chat(self, payload: dict[str, Any], *, timeout: float = 600.0) -> dict[str, Any]: ...

    @abstractmethod
    def stream_chat(self, payload: dict[str, Any], *, timeout: float = 600.0) -> AsyncIterator[dict[str, Any]]: ...

    @abstractmethod
    async def completion(self, payload: dict[str, Any], *, timeout: float = 600.0) -> dict[str, Any]: ...

    @abstractmethod
    def stream_completion(self, payload: dict[str, Any], *, timeout: float = 600.0) -> AsyncIterator[dict[str, Any]]: ...
