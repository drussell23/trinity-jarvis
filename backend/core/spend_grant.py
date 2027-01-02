"""The owner's yes to one job: that job alone may draw on the owner's reserve.

The engine's own work leaves the owner a part of every day
(``allowance.owner_direct_reserve_usd``). Asked, the owner may let one job use
it. The yes is a row in the spend ledger (:func:`give`), bound to the job it
was asked for, the amount quoted, a cap and an end:

    cap = the least of  quoted x drift_factor,  what is left of the operation's
          own ceiling,  of the reserve,  of the hour,  of the day,  of the month

so a job whose cost drifts past what was said stops again and is asked about
again. A call draws on the grant only when its own share would not pay
(:func:`covering`): a yes that comes after the day opened again costs the
reserve nothing. Every hard limit is still checked for every call, granted or not.

The same answer twice is one grant (its id is the question's). The rule is the
policy's (``allowance.grant``); without one that holds there are no grants.

Everything here runs inside a transaction of ``spend_ledger``.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

SCHEMA = ("CREATE TABLE IF NOT EXISTS grants (id TEXT PRIMARY KEY, job_id TEXT NOT NULL, quoted_usd REAL NOT NULL, "
          "cap_usd REAL NOT NULL, day TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL)")
_FIELDS = "id, job_id, quoted_usd, cap_usd, expires_at"
_SPENT = ("SELECT COALESCE(SUM(CASE WHEN h.state = 'held' THEN h.reserved_usd WHEN h.state = 'released' THEN 0 "
          "ELSE h.actual_usd END), 0) FROM holds h JOIN hold_frames f ON f.hold_id = h.id WHERE f.frame_id = ?")


class GrantRefused(ValueError):
    """The yes could not be used: why, in words. Nothing was granted."""


@dataclass(frozen=True)
class Rule:
    drift_factor: float
    ttl_s: float


@dataclass(frozen=True)
class Grant:
    grant_id: str
    job_id: str
    quoted_usd: float
    cap_usd: float
    expires_at: float


def rule() -> Optional[Rule]:
    """``allowance.grant``, or None when it does not hold."""
    from backend.core import policy_file
    try:
        raw = policy_file.section("allowance")["grant"]
        found = Rule(float(raw["drift_factor"]), float(raw["ttl_s"]))
        sound = math.isfinite(found.drift_factor) and found.drift_factor >= 1 and math.isfinite(found.ttl_s) and found.ttl_s > 0
        return found if sound else None
    except Exception:  # noqa: BLE001 -- no rule: no grants
        return None


def frame_of(grant_id: str) -> str:
    """The ledger frame every call drawn on the grant is counted in."""
    return f"grant:{grant_id}"


def spent(db: sqlite3.Connection, frame_id: str) -> float:
    """What the calls counted in *frame_id* have spent and hold."""
    return float(db.execute(_SPENT, (frame_id,)).fetchone()[0])


def promised(db: sqlite3.Connection, day: str, now: float) -> float:
    """What of *day*'s reserve is given out: an open grant's cap, an ended one's spending."""
    rows = db.execute("SELECT id, cap_usd, expires_at FROM grants WHERE day = ?", (day,)).fetchall()
    return math.fsum(cap if ends > now else spent(db, frame_of(name)) for name, cap, ends in rows)


def _same(db: sqlite3.Connection, grant_id: str, job_id: str) -> Optional[Grant]:
    row = db.execute(f"SELECT {_FIELDS} FROM grants WHERE id = ?", (grant_id,)).fetchone()
    if row is not None and row[1] != job_id:
        raise GrantRefused("that answer was for another job")
    return Grant(*row) if row is not None else None


def give(db: sqlite3.Connection, grant_id: str, job_id: str, quoted_usd: float, left: Mapping[str, float], *,
         how: Optional[Rule], day: str, now: float) -> Grant:
    """Write the grant (or find the one this answer already made). *left*: what remains under each hard limit."""
    before = _same(db, grant_id, job_id)
    if before is not None:
        return before
    if how is None:
        raise GrantRefused("the policy has no rule for grants that holds")
    if not math.isfinite(quoted_usd) or quoted_usd <= 0:
        raise GrantRefused("the quote is not an amount above 0")
    limit, least = min(left.items(), key=lambda one: one[1])
    if least < quoted_usd:
        raise GrantRefused(f"${max(0.0, least):.2f} is left of the {limit}; the job needs about ${quoted_usd:.2f}")
    made = Grant(grant_id, job_id, quoted_usd, min(quoted_usd * how.drift_factor, least), now + how.ttl_s)
    db.execute("INSERT INTO grants (id, job_id, quoted_usd, cap_usd, day, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (grant_id, job_id, quoted_usd, made.cap_usd, day, now, made.expires_at))
    return made


def covering(db: sqlite3.Connection, jobs: Sequence[str], usd: float, now: float) -> str:
    """The frame of the owner's open yes to one of *jobs* with room for *usd*, or "" (``spend_finish`` answers for its own)."""
    marks = ", ".join("?" * len(jobs))
    for name, cap in db.execute(f"SELECT id, cap_usd FROM grants WHERE expires_at > ? AND job_id IN ({marks}) AND id NOT LIKE 'finish:%' "
                                "ORDER BY created_at", (now, *jobs)).fetchall():
        if spent(db, frame_of(name)) + usd <= cap:
            return frame_of(name)
    return ""


def end(db: sqlite3.Connection, job_id: str, now: float) -> int:
    """End every open grant of *job_id* (it was dropped, or is done); how many there were."""
    return db.execute("UPDATE grants SET expires_at = ? WHERE job_id = ? AND expires_at > ?", (now, job_id, now)).rowcount


__all__ = ["Grant", "GrantRefused", "Rule", "SCHEMA", "covering", "end", "frame_of", "give", "promised", "rule", "spent"]
