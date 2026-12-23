"""Windows/NVIDIA resource monitoring for the Easy LLM Accelerator runtime.

Uses only driver libraries already installed on Windows (nvml.dll) and Win32
APIs through ctypes. No CUDA Toolkit, no external Python packages required.
All values are real observations; unavailable fields are returned as None and
are never replaced with synthetic numbers.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time
from collections import deque
from typing import Any, Callable

MIB = 1024.0 * 1024.0


class _MemInfo(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _Util(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _FileTime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


def _ft_int(ft: _FileTime) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _ProcessMemoryCountersEx(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def get_system_cpu_times() -> tuple[int, int, int] | None:
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    return _ft_int(idle), _ft_int(kernel), _ft_int(user)


def system_memory() -> dict[str, float] | None:
    m = _MemoryStatusEx()
    m.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    return {
        "total_mib": m.ullTotalPhys / MIB,
        "available_mib": m.ullAvailPhys / MIB,
        "used_mib": (m.ullTotalPhys - m.ullAvailPhys) / MIB,
        "load_pct": float(m.dwMemoryLoad),
    }


def process_memory(pid: int | None) -> dict[str, float] | None:
    if not pid:
        return None
    h = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x0010, False, int(pid))
    if not h:
        return None
    try:
        pmc = _ProcessMemoryCountersEx()
        pmc.cb = ctypes.sizeof(_ProcessMemoryCountersEx)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return None
        return {
            "working_set_mib": pmc.WorkingSetSize / MIB,
            "peak_working_set_mib": pmc.PeakWorkingSetSize / MIB,
            "private_mib": pmc.PrivateUsage / MIB,
            "pagefile_mib": pmc.PagefileUsage / MIB,
        }
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


class NvmlGpu:
    """Read-only NVML wrapper for device 0."""

    def __init__(self) -> None:
        self.available = False
        self.error: str | None = None
        self._lock = threading.RLock()
        self._nvml = None
        self._handle = None
        self.static: dict[str, Any] = {}
        try:
            nv = ctypes.WinDLL(r"C:\Windows\System32\nvml.dll")
            nv.nvmlErrorString.restype = ctypes.c_char_p
            nv.nvmlErrorString.argtypes = [ctypes.c_int]
            rc = nv.nvmlInit_v2()
            if rc != 0:
                raise OSError(f"nvmlInit_v2 returned {rc}")
            handle = ctypes.c_void_p()
            rc = nv.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle))
            if rc != 0:
                raise OSError(f"nvmlDeviceGetHandleByIndex_v2 returned {rc}")
            self._nvml = nv
            self._handle = handle
            self.available = True
            buf = ctypes.create_string_buffer(96)
            if nv.nvmlSystemGetDriverVersion(buf, 96) == 0:
                self.static["driver_version"] = buf.value.decode("utf-8", "replace")
            if nv.nvmlDeviceGetName(handle, buf, 96) == 0:
                self.static["gpu_name"] = buf.value.decode("utf-8", "replace")
            ver = ctypes.c_int(0)
            if nv.nvmlSystemGetCudaDriverVersion_v2(ctypes.byref(ver)) == 0:
                self.static["cuda_driver_version"] = f"{ver.value // 1000}.{(ver.value % 1000) // 10}"
            major, minor = ctypes.c_int(0), ctypes.c_int(0)
            if nv.nvmlDeviceGetCudaComputeCapability(handle, ctypes.byref(major), ctypes.byref(minor)) == 0:
                self.static["compute_capability"] = f"{major.value}.{minor.value}"
            bus = ctypes.c_uint(0)
            if hasattr(nv, "nvmlDeviceGetMemoryBusWidth") and nv.nvmlDeviceGetMemoryBusWidth(handle, ctypes.byref(bus)) == 0:
                self.static["memory_bus_width_bits"] = bus.value
            lim = ctypes.c_uint(0)
            if nv.nvmlDeviceGetEnforcedPowerLimit(handle, ctypes.byref(lim)) == 0:
                self.static["power_limit_w"] = lim.value / 1000.0
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self.available = False

    def snapshot(self) -> dict[str, Any]:
        if not self.available or self._nvml is None:
            return {"available": False, "error": self.error}
        with self._lock:
            try:
                nv = self._nvml
                h = self._handle
                mi = _MemInfo()
                rc = nv.nvmlDeviceGetMemoryInfo(h, ctypes.byref(mi))
                if rc != 0:
                    raise OSError(f"nvmlDeviceGetMemoryInfo rc={rc}")
                out: dict[str, Any] = {
                    "available": True,
                    "gpu_name": self.static.get("gpu_name"),
                    "driver_version": self.static.get("driver_version"),
                    "cuda_driver_version": self.static.get("cuda_driver_version"),
                    "compute_capability": self.static.get("compute_capability"),
                    "memory_bus_width_bits": self.static.get("memory_bus_width_bits"),
                    "power_limit_w": self.static.get("power_limit_w"),
                    "total_mib": mi.total / MIB,
                    "free_mib": mi.free / MIB,
                    "used_mib": mi.used / MIB,
                }
                u = _Util()
                if nv.nvmlDeviceGetUtilizationRates(h, ctypes.byref(u)) == 0:
                    out["gpu_util_pct"] = float(u.gpu)
                    out["memory_util_pct"] = float(u.memory)
                t = ctypes.c_uint(0)
                if nv.nvmlDeviceGetTemperature(h, 0, ctypes.byref(t)) == 0:
                    out["temperature_c"] = float(t.value)
                p = ctypes.c_uint(0)
                if nv.nvmlDeviceGetPowerUsage(h, ctypes.byref(p)) == 0:
                    out["power_w"] = p.value / 1000.0
                clocks = {}
                for ctype, label in ((0, "graphics_clock_mhz"), (1, "sm_clock_mhz"), (2, "memory_clock_mhz")):
                    c = ctypes.c_uint(0)
                    if nv.nvmlDeviceGetClockInfo(h, ctype, ctypes.byref(c)) == 0:
                        clocks[label] = float(c.value)
                out.update(clocks)
                g = ctypes.c_uint(0)
                w = ctypes.c_uint(0)
                if nv.nvmlDeviceGetCurrPcieLinkGeneration(h, ctypes.byref(g)) == 0:
                    out["pcie_gen"] = int(g.value)
                if nv.nvmlDeviceGetCurrPcieLinkWidth(h, ctypes.byref(w)) == 0:
                    out["pcie_width"] = int(w.value)
                return out
            except Exception as exc:  # noqa: BLE001
                return {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    def close(self) -> None:
        try:
            if self.available and self._nvml is not None:
                self._nvml.nvmlShutdown()
        except Exception:  # noqa: BLE001
            pass


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) else None


class ResourceMonitor:
    """Background sampler for GPU, CPU, system RAM and backend process RAM."""

    def __init__(self, interval: float = 1.0, nvml: NvmlGpu | None = None):
        self.interval = max(0.1, interval)
        self.nvml = nvml or NvmlGpu()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._backend_pid: int | None = None
        self._prev_cpu: tuple[int, int, int] | None = None
        self._prev_cpu_t: float | None = None
        self.latest: dict[str, Any] = {}
        self.peaks: dict[str, float] = {}
        self.history: deque[dict[str, Any]] = deque(maxlen=120)
        self.sample_count = 0
        self.last_error: str | None = None
        self.started_at: float | None = None

    def set_backend_pid(self, pid: int | None) -> None:
        with self._lock:
            self._backend_pid = pid
            self.reset_peaks()

    def reset_peaks(self) -> None:
        with self._lock:
            self.peaks = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        if self.nvml is not None and not self.nvml.available and self.nvml.error is None:
            pass
        self.started_at = time.time()
        self._thread = threading.Thread(target=self._run, name="ela-resource-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None

    def sample_once(self) -> dict[str, Any]:
        now = time.time()
        cpu_now = get_system_cpu_times()
        cpu_pct = None
        if cpu_now and self._prev_cpu and self._prev_cpu_t:
            di = cpu_now[0] - self._prev_cpu[0]
            dk = cpu_now[1] - self._prev_cpu[1]
            du = cpu_now[2] - self._prev_cpu[2]
            total = dk + du
            if total > 0:
                cpu_pct = max(0.0, min(100.0, 100.0 * (1.0 - di / total)))
        self._prev_cpu = cpu_now
        self._prev_cpu_t = now
        gpu = self.nvml.snapshot() if self.nvml is not None else {"available": False, "error": "no NVML"}
        mem = system_memory()
        with self._lock:
            pid = self._backend_pid
        proc = process_memory(pid)
        sample: dict[str, Any] = {
            "ts": now,
            "gpu": gpu,
            "cpu_pct": cpu_pct,
            "system_ram": mem,
            "backend": {"pid": pid, **(proc or {})} if pid else None,
        }
        flat = {
            "gpu_used_mib": _num(gpu.get("used_mib")),
            "gpu_free_mib": _num(gpu.get("free_mib")),
            "gpu_util_pct": _num(gpu.get("gpu_util_pct")),
            "gpu_temp_c": _num(gpu.get("temperature_c")),
            "gpu_power_w": _num(gpu.get("power_w")),
            "cpu_pct": _num(cpu_pct),
            "ram_used_mib": _num((mem or {}).get("used_mib")),
            "ram_available_mib": _num((mem or {}).get("available_mib")),
            "backend_ws_mib": _num((proc or {}).get("working_set_mib")),
            "backend_private_mib": _num((proc or {}).get("private_mib")),
        }
        with self._lock:
            self.latest = sample
            self.sample_count += 1
            for k, v in flat.items():
                if v is not None:
                    self.peaks[k] = max(self.peaks.get(k, float("-inf")), v)
            self.history.append({
                "ts": now,
                **{k: v for k, v in flat.items() if v is not None},
            })
        return sample

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample_once()
                self.last_error = None
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
            self._stop.wait(self.interval)

    def gpu_now(self) -> dict[str, Any]:
        return self.nvml.snapshot() if self.nvml is not None else {"available": False, "error": "no NVML"}

    def snapshot(self, *, include_history: bool = False) -> dict[str, Any]:
        with self._lock:
            out = {
                "sampling": {
                    "interval_s": self.interval,
                    "sample_count": self.sample_count,
                    "last_error": self.last_error,
                    "started_at": self.started_at,
                },
                "latest": self.latest,
                "peaks": {k: round(v, 3) for k, v in self.peaks.items()},
                "gpu": self.latest.get("gpu") if self.latest else self.gpu_now(),
                "backend_pid": self._backend_pid,
            }
            if include_history:
                out["history"] = list(self.history)
            return out
