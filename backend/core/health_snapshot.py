"""health_snapshot -- one statement of JARVIS's health, read by everything that shows it.

The startup report's header ("HEALTHY" / "DEGRADED") was worked out from the
problems logged during the boot; the pre-flight checklist worked out its own
verdict from what it exercised. Nothing joined them: on 2026-12-27 the box
said HEALTHY above a checklist that said the voice was not working.

Here is the one statement. Whoever learns something publishes it
(:func:`issues` -- the boot's problem counts; :func:`checked` -- a checklist
report; :func:`amended` -- one checklist item found again, e.g. the voice
once the audio service says it can speak), and every surface renders
:func:`current`. The header's word is :attr:`HealthSnapshot.level`, worked
out in one place from both, so the two cannot disagree.

A snapshot is immutable and replaced whole; listeners (:func:`subscribe`)
are told of each new one. Standard library only. NEVER raises.
"""
from __future__ import annotations

import dataclasses
import logging
import threading
from typing import Any, Callable, List, Optional, Tuple

logger = logging.getLogger(__name__)

CRITICAL, DEGRADED, WARNINGS, HEALTHY = "critical", "degraded", "warnings", "healthy"
#: Worst first.
LEVELS = (CRITICAL, DEGRADED, WARNINGS, HEALTHY)
#: Checklist item statuses (``flight_check.Status`` values) that mean "does not work" / "works in part".
_NOT_WORKING, _IN_PART = "no_go", "limited"


def _status(result: Any) -> str:
    return str(getattr(getattr(result.outcome, "status", ""), "value", getattr(result.outcome, "status", "")))


@dataclasses.dataclass(frozen=True)
class HealthSnapshot:
    """What is known of JARVIS's health at one moment."""
    critical: int = 0
    errors: int = 0
    warnings: int = 0
    #: The checklist's report (``flight_check.Report``), or None when none has run.
    report: Optional[Any] = None
    #: Counts every publication: a reader can tell a newer snapshot from an older one.
    seq: int = 0

    def _statuses(self) -> List[str]:
        return [_status(r) for r in getattr(self.report, "results", ())]

    @property
    def checklist(self) -> str:
        """The checklist's verdict ("ready" / "limited" / "not_ready"), "" when none has run."""
        return str(getattr(self.report, "verdict", "")) if self.report is not None else ""

    @property
    def not_passed(self) -> Tuple[str, ...]:
        """Titles of the checklist items that did not pass."""
        return tuple(r.item.title for r in getattr(self.report, "results", ()) if not r.ok)

    @property
    def level(self) -> str:
        """The one word for the header: the worse of what the boot logged
        and what the checklist found. An item that does not work degrades
        JARVIS whether or not the boot may go on without it."""
        statuses = self._statuses()
        if self.critical > 0:
            return CRITICAL
        if self.errors > 0 or _NOT_WORKING in statuses or self.checklist == "not_ready":
            return DEGRADED
        if self.warnings > 0 or _IN_PART in statuses:
            return WARNINGS
        return HEALTHY

    def summary(self) -> str:
        """Why the level is what it is, in one line ("" when healthy)."""
        parts = [f"{count} {name}" for count, name in ((self.critical, "critical"), (self.errors, "errors"),
                                                        (self.warnings, "warnings")) if count]
        if self.not_passed:
            parts.append(f"checklist {self.checklist.replace('_', ' ')}: {', '.join(self.not_passed)}")
        return "; ".join(parts)


_lock = threading.Lock()
_current = HealthSnapshot()
_listeners: List[Callable[[HealthSnapshot], None]] = []


def current() -> HealthSnapshot:
    """The statement as it stands."""
    with _lock:
        return _current


def _publish(**changes: Any) -> HealthSnapshot:
    global _current  # noqa: PLW0603
    with _lock:
        _current = dataclasses.replace(_current, seq=_current.seq + 1, **changes)
        snapshot, told = _current, list(_listeners)
    for listener in told:
        try:
            listener(snapshot)
        except Exception:  # noqa: BLE001 -- one surface failing never hides health from the others
            logger.debug("[Health] a listener failed", exc_info=True)
    return snapshot


def issues(critical: int, errors: int, warnings: int) -> HealthSnapshot:
    """The boot's problem counts, as its collector has them now."""
    return _publish(critical=max(0, int(critical)), errors=max(0, int(errors)), warnings=max(0, int(warnings)))


def checked(report: Any) -> HealthSnapshot:
    """A checklist report (None: no checklist ran, nothing is claimed from one)."""
    return _publish(report=report)


def amended(key: str, outcome: Any, elapsed_s: float = 0.0) -> Optional[HealthSnapshot]:
    """One checklist item was exercised again and found *outcome*: the
    report is replaced by one that says so. None (nothing changed) when no
    report holds an item *key*."""
    report = current().report
    results = tuple(getattr(report, "results", ()))
    if not any(r.item.key == key for r in results):
        return None
    again = tuple(dataclasses.replace(r, outcome=outcome, elapsed_s=elapsed_s) if r.item.key == key else r
                  for r in results)
    return _publish(report=dataclasses.replace(report, results=again))


def subscribe(listener: Callable[[HealthSnapshot], None]) -> Callable[[], None]:
    """Tell *listener* of every snapshot from now on; returns what stops that."""
    with _lock:
        _listeners.append(listener)

    def stop() -> None:
        with _lock:
            if listener in _listeners:
                _listeners.remove(listener)
    return stop


def reset_for_tests() -> None:
    global _current  # noqa: PLW0603
    with _lock:
        _current = HealthSnapshot()
        _listeners.clear()


__all__ = ["CRITICAL", "DEGRADED", "HEALTHY", "HealthSnapshot", "LEVELS", "WARNINGS", "amended", "checked",
           "current", "issues", "reset_for_tests", "subscribe"]
