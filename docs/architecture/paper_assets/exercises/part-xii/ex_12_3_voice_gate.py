"""Exercise 12.3 — the narration gate: a drop-oldest queue, a bounded dedup set, and a debounce
that only INTENT obeys (§68).

Reimplement the admission and drain logic of ``VoiceNarrator``
(backend/core/ouroboros/governance/comms/voice_narrator.py, jarvis 9d0399add4): the constants
(:26-33), ``send`` (:82-121), ``_narrate_one`` (:152-213) and ``_map_phase`` (:215-238).

Simplified: no asyncio. ``send`` only enqueues, as the real one does; the real background drain
worker becomes ``narrate_next(now)``, which you call to process one queued message at time
``now`` (the real code reads ``time.monotonic()``). The speech itself is left out: when the
synthesis path is available, a message that passes every check is "narrated" (the real code fires
a filler and streams synthesized sentences to the arbiter; whether any sentence comes back does
not matter, :202-211).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xii -k ex_12_3
Use only the standard library.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

NARRATE_TYPES = frozenset({"INTENT", "DECISION", "POSTMORTEM"})   # :26
MAX_NARRATED_IDS = 1000                                           # :29
QUEUE_MAXSIZE = 50                                                # :33
DEFAULT_DEBOUNCE_S = 60.0           # :54; integration.py:336 reads OUROBOROS_VOICE_DEBOUNCE_S

# send() results
DISABLED, FILTERED, DUPLICATE, QUEUED = "disabled", "filtered", "duplicate", "queued"
# narrate_next() outcomes
NARRATED, DEBOUNCED, SILENT = "narrated", "debounced", "silent"


def notification_id(op_id: str, msg_type: str) -> str:
    """First 12 hex digits of ``sha256(f"{op_id}:{msg_type}")`` (:96-98). One id per (op, type)."""
    raise NotImplementedError


def map_phase(msg_type: str, payload: Optional[Dict[str, Any]] = None) -> str:
    """The narrator-script phase for a message (``_map_phase``, :215-238).

    INTENT -> "signal_detected". POSTMORTEM -> "verify_regression" if ``root_cause`` is a str that
    starts with "verify_regression", else "postmortem". DECISION: ``reason_code`` "duplication" ->
    "duplication_blocked"; "similarity_escalation" -> "similarity_escalated"; otherwise
    ``outcome`` "blocked" -> "approve", and every other outcome (including "applied", "validated",
    a route name such as "standard", or a missing one) -> "applied". Any other type ->
    "signal_detected". A missing payload behaves like ``{}``.
    """
    raise NotImplementedError


class NarrationGate:
    """``VoiceNarrator`` without the audio.

    ``enabled`` stands for ``OUROBOROS_NARRATOR_ENABLED``. ``synth_available`` stands for "a
    synthesizer and an arbiter were injected and ``JARVIS_KAREN_SYNTH_ENABLED`` is truthy" (:183).
    State: a FIFO queue of at most QUEUE_MAXSIZE messages, an insertion-ordered set of narrated
    notification ids capped at MAX_NARRATED_IDS, ``last_narration`` (starts at ``-inf``) and
    ``shed_count``.
    """

    def __init__(self, debounce_s: float = DEFAULT_DEBOUNCE_S, *, enabled: bool = True,
                 synth_available: bool = True) -> None:
        raise NotImplementedError

    def send(self, msg_type: str, op_id: str, payload: Optional[Dict[str, Any]] = None) -> str:
        """Admit one message (``send``, :82-121). Checks, in order:

        disabled -> DISABLED; type not in NARRATE_TYPES -> FILTERED; its notification id is
        already in the narrated set -> DUPLICATE. Otherwise enqueue and return QUEUED; if the
        queue is full, first remove the *oldest* queued message and add 1 to ``shed_count``.
        No debounce here (the real code checks it at dequeue time, :102-104). O(1).
        """
        raise NotImplementedError

    def narrate_next(self, now: float) -> Optional[Tuple[str, str, str, str]]:
        """Process the oldest queued message at time ``now`` (``_narrate_one``, :152-213).

        Return None if the queue is empty, else ``(outcome, op_id, msg_type, phase)`` where
        ``phase = map_phase(...)``. Checks, in order:

        1. its id is in the narrated set (it was narrated after it was queued) -> DUPLICATE;
        2. INTENT and ``now - last_narration < debounce_s`` -> DEBOUNCED (dropped, not retried);
           DECISION and POSTMORTEM are never debounced;
        3. synthesis path unavailable -> SILENT: nothing is recorded, so neither the id nor
           ``last_narration`` changes;
        4. otherwise NARRATED: add the id to the narrated set (if the set now holds more than
           MAX_NARRATED_IDS ids, evict the one inserted first; a lookup never refreshes an id)
           and set ``last_narration = now``. The debounce clock therefore restarts on a narrated
           message of *any* type.
        O(1) amortised.
        """
        raise NotImplementedError

    @property
    def shed_count(self) -> int:
        raise NotImplementedError

    def queued(self) -> Tuple[Tuple[str, str], ...]:
        """The queue as ``(op_id, msg_type)`` pairs, oldest first."""
        raise NotImplementedError

    def narrated_ids(self) -> Tuple[str, ...]:
        """The narrated notification ids, oldest inserted first."""
        raise NotImplementedError
