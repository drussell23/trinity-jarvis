"""MemoryPressureGate — advisory memory-pressure signal for worktree fan-out.

Each L3 worktree is a full working-copy ``git worktree add`` — copy-on-
write but still RAM-resident for the process metadata + any caches
the unit allocates. Under memory pressure, parallel fan-out can OOM
the harness. This module provides an *advisory* signal that the
subagent scheduler (and other consumers) can consult before spawning
N units.

Authority posture
-----------------

* §1 Boundary Principle — **advisory only**. ``can_fanout()`` returns
  a decision; the worktree manager CHOOSES to honor it. The gate does
  not import or reach into any scheduler/subagent module — callers
  pull from the gate on their own cadence.
* §5 Tier 0 — stdlib only; no LLM; probe path uses psutil if present,
  else /proc/meminfo (Linux), else "OK always" with a warning. It never spawns
  a process, because the Oracle sweep probes between batches.
* §8 Observability — every probe is ``snapshot()``-able; level
  transitions are SSE-publishable via Slice 3 bridge.

Authority invariant (grep-pinned Slice 4): zero imports from
``orchestrator``, ``policy``, ``iron_gate``, ``risk_tier``,
``change_engine``, ``candidate_generator``, ``gate``.

Kill switch
-----------

``JARVIS_MEMORY_PRESSURE_GATE_ENABLED`` (default ``false`` Slice 1-3,
graduates Slice 4). When off, ``pressure()`` returns ``OK`` and
``can_fanout(N)`` returns ``FanoutDecision(allowed=True, n_allowed=N)``
so consumers fall through to the pre-gate status quo.

Thresholds
----------

  OK       : free_pct ≥ 30%
  WARN     : 20% ≤ free_pct < 30%
  HIGH     : 10% ≤ free_pct < 20%
  CRITICAL : free_pct < 10%

Per-level fanout caps:
  OK       : unlimited (n_allowed = n_requested)
  WARN     : 8
  HIGH     : 3
  CRITICAL : 1
"""
from __future__ import annotations

import enum
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


MEMORY_PRESSURE_SCHEMA_VERSION = "1.0"


# ---------------------------------------------------------------------------
# Env helpers
# ---------------------------------------------------------------------------


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return max(minimum, float(raw))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return max(minimum, int(raw))
    except (TypeError, ValueError):
        return default


def is_enabled() -> bool:
    """Master switch.

    Default: **``true``** (graduated 2026-04-21 via Slice 4 after
    Slices 1-2 shipped probe cascade + fanout decision math + Slice 3
    shipped REPL/GET/SSE surfaces). Explicit ``"false"`` reverts to
    Slice 1-3 deny-by-default posture:

      * pressure() returns OK unconditionally
      * can_fanout(N) returns FanoutDecision(allowed=True, n_allowed=N)
        so consumers fall through to the pre-gate path
      * GET /observability/memory-pressure returns 403
      * /governor memory REPL rejects
      * SSE publish_memory_pressure_event returns None

    Probe cascade (psutil → /proc/meminfo → fallback),
    threshold math, and authority invariants all stay in force
    regardless of flag state.
    """
    return _env_bool("JARVIS_MEMORY_PRESSURE_GATE_ENABLED", True)


def warn_threshold_pct() -> float:
    """free_pct below this → WARN. Default 30.0."""
    return _env_float("JARVIS_MEMORY_PRESSURE_WARN_PCT", 30.0, minimum=1.0)


def high_threshold_pct() -> float:
    """free_pct below this → HIGH. Default 20.0."""
    return _env_float("JARVIS_MEMORY_PRESSURE_HIGH_PCT", 20.0, minimum=1.0)


def critical_threshold_pct() -> float:
    """free_pct below this → CRITICAL. Default 10.0."""
    return _env_float("JARVIS_MEMORY_PRESSURE_CRITICAL_PCT", 10.0, minimum=0.1)


def warn_fanout_cap() -> int:
    """Max parallel units under WARN pressure. Default 8."""
    return _env_int("JARVIS_MEMORY_PRESSURE_WARN_FANOUT_CAP", 8, minimum=1)


def high_fanout_cap() -> int:
    return _env_int("JARVIS_MEMORY_PRESSURE_HIGH_FANOUT_CAP", 3, minimum=1)


def critical_fanout_cap() -> int:
    return _env_int("JARVIS_MEMORY_PRESSURE_CRITICAL_FANOUT_CAP", 1, minimum=1)


# -- P5 Arc C: advisory process-tree dimension --------------------------
# Amendment A: the gate SELF-probes (production correctness must not
# depend on the harness pushing RSS). Amendment B: "usage vs cap"
# semantics — cap = total_ram * PROCESS_FRACTION (no hardcoded MB);
# WARN/HIGH/CRITICAL are fractions OF THAT CAP. Master flag default-
# FALSE until graduation; flag-off → byte-identical legacy
# free-%-only path (AST-pinned).
def process_dim_enabled() -> bool:
    return _env_bool("JARVIS_MEMORY_PRESSURE_PROCESS_DIM_ENABLED", False)


def process_cap_fraction() -> float:
    """Process-tree cap = total_ram * this. Default 0.75."""
    return _env_float(
        "JARVIS_MEMORY_PRESSURE_PROCESS_FRACTION", 0.75, minimum=0.05,
    )


def process_warn_frac() -> float:
    """WARN when rss/cap >= this (fraction OF the cap). Default 0.85."""
    return _env_float(
        "JARVIS_MEMORY_PRESSURE_PROCESS_WARN_FRAC", 0.85, minimum=0.01,
    )


def process_high_frac() -> float:
    """HIGH when rss/cap >= this. Default 0.92."""
    return _env_float(
        "JARVIS_MEMORY_PRESSURE_PROCESS_HIGH_FRAC", 0.92, minimum=0.01,
    )


def process_critical_frac() -> float:
    """CRITICAL when rss/cap >= this. Default 0.98."""
    return _env_float(
        "JARVIS_MEMORY_PRESSURE_PROCESS_CRITICAL_FRAC", 0.98, minimum=0.01,
    )


# -- Slice 26: advisory in-flight reservation dimension -----------------
# The bt-2026-07-15-192117 death window: ProactiveResourceGuard granted
# the ~800MB "sentence_transformer" model-init budget seconds before the
# starvation kill, while every gate consumer (Oracle Memory Armor,
# subtree scoper, SensorGovernor) still saw the PRE-load free-% probe —
# they fanned out into memory that was already spoken for. This dim
# folds granted-but-not-yet-resident reservations into an ADJUSTED
# free-% (strictest-wins, like the process-tree dim). A grant older
# than the settle window is assumed resident (the raw probe carries it
# from then on — no permanent double-count). Fail-open on any error.
def reservation_dim_enabled() -> bool:
    return _env_bool("JARVIS_MEMORY_PRESSURE_RESERVATIONS_ENABLED", True)


def reservation_settle_s() -> float:
    """Age (s) after which a granted budget is assumed RESIDENT (visible to
    the raw probe) and stops being double-counted. Default 120."""
    return _env_float(
        "JARVIS_MEMORY_RESERVATION_SETTLE_S", 120.0, minimum=1.0,
    )


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------


class PressureLevel(str, enum.Enum):
    OK = "ok"
    WARN = "warn"
    HIGH = "high"
    CRITICAL = "critical"


_LEVEL_RANK = {
    PressureLevel.OK: 0,
    PressureLevel.WARN: 1,
    PressureLevel.HIGH: 2,
    PressureLevel.CRITICAL: 3,
}


def _strictest(a: PressureLevel, b: PressureLevel) -> PressureLevel:
    """Strictest-wins composition of two pressure dimensions
    (Amendment B): the more severe level prevails."""
    return a if _LEVEL_RANK[a] >= _LEVEL_RANK[b] else b


def resource_governor_master_enabled() -> bool:
    """Umbrella switch — when true, enables ALL Resource Governor pieces.
    Each piece's own sub-flag can independently enable it too (OR)."""
    return _env_bool("JARVIS_RESOURCE_GOVERNOR_ENABLED", False)


def cpu_dim_enabled() -> bool:
    return resource_governor_master_enabled() or _env_bool("JARVIS_RESOURCE_GOVERNOR_CPU_DIM_ENABLED", False)


def cpu_critical_pct() -> float:
    return _env_float("JARVIS_RESOURCE_GOVERNOR_CPU_CRITICAL_PCT", 95.0, minimum=1.0)


def cpu_high_pct() -> float:
    return _env_float("JARVIS_RESOURCE_GOVERNOR_CPU_HIGH_PCT", 80.0, minimum=1.0)


def ctx_spike_mult() -> float:
    """ctx_rate > baseline * this -> CRITICAL. Default 3.0."""
    return _env_float("JARVIS_RESOURCE_GOVERNOR_CTX_SPIKE_MULT", 3.0, minimum=1.1)


def ctx_baseline_halflife_s() -> float:
    return _env_float("JARVIS_RESOURCE_GOVERNOR_CTX_BASELINE_HALFLIFE_S", 30.0, minimum=1.0)


def disk_dim_enabled() -> bool:
    return resource_governor_master_enabled() or _env_bool(
        "JARVIS_RESOURCE_GOVERNOR_DISK_DIM_ENABLED", False)


def disk_watch_path() -> str:
    return os.environ.get("JARVIS_RESOURCE_GOVERNOR_DISK_PATH", ".").strip() or "."


def disk_warn_free_pct() -> float:
    return _env_float("JARVIS_RESOURCE_GOVERNOR_DISK_WARN_FREE_PCT", 20.0, minimum=0.5)


def disk_high_free_pct() -> float:
    return _env_float("JARVIS_RESOURCE_GOVERNOR_DISK_HIGH_FREE_PCT", 10.0, minimum=0.5)


def disk_critical_free_pct() -> float:
    return _env_float("JARVIS_RESOURCE_GOVERNOR_DISK_CRITICAL_FREE_PCT", 5.0, minimum=0.1)


def disk_critical_free_gb() -> Optional[float]:
    """Absolute free-GB floor (None=unset). Strictest wins vs the free-%."""
    raw = os.environ.get("JARVIS_RESOURCE_GOVERNOR_DISK_CRITICAL_FREE_GB", "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def disk_io_spike_mult() -> float:
    return _env_float("JARVIS_RESOURCE_GOVERNOR_DISK_IO_SPIKE_MULT", 3.0, minimum=1.1)


def disk_io_baseline_halflife_s() -> float:
    return _env_float("JARVIS_RESOURCE_GOVERNOR_DISK_IO_BASELINE_HALFLIFE_S", 30.0, minimum=1.0)


def host_commit_dim_enabled() -> bool:
    """The Windows-host commit dimension. Default ON: off WSL there is no
    sampler, the dimension answers OK, and the composition is a no-op."""
    return _env_bool("JARVIS_MEMORY_PRESSURE_HOST_COMMIT_DIM_ENABLED", True)


def start_host_commit_sampler() -> bool:
    """Start the host-commit sampler thread. Called ONCE, by the daemon at
    boot — never as a side effect of reading the gate, so a unit test or a CLI
    that touches ``pressure()`` does not begin spawning PowerShell.

    The sampler is handed THIS module's threshold functions, so its adaptive
    cadence and the gate's levels share one definition of "getting close".
    """
    try:
        if not host_commit_dim_enabled():
            return False
        from backend.core.ouroboros.governance import host_commit_probe  # noqa: PLC0415
        sampler = host_commit_probe.start_sampler(
            warn_pct=warn_threshold_pct, critical_pct=critical_threshold_pct,
        )
        if sampler is None:
            logger.info("[MemoryPressureGate] host-commit dimension: host not readable here — inert")
            return False
        logger.warning(
            "[MemoryPressureGate] host-commit dimension ARMED — the gate now "
            "sees Windows commit, not just guest RAM (levels: warn<%.0f%% "
            "high<%.0f%% critical<%.0f%% free)",
            warn_threshold_pct(), high_threshold_pct(), critical_threshold_pct(),
        )
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[MemoryPressureGate] host sampler start degraded", exc_info=True)
        return False


@dataclass(frozen=True)
class MemoryProbe:
    """Result of one probe attempt. ``source`` identifies which cascade
    stage produced the reading for diagnostics."""

    free_pct: float
    total_bytes: int
    available_bytes: int
    source: str
    ok: bool = True
    error: Optional[str] = None


@dataclass(frozen=True)
class CpuCtxSample:
    cpu_pct: float       # best-effort (0.0 on macOS idle)
    ctx_switches: int    # monotonic counter
    ts: float            # time.monotonic()
    ok: bool = True


def _sample_cpu_ctx() -> CpuCtxSample:
    import time as _t
    try:
        import psutil
        from backend.core import system_telemetry
        cpu = system_telemetry.cpu_percent()             # the one CPU reading, non-blocking
        ctx = int(psutil.cpu_stats().ctx_switches)       # reliable on macOS
        return CpuCtxSample(cpu_pct=float(cpu), ctx_switches=ctx, ts=_t.monotonic())
    except Exception:  # noqa: BLE001 — fail-open, this dim only advises
        return CpuCtxSample(cpu_pct=0.0, ctx_switches=0, ts=_t.monotonic(), ok=False)


@dataclass(frozen=True)
class DiskSample:
    free_pct: float          # % free on the watched path
    free_gb: float
    io_bytes: Optional[int]  # cumulative read+write; None when counters absent
    ts: float
    ok: bool = True


def _sample_disk() -> DiskSample:
    import time as _t
    try:
        import psutil
        path = disk_watch_path()
        du = psutil.disk_usage(path)
        free_pct = max(0.0, 100.0 - float(du.percent))   # psutil.percent is USED%
        free_gb = float(du.free) / (1024.0 ** 3)
        io_bytes: Optional[int] = None
        try:
            io = psutil.disk_io_counters()
            if io is not None:
                io_bytes = int(io.read_bytes) + int(io.write_bytes)
        except Exception:  # noqa: BLE001 — None-safe: counters unavailable on VM
            io_bytes = None
        return DiskSample(free_pct=free_pct, free_gb=free_gb,
                          io_bytes=io_bytes, ts=_t.monotonic())
    except Exception:  # noqa: BLE001 — fail-open
        return DiskSample(free_pct=0.0, free_gb=0.0, io_bytes=None,
                          ts=_t.monotonic(), ok=False)


@dataclass(frozen=True)
class FanoutDecision:
    allowed: bool
    n_requested: int
    n_allowed: int
    level: PressureLevel
    free_pct: float
    reason_code: str
    source: str
    schema_version: str = MEMORY_PRESSURE_SCHEMA_VERSION
    # P5 Arc C — additive process-tree dimension fields (None when
    # the process dim is disabled/unavailable; legacy consumers
    # ignore them). NOT a new schema/event — additive only.
    process_level: Optional[str] = None
    process_rss_mb: Optional[float] = None
    process_cap_mb: Optional[float] = None
    dominant_dimension: str = "free_pct"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "allowed": self.allowed,
            "n_requested": self.n_requested,
            "n_allowed": self.n_allowed,
            "level": self.level.value,
            "free_pct": self.free_pct,
            "reason_code": self.reason_code,
            "source": self.source,
            "process_level": self.process_level,
            "process_rss_mb": self.process_rss_mb,
            "process_cap_mb": self.process_cap_mb,
            "dominant_dimension": self.dominant_dimension,
        }


@dataclass(frozen=True)
class PressureDetail:
    """One reading of every pressure dimension.

    ``free_pct`` is 100.0 when the RAM probe failed or the gate is disabled, and
    ``disk_free_pct`` is None when the disk dimension is off or unavailable.
    """

    level: PressureLevel  # strictest of all dimensions
    free_level: PressureLevel
    proc_level: PressureLevel
    cpu_level: PressureLevel
    disk_level: PressureLevel
    free_pct: float
    disk_free_pct: Optional[float]
    resv_level: PressureLevel = PressureLevel.OK
    host_level: PressureLevel = PressureLevel.OK
    # What decided free_level: the machine's memory verdict, or this gate's own probe and why.
    memory_source: str = "own probe"


# ---------------------------------------------------------------------------
# Probe cascade
# ---------------------------------------------------------------------------


def swap_in_bytes() -> Optional[int]:
    """Cumulative bytes faulted in from swap since boot, or None.

    Lives HERE and not in a consumer because this module owns the
    system-memory probe substrate -- the same reason `free_pct` is not
    re-derived by every gate that wants it. `local_model_admission` had this
    inline with a direct ``import psutil``, which its own DRY pin
    (`test_dry_admission_derives_neither_reading_itself`) forbids precisely
    so that "how do we read system memory" has one answer.

    Returns None rather than 0 when unknowable: a rate computed from a
    fabricated zero reads as "no swapping" and would DISARM the caller's
    contention guard. NEVER raises.
    """
    try:
        import psutil
        return int(psutil.swap_memory().sin)
    except Exception:  # noqa: BLE001 — OSError under sandbox, or absent
        return None


def _probe_psutil() -> Optional[MemoryProbe]:
    try:
        import psutil  # noqa: F401
    except ImportError:
        return None
    try:
        import psutil
        m = psutil.virtual_memory()
        # psutil.available is 'real available'; percent is used not free
        total = int(m.total)
        avail = int(m.available)
        free_pct = (avail / total * 100.0) if total > 0 else 0.0
        return MemoryProbe(
            free_pct=free_pct, total_bytes=total, available_bytes=avail,
            source="psutil",
        )
    except Exception as exc:  # noqa: BLE001
        return MemoryProbe(
            free_pct=0.0, total_bytes=0, available_bytes=0,
            source="psutil", ok=False, error=str(exc),
        )


def _probe_proc_meminfo() -> Optional[MemoryProbe]:
    """Linux /proc/meminfo parser. Returns None on non-Linux or missing file."""
    path = "/proc/meminfo"
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        return MemoryProbe(
            free_pct=0.0, total_bytes=0, available_bytes=0,
            source="proc_meminfo", ok=False, error=str(exc),
        )
    # Parse MemTotal / MemAvailable (kB)
    total_kb = 0
    avail_kb = 0
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            m = re.search(r"(\d+)", line)
            if m:
                total_kb = int(m.group(1))
        elif line.startswith("MemAvailable:"):
            m = re.search(r"(\d+)", line)
            if m:
                avail_kb = int(m.group(1))
    if total_kb == 0:
        return MemoryProbe(
            free_pct=0.0, total_bytes=0, available_bytes=0,
            source="proc_meminfo", ok=False, error="zero total",
        )
    total = total_kb * 1024
    avail = avail_kb * 1024
    free_pct = (avail / total * 100.0) if total > 0 else 0.0
    return MemoryProbe(
        free_pct=free_pct, total_bytes=total, available_bytes=avail,
        source="proc_meminfo",
    )


_fallback_warned = False


def _probe_fallback() -> MemoryProbe:
    """Last-resort fallback — no memory info available. Report 100% free
    (OK) so the gate doesn't block on platforms where we can't probe, and
    say so once, because this reading disarms every memory guard."""
    global _fallback_warned
    if not _fallback_warned:
        _fallback_warned = True
        logger.warning(
            "[MemoryPressureGate] no memory reading available (psutil missing "
            "and no /proc/meminfo): pressure reads OK until that is fixed",
        )
    return MemoryProbe(
        free_pct=100.0, total_bytes=0, available_bytes=0,
        source="fallback", ok=True,
    )


_PROBE_CASCADE = (_probe_psutil, _probe_proc_meminfo)


# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------


#: The gate's level for each verdict tier: the tier each level starts at
#: (``memory_sovereign.judges.memory_pressure_gate``), strictest first.
_LEVEL_AT_TIER = ((PressureLevel.CRITICAL, "critical_at_tier"), (PressureLevel.HIGH, "high_at_tier"),
                  (PressureLevel.WARN, "warn_at_tier"))


def read_memory_verdict() -> Tuple[Optional[PressureLevel], str]:
    """(the level the machine's memory verdict sets, or None; what decided).
    None when there is no fresh verdict -- no observer on this machine, a
    stale lease, another boot's file -- and the reason says which."""
    try:
        from backend.core import sovereign_state
        tier, why = sovereign_state.fresh_tier()
        if tier is None:
            return None, why
        return sovereign_state.judged_as("memory_pressure_gate", tier, _LEVEL_AT_TIER, PressureLevel.OK), why
    except (ImportError, ValueError) as exc:
        return None, f"no memory verdict: {exc}"


def _free_thresholds() -> Dict[str, float]:
    return {"warn_pct": warn_threshold_pct(), "high_pct": high_threshold_pct(),
            "critical_pct": critical_threshold_pct()}


class MemoryPressureGate:
    """Advisory memory-pressure decision provider.

    The memory dimension is the machine's one memory verdict
    (``sovereign_state``) whenever a fresh one exists; this gate's own probe
    decides only while none does (no observer for this process's machine,
    or its lease ran out), and every reading says which decided.

    Consumers call ``pressure()`` for a level enum or ``can_fanout(n)``
    for a decision object. The gate caches nothing — each call triggers
    a fresh probe so environmental changes (e.g. psutil-observed swap
    pressure after GC) reflect immediately.
    """

    def __init__(
        self,
        *,
        probe_fn: Optional[Callable[[], MemoryProbe]] = None,
        verdict_fn: Optional[Callable[[], Tuple[Optional[PressureLevel], str]]] = None,
    ) -> None:
        # Tests inject a custom probe_fn / verdict_fn; production uses the cascade and the verdict file
        self._probe_fn = probe_fn or self._cascaded_probe
        self._verdict_fn = verdict_fn or read_memory_verdict
        self._lock = threading.Lock()
        self._cpu_ctx_sampler: Callable[[], "CpuCtxSample"] = _sample_cpu_ctx
        self._last_ctx: Optional[Tuple[int, float]] = None   # (ctx_switches, ts)
        self._ctx_baseline: Optional[float] = None           # EWMA rate /s
        self._disk_sampler: Callable[[], "DiskSample"] = _sample_disk
        self._last_disk_io: Optional[Tuple[int, float]] = None  # (io_bytes, ts)
        self._disk_io_baseline: Optional[float] = None          # EWMA bytes/s

    # -- probe --------------------------------------------------------------

    @staticmethod
    def _cascaded_probe() -> MemoryProbe:
        for fn in _PROBE_CASCADE:
            result = fn()
            if result is not None and result.ok:
                return result
        return _probe_fallback()

    def probe(self) -> MemoryProbe:
        """Invoke the cascade and return the raw probe."""
        return self._probe_fn()

    # -- level --------------------------------------------------------------

    def memory_level(self, probe: Optional[MemoryProbe]) -> Tuple[PressureLevel, str]:
        """(the memory dimension's level, what decided it): a fresh verdict,
        else this gate's own probe (OK when that failed too)."""
        level, why = self._verdict_fn()
        if level is not None:
            return level, why
        own = self.level_for_free_pct(probe.free_pct) if probe is not None and probe.ok else PressureLevel.OK
        return own, f"own probe ({why})"

    def level_for_free_pct(self, free_pct: float) -> PressureLevel:
        if free_pct < critical_threshold_pct():
            return PressureLevel.CRITICAL
        if free_pct < high_threshold_pct():
            return PressureLevel.HIGH
        if free_pct < warn_threshold_pct():
            return PressureLevel.WARN
        return PressureLevel.OK

    def _cpu_ctx_dim(
        self,
    ) -> Tuple[PressureLevel, Optional[float], Optional[float]]:
        """Advisory CPU + context-switch pressure dimension.

        ctx-switch RATE (Δctx/Δt) vs a rolling EWMA baseline is the
        PRIMARY swap-thrash signal: a violent spike -> CRITICAL even
        when RAM free% is comfortable (the 60%-RAM swap-storm). cpu_pct
        is a best-effort secondary only. DISABLED/unavailable ->
        (OK, None, None) so the strictest-wins compose is a no-op and
        the legacy path stays byte-identical. Fail-open on any error.
        """
        if not cpu_dim_enabled():
            return PressureLevel.OK, None, None
        try:
            s = self._cpu_ctx_sampler()
            if not s.ok:
                return PressureLevel.OK, None, None
            level = PressureLevel.OK
            ctx_rate: Optional[float] = None
            with self._lock:
                prev = self._last_ctx
                self._last_ctx = (s.ctx_switches, s.ts)
                if prev is not None:
                    dt = s.ts - prev[1]
                    if dt > 0:
                        ctx_rate = max(0.0, (s.ctx_switches - prev[0]) / dt)
                        if self._ctx_baseline is None:
                            self._ctx_baseline = ctx_rate      # establish
                        else:
                            # Detect spike BEFORE folding it into the baseline
                            # (else the spike inflates the baseline and hides).
                            if ctx_rate > self._ctx_baseline * ctx_spike_mult():
                                level = PressureLevel.CRITICAL
                            alpha = 1.0 - 0.5 ** (dt / max(1e-6, ctx_baseline_halflife_s()))
                            self._ctx_baseline = (
                                (1.0 - alpha) * self._ctx_baseline + alpha * ctx_rate
                            )
            # Best-effort secondary cpu_pct (never the sole trigger).
            if s.cpu_pct >= cpu_critical_pct():
                level = _strictest(level, PressureLevel.CRITICAL)
            elif s.cpu_pct >= cpu_high_pct():
                level = _strictest(level, PressureLevel.HIGH)
            return level, s.cpu_pct, ctx_rate
        except Exception:  # noqa: BLE001 — fail-open
            logger.debug("[MemoryPressureGate] cpu_ctx_dim raised", exc_info=True)
            return PressureLevel.OK, None, None

    def _disk_capacity_level(self, free_pct: float, free_gb: float) -> PressureLevel:
        crit_gb = disk_critical_free_gb()
        if crit_gb is not None and free_gb < crit_gb:
            return PressureLevel.CRITICAL
        if free_pct < disk_critical_free_pct():
            return PressureLevel.CRITICAL
        if free_pct < disk_high_free_pct():
            return PressureLevel.HIGH
        if free_pct < disk_warn_free_pct():
            return PressureLevel.WARN
        return PressureLevel.OK

    def _disk_dim(
        self,
    ) -> Tuple[PressureLevel, Optional[float], Optional[float]]:
        """Advisory disk pressure: capacity (free-% + optional GB floor) and
        IOPS-thrash (bytes/sec RATE vs rolling EWMA baseline — the ctx-rate
        pattern). DISABLED/unavailable -> (OK, None, None) so the strictest
        compose is a no-op (byte-identical). Fail-open. IOPS is None-safe
        (counters absent on many VMs -> only capacity contributes)."""
        if not disk_dim_enabled():
            return PressureLevel.OK, None, None
        try:
            s = self._disk_sampler()
            if not s.ok:
                return PressureLevel.OK, None, None
            level = self._disk_capacity_level(s.free_pct, s.free_gb)
            io_rate: Optional[float] = None
            with self._lock:
                prev = self._last_disk_io
                if s.io_bytes is not None:
                    self._last_disk_io = (s.io_bytes, s.ts)
                    if prev is not None:
                        dt = s.ts - prev[1]
                        if dt > 0:
                            io_rate = max(0.0, (s.io_bytes - prev[0]) / dt)
                            if self._disk_io_baseline is None:
                                self._disk_io_baseline = io_rate
                            else:
                                if io_rate > self._disk_io_baseline * disk_io_spike_mult():
                                    level = _strictest(level, PressureLevel.CRITICAL)
                                alpha = 1.0 - 0.5 ** (dt / max(1e-6, disk_io_baseline_halflife_s()))
                                self._disk_io_baseline = (
                                    (1.0 - alpha) * self._disk_io_baseline + alpha * io_rate
                                )
            return level, s.free_pct, io_rate
        except Exception:  # noqa: BLE001 — fail-open
            logger.debug("[MemoryPressureGate] disk_dim raised", exc_info=True)
            return PressureLevel.OK, None, None

    def pressure_detail(self) -> PressureDetail:
        """Read every dimension once and compose them, strictest wins.

        The rate dimensions fold each sample into a rolling baseline, so reading
        one twice in a tick corrupts it with a near-zero interval. A consumer that
        needs the breakdown calls this once rather than ``pressure()`` plus
        ``_disk_dim()``. A failed RAM probe doesn't blind the other dimensions:
        free memory reads OK at 100%, so the redline can't false-trip on it.
        """
        ok = PressureLevel.OK
        if not is_enabled():
            return PressureDetail(ok, ok, ok, ok, ok, 100.0, None)
        try:
            probe = self._probe_fn()
        except Exception:  # noqa: BLE001
            logger.debug("[MemoryPressureGate] probe raised", exc_info=True)
            probe = None
        free_level, memory_source = self.memory_level(probe)
        if probe is not None and probe.ok:
            free_pct = probe.free_pct
            # In-flight model reservations shrink the effective free-%.
            resv_level, _resv_mb = self._reservation_dim(probe)
        else:
            free_pct = 100.0
            resv_level = ok
        proc_level, _rss, _cap = self._process_tree_dim()
        # The HOST's view. Every other dimension reads the guest, and the guest
        # read 97% free at the moment the host, at 39%, had its pressure relieved
        # by killing the soak.
        host_level, _host_free = self._host_commit_dim()
        cpu_level, _cpu, _ctx = self._cpu_ctx_dim()
        disk_level, disk_free, _io = self._disk_dim()
        level = free_level
        for other in (proc_level, resv_level, host_level, cpu_level, disk_level):
            level = _strictest(level, other)
        return PressureDetail(
            level, free_level, proc_level, cpu_level, disk_level,
            free_pct, disk_free, resv_level, host_level, memory_source,
        )

    def pressure(self) -> PressureLevel:
        """Current composite pressure level."""
        return self.pressure_detail().level

    # -- host commit dimension ----------------------------------------------

    def _host_commit_dim(self) -> Tuple[PressureLevel, Optional[float]]:
        """Windows commit headroom, graded on the SAME free-% ladder as guest
        RAM. Reads only the sampler's last FRESH sample — never the host
        itself, which costs a ~400 ms process spawn. No sampler, a stale
        sample, or any fault → ``(OK, None)``: this dimension can only make
        the gate more conservative, and ``ProcessMemoryWatchdog`` remains the
        hard stop.
        """
        if not host_commit_dim_enabled():
            return PressureLevel.OK, None
        try:
            from backend.core.ouroboros.governance import host_commit_probe  # noqa: PLC0415
            sample = host_commit_probe.latest_sample()
            if sample is None:
                return PressureLevel.OK, None
            return self.level_for_free_pct(sample.free_pct), sample.free_pct
        except Exception:  # noqa: BLE001
            return PressureLevel.OK, None

    # -- fanout decision ----------------------------------------------------

    def _cap_for_level(self, level: PressureLevel) -> Optional[int]:
        """None = unlimited."""
        if level is PressureLevel.OK:
            return None
        if level is PressureLevel.WARN:
            return warn_fanout_cap()
        if level is PressureLevel.HIGH:
            return high_fanout_cap()
        if level is PressureLevel.CRITICAL:
            return critical_fanout_cap()
        return None

    def _process_tree_dim(
        self,
    ) -> Tuple[PressureLevel, Optional[float], Optional[float]]:
        """Advisory process-tree pressure dimension.

        Amendment A: the gate SELF-probes (via the shared
        ``process_tree_probe`` — production correctness must not
        depend on the harness pushing RSS). Amendment B: "usage vs
        cap" — cap = total_ram * PROCESS_FRACTION (no hardcoded MB),
        WARN/HIGH/CRITICAL are fractions OF that cap.

        Returns ``(level, rss_mb, cap_mb)``. DISABLED or unavailable
        → ``(OK, None, None)`` so the strictest-wins composition is a
        no-op and the legacy free-%-only path stays byte-identical.
        Fail-open on ANY error (never clamp on a probe glitch — the
        ProcessMemoryWatchdog remains the hard-stop authority; this
        dimension only ever advises a fan-out clamp).
        """
        if not process_dim_enabled():
            return PressureLevel.OK, None, None
        try:
            from backend.core.ouroboros.governance.process_tree_probe import (  # noqa: E501
                probe_process_tree_rss_mb,
            )

            rss_mb = probe_process_tree_rss_mb()
            if rss_mb is None or rss_mb <= 0.0:
                return PressureLevel.OK, None, None
            import psutil
            total_mb = psutil.virtual_memory().total / (1024.0 * 1024.0)
            cap_mb = total_mb * process_cap_fraction()
            if cap_mb <= 0.0:
                return PressureLevel.OK, rss_mb, None
            ratio = rss_mb / cap_mb
            if ratio >= process_critical_frac():
                lvl = PressureLevel.CRITICAL
            elif ratio >= process_high_frac():
                lvl = PressureLevel.HIGH
            elif ratio >= process_warn_frac():
                lvl = PressureLevel.WARN
            else:
                lvl = PressureLevel.OK
            return lvl, rss_mb, cap_mb
        except Exception:  # noqa: BLE001 — fail-open, never clamp on glitch
            logger.debug(
                "[MemoryPressureGate] process-dim probe raised",
                exc_info=True,
            )
            return PressureLevel.OK, None, None

    def _reservation_dim(
        self, probe: MemoryProbe,
    ) -> Tuple[PressureLevel, Optional[float]]:
        """Slice 26 — advisory in-flight reservation pressure dimension.

        Reads granted-but-presumably-not-yet-resident memory budgets from
        ``ProactiveResourceGuard`` (e.g. the ~800MB ``sentence_transformer``
        model-init grant) and re-levels an ADJUSTED free-%:
        ``free_pct - unsettled_mb/total * 100``. Grants older than
        ``reservation_settle_s()`` are assumed resident — the raw probe
        carries their weight from then on, so there is no permanent
        double-count. Returns ``(level, unsettled_mb)``; DISABLED,
        no-guard, zero-unsettled, or ANY error → ``(OK, None)`` so the
        strictest-wins composition is a no-op (fail-open — this dimension
        only ever advises a clamp, never blocks on a glitch).
        """
        if not reservation_dim_enabled():
            return PressureLevel.OK, None
        try:
            from backend.core.proactive_resource_guard import (
                get_proactive_resource_guard,
            )

            unsettled_mb = get_proactive_resource_guard().unsettled_reservation_mb(
                settle_s=reservation_settle_s(),
            )
            if unsettled_mb <= 0.0 or probe.total_bytes <= 0:
                return PressureLevel.OK, None
            reserved_pct = (unsettled_mb * 1024.0 * 1024.0) / probe.total_bytes * 100.0
            adjusted_free_pct = max(0.0, probe.free_pct - reserved_pct)
            return self.level_for_free_pct(adjusted_free_pct), unsettled_mb
        except Exception:  # noqa: BLE001 — fail-open, never clamp on glitch
            logger.debug(
                "[MemoryPressureGate] reservation-dim probe raised",
                exc_info=True,
            )
            return PressureLevel.OK, None

    def can_fanout(self, n_requested: int) -> FanoutDecision:
        """Advisory: may ``n_requested`` parallel units proceed?

        Returns ``FanoutDecision`` with:
          * ``allowed`` — True if n_allowed >= 1 (i.e. at least some
            forward progress is permitted)
          * ``n_allowed`` — clamp to level's cap; 0 only when
            n_requested=0 (degenerate request)
          * ``level`` — current pressure level
          * ``source`` — probe source ("psutil" / "proc_meminfo" / ...)
        """
        n_requested = max(0, int(n_requested))
        if not is_enabled():
            return FanoutDecision(
                allowed=True, n_requested=n_requested, n_allowed=n_requested,
                level=PressureLevel.OK, free_pct=100.0,
                reason_code="memory_pressure_gate.disabled",
                source="disabled",
            )
        try:
            probe = self._probe_fn()
        except Exception:  # noqa: BLE001
            logger.debug("[MemoryPressureGate] probe raised", exc_info=True)
            return FanoutDecision(
                allowed=True, n_requested=n_requested, n_allowed=n_requested,
                level=PressureLevel.OK, free_pct=100.0,
                reason_code="memory_pressure_gate.probe_failed",
                source="fallback",
            )
        if not probe.ok:
            return FanoutDecision(
                allowed=True, n_requested=n_requested, n_allowed=n_requested,
                level=PressureLevel.OK, free_pct=100.0,
                reason_code="memory_pressure_gate.probe_unreliable",
                source=probe.source,
            )

        free_level = self.level_for_free_pct(probe.free_pct)
        # Strictest-wins compose with the advisory process-tree dim.
        # Disabled → (OK, None, None): level == free_level, no reason
        # suffix, additive fields None → byte-identical legacy path.
        proc_level, proc_rss_mb, proc_cap_mb = self._process_tree_dim()
        # Slice 26 — in-flight reservation dim (same additive contract:
        # disabled/quiet → OK → composition is a no-op).
        resv_level, _resv_mb = self._reservation_dim(probe)
        host_level, _host_free_pct = self._host_commit_dim()
        level = _strictest(
            _strictest(_strictest(free_level, proc_level), resv_level), host_level,
        )
        cpu_level, _cpu_pct, _ctx_rate = self._cpu_ctx_dim()
        level = _strictest(level, cpu_level)
        disk_level, _dfree2, _io2 = self._disk_dim()
        level = _strictest(level, disk_level)
        proc_dominant = _LEVEL_RANK[proc_level] > _LEVEL_RANK[free_level]
        resv_dominant = (
            _LEVEL_RANK[resv_level] > _LEVEL_RANK[free_level]
            and _LEVEL_RANK[resv_level] > _LEVEL_RANK[proc_level]
        )
        cap = self._cap_for_level(level)
        if cap is None:
            n_allowed = n_requested
            reason = "memory_pressure_gate.ok"
        else:
            n_allowed = min(n_requested, cap)
            reason = f"memory_pressure_gate.capped_to_{cap}_at_{level.value}"
            # Suffix ONLY when a non-free dim escalated — keeps the
            # legacy free-%-only reason_code string byte-identical
            # for existing subagent_scheduler consumers/tests.
            if resv_dominant:
                reason += "_via_reservations"
            elif proc_dominant:
                reason += "_via_process_tree"
        return FanoutDecision(
            allowed=n_allowed >= 1 if n_requested >= 1 else True,
            n_requested=n_requested, n_allowed=n_allowed,
            level=level, free_pct=probe.free_pct,
            reason_code=reason, source=probe.source,
            process_level=(
                proc_level.value
                if proc_level is not PressureLevel.OK else None
            ),
            process_rss_mb=proc_rss_mb,
            process_cap_mb=proc_cap_mb,
            dominant_dimension=(
                "reservations" if resv_dominant
                else "process_tree" if proc_dominant
                else "free_pct"
            ),
        )

    # -- diagnostics --------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        try:
            probe = self._probe_fn()
        except Exception as exc:  # noqa: BLE001
            return {
                "schema_version": MEMORY_PRESSURE_SCHEMA_VERSION,
                "enabled": is_enabled(),
                "ok": False, "error": str(exc),
                "thresholds": _free_thresholds(),
            }
        level, memory_source = self.memory_level(probe)
        return {
            "schema_version": MEMORY_PRESSURE_SCHEMA_VERSION,
            "enabled": is_enabled(),
            "memory_source": memory_source,
            "probe": {
                "free_pct": probe.free_pct,
                "total_bytes": probe.total_bytes,
                "available_bytes": probe.available_bytes,
                "source": probe.source,
                "ok": probe.ok,
                "error": probe.error,
            },
            "level": level.value,
            "thresholds": _free_thresholds(),
            "fanout_caps": {
                "warn": warn_fanout_cap(),
                "high": high_fanout_cap(),
                "critical": critical_fanout_cap(),
            },
            # P5 Arc C — additive process-tree dimension (always
            # present; level=None / enabled=false when the dim is
            # off). Reuses this surface + GET /observability/
            # memory-pressure; no new event type.
            "process_tree": self._process_tree_snapshot(),
            # Slice 26 — additive in-flight reservation dimension
            # (same contract: level=None when quiet/disabled).
            "reservations": self._reservation_snapshot(probe),
        }

    def _reservation_snapshot(self, probe: MemoryProbe) -> Dict[str, Any]:
        """Additive diagnostics for the Slice 26 reservation dimension."""
        resv_level, unsettled_mb = self._reservation_dim(probe)
        return {
            "enabled": reservation_dim_enabled(),
            "level": (
                resv_level.value
                if resv_level is not PressureLevel.OK else None
            ),
            "unsettled_mb": unsettled_mb,
            "settle_s": reservation_settle_s(),
        }

    def _process_tree_snapshot(self) -> Dict[str, Any]:
        """Additive diagnostics for the process-tree dimension."""
        proc_level, rss_mb, cap_mb = self._process_tree_dim()
        return {
            "enabled": process_dim_enabled(),
            "level": (
                proc_level.value
                if proc_level is not PressureLevel.OK else None
            ),
            "rss_mb": rss_mb,
            "cap_mb": cap_mb,
            "cap_fraction": process_cap_fraction(),
            "thresholds": {
                "warn_frac": process_warn_frac(),
                "high_frac": process_high_frac(),
                "critical_frac": process_critical_frac(),
            },
        }


# ---------------------------------------------------------------------------
# Singleton + FlagRegistry bridge
# ---------------------------------------------------------------------------


# "Unified System Pressure Gate" semantics without an API-breaking rename:
# the gate now composes memory + process-tree + cpu/ctx + disk dimensions.
SystemPressureGate = MemoryPressureGate

_default_gate: Optional[MemoryPressureGate] = None
_singleton_lock = threading.Lock()
_flags_registered = False


def get_default_gate() -> MemoryPressureGate:
    global _default_gate
    with _singleton_lock:
        if _default_gate is None:
            _default_gate = MemoryPressureGate()
        return _default_gate


def reset_default_gate() -> None:
    global _default_gate, _flags_registered
    with _singleton_lock:
        _default_gate = None
        _flags_registered = False


def ensure_bridged() -> MemoryPressureGate:
    """Idempotent Wave 1 #2 bridge — registers own flags in FlagRegistry."""
    global _flags_registered
    gate = get_default_gate()
    with _singleton_lock:
        if _flags_registered:
            return gate
        _flags_registered = True
    try:
        from backend.core.ouroboros.governance.flag_registry import (
            Category, FlagSpec, FlagType, Relevance, ensure_seeded,
        )
        fr = ensure_seeded()
        for spec in _own_flag_specs():
            fr.register(spec, override=True)
    except ImportError:
        pass
    return gate


def _own_flag_specs() -> List[Any]:
    from backend.core.ouroboros.governance.flag_registry import (
        Category, FlagSpec, FlagType, Relevance,
    )
    _all_postures_critical = {
        "EXPLORE": Relevance.CRITICAL, "CONSOLIDATE": Relevance.CRITICAL,
        "HARDEN": Relevance.CRITICAL, "MAINTAIN": Relevance.CRITICAL,
    }
    return [
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_GATE_ENABLED",
            type=FlagType.BOOL, default=True,
            description=(
                "Master kill switch for the MemoryPressureGate — advisory "
                "signal for worktree fan-out and other memory-intensive "
                "parallel ops."
            ),
            category=Category.SAFETY,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="true", since="v1.0",
            posture_relevance=_all_postures_critical,
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_WARN_PCT",
            type=FlagType.FLOAT, default=30.0,
            description="free_pct below this → WARN level",
            category=Category.TUNING,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="30.0", since="v1.0",
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_HIGH_PCT",
            type=FlagType.FLOAT, default=20.0,
            description="free_pct below this → HIGH level",
            category=Category.TUNING,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="20.0", since="v1.0",
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_CRITICAL_PCT",
            type=FlagType.FLOAT, default=10.0,
            description="free_pct below this → CRITICAL level",
            category=Category.TUNING,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="10.0", since="v1.0",
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_WARN_FANOUT_CAP",
            type=FlagType.INT, default=8,
            description="Max parallel worktree units under WARN pressure",
            category=Category.CAPACITY,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="8", since="v1.0",
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_HIGH_FANOUT_CAP",
            type=FlagType.INT, default=3,
            description="Max parallel worktree units under HIGH pressure",
            category=Category.CAPACITY,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="3", since="v1.0",
            posture_relevance={"HARDEN": Relevance.CRITICAL},
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_CRITICAL_FANOUT_CAP",
            type=FlagType.INT, default=1,
            description="Max parallel worktree units under CRITICAL pressure",
            category=Category.CAPACITY,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="1", since="v1.0",
            posture_relevance={"HARDEN": Relevance.CRITICAL},
        ),
        # P5 Arc C — advisory process-tree dimension (master default
        # FALSE until graduation; strictest-wins composed with the
        # free-% levels). Usage-vs-cap semantics: cap = total_ram *
        # PROCESS_FRACTION; WARN/HIGH/CRITICAL are fractions OF cap.
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_PROCESS_DIM_ENABLED",
            type=FlagType.BOOL, default=False,
            description=(
                "Enable the advisory process-tree RSS dimension "
                "(self-probed; strictest-wins with free-%). "
                "Default-false until P5 Arc C graduation soak."
            ),
            category=Category.SAFETY,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="false", since="v1.1",
            posture_relevance={"HARDEN": Relevance.CRITICAL},
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_PROCESS_FRACTION",
            type=FlagType.FLOAT, default=0.75,
            description=(
                "Process-tree cap = total_ram * this (no hardcoded "
                "MB; travels across hosts)."
            ),
            category=Category.TUNING,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="0.75", since="v1.1",
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_PROCESS_WARN_FRAC",
            type=FlagType.FLOAT, default=0.85,
            description="rss/cap >= this → process-dim WARN",
            category=Category.TUNING,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="0.85", since="v1.1",
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_PROCESS_HIGH_FRAC",
            type=FlagType.FLOAT, default=0.92,
            description="rss/cap >= this → process-dim HIGH",
            category=Category.TUNING,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="0.92", since="v1.1",
        ),
        FlagSpec(
            name="JARVIS_MEMORY_PRESSURE_PROCESS_CRITICAL_FRAC",
            type=FlagType.FLOAT, default=0.98,
            description="rss/cap >= this → process-dim CRITICAL",
            category=Category.TUNING,
            source_file="backend/core/ouroboros/governance/memory_pressure_gate.py",
            example="0.98", since="v1.1",
        ),
    ]


__all__ = [
    "CpuCtxSample",
    "DiskSample",
    "FanoutDecision",
    "MEMORY_PRESSURE_SCHEMA_VERSION",
    "MemoryProbe",
    "MemoryPressureGate",
    "PressureDetail",
    "PressureLevel",
    "SystemPressureGate",
    "critical_fanout_cap",
    "cpu_dim_enabled",
    "critical_threshold_pct",
    "disk_dim_enabled",
    "ensure_bridged",
    "get_default_gate",
    "high_fanout_cap",
    "high_threshold_pct",
    "is_enabled",
    "reset_default_gate",
    "resource_governor_master_enabled",
    "warn_fanout_cap",
    "warn_threshold_pct",
]
