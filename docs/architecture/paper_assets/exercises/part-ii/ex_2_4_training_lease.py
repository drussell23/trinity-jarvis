"""Exercise 2.4 — the training lease: an asyncio state machine that proves the GPU is free (§5.5, Key code 4).

J-Prime lends its one GPU to a trainer through a lease it owns:

    SERVING --acquire--> DRAINING --(in-flight done, engines unloaded, VRAM release MEASURED)--> RELEASED
    RELEASED --release / expiry--> RESTORING --(reload attempted)--> SERVING
    DRAINING --(any failure)--> RESTORING --> SERVING, and acquire re-raises

The real code is ``jarvis-prime/jarvis_prime/engine/lease.py`` (``TrainingLease`` :86, ``acquire`` :124,
``_drain`` :167, ``_verify_released`` :175, ``renew`` :202, ``release`` :210, ``_restore`` :217,
``_watch_expiry`` :247). Implement ``TrainingLease`` below with the same behaviour. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-ii -k ex_2_4
Use only the standard library.

The pool you are given (the tests pass a fake) has exactly what the real lease uses:
  * ``pool.resident()`` -> list of engines; each has ``.spec.name``, ``.size_vram_bytes``, ``.inflight``
  * ``pool.engines`` -> dict name -> engine;  ``await pool.unload(name)``
  * ``async with pool.acquire(name, keep_alive=-1): pass`` loads (or keeps) a model; it may raise
  * ``pool.store.resolve(name)`` -> a spec or None;  ``pool.estimate_mib(spec, pool._wanted_ctx(spec, None))``
  * ``pool.config.vram_headroom_mib``
``gpu_probe()`` returns an object with ``used_mib`` and ``free_mib``, or None when nvidia-smi is
unavailable; the real code calls it through ``asyncio.to_thread`` (you may call it directly).
``clock()`` returns epoch seconds and is the only clock used for deadlines and expiry.

What is left out: logging and the wording of ``last_error`` (only whether it is empty is tested).
"""
from __future__ import annotations

import asyncio
import enum
import secrets
import time
from typing import Any, Callable, Dict, List, Optional

# lease.py defaults (each is an env variable in the real module).
DRAIN_TIMEOUT_S = 600.0          # JPRIME_LEASE_DRAIN_TIMEOUT_S
RELEASE_TIMEOUT_S = 120.0        # JPRIME_LEASE_RELEASE_TIMEOUT_S
RELEASE_TOLERANCE_MIB = 512      # JPRIME_LEASE_RELEASE_TOLERANCE_MIB
EXPIRY_POLL_S = 5.0              # JPRIME_LEASE_EXPIRY_POLL_S
RETRY_AFTER_S = 30               # JPRIME_LEASE_RETRY_AFTER_S
MIN_TTL_S = 30.0                 # max(30.0, ttl_s) at :139 and :206
DRAIN_POLL_S = 0.5               # asyncio.sleep(0.5) at :173
RELEASE_POLL_S = 1.0             # asyncio.sleep(1.0) at :195
MIB = 1024 * 1024


class LeaseState(str, enum.Enum):
    SERVING = "serving"
    DRAINING = "draining"
    RELEASED = "released"
    RESTORING = "restoring"


class LeaseConflict(RuntimeError):
    """acquire while not SERVING (HTTP 409)."""


class LeaseTokenMismatch(RuntimeError):
    """renew/release with no lease or the wrong token (HTTP 409)."""


class Lease:
    """The current lease. ``expires_at = renewed_at + ttl_s``; ``public()`` never contains the token."""

    def __init__(self, holder: str, purpose: str, token: str, ttl_s: float, now: float,
                 restore_models: List[str]) -> None:
        self.holder, self.purpose, self.token, self.ttl_s = holder, purpose, token, ttl_s
        self.acquired_at = self.renewed_at = now
        self.restore_models = list(restore_models)
        self.freed_mib = 0

    @property
    def expires_at(self) -> float:
        return self.renewed_at + self.ttl_s

    def public(self) -> Dict[str, Any]:
        return {"holder": self.holder, "purpose": self.purpose, "ttl_s": self.ttl_s,
                "acquired_at": self.acquired_at, "renewed_at": self.renewed_at,
                "restore_models": list(self.restore_models), "freed_mib": self.freed_mib,
                "expires_at": self.expires_at}


class TrainingLease:
    """One lease at a time over ``pool``. Public coroutines raise only LeaseConflict and
    LeaseTokenMismatch, except ``acquire``, which re-raises its failure after restoring service."""

    def __init__(self, pool: Any, *, gpu_probe: Callable[[], Any], clock: Callable[[], float] = time.time,
                 expiry_poll_s: float = EXPIRY_POLL_S, tolerance_mib: int = RELEASE_TOLERANCE_MIB,
                 drain_poll_s: float = DRAIN_POLL_S, release_poll_s: float = RELEASE_POLL_S) -> None:
        self.pool, self._gpu, self._clock = pool, gpu_probe, clock
        self.expiry_poll_s, self.tolerance_mib = expiry_poll_s, tolerance_mib
        self.drain_poll_s, self.release_poll_s = drain_poll_s, release_poll_s
        self.state = LeaseState.SERVING
        self.lease: Optional[Lease] = None
        self.last_error = ""
        self._lock = asyncio.Lock()          # guards state TRANSITIONS only, never the slow waits
        self._watch: Optional["asyncio.Task[None]"] = None

    @property
    def admitting(self) -> bool:
        """May the pool serve generations now? Only in SERVING."""
        raise NotImplementedError

    def retry_after_s(self) -> int:
        """No lease: RETRY_AFTER_S. Else ``max(1, int(expires_at - clock()))``."""
        raise NotImplementedError

    def status(self) -> Dict[str, Any]:
        """``{"state": state.value, "lease": lease.public() or None, "last_error": str}``."""
        raise NotImplementedError

    async def acquire(self, *, holder: str, purpose: str, ttl_s: float,
                      drain_timeout_s: Optional[float] = None,
                      release_timeout_s: Optional[float] = None) -> Dict[str, Any]:
        """Take the card. Under the lock: not SERVING -> LeaseConflict; clear ``last_error``; create
        the lease (token ``secrets.token_hex(16)``, ttl ``max(MIN_TTL_S, ttl_s)``, ``restore_models`` =
        names of the resident engines); state DRAINING. Then, OUTSIDE the lock:
          1. drain: wait until no resident engine has ``inflight > 0``; past ``clock() + drain_timeout``
             (checked before each wait of ``drain_poll_s``) raise TimeoutError.
          2. ``held_mib`` = sum of resident ``size_vram_bytes`` // MIB; ``before = gpu_probe()``.
          3. unload every engine in ``pool.engines``.
          4. verify: ``before`` None -> RuntimeError (no instrument, no claim); ``held_mib <= 0`` ->
             freed 0; else poll until ``used_mib <= before.used_mib - held_mib + tolerance`` and return
             ``max(0, before.used_mib - now.used_mib)``; a None reading never satisfies it; past
             ``clock() + release_timeout`` (checked after each failed poll) raise TimeoutError.
        Any exception in 1-4: set ``last_error``, ``await self._restore()``, re-raise.
        On success, under the lock: record ``freed_mib``, state RELEASED, start the expiry watcher.
        Returns ``{"token", "freed_mib", "lease": lease.public()}``. Timeouts default to the constants.
        """
        raise NotImplementedError

    async def renew(self, token: str, ttl_s: Optional[float] = None) -> Dict[str, Any]:
        """Under the lock: check the token (no lease or a mismatch -> LeaseTokenMismatch; compare with
        ``secrets.compare_digest``); a truthy ``ttl_s`` sets ``ttl_s = max(MIN_TTL_S, ttl_s)``;
        ``renewed_at = clock()``. Returns ``lease.public()``. Note: renew does not look at the state
        or at expiry -- a lease the watcher has not yet reclaimed can still be renewed."""
        raise NotImplementedError

    async def release(self, token: str, *, restore_models: Optional[List[str]] = None) -> Dict[str, Any]:
        """Under the lock: check the token; a non-None ``restore_models`` replaces the lease's list.
        Then return ``await self._restore()``."""
        raise NotImplementedError

    async def _restore(self) -> Dict[str, Any]:
        """Under the lock: names = the lease's restore_models (or [] with no lease); state RESTORING;
        cancel and forget the watcher. Outside the lock, reload each name in order with
        ``pool.acquire(name, keep_alive=-1)``, collecting failures (never fatal). Under the lock:
        state SERVING, lease None. Any failure sets ``last_error``.
        Returns ``{"state": "serving", "reloaded": [names], "failed": {name: str(exc)}}``."""
        raise NotImplementedError

    def _arm_watch(self) -> None:
        """Start ``_watch_expiry`` as a task on the running loop unless one is already running."""
        raise NotImplementedError

    async def _watch_expiry(self) -> None:
        """Every ``expiry_poll_s``: stop if there is no lease or the state is not RELEASED; continue
        while ``clock() < expires_at``. Expired: ``need`` = the largest
        ``pool.estimate_mib(spec, pool._wanted_ctx(spec, None))`` over the restore models the store
        resolves (0 if none). If a reading exists and ``free_mib < need + vram_headroom_mib``, set
        ``last_error`` and keep waiting (an orphaned trainer still holds the card). Otherwise forget
        the watcher, ``await self._restore()`` and stop. (A None reading restores: there is no
        instrument to say the card is busy.)"""
        raise NotImplementedError
