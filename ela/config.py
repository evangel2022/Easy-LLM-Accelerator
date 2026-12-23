"""Configuration loading and validation for Easy LLM Accelerator."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConfigError

SUPPORTED_STRATEGIES = {"auto", "full_gpu", "low_vram", "max_perf", "cpu_only", "long_context",
                        "long_context_q8", "hybrid"}
EXPLICIT_ONLY_STRATEGIES = {"max_perf", "cpu_only", "long_context", "long_context_q8", "hybrid"}
PROFILE_STRATEGIES = ("full_gpu", "low_vram", "max_perf", "cpu_only", "long_context", "long_context_q8", "hybrid")
VALID_LOG_LEVELS = {"critical", "error", "warning", "info", "debug", "trace"}
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "full_gpu": {
        "n_ctx": 4096, "ngl": "all", "fit": "off", "fit_target_mib": 256,
        "batch_size": 512, "ubatch_size": 512, "threads": 10, "threads_batch": 10,
        "cache_prompt": True, "cache_ram_mib": 1024, "flash_attn": "on",
    },
    "low_vram": {
        "n_ctx": 2048, "ngl": "all", "fit": "on", "fit_target_mib": 256,
        "batch_size": 512, "ubatch_size": 512, "threads": 10, "threads_batch": 10,
        "cache_prompt": True, "cache_ram_mib": 512, "flash_attn": "on",
    },
    "max_perf": {
        "n_ctx": 2048, "ngl": "all", "fit": "on", "fit_target_mib": 256,
        "batch_size": 2048, "ubatch_size": 1024, "threads": 10, "threads_batch": 10,
        "cache_prompt": True, "cache_ram_mib": 1024, "flash_attn": "on",
    },
    "long_context": {
        "n_ctx": 4096, "ngl": "all", "fit": "on", "fit_target_mib": 256,
        "batch_size": 512, "ubatch_size": 512, "threads": 10, "threads_batch": 10,
        "cache_prompt": True, "cache_ram_mib": 1024, "flash_attn": "on",
        "cache_type_k": None, "cache_type_v": None,
    },
    "long_context_q8": {
        "n_ctx": 4096, "ngl": "all", "fit": "on", "fit_target_mib": 256,
        "batch_size": 512, "ubatch_size": 512, "threads": 10, "threads_batch": 10,
        "cache_prompt": True, "cache_ram_mib": 1024, "flash_attn": "on",
        "cache_type_k": "q8_0", "cache_type_v": "q8_0",
    },
    "hybrid": {
        "n_ctx": 2048, "ngl": 16, "fit": "off", "fit_target_mib": 256,
        "batch_size": 256, "ubatch_size": 256, "threads": 10, "threads_batch": 10,
        "cache_prompt": True, "cache_ram_mib": 512, "flash_attn": "auto",
        "cache_type_k": None, "cache_type_v": None,
    },
    "cpu_only": {
        "n_ctx": 2048, "ngl": 0, "fit": "off", "fit_target_mib": 256,
        "batch_size": 256, "ubatch_size": 256, "threads": 10, "threads_batch": 10,
        "cache_prompt": True, "cache_ram_mib": 512, "flash_attn": "auto",
    },
}


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    api_key: str | None = None
    log_level: str = "info"
    log_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 3

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ServerConfig":
        return cls(
            host=str(d.get("host", "127.0.0.1")),
            port=int(d.get("port", 8765)),
            api_key=d.get("api_key"),
            log_level=str(d.get("log_level", "info")).lower(),
            log_max_bytes=int(d.get("log_max_bytes", 5 * 1024 * 1024)),
            log_backup_count=int(d.get("log_backup_count", 3)),
        )


@dataclass
class RuntimeConfig:
    data_dir: Path
    log_dir: Path
    default_model: str | None = None
    idle_unload_seconds: float = 300.0
    queue_timeout_seconds: float = 120.0
    max_queue: int = 8
    request_timeout_seconds: float = 600.0
    backend_startup_timeout_seconds: float = 180.0
    monitor_interval_seconds: float = 1.0
    default_strategy: str = "auto"
    allow_partial_offload: bool = True
    allow_cpu_fallback: bool = False
    enable_cpu_only: bool = True
    min_free_for_partial_mib: float = 1536.0
    safety_margin_mib: float = 384.0
    host_overhead_estimate_mib: float = 256.0
    compute_estimate_mib: float = 160.0
    log_requests: bool = True
    log_prompts: bool = False
    preload_model: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any], root: Path) -> "RuntimeConfig":
        data_dir = Path(d.get("data_dir", "runtime_data"))
        log_dir = Path(d.get("log_dir", "logs"))
        if not data_dir.is_absolute():
            data_dir = root / data_dir
        if not log_dir.is_absolute():
            log_dir = root / log_dir
        return cls(
            data_dir=data_dir, log_dir=log_dir,
            default_model=d.get("default_model"),
            idle_unload_seconds=float(d.get("idle_unload_seconds", 300.0)),
            queue_timeout_seconds=float(d.get("queue_timeout_seconds", 120.0)),
            max_queue=int(d.get("max_queue", 8)),
            request_timeout_seconds=float(d.get("request_timeout_seconds", 600.0)),
            backend_startup_timeout_seconds=float(d.get("backend_startup_timeout_seconds", 180.0)),
            monitor_interval_seconds=float(d.get("monitor_interval_seconds", 1.0)),
            default_strategy=str(d.get("default_strategy", "auto")).strip().lower(),
            allow_partial_offload=bool(d.get("allow_partial_offload", True)),
            allow_cpu_fallback=bool(d.get("allow_cpu_fallback", False)),
            enable_cpu_only=bool(d.get("enable_cpu_only", True)),
            min_free_for_partial_mib=float(d.get("min_free_for_partial_mib", 1536.0)),
            safety_margin_mib=float(d.get("safety_margin_mib", 384.0)),
            host_overhead_estimate_mib=float(d.get("host_overhead_estimate_mib", 256.0)),
            compute_estimate_mib=float(d.get("compute_estimate_mib", 160.0)),
            log_requests=bool(d.get("log_requests", True)),
            log_prompts=bool(d.get("log_prompts", False)),
            preload_model=bool(d.get("preload_model", False)),
        )


@dataclass
class BackendConfig:
    type: str = "llama_cpp"
    llama_server: str = "auto"
    cuda_dir: str = "auto"
    log_level: int = 4
    extra_args: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "BackendConfig":
        return cls(
            type=str(d.get("type", "llama_cpp")),
            llama_server=str(d.get("llama_server", "auto")),
            cuda_dir=str(d.get("cuda_dir", "auto")),
            log_level=int(d.get("log_level", 4)),
            extra_args=[str(x) for x in d.get("extra_args", [])],
        )


@dataclass
class ModelConfig:
    id: str
    display_name: str
    path: str
    architecture: str | None = None
    context_length: int | None = None
    default_max_tokens: int = 1024
    chat_template_file: str | None = None
    notes: str = ""
    compute_estimate_mib: float | None = None
    cache_prompt: bool | None = None
    enabled: bool = True

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ModelConfig":
        if not d.get("id") or not d.get("path"):
            raise ConfigError("each model requires id and path")
        return cls(
            id=str(d["id"]),
            display_name=str(d.get("display_name", d["id"])),
            path=str(d["path"]),
            architecture=d.get("architecture"),
            context_length=int(d["context_length"]) if d.get("context_length") is not None else None,
            default_max_tokens=int(d.get("default_max_tokens", 1024)),
            chat_template_file=d.get("chat_template_file"),
            notes=str(d.get("notes", "")),
            compute_estimate_mib=float(d["compute_estimate_mib"]) if d.get("compute_estimate_mib") is not None else None,
            cache_prompt=d.get("cache_prompt"),
            enabled=bool(d.get("enabled", True)),
        )


@dataclass
class Config:
    path: Path
    root: Path
    server: ServerConfig
    runtime: RuntimeConfig
    backend: BackendConfig
    profiles: dict[str, dict[str, Any]]
    models: list[ModelConfig]

    def resolve_path(self, p: str | Path) -> Path:
        q = Path(p)
        return q if q.is_absolute() else (self.root / q).resolve()

    def profile(self, name: str) -> dict[str, Any]:
        if name not in self.profiles:
            raise ConfigError(f"unknown profile: {name}")
        return dict(self.profiles[name])


def load_config(path: str | Path) -> Config:
    p = Path(path).resolve()
    if not p.is_file():
        raise ConfigError(f"config file not found: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {p}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config root must be a JSON object: {p}")
    for section in ("server", "runtime", "backend", "profiles"):
        if section in raw and not isinstance(raw[section], dict):
            raise ConfigError(f"config section {section!r} must be an object")
    if "models" in raw and not isinstance(raw["models"], list):
        raise ConfigError("config section 'models' must be a list")
    root = p.parent.parent if p.parent.name.lower() == "config" else p.parent
    root = Path(os.environ.get("ELA_HOME", str(root))).resolve()
    try:
        server = ServerConfig.from_dict(raw.get("server", {}))
        runtime = RuntimeConfig.from_dict(raw.get("runtime", {}), root)
        backend = BackendConfig.from_dict(raw.get("backend", {}))
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"invalid config value: {exc}") from exc
    profiles = {k: dict(v) for k, v in DEFAULT_PROFILES.items()}
    for name, overrides in (raw.get("profiles") or {}).items():
        if name not in profiles:
            profiles[name] = {}
        profiles[name] = _deep_merge(profiles[name], overrides)
    models: list[ModelConfig] = []
    seen = set()
    for idx, md in enumerate(raw.get("models", [])):
        if not isinstance(md, dict):
            raise ConfigError(f"models[{idx}] must be an object")
        mc = ModelConfig.from_dict(md)
        if mc.id in seen:
            raise ConfigError(f"duplicate model id: {mc.id}")
        seen.add(mc.id)
        models.append(mc)
    if server.host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("for MVP safety server.host must bind to loopback (127.0.0.1/localhost/::1)")
    cfg = Config(path=p, root=root, server=server, runtime=runtime, backend=backend, profiles=profiles, models=models)
    report = validate_config(cfg)
    if report["errors"]:
        raise ConfigError("; ".join(report["errors"]))
    return cfg


def _num(value: Any, field_name: str, *, integer: bool = False, minimum: float | None = None,
         maximum: float | None = None) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{field_name} must be a number")
    if integer and int(value) != value:
        raise ConfigError(f"{field_name} must be an integer")
    number = int(value) if integer else float(value)
    if minimum is not None and number < minimum:
        raise ConfigError(f"{field_name} must be >= {minimum}")
    if maximum is not None and number > maximum:
        raise ConfigError(f"{field_name} must be <= {maximum}")
    return number


def validate_config(cfg: Config, *, strict: bool = False) -> dict[str, Any]:
    """Validate a loaded Config. Structural errors are always fatal in load_config();
    missing model files are warnings unless strict=True or the caller treats them as errors.
    Returns {"ok", "errors", "warnings", "checks"}.
    """
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}

    if not (isinstance(cfg.server.port, int) and 1 <= cfg.server.port <= 65535):
        errors.append(f"server.port must be an integer between 1 and 65535 (got {cfg.server.port!r})")
    if cfg.server.log_level not in VALID_LOG_LEVELS:
        errors.append(f"server.log_level must be one of {sorted(VALID_LOG_LEVELS)} (got {cfg.server.log_level!r})")
    if cfg.server.log_max_bytes < 0:
        errors.append("server.log_max_bytes must be >= 0")
    if cfg.server.log_backup_count < 0:
        errors.append("server.log_backup_count must be >= 0")
    if cfg.server.api_key is not None and (not isinstance(cfg.server.api_key, str) or len(cfg.server.api_key) < 8):
        errors.append("server.api_key must be null or a string with at least 8 characters")

    rt = cfg.runtime
    try:
        _num(rt.idle_unload_seconds, "runtime.idle_unload_seconds", minimum=0, maximum=86400)
        _num(rt.queue_timeout_seconds, "runtime.queue_timeout_seconds", minimum=0.1, maximum=86400)
        _num(rt.request_timeout_seconds, "runtime.request_timeout_seconds", minimum=1, maximum=86400)
        _num(rt.backend_startup_timeout_seconds, "runtime.backend_startup_timeout_seconds", minimum=5, maximum=1800)
        _num(rt.monitor_interval_seconds, "runtime.monitor_interval_seconds", minimum=0.2, maximum=60)
        _num(rt.max_queue, "runtime.max_queue", integer=True, minimum=0, maximum=256)
        _num(rt.min_free_for_partial_mib, "runtime.min_free_for_partial_mib", minimum=0, maximum=100000)
        _num(rt.safety_margin_mib, "runtime.safety_margin_mib", minimum=0, maximum=100000)
        _num(rt.host_overhead_estimate_mib, "runtime.host_overhead_estimate_mib", minimum=0, maximum=100000)
        _num(rt.compute_estimate_mib, "runtime.compute_estimate_mib", minimum=0, maximum=100000)
    except ConfigError as exc:
        errors.append(str(exc))
    if rt.default_strategy not in SUPPORTED_STRATEGIES:
        errors.append(f"runtime.default_strategy must be one of {sorted(SUPPORTED_STRATEGIES)} (got {rt.default_strategy!r})")
    if cfg.backend.type not in ("llama_cpp", "mock"):
        errors.append(f"backend.type must be 'llama_cpp' or 'mock' (got {cfg.backend.type!r})")
    if cfg.backend.log_level < 0 or cfg.backend.log_level > 5:
        errors.append("backend.log_level must be between 0 and 5")
    for label, pth in (("runtime.log_dir", cfg.runtime.log_dir), ("runtime.data_dir", cfg.runtime.data_dir)):
        try:
            if pth.exists() and not pth.is_dir():
                errors.append(f"{label} points to a file, not a directory: {pth}")
        except OSError as exc:
            errors.append(f"{label} is not accessible: {exc}")

    for name in PROFILE_STRATEGIES:
        if name not in cfg.profiles:
            errors.append(f"profile {name!r} is required (strategies map 1:1 to profiles)")
    for name, prof in cfg.profiles.items():
        try:
            _num(prof.get("n_ctx", 4096), f"profiles.{name}.n_ctx", integer=True, minimum=256, maximum=131072)
            batch = _num(prof.get("batch_size", 512), f"profiles.{name}.batch_size", integer=True, minimum=1, maximum=16384)
            ubatch = _num(prof.get("ubatch_size", 512), f"profiles.{name}.ubatch_size", integer=True, minimum=1, maximum=16384)
            if ubatch > batch:
                errors.append(f"profiles.{name}.ubatch_size ({ubatch}) must be <= batch_size ({batch})")
            _num(prof.get("threads", 10), f"profiles.{name}.threads", integer=True, minimum=1, maximum=128)
            _num(prof.get("threads_batch", 10), f"profiles.{name}.threads_batch", integer=True, minimum=1, maximum=128)
            _num(prof.get("fit_target_mib", 256), f"profiles.{name}.fit_target_mib", integer=True, minimum=16, maximum=100000)
            _num(prof.get("cache_ram_mib", 512), f"profiles.{name}.cache_ram_mib", integer=True, minimum=0, maximum=100000)
            if str(prof.get("fit", "off")) not in ("on", "off"):
                errors.append(f"profiles.{name}.fit must be 'on' or 'off'")
            if str(prof.get("flash_attn", "on")) not in ("on", "off", "auto"):
                errors.append(f"profiles.{name}.flash_attn must be 'on', 'off' or 'auto'")
            ngl = prof.get("ngl", "all")
            if ngl != "all" and (isinstance(ngl, bool) or not isinstance(ngl, int) or ngl < 0):
                errors.append(f"profiles.{name}.ngl must be 'all' or a non-negative integer")
            for ck in ("cache_type_k", "cache_type_v"):
                val = prof.get(ck)
                if val not in (None, "f16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1"):
                    errors.append(f"profiles.{name}.{ck} unsupported: {val!r}")
            if (prof.get("cache_type_k") not in (None, "f16") or prof.get("cache_type_v") not in (None, "f16")) \
                    and str(prof.get("flash_attn", "on")) != "on":
                errors.append(f"profiles.{name}: quantized KV cache requires flash_attn='on' (llama.cpp requirement)")
        except ConfigError as exc:
            errors.append(str(exc))
    if not isinstance(cfg.profiles, dict) or not cfg.profiles:
        errors.append("profiles must be a non-empty object")

    seen_ids: set[str] = set()
    for mc in cfg.models:
        if not _MODEL_ID_RE.match(mc.id):
            errors.append(f"model id {mc.id!r} must match {_MODEL_ID_RE.pattern}")
        if mc.id in seen_ids:
            errors.append(f"duplicate model id: {mc.id}")
        seen_ids.add(mc.id)
        if mc.default_max_tokens < 1:
            errors.append(f"model {mc.id}: default_max_tokens must be >= 1")
        if mc.compute_estimate_mib is not None and mc.compute_estimate_mib < 0:
            errors.append(f"model {mc.id}: compute_estimate_mib must be >= 0")
        if mc.chat_template_file:
            tp = cfg.resolve_path(mc.chat_template_file)
            if not tp.is_file():
                errors.append(f"model {mc.id}: chat_template_file not found: {tp}")
        mp = cfg.resolve_path(mc.path)
        if not mp.is_file():
            warnings.append(f"model {mc.id}: file not found: {mp} (configured, but requests will fail until supplied)")
        elif mp.stat().st_size < 1024:
            warnings.append(f"model {mc.id}: file is unusually small ({mp.stat().st_size} bytes): {mp}")
    if rt.default_model and rt.default_model not in seen_ids:
        errors.append(f"runtime.default_model {rt.default_model!r} is not configured")
    if rt.default_model is None and cfg.models:
        warnings.append("runtime.default_model is null; the first configured model will be used")

    checks = {
        "strategies": sorted(SUPPORTED_STRATEGIES),
        "models": len(cfg.models),
        "profiles": sorted(cfg.profiles),
        "default_strategy": rt.default_strategy,
        "default_model": rt.default_model,
        "server": {"host": cfg.server.host, "port": cfg.server.port, "auth": bool(cfg.server.api_key)},
        "model_paths_missing": [mc.id for mc in cfg.models if not cfg.resolve_path(mc.path).is_file()],
    }
    return {"ok": not errors and not (strict and warnings), "errors": errors, "warnings": warnings, "checks": checks}
