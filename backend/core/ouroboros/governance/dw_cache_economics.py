"""Adaptive Cache Economics Engine (ACEE) — frequency-driven cache-write policy.

Replaces the static ``JARVIS_DW_PROMPT_CACHE_MIN_CHARS`` floor, which measured
the wrong variable.

The economics
-------------
A prefix used ``N`` times costs, in input-units:

    cached   = write_mult + (N - 1) * read_mult
    uncached = N

Caching is profitable iff ``cached < uncached``. Solving:

    write_mult - read_mult < N * (1 - read_mult)
    N > (write_mult - read_mult) / (1 - read_mult)

**Every term scales linearly with prefix length, so length CANCELS OUT.**
Profitability depends *only* on reuse count. With the defaults (write 1.25x,
read 0.1x) the break-even is N > 1.278, i.e. **any prefix reused even once**
pays for its write premium.

That is why the character floor was the wrong instrument: it blocked a
1,500-char Sentinel probe firing 40x/hour (hugely profitable) while waving
through a 15,000-char one-off (a guaranteed 0.25x loss). This engine decides on
observed reuse instead, and derives its own threshold from the live multipliers
— no hardcoded count anywhere.

First-sighting policy
---------------------
A prefix's first appearance carries no evidence of reuse, so it is NOT cached:
paying the write premium on a payload that never returns is the one way to lose
money here. From the second sighting within the TTL window the prefix has
demonstrated repetition and is cached. This is deliberately asymmetric — the
downside of a missed cache is a small opportunity cost, the downside of a wasted
write is a real charge.

Bounded by construction: the sliding window evicts on every observation, and a
hard entry cap protects against unbounded growth under signature churn.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections import deque
from typing import Deque, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

_SIG_LEN = 16


def acee_enabled() -> bool:
    """Master gate. Default TRUE — the static floor it replaces was actively
    mispricing. Rollback: ``JARVIS_DW_ACEE_ENABLED=false`` restores the legacy
    ``min_chars`` behaviour at the call site."""
    return os.environ.get(
        "JARVIS_DW_ACEE_ENABLED", "true",
    ).strip().lower() in ("1", "true", "yes", "on")


def _window_ttl_s() -> float:
    """Sliding-window span. Defaults to 3600s to MIRROR the provider cache TTL —
    counting reuse over a window longer than the cache itself would predict hits
    that have already expired."""
    try:
        return max(1.0, float(os.environ.get("JARVIS_DW_ACEE_WINDOW_S", "3600")))
    except (TypeError, ValueError):
        return 3600.0


def _max_entries() -> int:
    """Hard cap on tracked observations — the memory-leak backstop."""
    try:
        return max(16, int(os.environ.get("JARVIS_DW_ACEE_MAX_ENTRIES", "4096")))
    except (TypeError, ValueError):
        return 4096


def prompt_signature(prefix: str) -> str:
    """Stable content signature. Truncated SHA-256: collision risk is negligible
    at these volumes and the short form keeps the window compact."""
    try:
        return hashlib.sha256(prefix.encode("utf-8", "replace")).hexdigest()[:_SIG_LEN]
    except Exception:  # noqa: BLE001
        return ""


def break_even_uses(write_mult: float, read_mult: float) -> int:
    """Minimum total uses for a cache write to pay for itself, DERIVED from the
    live multipliers. Never hardcoded.

    Degenerate guards: a read multiplier at or above 1.0 means reads cost as
    much as fresh input, so caching can never profit -> effectively infinite.
    A write multiplier at or below the read multiplier means writing is free
    relative to reading -> profitable immediately."""
    try:
        if read_mult >= 1.0:
            return 1 << 30          # caching can never pay off
        if write_mult <= read_mult:
            return 1
        threshold = (write_mult - read_mult) / (1.0 - read_mult)
        return int(threshold) + 1   # strict inequality -> next whole use
    except Exception:  # noqa: BLE001
        return 2


class PromptSignatureTracker:
    """Thread-safe TTL sliding window over prompt-signature observations.

    Evicts on every observation, so memory is bounded by the window span rather
    than by process lifetime. Synchronous and O(evicted) — it sits on the
    generation path and must never block an event loop."""

    def __init__(
        self, *, ttl_s: Optional[float] = None, max_entries: Optional[int] = None,
    ) -> None:
        self._ttl = ttl_s if ttl_s is not None else _window_ttl_s()
        self._cap = max_entries if max_entries is not None else _max_entries()
        self._events: Deque[Tuple[str, float]] = deque()
        self._counts: Dict[str, int] = {}
        self._lock = threading.Lock()

    def _drop_oldest_locked(self) -> None:
        sig, _ts = self._events.popleft()
        n = self._counts.get(sig, 0) - 1
        if n > 0:
            self._counts[sig] = n
        else:
            self._counts.pop(sig, None)

    def _evict_locked(self, now: float) -> int:
        """TTL eviction only. The hard cap is enforced in :meth:`observe` AFTER
        the append — enforcing it here would leave room for exactly one
        over-cap entry, since the append follows."""
        cutoff = now - self._ttl
        dropped = 0
        while self._events and self._events[0][1] < cutoff:
            self._drop_oldest_locked()
            dropped += 1
        return dropped

    def _enforce_cap_locked(self) -> int:
        """Hard backstop: under pathological churn (every payload unique) the
        TTL alone cannot bound growth, so shed oldest-first regardless of age."""
        dropped = 0
        while len(self._events) > self._cap:
            self._drop_oldest_locked()
            dropped += 1
        return dropped

    def _within_locked(self, signature: str, ts: float, within: Optional[float]) -> int:
        """Sightings of *signature* in the last *within* seconds (None: the whole window)."""
        if within is None or within >= self._ttl:
            return self._counts.get(signature, 0)
        cutoff = ts - max(0.0, float(within))
        return sum(1 for sig, at in self._events if sig == signature and at >= cutoff)

    def observe(self, signature: str, *, now: Optional[float] = None, within: Optional[float] = None) -> int:
        """Record one sighting; return how many times this signature has been
        seen INCLUDING this one -- within the window, or within the last
        *within* seconds of it (a cache that lives a shorter time than the
        window: sightings older than it predict a hit that has expired)."""
        if not signature:
            return 0
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._evict_locked(ts)
            self._events.append((signature, ts))
            self._counts[signature] = self._counts.get(signature, 0) + 1
            # Cap AFTER the append, or the window ends up at cap+1.
            self._enforce_cap_locked()
            return self._within_locked(signature, ts, within)

    def frequency(self, signature: str, *, now: Optional[float] = None, within: Optional[float] = None) -> int:
        """Sightings within the window (or its last *within* seconds) WITHOUT recording a new one."""
        if not signature:
            return 0
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._evict_locked(ts)
            return self._within_locked(signature, ts, within)

    def size(self) -> int:
        with self._lock:
            return len(self._events)

    def distinct(self) -> int:
        with self._lock:
            return len(self._counts)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._counts.clear()


_DEFAULT_TRACKER: Optional[PromptSignatureTracker] = None
_TRACKER_LOCK = threading.Lock()


def get_default_tracker() -> PromptSignatureTracker:
    """Process-wide tracker. Lazily built so import stays side-effect free."""
    global _DEFAULT_TRACKER
    with _TRACKER_LOCK:
        if _DEFAULT_TRACKER is None:
            _DEFAULT_TRACKER = PromptSignatureTracker()
        return _DEFAULT_TRACKER


def reset_default_tracker() -> None:
    """Test seam — drop the singleton so suites cannot bleed into each other."""
    global _DEFAULT_TRACKER
    with _TRACKER_LOCK:
        _DEFAULT_TRACKER = None


def should_cache_write(
    prefix: str,
    *,
    write_mult: float,
    read_mult: float,
    tracker: Optional[PromptSignatureTracker] = None,
    now: Optional[float] = None,
    observe: bool = True,
    scope: str = "",
    ttl_s: Optional[float] = None,
) -> Tuple[bool, dict]:
    """Decide whether this prefix earns a cache write.

    *scope*: whose cache it would be written to (a provider and model): the
    same prefix sent to another provider's model is another cache, with its
    own reuse. *ttl_s*: how long THAT cache keeps an entry: only sightings
    within it count -- a prefix sent there once every while is never read
    back, so it is never written (2026-11-24: a hedge's second request goes
    to another provider on the slowest tenth of turns; counted with the
    first provider's sightings, each one paid a write nobody read).

    Returns ``(decision, telemetry)``. Length is deliberately absent from the
    decision — it cancels out of the profitability inequality. NEVER raises: any
    fault returns ``False`` (behave as if uncached), because the failure mode of
    a bad decision is a real charge."""
    try:
        if not prefix or not isinstance(prefix, str):
            return (False, {"reason": "empty_prefix"})
        trk = tracker if tracker is not None else get_default_tracker()
        sig = prompt_signature(f"{scope}\x00{prefix}" if scope else prefix)
        if not sig:
            return (False, {"reason": "signature_failed"})
        uses = (
            trk.observe(sig, now=now, within=ttl_s) if observe
            else trk.frequency(sig, now=now, within=ttl_s)
        )
        need = break_even_uses(write_mult, read_mult)
        decision = uses >= need
        return (decision, {
            "signature": sig,
            "uses_in_window": uses,
            "break_even_uses": need,
            "decision": "cache" if decision else "bypass",
            "reason": "reuse_observed" if decision else "insufficient_reuse",
            "chars": len(prefix),
        })
    except Exception:  # noqa: BLE001 — economics never break generation
        return (False, {"reason": "error"})


# ---------------------------------------------------------------------------
# Which part of a prompt is stable -- learned, not declared
# ---------------------------------------------------------------------------

def _stable_keys() -> int:
    """How many kinds of call are remembered (the leak backstop)."""
    try:
        return max(4, int(os.environ.get("JARVIS_DW_STABLE_PREFIX_KEYS", "64")))
    except (TypeError, ValueError):
        return 64


def _common_prefix(a: str, b: str) -> str:
    """The longest common prefix of *a* and *b*, cut back to a line boundary
    (a prefix ending mid-line would end mid-thought -- and mid-token)."""
    limit = min(len(a), len(b))
    lo, hi = 0, limit
    while lo < hi:                                  # the first differing index, by halving
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    if lo == limit and len(a) == len(b):
        return a                                    # identical: all of it
    cut = a.rfind("\n", 0, lo)
    return a[:cut + 1] if cut >= 0 else ""


class StablePrefixLearner:
    """For each kind of call, the leading part of its prompt that does not
    change from one call to the next -- found by comparing each prompt with
    the one before it, never declared by the caller.

    A conversational prompt is a long fixed front (who the model is, what it
    can do) and a short tail that changes every call (the time, what was
    recalled). Caching pays only on the front, and a cache marker must sit
    where the front ends. The first prompt of a kind teaches nothing; the
    second gives the common front; after that the front stands for as long
    as each new prompt still begins with it, and is learned again from the
    last two when one does not (its capabilities changed). Thread-safe;
    bounded to ``JARVIS_DW_STABLE_PREFIX_KEYS`` kinds, least recent first out."""

    def __init__(self) -> None:
        self._seen: "Dict[str, Tuple[str, str]]" = {}      # kind -> (stable front, last prompt)
        self._lock = threading.Lock()

    def stable_prefix(self, kind: str, text: str) -> str:
        """The stable front of *text* for *kind* ("" until one is known)."""
        if not isinstance(text, str) or not text:
            return ""
        with self._lock:
            front, last = self._seen.pop(kind, ("", ""))
            if not (front and text.startswith(front)):
                front = _common_prefix(last, text) if last else ""
            self._seen[kind] = (front, text)                # most recent last
            while len(self._seen) > _stable_keys():
                self._seen.pop(next(iter(self._seen)))
            return front


_LEARNER: Optional[StablePrefixLearner] = None


def get_stable_prefix_learner() -> StablePrefixLearner:
    global _LEARNER
    if _LEARNER is None:
        _LEARNER = StablePrefixLearner()
    return _LEARNER


def reset_stable_prefix_learner() -> None:
    """Testing seam."""
    global _LEARNER
    _LEARNER = None


# ---------------------------------------------------------------------------
# What size of prefix the provider caches at all -- observed, not declared
# ---------------------------------------------------------------------------


class CacheFloorLearner:
    """For each model, the size below which a marked prefix is not cached --
    learned from what each marked request came back with, never declared.

    A provider caches a prefix only above some size of its own (measured
    2026-11-23 on DoubleWord's DeepSeek-V4.1-Flash: a marked prefix of ~1,540
    tokens was read back whole; ones of ~740, ~530 and ~330 tokens were
    neither read nor written, call after call). A marker on a prefix under
    that size buys nothing, and where a provider bills the attempt it costs.
    So: a prefix size whose marked requests have come back, as many times in
    a row as a cached prefix needs to pay for itself plus one, with nothing
    read AND nothing written, is under the floor -- and so is any smaller one
    -- until the window that counts reuse has passed (the provider may have
    changed). One request that reads from cache proves its size, and every
    larger one, above it. Sizes are characters of tools + prefix: the same
    measure on both sides of the comparison. Thread-safe."""

    def __init__(self, *, ttl_s: Optional[float] = None) -> None:
        self._ttl = ttl_s
        self._zero: Dict[Tuple[str, int], int] = {}             # (model, size) -> marked requests in a row with nothing
        self._under: Dict[str, Tuple[int, float]] = {}          # model -> (largest size proven under, when)
        self._over: Dict[str, int] = {}                         # model -> smallest size proven cached
        self._lock = threading.Lock()

    def _window(self) -> float:
        return self._ttl if self._ttl is not None else _window_ttl_s()

    def below(self, model: str, size: int, *, now: Optional[float] = None) -> bool:
        """Whether a prefix of *size* is known not to be cached by *model*."""
        at = time.time() if now is None else float(now)
        with self._lock:
            under = self._under.get(model)
            if under is None:
                return False
            if at - under[1] > self._window():
                self._under.pop(model, None)                    # stale: the provider is asked again
                return False
            return size <= under[0]            # (never at or above a size proven cached: see ``observed``)

    def observed(self, model: str, size: int, *, read: int, written: int, need: int,
                 now: Optional[float] = None) -> None:
        """A request of *model* whose marked prefix was *size* came back
        having *read* and *written* that many tokens of cache. *need*: how
        many uses a cached prefix takes to pay for itself."""
        if size <= 0:
            return
        at = time.time() if now is None else float(now)
        with self._lock:
            key = (model, int(size))
            if read > 0 or written > 0:
                self._zero.pop(key, None)
                if read > 0:
                    self._over[model] = min(self._over.get(model, int(size)), int(size))
                    under = self._under.get(model)
                    if under is not None and under[0] >= int(size):
                        self._under.pop(model, None)            # it does cache this size after all
                return
            count = self._zero.get(key, 0) + 1
            self._zero[key] = count
            while len(self._zero) > _stable_keys() * 4:
                self._zero.pop(next(iter(self._zero)))
            if count > max(1, int(need)) and int(size) < self._over.get(model, int(size) + 1):
                under = self._under.get(model)
                self._under[model] = (max(int(size), under[0] if under else 0), at)


_FLOOR: Optional[CacheFloorLearner] = None


def get_cache_floor_learner() -> CacheFloorLearner:
    global _FLOOR
    if _FLOOR is None:
        _FLOOR = CacheFloorLearner()
    return _FLOOR


def reset_cache_floor_learner() -> None:
    """Testing seam."""
    global _FLOOR
    _FLOOR = None


__all__ = [
    "CacheFloorLearner",
    "PromptSignatureTracker",
    "StablePrefixLearner",
    "acee_enabled",
    "break_even_uses",
    "get_cache_floor_learner",
    "get_default_tracker",
    "get_stable_prefix_learner",
    "prompt_signature",
    "reset_cache_floor_learner",
    "reset_default_tracker",
    "reset_stable_prefix_learner",
    "should_cache_write",
]
