"""Config persistence, validation and model registry management helpers (V4)."""
from __future__ import annotations

import copy
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from .config import (
    PROFILE_STRATEGIES, SUPPORTED_STRATEGIES, Config, load_config, validate_config,
)
from .errors import ConfigError
from .gguf_inspect import GgufFormatError, inspect as inspect_gguf

MIB = 1024.0 * 1024.0

SETTABLE_KEYS: dict[str, dict[str, Any]] = {
    "server.host": {"type": "str"},
    "server.port": {"type": "int", "min": 1, "max": 65535},
    "server.log_level": {"type": "str"},
    "server.log_max_bytes": {"type": "int", "min": 0},
    "server.log_backup_count": {"type": "int", "min": 0},
    "server.api_key": {"type": "secret"},
    "runtime.idle_unload_seconds": {"type": "float", "min": 0, "max": 86400},
    "runtime.queue_timeout_seconds": {"type": "float", "min": 0.1, "max": 86400},
    "runtime.request_timeout_seconds": {"type": "float", "min": 1, "max": 86400},
    "runtime.max_queue": {"type": "int", "min": 0, "max": 256},
    "runtime.default_strategy": {"type": "strategy"},
    "runtime.default_model": {"type": "optional_str"},
    "runtime.allow_partial_offload": {"type": "bool"},
    "runtime.allow_cpu_fallback": {"type": "bool"},
    "runtime.enable_cpu_only": {"type": "bool"},
    "runtime.preload_model": {"type": "bool"},
    "runtime.monitor_interval_seconds": {"type": "float", "min": 0.2, "max": 60},
    "runtime.min_free_for_partial_mib": {"type": "float", "min": 0, "max": 100000},
    "runtime.safety_margin_mib": {"type": "float", "min": 0, "max": 100000},
    "backend.llama_server": {"type": "str"},
    "backend.cuda_dir": {"type": "str"},
    "backend.log_level": {"type": "int", "min": 0, "max": 5},
}


def read_raw(path: str | Path) -> dict[str, Any]:
    p = Path(path).resolve()
    if not p.is_file():
        raise ConfigError(f"config file not found: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {p}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a JSON object")
    return raw


def _backup_config(path: Path) -> Path | None:
    if not path.is_file():
        return None
    bdir = path.parent / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = bdir / f"{path.stem}.{stamp}.json"
    n = 1
    while target.exists():
        target = bdir / f"{path.stem}.{stamp}.{n}.json"
        n += 1
    shutil.copy2(path, target)
    backups = sorted(bdir.glob(f"{path.stem}.*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[10:]:
        try:
            old.unlink()
        except OSError:
            pass
    return target


def save_raw(path: str | Path, raw: dict[str, Any], *, validate: bool = True,
             backup: bool = True) -> dict[str, Any]:
    """Atomically validate and persist raw config. Invalid content is never written."""
    p = Path(path).resolve()
    tmp = p.with_name(p.name + ".tmp")
    text = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(text, encoding="utf-8", newline="\n")
    try:
        cfg = load_config(tmp)
        if validate:
            report = validate_config(cfg)
            if report["errors"]:
                raise ConfigError("; ".join(report["errors"]))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    backup_path = _backup_config(p) if backup else None
    os.replace(tmp, p)
    return {"path": str(p), "backup": str(backup_path) if backup_path else None}


def redact_config(raw: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(raw)
    srv = out.get("server")
    if isinstance(srv, dict) and srv.get("api_key"):
        srv["api_key"] = "***REDACTED***"
    return out


def _parse_bool(value: Any, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("true", "1", "yes", "on"):
            return True
        if v in ("false", "0", "no", "off"):
            return False
    raise ConfigError(f"{key} expects true/false, got {value!r}")


def parse_value(key: str, value: Any) -> Any:
    spec = SETTABLE_KEYS.get(key)
    if spec is None:
        raise ConfigError(f"key is not settable: {key!r}; allowed: {', '.join(sorted(SETTABLE_KEYS))}")
    t = spec["type"]
    if t == "secret":
        if value is None or (isinstance(value, str) and value.strip().lower() in ("generate", "random")):
            return secrets.token_urlsafe(24)
        if isinstance(value, str) and value.strip().lower() in ("none", "null", ""):
            return None
        if not isinstance(value, str) or len(value) < 8:
            raise ConfigError("server.api_key requires a string of at least 8 characters (or 'generate'/'null')")
        return value
    if t == "optional_str":
        if value is None or (isinstance(value, str) and value.strip().lower() in ("none", "null", "")):
            return None
        return str(value)
    if t == "bool":
        return _parse_bool(value, key)
    if t == "strategy":
        v = str(value).strip().lower()
        if v not in SUPPORTED_STRATEGIES:
            raise ConfigError(f"{key} must be one of {sorted(SUPPORTED_STRATEGIES)}")
        return v
    if t == "int":
        try:
            v = int(value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{key} expects an integer, got {value!r}") from exc
        if str(value).strip() not in (str(v), f"+{v}"):
            raise ConfigError(f"{key} expects an integer, got {value!r}")
        if "min" in spec and v < spec["min"]:
            raise ConfigError(f"{key} must be >= {spec['min']}")
        if "max" in spec and v > spec["max"]:
            raise ConfigError(f"{key} must be <= {spec['max']}")
        return v
    if t == "float":
        try:
            v = float(value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{key} expects a number, got {value!r}") from exc
        if "min" in spec and v < spec["min"]:
            raise ConfigError(f"{key} must be >= {spec['min']}")
        if "max" in spec and v > spec["max"]:
            raise ConfigError(f"{key} must be <= {spec['max']}")
        return v
    return str(value)


def set_value(path: str | Path, key: str, raw_value: Any) -> dict[str, Any]:
    raw = read_raw(path)
    sections = key.split(".")
    if len(sections) != 2:
        raise ConfigError("key must use the form section.name")
    section, name = sections
    if section not in raw or not isinstance(raw[section], dict):
        raw[section] = {}
    old = raw[section].get(name)
    new = parse_value(key, raw_value)
    raw[section][name] = new
    saved = save_raw(path, raw)
    result = {"key": key, "old": ("***" if key == "server.api_key" and old else old),
              "new": ("***" if key == "server.api_key" else new), "backup": saved["backup"]}
    if key == "server.api_key" and isinstance(raw_value, str) and raw_value.strip().lower() in ("generate", "random"):
        result["generated"] = new
        result["note"] = "Store this API key now; it is not shown again by `ela config show`."
    return result


def validate_file(path: str | Path, *, strict: bool = False) -> dict[str, Any]:
    try:
        cfg = load_config(path)
        rep = validate_config(cfg, strict=strict)
        rep["config"] = str(cfg.path)
        rep["root"] = str(cfg.root)
        return rep
    except ConfigError as exc:
        return {"ok": False, "errors": [str(exc)], "warnings": [], "checks": {}, "config": str(Path(path).resolve())}


def _probe_summary(path: Path) -> dict[str, Any]:
    data = inspect_gguf(path, compute_sha256=False)
    arch = data.get("architecture") or {}
    quant = data.get("quantization") or {}
    ident = data.get("identity") or {}
    tmpl = data.get("chat_template") or {}
    tensors = data.get("tensors") or []
    token_embd = sum(int(t.get("bytes", 0)) for t in tensors if "token_embd" in str(t.get("name", "")))
    total_tensor = int(quant.get("total_tensor_bytes") or 0)
    layers = arch.get("block_count")
    kv_heads = arch.get("head_count_kv")
    head_dim = arch.get("head_dim")
    kv = int(2 * int(layers) * int(kv_heads) * int(head_dim) * 2) if layers and kv_heads and head_dim else None
    return {
        "path": str(path), "size_bytes": path.stat().st_size,
        "architecture": ident.get("architecture") or arch.get("architecture"),
        "name": ident.get("name"), "quantization": ident.get("quant_label") or quant.get("quant_label"),
        "block_count": layers, "head_count": arch.get("head_count"), "head_count_kv": kv_heads,
        "head_dim": head_dim, "context_train": arch.get("context_length"),
        "model_buffer_mib": round(max(0, total_tensor - token_embd) / MIB, 2) if total_tensor else None,
        "token_embd_mib": round(token_embd / MIB, 2),
        "kv_bytes_per_token_f16": kv,
        "sharded": bool((data.get("sharding") or {}).get("is_sharded")),
        "chat_template_chars": int(tmpl.get("length_chars") or 0) or None,
        "total_parameters": quant.get("total_parameters"),
    }


def probe_path(path: str | Path) -> dict[str, Any]:
    p = Path(path).resolve()
    if not p.is_file():
        raise ConfigError(f"model file not found: {p}")
    try:
        return _probe_summary(p)
    except GgufFormatError as exc:
        raise ConfigError(f"not a readable GGUF model: {exc}") from exc


def _slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-._").lower()
    return s[:64] or "model"


def add_model(config_path: str | Path, model_file: str | Path, *, model_id: str | None = None, display_name: str | None = None,
              template_file: str | None = None, default_max_tokens: int = 512,
              compute_estimate_mib: float | None = None, notes: str = "") -> dict[str, Any]:
    cfg_path = Path(config_path).resolve()
    raw = read_raw(cfg_path)
    root = cfg_path.parent.parent if cfg_path.parent.name.lower() == "config" else cfg_path.parent
    root = Path(os.environ.get("ELA_HOME", str(root))).resolve()
    models = raw.setdefault("models", [])
    if not isinstance(models, list):
        raise ConfigError("config 'models' must be a list")

    if not model_id:
        model_id = _slug(Path(display_name).stem if display_name else "model")
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$", model_id):
        raise ConfigError(f"model id {model_id!r} must match ^[A-Za-z0-9][A-Za-z0-9._-]{{1,63}}$")
    if any(str(m.get("id")) == model_id for m in models if isinstance(m, dict)):
        raise ConfigError(f"model id already exists: {model_id}")
    if default_max_tokens < 1:
        raise ConfigError("default_max_tokens must be >= 1")

    # model_file is the GGUF file
    gp = Path(model_file).resolve()
    if not gp.is_file():
        raise ConfigError(f"model file not found: {gp}")
    # resolve an optional relative path relative to the caller's cwd / config root
    try:
        probe = _probe_summary(gp)
    except GgufFormatError as exc:
        raise ConfigError(f"not a readable GGUF model: {exc}") from exc
    if any(Path(str(m.get("path", ""))).resolve() == gp for m in models if isinstance(m, dict) and m.get("path")):
        raise ConfigError(f"this model file is already registered: {gp}")
    entry: dict[str, Any] = {
        "id": model_id,
        "display_name": display_name or probe.get("name") or model_id,
        "path": str(gp),
        "architecture": probe.get("architecture"),
        "context_length": min(int(probe.get("context_train") or 8192), 8192),
        "default_max_tokens": int(default_max_tokens),
        "notes": notes or "Added via `ela models add`; verified GGUF metadata by ELA.",
    }
    if compute_estimate_mib is not None:
        if compute_estimate_mib < 0:
            raise ConfigError("compute_estimate_mib must be >= 0")
        entry["compute_estimate_mib"] = float(compute_estimate_mib)
    if template_file:
        tp = Path(template_file)
        if not tp.is_absolute():
            tp = (Path.cwd() / tp).resolve()
        if not tp.is_file():
            raise ConfigError(f"chat template file not found: {tp}")
        try:
            rel = tp.relative_to(root)
            entry["chat_template_file"] = rel.as_posix()
        except ValueError:
            entry["chat_template_file"] = str(tp)
    models.append(entry)
    rt = raw.setdefault("runtime", {})
    if isinstance(rt, dict) and not rt.get("default_model"):
        rt["default_model"] = model_id
    saved = save_raw(cfg_path, raw)
    return {"added": entry, "config": str(cfg_path), "backup": saved["backup"],
            "note": "Restart the running Runtime (ela stop / start) to apply config changes."}


def remove_model(path: str | Path, model_id: str) -> dict[str, Any]:
    cfg_path = Path(path).resolve()
    raw = read_raw(cfg_path)
    models = raw.get("models", [])
    if not isinstance(models, list):
        raise ConfigError("config 'models' must be a list")
    before = len(models)
    kept = [m for m in models if not (isinstance(m, dict) and m.get("id") == model_id)]
    if len(kept) == before:
        raise ConfigError(f"model id not found: {model_id}")
    raw["models"] = kept
    rt = raw.setdefault("runtime", {})
    if isinstance(rt, dict) and rt.get("default_model") == model_id:
        rt["default_model"] = kept[0].get("id") if kept and isinstance(kept[0], dict) else None
    saved = save_raw(cfg_path, raw)
    return {"removed": model_id, "remaining": [m.get("id") for m in kept if isinstance(m, dict)],
            "config": str(cfg_path), "backup": saved["backup"],
            "note": "Only the configuration entry was removed; the model file on disk was NOT touched. Restart the Runtime to apply."}


def config_summary(cfg: Config) -> dict[str, Any]:
    return {
        "path": str(cfg.path), "root": str(cfg.root),
        "server": {"host": cfg.server.host, "port": cfg.server.port, "api_key": "***REDACTED***" if cfg.server.api_key else None,
                   "log_level": cfg.server.log_level, "log_max_bytes": cfg.server.log_max_bytes,
                   "log_backup_count": cfg.server.log_backup_count},
        "runtime": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(cfg.runtime).items()},
        "backend": vars(cfg.backend),
        "profiles": list(cfg.profiles), "models": [m.id for m in cfg.models],
        "strategies": sorted(SUPPORTED_STRATEGIES),
        "profile_strategies": list(PROFILE_STRATEGIES),
    }
