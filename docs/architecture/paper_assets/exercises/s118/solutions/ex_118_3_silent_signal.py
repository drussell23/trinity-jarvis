"""Exercise 118.3 (reference solution): the held right Option key as a state machine.

Sections §118.2, §118.7, §118.10 and §118.12. LOCKED: holding the right Option key is the signal
to *test* (L8). Everything else is PROPOSED: open on hold with "none of these" lit, step through
the options at a steady pace, choose on release, cancel on any other key, listen only while a card
is open. Run the tests with
    pytest docs/architecture/paper_assets/exercises/s118 -k ex_118_3
Use only the standard library.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

SIGNAL_KEY = "right_option"        # LOCKED for testing only (L8, 2026-12-23)
STEP_MS = 600                      # ASSUMED pace of the highlight; §118 gives no number
SETTLE_MS = 400                    # ASSUMED "a moment" after a list change; §118 gives no number
NONE_LIT = 0                       # index 0 is "none of these"

Out = Tuple[Any, ...]


@dataclass(frozen=True)
class Event:
    t: int                         # milliseconds, never decreasing
    kind: str                      # down, up, key, card, list, close, session, stop, resume
    arg: Any = None
    synthetic: bool = False        # made by a program, not the Mac's own keyboard


def lit(held_ms: int, n: int, step_ms: int = STEP_MS) -> int:
    """The index lit after holding *held_ms*: 0 is "none", then 1..n, then round again."""
    if n < 1 or step_ms <= 0 or held_ms < 0:
        raise ValueError("need n >= 1, step_ms > 0 and held_ms >= 0")
    return (held_ms // step_ms) % (n + 1)


class SilentSignal:
    def __init__(self, step_ms: int = STEP_MS, settle_ms: int = SETTLE_MS) -> None:
        if step_ms <= 0 or settle_ms < 0:
            raise ValueError("step_ms must be positive and settle_ms not negative")
        self.step_ms, self.settle_ms = step_ms, settle_ms
        self.stopped = False
        self.session = False
        self.card: Optional[Tuple[str, int]] = None     # (card id, number of options)
        self.changed_at: Optional[int] = None
        self.hold_from: Optional[int] = None
        self._t = -1
        self._on: Dict[str, Callable[[Event], List[Out]]] = {
            "down": self._down, "up": self._up, "key": self._key, "card": self._card,
            "list": self._list, "close": self._close, "session": self._session,
            "stop": self._stop, "resume": self._resume,
        }

    def feed(self, ev: Event) -> List[Out]:
        if ev.kind not in self._on:
            raise ValueError(f"unknown event kind {ev.kind!r}")
        if ev.t < self._t:
            raise ValueError("events must not go back in time")
        self._t = ev.t
        return self._on[ev.kind](ev)

    def run(self, events) -> List[Out]:
        out: List[Out] = []
        for ev in events:
            out += self.feed(ev)
        return out

    def _cancel_hold(self) -> List[Out]:
        if self.hold_from is None:
            return []
        self.hold_from = None
        return [("cancel", self.card[0])]

    def _down(self, ev: Event) -> List[Out]:
        # A program-made event proves nothing; with no card open nothing listens (§118.14).
        if ev.synthetic or self.stopped or self.card is None or self.hold_from is not None:
            return []
        if self.changed_at is not None and ev.t - self.changed_at < self.settle_ms:
            return []          # the operator may have meant the old list
        self.hold_from = ev.t
        return []

    def _up(self, ev: Event) -> List[Out]:
        if ev.synthetic or self.hold_from is None:
            return []
        card, n = self.card
        i = lit(ev.t - self.hold_from, n, self.step_ms)
        self.hold_from, self.card = None, None          # one act per card
        if i == NONE_LIT:
            return [("none", card)]
        if not self.session:
            return [("refused", card, "no owner session")]
        return [("choose", card, i)]                     # starts a commit; it is not the commit

    def _key(self, ev: Event) -> List[Out]:
        return self._cancel_hold()                       # any other key cancels, even a synthetic one

    def _card(self, ev: Event) -> List[Out]:
        card_id, n = ev.arg
        if n < 1:
            raise ValueError("a card has at least one option")
        if self.stopped:
            return []
        out = self._cancel_hold()
        self.card, self.changed_at = (card_id, n), ev.t
        return out

    def _list(self, ev: Event) -> List[Out]:
        if self.card is None:
            return []
        if ev.arg < 1:
            raise ValueError("a card has at least one option")
        out = self._cancel_hold()
        self.card, self.changed_at = (self.card[0], ev.arg), ev.t
        return out

    def _close(self, ev: Event) -> List[Out]:
        self.hold_from, self.card = None, None           # a hold on a vanished card is void
        return []

    def _session(self, ev: Event) -> List[Out]:
        self.session = bool(ev.arg)
        return []

    def _stop(self, ev: Event) -> List[Out]:
        self.stopped, self.card, self.hold_from = True, None, None
        return [("stopped",)]

    def _resume(self, ev: Event) -> List[Out]:
        if not ev.arg:
            return [("resume_refused",)]
        self.stopped = False
        return [("resumed",)]
