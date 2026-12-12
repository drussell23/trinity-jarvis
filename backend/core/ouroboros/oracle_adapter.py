"""Slice 113 — Unified async Oracle adapter (the wiring layer).

Slice 112 built the process-isolated Oracle (``AsyncOracleProxy``) + the
in-process ``TheOracle``, but they don't share a call signature: the in-process
Oracle's ``get_metrics`` / ``get_context_for_improvement`` are SYNC, the proxy's
are ASYNC + may return ``OracleNotReady``. This module gives the engine ONE
``await``-able interface over EITHER backend, selected by
``JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED`` — so the FSM/GLS call sites are
identical regardless of topology, and the OFF path stays byte-identical to the
legacy in-process behavior.

Degradation convention (load-bearing for call-site simplicity): the convenience
methods return **safe degraded values** rather than the raw ``OracleNotReady``
sentinel —

  * ``get_metrics()``                  → ``dict`` ({} while hydrating/crashed)
  * ``get_context_for_improvement()``  → ``dict`` ({} while hydrating/crashed)
  * ``incremental_update()``           → ``None`` (no-op while not ready)

so a call site just ``await``s and its existing empty-dict handling Just Works.
``is_ready`` + the structured ``OracleNotReady`` remain available for callers
that want to branch explicitly.

Composes: ``TheOracle`` (+ its ``OracleReadiness`` for the in-process ready
gate), ``AsyncOracleProxy`` (Slice 112), ``oracle_ipc.process_isolation_enabled``.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from typing import Any, Optional

logger = logging.getLogger("ouroboros.oracle_adapter")

_TRUTHY = ("1", "true", "yes", "on")


def _env_truthy(name: str) -> bool:
    try:
        return (os.environ.get(name, "") or "").strip().lower() in _TRUTHY
    except Exception:  # noqa: BLE001
        return False


def oracle_is_ready(oracle: Any) -> bool:
    """Is *oracle* ready? Total across BOTH oracle surfaces. NEVER raises.

    THE SPLIT THIS RESOLVES
    -----------------------
    ``is_ready`` is a METHOD on :class:`TheOracle` and a ``@property`` on both
    adapters in this module. A consumer holding "an oracle" cannot know which
    it received, and writing either spelling is wrong half the time:

      * ``oracle.is_ready()`` on an adapter  -> ``TypeError: 'bool' object is
        not callable``
      * ``oracle.is_ready`` on TheOracle     -> a bound method, which is
        ALWAYS truthy: silently "ready" forever

    That first failure ran in production on every operation, swallowed by
    ``except Exception`` in the CONTEXT_EXPANSION runner, until a live soak on
    2026-08-18 produced the traceback (`context_expander.py:117`). A second
    consumer, ``native_integration``, additionally ``await``ed the result —
    and no ``is_ready`` anywhere in this codebase is async.

    NEITHER SURFACE IS CHANGED, deliberately. Both spellings are pinned by
    tests on their own type — ``test_oracle_deferred_boot`` asserts
    ``o.is_ready() is False`` and ``test_slice112_oracle_ipc`` asserts
    ``proxy.is_ready is False`` — so unifying the protocol would break
    whichever side lost. The split is real and per-type; what was missing is a
    reader that survives it.

    Resolution order, and why each degenerate case answers as it does:

    * ``None`` -> ``False``. No oracle is not a ready oracle.
    * a plain ``bool`` attribute (property already evaluated) -> its value.
    * a CALLABLE -> called; a non-bool result is coerced with ``bool()``.
    * a coroutine came back -> closed and treated as UNKNOWN. This resolver is
      sync by contract because no async ``is_ready`` exists; leaving the
      coroutine unawaited would emit a "never awaited" warning and leak.
    * the attribute is ABSENT -> ``True``, mirroring the adapters' own
      documented fallback ("if the Oracle exposes no OracleReadiness
      primitive, assume ready"). A duck-typed oracle without the probe is the
      legacy shape, and treating it as permanently unready would silently
      disable context expansion — the very outcome this function exists to
      end.
    * anything RAISES -> ``True``, for the same reason: a readiness probe that
      fails must not be the thing that disables the feature it guards.
    """
    if oracle is None:
        return False
    try:
        probe = getattr(oracle, "is_ready")
    except Exception:  # noqa: BLE001 — a hostile __getattr__
        return True
    except AttributeError:  # pragma: no cover — defensive, covered above
        return True
    if probe is None:
        return True
    if isinstance(probe, bool):
        return probe
    if callable(probe):
        try:
            value = probe()
        except Exception:  # noqa: BLE001 — a failing probe is not a verdict
            return True
        if inspect.iscoroutine(value):
            try:
                value.close()
            except Exception:  # noqa: BLE001
                pass
            return True
        try:
            return bool(value)
        except Exception:  # noqa: BLE001
            return True
    try:
        return bool(probe)
    except Exception:  # noqa: BLE001
        return True


def oracle_index_age_s(oracle: Any) -> Optional[float]:
    """Seconds since *oracle*'s index was built, or ``None`` when unknown.
    Total across BOTH oracle surfaces. NEVER raises.

    ``index_age_s`` exists on :class:`TheOracle` (reached through the
    in-process adapter's delegation) but not on the process-isolated adapter,
    whose ``__getattr__`` raises for any non-IPC name. ``context_expander``
    called it directly on the line after ``oracle_is_ready`` -- the first
    split's fix -- so under isolation CONTEXT_EXPANSION raised on EVERY op:
    113 of 113 dispatches across soaks bt-2026-09-21-235603 ..
    bt-2026-09-23-180828, logged as a WARNING and continued unexpanded.
    Unknown is ``None``, never ``0.0``: a freshness check must not read an
    unanswerable question as "fresh".
    """
    try:
        probe = getattr(oracle, "index_age_s", None)
    except Exception:  # noqa: BLE001 — a hostile __getattr__
        return None
    if not callable(probe):
        return None
    try:
        return float(probe())
    except Exception:  # noqa: BLE001
        return None


class InProcessOracleAdapter:
    """Wraps the in-process ``TheOracle`` behind the unified async interface.
    Preserves the existing deferred-init behavior (non-blocking boot; readiness
    composed from ``OracleReadiness``). Default path — byte-identical effect to
    legacy, just reached through ``await``."""

    def __init__(self, oracle: Any) -> None:
        self._oracle = oracle
        self._init_task: Optional["asyncio.Task"] = None

    async def start(self) -> None:
        """Kick off initialization. Deferred (non-blocking) by default — the
        graph hydrates in the background; queries degrade to {} until ready.
        ``JARVIS_ORACLE_BLOCK_BOOT`` forces the legacy synchronous-await."""
        if _env_truthy("JARVIS_ORACLE_BLOCK_BOOT"):
            await self._oracle.initialize()
            return
        self._init_task = asyncio.ensure_future(self._safe_init())

    async def _safe_init(self) -> None:
        try:
            await self._oracle.initialize()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — readiness records the failure
            logger.warning("[OracleAdapter] in-process init failed (non-fatal): %s", exc)

    @property
    def is_ready(self) -> bool:
        """Graph-scope readiness. Best-effort: if the Oracle exposes no
        ``OracleReadiness`` primitive, assume ready (legacy oracles were always
        treated as usable once constructed). NEVER raises."""
        try:
            from backend.core.ouroboros.oracle_readiness import OracleReadinessScope
            readiness = getattr(self._oracle, "_readiness", None)
            if readiness is None:
                return True
            return bool(readiness.is_ready(OracleReadinessScope.GRAPH))
        except Exception:  # noqa: BLE001
            return True

    async def get_metrics(self) -> dict:
        try:
            return dict(self._oracle.get_metrics()) if self.is_ready else {}
        except Exception:  # noqa: BLE001
            return {}

    async def get_context_for_improvement(self, target: Any, max_depth: int = 2) -> dict:
        try:
            if not self.is_ready:
                return {}
            res = self._oracle.get_context_for_improvement(target, max_depth=max_depth)
            return res if isinstance(res, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    async def incremental_update(self, changed_files: Any = None) -> None:
        try:
            if self.is_ready:
                await self._oracle.incremental_update(changed_files)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[OracleAdapter] incremental_update swallowed: %s", exc)

    async def shutdown(self) -> None:
        if self._init_task is not None:
            self._init_task.cancel()
            try:
                await self._init_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        try:
            await self._oracle.shutdown()
        except Exception:  # noqa: BLE001
            pass

    # Escape hatch for callers that need the raw underlying Oracle (e.g.
    # governance-stack wiring that predates the adapter). Read-only.
    @property
    def raw(self) -> Any:
        return self._oracle

    def __getattr__(self, name: str) -> Any:
        """Transparent delegation: any method NOT overridden above (e.g.
        ``find_nodes_in_file``, ``get_callers``, graph traversal) passes
        straight through to the wrapped in-process Oracle, so the adapter is a
        drop-in for every existing consumer — only the 5 engine call sites that
        opt into the async interface change. (Dunder/private names are NOT
        delegated, so this never shadows ``self._oracle`` lookups.)"""
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._oracle, name)


class IsolatedOracleAdapter:
    """Wraps the Slice-112 ``AsyncOracleProxy`` behind the unified interface,
    normalizing the structured ``OracleNotReady`` sentinel into the safe
    degraded values the call sites expect."""

    def __init__(self, proxy: Any) -> None:
        self._proxy = proxy

    async def start(self) -> None:
        await self._proxy.start()

    @property
    def is_ready(self) -> bool:
        try:
            return bool(self._proxy.is_ready)
        except Exception:  # noqa: BLE001
            return False

    async def get_metrics(self) -> dict:
        r = await self._proxy.get_metrics()
        return r if isinstance(r, dict) else {}

    async def get_context_for_improvement(self, target: Any, max_depth: int = 2) -> dict:
        r = await self._proxy.get_context_for_improvement(target, max_depth=max_depth)
        return r if isinstance(r, dict) else {}

    async def incremental_update(self, changed_files: Any = None) -> None:
        # Returns OracleNotReady while hydrating — tolerated (best-effort no-op).
        await self._proxy.incremental_update(changed_files)

    async def shutdown(self) -> None:
        await self._proxy.shutdown()

    @property
    def raw(self) -> Any:
        return self._proxy

    def __getattr__(self, name: str) -> Any:
        """Under process isolation the graph lives in another process, so only
        the IPC'd surface is reachable. A non-IPC method (e.g. in-process graph
        traversal) cannot be served — raise a CLEAR error rather than silently
        delegating to a proxy that lacks it. Consumers needing those degrade."""
        if name.startswith("_"):
            raise AttributeError(name)
        raise AttributeError(
            f"{name!r} is not available on the process-isolated Oracle "
            f"(only the IPC surface is reachable; consumer should degrade)"
        )


#: How often the load's effect on the event loop is sampled. The resolution
#: of a measurement (``max_loop_gap_ms`` cannot be finer than this), not a
#: behaviour: nothing waits on it.
LOOP_PROBE_S = 0.05


class OnDemandOracleAdapter:
    """The code graph, loaded only while work needs it (``oracle_lifecycle:
    on_demand`` in the run's posture, ``core.autonomy_posture``).

    An O+V beside a live JARVIS idles most of the time, waiting on the
    senses' ledgers; a graph held through that idleness is over a gigabyte
    the conversation pays for. So nothing is loaded at boot. The graph is
    built when an operation reaches for it, and the operation WAITS for it
    (:meth:`ready` -- the barrier: nothing is planned against a graph that is
    still loading), then it is dropped once nothing has used it for
    ``oracle_idle_evict_s``, or as soon as nothing is using it while O+V's
    own pressure gate reads ``oracle_evict_at_pressure`` or worse. At
    ``oracle_refuse_at_pressure`` it is not loaded at all, and that is SAID:
    the operation then runs without the graph knowingly, never silently.

    What is measured on every load, and logged (:attr:`last_load`):
    ``oracle_load_ms``, ``peak_rss_mb`` (this process, at readiness) and
    ``max_loop_gap_ms`` (the longest the event loop went unserved while the
    graph loaded).

    Unloaded, it behaves as the isolated adapter does for what it cannot
    serve: a read (``get_metrics``) answers {} and never starts a load; any
    other method is an ``AttributeError`` the consumer already degrades on.
    Updates that arrive while it is unloaded are remembered and applied
    after the next load.
    """

    def __init__(self, make_inner: Any, *, idle_evict_s: float, evict_at: str = "", refuse_at: str = "",
                 pressure: Any = None, clock: Any = None) -> None:
        import time as _time
        self._make_inner = make_inner
        self._idle_evict_s = float(idle_evict_s)
        self._evict_at, self._refuse_at = evict_at, refuse_at
        self._pressure = pressure
        self._clock = clock or _time.monotonic
        self._inner: Any = None
        self._load_lock = asyncio.Lock()
        self._users = 0
        self._last_use = 0.0
        self._evictor: Optional["asyncio.Task"] = None
        self._pending: set = set()
        self._pending_all = False
        #: The last load's measurements (``{}`` before any).
        self.last_load: dict = {}
        #: Why the last load was refused or failed ("" when it was not).
        self.last_refusal = ""
        self.loads = 0
        self.evictions = 0

    # -- pressure -----------------------------------------------------------------------------

    def _level(self) -> str:
        """O+V's own pressure now ("" when it cannot be read: not a reason to refuse or to evict)."""
        try:
            if self._pressure is not None:
                return str(self._pressure() or "")
            from backend.core.ouroboros.governance.memory_pressure_gate import get_default_gate
            level = get_default_gate().pressure()
            return str(getattr(level, "value", level) or "")
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _at_or_past(level: str, bound: str) -> bool:
        from backend.core.autonomy_posture import PRESSURE
        return bool(bound) and level in PRESSURE and bound in PRESSURE and PRESSURE.index(level) >= PRESSURE.index(bound)

    # -- the lifecycle --------------------------------------------------------------------------

    async def start(self) -> None:
        logger.info("[OracleAdapter] on demand: the graph is not loaded until an operation needs it "
                    "(dropped after %.0f s without use)", self._idle_evict_s)

    @property
    def loaded(self) -> bool:
        return self._inner is not None

    @property
    def is_ready(self) -> bool:
        inner = self._inner
        return inner is not None and oracle_is_ready(inner)

    async def ready(self) -> bool:
        """THE BARRIER. Load the graph if it is not loaded and wait until it
        is ready. True when it is; False when the load was refused (pressure)
        or failed -- :attr:`last_refusal` says why, and it is logged. A
        cancellation (the operation yielding to a live turn) passes through
        and leaves nothing half done: a load in progress goes on for whoever
        asks next."""
        self._last_use = self._clock()
        if self.is_ready:
            return True
        async with self._load_lock:
            if self.is_ready:
                return True
            level = self._level()
            if self._inner is None and self._at_or_past(level, self._refuse_at):
                self.last_refusal = f"memory pressure is {level}: the code graph is not loaded"
                logger.warning("[OracleAdapter] on demand: %s (the operation runs without it)", self.last_refusal)
                return False
            try:
                await self._load()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_refusal = f"the code graph could not be loaded ({type(exc).__name__}: {exc})"
                logger.warning("[OracleAdapter] on demand: %s (the operation runs without it)", self.last_refusal)
                await self._drop("load failed")
                return False
            self.last_refusal = ""
            self._last_use = self._clock()
            self._watch_idle()
            return True

    async def _load(self) -> None:
        import time as _time
        loop = asyncio.get_running_loop()
        began, gap, last = _time.monotonic(), [0.0], [loop.time()]

        def noted() -> None:
            now = loop.time()
            gap[0] = max(gap[0], now - last[0] - LOOP_PROBE_S)
            last[0] = now

        async def probe() -> None:
            while True:
                await asyncio.sleep(LOOP_PROBE_S)
                noted()
        sampler = asyncio.ensure_future(probe())
        try:
            if self._inner is None:
                self._inner = self._make_inner()
                await self._inner.start()
            waiter = getattr(self._inner, "_init_task", None)
            if waiter is not None:
                await asyncio.shield(waiter)
            if not oracle_is_ready(self._inner):
                raise RuntimeError("it started but did not become ready")
        finally:
            sampler.cancel()
            noted()                                 # a stall that ended WITH the load: the probe never woke to see it
        self.loads += 1
        self.last_load = {"oracle_load_ms": round((_time.monotonic() - began) * 1000.0, 1),
                          "peak_rss_mb": self._rss_mb(), "max_loop_gap_ms": round(max(0.0, gap[0]) * 1000.0, 1)}
        logger.info("[OracleAdapter] on demand: loaded (oracle_load_ms=%s peak_rss_mb=%s max_loop_gap_ms=%s)",
                    self.last_load["oracle_load_ms"], self.last_load["peak_rss_mb"], self.last_load["max_loop_gap_ms"])
        if self._pending or self._pending_all:
            changed, self._pending, self._pending_all = (None if self._pending_all else sorted(self._pending)), set(), False
            try:
                await self._inner.incremental_update(changed)
            except Exception as exc:  # noqa: BLE001
                logger.debug("[OracleAdapter] on demand: remembered updates not applied: %s", exc)

    @staticmethod
    def _rss_mb() -> Optional[float]:
        try:
            import psutil
            return round(psutil.Process().memory_info().rss / (1024.0 * 1024.0), 1)
        except Exception:  # noqa: BLE001
            return None

    def _watch_idle(self) -> None:
        if self._evictor is None or self._evictor.done():
            self._evictor = asyncio.ensure_future(self._evict_when_idle())

    async def _evict_when_idle(self) -> None:
        """Drop the graph once nothing has used it for the idle time (asked
        again at the moment that could first be true: no polling)."""
        try:
            while self._inner is not None:
                left = self._last_use + self._idle_evict_s - self._clock()
                if left <= 0 and self._users == 0:
                    await self.evict(f"not used for {self._idle_evict_s:.0f} s")
                    return
                await asyncio.sleep(max(left, 0.0) if left > 0 else self._idle_evict_s)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[OracleAdapter] on demand: idle watch ended", exc_info=True)

    async def evict(self, why: str) -> bool:
        """Drop the graph if nothing is using it. True when it was dropped."""
        if self._inner is None or self._users > 0:
            return False
        async with self._load_lock:
            if self._inner is None or self._users > 0:
                return False
            before = self._rss_mb()
            await self._drop(why)
            logger.info("[OracleAdapter] on demand: dropped (%s; rss_mb %s -> %s)", why, before, self._rss_mb())
            return True

    async def _drop(self, why: str) -> None:
        inner, self._inner = self._inner, None
        if inner is None:
            return
        self.evictions += 1
        try:
            await inner.shutdown()
        except Exception:  # noqa: BLE001
            logger.debug("[OracleAdapter] on demand: shutdown of the dropped graph degraded (%s)", why, exc_info=True)
        import gc
        gc.collect()

    async def _released(self) -> None:
        self._last_use = self._clock()
        if self._users == 0 and self._at_or_past(self._level(), self._evict_at):
            await self.evict(f"memory pressure is {self._level()}")

    # -- the unified interface ------------------------------------------------------------------

    async def get_metrics(self) -> dict:
        inner = self._inner
        if inner is None:
            return {}                               # a read never starts a load
        return await inner.get_metrics()

    async def get_context_for_improvement(self, target: Any, max_depth: int = 2) -> dict:
        self._users += 1
        try:
            if not await self.ready():
                return {}
            return await self._inner.get_context_for_improvement(target, max_depth=max_depth)
        finally:
            self._users -= 1
            await self._released()

    async def incremental_update(self, changed_files: Any = None) -> None:
        inner = self._inner
        if inner is None:
            if changed_files is None:
                self._pending_all = True
            else:
                self._pending.update(str(f) for f in changed_files)
            return
        await inner.incremental_update(changed_files)

    async def shutdown(self) -> None:
        evictor, self._evictor = self._evictor, None
        if evictor is not None:
            evictor.cancel()
        await self._drop("shutdown")

    @property
    def raw(self) -> Any:
        inner = self._inner
        return getattr(inner, "raw", None) if inner is not None else None

    def __getattr__(self, name: str) -> Any:
        """Loaded: whatever the inner adapter serves (the in-process graph's
        own methods), and the use is noted so a graph in use is not dropped.
        Unloaded: not available -- the consumer degrades, as it does on the
        isolated adapter; the barrier (:meth:`ready`) is what loads it."""
        if name.startswith("_"):
            raise AttributeError(name)
        inner = self.__dict__.get("_inner")
        if inner is None:
            raise AttributeError(f"{name!r} is not available: the code graph is not loaded "
                                 "(on demand; await ready() first, or degrade)")
        self.__dict__["_last_use"] = self.__dict__["_clock"]()
        return getattr(inner, name)


async def oracle_ready(oracle: Any) -> bool:
    """THE PLANNING BARRIER, for any oracle: wait until its graph can answer.
    An on-demand graph is loaded and awaited (:meth:`OnDemandOracleAdapter.ready`);
    any other is asked as it stands (:func:`oracle_is_ready`). NEVER raises
    but for a cancellation."""
    waiter = getattr(oracle, "ready", None) if isinstance(oracle, OnDemandOracleAdapter) else None
    if waiter is None:
        return oracle_is_ready(oracle)
    return bool(await waiter())


def _made(narrator: Any, oracle: Any, proxy: Any) -> Any:
    """The isolated-process adapter when ``JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED``
    is set, else the in-process one. NEVER raises -- falls back to in-process."""
    try:
        from backend.core.ouroboros.oracle_ipc import (
            AsyncOracleProxy,
            process_isolation_enabled,
        )
        if process_isolation_enabled():
            return IsolatedOracleAdapter(proxy or AsyncOracleProxy(narrator=narrator))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[OracleAdapter] isolation path unavailable, using in-process: %s", exc)
    if oracle is None:
        from backend.core.ouroboros.oracle import TheOracle
        oracle = TheOracle()
    return InProcessOracleAdapter(oracle)


def make_oracle_adapter(
    *,
    narrator: Any = None,
    oracle: Any = None,
    proxy: Any = None,
) -> Any:
    """Factory. WHERE the graph lives is ``JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED``
    (isolated process or in-process); WHEN it is loaded is the run's posture
    (``core.autonomy_posture``: ``oracle_lifecycle``). ``on_demand`` wraps
    the same construction in :class:`OnDemandOracleAdapter`; anything else --
    eager, or not declared -- is loaded at boot as before. ``oracle`` /
    ``proxy`` injectable for tests. NEVER raises."""
    try:
        from backend.core import autonomy_posture
        posture = autonomy_posture.current()
        if posture.get("oracle_lifecycle") == autonomy_posture.ON_DEMAND and "oracle_idle_evict_s" in posture:
            if posture.get("oracle_isolation") is True and proxy is None:
                # An isolated graph has no moment this process can wait on
                # (its readiness is a property of another process): it is
                # loaded at boot as before, and that is said, not hidden.
                logger.warning("[OracleAdapter] oracle_lifecycle on_demand applies to the in-process graph; "
                               "the isolated graph is loaded at boot")
                return _made(narrator, oracle, proxy)
            return OnDemandOracleAdapter(
                lambda: _made(narrator, oracle, proxy), idle_evict_s=posture["oracle_idle_evict_s"],
                evict_at=str(posture.get("oracle_evict_at_pressure") or ""),
                refuse_at=str(posture.get("oracle_refuse_at_pressure") or ""))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[OracleAdapter] the posture could not be read (%s): the graph is loaded at boot", exc)
    return _made(narrator, oracle, proxy)
