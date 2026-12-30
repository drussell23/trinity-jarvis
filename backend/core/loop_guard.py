"""loop_guard -- a recurring loop can never spin.

A periodic loop that works out its next wait before sleeping spins when that
work fails and the loop goes straight round again: ``_health_probe_loop``
retried a raising interval at full rate, never yielding the event loop, and a
computed ``0`` did the same through ``asyncio.sleep(0)``. Every such loop
now paces itself through one :class:`Pacer`::

    pacer = loop_guard.Pacer("governed_loop.health_probe", fallback_s=base)
    while True:
        try:
            await pacer.sleep(compute_interval)
            ...one tick...
        except Exception as exc:
            await pacer.failed(exc)

:meth:`Pacer.sleep` ALWAYS awaits a positive, finite wait:

* a valid interval is clamped to ``[floor, max_interval_s]`` (the floor is the
  site's own ``min_interval_s`` entry, never below ``min_yield_s``), and a
  streak of failures ends;
* an interval computation that raises, or a value that is not a positive
  finite number (``None``, ``NaN``, ``inf``, ``<= 0``, a bool), is a failure:
  said through ``recurring_failure`` (kernel audit K6: WARNING, rate-limited
  per loop and error type) and waited out with exponential, jittered backoff
  in ``[min_yield_s, error_backoff_max_s]``.

Cancellation is never a failure: ``asyncio.CancelledError`` always propagates.

Bounds live in ``brain_selection_policy.yaml`` (``loop_guard``) and are read
each tick, so an edit applies at once. Without a policy that holds, the
loop waits its own *fallback_s* (its configured base interval) whenever its
computation fails; when that is not a positive finite number either, the loop
ends with :class:`LoopGuardUnavailable` -- loudly, never spinning.
"""
from __future__ import annotations

import asyncio
import inspect
import math
import random
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional, Union

from backend.core import recurring_failure

SECTION = "loop_guard"
_NUMBERS = ("min_yield_s", "max_interval_s", "error_backoff_base_s", "error_backoff_max_s", "jitter_ratio")
_MAX_DOUBLINGS = 64

Compute = Callable[[], Union[Any, Awaitable[Any]]]


class LoopIntervalError(ValueError):
    """A loop computed a wait that is not a positive finite number."""


class LoopGuardUnavailable(RuntimeError):
    """No policy holds and the loop's own fallback is not a usable wait."""


@dataclass(frozen=True)
class Policy:
    """The policy's ``loop_guard`` section, validated."""
    min_yield_s: float
    max_interval_s: float
    error_backoff_base_s: float
    error_backoff_max_s: float
    jitter_ratio: float
    floors: Dict[str, float] = field(default_factory=dict)

    def floor(self, site: str) -> float:
        """The shortest wait *site* may take."""
        return max(self.min_yield_s, self.floors.get(site, self.min_yield_s))


def usable(value: Any) -> bool:
    """Whether *value* is a wait: a positive finite number, not a bool."""
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value) and value > 0)


def _number(raw: Dict[str, Any], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"loop_guard.{key} is not a finite number: {value!r}")
    return float(value)


def parse(raw: Any) -> Policy:
    """*raw* as a policy; ValueError naming what does not hold."""
    if not isinstance(raw, dict):
        raise ValueError("loop_guard is not a mapping")
    floors_raw = raw.get("min_interval_s") or {}
    if not isinstance(floors_raw, dict):
        raise ValueError("loop_guard.min_interval_s is not a mapping of loop to seconds")
    found = Policy(**{key: _number(raw, key) for key in _NUMBERS},
                   floors={str(site): _number(floors_raw, site) for site in floors_raw})
    holds = (0 < found.min_yield_s <= found.error_backoff_base_s <= found.error_backoff_max_s
             and found.min_yield_s <= found.max_interval_s and 0 <= found.jitter_ratio < 1
             and all(found.min_yield_s <= f <= found.max_interval_s for f in found.floors.values()))
    if not holds:
        raise ValueError(f"loop_guard bounds do not hold: {found}")
    return found


def policy() -> Optional[Policy]:
    """The policy now; None (said, rate-limited) when it does not hold."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001 -- the loop still yields (see module docstring)
        recurring_failure.note(exc, site="loop_guard policy")
        return None


def bounded(site: str, value: Any) -> float:
    """The wait *site*'s pacer takes for a computed *value* under the policy
    now (raises :class:`LoopIntervalError` for a value that is not a wait) --
    for a caller that must know the wait before it is taken."""
    return _bound(site, value, policy())


def _bound(site: str, value: Any, found: Optional[Policy]) -> float:
    if not usable(value):
        raise LoopIntervalError(f"{site} computed the interval {value!r}")
    if found is None:
        return float(value)
    return min(found.max_interval_s, max(found.floor(site), float(value)))


class Pacer:
    """One recurring loop's pace: its wait each tick, its failure streak."""

    def __init__(self, site: str, *, fallback_s: float, rng: Optional[random.Random] = None) -> None:
        self.site = site
        self.fallback_s = fallback_s
        self.failures = 0
        self._rng = rng or random.Random()

    async def sleep(self, compute: Compute) -> float:
        """Wait the interval *compute* gives (module docstring); the wait taken."""
        wait = await self._next_wait(compute)
        await asyncio.sleep(wait)
        return wait

    async def failed(self, exc: BaseException) -> float:
        """For the loop's ``except``: say *exc*, back off; the wait taken."""
        wait = self.backoff(exc)
        await asyncio.sleep(wait)
        return wait

    def backoff(self, exc: BaseException) -> float:
        """Count and say *exc*; the wait before the next try, without
        waiting (for a caller that rests a resource instead of a loop)."""
        if isinstance(exc, asyncio.CancelledError):
            raise exc
        return self._after_failure(exc, policy())

    def recovered(self) -> None:
        """The thing paced worked again: the next failure starts the backoff over."""
        self.failures = 0

    async def _next_wait(self, compute: Compute) -> float:
        found = policy()
        try:
            value = compute()
            if inspect.isawaitable(value):
                value = await value
            wait = self._clamped(value, found)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- every failure backs off, never spins
            return self._after_failure(exc, found)
        self.failures = 0
        return wait

    def _clamped(self, value: Any, found: Optional[Policy]) -> float:
        return _bound(self.site, value, found)

    def _after_failure(self, exc: BaseException, found: Optional[Policy]) -> float:
        self.failures += 1
        recurring_failure.note(exc, site=self.site)
        if found is None:
            return self._fallback()
        doubled = found.error_backoff_base_s * 2.0 ** min(self.failures - 1, _MAX_DOUBLINGS)
        jittered = min(found.error_backoff_max_s, doubled) * (1 + found.jitter_ratio * self._rng.uniform(-1, 1))
        return min(found.error_backoff_max_s, max(found.min_yield_s, jittered))

    def _fallback(self) -> float:
        if not usable(self.fallback_s):
            raise LoopGuardUnavailable(f"{self.site}: no loop_guard policy holds and its fallback "
                                       f"{self.fallback_s!r} is not a wait")
        return float(self.fallback_s)


__all__ = ["LoopGuardUnavailable", "LoopIntervalError", "Pacer", "Policy", "SECTION", "bounded", "parse", "policy", "usable"]
