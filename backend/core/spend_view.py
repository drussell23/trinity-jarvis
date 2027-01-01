"""What has been spent against the operator's allowance, for a person to read.

The figures are the policy's (``spend_allowance``) and the spend ledger's own
(``spend_ledger``), read through a read-only connection: showing them lapses,
holds and writes nothing, and works from any process. What a call in flight
holds counts at its hold, as it does when the next call is checked, so the
view never says there is room the ledger would refuse.

:func:`read` BLOCKS and never raises: None when either cannot be read -- no
figure is invented. :class:`Watch` keeps one reading for ``cockpit.budget.read_s``.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, List, Optional, Tuple

logger = logging.getLogger("JARVIS.SpendView")

#: The pool whose work is the engine's own (``spend_pools``).
ENGINE_JOB = "ouroboros"


@dataclass(frozen=True)
class Reading:
    allowed: Any                       # spend_allowance.Allowance
    used: Any                          # spend_allowance.Used
    engine_usd: float                  # the engine's own work today
    engine_limit_usd: float            # the most it may use of a day
    new_day_at: float                  # when the next budget day starts
    finishing: Tuple[int, float] = (0, 0.0)   # jobs that used finishing money today, and how much (spend_finish)

    @property
    def engine_left_usd(self) -> float:
        """What the engine's own work may still use today: its share, and never
        the part of the whole day kept for the owner."""
        a = self.allowed
        return max(0.0, min(self.engine_limit_usd - self.engine_usd,
                            a.per_day_usd - a.owner_direct_reserve_usd - self.used.day_usd))


def _engine(db: Optional[sqlite3.Connection], day: str, allowed: Any) -> Tuple[float, float]:
    """What the engine's own pool used on *day*, and the most it may (*db* None: no ledger yet)."""
    from backend.core import spend_ledger as sl, spend_pools
    pool = spend_pools.pool_of(ENGINE_JOB)
    most = allowed.per_day_usd - allowed.owner_direct_reserve_usd
    if pool is None:
        return 0.0, most
    spent = sl.pool_spent(db, pool.jobs, day) if db is not None else 0.0
    return spent, most if pool.daily_cap_usd is None else min(most, pool.daily_cap_usd)


def read(now: Optional[float] = None) -> Optional[Reading]:
    """The allowance and what is used of it now; None when it cannot be read."""
    from backend.core import spend_allowance as sa, spend_finish, spend_ledger as sl
    at = time.time() if now is None else float(now)
    try:
        allowed, path = sa.current(), sl.ledger_path()
        if allowed is None:
            return None
        if not path.exists():                                        # nothing was ever spent
            return Reading(allowed, sa.Used(0.0, 0.0, 0.0), 0.0, _engine(None, "", allowed)[1], sl.next_day_at(at))
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=sl.busy_timeout_s())
        try:
            day = sl.budget_day(at)
            used = sa.used(db, day, at, held=sl.HELD, counted=(sl.SETTLED, sl.LAPSED))
            engine, limit = _engine(db, day, allowed)
            finishing = spend_finish.used_on(db, day)
        finally:
            db.close()
        return Reading(allowed, used, engine, limit, sl.next_day_at(at), finishing)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[SpendView] not read: %s: %s", type(exc).__name__, exc)
        return None


def questions(states: Tuple[str, ...]) -> List[Any]:
    """The questions to the owner in one of *states* (``spend_ask.Ask``), oldest
    first; none when there is no ledger, or it cannot be read. BLOCKS; NEVER raises."""
    from backend.core import spend_ask, spend_ledger as sl
    try:
        path = sl.ledger_path()
        if not path.exists():
            return []
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=sl.busy_timeout_s())
        try:
            return spend_ask.standing(db, states)
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[SpendView] questions not read: %s: %s", type(exc).__name__, exc)
        return []


def clock_time(at: float) -> str:
    """*at* on a 12-hour clock in the budget's own zone (``12:00 AM PST``)."""
    from backend.core import spend_ledger as sl
    return datetime.fromtimestamp(at, sl.budget_zone()).strftime("%I:%M %p %Z").lstrip("0")


def lines(found: Reading) -> List[str]:
    """The allowance as ``/budget`` lists it: spent (with what is held) of each limit."""
    a, u = found.allowed, found.used
    rows = [("today", u.day_usd, a.per_day_usd, "every provider"),
            ("last hour", u.hour_usd, a.per_hour_usd, ""),
            ("this month", u.month_usd, a.month_hard_usd, f"you are told at ${a.month_soft_usd:.2f}"),
            ("O+V's own work", found.engine_usd, found.engine_limit_usd,
             f"today; ${a.owner_direct_reserve_usd:.2f} a day is kept for you")]
    out = [f"{name:<15} ${spent:.2f} of ${limit:.2f}" + (f"  ({note})" if note else "") for name, spent, limit, note in rows]
    from backend.core import spend_finish
    jobs, usd = found.finishing
    if jobs:
        out.append(f"{'finishing money':<15} ${usd:.2f} by {jobs} job{'s' if jobs != 1 else ''}  (today, of your reserve)")
    extra = spend_finish.extra_usd(a)
    more = f", ${extra:.2f} more once if it is getting closer" if extra else ""
    return out + [f"{'one operation':<15} at most ${a.per_op_usd:.2f}{more}", f"a new day starts at {clock_time(found.new_day_at)}"]


class Watch:
    """One reading, taken again once it is *every_s* old."""

    def __init__(self, every_s: float, *, take: Callable[[], Optional[Reading]] = read,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._every, self._take, self._clock = every_s, take, clock
        self._at: Optional[float] = None
        self._found: Optional[Reading] = None

    def __call__(self) -> Optional[Reading]:
        now = self._clock()
        if self._at is None or now - self._at >= self._every:
            self._found, self._at = self._take(), now
        return self._found


__all__ = ["ENGINE_JOB", "Reading", "Watch", "clock_time", "lines", "questions", "read"]
