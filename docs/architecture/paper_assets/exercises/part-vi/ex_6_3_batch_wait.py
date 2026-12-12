"""Exercise 6.3 — DoubleWord Tiers 1 and 2: the batch wait, done right (§41.5).

Four pieces of the batch plane (closed by default since 2026-10-31, but complete code):
the adaptive poll schedule (doubleword_provider.py:7229-7268), the BatchFutureRegistry
(batch_future_registry.py:20-193), the webhook-versus-poll race (doubleword_provider.py:7162-7227)
and the Standard Webhooks signature check (event_channel.py:1399-1417). Two of them are asked for
in a CORRECTED form that fixes defects §41.5 lists: the race must not swallow the poll arm's
breaker errors, and the signature check must fail closed and reject stale timestamps. TTL pruning
must also settle the claim, which the real ``_prune_stale`` does not.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_3
Use only the standard library.
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Dict, Mapping, Optional, Tuple, Type

# doubleword_provider.py:7257-7268 (env defaults) and :142.
POLL_BASE_S = 1.5
POLL_MULTIPLIER = 1.5
POLL_CAP_S = 10.0
POLL_JITTER_FRACTION = 0.25
POLL_FLOOR_S = 0.5
DW_MAX_WAIT_S = 3600.0
REGISTRY_TTL_S = 3600.0          # BatchFutureRegistry(ttl_s=3600.0), batch_future_registry.py:34
WEBHOOK_TOLERANCE_S = 300.0      # Standard Webhooks' recommended replay window; the code has none


def next_poll_interval(attempt: int, u: float) -> float:
    """Seconds to sleep after poll number ``attempt`` (0-based), given the random draw ``u`` in
    [0, 1) that the real code takes from ``random.random()``:
    interval = min(base * mult ** attempt, cap); jitter = interval * frac * (2u - 1);
    return max(floor, interval + jitter). O(1)."""
    raise NotImplementedError


def cumulative_wait(n: int, u: float = 0.5) -> float:
    """Total sleep after the first ``n`` polls (attempts 0 .. n-1) with every draw equal to ``u``.
    n <= 0 gives 0.0."""
    raise NotImplementedError


def gets_within(window_s: float, u: float = 0.5) -> int:
    """How many ``GET /batches/{id}`` requests the poll loop sends in ``[0, window_s]``, if every
    request is instantaneous, the first is at t = 0, request k + 1 follows request k after
    next_poll_interval(k, u), and every draw is ``u``. A negative window gives 0.

    Required: O(log(cap / base)) time, independent of ``window_s`` (once the interval reaches the
    cap the schedule is arithmetic, so count the tail with one division)."""
    raise NotImplementedError


class BatchFailed(RuntimeError):
    """Set on a future rejected by a ``batch.failed`` / ``cancelled`` / ``expired`` webhook."""


class BatchRegistry:
    """``batch_id`` -> pending ``asyncio.Future``, settled by the webhook handler.

    ``clock`` gives monotonic seconds. ``on_settle(batch_id, completed, reason)`` stands for the
    durable ledger settlement; call it exactly once per batch that leaves the registry by
    resolve, reject, cancel_all or TTL pruning, and never for a no-op.
    """

    def __init__(self, clock: Callable[[], float], ttl_s: float = REGISTRY_TTL_S,
                 on_settle: Optional[Callable[[str, bool, str], None]] = None) -> None:
        raise NotImplementedError

    def register(self, batch_id: str) -> "asyncio.Future[str]":
        """Prune first: every entry with now - created_at > ttl_s is removed, its future cancelled
        if still pending, and settled with (completed=False, reason="ttl"). Then create a future on
        the running loop and store it under ``batch_id``; an id that is still pending is replaced
        and its old future cancelled (the real code leaves the old one pending). O(n) for the
        prune, O(1) otherwise."""
        raise NotImplementedError

    def resolve(self, batch_id: str, output_file_id: str) -> bool:
        """Pop the entry FIRST, then set the result if the future is still pending and settle
        (completed=True, reason="webhook:completed"). True iff a future was resolved; a second
        delivery of the same webhook is therefore a no-op returning False."""
        raise NotImplementedError

    def reject(self, batch_id: str, reason: str) -> bool:
        """Like resolve, but set ``BatchFailed(f"batch_failed: {reason}")`` and settle
        (completed=False, reason=f"webhook:{reason}")."""
        raise NotImplementedError

    async def wait(self, batch_id: str, timeout: float) -> str:
        """Await the future for ``batch_id``. KeyError if none is registered; asyncio.TimeoutError
        after ``timeout``; BatchFailed if rejected."""
        raise NotImplementedError

    def cancel_all(self, reason: str = "cancelled") -> int:
        """Remove every entry, cancel each pending future, settle each
        (completed=False, reason=f"cancel_all:{reason}"). Return how many futures were cancelled.
        Idempotent."""
        raise NotImplementedError

    @property
    def pending_count(self) -> int:
        raise NotImplementedError


class BreakerTripped(RuntimeError):
    """Stands for the poll arm's typed breaker errors (BatchStalledError,
    SovereignBatchTimeoutError) that the lane escalation reads."""


async def first_non_none(poll: Awaitable[Optional[str]], webhook: Awaitable[Optional[str]], *,
                         fatal: Tuple[Type[BaseException], ...] = (BreakerTripped,)
                         ) -> Optional[str]:
    """Race the two arms and return the first non-None result.

    Both arms start at once (the poll always runs). An arm that finishes with None, or the
    webhook arm raising anything, yields to the other arm. The poll arm raising an instance of
    ``fatal`` ends the race at once: cancel the webhook arm and re-raise. Any other poll exception
    yields like None. If both arms end without a value, return None. Whatever the outcome, every
    task still running is cancelled AND awaited before returning, so nothing leaks.
    """
    raise NotImplementedError


def verify_webhook(secret: str, headers: Mapping[str, str], body: bytes, now_s: float,
                   tolerance_s: float = WEBHOOK_TOLERANCE_S) -> bool:
    """Standard Webhooks verification, fail-closed.

    ``headers`` has lower-case keys ``webhook-id``, ``webhook-timestamp`` (integer Unix seconds)
    and ``webhook-signature`` (space-separated entries; only ``v1,<base64>`` entries count).
    The key is base64-decoded from ``secret`` after removing a leading ``whsec_``. The signed
    content is ``f"{id}.{timestamp}.{body}"`` with ``body`` decoded as UTF-8, and the expected
    signature is base64(HMAC-SHA256(key, content)). Accept iff some v1 entry matches under
    ``hmac.compare_digest`` AND |now_s - timestamp| <= tolerance_s. Return False (never raise)
    for an empty secret, a secret that is not base64, a missing header, a non-integer
    timestamp, or a body that is not UTF-8.
    """
    raise NotImplementedError
