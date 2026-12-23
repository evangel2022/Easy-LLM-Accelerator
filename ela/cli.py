"""Command line interface for Easy LLM Accelerator."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from . import __version__
from .backend.llama_cpp import LlamaCppBackend
from .config import SUPPORTED_STRATEGIES, load_config, validate_config
from . import config_tools
from .models import ModelRegistry
from .resources import NvmlGpu
from .runtime import Runtime, create_backend, resolve_backend_paths

log = logging.getLogger("ela.cli")
DEFAULT_CONFIG = "config/runtime.json"


def _config(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    env = os.environ.get("ELA_CONFIG")
    if env:
        return Path(env)
    return Path(DEFAULT_CONFIG)


def _setup_logging(config, verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else getattr(logging, str(config.server.log_level).upper(), logging.INFO)
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    log_dir = config.runtime.log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        if config.server.log_max_bytes > 0 and config.server.log_backup_count > 0:
            handlers.append(logging.handlers.RotatingFileHandler(
                log_dir / "ela.log", maxBytes=config.server.log_max_bytes,
                backupCount=config.server.log_backup_count, encoding="utf-8"))
        else:
            handlers.append(logging.FileHandler(log_dir / "ela.log", encoding="utf-8"))
    except Exception:
        pass
    logging.basicConfig(level=level, format=fmt, handlers=handlers, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.INFO)


def _base_url(args) -> str:
    if getattr(args, "base_url", None):
        return args.base_url.rstrip("/")
    host = getattr(args, "host", None) or "127.0.0.1"
    port = getattr(args, "port", None) or 8765
    return f"http://{host}:{port}"


def _headers(config=None) -> dict[str, str]:
    if config is not None and config.server.api_key:
        return {"Authorization": f"Bearer {config.server.api_key}"}
    return {}


def _cli_headers(args) -> dict[str, str]:
    """Resolve API key for CLI calls from the configured runtime, when available."""
    try:
        cfg = load_config(_config(getattr(args, "config", None)))
        return _headers(cfg)
    except Exception:
        return {}


def cmd_version(args) -> int:
    print(f"Easy LLM Accelerator {__version__}")
    return 0


def cmd_doctor(args) -> int:
    try:
        cfg = load_config(_config(args.config))
    except Exception as exc:  # noqa: BLE001
        print(f"config FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        if getattr(args, "json", False):
            _print_json({"ok": False, "errors": [f"config: {exc}"], "warnings": []})
        return 2
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}
    report = validate_config(cfg)
    errors += report["errors"]
    warnings += report["warnings"]
    checks["config"] = {"path": str(cfg.path), "root": str(cfg.root), "valid": not report["errors"],
                        "models": len(cfg.models), "profiles": sorted(cfg.profiles),
                        "default_strategy": cfg.runtime.default_strategy}
    # Python dependencies
    missing_deps = []
    for mod in ("fastapi", "uvicorn", "httpx", "pydantic"):
        try:
            __import__(mod)
        except Exception:  # noqa: BLE001
            missing_deps.append(mod)
    checks["dependencies"] = {"ok": not missing_deps, "missing": missing_deps, "python": sys.version.split()[0]}
    if missing_deps:
        errors.append(f"missing Python dependencies: {', '.join(missing_deps)}; run: {sys.executable} -m pip install -r requirements.txt")
    # backend
    exe = None
    try:
        exe, cuda = resolve_backend_paths(cfg)
        checks["backend"] = {"ok": True, "llama_server": exe, "cuda_dir": cuda,
                             "exists": Path(exe).is_file(), "type": cfg.backend.type}
        if not Path(exe).is_file():
            errors.append(f"llama-server not found: {exe}")
    except Exception as exc:  # noqa: BLE001
        checks["backend"] = {"ok": False, "error": str(exc)}
        errors.append(f"backend resolution failed: {exc}")
    # GPU
    gpu_reader = NvmlGpu()
    try:
        gpu = gpu_reader.snapshot()
    finally:
        gpu_reader.close()
    checks["gpu"] = {k: gpu.get(k) for k in ("available", "gpu_name", "total_mib", "free_mib", "driver_version",
                                             "compute_capability", "gpu_util_pct", "temperature_c")}
    if not gpu.get("available"):
        warnings.append("NVML GPU query unavailable; GPU admission strategies will refuse, explicit cpu_only may still work")
    elif isinstance(gpu.get("free_mib"), (int, float)) and gpu["free_mib"] < cfg.runtime.min_free_for_partial_mib:
        warnings.append(f"free VRAM {gpu['free_mib']:.0f} MiB is below min_free_for_partial_mib {cfg.runtime.min_free_for_partial_mib:.0f}; GPU strategies may be refused (cpu_only explicit may work)")
    # models (probe)
    reg = ModelRegistry(cfg)
    model_rows = []
    for m in reg.list():
        row = {"id": m.id, "available": m.available, "architecture": m.architecture,
               "quantization": m.quant_label, "context_train": m.context_train,
               "model_buffer_mib": m.model_buffer_mib, "kv_bytes_per_token": m.kv_bytes_per_token,
               "error": m.probe_error}
        model_rows.append(row)
        if not m.available:
            warnings.append(f"model {m.id}: {m.probe_error}")
        elif m.probe_error:
            warnings.append(f"model {m.id}: GGUF probe failed: {m.probe_error}")
    checks["models"] = model_rows
    if not model_rows:
        warnings.append("no models configured; add one with: ela models add --file <model.gguf> --id <id>")
    # log dir writable
    try:
        cfg.runtime.log_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg.runtime.log_dir / ".doctor_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks["log_dir"] = {"ok": True, "path": str(cfg.runtime.log_dir)}
        checks["data_dir"] = {"ok": True, "path": str(cfg.runtime.data_dir)}
    except Exception as exc:  # noqa: BLE001
        checks["log_dir"] = {"ok": False, "error": str(exc)}
        errors.append(f"log/data directory is not writable: {exc}")
    # running service / port
    dport = int(args.port) if getattr(args, "port", None) else cfg.server.port
    dhost = getattr(args, "host", None) or cfg.server.host
    running = _probe_running(dhost, dport)
    if running:
        checks["service"] = {"running": True, "base_url": _health_url(dhost, dport),
                             "status": running.get("status"), "version": running.get("version")}
    else:
        free, err = _port_available(dhost, dport)
        checks["service"] = {"running": False, "port": dport, "port_available": free, "error": err}
        if not free:
            errors.append(f"port {dport} is already in use by another process: {err}")
    checks["auth"] = {"api_key_configured": bool(cfg.server.api_key)}
    if not cfg.server.api_key:
        warnings.append("server.api_key is not configured; API is loopback-only. Set `ela config set server.api_key generate` if other local users must not call it.")
    ok = not errors
    if getattr(args, "json", False):
        _print_json({"ok": ok, "version": __version__, "errors": errors, "warnings": warnings, "checks": checks})
        return 0 if ok else 1
    print(f"Easy LLM Accelerator {__version__} doctor")
    print(f"config: {cfg.path}")
    print(f"root:   {cfg.root}")
    print(f"llama-server: {checks.get('backend', {}).get('llama_server', '(unresolved)')}")
    print(f"cuda_dir:     {checks.get('backend', {}).get('cuda_dir') or '(none; CPU/other backend or DLLs on PATH)'}")
    print(f"gpu: {gpu.get('gpu_name')} total={gpu.get('total_mib')} MiB free={gpu.get('free_mib')} MiB "
          f"driver={gpu.get('driver_version')} cc={gpu.get('compute_capability')} available={gpu.get('available')}")
    for m in model_rows:
        print(f"model {m['id']}: available={m['available']} arch={m['architecture']} quant={m['quantization']} "
              f"ctx_train={m['context_train']} cuda_model={m['model_buffer_mib']} MiB "
              f"kv/token={m['kv_bytes_per_token']} bytes err={m['error']}")
    print(f"profiles: {', '.join(cfg.profiles)}; default_strategy={cfg.runtime.default_strategy}; api_key={'set' if cfg.server.api_key else 'not set'}")
    if running:
        print(f"running service: {checks['service']['base_url']} (version {running.get('version')}, status {running.get('status')})")
    else:
        print(f"running service: not running; port {dport} {'available' if checks['service'].get('port_available') else 'IN USE'}")
    for w in warnings:
        print(f"WARN: {w}")
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    print("doctor:", "OK" if ok else "FAILED", f"({len(errors)} errors, {len(warnings)} warnings)")
    return 0 if ok else 1


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _health_url(host: str, port: int) -> str:
    h = "127.0.0.1" if host in ("localhost", "0.0.0.0", "::") else host
    return f"http://[{h}]:{port}" if ":" in h else f"http://{h}:{port}"


def _probe_running(host: str, port: int) -> dict[str, Any] | None:
    """Return health JSON if an ELA runtime already answers on host:port."""
    try:
        r = httpx.get(_health_url(host, port) + "/health", timeout=1.5, trust_env=False)
        if r.status_code == 200:
            data = r.json()
            if data.get("service") == "easy-llm-accelerator":
                return data
    except Exception:
        return None
    return None


def _port_available(host: str, port: int) -> tuple[bool, str | None]:
    bind_host = "127.0.0.1" if host in ("localhost", "::1") else host
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((bind_host, port))
        return True, None
    except OSError as exc:
        if getattr(exc, "winerror", None) == 10048:
            return False, "port is already bound by another process (WinError 10048)"
        if getattr(exc, "winerror", None) == 10013:
            return False, "permission denied binding this port (WinError 10013)"
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        s.close()


def _http(args, method: str, path: str, payload=None, timeout=30.0):
    with httpx.Client(timeout=timeout, trust_env=False) as c:
        r = c.request(method, _base_url(args) + path, json=payload,
                      headers=_cli_headers(args))
        if r.status_code >= 400:
            try:
                body = r.json()
            except Exception:
                body = r.text
            print(f"HTTP {r.status_code}: {json.dumps(body, ensure_ascii=False) if isinstance(body, (dict, list)) else body}", file=sys.stderr)
            raise SystemExit(1)
        return r


def cmd_models(args) -> int:
    try:
        r = _http(args, "GET", "/v1/models")
        _print_json(r.json())
        return 0
    except (httpx.ConnectError, httpx.TimeoutException, httpx.ConnectTimeout):
        # Offline: list configured models from GGUF metadata (useful before first start).
        cfg = load_config(_config(args.config))
        reg = ModelRegistry(cfg)
        payload = {"object": "list", "source": "offline-config",
                   "data": [{"id": m.id, "object": "model", "display_name": m.config.display_name,
                             "architecture": m.architecture, "quantization": m.quant_label,
                             "context_length": m.context_train, "available": m.available,
                             "size_bytes": m.file_size_bytes, "path": m.path,
                             "gguf_probed": m.probe_error is None and m.architecture is not None,
                             "model_buffer_mib": m.model_buffer_mib,
                             "kv_bytes_per_token": m.kv_bytes_per_token,
                             "error": m.probe_error} for m in reg.list()]}
        if getattr(args, "json", False):
            _print_json(payload)
        else:
            print(f"offline config: {cfg.path}")
            for m in reg.list():
                print(f"- {m.id} | {m.config.display_name} | {'available' if m.available else 'MISSING'} | "
                      f"arch={m.architecture} quant={m.quant_label} ctx_train={m.context_train} "
                      f"buffer={m.model_buffer_mib} MiB")
            if not reg.list():
                print("(no models configured; use: ela models add --file <model.gguf> --id <id>)")
        return 0


def cmd_config(args) -> int:
    path = _config(args.config)
    action = getattr(args, "config_action", None) or "show"
    if action == "show":
        raw = config_tools.read_raw(path)
        if getattr(args, "json", False):
            _print_json(config_tools.redact_config(raw))
        else:
            print(json.dumps(config_tools.redact_config(raw), ensure_ascii=False, indent=2))
        return 0
    if action == "validate":
        rep = config_tools.validate_file(path, strict=bool(args.strict))
        if getattr(args, "json", False):
            _print_json(rep)
        else:
            print(f"config: {rep.get('config')}")
            print(f"valid: {rep['ok']}  errors={len(rep['errors'])} warnings={len(rep['warnings'])}")
            for w in rep["warnings"]:
                print(f"WARN: {w}")
            for e in rep["errors"]:
                print(f"ERROR: {e}")
        return 0 if rep["ok"] else 1
    if action == "set":
        if args.value is None and args.key != "server.api_key":
            print("error: --value is required (only server.api_key can be generated without a value)", file=sys.stderr)
            return 2
        result = config_tools.set_value(path, args.key, args.value)
        _print_json(result)
        if result.get("generated"):
            print(f"GENERATED API KEY (store now, not shown again): {result['generated']}", file=sys.stderr)
        print("note: restart the running Runtime to apply config changes.", file=sys.stderr)
        return 0
    print(f"unknown config action: {action}", file=sys.stderr)
    return 2


def cmd_models_add(args) -> int:
    result = config_tools.add_model(
        _config(args.config), args.file, model_id=args.id, display_name=args.name,
        template_file=args.template, default_max_tokens=args.max_tokens,
        compute_estimate_mib=args.compute_estimate_mib, notes=args.notes or "")
    _print_json(result)
    print("note: restart the running Runtime to apply config changes.", file=sys.stderr)
    return 0


def cmd_models_remove(args) -> int:
    result = config_tools.remove_model(_config(args.config), args.id)
    _print_json(result)
    return 0


def cmd_models_probe(args) -> int:
    result = config_tools.probe_path(args.file)
    _print_json(result)
    return 0


def cmd_models_test(args) -> int:
    """Online compatibility smoke test for any configured model (e.g. a newly added one)."""
    headers = _cli_headers(args)
    base = _base_url(args)
    model = args.model
    out: dict[str, Any] = {"model": model, "base_url": base, "started_at": time.time(), "checks": []}
    ok = True

    def add(name: str, passed: bool, detail: Any = None):
        nonlocal ok
        ok = ok and bool(passed)
        out["checks"].append({"name": name, "passed": bool(passed), "detail": detail})
        print(("PASS " if passed else "FAIL ") + name + (f"  {json.dumps(detail, ensure_ascii=False)[:300]}" if detail is not None else ""), flush=True)

    try:
        with httpx.Client(timeout=args.timeout, trust_env=False) as c:
            h = c.get(base + "/health")
            add("health", h.status_code == 200 and h.json().get("status") in ("ok", "degraded"), h.status_code)
            ms = c.get(base + "/v1/models", headers=headers)
            ids = [m.get("id") for m in (ms.json().get("data") or [])] if ms.status_code == 200 else []
            if not model:
                model = ids[0] if ids else None
            add("model configured", bool(model and model in ids), {"model": model, "configured": ids})
            if model:
                t0 = time.time()
                r = c.post(base + "/v1/chat/completions", headers=headers, json={
                    "model": model, "messages": [{"role": "user", "content": "Reply with the single word: ready"}],
                    "max_tokens": 8, "temperature": 0})
                body = r.json() if r.status_code == 200 else r.text[:300]
                text = (body.get("choices") or [{}])[0].get("message", {}).get("content") if r.status_code == 200 else None
                add("non-stream chat", r.status_code == 200 and bool((text or "").strip()),
                    {"status": r.status_code, "text": text, "elapsed_s": round(time.time() - t0, 2),
                     "strategy": (body.get("ela") or {}).get("strategy") if isinstance(body, dict) else None,
                     "offload": (body.get("ela") or {}).get("offloaded_layers") if isinstance(body, dict) else None})
                t0 = time.time()
                text2 = ""
                with c.stream("POST", base + "/v1/chat/completions", headers=headers, json={
                        "model": model, "messages": [{"role": "user", "content": "List three colors."}],
                        "max_tokens": 24, "temperature": 0, "stream": True,
                        "stream_options": {"include_usage": True}}) as sr:
                    if sr.status_code == 200:
                        for line in sr.iter_lines():
                            if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                                ev = json.loads(line[5:])
                                for ch in ev.get("choices") or []:
                                    text2 += (ch.get("delta") or {}).get("content") or ""
                    add("stream chat", sr.status_code == 200 and bool(text2.strip()),
                        {"status": sr.status_code, "text": text2[:120], "elapsed_s": round(time.time() - t0, 2)})
                if args.tools:
                    tools = [{"type": "function", "function": {
                        "name": "get_weather", "description": "Get the current weather for a city.",
                        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
                    msgs = [{"role": "user", "content": "What is the current weather in Paris? Use the get_weather tool."}]
                    r = c.post(base + "/v1/chat/completions", headers=headers, json={
                        "model": model, "messages": msgs, "tools": tools, "max_tokens": 128, "temperature": 0})
                    tcs = ((r.json().get("choices") or [{}])[0].get("message", {}).get("tool_calls") or []) if r.status_code == 200 else []
                    add("tool_call", bool(tcs), {"status": r.status_code, "tool_calls": tcs})
                    if tcs:
                        msgs2 = msgs + [{"role": "assistant", "content": "", "tool_calls": tcs},
                                        {"role": "tool", "tool_call_id": tcs[0].get("id"), "name": "get_weather",
                                         "content": json.dumps({"city": "Paris", "temperature_c": 12, "condition": "cloudy"})}]
                        r2 = c.post(base + "/v1/chat/completions", headers=headers, json={
                            "model": model, "messages": msgs2, "tools": tools, "max_tokens": 96, "temperature": 0})
                        ans = ((r2.json().get("choices") or [{}])[0].get("message", {}).get("content") or "") if r2.status_code == 200 else ""
                        add("tool_result_roundtrip", r2.status_code == 200 and ("12" in ans or "cloudy" in ans.lower()),
                            {"status": r2.status_code, "answer": ans[:240]})
    except Exception as exc:  # noqa: BLE001
        add("test execution", False, f"{type(exc).__name__}: {exc}")
    out["ok"] = ok
    out["finished_at"] = time.time()
    out["duration_s"] = round(out["finished_at"] - out["started_at"], 2)
    _print_json(out)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"saved: {args.output}", file=sys.stderr)
    return 0 if ok else 1


def cmd_load(args) -> int:
    body: dict[str, Any] = {}
    if args.model:
        body["model"] = args.model
    if args.strategy:
        body["strategy"] = args.strategy
    r = _http(args, "POST", "/admin/load", body, timeout=args.timeout)
    data = r.json()
    if args.json:
        _print_json(data)
    else:
        print(f"loaded: {data.get('model')}  strategy={data.get('strategy')}  profile={data.get('profile')}  n_ctx={data.get('n_ctx')}")
        print(f"offload: {((data.get('load') or {}).get('offload') or {}).get('offloaded_layers_line')}")
        print(f"startup: {(data.get('load') or {}).get('startup_s')} s")
    return 0


def cmd_requests(args) -> int:
    params = {"limit": args.limit}
    if args.status:
        params["status"] = args.status
    with httpx.Client(timeout=20.0, trust_env=False) as c:
        r = c.get(_base_url(args) + "/v1/requests", params=params, headers=_cli_headers(args))
        if r.status_code >= 400:
            print(f"HTTP {r.status_code}: {r.text[:500]}", file=sys.stderr)
            return 1
    data = r.json()
    if args.json:
        _print_json(data)
    else:
        for rec in data.get("data", []):
            print(f"{rec['id']}  {rec['status']:<10} {rec.get('model') or '-':<34} {rec.get('strategy') or '-':<12} "
                  f"queue={rec.get('queue_ms')}ms latency={rec.get('latency_ms')}ms")
    return 0


def cmd_cancel(args) -> int:
    r = _http(args, "POST", f"/v1/requests/{args.request_id}/cancel")
    _print_json(r.json())
    return 0


def cmd_diagnostics(args) -> int:
    params = {"format": "json" if args.json else "zip"}
    with httpx.Client(timeout=60.0, trust_env=False) as c:
        r = c.get(_base_url(args) + "/admin/diagnostics", params=params, headers=_cli_headers(args))
        if r.status_code >= 400:
            print(f"HTTP {r.status_code}: {r.text[:800]}", file=sys.stderr)
            return 1
        if args.json:
            data = r.json()
            if args.output:
                Path(args.output).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"saved: {args.output}")
            else:
                print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            if args.output:
                out = Path(args.output)
            else:
                try:
                    out = load_config(_config(args.config)).runtime.data_dir / f"ela-diagnostics-{stamp}.zip"
                except Exception:
                    out = Path("runtime_data") / f"ela-diagnostics-{stamp}.zip"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(r.content)
            print(f"saved: {out} ({len(r.content)} bytes)")
    return 0


def cmd_status(args) -> int:
    r = _http(args, "GET", "/v1/system", timeout=20.0)
    data = r.json()
    if args.json:
        _print_json(data)
        return 0
    print(f"service: {data['service']} {data['version']}  state={data['health']['state']}  status={data['health']['status']}")
    print(f"loaded: {data['loaded_model']}  strategy={((data.get('strategy') or {}).get('strategy'))}  n_ctx={data.get('n_ctx')}")
    gpu = (data.get("resources") or {}).get("latest", {}).get("gpu", {}) or {}
    print(f"gpu: used={gpu.get('used_mib')} MiB free={gpu.get('free_mib')} MiB util={gpu.get('gpu_util_pct')}% temp={gpu.get('temperature_c')}C")
    print(f"queue: {data['scheduler']['queue_depth']}  active={data['scheduler']['active_request_id']}")
    print(f"stats: {json.dumps(data['stats'], ensure_ascii=False)}")
    return 0


def cmd_unload(args) -> int:
    r = _http(args, "POST", "/admin/unload")
    _print_json(r.json())
    return 0


def cmd_stop(args) -> int:
    cfg = None
    try:
        cfg = load_config(_config(args.config))
    except Exception:
        pass
    explicit = bool(getattr(args, "base_url", None) or getattr(args, "host", None) or getattr(args, "port", None))
    base = _base_url(args) if explicit else None
    pid_path = (cfg.runtime.data_dir / "runtime.pid") if cfg else None
    state_path = (cfg.runtime.data_dir / "runtime_state.json") if cfg else None
    if base is None and state_path and state_path.is_file():
        try:
            st = json.loads(state_path.read_text(encoding="utf-8"))
            base = f"http://{st.get('host', '127.0.0.1')}:{st.get('port', 8765)}"
        except Exception:
            base = "http://127.0.0.1:8765"
    base = base or "http://127.0.0.1:8765"
    try:
        r = httpx.post(base + "/admin/shutdown", headers=_headers(cfg), timeout=5.0, trust_env=False)
        if r.status_code == 401:
            print("shutdown API rejected the request (HTTP 401). Check server.api_key or stop the process manually.")
            return 1
        print(f"shutdown requested: HTTP {r.status_code}")
        for _ in range(40):
            time.sleep(0.2)
            try:
                httpx.get(base + "/health", timeout=0.5, trust_env=False)
            except Exception:
                print("service stopped")
                for p in (pid_path, state_path):
                    try:
                        if p and p.is_file():
                            p.unlink()
                    except OSError:
                        pass
                return 0
        print("shutdown request sent; service still answers after 8s. Check logs/ela.log.")
    except Exception as exc:
        print(f"shutdown API unavailable: {exc}")
    if pid_path and pid_path.is_file():
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
            # Verify the recorded PID still belongs to an ELA serve process before terminating it.
            try:
                out = subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                    capture_output=True, text=True, timeout=8)
                cmdline = (out.stdout or "").strip()
            except Exception:
                cmdline = ""
            if "ela" in cmdline.lower() and "serve" in cmdline.lower():
                print(f"fallback: terminating verified ELA runtime pid {pid} recorded in {pid_path}")
                os.kill(pid, signal.SIGTERM)
                time.sleep(1.0)
                for p in (pid_path, state_path):
                    try:
                        if p and p.is_file():
                            p.unlink()
                    except OSError:
                        pass
                return 0
            print(f"service not reachable; recorded pid {pid} is not a verified ELA serve process (stale or reused); refusing to kill it.")
            for p in (pid_path, state_path):
                try:
                    if p and p.is_file():
                        p.unlink()
                except OSError:
                    pass
            return 0
        except Exception as exc:
            print(f"fallback termination failed: {exc}")
            return 1
    # No service and no live PID file: stopping an already stopped service is idempotent.
    for p in (pid_path, state_path):
        try:
            if p and p.is_file():
                p.unlink()
        except OSError:
            pass
    print("service not running")
    return 0


def cmd_chat(args) -> int:
    messages = []
    if args.system:
        messages.append({"role": "system", "content": args.system})
    messages.append({"role": "user", "content": args.message})
    payload: dict[str, Any] = {
        "model": args.model, "messages": messages, "stream": bool(args.stream),
        "max_tokens": args.max_tokens, "temperature": args.temperature,
        "cache_prompt": bool(args.cache_prompt),
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    headers = _cli_headers(args)
    if args.strategy:
        headers["X-ELA-Strategy"] = args.strategy
    if args.stream:
        with httpx.Client(timeout=args.timeout, trust_env=False) as c:
            with c.stream("POST", _base_url(args) + "/v1/chat/completions", json=payload, headers=headers) as r:
                if r.status_code >= 400:
                    print(f"HTTP {r.status_code}: {r.read().decode('utf-8', 'replace')}", file=sys.stderr)
                    return 1
                for line in r.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        ev = json.loads(data)
                    except Exception:
                        continue
                    if ev.get("error"):
                        print(f"\nERROR: {ev['error']}", file=sys.stderr)
                        return 1
                    for ch in ev.get("choices") or []:
                        delta = ch.get("delta") or {}
                        if delta.get("content"):
                            print(delta["content"], end="", flush=True)
                        if delta.get("tool_calls"):
                            print(json.dumps(delta["tool_calls"], ensure_ascii=False), end="", flush=True)
            print()
        return 0
    r = _http(args, "POST", "/v1/chat/completions", payload, timeout=args.timeout)
    data = r.json()
    msg = (data.get("choices") or [{}])[0].get("message", {})
    print(msg.get("content") or "")
    if msg.get("tool_calls"):
        print(json.dumps(msg["tool_calls"], ensure_ascii=False, indent=2))
    if args.verbose:
        print(f"\nmodel={data.get('model')} usage={data.get('usage')} strategy={data.get('ela', {}).get('strategy')} timings={data.get('timings')}", file=sys.stderr)
    return 0


async def _serve(args) -> int:
    cfg = load_config(_config(args.config))
    if args.host:
        cfg.server.host = args.host
    if cfg.server.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"error: MVP only supports loopback binding (127.0.0.1/localhost/::1); got {cfg.server.host!r}", file=sys.stderr)
        return 2
    if args.port:
        cfg.server.port = int(args.port)
    if args.idle_unload is not None:
        cfg.runtime.idle_unload_seconds = float(args.idle_unload)
    if args.no_preload:
        cfg.runtime.preload_model = False
    if args.preload:
        cfg.runtime.preload_model = True
    vrep = validate_config(cfg)
    if vrep["errors"]:
        print("error: invalid runtime overrides: " + "; ".join(vrep["errors"]), file=sys.stderr)
        return 2
    if not (isinstance(cfg.server.port, int) and 1 <= cfg.server.port <= 65535):
        print(f"error: invalid port {cfg.server.port!r}", file=sys.stderr)
        return 2
    existing = _probe_running(cfg.server.host, cfg.server.port)
    if existing:
        print(f"Easy LLM Accelerator is already running at {_health_url(cfg.server.host, cfg.server.port)} "
              f"(pid state={existing.get('state')}, version={existing.get('version')}); not starting a duplicate.")
        return 0
    free, perr = _port_available(cfg.server.host, cfg.server.port)
    if not free:
        print(f"error: port {cfg.server.port} is already in use by another process ({perr}). "
              f"Choose another with --port or stop the other process.", file=sys.stderr)
        return 2
    _setup_logging(cfg, verbose=args.verbose)
    import uvicorn
    from .api import create_app

    runtime = Runtime(cfg)
    app = create_app(runtime)
    pid_file = cfg.runtime.data_dir / "runtime.pid"
    state_file = cfg.runtime.data_dir / "runtime_state.json"
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    state_file.write_text(json.dumps({
        "pid": os.getpid(), "host": cfg.server.host, "port": cfg.server.port,
        "config": str(cfg.path), "started_at": time.time(), "version": __version__,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    uv_cfg = uvicorn.Config(app, host=cfg.server.host, port=cfg.server.port,
                            log_level=cfg.server.log_level, access_log=True, loop="asyncio")
    server = uvicorn.Server(uv_cfg)
    log.info("starting Easy LLM Accelerator %s on http://%s:%s", __version__, cfg.server.host, cfg.server.port)
    serve_task = asyncio.create_task(server.serve())
    stop_watch = asyncio.create_task(runtime.wait_for_shutdown())
    try:
        done, pending = await asyncio.wait({serve_task, stop_watch}, return_when=asyncio.FIRST_COMPLETED)
        if stop_watch in done and not serve_task.done():
            server.should_exit = True
            await serve_task
        elif serve_task in done:
            stop_watch.cancel()
            try:
                await serve_task
            except BaseException as exc:  # uvicorn may raise SystemExit on bind/startup failure
                if isinstance(exc, asyncio.CancelledError):
                    pass
                elif not server.started:
                    log.error("server failed before startup: %s", exc)
                    return 3
                else:
                    log.warning("server stopped with: %s", exc)
    finally:
        for t in (serve_task, stop_watch):
            if not t.done():
                t.cancel()
        try:
            await runtime.stop()
        except Exception:
            pass
        try:
            if pid_file.is_file() and pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                pid_file.unlink()
        except Exception:
            pass
    return 0


def cmd_serve(args) -> int:
    try:
        return asyncio.run(_serve(args))
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"serve failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ela", description="Easy LLM Accelerator — local LLM runtime")
    p.add_argument("--version", action="version", version=f"Easy LLM Accelerator {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp, *, need_port=False):
        sp.add_argument("--config", default=None, help="runtime config path (default config/runtime.json)")
        sp.add_argument("--base-url", default=None, help="running service URL")
        sp.add_argument("--host", default=None)
        sp.add_argument("--port", type=int, default=None)

    sp = sub.add_parser("serve", help="start the runtime and OpenAI-compatible API")
    common(sp)
    sp.add_argument("--idle-unload", type=float, default=None, help="seconds without requests before unloading model; 0 disables")
    sp.add_argument("--no-preload", action="store_true")
    sp.add_argument("--preload", action="store_true")
    sp.add_argument("--verbose", action="store_true")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("doctor", help="offline environment/config/model diagnostic")
    common(sp)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("status", help="show runtime/system status")
    common(sp)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("models", help="list/add/remove/probe/test configured models")
    common(sp)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_models)
    msub = sp.add_subparsers(dest="models_action")
    m_list = msub.add_parser("list", help="list configured models (online, or offline if service is down)")
    common(m_list); m_list.add_argument("--json", action="store_true"); m_list.set_defaults(func=cmd_models)
    m_add = msub.add_parser("add", help="register a local GGUF model in config (offline)")
    common(m_add)
    m_add.add_argument("--file", required=True, help="path to a local GGUF model file")
    m_add.add_argument("--id", default=None, help="model id (default: derived from file name)")
    m_add.add_argument("--name", default=None)
    m_add.add_argument("--template", default=None, help="optional chat template file (e.g. fixed Llama template)")
    m_add.add_argument("--max-tokens", type=int, default=512)
    m_add.add_argument("--compute-estimate-mib", type=float, default=None)
    m_add.add_argument("--notes", default=None)
    m_add.set_defaults(func=cmd_models_add)
    m_rm = msub.add_parser("remove", help="remove a model entry from config (does NOT delete the file)")
    common(m_rm); m_rm.add_argument("--id", required=True); m_rm.set_defaults(func=cmd_models_remove)
    m_pr = msub.add_parser("probe", help="probe GGUF metadata without changing config")
    common(m_pr); m_pr.add_argument("--file", required=True); m_pr.set_defaults(func=cmd_models_probe)
    m_test = msub.add_parser("test", help="run chat/stream/tool smoke tests for a model on a running service")
    common(m_test)
    m_test.add_argument("--model", default=None)
    m_test.add_argument("--tools", action="store_true", help="also test tool call + tool result round trip")
    m_test.add_argument("--output", default=None, help="write JSON result to file")
    m_test.add_argument("--timeout", type=float, default=600.0)
    m_test.set_defaults(func=cmd_models_test)

    sp = sub.add_parser("config", help="show, validate or persist runtime configuration")
    common(sp)
    csub = sp.add_subparsers(dest="config_action")
    c_show = csub.add_parser("show", help="show config with API key redacted")
    common(c_show); c_show.add_argument("--json", action="store_true"); c_show.set_defaults(func=cmd_config)
    c_val = csub.add_parser("validate", help="validate config values, paths, profiles and templates")
    common(c_val); c_val.add_argument("--strict", action="store_true"); c_val.add_argument("--json", action="store_true")
    c_val.set_defaults(func=cmd_config)
    c_set = csub.add_parser("set", help="atomically set a config value with backup + validation")
    common(c_set)
    c_set.add_argument("key", help="e.g. server.port, runtime.idle_unload_seconds, runtime.default_strategy, server.api_key")
    c_set.add_argument("value", nargs="?", default=None, help="new value; omit only for server.api_key to generate")
    c_set.set_defaults(func=cmd_config)
    sp.set_defaults(func=cmd_config)

    sp = sub.add_parser("chat", help="send one chat completion to a running service")
    common(sp)
    sp.add_argument("--model", default=None)
    sp.add_argument("--message", required=True)
    sp.add_argument("--system", default=None)
    sp.add_argument("--stream", action="store_true")
    sp.add_argument("--max-tokens", type=int, default=None)
    sp.add_argument("--temperature", type=float, default=0.7)
    sp.add_argument("--strategy", default=None, choices=sorted(SUPPORTED_STRATEGIES))
    sp.add_argument("--cache-prompt", action=argparse.BooleanOptionalAction, default=None)
    sp.add_argument("--timeout", type=float, default=600.0)
    sp.add_argument("--verbose", action="store_true")
    sp.set_defaults(func=cmd_chat)

    sp = sub.add_parser("unload", help="unload the active model via admin API")
    common(sp)
    sp.set_defaults(func=cmd_unload)

    sp = sub.add_parser("load", help="explicitly load a model via admin API")
    common(sp)
    sp.add_argument("--model", default=None)
    sp.add_argument("--strategy", default=None, choices=sorted(SUPPORTED_STRATEGIES))
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--timeout", type=float, default=300.0)
    sp.set_defaults(func=cmd_load)

    sp = sub.add_parser("requests", help="list recent requests")
    common(sp)
    sp.add_argument("--limit", type=int, default=30)
    sp.add_argument("--status", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_requests)

    sp = sub.add_parser("cancel", help="cancel a queued or active request by id")
    common(sp)
    sp.add_argument("request_id")
    sp.set_defaults(func=cmd_cancel)

    sp = sub.add_parser("diagnostics", help="export support diagnostics bundle (zip/json)")
    common(sp)
    sp.add_argument("--output", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_diagnostics)

    sp = sub.add_parser("stop", help="request graceful runtime shutdown")
    common(sp)
    sp.set_defaults(func=cmd_stop)

    sp = sub.add_parser("version", help="print version")
    sp.set_defaults(func=cmd_version)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SystemExit:
        raise
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
