"""memory_admission -- may a heavy load start in this machine's memory?

Before a heavy component loads (the startup pipeline, a cross-repo service,
a vision analysis), its caller asks :func:`check_memory_before_heavy_init`.
The answer is decided from this machine alone: what is available now, what
the load is expected to take, and the two floors below which the host is in
danger. There are two answers -- run it here (with a warning when the room
left is under ``min_free_ram_gb``), or refuse it, because loading would
leave less than ``critical_ram_gb``. A refusal names the startup mode the
boot should go on in (:func:`fail_closed_startup_mode`).

What a load takes is learned: :class:`AdaptiveMemoryEstimator` keeps a
moving average of what each named load really took, persisted beside the
other state, so the next boot plans with it (the kernel's boot-load meter
writes and reads it).

This was the local half of the GCP OOM prevention bridge, whose other half
started a cloud VM to take the load. With no cloud, that half -- and the
"graceful degradation" ladder that followed a failed VM -- never ran.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

#: The floors and learning settings, from the environment (the names the
#: bridge read, so a configured host keeps its figures).
THRESHOLDS: Dict[str, float] = {
    "min_free_ram_gb": float(os.getenv("JARVIS_MIN_FREE_RAM_GB", "2.0")),
    "critical_ram_gb": float(os.getenv("JARVIS_CRITICAL_RAM_GB", "1.5")),
    "estimation_safety_factor": float(os.getenv("JARVIS_ESTIMATION_SAFETY", "1.2")),
    "adaptive_learning_rate": float(os.getenv("JARVIS_ADAPTIVE_RATE", "0.3")),
}

#: What each named load is assumed to take (MB) until one has been measured.
HEAVY_COMPONENT_MEMORY_ESTIMATES: Dict[str, int] = {
    "agi_hub": 4000,
    "neural_mesh": 2000,
    "jarvis_prime": 6000,
    "reactor_core": 3000,
    "vision_system": 1500,
    "startup_initialization": 3000,
    "vosk": 2000,
    "whisper": 2000,
    "whisper_large": 3000,
    "whisper_medium": 2000,
    "whisper_small": 1000,
    "speechbrain": 800,
    "ecapa_tdnn": 500,
    "pytorch_runtime": 1500,
    "transformers": 500,
    "default": 500,
}


class MemoryDecision(Enum):
    """Where a heavy load may run: here, or nowhere."""
    LOCAL = "local"
    ABORT = "abort"


@dataclass
class MemoryCheckResult:
    """One answer, and the startup mode the boot should be in after it."""
    decision: MemoryDecision
    can_proceed_locally: bool
    available_ram_gb: float
    required_ram_gb: float
    memory_pressure_percent: float
    reason: str
    recommendations: List[str] = field(default_factory=list)
    component_name: str = ""
    adaptive_estimate_used: bool = False
    actual_estimate_mb: int = 0
    recommended_startup_mode: str = "local_full"
    force_mode_apply: bool = False
    skip_local_prewarm: bool = False


class AdaptiveMemoryEstimator:
    """What each named load really takes, learned and persisted.

    A learned figure is a moving average of measured loads, kept within half
    to twice the table's figure, and planned with a safety factor."""

    def __init__(self, history_file: Optional[Path] = None):
        self._history_file = history_file or Path(
            os.getenv("JARVIS_MEMORY_HISTORY",
                      str(_state_dirs().data_dir / "memory_history.json")))
        self._learned_estimates: Dict[str, int] = {}
        self._usage_history: Dict[str, List[Dict[str, Any]]] = {}
        self._load_history()

    def _load_history(self) -> None:
        try:
            if self._history_file.exists():
                data = json.loads(self._history_file.read_text())
                self._learned_estimates = data.get("estimates", {})
                self._usage_history = data.get("history", {})
        except Exception as exc:  # noqa: BLE001 -- no history: the table plans
            logger.debug("[MemoryAdmission] could not load history: %s", exc)

    def _save_history(self) -> None:
        try:
            self._history_file.parent.mkdir(parents=True, exist_ok=True)
            self._history_file.write_text(json.dumps({
                "estimates": self._learned_estimates,
                "history": self._usage_history,
                "last_updated": time.time(),
            }, indent=2))
        except Exception as exc:  # noqa: BLE001 -- learned again next boot
            logger.debug("[MemoryAdmission] could not save history: %s", exc)

    def get_estimate(self, component: str, use_base: bool = False) -> Tuple[int, bool]:
        """(estimate_mb, learned): the learned figure with its safety factor,
        or the table's when nothing has been learned (or *use_base*)."""
        key = component.lower()
        base = HEAVY_COMPONENT_MEMORY_ESTIMATES.get(key, HEAVY_COMPONENT_MEMORY_ESTIMATES["default"])
        if use_base or key not in self._learned_estimates:
            return base, False
        return int(self._learned_estimates[key] * THRESHOLDS["estimation_safety_factor"]), True

    def record_actual_usage(self, component: str, actual_mb: int,
                            estimated_mb: int, succeeded: bool) -> None:
        """Learn from one measured load (the last ten are kept)."""
        key = component.lower()
        history = self._usage_history.setdefault(key, [])
        history.append({"actual_mb": actual_mb, "estimated_mb": estimated_mb,
                        "succeeded": succeeded, "timestamp": time.time()})
        del history[:-10]
        rate = THRESHOLDS["adaptive_learning_rate"]
        current = self._learned_estimates.get(key, estimated_mb)
        learned = int(current * (1 - rate) + actual_mb * rate)
        base = HEAVY_COMPONENT_MEMORY_ESTIMATES.get(key, 500)
        self._learned_estimates[key] = max(int(base * 0.5), min(int(base * 2.0), learned))
        self._save_history()


_adaptive_estimator: Optional[AdaptiveMemoryEstimator] = None


def get_adaptive_estimator() -> AdaptiveMemoryEstimator:
    """The process's estimator (its history is the persisted one)."""
    global _adaptive_estimator
    if _adaptive_estimator is None:
        _adaptive_estimator = AdaptiveMemoryEstimator()
    return _adaptive_estimator


def fail_closed_startup_mode(available_gb: Optional[float]) -> str:
    """The mode a boot goes on in when a load is refused (or the memory
    reading itself failed): the less room, the more careful."""
    critical_floor = max(0.5, THRESHOLDS["critical_ram_gb"])
    low_ram_floor = max(critical_floor, float(os.getenv("JARVIS_OOM_FAIL_CLOSED_LOW_RAM_GB", "4.0")))
    if available_gb is None or available_gb >= low_ram_floor:
        return "sequential" if available_gb is None else "local_optimized"
    return "minimal" if available_gb < critical_floor else "sequential"


def _pressure_percent(available_gb: float, total_gb: float) -> float:
    """Share of RAM in use, held to 0..100: a published reading can exceed
    what this process sees as total (a container, a smaller runner)."""
    if total_gb <= 0:
        return 50.0
    return min(100.0, max(0.0, (total_gb - available_gb) / total_gb * 100.0))


def _measured_status() -> Optional[Tuple[float, float]]:
    """The boot's own measurement, when the kernel has published one."""
    shared = os.environ.get("JARVIS_MEASURED_AVAILABLE_GB")
    if not shared:
        return None
    try:
        import psutil
        available = float(shared)
        total = psutil.virtual_memory().total / (1024 ** 3)
        return available, _pressure_percent(available, total)
    except (ValueError, TypeError, ImportError):
        return None


async def _memory_status() -> Tuple[float, float]:
    """(available_gb, pressure_percent): the boot's measurement, then the
    startup manager's reading, then the resource guard's, then psutil."""
    measured = _measured_status()
    if measured is not None:
        return measured
    try:
        from core.memory_aware_startup import get_startup_manager
        status = await (await get_startup_manager()).get_memory_status()
        return status.available_gb, status.memory_pressure
    except Exception as exc:  # noqa: BLE001 -- the next reader decides
        logger.debug("[MemoryAdmission] startup manager reading failed: %s", exc)
    try:
        from core.proactive_resource_guard import get_proactive_resource_guard
        total_gb, available_gb, used_gb = get_proactive_resource_guard().get_memory_info()
        return available_gb, (used_gb / total_gb * 100) if total_gb > 0 else 0.0
    except Exception as exc:  # noqa: BLE001
        logger.debug("[MemoryAdmission] resource guard reading failed: %s", exc)
    try:
        import psutil
        memory = psutil.virtual_memory()
        return memory.available / (1024 ** 3), memory.percent
    except ImportError:
        return 2.0, 85.0  # unreadable: assume constrained


def decide(component: str, available_gb: float,
           required_gb: float) -> Tuple[MemoryDecision, str, List[str]]:
    """(decision, reason, recommendations) for one load, from the room it leaves."""
    remaining = available_gb - required_gb
    critical, minimum = THRESHOLDS["critical_ram_gb"], THRESHOLDS["min_free_ram_gb"]
    if remaining < critical:
        return (MemoryDecision.ABORT,
                f"Loading {component} would leave only {remaining:.1f}GB free (< {critical}GB critical)",
                [f"Free memory before loading {component}"])
    if remaining < minimum:
        return (MemoryDecision.LOCAL, f"Borderline RAM ({remaining:.1f}GB after load)",
                [f"Low RAM warning: {remaining:.1f}GB will remain after loading {component}"])
    return (MemoryDecision.LOCAL,
            f"Sufficient RAM ({remaining:.1f}GB will remain after loading {component})",
            [f"Safe to load {component} locally"])


async def check_memory_before_heavy_init(component: str,
                                         estimated_mb: Optional[int] = None) -> MemoryCheckResult:
    """Ask before loading *component*: may it run in this machine's memory?
    Without *estimated_mb*, the learned (or table) figure is used."""
    learned = False
    if estimated_mb is None:
        estimated_mb, learned = get_adaptive_estimator().get_estimate(component)
    available_gb, pressure = await _memory_status()
    required_gb = estimated_mb / 1024
    decision, reason, recommendations = decide(component, available_gb, required_gb)
    local = decision is MemoryDecision.LOCAL
    mode = "local_full" if local else fail_closed_startup_mode(available_gb)
    logger.info("[MemoryAdmission] %s: %s -- %s (available %.1fGB, needs %.1fGB, pressure %.0f%%)",
                component, decision.value, reason, available_gb, required_gb, pressure)
    return MemoryCheckResult(
        decision=decision, can_proceed_locally=local, available_ram_gb=available_gb,
        required_ram_gb=required_gb, memory_pressure_percent=pressure, reason=reason,
        recommendations=recommendations, component_name=component,
        adaptive_estimate_used=learned, actual_estimate_mb=estimated_mb,
        recommended_startup_mode=mode, force_mode_apply=not local, skip_local_prewarm=not local)
