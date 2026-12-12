"""
adaptive_poll - ask until the evidence is there, bounded; never a fixed sleep.

Readiness is judged on evidence (the operator's rule): a probe is asked again
and again -- the pauses between askings doubling from a first pause up to a
ceiling -- until it answers, or the budget is spent. The one loop the waits
for a window in sight (``desktop_open``), for BetterDisplay's CLI
(``system.phantom_hardware_manager``) and for an app to show what the hands
just did (``app_hands``) all run on -- and, in a process with no event loop
(the CGEvent worker), :func:`until_sync` on the same schedule.

A wait is never an effect, so it stops with the command it waits for
(``command_cancel``): a "cancel" is checked before every asking and cuts a
pause off where it sleeps, raising ``CommandInterrupted`` -- the readiness
of an app being opened, or a window being placed, no longer outlives the
command that asked for it by its whole budget (2026-11-25 plan, #4). Outside
a command it waits exactly as before.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Awaitable, Callable, Dict, Iterator, Optional, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: A pause is never shorter than this: a first pause of 0 would never grow,
#: and the loop would spin.
_MIN_PAUSE_S = 1e-3


def _pauses(budget_s: float, first_pause_s: float, max_pause_s: Optional[float]) -> Iterator[float]:
    """The pauses between askings: doubling from *first_pause_s* up to
    *max_pause_s* (default: a tenth of the budget, never less than the first
    pause)."""
    pause = max(float(first_pause_s), _MIN_PAUSE_S)
    ceiling = max(pause, float(max_pause_s) if max_pause_s is not None else float(budget_s) / 10)
    while True:
        yield pause
        pause = min(pause * 2, ceiling)


async def _pause(seconds: float, wake: Optional[asyncio.Event]) -> None:
    """Sleep *seconds* -- cut short when *wake* is set (then cleared, so the
    next pause waits for the next wake)."""
    if wake is None:
        await asyncio.sleep(seconds)
        return
    try:
        await asyncio.wait_for(wake.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass
    wake.clear()


async def until(probe: Callable[[], Awaitable[Optional[T]]], *, budget_s: float, first_pause_s: float,
                max_pause_s: Optional[float] = None, wake: Optional[asyncio.Event] = None) -> Optional[T]:
    """*probe* until it answers (a truthy value, returned) or *budget_s* is
    spent (None). It is asked at least once, at once; then after pauses that
    double from *first_pause_s* up to *max_pause_s* (default: a tenth of the
    budget, never less than the first pause), never sleeping past the end.
    *wake*: an event that something worth asking about happened (a Space
    changed): it ends the pause at once -- the event drives the asking, the
    pauses are only its backstop. Stopped with the command in this context
    (``CommandInterrupted``): a probe already asked finishes, and nothing is
    asked after the stop."""
    from backend.core import command_cancel

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(float(budget_s), 0.0)
    for pause in _pauses(budget_s, first_pause_s, max_pause_s):
        command_cancel.checkpoint()
        answer = await probe()
        if answer:
            return answer
        left = deadline - loop.time()
        if left <= 0:
            return None
        await command_cancel.race(_pause(min(pause, left), wake))
    return None


class Learned:
    """How long something has taken here before (seconds), kept as a running
    mean and deviation (Jacobson/Karels): :meth:`bound` is what it may be
    given next time -- the mean and four deviations -- so a wait is as long
    as the thing waited for has needed, not a number somebody chose."""

    __slots__ = ("mean", "deviation", "count")

    def __init__(self) -> None:
        self.mean, self.deviation, self.count = 0.0, 0.0, 0

    def observe(self, value: float) -> None:
        if self.count == 0:
            self.mean, self.deviation = value, value / 2.0
        else:
            self.deviation = 0.75 * self.deviation + 0.25 * abs(self.mean - value)
            self.mean = 0.875 * self.mean + 0.125 * value
        self.count += 1

    def bound(self) -> float:
        return self.mean + 4.0 * self.deviation

    def as_dict(self) -> Dict[str, float]:
        return {"mean": self.mean, "deviation": self.deviation, "count": self.count}

    @classmethod
    def from_dict(cls, raw: object) -> "Learned":
        """A Learned from :meth:`as_dict`; nothing learned from anything unreadable."""
        learned = cls()
        try:
            mean, deviation, count = float(raw["mean"]), float(raw["deviation"]), int(raw["count"])  # type: ignore[index]
        except (KeyError, TypeError, ValueError):
            return learned
        if count > 0 and mean >= 0 and deviation >= 0:
            learned.mean, learned.deviation, learned.count = mean, deviation, count
        return learned


class LearnedStore:
    """Learned bounds kept across runs, by key, in one JSON file (an atomic
    write, readable by this user only). Unreadable: nothing learned yet."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        try:
            raw = json.loads(path.read_text())
        except (OSError, ValueError):
            raw = {}
        self._learned: Dict[str, Learned] = {str(k): Learned.from_dict(v) for k, v in
                                             (raw.items() if isinstance(raw, dict) else ())}

    def get(self, key: str) -> Learned:
        """*key*'s learned bound (the same object each time: observe into it)."""
        with self._lock:
            return self._learned.setdefault(key, Learned())

    def save(self) -> None:
        with self._lock:
            data = {k: v.as_dict() for k, v in self._learned.items() if v.count}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
        except OSError as exc:
            logger.debug("[AdaptivePoll] what was learned could not be kept (%s): %s", self.path, exc)


def until_sync(probe: Callable[[], Optional[T]], *, budget_s: float, first_pause_s: float,
               max_pause_s: Optional[float] = None) -> Optional[T]:
    """:func:`until` for a caller with no event loop (it blocks its thread)."""
    deadline = time.monotonic() + max(float(budget_s), 0.0)
    for pause in _pauses(budget_s, first_pause_s, max_pause_s):
        answer = probe()
        if answer:
            return answer
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        time.sleep(min(pause, left))
    return None


__all__ = ["Learned", "LearnedStore", "until", "until_sync"]
