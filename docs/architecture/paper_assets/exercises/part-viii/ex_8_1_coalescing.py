"""Exercise 8.1 — the coalescing window of Refinement 15, and the admission claim in front of it (§52.8, §52.13).

Fill in ``coalesce_key``, ``merge``, ``Coalescer`` and ``Admission``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_1
Use only the standard library.

The real code is ``backend/core/ouroboros/governance/intake/unified_intake_router.py`` at jarvis
``9d0399add4``: ``_coalesce_key`` (:2421-2456), ``_flush_coalesced`` (:2458-2512), the buffering
branch of ``_dispatch_loop`` (:2615-2638), ``_flush_expired_coalesce_buffers`` (:2640-2652), and the
file claim of step 3 of ``_ingest_impl`` (:1779-1792, ``claim_files`` :3308-3331).

Left out: the WAL itself (an absorbed envelope's lease id is only recorded in ``Coalescer.acked``),
dedup, the load gates, scoring, the lock TTL and liveness test (Exercise 7.3 has them), path
normalisation, and the re-arbitration order of ``release_op`` (waiters come back in arrival order).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# external_telemetry_guard._EXTERNAL_SIGNAL_SOURCES (external_telemetry_guard.py:84)
EXTERNAL_TELEMETRY_SOURCES = frozenset({"security_advisory"})
# The rank map _flush_coalesced uses (:2472). Note what it does NOT contain.
URGENCY_RANK = {"high": 0, "medium": 1, "low": 2}
# JARVIS_COALESCE_WINDOW_S default (:1340)
DEFAULT_WINDOW_S = 30.0


@dataclass(frozen=True)
class Env:
    """The fields of an IntentEnvelope that coalescing reads or writes."""
    source: str
    description: str
    target_files: Tuple[str, ...]
    urgency: str = "normal"            # one of critical, high, normal, low
    confidence: float = 0.5
    causal_id: str = ""                # becomes the op id; the file claim is taken in its name
    idempotency_key: str = ""
    lease_id: str = ""
    evidence: Optional[dict] = field(default=None, compare=False)
    requires_human_ack: bool = False
    routing_override: str = ""


def coalesce_key(env: Env) -> str:
    """The grouping key of ``_coalesce_key``.

    * Non-empty ``target_files``: the files sorted and joined with ``"|"``; if the source is in
      ``EXTERNAL_TELEMETRY_SOURCES`` the key is ``"src:<source>:<files>"``.
    * No files: ``sig = str((env.evidence or {}).get("signature", "")).strip()``. A non-empty
      ``sig`` gives ``"sig:<source>:<sig>"`` (so a signature of None gives ``"sig:<source>:None"``,
      exactly as the real ``str(...)`` does). Otherwise ``"uniq:<idempotency_key>"``.
    O(f log f) for f files.
    """
    raise NotImplementedError


def merge(envs: List[Env]) -> Tuple[Env, List[str]]:
    """``_flush_coalesced`` for one key: return ``(envelope, absorbed_lease_ids)``.

    * An empty list raises ValueError (the real method returns None; here there is nothing to return).
    * One envelope comes back unchanged, with no absorbed leases.
    * Two or more: start from the first (the base). ``target_files`` is the concatenation of all
      the envelopes' files with duplicates removed, first occurrence kept. ``description`` is the
      descriptions joined with ``" | "``. ``confidence`` is the maximum. ``requires_human_ack`` is
      true if any is. ``urgency`` starts at ``"low"`` and is replaced by an envelope's urgency only
      when ``URGENCY_RANK.get(u, 2) < URGENCY_RANK.get(best, 2)``. Every other field is the base's,
      except ``routing_override``, which the real constructor call does not pass and so is ``""``.
      The absorbed lease ids are those of envelopes 2..n, in order.
    O(total number of files).
    """
    raise NotImplementedError


class Coalescer:
    """The coalescing half of ``_dispatch_loop`` with an injected clock.

    ``pop(env, now)`` is one envelope popped from the queue at time ``now``; ``idle(now)`` is one
    idle tick (the 1 s queue timeout, or the 0.1 s sleep under the priority queue). Both return
    the envelopes dispatched by that step, in dispatch order. Times never decrease.
    """

    def __init__(self, window_s: float = DEFAULT_WINDOW_S) -> None:
        self.window_s = window_s
        self.acked: List[str] = []     # absorbed lease ids, in the order they were acked
        raise NotImplementedError

    def pop(self, env: Env, now: float) -> List[Env]:
        """If ``env.urgency == "high"`` (the literal string) or ``window_s <= 0``: return ``[env]``
        and do nothing else; in particular no buffer is flushed on this step. Otherwise append
        ``env`` to the buffer of its key, recording ``now`` as the key's first-arrival time only
        if the key has no buffer yet, and then flush (see ``idle``). O(1) plus the flush."""
        raise NotImplementedError

    def idle(self, now: float) -> List[Env]:
        """Flush: every key with ``now - first_arrival >= window_s``, in the order the keys were
        first buffered, is removed and dispatched as ``merge(...)`` of its envelopes (absorbed
        leases appended to ``acked``). O(number of buffered keys + merged files)."""
        raise NotImplementedError

    def buffered(self) -> Dict[str, int]:
        """Key -> number of envelopes waiting under it, in first-buffered order."""
        raise NotImplementedError


class Admission:
    """Step 3 of ``_ingest_impl``: the file claim taken at admission and held until ``release``."""

    def __init__(self) -> None:
        raise NotImplementedError

    def admit(self, env: Env) -> str:
        """Return ``"enqueued"`` or ``"queued_behind"``.

        An envelope with no files, or with an empty ``causal_id``, takes no claim and is enqueued.
        Otherwise, in one step: if some file is held by a holder other than ``env.causal_id``, the
        envelope is appended to that holder's wait list (the first such file in ``target_files``
        order decides) and nothing is claimed; else every file is claimed for ``env.causal_id``
        (files it already holds count as free). O(f).
        """
        raise NotImplementedError

    def holder(self, path: str) -> Optional[str]:
        raise NotImplementedError

    def release(self, op_id: str) -> List[Env]:
        """The op ended: drop every claim that names it and return its wait list, in arrival
        order (empty if none). The caller re-admits them. O(claims + waiters)."""
        raise NotImplementedError
