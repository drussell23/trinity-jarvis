"""``/budget yes|wait|drop <number>`` and ``/budget list`` -- the owner's answers.

A job of O+V's own that its share of the day cannot pay for asks
(``core.spend_ask``); this says the question and takes the answer. No answer
is the same as ``wait``. There is no ``no``: it could mean either of the two.

The answer is carried out by the process that holds the job
(``budget_desk.answer``). Here are only the words.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, List, Optional, Sequence

ANSWERS = {"yes": "APPROVED", "wait": "WAITING", "drop": "DROPPED"}
USAGE = ("usage: /budget yes <number> (this job may use your reserve) · /budget wait <number> (it keeps waiting, the same as no "
         "answer) · /budget drop <number> (it is cancelled) · /budget list")


@dataclass(frozen=True)
class Said:
    ok: bool
    text: str


def mine(line: str) -> bool:
    """Whether *line* is one of these (``/budget`` alone and ``/budget 2.50`` are not)."""
    words = str(line or "").split()
    return len(words) > 1 and words[0].lstrip("/") == "budget" and words[1].lower() in (*ANSWERS, "no", "list")


def _when(ask: Any) -> str:
    from backend.core import spend_ledger, spend_view
    if ask.resume_at is None:
        return "Waiting won't cover this job"
    day = datetime.fromtimestamp(ask.resume_at, spend_ledger.budget_zone())
    return f"It waits until {spend_view.clock_time(ask.resume_at)} on {day.strftime('%a, %b')} {day.day}"


def question(ask: Any) -> str:
    """One question, whole: what it is for, when it could go on unasked, and what each answer does."""
    from backend.core import spend_grant
    how = spend_grant.rule()
    most = f", at most ${ask.quoted_usd * how.drift_factor:.2f}" if how is not None else ""
    n = ask.ask_id
    return (f"Budget question #{n}: \"{ask.say or ask.job_id}\" needs about ${ask.quoted_usd:.2f}, more than O+V's share of today "
            f"has left. {_when(ask)}.\n"
            f"  /budget yes {n}   pay for it from your reserve (this job only{most})\n"
            f"  /budget wait {n}  keep it waiting (the same as no answer)\n"
            f"  /budget drop {n}  cancel it")


def listed(asks: Sequence[Any]) -> str:
    """Every open question: the unanswered whole, those left waiting in a line each."""
    from backend.core import spend_ask
    rows: List[str] = [question(ask) for ask in asks if ask.state == spend_ask.PENDING]
    rows += [f"#{ask.ask_id} \"{ask.say or ask.job_id}\" (about ${ask.quoted_usd:.2f}) waits, as you said. {_when(ask)}. "
             f"/budget yes {ask.ask_id} or /budget drop {ask.ask_id} still works."
             for ask in asks if ask.state == spend_ask.WAITING]
    return "\n".join(rows) or "/budget: no question is open"


def open_questions(waiting_too: bool = True) -> List[Any]:
    """The open questions, off the ledger's read-only view. BLOCKS; [] when it cannot be read."""
    from backend.core import spend_ask, spend_view
    return spend_view.questions((spend_ask.PENDING, spend_ask.WAITING) if waiting_too else (spend_ask.PENDING,))


def _stands(ask: Any) -> str:
    """Why an answer changed nothing."""
    n = ask.ask_id
    return {"APPROVED": f"#{n} already has your yes; nothing changed. /cancel stops the job.",
            "WAITING": f"#{n} waits already; nothing changed.",
            "DROPPED": f"#{n} was dropped already; nothing changed.",
            "EXPIRED": f"#{n} needs no answer any more: the job went on or ended without one. Your reserve was not used."}[ask.state]


def _done(ask: Any, grant: Any, now: Optional[float]) -> str:
    n, what = ask.ask_id, f"\"{ask.say or ask.job_id}\""
    if grant is not None:
        hours = max(0.0, grant.expires_at - (time.time() if now is None else now)) / 3600.0
        return (f"#{n}: yes. {what} goes next and may use up to ${grant.cap_usd:.2f} of your reserve within {hours:.0f}h; "
                "past that it asks again.")
    return ""


async def dispatch(line: str, now: Optional[float] = None) -> Said:
    """Carry out *line* (:func:`mine`). NEVER raises but CancelledError."""
    from backend.core import spend_ask, spend_grant
    words = line.split()[1:]
    if words[0].lower() == "list" and len(words) == 1:
        import asyncio
        return Said(True, listed(await asyncio.to_thread(open_questions)))
    number = words[1].lstrip("#") if len(words) == 2 else ""
    to = ANSWERS.get(words[0].lower())
    if to is None or not (number.isascii() and number.isdigit()):
        return Said(False, USAGE)
    try:
        from backend.core.ouroboros.governance import budget_desk
        ask, moved, grant = await budget_desk.answer(int(number), to)
    except spend_ask.NoSuchAsk:
        return Said(False, f"there is no budget question #{number}; /budget list shows the open ones")
    except spend_grant.GrantRefused as why:
        return Said(False, f"#{number} cannot be paid for from your reserve now: {why}. It keeps waiting; nothing was spent.")
    except Exception as exc:  # noqa: BLE001
        return Said(False, f"#{number} was not answered ({type(exc).__name__}: {exc}); it keeps waiting")
    if not moved:
        return Said(True, _stands(ask))
    return Said(True, _done(ask, grant, now) or {
        "WAITING": f"#{number}: it keeps waiting. {_when(ask)}.",
        "DROPPED": f"#{number}: dropped. \"{ask.say or ask.job_id}\" is cancelled; nothing was spent on it from your reserve."}[to])


__all__ = ["ANSWERS", "Said", "USAGE", "dispatch", "listed", "mine", "open_questions", "question"]
