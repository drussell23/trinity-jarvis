"""Exercise 9.4 — the coalescing key, the merge, and a rank table that knows three words (§56).

Model of the dispatch loop's coalescing branch (``intake/unified_intake_router.py:2616-2638``),
``_coalesce_key`` (:2421-2456), ``_flush_coalesced`` (:2458-2512) and
``_flush_expired_coalesce_buffers`` (:2640-2652). Fill in every function and method that raises
``NotImplementedError``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-ix -k ex_9_4
Use only the standard library.

Left out: the pop itself, ``_dispatch_one``, the WAL (an ack is recorded in ``Coalescer.acked``),
the urgency queue that ``ov`` arms, and the file lock that, in the real router, keeps two ops with
the same files from ever meeting in this buffer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

EXTERNAL_TELEMETRY_SOURCES = frozenset({"security_advisory"})     # external_telemetry_guard.py:84
COALESCE_WINDOW_S = 30.0                                          # JARVIS_COALESCE_WINDOW_S default (:1340)
URGENCY_RANK_AS_WRITTEN = {"high": 0, "medium": 1, "low": 2}      # :2472
URGENCY_RANK_FIXED = {"critical": 0, "high": 1, "normal": 2, "low": 3}


@dataclass(frozen=True)
class Env:
    """The ``IntentEnvelope`` fields the merge reads or writes."""
    source: str
    description: str
    target_files: Tuple[str, ...]
    urgency: str
    confidence: float
    idempotency_key: str
    lease_id: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    requires_human_ack: bool = False
    routing_override: str = ""
    causal_id: str = ""
    submitted_at: float = 0.0


def coalesce_key(env: Env) -> str:
    """``_coalesce_key``.

    With target files: the sorted files joined by "|", prefixed ``"src:<source>:"`` when the source
    is external telemetry. Without: ``"sig:<source>:<signature>"`` if ``str(evidence.get(
    "signature", "")).strip()`` is non-empty, else ``"uniq:<idempotency_key>"``.
    O(k log k) for k files.
    """
    raise NotImplementedError


def merge(group: List[Env], fixed: bool = False) -> Tuple[Env, List[str]]:
    """``_flush_coalesced`` for a non-empty group. Return ``(merged, absorbed_leases)``.

    A group of one is returned unchanged with no absorbed leases. Otherwise the merged envelope is
    the FIRST envelope with these fields replaced: ``target_files`` is the union in first-seen
    order; ``description`` joins all descriptions with " | "; ``confidence`` is the maximum;
    ``requires_human_ack`` is True if any is; and ``urgency`` and ``routing_override`` are set as
    the code sets them:

    * ``fixed=False`` (as written): start from ``best = "low"`` and, for each envelope in order,
      take its urgency if ``RANK.get(urgency, 2) < RANK.get(best, 2)`` with
      ``RANK = URGENCY_RANK_AS_WRITTEN``. ``routing_override`` becomes "" (the constructor call at
      :2496-2512 does not pass it, so it takes the default).
    * ``fixed=True``: the most urgent by ``URGENCY_RANK_FIXED`` (unknown ranks 3; the first wins a
      tie), and the first envelope's ``routing_override`` is kept.

    The absorbed leases are those of envelopes 2..n, in order: the real code acks their WAL rows.
    """
    raise NotImplementedError


class Coalescer:
    """The coalescing buffer. Attributes the tests read: ``buffer`` (key -> list of Env) and
    ``acked`` (absorbed leases, in the order they were acked)."""

    def __init__(self, window_s: float = COALESCE_WINDOW_S, fixed: bool = False) -> None:
        raise NotImplementedError

    def on_pop(self, env: Env, now: float) -> List[Env]:
        """The dispatcher popped ``env`` at ``now``. Return what is dispatched now, in order.

        If ``env.urgency == "high"`` or ``window_s <= 0``, return ``[env]`` and touch nothing else.
        Otherwise append it to the buffer of ``coalesce_key(env)``; a new key records ``now`` as its
        opening time. Then flush every key whose ``now - opened >= window_s``, in the order the keys
        were opened, each becoming ``merge(group, fixed)``; record the absorbed leases. O(number of
        open keys) per call, plus the merges.
        """
        raise NotImplementedError

    def on_idle(self, now: float) -> List[Env]:
        """An empty pop (idle tick): flush the expired keys as above and return the merged envelopes."""
        raise NotImplementedError
