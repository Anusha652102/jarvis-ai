"""
core/resource_governor.py — make JARVIS fit the PC it runs on.

THE PROBLEM
    Out of the box every part of JARVIS asks for as much as it can get: the HUD
    repaints at 60 fps, numpy / OpenCV / ONNX open one worker thread per core,
    the asyncio executor grows to cores+4 threads and the process runs at normal
    priority. On a strong desktop that is invisible; on a 4-core laptop it means
    the fan screams and every other program crawls while JARVIS is open.

WHAT THIS MODULE DOES
    1. detect()          — reads CPU cores, RAM, GPU and battery once.
    2. choose a tier     — "low" / "medium" / "high" from that hardware, or the
                           mode the user picked (config: performance.mode =
                           auto | eco | balanced | performance).
    3. limits            — worker threads, parallel background tasks, frame
                           interval for the HUD, a CPU budget in percent.
    4. apply_process_limits()
                         — lowers JARVIS's own process priority and leaves a
                           core or two free (CPU affinity) so the rest of the
                           PC always stays responsive.
    5. a monitor thread  — every few seconds compares total CPU use with the
                           budget. Over budget → `pressure` rises and the HUD
                           slows its animation; back under → it recovers.
                           On battery, everything is one step lighter.

    Nothing here is required: every probe is wrapped, and a missing psutil just
    means the "medium" defaults are used.

CONFIG (config/api_keys.json, all optional)
    "performance": {
        "mode": "auto",            # auto | eco | balanced | performance
        "max_cpu_percent": 0,      # 0 = choose from the tier
        "reserve_cores": -1,       # -1 = choose from the tier
        "lower_priority": true
    }
"""

from __future__ import annotations

import json
import os
import platform
import sys
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Callable, Optional

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover - psutil is in requirements, but stay safe
    psutil = None


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


CONFIG_PATH = _base_dir() / "config" / "api_keys.json"

_MODES = ("auto", "eco", "balanced", "performance")
_MODE_TO_TIER = {"eco": "low", "balanced": "medium", "performance": "high"}


@dataclass
class Hardware:
    cpu_logical: int = 4
    cpu_physical: int = 2
    ram_gb: float = 8.0
    gpu_name: str = ""
    gpu_vram_gb: float = 0.0
    on_battery: bool = False
    os: str = field(default_factory=platform.system)


@dataclass
class Limits:
    tier: str = "medium"
    worker_threads: int = 8          # asyncio executor size (mostly I/O waits)
    max_parallel_tasks: int = 2      # background tasks running at once
    native_threads: int = 2          # numpy / OpenCV / ONNX intra-op threads
    frame_ms_active: int = 33        # HUD repaint while speaking / thinking
    frame_ms_idle: int = 66          # HUD repaint while idle
    max_cpu_percent: int = 55        # whole-system CPU budget
    reserve_cores: int = 1           # cores JARVIS never schedules on
    memory_warn_percent: int = 35    # JARVIS RSS as % of total RAM


_TIER_LIMITS = {
    "low": Limits("low", worker_threads=6, max_parallel_tasks=1, native_threads=1,
                  frame_ms_active=50, frame_ms_idle=100, max_cpu_percent=40,
                  reserve_cores=1, memory_warn_percent=30),
    "medium": Limits("medium", worker_threads=8, max_parallel_tasks=2, native_threads=2,
                     frame_ms_active=33, frame_ms_idle=66, max_cpu_percent=55,
                     reserve_cores=1, memory_warn_percent=35),
    "high": Limits("high", worker_threads=12, max_parallel_tasks=4, native_threads=4,
                   frame_ms_active=16, frame_ms_idle=40, max_cpu_percent=70,
                   reserve_cores=2, memory_warn_percent=40),
}


def _read_config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        perf = data.get("performance") or {}
        return perf if isinstance(perf, dict) else {}
    except Exception:
        return {}


def detect() -> Hardware:
    hw = Hardware()
    logical = os.cpu_count() or 4
    hw.cpu_logical = logical
    hw.cpu_physical = max(1, logical // 2)
    if psutil is not None:
        try:
            hw.cpu_physical = psutil.cpu_count(logical=False) or hw.cpu_physical
        except Exception:
            pass
        try:
            hw.ram_gb = round(psutil.virtual_memory().total / (1024 ** 3), 1)
        except Exception:
            pass
        try:
            bat = psutil.sensors_battery()
            hw.on_battery = bool(bat is not None and not bat.power_plugged)
        except Exception:
            pass
    # NVIDIA only, and only if pynvml is installed (it is in requirements).
    try:
        import pynvml  # type: ignore
        pynvml.nvmlInit()
        try:
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            name = pynvml.nvmlDeviceGetName(h)
            hw.gpu_name = name.decode() if isinstance(name, bytes) else str(name)
            hw.gpu_vram_gb = round(pynvml.nvmlDeviceGetMemoryInfo(h).total / (1024 ** 3), 1)
        finally:
            pynvml.nvmlShutdown()
    except Exception:
        pass
    return hw


def tier_for(hw: Hardware) -> str:
    if hw.cpu_logical <= 2 or hw.ram_gb < 6:
        return "low"
    if hw.cpu_logical <= 4 or hw.ram_gb < 12:
        return "medium"
    return "high"


def compute_limits(hw: Hardware, cfg: Optional[dict] = None) -> Limits:
    cfg = cfg or {}
    mode = str(cfg.get("mode", "auto")).strip().lower()
    if mode not in _MODES:
        mode = "auto"
    tier = _MODE_TO_TIER.get(mode) or tier_for(hw)
    base = _TIER_LIMITS[tier]
    lim = Limits(**asdict(base))

    # Never ask for more threads than the machine has to spare.
    spare = max(1, hw.cpu_logical - lim.reserve_cores)
    # Executor threads mostly wait on the network / disk, so they cost little
    # CPU; what matters is that a few slow tools can never starve the rest.
    lim.worker_threads = max(6, lim.worker_threads)
    lim.native_threads = max(1, min(lim.native_threads, spare))
    lim.max_parallel_tasks = max(1, min(lim.max_parallel_tasks, spare))
    if hw.cpu_logical <= 2:
        lim.reserve_cores = 0          # cannot leave a core free on a dual-core

    # A dedicated GPU carries the HUD; without one, the CPU paints it.
    if not hw.gpu_name and tier == "high":
        lim.frame_ms_active = max(lim.frame_ms_active, 25)

    try:
        pct = int(cfg.get("max_cpu_percent", 0) or 0)
        if 10 <= pct <= 100:
            lim.max_cpu_percent = pct
    except (TypeError, ValueError):
        pass
    try:
        rc = int(cfg.get("reserve_cores", -1))
        if 0 <= rc < hw.cpu_logical:
            lim.reserve_cores = rc
    except (TypeError, ValueError):
        pass
    return lim


def native_thread_env(limits: Limits) -> dict:
    """Environment variables that cap BLAS/OpenMP/ONNX pools.

    Must be applied BEFORE numpy / cv2 / onnxruntime are imported; main.py does
    this on its first lines. Values the user already set are respected.
    """
    n = str(limits.native_threads)
    return {k: n for k in (
        "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "ORT_NUM_THREADS",
    )}


class ResourceGovernor:
    """Process-wide singleton. Thread-safe reads; one monitor thread writes."""

    SAMPLE_SECONDS = 3.0
    MAX_SCALE = 4.0

    def __init__(self, hw: Optional[Hardware] = None, cfg: Optional[dict] = None):
        self._cfg = _read_config() if cfg is None else cfg
        self.hw = hw or detect()
        self.limits = compute_limits(self.hw, self._cfg)
        self._scale = 1.0            # multiplies frame intervals; 1 = no throttle
        self._pressure = False
        self._last_cpu = 0.0
        self._last_rss_pct = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._listeners: list[Callable[[str], None]] = []
        self._memory_warned = 0.0

    # ── setup ────────────────────────────────────────────────────────────
    def apply_env(self) -> None:
        for k, v in native_thread_env(self.limits).items():
            os.environ.setdefault(k, v)

    def apply_process_limits(self) -> list[str]:
        """Lower priority and keep a core or two free. Returns notes for the log."""
        notes: list[str] = []
        if psutil is None:
            return notes
        try:
            proc = psutil.Process()
        except Exception:
            return notes
        if self._cfg.get("lower_priority", True):
            try:
                if self.hw.os == "Windows":
                    proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
                else:
                    proc.nice(min(19, max(proc.nice(), 5)))
                notes.append("priority lowered so other apps stay responsive")
            except Exception:
                pass
        if self.limits.reserve_cores > 0 and hasattr(proc, "cpu_affinity"):
            try:
                cores = proc.cpu_affinity()
                keep = max(1, len(cores) - self.limits.reserve_cores)
                if keep < len(cores):
                    proc.cpu_affinity(cores[:keep])
                    notes.append(f"using {keep} of {len(cores)} CPU cores")
            except Exception:
                pass
        try:
            import cv2  # type: ignore
            cv2.setNumThreads(self.limits.native_threads)
        except Exception:
            pass
        return notes

    def make_executor(self):
        from concurrent.futures import ThreadPoolExecutor
        return ThreadPoolExecutor(max_workers=max(self.limits.worker_threads,
                                                  self.limits.max_parallel_tasks + 4),
                                  thread_name_prefix="jarvis-worker")

    # ── live state ───────────────────────────────────────────────────────
    @property
    def scale(self) -> float:
        with self._lock:
            return self._scale

    @property
    def under_pressure(self) -> bool:
        with self._lock:
            return self._pressure

    def frame_ms(self, active: bool = True, base: Optional[int] = None) -> int:
        b = base if base is not None else (
            self.limits.frame_ms_active if active else self.limits.frame_ms_idle)
        s = self.scale
        if self.hw.on_battery:
            s *= 1.5
        return int(max(8, min(500, b * s)))

    def summary(self) -> str:
        h, l = self.hw, self.limits
        gpu = f", GPU {h.gpu_name}" if h.gpu_name else ""
        return (f"PC: {h.cpu_logical} threads / {h.ram_gb:g} GB RAM{gpu} → "
                f"{l.tier.upper()} profile (CPU budget {l.max_cpu_percent}%, "
                f"{l.max_parallel_tasks} parallel tasks, HUD {1000 // max(1, l.frame_ms_active)} fps)")

    def status(self) -> dict:
        return {
            "tier": self.limits.tier, "scale": round(self.scale, 2),
            "pressure": self.under_pressure, "cpu_percent": self._last_cpu,
            "jarvis_ram_percent": self._last_rss_pct,
            "max_parallel_tasks": self.limits.max_parallel_tasks,
            "on_battery": self.hw.on_battery,
        }

    def add_listener(self, cb: Callable[[str], None]) -> None:
        self._listeners.append(cb)

    def _notify(self, msg: str) -> None:
        for cb in list(self._listeners):
            try:
                cb(msg)
            except Exception:
                pass

    # ── monitor ──────────────────────────────────────────────────────────
    def update(self, system_cpu: float, rss_percent: float = 0.0) -> None:
        """Feed one sample. Separate from the thread so it can be unit-tested."""
        budget = self.limits.max_cpu_percent
        with self._lock:
            self._last_cpu = round(system_cpu, 1)
            self._last_rss_pct = round(rss_percent, 1)
            was = self._pressure
            if system_cpu > budget:
                self._scale = min(self.MAX_SCALE, self._scale * 1.5)
                self._pressure = True
            elif system_cpu < budget * 0.75:
                self._scale = max(1.0, self._scale / 1.25)
                if self._scale <= 1.05:
                    self._scale = 1.0
                    self._pressure = False
            now_pressure = self._pressure
        if now_pressure and not was:
            self._notify(f"SYS: PC is busy ({system_cpu:.0f}% CPU) — JARVIS is easing off.")
        elif was and not now_pressure:
            self._notify("SYS: PC load is back to normal — full animation restored.")
        if rss_percent >= self.limits.memory_warn_percent:
            now = time.monotonic()
            if now - self._memory_warned > 600:
                self._memory_warned = now
                import gc
                gc.collect()
                self._notify(f"SYS: JARVIS is using {rss_percent:.0f}% of RAM — "
                             "freed caches. Restart JARVIS if this keeps growing.")

    def _run(self) -> None:
        if psutil is None:
            return
        try:
            proc = psutil.Process()
            psutil.cpu_percent(interval=None)
        except Exception:
            return
        while not self._stop.wait(self.SAMPLE_SECONDS):
            try:
                cpu = psutil.cpu_percent(interval=None)
                rss = proc.memory_info().rss / max(1, psutil.virtual_memory().total) * 100
                try:
                    bat = psutil.sensors_battery()
                    self.hw.on_battery = bool(bat is not None and not bat.power_plugged)
                except Exception:
                    pass
                self.update(cpu, rss)
            except Exception:
                continue

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="jarvis-governor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


_instance: Optional[ResourceGovernor] = None
_instance_lock = threading.Lock()


def get() -> ResourceGovernor:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = ResourceGovernor()
        return _instance
