"""Fail-loud health of the search backends.

A search backend that scrapes a page (DuckDuckGo's HTML) breaks silently
when the page changes: it returns no results, which reads exactly like "the
web knows nothing". This canary makes that visible. A backend whose answer
did not parse, or that rate-limited, is ``degraded`` with that reason, shown
in ``/senses``, and RESTED: it is not asked again until the backoff
``loop_guard`` gives its site (``web_research.<backend>``) has passed, so a
broken scraper is not hammered. The next answer that parses clears it.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from backend.core.loop_guard import Pacer

PARSE_FAILED = "parse_failed"
RATE_LIMITED = "rate_limited"
UNREACHABLE = "unreachable"
REASONS = (PARSE_FAILED, RATE_LIMITED, UNREACHABLE)


class BackendFailure(Exception):
    """A backend answered in a way research cannot use, and why."""

    def __init__(self, reason: str, detail: str) -> None:
        if reason not in REASONS:
            raise ValueError(f"unknown canary reason {reason!r}")
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail = reason, detail


@dataclass
class _Health:
    pacer: Pacer
    reason: str = ""
    resting_until: float = 0.0
    detail: str = ""


class Canary:
    """Per-backend health (module docstring). *clock* is for tests."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, fallback_s: float = 60.0) -> None:
        self._clock, self._fallback_s = clock, fallback_s
        self._lock = threading.Lock()
        self._health: Dict[str, _Health] = {}

    def _of(self, backend: str) -> _Health:
        if backend not in self._health:
            self._health[backend] = _Health(Pacer(f"web_research.{backend}", fallback_s=self._fallback_s))
        return self._health[backend]

    def usable(self, backend: str) -> bool:
        """False while *backend* rests after a failure."""
        with self._lock:
            return self._clock() >= self._of(backend).resting_until

    def failed(self, backend: str, failure: BackendFailure) -> float:
        """Mark *backend* degraded and rest it; the rest in seconds."""
        with self._lock:
            health = self._of(backend)
            rest = health.pacer.backoff(failure)
            health.reason, health.detail = failure.reason, failure.detail
            health.resting_until = self._clock() + rest
            return rest

    def answered(self, backend: str) -> None:
        """*backend* gave an answer that parsed: healthy again."""
        with self._lock:
            health = self._of(backend)
            health.pacer.recovered()
            health.reason, health.detail, health.resting_until = "", "", 0.0

    def state(self, backend: str) -> str:
        """``ok`` or ``degraded (<reason>)``."""
        with self._lock:
            reason = self._of(backend).reason
        return f"degraded ({reason})" if reason else "ok"

    def lines(self, backends: List[str]) -> List[str]:
        """One line per backend, for ``/senses``."""
        now, out = self._clock(), []
        for backend in backends:
            with self._lock:
                health = self._of(backend)
                rest = max(0.0, health.resting_until - now)
            words = self.state(backend)
            if rest > 0:
                words += f", resting {rest:.0f} s"
            out.append(f"web research · {backend}: {words}" + (f" — {health.detail}" if health.detail else ""))
        return out


_CANARY: Optional[Canary] = None
_CANARY_LOCK = threading.Lock()


def canary() -> Canary:
    """This process's canary."""
    global _CANARY
    with _CANARY_LOCK:
        if _CANARY is None:
            _CANARY = Canary()
        return _CANARY


def reset_for_tests() -> None:
    global _CANARY
    with _CANARY_LOCK:
        _CANARY = None


__all__ = ["BackendFailure", "Canary", "PARSE_FAILED", "RATE_LIMITED", "REASONS", "UNREACHABLE", "canary",
           "reset_for_tests"]
