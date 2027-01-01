"""Finishing money: a little more for a job that is getting closer (operator, 2026-12-31).

A job of the engine's own that its share of the day, or its own ceiling, stops may
go on for ``allowance.finish.extra_usd`` more, once, without the owner being asked --
while its caller says it is finishing (``TaskCaps.finishing``; the engine decides that in
``governance.finishing_money``). It is a grant (``spend_grant``) nobody had to answer:

* one row per job, so it is given once, and never again on another day;
* it comes out of the owner's reserve, beside every yes, and ends with the day;
* a call draws on it only when the job's own money would not pay, and is counted in
  its frame, so all such calls of the job together stay inside it;
* the day, the hour, the month, a provider's cap and the number of calls are not lifted.

A figure that does not hold gives nothing. Everything here runs inside a
transaction of ``spend_ledger``.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import math
import sqlite3
from typing import Any, Optional, Sequence, Tuple

from backend.core import spend_grant

PREFIX = "finish:"


def grant_id(job_id: str) -> str:
    return f"{PREFIX}{job_id}"


def extra_usd(allowed: Any) -> float:
    """The policy's figure, or 0: inside the owner's reserve, and with one job's ceiling inside an hour."""
    from backend.core import policy_file
    try:
        value = policy_file.section("allowance")["finish"]["extra_usd"]
    except Exception:  # noqa: BLE001 -- no rule: no extra
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return 0.0
    inside = value <= allowed.owner_direct_reserve_usd and allowed.per_op_usd + value <= allowed.per_hour_usd
    return float(value) if inside else 0.0


def _job(frames: Sequence[Any]) -> str:
    return next((frame.task_id for frame in frames if frame.finishing), "")


def _given(db: sqlite3.Connection, job_id: str) -> Optional[Tuple[float, float]]:
    """``(cap, end)`` of what the job was given already."""
    return db.execute("SELECT cap_usd, expires_at FROM grants WHERE id = ?", (grant_id(job_id),)).fetchone()


def _cap(db: sqlite3.Connection, allowed: Any, job_id: str, day: str, now: float) -> float:
    given = _given(db, job_id)
    if given is not None:
        return given[0] if given[1] > now else 0.0
    return min(extra_usd(allowed), allowed.owner_direct_reserve_usd - spend_grant.promised(db, day, now))


def covering(db: sqlite3.Connection, allowed: Any, frames: Sequence[Any], usd: float, day: str, now: float) -> str:
    """The frame of the finishing money a call of *usd* may draw on, or "". Writes nothing (:func:`take`)."""
    job_id = _job(frames)
    if not job_id:
        return ""
    frame = spend_grant.frame_of(grant_id(job_id))
    left = _cap(db, allowed, job_id, day, now) - spend_grant.spent(db, frame)
    return frame if usd <= left + 1e-9 else ""


def take(db: sqlite3.Connection, allowed: Any, frames: Sequence[Any], usd: float, *, day: str, now: float, ends: float) -> float:
    """The call goes through: give the job its extra if this is its first. What was given now, else 0."""
    job_id = _job(frames)
    if _given(db, job_id) is not None:
        return 0.0
    cap = _cap(db, allowed, job_id, day, now)
    db.execute("INSERT INTO grants (id, job_id, quoted_usd, cap_usd, day, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (grant_id(job_id), job_id, usd, cap, day, now, ends))
    return cap


def used_on(db: sqlite3.Connection, day: str) -> Tuple[int, float]:
    """``(jobs, usd)``: who was given it on *day*, and what they spent and hold of it."""
    names = [name for (name,) in db.execute("SELECT id FROM grants WHERE day = ? AND id LIKE ?", (day, PREFIX + "%"))]
    return len(names), math.fsum(spend_grant.spent(db, spend_grant.frame_of(name)) for name in names)


__all__ = ["PREFIX", "covering", "extra_usd", "grant_id", "take", "used_on"]
