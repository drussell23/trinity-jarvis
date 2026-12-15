"""hedge -- the primary asked first; the second asked too when the primary fails, or is slower
than the tail of its own latency (a P-squared quantile, ``sense_baseline.P2Quantile``, learned
from its answers); the first good answer wins and the other is cancelled.

Until the primary has answered ``min_samples`` times its tail is not known, and ``cold_hedge_s``
stands in for it. Each answer the primary gives (in time or not) teaches its tail, so the hedge
follows the primary as it speeds up or slows down. Times are the caller's (``clock``).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping, Optional, Tuple

from backend.core.ouroboros.governance.sense_baseline import P2Quantile

from . import policy

PART = "hedge"
#: Outcomes that are an answer's time running out, not a refusal: learned as censored times.
CENSORED = ("timeout", "stall")
Ask = Callable[[], Awaitable[Any]]


@dataclass(frozen=True)
class Settings:
    quantile: float
    min_samples: int
    cold_hedge_s: float


def settings(given: Optional[Mapping[str, Any]] = None) -> Settings:
    found = policy.numbers(PART, ("quantile", "cold_hedge_s"), ("min_samples",), given=given)
    if not 0 < found["quantile"] < 1 or found["min_samples"] < 5 or found["cold_hedge_s"] <= 0:
        raise policy.refuse(PART, "quantile in (0, 1), min_samples >= 5, cold_hedge_s > 0")
    return Settings(**found)


def good(answer: Any) -> bool:
    return answer is not None and bool(getattr(answer, "ok", False))


class Hedge:
    def __init__(self, bounds: Settings, clock: Callable[[], float]) -> None:
        self._s = bounds
        self._clock = clock
        self.tail = P2Quantile(bounds.quantile)
        self.hedged = 0

    def after_s(self) -> float:
        """How long the primary is given before the second is asked too."""
        value = self.tail.value()
        return self._s.cold_hedge_s if self.tail.count < self._s.min_samples or value is None else value

    async def ask(self, primary: Ask, second: Ask) -> Tuple[Any, str]:
        """``(answer, "primary" | "second")``: the first good answer, or the last one heard."""
        started, ended = self._clock(), []
        first = asyncio.ensure_future(primary())
        first.add_done_callback(lambda _task: ended.append(self._clock()))
        flights = {first: "primary"}
        try:
            done, _ = await asyncio.wait({first}, timeout=self.after_s())
            if not done or not good(_answer(first)):
                self.hedged += 1
                flights[asyncio.ensure_future(second())] = "second"
            return await _first_good(flights)
        finally:
            self._learn(first, started, ended)
            for flight in flights:
                flight.cancel()

    def _learn(self, first: "asyncio.Future[Any]", started: float, ended: list) -> None:
        """The primary's time, right-censored where it never answered: to its good answer; to now
        when it was still asking (cut off by the second); to its end when it ran out of time (its
        policy's ``answer_timeout_s`` bounds that wait) -- so a slow spell is never missing from
        the tail. A refusal (a switch, a key, a 4xx) says nothing of how long an answer takes,
        and is not learned."""
        if not first.done():
            self.tail.add(self._clock() - started)
            return
        answer = _answer(first)
        if good(answer) or getattr(answer, "outcome", "") in CENSORED:
            self.tail.add((ended[0] if ended else self._clock()) - started)


def _answer(task: "asyncio.Future[Any]") -> Any:
    """A finished task's answer; None when it raised or was cancelled."""
    if task.cancelled() or task.exception() is not None:
        return None
    return task.result()


async def _first_good(flights: dict) -> Tuple[Any, str]:
    pending, last = set(flights), (None, "primary")
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            answer = _answer(task)
            if answer is not None and (last[0] is None or not good(last[0])):
                last = (answer, flights[task])
            if good(answer):
                return answer, flights[task]
    return last


__all__ = ["CENSORED", "Hedge", "Settings", "good", "settings"]
