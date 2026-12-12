"""Exercise 9.3 — admission in code order, and a dedup map that knows whose lease it is (§56).

Model of ``UnifiedIntakeRouter.ingest`` (``intake/unified_intake_router.py:1641-1673``, ``:1738-2159``),
its dedup registry (``:3437-3548``) and its re-admission paths (``release_op``, ``_readmit``,
``_replay_wal``: ``:3384-3435``, ``:3146-3228``). Fill in every method that raises
``NotImplementedError``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-ix -k ex_9_3
Use only the standard library.

Left out: the goal claim, the SensorGovernor and the cognitive shed (both shadow by default), the
priority score (the queue here is FIFO), the coalescing buffer, the ghost-target check, the file
lock's TTL and path normalisation (Exercise 7.3 has both; here every holder is live and paths are
used as given), and the re-arbitration sort (waiters and WAL rows are re-admitted in stored order).
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

BACKPRESSURE_EXEMPT = frozenset({"voice_human", "test_failure"})              # :300
ADMITTED_STATUSES = frozenset({"enqueued", "queued_behind", "pending_ack"})   # :3877
BACKPRESSURE_THRESHOLD = 10                                                   # IntakeRouterConfig :1180
DEDUP_WINDOW_S = 600.0                                                        # :1181 (the layer passes 60)
VOICE_DEDUP_WINDOW_S = 300.0                                                  # :1182
DEDUP_PRUNE_THRESHOLD = 512                                                   # :1142


@dataclass(frozen=True)
class Env:
    """The fields of an ``IntentEnvelope`` that admission reads."""
    source: str
    dedup_key: str
    causal_id: str                       # becomes the op id; the file lock is taken in its name
    target_files: Tuple[str, ...] = ()
    requires_human_ack: bool = False
    operator_authority: bool = False     # stands for _carries_verified_operator_authority(envelope)
    lease_id: str = ""
    idempotency_key: str = ""

    def with_lease(self, lease: str) -> "Env":
        return dataclasses.replace(self, lease_id=lease)


class DedupMap:
    """``self._dedup`` (key -> time of the last ADMISSION) and ``self._dedup_owner`` (key -> lease)."""

    def __init__(self, window_s: float = DEDUP_WINDOW_S, voice_window_s: float = VOICE_DEDUP_WINDOW_S,
                 prune_threshold: int = DEDUP_PRUNE_THRESHOLD) -> None:
        """Keep the three settings and two empty dicts, ``times`` and ``owner``."""
        raise NotImplementedError

    def window(self, source: str) -> float:
        """``_dedup_window_s``: the voice window for ``voice_human``, else the general one."""
        raise NotImplementedError

    def is_duplicate(self, env: Env, now: float) -> bool:
        """``_is_duplicate``: False if the window is <= 0 or the key was never registered; else
        ``now - last < window`` (strict). O(1)."""
        raise NotImplementedError

    def is_replay_duplicate(self, env: Env, lease: str, now: float) -> bool:
        """``_is_replay_duplicate``: a duplicate AND the key's owner is not ``lease``."""
        raise NotImplementedError

    def prune(self, now: float) -> None:
        """``_prune_dedup``: do nothing while fewer than ``prune_threshold`` keys are held. Otherwise
        delete every key with ``now - t >= max(window_s, voice_window_s, 0)``. O(n) when it runs."""
        raise NotImplementedError

    def register(self, env: Env, now: float) -> None:
        """``_register_dedup``: set ``times[key] = now`` and ``owner[key] = env.lease_id``, prune, then
        if ``owner`` holds more keys than ``times``, delete the owner entries whose key is gone."""
        raise NotImplementedError


class Router:
    """Admission state. Attributes the tests read:

    ``pending_ack`` (idempotency_key -> Env), ``files`` (file -> op id), ``waiting`` (holder op id ->
    list of Env, in arrival order), ``queue`` (list of Env, FIFO), ``wal`` (lease -> (Env, status),
    in insertion order; status is "pending", "acked" or "dead_letter").

    ``fixed=False`` reproduces the real code, defects included. ``fixed=True`` makes two changes,
    and nothing else: (1) an ingest that does not enqueue gives back only the files it NEWLY took
    for the op, never files the op already held; (2) ``replay`` first removes every envelope that
    carries the row's lease from every wait list, then re-admits it (a move, not a copy).
    """

    def __init__(self, dedup: Optional[DedupMap] = None, threshold: int = BACKPRESSURE_THRESHOLD,
                 fixed: bool = False) -> None:
        raise NotImplementedError

    def ingest(self, env: Env, now: float, replayed_lease: str = "") -> str:
        """The admission sequence, in the code's order. Return the status.

        1. Dedup: ``is_replay_duplicate(env, replayed_lease)`` if ``replayed_lease`` else
           ``is_duplicate(env)``; a duplicate returns "deduplicated" and changes nothing.
        2. ``requires_human_ack``: park under ``idempotency_key``, return "pending_ack" (no WAL row,
           no file).
        3. If the envelope has target files and a causal id: claim them all for ``causal_id`` or none
           (a file is free, or already the op's). On a foreign holder, append the envelope as given
           to ``waiting[holder]`` and return "queued_behind" (no WAL row).
        4. Backpressure: not replayed, source not exempt, ``len(queue) >= threshold`` and no operator
           authority returns "backpressure".
        5. A replayed envelope takes ``with_lease(replayed_lease)`` and writes nothing; a fresh one
           takes lease ``"L<n>"`` (n = 1, 2, ... per router) and its row ``(env, "pending")`` is
           added to ``wal``.
        6. Register the dedup key, append to ``queue``, return "enqueued".
        Finally, whatever happened (``_settle_file_claims``, :3360-3370): if THIS ingest took file
        claims for the op and the status is not "enqueued", release them, which in the real code
        means every file the op holds.
        """
        raise NotImplementedError

    def ack(self, lease: str) -> None:
        """Mark a WAL row "acked" (a no-op for an unknown lease)."""
        raise NotImplementedError

    def pop(self) -> Env:
        """Remove and return the head of the queue (the dispatcher took it)."""
        raise NotImplementedError

    def readmit(self, env: Env, lease: str, now: float) -> str:
        """``_readmit``: ingest with ``replayed_lease=lease``; if ``lease`` is non-empty and the status
        is not admitted, ack the row. Return the status."""
        raise NotImplementedError

    def release(self, op: str, now: float) -> List[str]:
        """``release_op``: drop every file ``op`` holds, pop its wait list once, and readmit each
        waiter with its own ``lease_id`` (empty for a fresh waiter). Return the statuses."""
        raise NotImplementedError

    def replay(self, now: float) -> List[str]:
        """``_replay_wal`` (the start-up call and every capacity drain): readmit every row whose
        status is "pending", in ``wal`` order, with its lease (after the fixed variant's removal
        from the wait lists). Return the statuses."""
        raise NotImplementedError
