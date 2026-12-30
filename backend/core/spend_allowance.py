"""The operator's allowance: what may be spent in all, whoever spends it.

``spend_ledger`` holds every paid call of every JARVIS process against its
provider's cap for the day. Those caps are per provider, so two providers were
two days' money, and nothing watched the hour or the month. The policy's
``allowance`` section is the operator's own limit over all of them together
(North Star design 6, locked 2026-12-06), checked in the ledger's reserving
transaction (:func:`refusal`), so no two calls can both take the last of it:

* ``per_day_usd`` -- one budget day, every provider and every job;
* ``per_hour_usd`` -- any 60 minutes: a runaway is cut within the hour;
* ``per_month_usd`` -- one calendar month: past ``soft`` the owner is told
  (once a month per process), past ``hard`` nothing is sent;
* ``per_op_usd`` -- one operation of the self-development engine;
* ``owner_direct_reserve_usd`` -- the part of the day the engine's own work may
  never touch. Work a person asked for draws on the whole day.

The figures live in the policy file alone: none is written here. A section
that does not hold limits nothing, said once at error level: the providers'
own caps still stand, and a typing mistake does not silence a spoken turn.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import math
import sqlite3
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Set, Tuple

logger = logging.getLogger("JARVIS.SpendAllowance")

SECTION = "allowance"
WINDOW_S = 3600.0
DAY, HOUR, MONTH, OP = "day", "hour", "month", "op"

_said: Set[str] = set()


@dataclass(frozen=True)
class Allowance:
    per_day_usd: float
    per_hour_usd: float
    per_op_usd: float
    month_soft_usd: float
    month_hard_usd: float
    owner_direct_reserve_usd: float


@dataclass(frozen=True)
class Used:
    """Spent or held, over every provider."""

    day_usd: float
    hour_usd: float
    month_usd: float


def _usd(raw: Mapping[str, Any], name: str) -> float:
    value = raw[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} is an amount above 0")
    return float(value)


def parse(raw: Any) -> Allowance:
    """The section as :class:`Allowance`; raises when it does not hold."""
    month = raw["per_month_usd"]
    found = Allowance(_usd(raw, "per_day_usd"), _usd(raw, "per_hour_usd"), _usd(raw, "per_op_usd"),
                      _usd(month, "soft"), _usd(month, "hard"), _usd(raw, "owner_direct_reserve_usd"))
    if found.month_soft_usd > found.month_hard_usd:
        raise ValueError("per_month_usd: soft is not above hard")
    if found.owner_direct_reserve_usd >= found.per_day_usd:
        raise ValueError("owner_direct_reserve_usd is less than per_day_usd")
    return found


def current() -> Optional[Allowance]:
    """The operator's allowance, or None (said once) when the policy's does not hold."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001
        if "policy" not in _said:
            _said.add("policy")
            logger.error("[SpendAllowance] the policy's allowance does not hold (%s: %s): only each provider's "
                         "own daily cap limits spending", type(exc).__name__, exc)
        return None


def used(db: sqlite3.Connection, day: str, now: float, *, held: str, counted: Tuple[str, ...]) -> Used:
    """What the ledger *db* has spent and holds: on *day*, in its month, and in
    the hour before *now*. *held* / *counted*: the states of a hold that count
    at what it reserved / at what it cost."""
    marks = ", ".join("?" * len(counted))
    amount = f"CASE WHEN state = ? THEN reserved_usd WHEN state IN ({marks}) THEN actual_usd ELSE 0 END"
    row = db.execute(
        f"SELECT COALESCE(SUM(CASE WHEN day = ? THEN usd END), 0), COALESCE(SUM(CASE WHEN created_at > ? THEN usd END), 0), "
        f"COALESCE(SUM(CASE WHEN day >= ? THEN usd END), 0) FROM (SELECT day, created_at, {amount} AS usd FROM holds "
        "WHERE day >= ? OR created_at > ?)",
        (day, now - WINDOW_S, day[:8] + "01", held, *counted, day[:8] + "01", now - WINDOW_S)).fetchone()
    return Used(float(row[0]), float(row[1]), float(row[2]))


def refusal(allowed: Allowance, so_far: Used, usd: float) -> Tuple[str, float, float]:
    """``(envelope, used, limit)`` of the first envelope a call of *usd* would
    pass -- the longest first, as it is the last to open again -- or ``("", 0, 0)``."""
    for name, spent, limit in ((MONTH, so_far.month_usd, allowed.month_hard_usd), (DAY, so_far.day_usd, allowed.per_day_usd),
                               (HOUR, so_far.hour_usd, allowed.per_hour_usd)):
        if spent + usd > limit:
            return name, spent, limit
    return "", 0.0, 0.0


def tell_soft(allowed: Allowance, so_far: Used, day: str, tell: Optional[Callable[[str], None]] = None) -> bool:
    """Tell the owner, once a month in this process, that the month's spending
    is past its soft limit. Whether it was said now."""
    month = day[:7]
    if so_far.month_usd <= allowed.month_soft_usd or month in _said:
        return False
    _said.add(month)
    (tell or logger.warning)(f"[SpendAllowance] {month}: ${so_far.month_usd:.2f} spent or held, past the "
                             f"${allowed.month_soft_usd:.2f} you asked to be told at; paid calls stop at "
                             f"${allowed.month_hard_usd:.2f}")
    return True


def reset_for_tests() -> None:
    _said.clear()


__all__ = ["Allowance", "DAY", "HOUR", "MONTH", "OP", "SECTION", "Used", "WINDOW_S", "current", "parse", "refusal",
           "reset_for_tests", "tell_soft", "used"]
