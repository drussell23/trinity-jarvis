#!/usr/bin/env python3
"""
Advanced Memory Quantizer - Intelligent Memory Management for JARVIS
=====================================================================

Production-grade memory management system with UAE/SAI/Learning Database integration.
Zero hardcoding, fully async, adaptive, self-healing, and intelligent.

Features:
- Dynamic memory tier management with ML-driven optimization
- Integration with UAE for predictive memory planning
- Integration with SAI for environment-aware memory allocation
- Learning Database integration for pattern-based optimization
- Predictive memory pressure detection
- Adaptive quantization strategies
- Cross-session memory usage learning
- Emergency cleanup with graceful degradation
- Real-time metrics and telemetry

Architecture:
    MemoryQuantizer (orchestrator)
    ├── MemoryTierManager (dynamic tier calculation)
    ├── PredictiveMemoryPlanner (ML-based forecasting)
    ├── AdaptiveOptimizer (context-aware optimization)
    ├── MemoryPatternLearner (learns from history)
    ├── EmergencyCleanupCoordinator (critical response)
    └── MetricsCollector (telemetry)

Author: JARVIS Contributors
Date: October 2025
Version: 2.0.0 - UAE/SAI/Learning Database Integration
"""

import asyncio
import logging
import psutil
import gc
import os
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple, Callable, Set
from enum import Enum
from collections import deque, defaultdict

from backend.core.memory_types import PressurePolicy, PressureTier, host_pressure_policy
from .native_memory_telemetry import macos_page_counts, macos_pressure_level
import json

# NumPy for ML features
try:
    import numpy as np
    NUMPY_AVAILABLE = True
except ImportError:
    NUMPY_AVAILABLE = False
    logging.warning("NumPy not available - ML features disabled")

logger = logging.getLogger(__name__)

# v266.0: Mmap thrash detection via kernel pageins
THRASH_PAGEIN_HEALTHY = int(os.getenv("THRASH_PAGEIN_HEALTHY", "100"))
THRASH_PAGEIN_WARNING = int(os.getenv("THRASH_PAGEIN_WARNING", "500"))
THRASH_PAGEIN_EMERGENCY = int(os.getenv("THRASH_PAGEIN_EMERGENCY", "2000"))
THRASH_SUSTAINED_SECONDS = int(os.getenv("THRASH_SUSTAINED_SECONDS", "10"))
THRASH_EMERGENCY_SUSTAINED_SECONDS = int(
    os.getenv("THRASH_EMERGENCY_SUSTAINED_SECONDS", "10")
)
THRASH_RECOVERY_SUSTAINED_SECONDS = int(
    os.getenv("THRASH_RECOVERY_SUSTAINED_SECONDS", "20")
)
THRASH_PAGEIN_PANIC_MULTIPLIER = float(
    os.getenv("THRASH_PAGEIN_PANIC_MULTIPLIER", "4.0")
)
THRASH_PAGEIN_EMA_ALPHA = float(os.getenv("THRASH_PAGEIN_EMA_ALPHA", "0.35"))


def _env_number(name: str, default: float, cast: Callable = float):
    try:
        return cast(os.getenv(name, default))
    except (TypeError, ValueError):
        return cast(default)


# Optimization strategies are governed by their MEASURED yield (StrategyYieldLedger):
# a strategy whose effect is indistinguishable from the footprint's own jitter is
# suspended, re-probed on an exponential backoff, and re-armed at once when the
# tier worsens past the one it last failed at.
YIELD_NOISE_MULTIPLE = _env_number("JARVIS_QUANTIZER_YIELD_NOISE_MULTIPLE", 2.0)
YIELD_REPROBE_MAX_S = _env_number("JARVIS_QUANTIZER_YIELD_REPROBE_MAX_S", 1800.0)
STRATEGY_SETTLE_S = _env_number("JARVIS_QUANTIZER_STRATEGY_SETTLE_S", 0.5)
# Trend prediction: samples in the regression window, how far ahead the monitor
# looks, and the confidence a forecast needs before it may pre-empt.
TREND_WINDOW = max(4, _env_number("JARVIS_QUANTIZER_TREND_WINDOW", 50, int))
PREDICT_HORIZON_MIN = _env_number("JARVIS_QUANTIZER_PREDICT_HORIZON_MIN", 5.0)
PREDICT_CONFIDENCE = _env_number("JARVIS_QUANTIZER_PREDICT_CONFIDENCE", 0.7)
THRASH_PANIC_REQUIRE_CORROBORATION = (
    os.getenv("THRASH_PANIC_REQUIRE_CORROBORATION", "true").strip().lower()
    not in {"0", "false", "no", "off"}
)
THRASH_PANIC_CORROBORATION_EMA_RATIO = float(
    os.getenv("THRASH_PANIC_CORROBORATION_EMA_RATIO", "0.70")
)
THRASH_EXIT_RATIO = float(os.getenv("THRASH_EXIT_RATIO", "0.7"))
THRASH_PAGEIN_EMERGENCY_EXIT = THRASH_PAGEIN_EMERGENCY * THRASH_EXIT_RATIO


# ============================================================================
# Data Models
# ============================================================================

class MemoryTier(Enum):
    """Memory usage tiers for quantization - dynamically calculated"""
    ABUNDANT = "abundant"     # < 40% - Full performance mode
    OPTIMAL = "optimal"       # 40-60% - Normal operation
    ELEVATED = "elevated"     # 60-75% - Proactive optimization
    CONSTRAINED = "constrained"  # 75-85% - Aggressive optimization
    CRITICAL = "critical"     # 85-95% - Emergency mode
    EMERGENCY = "emergency"   # > 95% - Survival mode

    @property
    def severity(self) -> int:
        """0 (abundant) .. 5 (emergency): the declaration order above."""
        return list(MemoryTier).index(self)


class MemoryPressure(Enum):
    """System memory pressure states (macOS specific)"""
    NORMAL = "normal"
    WARN = "warn"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class OptimizationStrategy(Enum):
    """Optimization strategies - learned from patterns"""
    CACHE_PRUNING = "cache_pruning"
    LAZY_LOADING = "lazy_loading"
    AGGRESSIVE_GC = "aggressive_gc"
    COMPONENT_UNLOAD = "component_unload"
    BUFFER_REDUCTION = "buffer_reduction"
    EMERGENCY_CLEANUP = "emergency_cleanup"
    PREDICTIVE_PREEMPT = "predictive_preempt"


@dataclass
class MemoryMetrics:
    """Real-time memory metrics"""
    timestamp: float
    process_memory_gb: float
    system_memory_gb: float
    system_memory_percent: float
    system_memory_available_gb: float
    tier: MemoryTier
    pressure: MemoryPressure
    swap_used_gb: float = 0.0
    page_faults: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary"""
        return {
            **asdict(self),
            'tier': self.tier.value,
            'pressure': self.pressure.value
        }


@dataclass
class OptimizationResult:
    """Result of optimization operation"""
    success: bool
    tier_before: MemoryTier
    tier_after: MemoryTier
    memory_freed_mb: float
    strategies_applied: List[str]
    duration_ms: float
    timestamp: float
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class MemoryPattern:
    """Learned memory usage pattern"""
    pattern_id: str
    component: str
    average_memory_mb: float
    peak_memory_mb: float
    memory_growth_rate: float  # MB/hour
    usage_count: int
    last_seen: float
    confidence: float
    metadata: Dict[str, Any] = field(default_factory=dict)


# ============================================================================
# Predictive Memory Planner
# ============================================================================

class PredictiveMemoryPlanner:
    """ML-driven memory forecasting and planning"""

    def __init__(self, history_size: int = 500):
        self.history_size = history_size
        self.metrics_history: deque = deque(maxlen=history_size)
        self.pattern_history: Dict[str, deque] = defaultdict(lambda: deque(maxlen=100))

    def add_metrics(self, metrics: MemoryMetrics):
        """Add metrics to history"""
        self.metrics_history.append(metrics)

    def predict_memory_pressure(
        self, horizon_minutes: int = 10, policy: Optional[PressurePolicy] = None,
    ) -> Tuple[MemoryTier, float]:
        """Predict memory tier in the future -- judged by *policy* (the host's
        one pressure policy) when given, so a prediction and a reading agree
        on what "critical" means."""
        if len(self.metrics_history) < 10 or not NUMPY_AVAILABLE:
            return MemoryTier.OPTIMAL, 0.0

        recent = list(self.metrics_history)[-TREND_WINDOW:]
        usage = np.array([m.system_memory_percent for m in recent], dtype=float)
        t = np.array([m.timestamp for m in recent], dtype=float)
        t -= t[0]
        span_s = float(t[-1])
        current = self._usage_to_tier(float(usage[-1]), policy)
        if span_s <= 0 or len(usage) < 4:
            return current, 0.0

        # A trend is the slope the WHOLE window and its most recent half agree
        # on. A ramp that has levelled off (a boot loading its models, then
        # steady) has a recent slope near zero, and is not a trend.
        half = len(usage) // 2
        coeffs_full = np.polyfit(t, usage, 1)
        slope_full = float(coeffs_full[0])
        slope_recent = float(np.polyfit(t[half:] - t[half], usage[half:], 1)[0]) \
            if t[-1] > t[half] else 0.0
        slope = min(slope_full, slope_recent)

        # Confidence is how well a line explains the window (R^2), scaled by
        # how far the recent half confirms it. Low variance alone is no
        # evidence of a trend: a flat series has none.
        fitted = np.polyval(coeffs_full, t)
        ss_tot = float(np.sum((usage - usage.mean()) ** 2))
        r2 = 1.0 - float(np.sum((usage - fitted) ** 2)) / ss_tot if ss_tot > 0 else 0.0
        if slope <= 0:
            return current, max(0.0, min(1.0, r2))
        agreement = max(0.0, min(1.0, slope_recent / slope_full)) if slope_full > 0 else 0.0
        confidence = max(0.0, min(1.0, r2 * agreement))

        # Never extrapolate further ahead than the span actually observed.
        horizon_s = min(horizon_minutes * 60.0, span_s)
        predicted_usage = min(100.0, float(usage[-1]) + slope * horizon_s)
        return self._usage_to_tier(predicted_usage, policy), confidence

    def footprint_jitter_mb(self) -> Tuple[float, float]:
        """Typical sample-to-sample movement of (process RSS, system available)
        in MB with no optimization involved -- a robust scale (1.4826 x the
        median absolute delta, the standard deviation for Gaussian noise) of
        the history's own deltas. Centred on zero, not on the median delta: a
        footprint that wobbles +/-1 MB has a median delta of +1 MB and would
        otherwise measure as noiseless. An optimization that moves the
        footprint by no more than this has not been shown to do anything."""
        if len(self.metrics_history) < 3 or not NUMPY_AVAILABLE:
            return 0.0, 0.0
        recent = list(self.metrics_history)[-TREND_WINDOW:]

        def mad(values: List[float]) -> float:
            d = np.diff(np.asarray(values, dtype=float)) * 1024.0
            return float(1.4826 * np.median(np.abs(d)))

        return (mad([m.process_memory_gb for m in recent]),
                mad([m.system_memory_available_gb for m in recent]))

    def suggest_optimal_strategies(self, current_tier: MemoryTier) -> List[OptimizationStrategy]:
        """Suggest optimal strategies for current tier"""
        strategy_map = {
            MemoryTier.ABUNDANT: [],
            MemoryTier.OPTIMAL: [OptimizationStrategy.CACHE_PRUNING],
            MemoryTier.ELEVATED: [
                OptimizationStrategy.CACHE_PRUNING,
                OptimizationStrategy.LAZY_LOADING
            ],
            MemoryTier.CONSTRAINED: [
                OptimizationStrategy.CACHE_PRUNING,
                OptimizationStrategy.LAZY_LOADING,
                OptimizationStrategy.AGGRESSIVE_GC
            ],
            MemoryTier.CRITICAL: [
                OptimizationStrategy.CACHE_PRUNING,
                OptimizationStrategy.LAZY_LOADING,
                OptimizationStrategy.AGGRESSIVE_GC,
                OptimizationStrategy.COMPONENT_UNLOAD,
                OptimizationStrategy.BUFFER_REDUCTION
            ],
            MemoryTier.EMERGENCY: [
                OptimizationStrategy.EMERGENCY_CLEANUP,
                OptimizationStrategy.COMPONENT_UNLOAD,
                OptimizationStrategy.AGGRESSIVE_GC
            ]
        }
        return strategy_map.get(current_tier, [])

    @staticmethod
    def _usage_to_tier(usage_percent: float, policy: Optional[PressurePolicy] = None) -> MemoryTier:
        """Convert usage percentage to tier: by the host policy when given
        (a private table here predicted "critical" at 85% on a host whose
        policy -- rebased for J-Prime's pinned model -- puts it at 89%)."""
        if policy is not None:
            return MemoryTier[policy.classify(usage_percent).name]
        if usage_percent >= 95:
            return MemoryTier.EMERGENCY
        elif usage_percent >= 85:
            return MemoryTier.CRITICAL
        elif usage_percent >= 75:
            return MemoryTier.CONSTRAINED
        elif usage_percent >= 60:
            return MemoryTier.ELEVATED
        elif usage_percent >= 40:
            return MemoryTier.OPTIMAL
        else:
            return MemoryTier.ABUNDANT


# ============================================================================
# Strategy Yield Ledger
# ============================================================================

@dataclass
class _StrategyRecord:
    runs: int = 0
    effective_runs: int = 0
    consecutive_ineffective: int = 0
    last_freed_mb: float = 0.0
    last_cost_s: float = 0.0
    suspended_until: float = 0.0       # monotonic
    suspended_at_severity: int = -1


class StrategyYieldLedger:
    """What each optimization strategy actually frees, and whether it may run.

    A strategy is *effective* when it moves the process RSS or the system's
    available memory by more than YIELD_NOISE_MULTIPLE x that signal's own
    sample-to-sample jitter. After an ineffective run it is suspended for
    ``base_s * 2**(n-1)`` (n consecutive ineffective runs), capped at
    YIELD_REPROBE_MAX_S; an effective run clears that. A suspension is lifted
    early when the tier worsens past the one it failed at -- different
    conditions, new evidence needed. A strategy never measured always runs.

    This is the evidence the old fixed "impact" table promised to learn: a
    full gc.collect() on a large heap holds the GIL for 1-1.5 s, and on a host
    whose pressure lives in other processes it frees nothing.
    """

    def __init__(self, base_s: float) -> None:
        self._base_s = max(1e-3, float(base_s))
        self._records: Dict[OptimizationStrategy, _StrategyRecord] = defaultdict(_StrategyRecord)

    def allows(self, strategy: OptimizationStrategy, severity: int,
               now: Optional[float] = None) -> bool:
        rec = self._records.get(strategy)
        if rec is None or rec.consecutive_ineffective == 0:
            return True
        now = time.monotonic() if now is None else now
        return now >= rec.suspended_until or severity > rec.suspended_at_severity

    def last_freed_mb(self, strategy: OptimizationStrategy) -> float:
        """What the strategy's most recent run freed, as booked by record()."""
        rec = self._records.get(strategy)
        return rec.last_freed_mb if rec is not None else 0.0

    def record(self, strategy: OptimizationStrategy, *, freed_process_mb: float,
               freed_system_mb: float, cost_s: float, jitter: Tuple[float, float],
               severity: int, now: Optional[float] = None) -> bool:
        """Book one run; returns whether it was effective."""
        now = time.monotonic() if now is None else now
        noise_p, noise_s = jitter
        effective = (freed_process_mb > YIELD_NOISE_MULTIPLE * noise_p
                     or freed_system_mb > YIELD_NOISE_MULTIPLE * noise_s)
        rec = self._records[strategy]
        rec.runs += 1
        rec.last_freed_mb = max(freed_process_mb, freed_system_mb)
        rec.last_cost_s = cost_s
        if effective:
            rec.effective_runs += 1
            rec.consecutive_ineffective = 0
            rec.suspended_until = 0.0
            rec.suspended_at_severity = -1
            return True
        rec.consecutive_ineffective += 1
        delay = min(YIELD_REPROBE_MAX_S, self._base_s * 2 ** (rec.consecutive_ineffective - 1))
        rec.suspended_until = now + delay
        rec.suspended_at_severity = severity
        logger.info(
            "[MemoryQuantizer] %s freed %.1f MB in %.2f s (noise %.1f/%.1f MB): "
            "suspended %.0f s unless pressure worsens",
            strategy.value, rec.last_freed_mb, cost_s, noise_p, noise_s, delay,
        )
        return False

    def snapshot(self) -> Dict[str, Any]:
        now = time.monotonic()
        return {
            s.value: {
                "runs": r.runs,
                "effective_runs": r.effective_runs,
                "last_freed_mb": round(r.last_freed_mb, 1),
                "last_cost_s": round(r.last_cost_s, 3),
                "suspended_for_s": round(max(0.0, r.suspended_until - now), 1)
                if r.consecutive_ineffective else 0.0,
            }
            for s, r in self._records.items()
        }


# ============================================================================
# Memory Pattern Learner
# ============================================================================

class MemoryPatternLearner:
    """Learn memory usage patterns and correlate with system events"""

    def __init__(self):
        self.patterns: Dict[str, MemoryPattern] = {}
        self.component_usage: Dict[str, List[float]] = defaultdict(list)

    async def learn_pattern(self, component: str, memory_mb: float, metadata: Optional[Dict] = None):
        """Learn memory usage pattern for a component"""
        pattern_id = f"memory_pattern_{component}"

        # Update usage history
        self.component_usage[component].append(memory_mb)
        if len(self.component_usage[component]) > 100:
            self.component_usage[component].pop(0)

        # Calculate statistics
        usage_history = self.component_usage[component]
        avg_memory = sum(usage_history) / len(usage_history)
        peak_memory = max(usage_history)

        # Calculate growth rate (simple linear)
        growth_rate = 0.0
        if len(usage_history) >= 10 and NUMPY_AVAILABLE:
            x = np.arange(len(usage_history))
            y = np.array(usage_history)
            coeffs = np.polyfit(x, y, 1)
            growth_rate = coeffs[0] * 360  # MB per hour (assuming 10s intervals)

        # Create or update pattern
        if pattern_id in self.patterns:
            pattern = self.patterns[pattern_id]
            pattern.average_memory_mb = avg_memory
            pattern.peak_memory_mb = peak_memory
            pattern.memory_growth_rate = growth_rate
            pattern.usage_count += 1
            pattern.last_seen = time.time()
            pattern.confidence = min(1.0, pattern.usage_count / 50)
        else:
            pattern = MemoryPattern(
                pattern_id=pattern_id,
                component=component,
                average_memory_mb=avg_memory,
                peak_memory_mb=peak_memory,
                memory_growth_rate=growth_rate,
                usage_count=1,
                last_seen=time.time(),
                confidence=0.1,
                metadata=metadata or {}
            )
            self.patterns[pattern_id] = pattern

    def get_pattern(self, component: str) -> Optional[MemoryPattern]:
        """Get learned pattern for component"""
        pattern_id = f"memory_pattern_{component}"
        return self.patterns.get(pattern_id)

    def predict_component_memory(self, component: str, horizon_minutes: int = 10) -> float:
        """Predict future memory usage for component"""
        pattern = self.get_pattern(component)
        if pattern and pattern.confidence > 0.5:
            # Project forward using growth rate
            future_memory = pattern.average_memory_mb + (pattern.memory_growth_rate * (horizon_minutes / 60))
            return max(0, future_memory)
        return 0.0


# ============================================================================
# Advanced Memory Quantizer
# ============================================================================

#: This quantizer's tier for each verdict tier: the tier each starts at
#: (``memory_sovereign.judges.memory_quantizer``), strictest first.
_TIER_AT_VERDICT = ((MemoryTier.CRITICAL, "critical_at_tier"), (MemoryTier.CONSTRAINED, "constrained_at_tier"),
                    (MemoryTier.ELEVATED, "elevated_at_tier"))


def _fresh_verdict_tier() -> Tuple[Optional[MemoryTier], str]:
    """(this quantizer's tier from the machine's fresh memory verdict, or
    None; what decided). Never raises."""
    try:
        from backend.core import sovereign_state
        tier, why = sovereign_state.fresh_tier()
        if tier is None:
            return None, why
        return sovereign_state.judged_as("memory_quantizer", tier, _TIER_AT_VERDICT, MemoryTier.OPTIMAL), why
    except (ImportError, ValueError) as exc:
        return None, f"no memory verdict: {exc}"


class MemoryQuantizer:
    """
    Advanced memory quantization system with UAE/SAI integration
    Zero hardcoding, fully dynamic, self-learning, and adaptive
    """

    #: What decided current_tier (``_base_tier``): the memory verdict, or the host percentage and why.
    tier_source: str = "not measured yet"

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        uae_engine=None,
        sai_engine=None,
    ):
        """
        Initialize Advanced Memory Quantizer

        Args:
            config: Configuration dictionary (optional)
            uae_engine: Unified Awareness Engine instance (optional)
            sai_engine: Situational Awareness Engine instance (optional)
        """
        # Configuration with intelligent defaults
        self.config = config or {}

        # Dynamic thresholds (learned over time, not hardcoded)
        self.tier_thresholds = self.config.get('tier_thresholds', {
            'abundant': 40,
            'optimal': 60,
            'elevated': 75,
            'constrained': 85,
            'critical': 95
        })

        # Integration points
        self.uae_engine = uae_engine
        self.sai_engine = sai_engine

        # Core components
        self.planner = PredictiveMemoryPlanner()
        self.pattern_learner = MemoryPatternLearner()

        # State management. OPTIMAL until the monitor's first reading -- an
        # assumption, so that reading is the starting tier, not a "change".
        self.current_tier = MemoryTier.OPTIMAL
        self._tier_measured = False
        self.current_metrics: Optional[MemoryMetrics] = None
        self.metrics_history: deque = deque(maxlen=1000)
        self.optimization_history: deque = deque(maxlen=100)

        # Monitoring
        self.monitoring = False
        self.monitor_task: Optional[asyncio.Task] = None
        self.monitor_interval = self.config.get('monitor_interval_seconds', 10.0)
        # Re-probe backoff starts at one monitor cycle.
        self._yield_ledger = StrategyYieldLedger(base_s=self.monitor_interval)

        # Callbacks for tier changes
        self.tier_change_callbacks: List[Callable] = []
        #: Told every measurement the monitor takes (``register_sample_callback``).
        self._sample_callbacks: List[Callable] = []

        # Performance tracking
        self.total_optimizations = 0
        self.total_memory_freed_gb = 0.0
        self.optimization_success_rate = 1.0

        # Component tracking
        self.tracked_components: Set[str] = set()

        # v266.0: Memory reservation system
        # Allows components to "reserve" RAM in accounting before actually allocating.
        # Reservations are factored into tier calculations so other components see
        # accurate available headroom.
        self._memory_reservations: Dict[str, Tuple[float, str]] = {}

        # v266.0: Thrash detection state
        self._last_pageins: Optional[int] = None
        self._last_pagein_time: float = 0.0
        self._pagein_rate: float = 0.0  # pageins/sec
        self._pagein_rate_ema: float = 0.0
        self._thrash_state: str = "healthy"  # healthy, thrashing, emergency
        self._thrash_warning_since: float = 0.0
        self._thrash_emergency_since: float = 0.0
        self._thrash_recovery_since: float = 0.0
        self._thrash_callbacks: List[Callable] = []
        self._unload_callbacks: List[Callable] = []
        self._recovery_callbacks: List[Callable] = []

        # v267.0: Epoch fencing and broker back-reference for MemorySnapshot
        self._supervisor_epoch: int = 0
        self._broker_ref = None  # Set by MemoryBudgetBroker after init

        logger.info("Advanced Memory Quantizer initialized")
        logger.info(f"  Config: {self.config}")
        # The quantizer is created early in boot, before these engines exist;
        # each is connected when it comes up (_attach_collaborators).
        self._attach_collaborators()

    #: attribute -> (module path under backend/, the module's singleton global)
    _COLLABORATORS = {
        "uae_engine": ("intelligence.unified_awareness_engine", "_uae_instance"),
        "sai_engine": ("vision.situational_awareness.core_engine", "_sai_engine"),
    }

    def _attach_collaborators(self) -> None:
        """Connect the engines this quantizer works with once they exist.

        Every caller asks for the quantizer without them (the process-wide
        singleton is created before any of them), so it ran unconnected for
        the whole session: UAE's predictions were never consulted. Each is found as its own module's
        singleton -- never imported or created here (that is the boot's job)
        -- under either import name the tree loads it by.
        """
        for attr, (module_path, global_name) in self._COLLABORATORS.items():
            if getattr(self, attr, None) is not None:
                continue
            instance = None
            for name in (f"backend.{module_path}", module_path):
                module = sys.modules.get(name)
                instance = getattr(module, global_name, None) if module else None
                if instance is not None:
                    break
            if instance is None or getattr(instance, "_initialized", True) is False:
                continue
            setattr(self, attr, instance)
            logger.info(f"[MemoryQuantizer] connected to {module_path.rsplit('.', 1)[-1]}")

    @property
    def thrash_state(self) -> str:
        """Current thrash state: 'healthy', 'thrashing', or 'emergency'."""
        return self._thrash_state

    @property
    def pagein_rate_ema(self) -> float:
        """The smoothed page-in rate (pages/s) the thrash state is judged from."""
        return self._pagein_rate_ema

    async def initialize(self):
        """Async initialization - start monitoring"""
        # Start monitoring
        await self.start_monitoring()

        logger.info("✅ Memory Quantizer initialized and monitoring started")

    # ========================================================================
    # Core Memory Management
    # ========================================================================

    def get_current_metrics(self) -> MemoryMetrics:
        """Get current memory metrics (macOS-aware)"""
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()
        process = psutil.Process()
        process_mem = process.memory_info()

        # Get system memory pressure (macOS specific - PRIMARY signal)
        pressure = self._get_memory_pressure()

        # Calculate macOS-aware memory pressure percentage
        # macOS uses: wired + active + compressed as "truly used"
        # inactive and purgeable can be freed instantly
        macos_pressure_percent = self._calculate_macos_memory_pressure(mem)

        # v266.0: Factor in memory reservations from other components
        reserved_gb = self.get_total_reserved_gb()
        if reserved_gb > 0:
            reserved_bytes = reserved_gb * 1024 * 1024 * 1024
            # Recalculate pressure including reservations as "used"
            effective_used = self._true_used_bytes(mem) + reserved_bytes
            macos_pressure_percent = min(100.0, (effective_used / mem.total) * 100)
            logger.debug(
                f"[MemReserve] Adjusted pressure: {macos_pressure_percent:.1f}% "
                f"(+{reserved_gb:.2f}GB reserved)"
            )

        # Calculate tier based on macOS kernel pressure, not psutil percent
        policy = host_pressure_policy(mem.total / (1024 ** 3))
        tier = self._calculate_tier_macos(pressure, macos_pressure_percent, policy)

        metrics = MemoryMetrics(
            timestamp=time.time(),
            process_memory_gb=process_mem.rss / (1024 ** 3),
            system_memory_gb=mem.total / (1024 ** 3),
            system_memory_percent=macos_pressure_percent,  # Use macOS-aware calculation
            system_memory_available_gb=mem.available / (1024 ** 3),
            tier=tier,
            pressure=pressure,
            swap_used_gb=swap.used / (1024 ** 3),
            page_faults=getattr(process_mem, 'pfaults', 0),
            metadata=self._metrics_metadata(mem, macos_pressure_percent, reserved_gb)
        )

        self.current_metrics = metrics
        return metrics

    def _metrics_metadata(self, mem: Any, macos_pressure_percent: float, reserved_gb: float) -> Dict[str, Any]:
        """What a metrics reading carries besides its fields: the raw page
        lists, both percentages, reservations, and what decided the tier."""
        gb = 1024 ** 3
        return {
            'process_pid': os.getpid(),
            'python_version': sys.version.split()[0],
            'psutil_percent': mem.percent,  # Keep original for comparison
            'macos_pressure_percent': macos_pressure_percent,
            **{f'{name}_gb': getattr(mem, name, 0) / gb for name in ('wired', 'active', 'inactive', 'compressed')},
            'reserved_gb': reserved_gb,
            'tier_source': self.tier_source,
        }

    async def get_current_metrics_async(self) -> MemoryMetrics:
        """
        Async version of get_current_metrics().

        The sync get_current_metrics() is preserved for backward compatibility
        (called synchronously from backend/main.py and other non-async callers).
        """
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()
        process = psutil.Process()
        process_mem = process.memory_info()

        # Get system memory pressure (macOS specific - PRIMARY signal)
        pressure = await self._get_memory_pressure_async()

        # Calculate macOS-aware memory pressure percentage
        # macOS uses: wired + active + compressed as "truly used"
        # inactive and purgeable can be freed instantly
        macos_pressure_percent = self._calculate_macos_memory_pressure(mem)

        # v266.0: Factor in memory reservations from other components
        reserved_gb = self.get_total_reserved_gb()
        if reserved_gb > 0:
            reserved_bytes = reserved_gb * 1024 * 1024 * 1024
            # Recalculate pressure including reservations as "used"
            effective_used = self._true_used_bytes(mem) + reserved_bytes
            macos_pressure_percent = min(100.0, (effective_used / mem.total) * 100)
            logger.debug(
                f"[MemReserve] Adjusted pressure: {macos_pressure_percent:.1f}% "
                f"(+{reserved_gb:.2f}GB reserved)"
            )

        # Calculate tier based on macOS kernel pressure, not psutil percent.
        # The policy may probe the siblings (first reading, then on a TTL).
        policy = await asyncio.to_thread(host_pressure_policy, mem.total / (1024 ** 3))
        tier = self._calculate_tier_macos(pressure, macos_pressure_percent, policy)

        metrics = MemoryMetrics(
            timestamp=time.time(),
            process_memory_gb=process_mem.rss / (1024 ** 3),
            system_memory_gb=mem.total / (1024 ** 3),
            system_memory_percent=macos_pressure_percent,  # Use macOS-aware calculation
            system_memory_available_gb=mem.available / (1024 ** 3),
            tier=tier,
            pressure=pressure,
            swap_used_gb=swap.used / (1024 ** 3),
            page_faults=getattr(process_mem, 'pfaults', 0),
            metadata=self._metrics_metadata(mem, macos_pressure_percent, reserved_gb)
        )

        self.current_metrics = metrics
        return metrics

    @staticmethod
    def _effective_available_gb(
        metrics: MemoryMetrics,
        *,
        include_reservations: bool = True,
    ) -> Tuple[float, float]:
        """
        Compute effective available memory for admission decisions.

        Returns:
            (effective_available_gb, reserved_gb_applied)
        """
        available_gb = max(0.0, float(metrics.system_memory_available_gb))
        reserved_gb = 0.0
        if include_reservations:
            try:
                reserved_gb = max(
                    0.0,
                    float((metrics.metadata or {}).get("reserved_gb", 0.0)),
                )
            except Exception:
                reserved_gb = 0.0
            available_gb = max(0.0, available_gb - reserved_gb)
        return available_gb, reserved_gb

    def build_admission_snapshot(
        self,
        metrics: MemoryMetrics,
        *,
        include_reservations: bool = True,
        source: str = "memory_quantizer",
    ) -> Dict[str, Any]:
        """
        Build a canonical memory snapshot for startup/runtime admission checks.
        """
        effective_available_gb, reserved_gb = self._effective_available_gb(
            metrics,
            include_reservations=include_reservations,
        )
        return {
            "available_gb": effective_available_gb,
            "raw_available_gb": float(metrics.system_memory_available_gb),
            "reserved_gb": reserved_gb,
            "tier": metrics.tier.value,
            "pressure": metrics.pressure.value,
            "source": source,
            "timestamp": float(metrics.timestamp),
        }

    def get_admission_snapshot(
        self,
        *,
        refresh: bool = False,
        include_reservations: bool = True,
        allow_probe_if_missing: bool = True,
    ) -> Dict[str, Any]:
        """
        Return canonical memory snapshot for startup/runtime gates (sync).
        """
        metrics = self.current_metrics
        if refresh or (metrics is None and allow_probe_if_missing):
            metrics = self.get_current_metrics()
        if metrics is None:
            return {
                "available_gb": None,
                "raw_available_gb": None,
                "reserved_gb": 0.0,
                "tier": "",
                "pressure": "",
                "source": "memory_quantizer_sync",
                "timestamp": time.time(),
            }
        return self.build_admission_snapshot(
            metrics,
            include_reservations=include_reservations,
            source="memory_quantizer_sync",
        )

    async def get_admission_snapshot_async(
        self,
        *,
        refresh: bool = True,
        include_reservations: bool = True,
    ) -> Dict[str, Any]:
        """
        Return canonical memory snapshot for startup/runtime gates (async).
        """
        metrics = self.current_metrics
        if refresh or metrics is None:
            metrics = await self.get_current_metrics_async()
        return self.build_admission_snapshot(
            metrics,
            include_reservations=include_reservations,
            source="memory_quantizer_async",
        )

    def _calculate_macos_memory_pressure(self, mem) -> float:
        """The share of memory that cannot be had on demand, as a percentage
        (``_true_used_bytes``). A full file cache is not pressure: the OS
        gives it back instantly, and its ``available`` already counts it."""
        return min(100.0, (self._true_used_bytes(mem) / mem.total) * 100)

    @staticmethod
    def _true_used_bytes(mem) -> float:
        """Memory that cannot be had on demand: ``total - available``, the
        same on every platform, and the same quantity every other part of the
        memory decision reads (the memory guard, the startup mode, the OOM
        bridge) -- each kernel's ``available`` already excludes the cache it
        gives back instantly.

        macOS was read as wired + active + compressed. psutil has no
        ``compressed`` there, so the compressor -- where macOS keeps the
        memory of everything not running this instant -- counted as nothing:
        a Mac with 5.7 GB in the compressor and swap nearly full read "35% in
        use, abundant" while the guard beside it read 85% (2026-11-16), and
        what waited for "abundant" was told it had it.
        """
        return max(0, mem.total - mem.available)

    def _calculate_tier_macos(
        self,
        kernel_pressure: MemoryPressure,
        pressure_percent: float,
        policy: Optional["PressurePolicy"] = None,
    ) -> MemoryTier:
        """The memory tier, from the host's one pressure policy plus the
        signals only this reading has (the kernel's pressure, measured paging).

        The percentage boundaries and their deadbands are the policy's
        (``host_pressure_policy``: the same thresholds the cleanup controller
        and the budget broker act on, rebased for J-Prime's planned model).
        The previous tier is passed so a reading resting on a boundary holds
        its tier instead of flapping across it at every tick.

        On top of that:
        - the kernel saying CRITICAL is an EMERGENCY;
        - a kernel that says memory is NORMAL (macOS, where a full file cache
          is healthy) does not let the percentage alone reach CONSTRAINED;
        - memory being paged back in, sustained (this quantizer's own thrash
          state, from the measured page-in rate), is at least CONSTRAINED, and
          CRITICAL at its emergency level.

        How full swap is never counts: macOS keeps the swap files it grew and
        their stale pages, so a host that paged an hour ago reads 90% swap
        with nothing paging now. That reading made a host at 36% in use, the
        kernel at "normal", "critical" at every boot (2026-11-16 08:11:08) --
        and the quantizer then shed components it did not need to.
        """
        if policy is None:
            policy = host_pressure_policy(psutil.virtual_memory().total / (1024 ** 3))

        tier = self._base_tier(kernel_pressure, pressure_percent, policy)
        if kernel_pressure == MemoryPressure.CRITICAL:
            return MemoryTier.EMERGENCY
        paging = getattr(self, "_thrash_state", "healthy")
        floor = {"thrashing": MemoryTier.CONSTRAINED, "emergency": MemoryTier.CRITICAL}.get(paging)
        if floor is not None and tier.severity < floor.severity:
            tier = floor
        return tier

    def _base_tier(
        self,
        kernel_pressure: MemoryPressure,
        pressure_percent: float,
        policy: "PressurePolicy",
    ) -> MemoryTier:
        """The machine's memory verdict (``sovereign_state``) when a fresh one
        exists: its tier on this quantizer's scale (policy
        ``memory_sovereign.judges.memory_quantizer``), calm reading OPTIMAL --
        or ABUNDANT where the percentage says so, a distinction the verdict
        does not draw. While none does, the host policy's percentage, which a
        kernel at NORMAL keeps below CONSTRAINED. ``tier_source`` says which."""
        previous = PressureTier[self.current_tier.name] if self._tier_measured else None
        by_percent = MemoryTier[policy.classify(pressure_percent, previous).name]
        verdict, why = _fresh_verdict_tier()
        self.tier_source = why
        if verdict is not None:
            calm_or_abundant = MemoryTier.ABUNDANT if by_percent is MemoryTier.ABUNDANT else MemoryTier.OPTIMAL
            return calm_or_abundant if verdict is MemoryTier.OPTIMAL else verdict
        self.tier_source = f"host percentage ({why})"
        if kernel_pressure == MemoryPressure.NORMAL and by_percent == MemoryTier.CONSTRAINED:
            return MemoryTier.ELEVATED
        return by_percent

    def _calculate_tier(self, usage_percent: float) -> MemoryTier:
        """
        Legacy tier calculation (kept for backward compatibility)
        NOTE: This uses simple percentage which doesn't work well for macOS
        Use _calculate_tier_macos() instead
        """
        thresholds = self.tier_thresholds

        if usage_percent >= thresholds['critical']:
            return MemoryTier.EMERGENCY if usage_percent >= 95 else MemoryTier.CRITICAL
        elif usage_percent >= thresholds['constrained']:
            return MemoryTier.CONSTRAINED
        elif usage_percent >= thresholds['elevated']:
            return MemoryTier.ELEVATED
        elif usage_percent >= thresholds['optimal']:
            return MemoryTier.OPTIMAL
        else:
            return MemoryTier.ABUNDANT

    def _get_memory_pressure(self) -> MemoryPressure:
        """System memory pressure from the macOS kernel, or the cached-metrics
        fallback where the kernel reading doesn't exist."""
        level = macos_pressure_level()
        if level == "critical":
            return MemoryPressure.CRITICAL
        if level == "warn":
            return MemoryPressure.WARN
        if level == "normal":
            return MemoryPressure.NORMAL
        return self._fallback_pressure_from_cached_metrics()

    async def _get_memory_pressure_async(self) -> MemoryPressure:
        """Same reading for async callers. It's a sysctl, so it can't block."""
        return self._get_memory_pressure()

    async def _get_pagein_rate_async(self) -> float:
        """Pageins/sec since the last call, or 0.0 on the first call or when
        page counts are unavailable."""
        counts = macos_page_counts()
        if counts is None:
            return 0.0
        current_pageins = counts[0]
        now = time.time()
        previous, previous_time = self._last_pageins, self._last_pagein_time
        self._last_pageins = current_pageins
        self._last_pagein_time = now
        elapsed = now - previous_time
        if previous is None or previous_time <= 0 or elapsed <= 0:
            return 0.0
        return max(0.0, (current_pageins - previous) / elapsed)

    def _fallback_pressure_from_cached_metrics(self) -> MemoryPressure:
        """
        Fallback pressure determination when the kernel reading is unavailable.

        Uses conservative thresholds based on TRUE macOS pressure percentage
        (wired + active + compressed), NOT psutil's percentage which includes
        inactive pages.
        """
        if self.current_metrics:
            pressure = self.current_metrics.metadata.get('macos_pressure_percent', 0)
            if pressure > 90:
                return MemoryPressure.CRITICAL
            elif pressure > 85:
                return MemoryPressure.WARN

        return MemoryPressure.NORMAL

    # ========================================================================
    # Optimization Engine
    # ========================================================================

    async def optimize_memory(
        self,
        target_tier: Optional[MemoryTier] = None,
        strategies: Optional[List[OptimizationStrategy]] = None
    ) -> OptimizationResult:
        """
        Optimize memory intelligently

        Args:
            target_tier: Target memory tier (optional)
            strategies: Specific strategies to apply (optional, will be suggested if None)
        """
        start_time = time.time()
        before_metrics = self.get_current_metrics()

        # Determine strategies if not provided
        if not strategies:
            strategies = self.planner.suggest_optimal_strategies(before_metrics.tier)

        if not strategies:
            logger.info("No optimization needed - memory tier is healthy")
            return OptimizationResult(
                success=False,
                tier_before=before_metrics.tier,
                tier_after=before_metrics.tier,
                memory_freed_mb=0.0,
                strategies_applied=[],
                duration_ms=0.0,
                timestamp=time.time()
            )

        # Only strategies with measured yield (or no measurement yet) run.
        severity = before_metrics.tier.severity
        runnable = [s for s in strategies if self._yield_ledger.allows(s, severity)]
        if not runnable:
            logger.debug(
                "No optimization run: %s suspended for no measured yield",
                [s.value for s in strategies],
            )
            return OptimizationResult(
                success=False,
                tier_before=before_metrics.tier,
                tier_after=before_metrics.tier,
                memory_freed_mb=0.0,
                strategies_applied=[],
                duration_ms=(time.time() - start_time) * 1000,
                timestamp=time.time(),
                metadata={'suspended': [s.value for s in strategies]},
            )

        logger.info(f"🔧 Optimizing memory (tier: {before_metrics.tier.value}) with strategies: {[s.value for s in runnable]}")

        applied_strategies = []
        measured_freed_mb = 0.0
        jitter = self.planner.footprint_jitter_mb()

        # Apply strategies in order, measuring each one's own effect
        for strategy in runnable:
            before = self._footprint_mb()
            started = time.monotonic()
            try:
                await self._apply_strategy(strategy)
            except Exception as e:
                logger.error(f"Strategy {strategy.value} failed: {e}")
                continue
            cost_s = time.monotonic() - started
            # Let the effect land before measuring it (non-blocking)
            await asyncio.sleep(STRATEGY_SETTLE_S)
            after = self._footprint_mb()
            self._yield_ledger.record(
                strategy,
                freed_process_mb=before[0] - after[0],
                freed_system_mb=after[1] - before[1],
                cost_s=cost_s,
                jitter=jitter,
                severity=severity,
            )
            measured_freed_mb += self._yield_ledger.last_freed_mb(strategy)
            applied_strategies.append(strategy.value)

        # The total is the sum of what each strategy was measured to free --
        # not a process-RSS difference across the whole run, which counts the
        # rest of the process allocating meanwhile and misses out-of-process
        # frees (a model unload).
        after_metrics = self.get_current_metrics()
        memory_freed_mb = measured_freed_mb
        duration_ms = (time.time() - start_time) * 1000

        result = OptimizationResult(
            success=after_metrics.tier.value < before_metrics.tier.value or memory_freed_mb > 0,
            tier_before=before_metrics.tier,
            tier_after=after_metrics.tier,
            memory_freed_mb=max(0, memory_freed_mb),
            strategies_applied=applied_strategies,
            duration_ms=duration_ms,
            timestamp=time.time(),
            metadata={
                'usage_before': before_metrics.system_memory_percent,
                'usage_after': after_metrics.system_memory_percent
            }
        )

        # Update tracking
        self.total_optimizations += 1
        self.total_memory_freed_gb += memory_freed_mb / 1024
        self.optimization_history.append(result)

        logger.info(f"✅ Optimization complete: freed {memory_freed_mb:.1f}MB in {duration_ms:.0f}ms")

        return result

    @staticmethod
    def _footprint_mb() -> Tuple[float, float]:
        """(process RSS, system available) in MB: what a strategy can move."""
        return (psutil.Process().memory_info().rss / (1024 ** 2),
                psutil.virtual_memory().available / (1024 ** 2))

    async def _apply_strategy(self, strategy: OptimizationStrategy):
        """Apply specific optimization strategy"""
        if strategy == OptimizationStrategy.CACHE_PRUNING:
            # Clear internal caches
            if self.uae_engine and hasattr(self.uae_engine, '_cache'):
                self.uae_engine._cache.clear()

        elif strategy == OptimizationStrategy.LAZY_LOADING:
            # Signal components to enable lazy loading
            logger.debug("Lazy loading enabled")

        elif strategy == OptimizationStrategy.AGGRESSIVE_GC:
            # Run full garbage collection
            gc.collect(2)

        elif strategy == OptimizationStrategy.COMPONENT_UNLOAD:
            # v266.0: Fire registered unload callbacks
            if self._unload_callbacks:
                # The system acting on its own memory tier, not a fault: the
                # outcome (what it freed, against the noise) is said next.
                logger.info(
                    f"[ComponentUnload] Firing {len(self._unload_callbacks)} unload callback(s) "
                    f"(tier={self.current_tier.value})"
                )
                for callback in self._unload_callbacks:
                    try:
                        _result = callback(self.current_tier)
                        if asyncio.iscoroutine(_result):
                            await _result
                    except Exception as e:
                        logger.error(f"[ComponentUnload] Callback error: {e}")
            else:
                logger.debug("Component unload requested but no callbacks registered")

        elif strategy == OptimizationStrategy.BUFFER_REDUCTION:
            # Reduce buffer sizes
            logger.debug("Buffer reduction applied")

        elif strategy == OptimizationStrategy.EMERGENCY_CLEANUP:
            # Emergency cleanup
            gc.collect(2)

        elif strategy == OptimizationStrategy.PREDICTIVE_PREEMPT:
            # Preemptive optimization
            gc.collect()

    # ========================================================================
    # Monitoring & Learning
    # ========================================================================

    async def start_monitoring(self):
        """Start continuous memory monitoring"""
        if self.monitoring:
            return

        self.monitoring = True
        self.monitor_task = asyncio.create_task(self._monitor_loop())
        logger.info(f"Memory monitoring started (interval: {self.monitor_interval}s)")

    async def stop_monitoring(self):
        """Stop monitoring"""
        self.monitoring = False
        if self.monitor_task:
            self.monitor_task.cancel()
            try:
                await self.monitor_task
            except asyncio.CancelledError:
                pass
        logger.info("Memory monitoring stopped")

    async def _monitor_loop(self):
        """Main monitoring loop"""
        while self.monitoring:
            try:
                # Get current metrics
                metrics = await self.get_current_metrics_async()
                self._attach_collaborators()
                self.metrics_history.append(metrics)
                self.planner.add_metrics(metrics)

                # Check for tier change
                if not self._tier_measured:
                    self._tier_measured = True
                    self.current_tier = metrics.tier
                    logger.info(
                        f"Memory tier: {metrics.tier.value} "
                        f"({metrics.system_memory_percent:.0f}% in use)"
                    )
                elif metrics.tier != self.current_tier:
                    await self._handle_tier_change(self.current_tier, metrics.tier)
                    self.current_tier = metrics.tier
                await self._tell_sample(metrics)

                # v266.0: Mmap thrash detection via kernel pageins
                self._pagein_rate = await self._get_pagein_rate_async()
                if self._pagein_rate_ema <= 0:
                    self._pagein_rate_ema = self._pagein_rate
                else:
                    alpha = max(0.0, min(1.0, THRASH_PAGEIN_EMA_ALPHA))
                    self._pagein_rate_ema = (
                        alpha * self._pagein_rate
                        + (1.0 - alpha) * self._pagein_rate_ema
                    )
                await self._check_thrash_state()

                # Learn patterns for tracked components
                for component in self.tracked_components:
                    await self.pattern_learner.learn_pattern(
                        component,
                        metrics.process_memory_gb * 1024,
                        {'tier': metrics.tier.value}
                    )

                # Predictive optimization
                _policy = await asyncio.to_thread(host_pressure_policy, metrics.system_memory_gb)
                predicted_tier, confidence = self.planner.predict_memory_pressure(
                    horizon_minutes=PREDICT_HORIZON_MIN, policy=_policy,
                )
                action = self._pressure_action(metrics.tier, predicted_tier, confidence)
                if action == "react":
                    await self.optimize_memory()
                elif action == "preempt":
                    logger.warning(f"⚠️  Memory pressure predicted: {predicted_tier.value} (confidence: {confidence:.2f})")
                    await self.optimize_memory(strategies=[OptimizationStrategy.PREDICTIVE_PREEMPT])

            except Exception as e:
                logger.error(f"Monitor loop error: {e}", exc_info=True)

            await asyncio.sleep(self.monitor_interval)

    @staticmethod
    def _pressure_action(current: MemoryTier, predicted: MemoryTier,
                         confidence: float) -> Optional[str]:
        """"react" when the pressure is here now; "preempt" only for a confident
        forecast WORSE than now -- a tier already reached is the reactive
        branch's job, and pre-empting it as well ran the cleanup twice."""
        pressing = (MemoryTier.CRITICAL, MemoryTier.EMERGENCY)
        if current in pressing:
            return "react"
        if (predicted in pressing and predicted.severity > current.severity
                and confidence >= PREDICT_CONFIDENCE):
            return "preempt"
        return None

    async def _handle_tier_change(self, old_tier: MemoryTier, new_tier: MemoryTier):
        """Handle memory tier changes"""
        # Worse is a warning; better is news, not a fault.
        logger.log(
            logging.WARNING if new_tier.severity > old_tier.severity else logging.INFO,
            f"🔄 Memory tier changed: {old_tier.value} → {new_tier.value}",
        )

        # Notify callbacks
        for callback in self.tier_change_callbacks:
            try:
                _result = callback(old_tier, new_tier)
                if asyncio.iscoroutine(_result):
                    await _result
            except Exception as e:
                logger.error(f"Tier change callback error: {e}")

        if (
            old_tier in (MemoryTier.CRITICAL, MemoryTier.EMERGENCY)
            and new_tier in (MemoryTier.ABUNDANT, MemoryTier.OPTIMAL, MemoryTier.ELEVATED)
        ):
            logger.info(
                "[MemoryRecovery] Tier recovery detected: %s -> %s",
                old_tier.value,
                new_tier.value,
            )
            for callback in self._recovery_callbacks:
                try:
                    _result = callback(old_tier, new_tier)
                    if asyncio.iscoroutine(_result):
                        await _result
                except Exception as e:
                    logger.error(f"Recovery callback error: {e}")

    async def _tell_sample(self, metrics: Any) -> None:
        """Hand each sample callback the measurement just taken. A callback
        that fails is logged and does not stop the monitor."""
        for callback in list(self._sample_callbacks):
            try:
                _result = callback(metrics)
                if asyncio.iscoroutine(_result):
                    await _result
            except Exception as e:  # noqa: BLE001
                logger.error(f"Sample callback error: {e}")

    def register_sample_callback(self, callback: Callable) -> None:
        """Register ``callback(metrics)``, told after every measurement the
        monitor takes (whatever the tier): for a reader that must notice
        memory changing WITHIN a tier without polling on its own."""
        if callback not in self._sample_callbacks:
            self._sample_callbacks.append(callback)

    def unregister_sample_callback(self, callback: Callable) -> None:
        if callback in self._sample_callbacks:
            self._sample_callbacks.remove(callback)

    def register_tier_change_callback(self, callback: Callable):
        """Register callback for tier changes"""
        if callback not in self.tier_change_callbacks:
            self.tier_change_callbacks.append(callback)

    def register_thrash_callback(self, callback: Callable) -> None:
        """Register callback for thrash state changes.

        Callback receives one argument: 'healthy', 'thrashing', or 'emergency'.
        Called when state transitions (not on every check).
        """
        if callback not in self._thrash_callbacks:
            self._thrash_callbacks.append(callback)

    def unregister_thrash_callback(self, callback: Callable) -> None:
        """Unregister thrash-state callback if present."""
        if callback in self._thrash_callbacks:
            self._thrash_callbacks.remove(callback)

    def register_unload_callback(self, callback: Callable) -> None:
        """Register callback for COMPONENT_UNLOAD strategy.

        Callback receives one argument: the current MemoryTier.
        Called when the system enters CRITICAL or EMERGENCY tier and
        the COMPONENT_UNLOAD optimization strategy fires. Use this to
        unload heavy components (e.g., the local LLM model) to free RAM.
        """
        if callback not in self._unload_callbacks:
            self._unload_callbacks.append(callback)

    def unregister_unload_callback(self, callback: Callable) -> None:
        """Unregister unload callback if present."""
        if callback in self._unload_callbacks:
            self._unload_callbacks.remove(callback)

    def register_recovery_callback(self, callback: Callable) -> None:
        """Register callback fired when memory recovers to stable tiers."""
        if callback not in self._recovery_callbacks:
            self._recovery_callbacks.append(callback)

    def unregister_recovery_callback(self, callback: Callable) -> None:
        """Unregister recovery callback if present."""
        if callback in self._recovery_callbacks:
            self._recovery_callbacks.remove(callback)

    def _paging_can_be_thrash(self) -> bool:
        """Can the page-ins being counted be memory paged back in -- or only
        files being read for the first time?

        The kernel's page-in counter counts EVERY page read from disk: the
        first read of a file as much as the re-read of a page evicted for want
        of memory. Only the second is thrashing, and a page can only have been
        evicted while the kernel was reclaiming memory -- which the kernel says
        itself, as its pressure level (WARN, CRITICAL). At NORMAL nothing is
        being reclaimed, so what is paging in is being read, not re-read: a
        boot loading gigabytes of model files paged in at ~2900 pages/s with
        64% of memory free and the kernel at NORMAL, and that reading made the
        gauge "critical" and shed the ghost display and its hands
        (2026-11-16 18:26:47). The level is the reading's own
        (``_get_memory_pressure``: the kernel's, or the quantizer's estimate
        from true usage where the kernel gives none); before there is any
        reading, it cannot be ruled out, so the page-ins count."""
        metrics = self.current_metrics
        pressure = getattr(metrics, "pressure", MemoryPressure.UNKNOWN) if metrics else MemoryPressure.UNKNOWN
        return pressure != MemoryPressure.NORMAL

    async def _check_thrash_state(self) -> None:
        """Check pagein rate and transition thrash state if needed."""
        raw_rate = self._pagein_rate
        smoothed_rate = max(0.0, self._pagein_rate_ema or raw_rate)
        rate = max(raw_rate, smoothed_rate)
        measured = (raw_rate, smoothed_rate)          # what the kernel counted, for the record
        if not self._paging_can_be_thrash():
            # Read, not re-read: judged as no paging at all, so a state that
            # was thrashing recovers through the same sustained-recovery wait.
            if rate > THRASH_PAGEIN_WARNING and self._thrash_state == "healthy":
                logger.debug("[ThrashDetect] %.0f page-ins/s with the kernel at normal "
                             "pressure: files being read, not memory paged back", rate)
            raw_rate = smoothed_rate = rate = 0.0
        now = time.time()
        old_state = self._thrash_state

        # v286.0: During cloud-first/cloud-only startup modes, the system
        # is actively shedding local compute to GCP. Transient pagein spikes
        # in the WARNING band are expected as remaining local components
        # initialize — suppress thrashing transitions but allow emergency.
        _in_cloud_offload_mode = os.environ.get(
            "JARVIS_STARTUP_MEMORY_MODE", "local_full",
        ).strip().lower() in ("cloud_first", "cloud_only")

        panic_threshold = THRASH_PAGEIN_EMERGENCY * max(1.0, THRASH_PAGEIN_PANIC_MULTIPLIER)
        panic_candidate = raw_rate >= panic_threshold
        panic_ema_floor = THRASH_PAGEIN_EMERGENCY * max(
            0.1,
            min(1.0, THRASH_PANIC_CORROBORATION_EMA_RATIO),
        )
        metrics = self.current_metrics
        pressure_critical = bool(
            metrics
            and getattr(metrics, "pressure", MemoryPressure.UNKNOWN) == MemoryPressure.CRITICAL
        )
        tier_critical = bool(
            metrics
            and getattr(metrics, "tier", MemoryTier.OPTIMAL) in {MemoryTier.CRITICAL, MemoryTier.EMERGENCY}
        )
        panic_confirmed = (
            panic_candidate
            and (
                not THRASH_PANIC_REQUIRE_CORROBORATION
                or smoothed_rate >= panic_ema_floor
                or pressure_critical
                or tier_critical
            )
        )

        # Panic path is only immediate when corroborated by a second signal.
        # This prevents single-sample pagein spikes from bypassing sustained
        # emergency gating while preserving deterministic hard-escalation under
        # genuine pressure.
        if panic_confirmed:
            new_state = "emergency"
            self._thrash_emergency_since = now
            self._thrash_warning_since = now
            self._thrash_recovery_since = 0.0
        elif rate >= THRASH_PAGEIN_EMERGENCY:
            if self._thrash_emergency_since == 0.0:
                self._thrash_emergency_since = now
            if self._thrash_warning_since == 0.0:
                self._thrash_warning_since = now
            self._thrash_recovery_since = 0.0
            if now - self._thrash_emergency_since >= THRASH_EMERGENCY_SUSTAINED_SECONDS:
                new_state = "emergency"
            elif old_state == "emergency":
                new_state = "emergency"
            elif now - self._thrash_warning_since >= THRASH_SUSTAINED_SECONDS:
                new_state = "thrashing"
            else:
                return
        elif rate >= THRASH_PAGEIN_WARNING:
            self._thrash_emergency_since = 0.0
            if self._thrash_warning_since == 0:
                self._thrash_warning_since = now
            self._thrash_recovery_since = 0.0
            if now - self._thrash_warning_since >= THRASH_SUSTAINED_SECONDS:
                # v286.0: In cloud offload mode, WARNING-band pageins are expected
                # as GCP takes over inference. Suppress thrashing (not emergency)
                # to avoid cascading load-shedding reactions on the local node.
                if _in_cloud_offload_mode and old_state == "healthy":
                    return
                new_state = "thrashing"
            elif old_state in {"thrashing", "emergency"}:
                # Hold prior degraded state until recovery is sustained.
                return
            else:
                return  # Still accumulating sustained readings
        elif rate > THRASH_PAGEIN_HEALTHY:
            # Deadband: below warning but still above healthy floor.
            # Do not claim full recovery while pageins remain elevated.
            self._thrash_warning_since = 0.0
            self._thrash_emergency_since = 0.0
            self._thrash_recovery_since = 0.0
            # Hysteresis: hold emergency until rate drops below exit threshold
            # (70% of entry) to prevent flapping between states.
            if old_state == "emergency" and rate >= THRASH_PAGEIN_EMERGENCY_EXIT:
                return  # Hold emergency state
            elif old_state == "emergency":
                new_state = "thrashing"
            elif old_state == "thrashing":
                return
            else:
                new_state = "healthy"
        else:
            self._thrash_warning_since = 0.0
            self._thrash_emergency_since = 0.0
            if old_state in {"thrashing", "emergency"}:
                if self._thrash_recovery_since == 0.0:
                    self._thrash_recovery_since = now
                    return
                if now - self._thrash_recovery_since < THRASH_RECOVERY_SUSTAINED_SECONDS:
                    return
            self._thrash_recovery_since = 0.0
            new_state = "healthy"

        if new_state != old_state:
            self._thrash_state = new_state
            log_fn = logger.warning if new_state in {"thrashing", "emergency"} else logger.info
            log_fn(
                f"[ThrashDetect] State change: {old_state} -> {new_state} "
                f"(pageins/sec: raw={measured[0]:.0f}, ema={measured[1]:.0f}; kernel pressure "
                f"{getattr(self.current_metrics, 'pressure', MemoryPressure.UNKNOWN).value})"
            )
            for callback in self._thrash_callbacks:
                try:
                    _result = callback(new_state)
                    if asyncio.iscoroutine(_result):
                        await _result
                except Exception as e:
                    logger.debug(f"Thrash callback error: {e}")

    def track_component(self, component_name: str):
        """Track memory usage for a component"""
        self.tracked_components.add(component_name)

    # ========================================================================
    # v266.0: Memory Reservation System
    # ========================================================================

    def reserve_memory(self, gb: float, component: str) -> str:
        """
        Reserve memory in accounting. Returns reservation ID.

        .. deprecated::
            Memory is now managed by :class:`MemoryBudgetBroker`.

        Components call this BEFORE allocating large blocks (e.g., model loading).
        The reservation is factored into pressure calculations so other components
        see accurate available headroom. Call release_reservation() after the
        actual allocation completes (success or failure).

        Args:
            gb: Amount of memory to reserve in gigabytes.
            component: Name of the reserving component (for logging/debugging).

        Returns:
            Reservation ID string to pass to release_reservation().
        """
        import warnings
        warnings.warn(
            "MemoryQuantizer.reserve_memory() is deprecated. "
            "Memory is now managed by MemoryBudgetBroker.",
            DeprecationWarning,
            stacklevel=2,
        )
        import uuid
        reservation_id = f"res_{component}_{uuid.uuid4().hex[:8]}"
        self._memory_reservations[reservation_id] = (gb, component)
        logger.info(
            f"[MemReserve] Reserved {gb:.2f}GB for {component} (id={reservation_id})"
        )
        return reservation_id

    def release_reservation(self, reservation_id: str) -> None:
        """
        Release a memory reservation.

        .. deprecated::
            Memory is now managed by :class:`MemoryBudgetBroker`.

        Call this after the reserved memory has been physically allocated
        (the OS now tracks it in wired/active) or if the allocation failed.

        Args:
            reservation_id: The ID returned by reserve_memory().
        """
        import warnings
        warnings.warn(
            "MemoryQuantizer.release_reservation() is deprecated. "
            "Memory is now managed by MemoryBudgetBroker.",
            DeprecationWarning,
            stacklevel=2,
        )
        if reservation_id in self._memory_reservations:
            gb, component = self._memory_reservations.pop(reservation_id)
            logger.info(
                f"[MemReserve] Released {gb:.2f}GB from {component} (id={reservation_id})"
            )

    def get_total_reserved_gb(self) -> float:
        """Get total reserved memory in GB across all active reservations."""
        return sum(gb for gb, _ in self._memory_reservations.values())

    def get_reservations(self) -> Dict[str, Tuple[float, str]]:
        """
        Get all active reservations.

        Returns:
            Dict mapping reservation_id -> (gb, component).
        """
        return dict(self._memory_reservations)

    # ========================================================================
    # v267.0: Epoch & Broker Setters + Canonical Snapshot
    # ========================================================================

    def set_supervisor_epoch(self, epoch: int) -> None:
        """Set the supervisor epoch for snapshot fencing."""
        self._supervisor_epoch = epoch

    def set_broker_ref(self, broker) -> None:
        """Set the MemoryBudgetBroker back-reference (called after broker init)."""
        self._broker_ref = broker

    async def snapshot(self, max_age_ms: int = 0) -> "MemorySnapshot":
        """Create a canonical ``MemorySnapshot`` from live system signals.

        This is the **single call-site** for ``psutil.virtual_memory()`` and
        ``psutil.swap_memory()`` in the entire Memory Control Plane.  All
        other code receives the resulting frozen dataclass.

        Args:
            max_age_ms: Staleness budget passed through to the snapshot.
                        0 means "just sampled, no caching".

        Returns:
            A fully-populated, frozen ``MemorySnapshot``.
        """
        from backend.core.memory_types import (
            MemorySnapshot as MTSnapshot,
            PressureTier,
            KernelPressure,
            ThrashState,
            SignalQuality,
            PressureTrend,
        )
        import uuid

        # ---- raw system signals (psutil) --------------------------------
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()

        physical_total = mem.total
        physical_wired = getattr(mem, 'wired', 0)
        physical_active = getattr(mem, 'active', 0)
        physical_inactive = getattr(mem, 'inactive', 0)
        physical_compressed = (
            getattr(mem, 'compressed', 0) if hasattr(mem, 'compressed') else 0
        )
        physical_free = mem.free

        # ---- kernel pressure (async, may fail) --------------------------
        signal_quality = SignalQuality.GOOD
        try:
            kernel_mp = await self._get_memory_pressure_async()
            # Map MemoryPressure enum to KernelPressure enum
            _kp_map = {
                MemoryPressure.NORMAL: KernelPressure.NORMAL,
                MemoryPressure.WARN: KernelPressure.WARN,
                MemoryPressure.CRITICAL: KernelPressure.CRITICAL,
            }
            kernel_pressure = _kp_map.get(kernel_mp, KernelPressure.NORMAL)
        except Exception:
            kernel_pressure = KernelPressure.NORMAL
            signal_quality = SignalQuality.DEGRADED

        # ---- pageins (async, may fail) ----------------------------------
        try:
            pageins_per_sec = await self._get_pagein_rate_async()
        except Exception:
            pageins_per_sec = 0.0
            if signal_quality == SignalQuality.GOOD:
                signal_quality = SignalQuality.DEGRADED

        # ---- map current_tier (MemoryTier) -> PressureTier --------------
        _tier_map = {
            MemoryTier.ABUNDANT: PressureTier.ABUNDANT,
            MemoryTier.OPTIMAL: PressureTier.OPTIMAL,
            MemoryTier.ELEVATED: PressureTier.ELEVATED,
            MemoryTier.CONSTRAINED: PressureTier.CONSTRAINED,
            MemoryTier.CRITICAL: PressureTier.CRITICAL,
            MemoryTier.EMERGENCY: PressureTier.EMERGENCY,
        }
        pressure_tier = _tier_map.get(self.current_tier, PressureTier.OPTIMAL)

        # ---- map _thrash_state string -> ThrashState enum ---------------
        _thrash_map = {
            "healthy": ThrashState.HEALTHY,
            "thrashing": ThrashState.THRASHING,
            "emergency": ThrashState.EMERGENCY,
        }
        thrash_state = _thrash_map.get(
            self._thrash_state, ThrashState.HEALTHY
        )

        # ---- safety floor (tier-adaptive) -------------------------------
        _floor_multipliers = {
            PressureTier.ABUNDANT: 1.0,
            PressureTier.OPTIMAL: 1.0,
            PressureTier.ELEVATED: 1.25,
            PressureTier.CONSTRAINED: 1.5,
            PressureTier.CRITICAL: 2.0,
            PressureTier.EMERGENCY: 2.5,
        }
        tier_multiplier = _floor_multipliers.get(pressure_tier, 1.0)
        safety_floor_bytes = int(physical_total * 0.10 * tier_multiplier)

        # ---- compressed trend (from pagein EMA as proxy) ----------------
        compressed_trend_bytes = physical_compressed

        # ---- usable_bytes = what the system can hand out without paging --
        # The kernel's reclaimable memory: free pages and the inactive pages
        # it drops at once (psutil's ``available`` on macOS). "Total - wired
        # - compressed" counted every app's ACTIVE memory as usable: on a
        # busy 16 GB Mac it reported ~8 GB of headroom that paging would pay
        # for (live 2026-11-27).
        usable_bytes = max(0, int(getattr(mem, "available", physical_free + physical_inactive)))

        # ---- what the broker has granted --------------------------------
        # committed: every live grant (the broker's cap counts them all);
        # pending: grants whose load is still under way -- the only ones not
        # already inside "used" (a loaded model's pages are), so the only ones
        # the reclaimable figure must still give up.
        # Each read on its own: a broker that cannot say one still says the other.
        committed_bytes = 0
        pending_bytes = 0
        if self._broker_ref is not None:
            try:
                committed_bytes = max(0, int(self._broker_ref.get_committed_bytes()))
            except Exception:
                pass
            try:
                pending_bytes = max(0, int(self._broker_ref.get_pending_bytes()))
            except Exception:
                pass

        available_budget_bytes = max(0, usable_bytes - pending_bytes)

        # ---- swap signals -----------------------------------------------
        swap_growth_rate_bps = 0.0  # Will be populated by broker sampler
        swap_slope_bps = 0.0

        # ---- RSS slopes (not tracked here yet; broker fills later) ------
        host_rss_slope_bps = 0.0
        jarvis_tree_rss_slope_bps = 0.0

        # ---- pressure trend (simple heuristic from pagein EMA) ----------
        if self._pagein_rate_ema > THRASH_PAGEIN_WARNING:
            pressure_trend = PressureTrend.RISING
        elif self._pagein_rate_ema < THRASH_PAGEIN_HEALTHY:
            pressure_trend = PressureTrend.FALLING
        else:
            pressure_trend = PressureTrend.STABLE

        # ---- build the frozen snapshot ----------------------------------
        return MTSnapshot(
            physical_total=physical_total,
            physical_wired=physical_wired,
            physical_active=physical_active,
            physical_inactive=physical_inactive,
            physical_compressed=physical_compressed,
            physical_free=physical_free,
            swap_total=swap.total,
            swap_used=swap.used,
            swap_growth_rate_bps=swap_growth_rate_bps,
            usable_bytes=usable_bytes,
            committed_bytes=committed_bytes,
            available_budget_bytes=available_budget_bytes,
            kernel_pressure=kernel_pressure,
            pressure_tier=pressure_tier,
            thrash_state=thrash_state,
            pageins_per_sec=pageins_per_sec,
            host_rss_slope_bps=host_rss_slope_bps,
            jarvis_tree_rss_slope_bps=jarvis_tree_rss_slope_bps,
            swap_slope_bps=swap_slope_bps,
            pressure_trend=pressure_trend,
            safety_floor_bytes=safety_floor_bytes,
            compressed_trend_bytes=compressed_trend_bytes,
            signal_quality=signal_quality,
            timestamp=time.time(),
            max_age_ms=max_age_ms,
            epoch=self._supervisor_epoch,
            snapshot_id=f"snap_{uuid.uuid4().hex[:12]}",
        )

    # ========================================================================
    # UAE/SAI Integration
    # ========================================================================

    async def integrate_with_uae(self):
        """Integrate memory management with UAE predictions"""
        if not self.uae_engine:
            return

        # Use UAE to predict future memory needs
        try:
            # Get UAE predictions
            predictions = await self.uae_engine.get_predictions()

            # Estimate memory requirements
            for prediction in predictions:
                estimated_memory = self._estimate_action_memory(prediction)
                if estimated_memory > 0:
                    logger.debug(f"UAE prediction requires ~{estimated_memory}MB memory")
        except Exception as e:
            logger.debug(f"UAE integration: {e}")

    def _estimate_action_memory(self, action: Dict) -> float:
        """Estimate memory requirement for an action"""
        # Use learned patterns to estimate
        action_type = action.get('action_type', 'unknown')
        pattern = self.pattern_learner.get_pattern(action_type)

        if pattern:
            return pattern.average_memory_mb

        # Default estimates (will be learned over time)
        return 50.0  # MB

    # ========================================================================
    # Metrics & Status
    # ========================================================================

    def get_status(self) -> Dict[str, Any]:
        """Get comprehensive status"""
        metrics = self.current_metrics or self.get_current_metrics()

        # Calculate statistics
        if self.metrics_history:
            avg_usage = sum(m.system_memory_percent for m in self.metrics_history) / len(self.metrics_history)
            max_usage = max(m.system_memory_percent for m in self.metrics_history)
        else:
            avg_usage = metrics.system_memory_percent
            max_usage = metrics.system_memory_percent

        # Predict future
        predicted_tier, confidence = self.planner.predict_memory_pressure(horizon_minutes=10)

        return {
            'current': metrics.to_dict(),
            'statistics': {
                'average_usage_percent': avg_usage,
                'max_usage_percent': max_usage,
                'total_optimizations': self.total_optimizations,
                'total_freed_gb': self.total_memory_freed_gb,
                'success_rate': self.optimization_success_rate,
                'history_size': len(self.metrics_history),
                'strategy_yield': self._yield_ledger.snapshot(),
            },
            'prediction': {
                'predicted_tier': predicted_tier.value,
                'confidence': confidence,
                'horizon_minutes': 10
            },
            'integration': {
                'uae_connected': self.uae_engine is not None,
                'sai_connected': self.sai_engine is not None,
            },
            'monitoring': {
                'active': self.monitoring,
                'interval_seconds': self.monitor_interval,
                'tracked_components': len(self.tracked_components)
            }
        }

    def get_learned_patterns(self) -> List[Dict[str, Any]]:
        """Get all learned memory patterns"""
        return [asdict(p) for p in self.pattern_learner.patterns.values()]


# ============================================================================
# Singleton & Factory
# ============================================================================

_memory_quantizer_instance: Optional[MemoryQuantizer] = None


def get_memory_quantizer_instance() -> Optional[MemoryQuantizer]:
    """Return current singleton without creating a new quantizer instance."""
    return _memory_quantizer_instance


async def get_memory_quantizer(
    config: Optional[Dict[str, Any]] = None,
    uae_engine=None,
    sai_engine=None,
    force_new: bool = False
) -> MemoryQuantizer:
    """
    Get or create Memory Quantizer instance

    Args:
        config: Configuration dictionary
        uae_engine: UAE instance
        sai_engine: SAI instance
        force_new: Force creation of new instance
    """
    global _memory_quantizer_instance

    if _memory_quantizer_instance is None or force_new:
        _memory_quantizer_instance = MemoryQuantizer(
            config=config,
            uae_engine=uae_engine,
            sai_engine=sai_engine,
        )
        await _memory_quantizer_instance.initialize()

    return _memory_quantizer_instance


# ============================================================================
# CLI Testing
# ============================================================================

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

    async def test():
        print("🧠 Advanced Memory Quantizer Test")
        print("=" * 70)

        # Create instance
        quantizer = await get_memory_quantizer()

        # Show current status
        status = quantizer.get_status()
        print(f"\n📊 Current Status:")
        print(f"  Tier: {status['current']['tier']}")
        print(f"  Process Memory: {status['current']['process_memory_gb']:.2f}GB")
        print(f"  System Usage: {status['current']['system_memory_percent']:.1f}%")
        print(f"  Pressure: {status['current']['pressure']}")

        # Test prediction
        predicted_tier, confidence = quantizer.planner.predict_memory_pressure(10)
        print(f"\n🔮 Prediction (10 min):")
        print(f"  Predicted Tier: {predicted_tier.value}")
        print(f"  Confidence: {confidence:.2f}")

        # Test optimization
        print(f"\n🔧 Testing optimization...")
        result = await quantizer.optimize_memory()
        print(f"  Success: {result.success}")
        print(f"  Freed: {result.memory_freed_mb:.1f}MB")
        print(f"  Strategies: {result.strategies_applied}")

        # Monitor for a bit
        print(f"\n⏱️  Monitoring for 30 seconds...")
        await asyncio.sleep(30)

        # Show final status
        status = quantizer.get_status()
        print(f"\n📈 Statistics:")
        print(f"  Avg Usage: {status['statistics']['average_usage_percent']:.1f}%")
        print(f"  Max Usage: {status['statistics']['max_usage_percent']:.1f}%")
        print(f"  Optimizations: {status['statistics']['total_optimizations']}")
        print(f"  Total Freed: {status['statistics']['total_freed_gb']:.3f}GB")

        await quantizer.stop_monitoring()

    asyncio.run(test())
