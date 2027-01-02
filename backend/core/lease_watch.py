"""lease_watch - a lease that stopped reading, and the moments no lease may hold (Memory Sovereign A1, F2).

WHY
---
A lease (``backend.core.leases``) ends with the task that took it. A task
that stays alive and never lets go -- deadlocked, or forgotten in a loop --
kept the user's Retina stream running for the rest of the session; and
nothing stopped a stream when the screens went to sleep or the Mac ran out
of memory.

WHAT
----
One :class:`LeaseWatch` per registry, on the registry's home loop:

* every lease records its last use (``last_activity_mono_ns``: a frame read,
  or :meth:`Lease.touch`). A hold past ``long_hold_warn_s`` that is still
  reading is said (K6: ``recurring_failure``) and NEVER cut off. A hold that
  has not read for ``no_progress_warn_s`` is said; past
  ``no_progress_revoke_s`` it is said and revoked: its reader is let go, and
  the holder's next use raises :class:`LeaseRevokedError` -- never a stale or
  missing frame;
* the screens going to sleep (``desktop_watch``'s ``screens_slept``, from the
  watcher's NSWorkspace notifications -- macOS; elsewhere nothing says it) or
  memory pressure at or above the policy's level (``memory_pressure_gate``'s
  free-memory level, read every ``pressure_check_s`` while the registry holds
  anything or is preempted by it: no in-process pressure event exists yet)
  PREEMPT a registry that is not Tier 0: its lingering resources stop now, its
  held leases are revoked, and a new lease is refused (raises) until the
  screens wake or the pressure falls; the next lease after that starts a fresh
  resource. Memory pressure spares a look that is part of a command of the
  user's still running (:func:`serving`; operator lock M4): it finishes, and is
  let go with the command. Background sight is not spared.

Only a registry that LOOKS (``Leases(sight=True)``) is watched. A lease on a
worker pool is held for a session and never read: nothing here applies to it.
A holder that knows it has nothing to read says so (``Lease.rest``).

The watch sleeps until the next bound any lease can cross (or the next
pressure reading), woken early when a lease is taken: no fixed tick.

Everything comes from ``brain_selection_policy.yaml`` (``leases``). A bound
that is missing or malformed is said once and that check is off: with no
valid ``no_progress_revoke_s`` nothing is ever revoked (warn only). A
registry with no rule is not preempted by display sleep and is not Tier 0.
Python 3.9+.
"""
from __future__ import annotations

import asyncio
import logging
import time
import weakref
from dataclasses import dataclass
from typing import Any, Dict, Optional, Set, Tuple

logger = logging.getLogger(__name__)

SECTION = "leases"
DISPLAY_SLEEP = "display_sleep"
MEMORY_PRESSURE = "memory_pressure"
_NS = 1_000_000_000


class LeaseRevokedError(RuntimeError):
    """A lease was taken back: its holder stopped reading, the screens went
    to sleep, or memory ran short. The holder's resource is not to be read."""


class LeaseHeldLong(Exception):
    """A lease held past ``long_hold_warn_s`` (still reading: never cut off)."""


class LeaseIdle(Exception):
    """A lease not read for ``no_progress_warn_s``."""


# ------------------------------------------------------------------ the policy

_SAID: Set[str] = set()


def _say_once(what: str, message: str) -> None:
    if what not in _SAID:
        _SAID.add(what)
        logger.warning("[Leases] %s", message)


def _section() -> Dict[str, Any]:
    try:
        from backend.core import policy_file
        found = policy_file.section(SECTION)
    except Exception as exc:  # noqa: BLE001 -- unreadable: every check is off, said
        _say_once("section", f"the policy's {SECTION} section cannot be read ({exc}): no lease is watched")
        return {}
    return found if isinstance(found, dict) else {}


def _positive(found: Dict[str, Any], where: str, key: str, otherwise: str) -> Optional[float]:
    value = found.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        _say_once(f"{where}.{key}", f"{SECTION}.{where}.{key} is not a positive number ({value!r}): {otherwise}")
        return None
    return float(value)


@dataclass(frozen=True)
class Bounds:
    """``leases.watch``: each None when not declared as a positive number."""
    long_hold_warn_s: Optional[float]
    no_progress_warn_s: Optional[float]
    no_progress_revoke_s: Optional[float]


def bounds() -> Bounds:
    found = _section().get("watch")
    found = found if isinstance(found, dict) else {}
    long_hold = _positive(found, "watch", "long_hold_warn_s", "a long hold is not said")
    warn = _positive(found, "watch", "no_progress_warn_s", "a hold that stopped reading is not said")
    revoke = _positive(found, "watch", "no_progress_revoke_s", "no lease is revoked")
    if revoke is not None and warn is not None and revoke <= warn:
        _say_once("watch.order", f"{SECTION}.watch.no_progress_revoke_s ({revoke:g}) is not past "
                                 f"no_progress_warn_s ({warn:g}): no lease is revoked")
        revoke = None
    return Bounds(long_hold, warn, revoke)


def pressure_rule() -> Optional[Tuple[int, float]]:
    """(the rank of ``leases.preempt.pressure_level``, ``pressure_check_s``);
    None (said) when either is not declared: pressure preempts nothing."""
    from backend.core.ouroboros.governance import memory_pressure_gate as mpg
    found = _section().get("preempt")
    found = found if isinstance(found, dict) else {}
    check_s = _positive(found, "preempt", "pressure_check_s", "memory pressure preempts no lease")
    try:
        rank = mpg._LEVEL_RANK[mpg.PressureLevel(found.get("pressure_level"))]
    except (ValueError, KeyError):
        _say_once("preempt.pressure_level", f"{SECTION}.preempt.pressure_level is not one of "
                  f"{[level.value for level in mpg.PressureLevel]} ({found.get('pressure_level')!r}): "
                  f"memory pressure preempts no lease")
        return None
    return None if check_s is None else (rank, check_s)


def memory_rank() -> Optional[int]:
    """The rank of the machine's MEMORY pressure now (``memory_pressure_gate``'s
    free-memory level: not its CPU, disk or process dimensions -- a busy CPU
    is no reason to stop a stream). None when the probe cannot say. Blocking:
    off the loop."""
    from backend.core.ouroboros.governance import memory_pressure_gate as mpg
    gate = mpg.get_default_gate()
    probe = gate.probe()
    if probe is None or not getattr(probe, "ok", False):
        return None
    return mpg._LEVEL_RANK[gate.level_for_free_pct(float(probe.free_pct))]


@dataclass(frozen=True)
class Rule:
    """``leases.registries.<name>``: preempted by display sleep; Tier 0 (never preempted)."""
    display_sleep: bool
    tier0: bool


def registry_rule(name: str) -> Rule:
    found = (_section().get("registries") or {}).get(name)
    if not isinstance(found, dict):
        _say_once(f"registries.{name}", f"{SECTION}.registries.{name} is not declared: "
                                        f"not preempted by display sleep, not Tier 0")
        return Rule(False, False)
    flags = []
    for key in ("display_sleep", "tier0"):
        value = found.get(key)
        if not isinstance(value, bool):
            _say_once(f"registries.{name}.{key}", f"{SECTION}.registries.{name}.{key} is not true or "
                                                  f"false ({value!r}): taken as false")
        flags.append(value is True)
    return Rule(*flags)


# ------------------------------------------------------------------ the user's command

def current_turn() -> Any:
    """The command of the user's this code runs for (its stop token), or None."""
    from backend.core.command_cancel import current_cancel
    return current_cancel()


def serving(lease: Any) -> bool:
    """Whether *lease* is read for a command that is still running. Work a
    command left behind (a watch) keeps its token, but the command has ended."""
    if lease.turn is None:
        return False
    from backend.core.command_cancel import get_cancellation_registry
    return get_cancellation_registry().is_running(lease.turn)


# ------------------------------------------------------------------ one registry's watch

async def _wait(event: asyncio.Event, timeout_s: float) -> None:
    """Until *event* is set or *timeout_s* passes. Not ``wait_for``: it can
    swallow a cancel that lands as the event is set, and the watch would
    outlive the loop that cancelled it."""
    waiter = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait({waiter}, timeout=max(0.0, timeout_s))
    finally:
        waiter.cancel()


def _note(exc: BaseException, site: str) -> None:
    from backend.core import recurring_failure
    recurring_failure.note(exc, site=site)


class LeaseWatch:
    """The watch of one registry (``leases.Leases``): its live leases, and why
    it is preempted. Every method runs on the registry's home loop."""

    def __init__(self, registry: Any) -> None:
        self._registry = registry
        self.live: Set[Any] = set()
        self.reasons: Set[str] = set()
        self._task: Optional["asyncio.Task[None]"] = None
        self._nudge: Optional[asyncio.Event] = None
        self._pressure_at = 0
        if registry.sight:
            _WATCHES.add(self)

    # -- what the registry asks -------------------------------------------------------------------

    def preempting(self) -> bool:
        return bool(self.reasons) and not registry_rule(self._registry.name).tier0

    def refusal(self) -> Optional[LeaseRevokedError]:
        """Why a new lease is refused now (None: it is not). Pressure read by
        a watch that has ended (its registry was stopped) is not known now:
        the watch that starts with this lease reads it again."""
        if self._task is None or self._task.done():
            self.reasons.discard(MEMORY_PRESSURE)
        if not self.preempting():
            return None
        return LeaseRevokedError(f"{self._registry.name}: no lease while {', '.join(sorted(self.reasons))}")

    def track(self, lease: Any) -> None:
        if self.preempting() and not self._spared(lease):  # its start ran as the preemption came
            lease._revoke(f"preempted: {', '.join(sorted(self.reasons))}")
            return
        self.live.add(lease)
        if self._task is None or self._task.done():
            self._nudge = asyncio.Event()
            self._task = self._registry._keep(self._run())
            _watch_display()
        elif self._nudge is not None:
            self._nudge.set()

    def gone(self, lease: Any) -> None:
        self.live.discard(lease)

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
        self._task = None
        self.live.clear()

    # -- the watching -----------------------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            wait_s = self._next_wake_s(time.monotonic_ns())
            if wait_s is None:
                return                                     # nothing held, nothing to read pressure for
            assert self._nudge is not None
            self._nudge.clear()
            await _wait(self._nudge, wait_s)
            try:
                self.check(time.monotonic_ns())
                await self._check_pressure()
            except Exception as exc:  # noqa: BLE001 -- the watch outlives one bad turn, said
                _note(exc, f"lease watch: {self._registry.name}")

    def _next_wake_s(self, now_ns: int) -> Optional[float]:
        b, rule = bounds(), (pressure_rule() if self._reads_pressure() else None)
        due = [self._next_bound_ns(lease, b, now_ns) for lease in list(self.live)]
        due_ns = [d for d in due if d is not None]
        if rule is not None:
            due_ns.append(self._pressure_at + int(rule[1] * _NS))
        return None if not due_ns else max(0, min(due_ns) - now_ns) / _NS

    def _reads_pressure(self) -> bool:
        """Memory is read while the registry holds anything, and while memory
        pressure is why it refuses leases (else it would refuse for ever)."""
        return bool(self.live) or bool(self._registry.held) or MEMORY_PRESSURE in self.reasons

    @staticmethod
    def _next_bound_ns(lease: Any, b: Bounds, now_ns: int) -> Optional[int]:
        """When *lease* next crosses a bound; one that rests is asked about again, never at once."""
        due = []
        if b.long_hold_warn_s is not None and "long_hold" not in lease.said:
            due.append(lease.acquired_mono_ns + int(b.long_hold_warn_s * _NS))
        read_at = now_ns if lease.resting else lease.last_activity_mono_ns
        if b.no_progress_warn_s is not None and "no_progress" not in lease.said:
            due.append(read_at + int(b.no_progress_warn_s * _NS))
        if b.no_progress_revoke_s is not None:
            due.append(read_at + int(b.no_progress_revoke_s * _NS))
        return min(due) if due else None

    def check(self, now_ns: int) -> None:
        """Every live lease against the bounds: said, and revoked past the last."""
        b = bounds()
        for lease in list(self.live):
            idle_s = 0.0 if lease.resting else (now_ns - lease.last_activity_mono_ns) / _NS
            age_s = (now_ns - lease.acquired_mono_ns) / _NS
            site = f"lease: {self._registry.name} {lease.key}"
            if b.no_progress_revoke_s is not None and idle_s >= b.no_progress_revoke_s:
                why = f"not read for {idle_s:.0f}s by {lease.holder}: revoked"
                _note(LeaseRevokedError(why), site)
                lease._revoke(why)
                continue
            if b.no_progress_warn_s is not None and idle_s >= b.no_progress_warn_s and "no_progress" not in lease.said:
                lease.said.add("no_progress")
                _note(LeaseIdle(f"not read for {idle_s:.0f}s by {lease.holder}"), site)
            if b.long_hold_warn_s is not None and age_s >= b.long_hold_warn_s and "long_hold" not in lease.said:
                lease.said.add("long_hold")
                _note(LeaseHeldLong(f"held {age_s:.0f}s by {lease.holder}, still reading"), site)

    # -- preemption -------------------------------------------------------------------------------

    async def _check_pressure(self) -> None:
        rule = pressure_rule() if self._reads_pressure() else None
        if rule is None or time.monotonic_ns() - self._pressure_at < int(rule[1] * _NS):
            return
        from backend.core.async_offload import call_off_loop
        self._pressure_at = time.monotonic_ns()
        rank = await call_off_loop(memory_rank)
        if rank is not None:
            self.set_reason(MEMORY_PRESSURE, rank >= rule[0])

    def set_reason(self, reason: str, on: bool) -> None:
        """*reason* to preempt begins (*on*) or ends. While it holds, every
        lease not spared is revoked -- said again at each pressure reading, so
        a look goes with its command -- and nothing lingers."""
        was = self.preempting()
        if on:
            self.reasons.add(reason)
        else:
            self.reasons.discard(reason)
        now = self.preempting()
        if now and not was:
            logger.warning("[Leases] %s preempted (%s): its resources stop now", self._registry.name, reason)
            self._registry._let_lingering_go()
        elif was and not now:
            logger.info("[Leases] %s no longer preempted: the next lease starts afresh", self._registry.name)
        for lease in list(self.live) if now else ():
            if not self._spared(lease):
                lease._revoke(f"preempted: {', '.join(sorted(self.reasons))}")

    def _spared(self, lease: Any) -> bool:
        """Memory pressure alone lets the look of a running command finish."""
        return self.reasons == {MEMORY_PRESSURE} and serving(lease)

    def screens(self, asleep: bool) -> None:
        """The screens went to sleep / woke (any thread)."""
        if registry_rule(self._registry.name).display_sleep:
            self._registry._from_anywhere(self.set_reason, DISPLAY_SLEEP, asleep)


# ------------------------------------------------------------------ display sleep, once per process

_WATCHES: "weakref.WeakSet[LeaseWatch]" = weakref.WeakSet()
_DISPLAY: Dict[str, Any] = {}


def _on_desktop(event: Any) -> None:
    from backend.core import desktop_watch
    if event.kind in (desktop_watch.SCREENS_SLEPT, desktop_watch.SCREENS_WOKE):
        screens(event.kind == desktop_watch.SCREENS_SLEPT)


def screens(asleep: bool) -> None:
    """Tell every registry's watch the screens slept / woke."""
    for watch in list(_WATCHES):
        watch.screens(asleep)


def _watch_display() -> None:
    """Subscribe to the desktop's sleep/wake once (macOS: the watcher's
    NSWorkspace notifications; elsewhere nothing says it). Screens already
    asleep when the first lease is watched count at once."""
    if "unsubscribe" in _DISPLAY:
        return
    try:
        from backend.core import desktop_watch
        watch = desktop_watch.get_desktop_watch()
        _DISPLAY["unsubscribe"] = watch.subscribe(_on_desktop)
        if watch.live and watch.state is not None and watch.state.screens_asleep:
            screens(True)
    except Exception as exc:  # noqa: BLE001 -- display sleep then preempts nothing, said
        _say_once("desktop_watch", f"the desktop's sleep/wake cannot be followed ({exc}): "
                                   f"display sleep preempts no lease")
        _DISPLAY["unsubscribe"] = lambda: None


def reset_for_tests() -> None:
    unsubscribe = _DISPLAY.pop("unsubscribe", None)
    if unsubscribe is not None:
        unsubscribe()
    _SAID.clear()


__all__ = ["Bounds", "LeaseHeldLong", "LeaseIdle", "LeaseRevokedError", "LeaseWatch", "Rule", "bounds", "current_turn",
           "memory_rank", "pressure_rule", "registry_rule", "reset_for_tests", "screens", "serving"]
