"""The question to the owner when a job of the engine's own cannot be paid for from its share.

Asked, the owner may let that one job draw on the reserve (``spend_grant``),
leave it waiting, or drop it; no answer is the same as waiting. A question is
a row in the spend ledger, beside the grants, so that a yes and the grant it
makes are one transaction: neither is ever there without the other.

* **Ids** count up and are never given twice, a restart included
  (``AUTOINCREMENT``), so an old ``/budget yes 7`` can never mean another job.
* **One question per job.** Asked again at the same quote it is the same
  question; a dearer or cheaper quote is a new one, as a yes is to an amount.
* **An answer moves the state once** (:data:`FROM`, compare-and-swap). The
  same answer again changes nothing. A job left waiting can still be allowed
  or dropped later.

Everything here runs inside a transaction of ``spend_ledger``.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from typing import List, Mapping, Optional, Tuple

PENDING, APPROVED, WAITING, DROPPED, EXPIRED = "PENDING_APPROVAL", "APPROVED", "WAITING", "DROPPED", "EXPIRED"
#: The states each answer may be given in. EXPIRED: the job went on, or ended, without one.
FROM: Mapping[str, Tuple[str, ...]] = {APPROVED: (PENDING, WAITING), WAITING: (PENDING,), DROPPED: (PENDING, WAITING),
                                       EXPIRED: (PENDING, WAITING)}
SCHEMA = ("CREATE TABLE IF NOT EXISTS asks (id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, "
          "say TEXT NOT NULL, quoted_usd REAL NOT NULL, resume_at REAL, state TEXT NOT NULL, asked_at REAL NOT NULL, "
          "answered_at REAL)")
_FIELDS = "id, job_id, say, quoted_usd, resume_at, state, answered_at"


class NoSuchAsk(LookupError):
    """No question has that number."""


@dataclass(frozen=True)
class Ask:
    ask_id: int
    job_id: str
    say: str
    quoted_usd: float
    #: When the job can be paid for without a yes; None: waiting will not cover it.
    resume_at: Optional[float]
    state: str = PENDING
    answered_at: Optional[float] = None

    @property
    def grant_id(self) -> str:
        return f"ask-{self.ask_id}"


def max_pending() -> int:
    """How many questions may stand unanswered; 0 without a rule that holds: nothing is asked."""
    from backend.core import policy_file
    try:
        value = policy_file.section("allowance")["ask"]["max_pending_prompts"]
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
    except Exception:  # noqa: BLE001 -- no rule: no questions
        return 0


def standing(db: sqlite3.Connection, states: Tuple[str, ...] = (PENDING,)) -> List[Ask]:
    """The questions in one of *states*, oldest first."""
    marks = ", ".join("?" * len(states))
    return [Ask(*row) for row in db.execute(f"SELECT {_FIELDS} FROM asks WHERE state IN ({marks}) ORDER BY id", states)]


def _move(db: sqlite3.Connection, ask: Ask, to: str, now: float) -> bool:
    return db.execute("UPDATE asks SET state = ?, answered_at = ? WHERE id = ? AND state = ?",
                      (to, now, ask.ask_id, ask.state)).rowcount == 1


def put(db: sqlite3.Connection, ask: Ask, now: float, most: int) -> Optional[Ask]:
    """Ask *ask* (its id is not read): the new question, or None when the job's
    own stands already or *most* others do."""
    for before in standing(db, (PENDING, WAITING)):
        if before.job_id == ask.job_id:
            if math.isclose(before.quoted_usd, ask.quoted_usd):
                db.execute("UPDATE asks SET resume_at = ? WHERE id = ?", (ask.resume_at, before.ask_id))
                return None
            _move(db, before, EXPIRED, now)
    if len(standing(db)) >= most:
        return None
    made = db.execute("INSERT INTO asks (job_id, say, quoted_usd, resume_at, state, asked_at) VALUES (?, ?, ?, ?, ?, ?)",
                      (ask.job_id, ask.say, ask.quoted_usd, ask.resume_at, PENDING, now)).lastrowid
    return Ask(int(made), ask.job_id, ask.say, ask.quoted_usd, ask.resume_at)


def answer(db: sqlite3.Connection, ask_id: int, to: str, now: float) -> Tuple[Ask, bool]:
    """Move question *ask_id* to *to*: it as it stood before, and whether it moved."""
    row = db.execute(f"SELECT {_FIELDS} FROM asks WHERE id = ?", (ask_id,)).fetchone()
    if row is None:
        raise NoSuchAsk(ask_id)
    ask = Ask(*row)
    return ask, ask.state in FROM[to] and _move(db, ask, to, now)


def expire(db: sqlite3.Connection, job_id: str, now: float) -> int:
    """*job_id* went on, or ended: its question needs no answer. How many it was."""
    return sum(_move(db, ask, EXPIRED, now) for ask in standing(db, FROM[EXPIRED]) if ask.job_id == job_id)


__all__ = ["APPROVED", "Ask", "DROPPED", "EXPIRED", "FROM", "NoSuchAsk", "PENDING", "SCHEMA", "WAITING", "answer", "expire",
           "max_pending", "put", "standing"]
