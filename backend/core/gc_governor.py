"""gc_governor -- when Python's garbage collector may stop a process, for the kernel and for O+V.

A full (generation-2) collection holds the interpreter lock: nothing in the
process runs until it ends. The third live capture (2026-12-06) measured what
that costs with only the boot's heap frozen, and only in the kernel:

* kernel: 16 full collections after the freeze, 19.6 s in all, worst 3.38 s;
* O+V's engine, never frozen: 103 full collections, 122.8 s, worst 6.29 s,
  29 of them in eight minutes when nobody had asked it for anything.

One owner, one call at each process's handoff from boot to running
(:func:`settle`), four things:

1. **Collect, then freeze.** Everything the boot made is collected once
   (``collect_before_freeze``; 2 is a full collection, taken here on purpose so
   the boot's cyclic garbage is freed and not kept for ever), then
   ``gc.freeze()`` moves what is left out of the collector's reach.
2. **Young thresholds from policy** (``young``), so short-lived objects are
   freed where they are cheap to find.
3. **No automatic full collection in ordinary running.** The interpreter's own
   third threshold becomes the emergency ceiling (``emergency_full_after``
   generation-1 collections since the last full one): past it the interpreter
   collects whatever is going on, so garbage is bounded in a session that is
   never quiet.
4. **Full collections in quiet windows and at seams.** The collector's own
   callback (no timer) notices that a full collection is due
   (``quiet_full_after``) and that no task lease has been held for
   ``quiet_for_s`` (``power_leases``: a reply under way, the hands at work, an
   O+V operation). The release of a lease named in ``seam_holders`` is a seam:
   the work just ended, so a due collection is taken then.

The collection runs on this module's thread. It still holds the interpreter
lock; what changes is when. ``gc_timing`` records every pause.

Policy: ``gc_governor`` in the policy file. Missing or malformed: nothing is
changed, said once. NEVER raises.
"""
from __future__ import annotations

import gc
import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

QUIET, SEAM = "quiet", "seam"
_FULL = 2
_STOP = ""

_LOCK = threading.Lock()
_done = False
_governor: Optional["Governor"] = None
_before: Optional[Tuple[int, int, int]] = None


@dataclass(frozen=True)
class Settings:
    freeze_after_boot: bool
    collect_before_freeze: int        # -1: none; else the oldest generation collected first
    young: Tuple[int, int]            # thresholds of generations 0 and 1
    emergency_full_after: int         # the interpreter's own full collection: only past this
    quiet_full_after: int             # a quiet or seam full collection is due from this
    quiet_for_s: float
    seam_holders: Tuple[str, ...]


def _whole(value: Any, low: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        raise ValueError(value)
    return value


def _read(section: Dict[str, Any]) -> Settings:
    freeze, quiet_for = section["freeze_after_boot"], section["quiet_for_s"]
    if not isinstance(freeze, bool) or isinstance(quiet_for, bool):
        raise ValueError("freeze_after_boot or quiet_for_s")
    collect = _whole(section["collect_before_freeze"], -1)
    young = tuple(_whole(v, 1) for v in section["young"])
    quiet = _whole(section["quiet_full_after"], 1)
    emergency = _whole(section["emergency_full_after"], quiet)
    holders = section["seam_holders"]
    if collect > _FULL or len(young) != 2 or not quiet_for >= 0 or not isinstance(holders, list):   # a non-number: TypeError
        raise ValueError("collect_before_freeze, young, quiet_for_s or seam_holders")
    if not all(isinstance(h, str) and h for h in holders):
        raise ValueError("seam_holders")
    return Settings(freeze, collect, (young[0], young[1]), emergency, quiet, float(quiet_for), tuple(holders))


def parse(section: Any) -> Optional[Settings]:
    """The policy's ``gc_governor`` section, validated; None when it is not usable."""
    try:
        return _read(section)
    except (KeyError, TypeError, ValueError):
        return None


def settings() -> Optional[Settings]:
    try:
        from backend.core import policy_file
        return parse(policy_file.section("gc_governor"))
    except Exception as exc:  # noqa: BLE001 -- no policy is no change
        logger.debug("[gc_governor] policy unreadable: %s", exc)
        return None


class Governor:
    """Asks for a full collection when one is due and the process is quiet, or at
    a seam. ``__call__`` is the collector's callback: arithmetic and one
    ``SimpleQueue.put`` (re-entrant by design), no lock, nothing raised."""

    def __init__(self, s: Settings, busy: Callable[[], bool], *, clock: Callable[[], float] = time.monotonic,
                 collect: Callable[[int], int] = gc.collect,
                 count: Callable[[], Tuple[int, int, int]] = gc.get_count) -> None:
        self.s, self._busy, self._clock, self._collect, self._count = s, busy, clock, collect, count
        self._last_busy: Optional[float] = None
        self._asks: "queue.SimpleQueue[str]" = queue.SimpleQueue()
        self._asked = False
        self._thread: Optional[threading.Thread] = None
        self.ran: Dict[str, int] = {QUIET: 0, SEAM: 0}

    # -- the collector's side ------------------------------------------------------------

    def __call__(self, phase: str, info: Dict[str, Any]) -> None:
        try:
            if phase != "stop":
                return
            quiet = self.quiet()                     # every collection is a reading of "busy"
            if int(info.get("generation", 0) or 0) >= 1 and quiet and self.due():
                self._ask(QUIET)
        except Exception:  # noqa: BLE001 -- nothing is ever raised into the collector
            pass

    def due(self) -> bool:
        return self._count()[_FULL] >= self.s.quiet_full_after

    def quiet(self) -> bool:
        """No task lease now, and none seen for ``quiet_for_s``."""
        now = self._clock()
        if self._is_busy():
            self._last_busy = now
            return False
        return self._last_busy is None or now - self._last_busy >= self.s.quiet_for_s

    def _is_busy(self) -> bool:
        try:
            return bool(self._busy())
        except Exception:  # noqa: BLE001 -- an unreadable answer is "busy": no collection is forced on it
            return True

    def _ask(self, why: str) -> None:
        if not self._asked:
            self._asked = True
            self._asks.put(why)

    # -- seams ---------------------------------------------------------------------------

    def seam(self, name: str) -> bool:
        """A point where work has just ended. True when a due collection was asked for."""
        if not self.due():
            return False
        self._ask(f"{SEAM} {name}")
        return True

    def lease_released(self, lease: Any) -> None:
        if getattr(lease, "holder", None) in self.s.seam_holders:
            self.seam(str(lease.holder))

    # -- this module's thread ------------------------------------------------------------

    def run_once(self, why: str) -> bool:
        """Take the collection *why* asked for, if it is still wanted."""
        self._asked = False
        kind = SEAM if why.startswith(SEAM) else QUIET
        if not self.due() or (kind == QUIET and not self.quiet()):
            return False
        started = time.perf_counter()
        freed = self._collect(_FULL)
        self.ran[kind] += 1
        logger.debug("[gc_governor] full collection (%s): %d freed in %.0f ms", why, freed,
                     (time.perf_counter() - started) * 1000)
        return True

    def _serve(self) -> None:
        while True:
            why = self._asks.get()
            if why == _STOP:
                return
            try:
                self.run_once(why)
            except Exception as exc:  # noqa: BLE001 -- the thread outlives one bad collection
                logger.debug("[gc_governor] collection not taken: %r", exc)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._serve, name="gc-governor", daemon=True)
            self._thread.start()

    def close(self) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            self._asks.put(_STOP)
            thread.join(timeout=5)


def _freeze(s: Settings) -> None:
    started = time.perf_counter()
    freed = gc.collect(s.collect_before_freeze) if s.collect_before_freeze >= 0 else 0
    collected = time.perf_counter()
    if not s.freeze_after_boot:
        logger.info("[gc_governor] the boot heap is not frozen (policy gc_governor.freeze_after_boot)")
        return
    gc.freeze()
    logger.info("[gc_governor] boot heap frozen: %d objects out of the collector's reach "
                "(collection of generation %d freed %d in %.1f ms, freeze %.1f ms)", gc.get_freeze_count(),
                s.collect_before_freeze, freed, (collected - started) * 1000,
                (time.perf_counter() - collected) * 1000)


def _lease_registry() -> Any:
    from backend.core import power_leases
    return power_leases.get()


def _arm(s: Settings, role: str) -> Governor:
    global _before
    registry = _lease_registry()
    governor = Governor(s, registry.task_held)
    registry.on_release(governor.lease_released)
    _before = gc.get_threshold()
    gc.set_threshold(s.young[0], s.young[1], s.emergency_full_after)
    gc.callbacks.append(governor)
    governor.start()
    logger.info("[gc_governor] %s: thresholds %s (were %s); full collections when quiet for %.0f s or at a "
                "seam (%s), the interpreter's own only past %d", role, gc.get_threshold(), _before,
                s.quiet_for_s, ", ".join(s.seam_holders) or "none", s.emergency_full_after)
    return governor


def settle(role: str = "kernel", s: Optional[Settings] = None) -> Optional[Governor]:
    """Once per process, when its boot is done: collect, freeze, set the
    thresholds, arm the quiet-window collections. Returns the governor, or None
    when the policy gave nothing usable (said once). NEVER raises."""
    global _done, _governor
    with _LOCK:
        if _done:
            return _governor
        _done = True
        s = settings() if s is None else s
        if s is None:
            logger.info("[gc_governor] %s: the collector is left as it is (policy gc_governor missing or "
                        "malformed)", role)
            return None
        try:
            _freeze(s)
            _governor = _arm(s, role)
        except Exception as exc:  # noqa: BLE001 -- the process runs on with the collector as it was
            logger.warning("[gc_governor] %s: not armed: %s: %s", role, type(exc).__name__, exc)
        return _governor


def seam(name: str) -> bool:
    """A point where work has just ended, said by its owner. NEVER raises."""
    governor = _governor
    try:
        return governor.seam(name) if governor is not None else False
    except Exception:  # noqa: BLE001
        return False


def governor() -> Optional[Governor]:
    return _governor


def reset_for_tests() -> None:
    global _done, _governor, _before
    with _LOCK:
        held, _governor, _done = _governor, None, False
        if held is not None:
            if held in gc.callbacks:
                gc.callbacks.remove(held)
            held.close()
        if _before is not None:
            gc.set_threshold(*_before)
        _before = None
    gc.unfreeze()


__all__ = ["Governor", "QUIET", "SEAM", "Settings", "governor", "parse", "seam", "settings", "settle"]
