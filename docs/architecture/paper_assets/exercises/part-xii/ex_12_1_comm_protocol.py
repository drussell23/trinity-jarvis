"""Exercise 12.1 — the five-phase emitter and an auditor for what a transport receives (§71).

Reimplement the sequencing core of ``CommProtocol``
(backend/core/ouroboros/governance/comm_protocol.py, jarvis 9d0399add4): the per-op counter
``_next_seq`` (:157), the causal parent ``_prev_seq`` (:164), the stamping and fault-isolated
fan-out of ``_emit`` (:178-212), the five ``emit_*`` methods (:216-370) and
``postmortem_is_failure`` (:327-342). Then write ``audit``, a checker for the contract the module
docstring states (:5-8): INTENT -> PLAN -> HEARTBEAT -> DECISION -> POSTMORTEM, one gap-free
sequence per op.

Simplified: the emitter and transports are synchronous here (the real ones are ``async``), the
payload is passed in whole instead of being built from keyword arguments, and the global sequence
is a counter owned by the emitter instead of the process-wide ``event_sequencer``.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xii -k ex_12_1
Use only the standard library.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# MessageType values (comm_protocol.py:41-48).
MESSAGE_TYPES: Tuple[str, ...] = ("INTENT", "PLAN", "HEARTBEAT", "DECISION", "POSTMORTEM")

# Violation codes reported by ``audit``.
DUPLICATE = "duplicate"
FIRST_NOT_INTENT = "first_not_intent"
SEQ_GAP = "seq_gap"
SEQ_REGRESS = "seq_regress"
BAD_PARENT = "bad_parent"
AFTER_POSTMORTEM = "after_postmortem"


@dataclass
class Message:
    """One ``CommMessage`` (comm_protocol.py:56-90), without the wall-clock timestamp."""
    msg_type: str
    op_id: str
    seq: int
    causal_parent_seq: Optional[int]
    payload: Dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""
    global_seq: int = 0
    correlation_id: str = ""


class Emitter:
    """The five-phase emitter.

    ``transports`` is a list of objects with a ``send(msg)`` method. ``boot_id`` stands for the
    12-hex-digit id the real protocol draws once per instance (:138). ``global_start`` is the
    first global sequence number this emitter hands out.
    """

    def __init__(self, transports: Sequence[Any], boot_id: str, global_start: int = 1) -> None:
        raise NotImplementedError

    def set_correlation_id(self, correlation_id: str) -> None:
        """Stamp ``correlation_id`` on every later message that does not carry one (:143-153)."""
        raise NotImplementedError

    def emit(self, msg_type: str, op_id: str, payload: Optional[Dict[str, Any]] = None) -> Message:
        """Build, stamp and fan out one message; return it.

        * ``msg_type`` must be one of MESSAGE_TYPES, else ``ValueError`` (nothing is counted).
        * ``seq`` is the op's counter plus one; the first message of an op gets 1, whatever its type.
        * ``causal_parent_seq`` is ``None`` for INTENT (always, even a second INTENT on the same op).
          For every other type it is the op's counter *before* this message, or ``None`` if that
          counter is 0. (Read the code, not the docstring of ``_prev_seq``: after one message the
          parent is 1, not None.)
        * ``idempotency_key`` is ``f"{op_id}:{boot_id}:{msg_type.lower()}:{seq}"``.
        * ``global_seq`` counts every message of this emitter, across ops, from ``global_start``.
        * ``correlation_id`` is the active correlation id, or ``op_id`` when none is set.
        * Every transport's ``send`` is called once, in list order. A transport that raises any
          ``Exception`` is skipped (record ``(transport_index, seq)`` in ``self.failures``) and the
          remaining transports still receive the message.
        O(number of transports).
        """
        raise NotImplementedError


def postmortem_is_failure(payload: Any) -> bool:
    """True iff a POSTMORTEM payload names a failed phase (:327-342).

    ``bool(payload.get("failed_phase"))`` for a mapping; ``None`` and anything without ``.get``
    (a list, a string, an int) give False. Never raises.
    """
    raise NotImplementedError


def audit(stream: Sequence[Message]) -> List[Tuple[str, str, int]]:
    """Check a transport's received stream against the five-phase contract.

    Walk ``stream`` in order and return ``(op_id, code, seq)`` for every violation, in stream order.
    Per op keep: the set of idempotency keys seen, the highest seq seen (0 before any message), and
    whether a POSTMORTEM has been seen. For each message, the checks are, in this order:

    1. DUPLICATE: its idempotency key was already seen for this op. Report it and skip checks 2-5
       (the message changes no state).
    2. FIRST_NOT_INTENT: it is the op's first message and its type is not INTENT.
    3. AFTER_POSTMORTEM: a POSTMORTEM for this op was already seen.
    4. Sequence, with ``high`` the highest seq seen so far: ``seq <= high`` is SEQ_REGRESS;
       ``seq > high + 1`` is SEQ_GAP; ``seq == high + 1`` is fine.
    5. BAD_PARENT: the expected parent is ``None`` for INTENT and for any message with seq 1,
       otherwise ``seq - 1``; report a mismatch.

    After the checks, record the key, set ``high = max(high, seq)``, and note a POSTMORTEM.
    A message may produce several violations (one tuple each, in the order above).
    O(len(stream)) time.
    """
    raise NotImplementedError


def open_ops(stream: Sequence[Message]) -> List[str]:
    """Op ids that appear in ``stream`` but never received a POSTMORTEM, in order of first appearance."""
    raise NotImplementedError
