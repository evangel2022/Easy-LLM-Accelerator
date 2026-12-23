"""Model registry, GGUF inspection and memory estimation."""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config, ModelConfig, RuntimeConfig
from .gguf_inspect import GgufFormatError, inspect as inspect_gguf

MIB = 1024.0 * 1024.0
KV_CACHE_TYPE_BYTES: dict[str, float] = {
    "f16": 2.0, "q8_0": 1.0, "q5_1": 0.69, "q5_0": 0.63, "q4_1": 0.56, "q4_0": 0.53,
}


def kv_cache_factor(cache_type_k: str | None, cache_type_v: str | None) -> float:
    """Approximate KV cache byte factor relative to f16 K + f16 V."""
    fk = KV_CACHE_TYPE_BYTES.get(str(cache_type_k or "f16"), 2.0)
    fv = KV_CACHE_TYPE_BYTES.get(str(cache_type_v or "f16"), 2.0)
    return round((fk + fv) / 4.0, 4)


@dataclass
class ModelInfo:
    config: ModelConfig
    available: bool = False
    path: str = ""
    file_size_bytes: int = 0
    architecture: str | None = None
    name: str | None = None
    quant_label: str | None = None
    total_parameters: int | None = None
    block_count: int | None = None
    head_count: int | None = None
    head_count_kv: int | None = None
    head_dim: int | None = None
    context_train: int | None = None
    total_tensor_bytes: int | None = None
    token_embd_bytes: int | None = None
    model_buffer_mib: float | None = None
    kv_bytes_per_token: int | None = None
    tokenizer: str | None = None
    chat_template_chars: int | None = None
    sharded: bool | None = None
    probe_error: str | None = None
    probed_at: str | None = None

    @property
    def id(self) -> str:
        return self.config.id

    def to_api(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "object": "model",
            "created": int(time.time()),
            "owned_by": "easy-llm-accelerator",
            "display_name": self.config.display_name,
            "architecture": self.architecture,
            "quantization": self.quant_label,
            "context_length": self.context_train,
            "available": self.available,
            "path": self.path,
            "size_bytes": self.file_size_bytes,
            "ela": {
                "configured": True,
                "gguf_probed": self.probe_error is None and self.architecture is not None,
                "sharded": self.sharded,
                "kv_bytes_per_token": self.kv_bytes_per_token,
                "model_buffer_mib": self.model_buffer_mib,
            },
        }

    def memory_plan(self, n_ctx: int, runtime: RuntimeConfig, *, batch_size: int = 512,
                    strategy: str = "full_gpu", kv_cache_factor: float = 1.0) -> dict[str, Any]:
        if self.model_buffer_mib is None or self.kv_bytes_per_token is None:
            raise ValueError(f"model not probed: {self.id}")
        kv_bytes = self.kv_bytes_per_token * n_ctx * max(0.1, float(kv_cache_factor or 1.0))
        kv_mib = math.ceil(kv_bytes / MIB)
        compute = self.config.compute_estimate_mib or runtime.compute_estimate_mib
        if batch_size >= 1024:
            compute += 32.0
        buffers = self.model_buffer_mib + kv_mib + compute
        host_overhead = runtime.host_overhead_estimate_mib
        safety = runtime.safety_margin_mib
        required_free = buffers + host_overhead + safety
        return {
            "model_id": self.id,
            "strategy": strategy,
            "n_ctx": n_ctx,
            "model_buffer_mib": round(self.model_buffer_mib, 2),
            "kv_mib": kv_mib,
            "kv_bytes_per_token": self.kv_bytes_per_token,
            "kv_cache_factor": float(kv_cache_factor or 1.0),
            "compute_estimate_mib": round(compute, 2),
            "buffers_mib": round(buffers, 2),
            "host_overhead_estimate_mib": round(host_overhead, 2),
            "safety_margin_mib": round(safety, 2),
            "required_free_mib": round(required_free, 2),
            "min_free_for_partial_mib": runtime.min_free_for_partial_mib,
            "note": "estimation; admission uses live free VRAM; actual buffers are recorded after load",
        }


class ModelRegistry:
    def __init__(self, config: Config, *, probe: bool = True):
        self.config = config
        self._models: dict[str, ModelInfo] = {}
        self._probe = probe
        for mc in config.models:
            info = ModelInfo(config=mc, path=str(config.resolve_path(mc.path)))
            self._models[mc.id] = info
        if probe:
            for info in self._models.values():
                self.probe_model(info)

    def probe_model(self, info: ModelInfo) -> ModelInfo:
        p = Path(info.path)
        info.available = p.is_file()
        info.file_size_bytes = p.stat().st_size if info.available else 0
        info.probe_error = None
        if not info.available:
            info.probe_error = f"model file not found: {p}"
            return info
        try:
            data = inspect_gguf(p, compute_sha256=False)
            arch = data.get("architecture") or {}
            quant = data.get("quantization") or {}
            ident = data.get("identity") or {}
            tok = data.get("tokenizer") or {}
            tmpl = data.get("chat_template") or {}
            tensors = data.get("tensors") or []
            token_embd = sum(int(t.get("bytes", 0)) for t in tensors if "token_embd" in str(t.get("name", "")))
            total_tensor = int(quant.get("total_tensor_bytes") or 0)
            layer_count = arch.get("block_count")
            kv_heads = arch.get("head_count_kv")
            head_dim = arch.get("head_dim")
            info.architecture = ident.get("architecture") or arch.get("architecture")
            info.name = ident.get("name")
            info.quant_label = ident.get("quant_label") or quant.get("quant_label")
            info.total_parameters = quant.get("total_parameters")
            info.block_count = layer_count
            info.head_count = arch.get("head_count")
            info.head_count_kv = kv_heads
            info.head_dim = head_dim
            info.context_train = arch.get("context_length")
            info.total_tensor_bytes = total_tensor
            info.token_embd_bytes = token_embd
            info.model_buffer_mib = round(max(0, total_tensor - token_embd) / MIB, 2) if total_tensor else None
            if layer_count and kv_heads and head_dim:
                # f16 K + f16 V, all transformer layers, single sequence
                info.kv_bytes_per_token = int(2 * int(layer_count) * int(kv_heads) * int(head_dim) * 2)
            info.tokenizer = tok.get("pre") or tok.get("model")
            info.chat_template_chars = int(tmpl.get("length_chars") or 0) or None
            info.sharded = bool((data.get("sharding") or {}).get("is_sharded"))
            info.probed_at = data.get("inspected_at_utc")
        except (GgufFormatError, OSError, ValueError, KeyError) as exc:
            info.probe_error = f"{type(exc).__name__}: {exc}"
        return info

    def get(self, model_id: str) -> ModelInfo | None:
        return self._models.get(model_id)

    def require(self, model_id: str) -> ModelInfo:
        info = self._models.get(model_id)
        if info is None:
            from .errors import ModelNotFoundError
            raise ModelNotFoundError(
                f"model {model_id!r} is not configured; configured models: {', '.join(self._models) or '(none)'}",
                details={"param": "model", "configured": list(self._models)},
            )
        return info

    def list(self) -> list[ModelInfo]:
        return list(self._models.values())

    def available_ids(self) -> list[str]:
        return [m.id for m in self._models.values() if m.available]

    def default_id(self) -> str | None:
        if self.config.runtime.default_model:
            return self.config.runtime.default_model
        for m in self._models.values():
            if m.available:
                return m.id
        return None
