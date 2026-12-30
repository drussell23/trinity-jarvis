"""egress_verdict -- the one answer every reader gives about what may leave this Mac.

A reader that says True, False or None invites the mistake found live on 2026-12-29: Chrome kept
its page back, the reader found no password field in what was left, and said False, "there is none".
So no reader says a boolean. It says one of three things:

* ``CONFIRMED_CLEAN``: it was read whole, and nothing private is in it;
* ``CONFIRMED_SENSITIVE``: something private was found, and which kind;
* ``UNKNOWN``: anything else, and why.

Only ``CONFIRMED_CLEAN`` from every required check lets anything be sent (:func:`strictest`, which
answers UNKNOWN when nothing was checked). A verdict used as a truth value raises: ``if verdict:``
cannot be written. Reasons are short fixed names, never a title, an address or a text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Iterable, Mapping

_REASON = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")


class State(str, Enum):
    CONFIRMED_CLEAN = "confirmed_clean"
    CONFIRMED_SENSITIVE = "confirmed_sensitive"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Verdict:
    state: State
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.state, State):
            raise TypeError("a verdict's state is a State")
        if self.state is State.CONFIRMED_CLEAN:
            if self.reason:
                raise ValueError("a clean verdict has no reason to give")
        elif not isinstance(self.reason, str) or not _REASON.match(self.reason):
            raise ValueError("a verdict that is not clean says why, in a short fixed name")

    def __bool__(self) -> bool:
        raise TypeError("a verdict is not true or false: ask whether it is CLEAN")


CLEAN = Verdict(State.CONFIRMED_CLEAN)


def sensitive(reason: str) -> Verdict:
    return Verdict(State.CONFIRMED_SENSITIVE, reason)


def unknown(reason: str) -> Verdict:
    return Verdict(State.UNKNOWN, reason)


def of_flag(found: Any, *, private: str, unread: str) -> Verdict:
    """For an operating-system call that answers yes or no: the one place such an answer comes in.
    *found* is exactly True (sensitive), exactly False (clean), or not an answer."""
    return sensitive(private) if found is True else CLEAN if found is False else unknown(unread)


def strictest(verdicts: Iterable[Verdict]) -> Verdict:
    """What all of them come to: the first sensitive one, else the first unknown, else clean."""
    given = list(verdicts)
    for state in (State.CONFIRMED_SENSITIVE, State.UNKNOWN):
        for verdict in given:
            if verdict.state is state:
                return verdict
    return CLEAN if given else unknown("nothing_checked")


def to_wire(verdict: Verdict) -> Dict[str, str]:
    return {"state": verdict.state.value, "reason": verdict.reason}


def from_wire(said: Any, *, unread: str) -> Verdict:
    """The verdict another process gave; anything that is not one is unknown."""
    try:
        return Verdict(State(said["state"]), said["reason"]) if isinstance(said, Mapping) else unknown(unread)
    except (KeyError, TypeError, ValueError):
        return unknown(unread)


__all__ = ["CLEAN", "State", "Verdict", "from_wire", "of_flag", "sensitive", "strictest", "to_wire", "unknown"]
