"""Tests for Exercise 2.4. Run: pytest docs/architecture/paper_assets/exercises/part-ii -k ex_2_4"""
from __future__ import annotations

import asyncio
import contextlib
import random
import string
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_2_4_training_lease")
MIB = 1024 * 1024


# ------------------------------------------------------------------ fakes: a card and a pool
class Mem:
    def __init__(self, total, used):
        self.used_mib, self.free_mib = used, max(total - used, 0)


class FakeGpu:
    """nvidia-smi. An unload frees its memory after ``lag`` further readings, less ``leak`` MiB."""

    def __init__(self, total=32768):
        self.total, self.used, self.pending, self.lag, self.leak, self.broken = total, 0, [], 0, 0, False

    def __call__(self):
        if self.broken:
            return None
        for p in list(self.pending):
            if p[0] <= 0:
                self.used -= p[1]
                self.pending.remove(p)
            else:
                p[0] -= 1
        return Mem(self.total, self.used)


class Eng:
    def __init__(self, name, mib):
        self.spec, self.size_vram_bytes, self.inflight = SimpleNamespace(name=name), mib * MIB, 0


class FakePool:
    def __init__(self, gpu, sizes, resident, fail=()):
        self.gpu, self.sizes, self.fail, self.engines = gpu, dict(sizes), set(fail), {}
        self.config = SimpleNamespace(vram_headroom_mib=1024)
        self.store = SimpleNamespace(resolve=lambda n: SimpleNamespace(name=n) if n in self.sizes else None)
        for n in resident:
            self._load(n)

    def _load(self, n):
        self.engines[n] = Eng(n, self.sizes[n])
        self.gpu.used += self.sizes[n]

    def resident(self):
        return list(self.engines.values())

    async def unload(self, name):
        e = self.engines.pop(name, None)
        if e is not None:
            self.gpu.pending.append([self.gpu.lag, e.size_vram_bytes // MIB - self.gpu.leak])

    @contextlib.asynccontextmanager
    async def acquire(self, name, keep_alive=None):
        if name in self.fail:
            raise RuntimeError(f"cannot load {name}")
        if name not in self.engines:
            self._load(name)
        yield self.engines[name]

    def estimate_mib(self, spec, ctx):
        return self.sizes[spec.name]

    def _wanted_ctx(self, spec, num_ctx):
        return 8192


class Clock:
    def __init__(self, now=1000.0, step=0.0):
        self.now, self.step = now, step

    def __call__(self):
        v = self.now
        self.now += self.step
        return v


SIZES = {"m": 20000, "trial": 20000}


def _err(exc):
    return type(exc).__name__


async def _try(coro):
    try:
        return await coro
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def _public_ok(lease_obj):
    st = lease_obj.status()
    return st["lease"] is None or "token" not in st["lease"]


# ------------------------------------------------------------------ scenarios, run on any implementation
async def s_happy(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); clock = Clock()
    L = make(pool, gpu, clock)
    t = [L.state.value, L.admitting, L.retry_after_s()]
    got = await L.acquire(holder="h", purpose="grpo", ttl_s=10)
    tok = got["token"]
    t += [L.state.value, L.admitting, got["freed_mib"], len(tok), all(c in string.hexdigits for c in tok),
          "token" not in got["lease"], got["lease"]["ttl_s"], got["lease"]["restore_models"],
          L.retry_after_s(), sorted(pool.engines), _public_ok(L)]
    t.append(await _try(L.acquire(holder="x", purpose="y", ttl_s=60)))
    t.append(await _try(L.renew("wrong")))
    t.append(await _try(L.release("")))
    clock.now += 7
    r = await L.renew(tok, ttl_s=5)
    t += [r["ttl_s"], r["renewed_at"], r["expires_at"]]
    out = await L.release(tok)
    t += [out, L.state.value, L.lease is None, sorted(pool.engines), await _try(L.renew(tok))]
    return t


async def s_no_instrument(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); L = make(pool, gpu, Clock())
    gpu.broken = True
    t = [await _try(L.acquire(holder="h", purpose="p", ttl_s=60))]
    t += [L.state.value, L.lease is None, bool(L.last_error), sorted(pool.engines)]
    pool2 = FakePool(gpu, SIZES, []); L2 = make(pool2, gpu, Clock())
    t += [await _try(L2.acquire(holder="h", purpose="p", ttl_s=60)), L2.state.value]   # checked even if nothing is held
    return t


async def s_never_freed(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); L = make(pool, gpu, Clock(step=1.0))
    gpu.lag = 10 ** 9
    t = [await _try(L.acquire(holder="h", purpose="p", ttl_s=60, release_timeout_s=0.5))]
    t += [L.state.value, bool(L.last_error), sorted(pool.engines)]
    t.append(await _try(L.acquire(holder="h2", purpose="p", ttl_s=60, release_timeout_s=0.5)))  # serving again
    return t


async def s_tolerance(make):
    t = []
    for leak in (400, 512, 513):
        gpu = FakeGpu(); gpu.leak = leak
        pool = FakePool(gpu, SIZES, ["m"]); L = make(pool, gpu, Clock(step=1.0))
        got = await _try(L.acquire(holder="h", purpose="p", ttl_s=60, release_timeout_s=0.5))
        t += [got if isinstance(got, str) else got["freed_mib"], L.state.value]
    return t


async def s_nothing_resident(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, []); L = make(pool, gpu, Clock())
    got = await L.acquire(holder="h", purpose="p", ttl_s=60)
    out = await L.release(got["token"])
    return [got["freed_mib"], got["lease"]["restore_models"], out]


async def s_drain_waits(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); L = make(pool, gpu, Clock())
    pool.engines["m"].inflight = 1
    task = asyncio.ensure_future(L.acquire(holder="h", purpose="p", ttl_s=60))
    await asyncio.sleep(0.05)
    t = [L.state.value, L.admitting, task.done(), sorted(pool.engines)]
    pool.engines["m"].inflight = 0                    # the in-flight generation finishes
    got = await task
    t += [L.state.value, got["freed_mib"], sorted(pool.engines)]
    await L.release(got["token"])
    return t


async def s_drain_timeout(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); L = make(pool, gpu, Clock(step=1.0))
    pool.engines["m"].inflight = 1
    t = [await _try(L.acquire(holder="h", purpose="p", ttl_s=60, drain_timeout_s=0.5))]
    t += [L.state.value, sorted(pool.engines), bool(L.last_error)]   # never unloaded mid-stream
    return t


async def s_expiry(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); clock = Clock(); L = make(pool, gpu, clock)
    got = await L.acquire(holder="h", purpose="p", ttl_s=30)
    await asyncio.sleep(0.1)
    t = [L.state.value]                                # not expired yet
    clock.now += 31
    await asyncio.sleep(0.2)
    t += [L.state.value, L.lease is None, sorted(pool.engines), await _try(L.release(got["token"]))]
    return t


async def s_expiry_occupied(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); clock = Clock(); L = make(pool, gpu, clock)
    got = await L.acquire(holder="h", purpose="p", ttl_s=30)
    gpu.used += 30000                                  # an orphaned trainer still holds the card
    clock.now += 31
    await asyncio.sleep(0.2)
    t = [L.state.value, bool(L.last_error), sorted(pool.engines)]
    r = await L.renew(got["token"])                    # an expired, unreclaimed lease can be renewed
    t += [r["expires_at"] - clock(), L.state.value]
    gpu.used -= 30000
    await asyncio.sleep(0.2)
    t.append(L.state.value)                            # renewed: not expired any more
    clock.now += 31
    await asyncio.sleep(0.2)
    t += [L.state.value, sorted(pool.engines)]
    return t


async def s_expiry_without_instrument(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); clock = Clock(); L = make(pool, gpu, clock)
    await L.acquire(holder="h", purpose="p", ttl_s=30)
    gpu.broken = True
    clock.now += 31
    await asyncio.sleep(0.2)
    return [L.state.value, sorted(pool.engines)]


async def s_restore_choices(make):
    gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"], fail={"m"}); L = make(pool, gpu, Clock())
    got = await L.acquire(holder="h", purpose="p", ttl_s=60)
    out = await L.release(got["token"])
    t = [sorted(out["failed"]), out["reloaded"], L.state.value, bool(L.last_error)]
    got = await L.acquire(holder="h", purpose="p", ttl_s=60)
    t.append(bool(L.last_error))                       # a new cycle clears the old error
    out = await L.release(got["token"], restore_models=["trial"])
    t += [out["reloaded"], sorted(pool.engines)]
    return t


SCENARIOS = {f.__name__: f for f in (s_happy, s_no_instrument, s_never_freed, s_tolerance, s_nothing_resident,
                                      s_drain_waits, s_drain_timeout, s_expiry, s_expiry_occupied,
                                      s_expiry_without_instrument, s_restore_choices)}


def _mine(pool, gpu, clock):
    return m.TrainingLease(pool, gpu_probe=gpu, clock=clock, expiry_poll_s=0.01,
                           drain_poll_s=0.01, release_poll_s=0.01)


WANT = {
    "s_happy": ["serving", True, 30, "released", False, 20000, 32, True, True, 30.0, ["m"], 30, [], True,
                "LeaseConflict", "LeaseTokenMismatch", "LeaseTokenMismatch", 30.0, 1007.0, 1037.0,
                {"state": "serving", "reloaded": ["m"], "failed": {}}, "serving", True, ["m"], "LeaseTokenMismatch"],
    "s_no_instrument": ["RuntimeError", "serving", True, True, ["m"], "RuntimeError", "serving"],
    "s_never_freed": ["TimeoutError", "serving", True, ["m"], "TimeoutError"],
    "s_tolerance": [19600, "released", 19488, "released", "TimeoutError", "serving"],
    "s_nothing_resident": [0, [], {"state": "serving", "reloaded": [], "failed": {}}],
    "s_drain_waits": ["draining", False, False, ["m"], "released", 20000, []],
    "s_drain_timeout": ["TimeoutError", "serving", ["m"], True],
    "s_expiry": ["released", "serving", True, ["m"], "LeaseTokenMismatch"],
    "s_expiry_occupied": ["released", True, [], 30.0, "released", "released", "serving", ["m"]],
    "s_expiry_without_instrument": ["serving", ["m"]],
    "s_restore_choices": [["m"], [], "serving", True, False, ["trial"], ["trial"]],
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scenario(name):
    assert asyncio.run(SCENARIOS[name](_mine)) == WANT[name]


def test_random_renewals_keep_expiry_arithmetic():
    rng = random.Random(9)

    async def go():
        gpu = FakeGpu(); pool = FakePool(gpu, SIZES, ["m"]); clock = Clock()
        L = m.TrainingLease(pool, gpu_probe=gpu, clock=clock, expiry_poll_s=3600)
        got = await L.acquire(holder="h", purpose="p", ttl_s=rng.uniform(0, 100))
        ttl = got["lease"]["ttl_s"]
        assert ttl >= 30.0
        for _ in range(200):
            clock.now += rng.uniform(0, 50)
            new = rng.choice([None, 0, rng.uniform(-10, 120)])
            r = await L.renew(got["token"], ttl_s=new)
            if new:
                ttl = max(30.0, new)
            assert r["ttl_s"] == ttl and r["expires_at"] == clock.now + ttl
            assert L.retry_after_s() == max(1, int(ttl))
        await L.release(got["token"])
    asyncio.run(go())


# ------------------------------------------------------------------ oracle: the real TrainingLease
@pytest.mark.oracle
@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scenario_matches_the_real_lease(name, monkeypatch):
    lease = pytest.importorskip("jarvis_prime.engine.lease")
    monkeypatch.setenv("JPRIME_LEASE_EXPIRY_POLL_S", "0.01")
    for var in ("JPRIME_LEASE_RELEASE_TOLERANCE_MIB", "JPRIME_LEASE_RETRY_AFTER_S",
                "JPRIME_LEASE_DRAIN_TIMEOUT_S", "JPRIME_LEASE_RELEASE_TIMEOUT_S"):
        monkeypatch.delenv(var, raising=False)
    real = asyncio.run(SCENARIOS[name](lambda pool, gpu, clock: lease.TrainingLease(pool, gpu_probe=gpu, clock=clock)))
    assert real == WANT[name]
    assert [s.value for s in m.LeaseState] == [s.value for s in lease.LeaseState]
