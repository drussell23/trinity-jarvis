"""Reference solution for Exercise 6.3 — the DoubleWord batch wait (§41.5)."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import math
from typing import Awaitable, Callable, Dict, Mapping, Optional, Tuple, Type

POLL_BASE_S = 1.5
POLL_MULTIPLIER = 1.5
POLL_CAP_S = 10.0
POLL_JITTER_FRACTION = 0.25
POLL_FLOOR_S = 0.5
DW_MAX_WAIT_S = 3600.0
REGISTRY_TTL_S = 3600.0
WEBHOOK_TOLERANCE_S = 300.0


def next_poll_interval(attempt: int, u: float) -> float:
    interval = min(POLL_BASE_S * (POLL_MULTIPLIER ** attempt), POLL_CAP_S)
    jitter = interval * POLL_JITTER_FRACTION * (2 * u - 1)
    return max(POLL_FLOOR_S, interval + jitter)


def _first_capped_attempt() -> int:
    """Smallest k with base * mult**k >= cap: from there on every interval is the cap."""
    k = 0
    while POLL_BASE_S * (POLL_MULTIPLIER ** k) < POLL_CAP_S:
        k += 1
    return k


def cumulative_wait(n: int, u: float = 0.5) -> float:
    if n <= 0:
        return 0.0
    k = _first_capped_attempt()
    head = sum(next_poll_interval(i, u) for i in range(min(n, k)))
    return head + max(0, n - k) * next_poll_interval(k, u)


def gets_within(window_s: float, u: float = 0.5) -> int:
    if window_s < 0:
        return 0
    k = _first_capped_attempt()
    t, gets = 0.0, 1                      # the request at t = 0
    for i in range(k):                    # the geometric head: at most k = O(log(cap/base)) steps
        t += next_poll_interval(i, u)
        if t > window_s:
            return gets
        gets += 1
    step = next_poll_interval(k, u)       # the arithmetic tail: one division
    return gets + int(math.floor((window_s - t) / step + 1e-12))


class BatchFailed(RuntimeError):
    pass


class BatchRegistry:
    def __init__(self, clock: Callable[[], float], ttl_s: float = REGISTRY_TTL_S,
                 on_settle: Optional[Callable[[str, bool, str], None]] = None) -> None:
        self._clock = clock
        self._ttl_s = ttl_s
        self._on_settle = on_settle or (lambda _id, _done, _why: None)
        self._futures: Dict[str, asyncio.Future] = {}
        self._created_at: Dict[str, float] = {}

    def _settle(self, batch_id: str, completed: bool, reason: str) -> None:
        try:
            self._on_settle(batch_id, completed, reason)
        except Exception:  # noqa: BLE001 - the in-memory result stands even if the ledger fails
            pass

    def _prune(self) -> None:
        now = self._clock()
        for bid in [b for b, ts in self._created_at.items() if now - ts > self._ttl_s]:
            fut = self._futures.pop(bid, None)
            self._created_at.pop(bid, None)
            if fut is not None and not fut.done():
                fut.cancel()
            self._settle(bid, False, "ttl")   # the real _prune_stale forgets this step

    def register(self, batch_id: str) -> "asyncio.Future[str]":
        self._prune()
        old = self._futures.get(batch_id)
        if old is not None and not old.done():
            old.cancel()                      # never orphan a waiter on a replaced future
        fut = asyncio.get_running_loop().create_future()
        self._futures[batch_id] = fut
        self._created_at[batch_id] = self._clock()
        return fut

    def resolve(self, batch_id: str, output_file_id: str) -> bool:
        fut = self._futures.pop(batch_id, None)   # pop first: a duplicate delivery finds nothing
        self._created_at.pop(batch_id, None)
        if fut is not None and not fut.done():
            fut.set_result(output_file_id)
            self._settle(batch_id, True, "webhook:completed")
            return True
        return False

    def reject(self, batch_id: str, reason: str) -> bool:
        fut = self._futures.pop(batch_id, None)
        self._created_at.pop(batch_id, None)
        if fut is not None and not fut.done():
            fut.set_exception(BatchFailed(f"batch_failed: {reason}"))
            self._settle(batch_id, False, f"webhook:{reason}")
            return True
        return False

    async def wait(self, batch_id: str, timeout: float) -> str:
        fut = self._futures.get(batch_id)
        if fut is None:
            raise KeyError(f"No future registered for batch {batch_id}")
        return await asyncio.wait_for(fut, timeout=timeout)

    def cancel_all(self, reason: str = "cancelled") -> int:
        cancelled = 0
        for bid in list(self._futures):
            fut = self._futures.pop(bid, None)
            self._created_at.pop(bid, None)
            if fut is not None and not fut.done():
                fut.cancel()
                cancelled += 1
            self._settle(bid, False, f"cancel_all:{reason}")
        return cancelled

    @property
    def pending_count(self) -> int:
        return len(self._futures)


class BreakerTripped(RuntimeError):
    pass


async def first_non_none(poll: Awaitable[Optional[str]], webhook: Awaitable[Optional[str]], *,
                         fatal: Tuple[Type[BaseException], ...] = (BreakerTripped,)
                         ) -> Optional[str]:
    poll_task = asyncio.ensure_future(poll)
    hook_task = asyncio.ensure_future(webhook)
    pending = {poll_task, hook_task}
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            # Look at the poll arm first when both finished together, so a breaker is never
            # hidden behind a webhook that happened to settle in the same tick.
            for t in sorted(done, key=lambda x: x is not poll_task):
                if t.cancelled():
                    continue
                exc = t.exception()
                if exc is not None:
                    if t is poll_task and isinstance(exc, fatal):
                        raise exc             # the fix: a typed breaker is an answer, not a None
                    continue                  # any other failed arm yields to the other
                if t.result() is not None:
                    return t.result()
        return None
    finally:
        for t in (poll_task, hook_task):
            if not t.done():
                t.cancel()
                try:
                    await t
                except BaseException:  # noqa: BLE001 - a cancelled loser is expected
                    pass


def verify_webhook(secret: str, headers: Mapping[str, str], body: bytes, now_s: float,
                   tolerance_s: float = WEBHOOK_TOLERANCE_S) -> bool:
    if not secret:
        return False                          # fail closed; the receiver accepts unsigned posts
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        wh_id = headers["webhook-id"]
        ts_raw = headers["webhook-timestamp"]
        sig_header = headers["webhook-signature"]
        ts = int(ts_raw)
        content = f"{wh_id}.{ts_raw}.{body.decode('utf-8')}".encode()
    except (KeyError, ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        return False
    if abs(now_s - ts) > tolerance_s:
        return False                          # the replay window the real code lacks
    expected = base64.b64encode(hmac.new(key, content, hashlib.sha256).digest())
    # Constant-time comparison for every candidate; several entries allow key rotation. Compare
    # bytes: compare_digest raises TypeError on non-ASCII str, which must not escape.
    return any(hmac.compare_digest(s[3:].encode("utf-8"), expected)
               for s in sig_header.split() if s.startswith("v1,"))
