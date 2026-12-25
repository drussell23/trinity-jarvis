"""Exercise 118.3: the held right Option key as a state machine.

Sections §118.2, §118.7, §118.10 and §118.12. LOCKED: holding the right Option key is the signal
to *test* (L8, 2026-12-23); it is not adopted for use. Everything else is PROPOSED (§118.12):
"holding the key opens the card with 'none of these' highlighted. The highlight then steps through
the options at a steady pace, and releasing the key chooses the one that is lit. Pressing any other
key cancels." The design rule of §118.2 applies throughout: an idle person must never produce a
command, and silence must never mean yes. The signal is design only at 6cb13aea1b; the merged
pattern for a key process is backend/macos_helper/sight_hotkeyd.py, and the sight stop key is the
policy's ``stop_looking.hotkey`` (brain_selection_policy.yaml:945-950). Real key capture, the card
and the commit are left out: events arrive as records, and a choice is an output tuple. Two numbers
§118 does not give are ASSUMED here: the pace STEP_MS and the settle time SETTLE_MS. That the
highlight goes round again after the last option is this exercise's rule. Run the tests with
    pytest docs/architecture/paper_assets/exercises/s118 -k ex_118_3
Use only the standard library.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Tuple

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
    """The index lit after the key has been held *held_ms*: ``(held_ms // step_ms) % (n + 1)``.
    0 is "none of these", 1..n the options. ValueError unless n >= 1, step_ms > 0, held_ms >= 0."""
    raise NotImplementedError


class SilentSignal:
    """The detector. Keep its state in these public attributes, which the tests read:
    ``step_ms`` and ``settle_ms`` as given; ``stopped`` (starts False); ``session``, whether an
    owner session is open (starts False); ``card``, the open card as ``(card_id, n)`` or None;
    ``hold_from``, the time the current hold began, or None. Also keep when the list last changed."""

    def __init__(self, step_ms: int = STEP_MS, settle_ms: int = SETTLE_MS) -> None:
        """ValueError if step_ms <= 0 or settle_ms < 0."""
        raise NotImplementedError

    def feed(self, ev: Event) -> List[Out]:
        """Apply one event and return what it produced (usually nothing). O(1).

        ValueError for an unknown kind or a time earlier than the last event's. The kinds:

        * ``card`` (arg ``(card_id, n)``, n >= 1 else ValueError): a card opens, replacing any open
          one; its list changed now. Ignored while stopped. A hold in progress is cancelled first.
        * ``list`` (arg n >= 1 else ValueError): the open card's options changed; ignored with no
          card. A hold in progress is cancelled.
        * ``close``: the card is gone; a hold in progress ends with no output.
        * ``down`` (the right Option key goes down): a hold starts only if the event is not
          synthetic, the feature is not stopped, a card is open, no hold is in progress, and at least
          ``settle_ms`` have passed since the list last changed. Otherwise ignored.
        * ``up``: ignored if synthetic or if no hold is in progress. Else i = ``lit(t - start, n)``,
          the hold ends and the card closes. Output ``("none", card)`` for i = 0;
          ``("refused", card, "no owner session")`` when no owner session is open; otherwise
          ``("choose", card, i)``, which starts a commit and is not the commit.
        * ``key`` (any other key, synthetic or not): a hold in progress ends with
          ``("cancel", card)``; the card stays open. The later ``up`` is then ignored.
        * ``session`` (arg bool): the owner session opens or closes.
        * ``stop``: always ``("stopped",)``; closes the card, ends any hold, and stops the feature.
          Needs no owner proof.
        * ``resume`` (arg: owner proof, bool): with proof, ``("resumed",)`` and the feature is on;
          without, ``("resume_refused",)`` and nothing changes.
        """
        raise NotImplementedError

    def run(self, events) -> List[Out]:
        """``feed`` each event in order; return every output, concatenated."""
        raise NotImplementedError
