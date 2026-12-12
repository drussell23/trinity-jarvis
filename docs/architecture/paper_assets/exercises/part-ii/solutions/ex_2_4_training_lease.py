"""Reference solution for Exercise 2.4."""
from __future__ import annotations

import asyncio
import enum
import secrets
import time
from typing import Any, Callable, Dict, List, Optional

DRAIN_TIMEOUT_S = 600.0
RELEASE_TIMEOUT_S = 120.0
RELEASE_TOLERANCE_MIB = 512
EXPIRY_POLL_S = 5.0
RETRY_AFTER_S = 30
MIN_TTL_S = 30.0
DRAIN_POLL_S = 0.5
RELEASE_POLL_S = 1.0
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
    def __init__(self, pool: Any, *, gpu_probe: Callable[[], Any], clock: Callable[[], float] = time.time,
                 expiry_poll_s: float = EXPIRY_POLL_S, tolerance_mib: int = RELEASE_TOLERANCE_MIB,
                 drain_poll_s: float = DRAIN_POLL_S, release_poll_s: float = RELEASE_POLL_S) -> None:
        self.pool, self._gpu, self._clock = pool, gpu_probe, clock
        self.expiry_poll_s, self.tolerance_mib = expiry_poll_s, tolerance_mib
        self.drain_poll_s, self.release_poll_s = drain_poll_s, release_poll_s
        self.state = LeaseState.SERVING
        self.lease: Optional[Lease] = None
        self.last_error = ""
        self._lock = asyncio.Lock()
        self._watch: Optional["asyncio.Task[None]"] = None

    @property
    def admitting(self) -> bool:
        return self.state == LeaseState.SERVING

    def retry_after_s(self) -> int:
        if self.lease is None:
            return RETRY_AFTER_S
        return max(1, int(self.lease.expires_at - self._clock()))

    def status(self) -> Dict[str, Any]:
        return {"state": self.state.value, "lease": self.lease.public() if self.lease else None,
                "last_error": self.last_error}

    async def acquire(self, *, holder: str, purpose: str, ttl_s: float,
                      drain_timeout_s: Optional[float] = None,
                      release_timeout_s: Optional[float] = None) -> Dict[str, Any]:
        async with self._lock:
            if self.state != LeaseState.SERVING:
                raise LeaseConflict(f"lease busy: state={self.state.value}")
            self.last_error = ""                                   # a new cycle
            drain_t = DRAIN_TIMEOUT_S if drain_timeout_s is None else drain_timeout_s
            release_t = RELEASE_TIMEOUT_S if release_timeout_s is None else release_timeout_s
            now = self._clock()
            self.lease = Lease(holder, purpose, secrets.token_hex(16), max(MIN_TTL_S, float(ttl_s)), now,
                               [e.spec.name for e in self.pool.resident()])
            # DRAINING is what the admission gate reads: new work stops now, old work may finish.
            self.state = LeaseState.DRAINING
        try:
            await self._drain(drain_t)
            held_mib = sum(e.size_vram_bytes for e in self.pool.resident()) // MIB
            before = self._gpu()
            for name in list(self.pool.engines):
                await self.pool.unload(name)
            freed = await self._verify_released(before, held_mib, release_t)
        except Exception as exc:
            self.last_error = f"acquire failed: {exc}"
            await self._restore()                                  # never leave the card unverified and idle
            raise
        async with self._lock:
            self.lease.freed_mib = freed
            self.state = LeaseState.RELEASED
            self._arm_watch()
        return {"token": self.lease.token, "freed_mib": freed, "lease": self.lease.public()}

    async def _drain(self, timeout_s: float) -> None:
        deadline = self._clock() + timeout_s
        while any(e.inflight for e in self.pool.resident()):
            if self._clock() > deadline:
                raise TimeoutError(f"in-flight generations did not finish in {timeout_s:.0f}s")
            await asyncio.sleep(self.drain_poll_s)

    async def _verify_released(self, before: Any, held_mib: int, timeout_s: float) -> int:
        if before is None:
            raise RuntimeError("cannot verify VRAM release: nvidia-smi unavailable")
        if held_mib <= 0:
            return 0
        target = before.used_mib - held_mib + self.tolerance_mib
        deadline = self._clock() + timeout_s
        while True:
            now = self._gpu()
            if now is not None and now.used_mib <= target:
                return max(0, before.used_mib - now.used_mib)
            if self._clock() > deadline:
                raise TimeoutError(f"VRAM not released: need used <= {target} MiB")
            await asyncio.sleep(self.release_poll_s)

    def _check(self, token: str) -> None:
        if self.lease is None or not secrets.compare_digest(self.lease.token, token or ""):
            raise LeaseTokenMismatch("no such lease")

    async def renew(self, token: str, ttl_s: Optional[float] = None) -> Dict[str, Any]:
        async with self._lock:
            self._check(token)
            if ttl_s:
                self.lease.ttl_s = max(MIN_TTL_S, float(ttl_s))
            self.lease.renewed_at = self._clock()
            return self.lease.public()

    async def release(self, token: str, *, restore_models: Optional[List[str]] = None) -> Dict[str, Any]:
        async with self._lock:
            self._check(token)
            if restore_models is not None:
                self.lease.restore_models = list(restore_models)
        return await self._restore()

    async def _restore(self) -> Dict[str, Any]:
        async with self._lock:
            names = list(self.lease.restore_models) if self.lease else []
            self.state = LeaseState.RESTORING
            if self._watch is not None:
                self._watch.cancel()
                self._watch = None
        loaded: List[str] = []
        failed: Dict[str, str] = {}
        for name in names:
            try:
                async with self.pool.acquire(name, keep_alive=-1):
                    pass
                loaded.append(name)
            except Exception as exc:      # reported, never fatal: J-Prime serves on demand anyway
                failed[name] = str(exc)
        async with self._lock:
            self.state = LeaseState.SERVING
            self.lease = None
        if failed:
            self.last_error = f"restore: {failed}"
        return {"state": self.state.value, "reloaded": loaded, "failed": failed}

    def _arm_watch(self) -> None:
        if self._watch is None:
            self._watch = asyncio.get_running_loop().create_task(self._watch_expiry())

    async def _watch_expiry(self) -> None:
        while True:
            await asyncio.sleep(self.expiry_poll_s)
            lease = self.lease
            if lease is None or self.state != LeaseState.RELEASED:
                return
            if self._clock() < lease.expires_at:
                continue
            mem = self._gpu()
            specs = [s for s in (self.pool.store.resolve(n) for n in lease.restore_models) if s]
            need = max((self.pool.estimate_mib(s, self.pool._wanted_ctx(s, None)) for s in specs), default=0)
            if mem is not None and mem.free_mib < need + self.pool.config.vram_headroom_mib:
                # Expired, but the card is still occupied (an orphaned trainer): loading now would OOM.
                self.last_error = f"lease of {lease.holder} expired but the card is still occupied"
                continue
            self._watch = None            # so _restore does not cancel the task running it
            await self._restore()
            return
