"""Explainable, rule-based strategy selection (Intelligent Optimizer D1).

The optimizer does not learn from a black box. It evaluates live free VRAM,
system RAM, model metadata and the requested profile, records the exact reason,
and selects a bounded strategy:

* full_gpu   - all layers on GPU with explicit safety margin; no CPU offload;
* low_vram   - all layers requested, llama.cpp --fit may reduce GPU layers to
                fit a live free-memory target; actual offload is always
                recorded from the backend log and never hidden;
* max_perf   - full GPU with a pre-validated tuning profile;
* cpu_only   - explicit opt-in only (never auto-selected unless configured).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .config import SUPPORTED_STRATEGIES, Config
from .errors import InsufficientVRAMError, InvalidRequestError
from .models import ModelInfo, ModelRegistry, kv_cache_factor

MIB = 1024.0 * 1024.0
@dataclass
class PlanDecision:
    profile_name: str
    strategy: str
    n_ctx: int
    plan: dict[str, Any]
    feasible: bool
    admission: str
    reason: str
    free_mib: float | None
    ram_available_mib: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile_name,
            "strategy": self.strategy,
            "n_ctx": self.n_ctx,
            "feasible": self.feasible,
            "admission": self.admission,
            "reason": self.reason,
            "free_mib_at_decision": self.free_mib,
            "ram_available_mib_at_decision": self.ram_available_mib,
            "estimate": self.plan,
        }


def choose_profile(model: ModelInfo, config: Config, *, gpu_free_mib: float | None,
                   ram_available_mib: float | None = None,
                   strategy_request: str | None = None) -> PlanDecision:
    rt = config.runtime
    requested = (strategy_request or rt.default_strategy or "auto").strip().lower()
    if requested not in SUPPORTED_STRATEGIES:
        raise InvalidRequestError(
            f"unsupported strategy {requested!r}; allowed: {sorted(SUPPORTED_STRATEGIES)}",
            code="unsupported_strategy",
            details={"param": "X-ELA-Strategy", "allowed": sorted(SUPPORTED_STRATEGIES)},
        )
    if not model.available or model.model_buffer_mib is None or model.kv_bytes_per_token is None:
        raise InvalidRequestError(
            f"model {model.id!r} is not available or has no GGUF metadata: {model.probe_error}",
            details={"param": "model"},
        )
    free = float(gpu_free_mib) if gpu_free_mib is not None else None

    def plan_for(profile: str) -> tuple[int, dict[str, Any], int, float, float]:
        prof = config.profile(profile)
        n_ctx = int(prof.get("n_ctx", 4096))
        batch = int(prof.get("batch_size", 512))
        est = model.memory_plan(n_ctx, rt, batch_size=batch, strategy=profile,
                                kv_cache_factor=kv_cache_factor(prof.get("cache_type_k"), prof.get("cache_type_v")))
        return n_ctx, est, batch, float(prof.get("fit_target_mib", 256)), float(prof.get("cache_ram_mib", 512))

    # Explicit CPU-only mode: never selected automatically.
    if requested == "cpu_only":
        if not rt.enable_cpu_only:
            raise InvalidRequestError("cpu_only strategy is disabled by configuration")
        n_ctx, est, _, _, _ = plan_for("cpu_only")
        need_ram = (model.file_size_bytes / MIB) + 1024.0
        feasible = ram_available_mib is None or ram_available_mib >= need_ram
        if not feasible:
            raise InsufficientVRAMError(
                f"cpu_only strategy needs ~{need_ram:.0f} MiB available RAM but only {ram_available_mib:.0f} MiB is free",
                details={"strategy": "cpu_only", "ram_available_mib": ram_available_mib, "ram_required_mib": need_ram},
            )
        return PlanDecision("cpu_only", "cpu_only", n_ctx, est, True, "cpu_only",
                            "explicit cpu_only strategy; no GPU allocation; very slow fallback", free, ram_available_mib)

    if requested in ("full_gpu", "max_perf"):
        n_ctx, est, _, _, _ = plan_for(requested)
        if free is None:
            raise InsufficientVRAMError("GPU memory query unavailable; cannot admit GPU strategy", details={"strategy": requested})
        if free >= est["required_free_mib"]:
            return PlanDecision(requested, requested, n_ctx, est, True, "full_gpu",
                                f"{requested} fits: free {free:.0f} MiB >= required {est['required_free_mib']:.0f} MiB", free, ram_available_mib)
        if str(config.profile(requested).get("fit", "off")) == "on" and rt.allow_partial_offload and free >= rt.min_free_for_partial_mib:
            return PlanDecision(requested, requested, n_ctx, est, True, "fit",
                                f"{requested} selected with --fit on: full estimate {est['required_free_mib']:.0f} MiB > free {free:.0f} MiB "
                                f"(>= min {rt.min_free_for_partial_mib:.0f}); actual offload will be reported", free, ram_available_mib)
        raise InsufficientVRAMError(
            f"insufficient free VRAM for {requested}: need ~{est['required_free_mib']:.0f} MiB, free {free:.0f} MiB; "
            "use strategy auto/low_vram only if partial GPU offload is acceptable",
            details={"strategy": requested, "free_mib": free,
                     "required_free_mib": est["required_free_mib"], "estimate": est},
        )

    if requested in ("low_vram", "long_context", "long_context_q8"):
        if not rt.allow_partial_offload:
            raise InvalidRequestError(f"{requested} strategy is disabled by configuration")
        n_ctx, est, _, fit_target, _ = plan_for(requested)
        if free is None:
            raise InsufficientVRAMError(f"GPU memory query unavailable; cannot admit {requested} strategy", details={"strategy": requested})
        if free < rt.min_free_for_partial_mib:
            raise InsufficientVRAMError(
                f"insufficient free VRAM for {requested}: need at least {rt.min_free_for_partial_mib:.0f} MiB free, got {free:.0f} MiB",
                details={"strategy": requested, "free_mib": free, "min_free_mib": rt.min_free_for_partial_mib},
            )
        return PlanDecision(requested, requested, n_ctx, est, True, "fit",
                            f"{requested} selected: free {free:.0f} MiB >= min {rt.min_free_for_partial_mib:.0f} MiB; "
                            f"llama.cpp --fit on target {fit_target:.0f} MiB; actual offload will be reported", free, ram_available_mib)

    if requested == "hybrid":
        # Explicit CPU/GPU split: ngl layers on GPU, remaining transformer layers on CPU.
        if not rt.allow_partial_offload:
            raise InvalidRequestError("hybrid strategy is disabled by configuration (allow_partial_offload=false)")
        n_ctx, est, _, _, _ = plan_for("hybrid")
        if free is None:
            raise InsufficientVRAMError("GPU memory query unavailable; cannot admit hybrid strategy", details={"strategy": "hybrid"})
        if free < rt.min_free_for_partial_mib:
            raise InsufficientVRAMError(
                f"insufficient free VRAM for hybrid: need at least {rt.min_free_for_partial_mib:.0f} MiB free, got {free:.0f} MiB",
                details={"strategy": "hybrid", "free_mib": free, "min_free_mib": rt.min_free_for_partial_mib})
        prof = config.profile("hybrid")
        ngl = prof.get("ngl", 16)
        layers = model.block_count or 0
        frac = min(1.0, float(ngl) / float(layers)) if layers and isinstance(ngl, int) else 0.5
        # Most CPU-side layers stay host-mapped; estimate RAM from the CPU fraction + runtime overhead.
        need_ram = (model.file_size_bytes / MIB) * (1.0 - frac) + 1024.0
        if ram_available_mib is not None and ram_available_mib < need_ram:
            raise InsufficientVRAMError(
                f"hybrid strategy needs ~{need_ram:.0f} MiB available RAM for CPU-side weights/KV, got {ram_available_mib:.0f} MiB",
                details={"strategy": "hybrid", "ram_available_mib": ram_available_mib, "ram_required_mib": need_ram,
                         "gpu_layers": ngl, "total_layers": layers})
        est["hybrid_gpu_layers"] = ngl
        est["hybrid_gpu_model_fraction"] = round(frac, 3)
        est["hybrid_gpu_estimate_mib"] = round(est["model_buffer_mib"] * frac + est["kv_mib"] + est["compute_estimate_mib"], 1)
        return PlanDecision("hybrid", "hybrid", n_ctx, est, True, "hybrid",
                            f"explicit hybrid: {ngl}/{layers} transformer layers on GPU, remaining on CPU; free {free:.0f} MiB; "
                            "actual offload and CPU/RAM behavior will be reported", free, ram_available_mib)

    # auto
    n_ctx_full, est_full, _, _, _ = plan_for("full_gpu")
    if free is not None and free >= est_full["required_free_mib"]:
        return PlanDecision("full_gpu", "full_gpu", n_ctx_full, est_full, True, "full_gpu",
                            f"auto -> full_gpu: free {free:.0f} MiB >= required {est_full['required_free_mib']:.0f} MiB", free, ram_available_mib)
    if rt.allow_partial_offload and free is not None and free >= rt.min_free_for_partial_mib:
        n_ctx_low, est_low, _, fit_target, _ = plan_for("low_vram")
        return PlanDecision("low_vram", "low_vram", n_ctx_low, est_low, True, "fit",
                            f"auto -> low_vram: full_gpu requires {est_full['required_free_mib']:.0f} MiB but free {free:.0f} MiB; "
                            f"low_vram fit target {fit_target:.0f} MiB; actual offload will be reported", free, ram_available_mib)
    if rt.allow_cpu_fallback and rt.enable_cpu_only:
        n_ctx, est, _, _, _ = plan_for("cpu_only")
        return PlanDecision("cpu_only", "cpu_only", n_ctx, est, True, "cpu_only",
                            "auto -> cpu_only: allow_cpu_fallback=true and insufficient free VRAM for GPU strategies", free, ram_available_mib)
    raise InsufficientVRAMError(
        f"insufficient free VRAM: full_gpu needs ~{est_full['required_free_mib']:.0f} MiB, free {free if free is not None else 'unknown'} MiB; "
        f"auto partial-offload requires at least {rt.min_free_for_partial_mib:.0f} MiB free",
        details={"strategy": "auto", "free_mib": free,
                 "full_gpu_required_mib": est_full["required_free_mib"],
                 "min_free_for_partial_mib": rt.min_free_for_partial_mib},
    )
