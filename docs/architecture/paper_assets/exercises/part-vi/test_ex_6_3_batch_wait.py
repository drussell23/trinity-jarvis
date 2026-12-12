"""Tests for Exercise 6.3. Run: pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_3"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import random
import types

import pytest

from _exlib import load

m = load("ex_6_3_batch_wait")

SECRET_BYTES = b"0123456789abcdef0123456789abcdef"
SECRET = "whsec_" + base64.b64encode(SECRET_BYTES).decode()


def sign(wh_id: str, ts: str, body: bytes, key: bytes = SECRET_BYTES) -> str:
    content = f"{wh_id}.{ts}.{body.decode()}".encode()
    return "v1," + base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode()


def headers(ts: int, body: bytes, sig: str = "") -> dict:
    return {"webhook-id": "msg_1", "webhook-timestamp": str(ts),
            "webhook-signature": sig or sign("msg_1", str(ts), body)}


# -- the poll schedule ---------------------------------------------------------------------

def test_poll_centre_values_and_envelope():
    centre = [m.next_poll_interval(a, 0.5) for a in range(8)]
    assert centre == pytest.approx([1.5, 2.25, 3.375, 5.0625, 7.59375, 10, 10, 10])
    assert m.next_poll_interval(0, 0.0) == pytest.approx(1.125)
    assert m.next_poll_interval(7, 0.999999) == pytest.approx(12.5, abs=1e-4)


def test_cumulative_wait_matches_the_probe():
    assert m.cumulative_wait(0) == 0.0
    assert m.cumulative_wait(6) == pytest.approx(29.78125)     # §41.5: 29.8 s by the sixth poll
    assert m.cumulative_wait(12) == pytest.approx(89.78125)    # and 89.8 s by the twelfth


def brute_gets(window: float, u: float) -> int:
    if window < 0:
        return 0
    t, n, a = 0.0, 1, 0
    while True:
        t += m.next_poll_interval(a, u)
        a += 1
        if t > window:
            return n
        n += 1


def test_gets_within_against_simulation():
    rng = random.Random(63)
    assert m.gets_within(0.0) == 1 and m.gets_within(-1.0) == 0
    assert m.gets_within(1.49) == 1 and m.gets_within(1.5) == 2
    for _ in range(300):
        w, u = rng.uniform(0, 4000), rng.random()
        assert m.gets_within(w, u) == brute_gets(w, u)
    assert m.gets_within(3600.0) == brute_gets(3600.0, 0.5) == 364


# -- the registry ----------------------------------------------------------------------------

class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def run(coro):
    return asyncio.run(coro)


def test_resolve_is_idempotent_and_settles_once():
    async def go():
        settled = []
        r = m.BatchRegistry(Clock(), on_settle=lambda *a: settled.append(a))
        fut = r.register("b1")
        assert r.resolve("b1", "file-9") and not r.resolve("b1", "file-9")
        assert await fut == "file-9" and r.pending_count == 0
        assert settled == [("b1", True, "webhook:completed")]
        assert not r.resolve("never", "x") and not r.reject("never", "x")
    run(go())


def test_reject_and_wait():
    async def go():
        r = m.BatchRegistry(Clock())
        r.register("b2")
        task = asyncio.ensure_future(r.wait("b2", timeout=5))
        await asyncio.sleep(0)
        assert r.reject("b2", "expired")
        with pytest.raises(m.BatchFailed, match="batch_failed: expired"):
            await task
        with pytest.raises(KeyError):
            await r.wait("unknown", timeout=1)
        r.register("b3")
        with pytest.raises(asyncio.TimeoutError):
            await r.wait("b3", timeout=0.01)
    run(go())


def test_ttl_prune_cancels_and_settles():
    async def go():
        c, settled = Clock(), []
        r = m.BatchRegistry(c, ttl_s=100, on_settle=lambda *a: settled.append(a))
        old = r.register("old")
        c.t = 100.0
        r.register("edge")                       # exactly ttl old: kept (strict >)
        assert r.pending_count == 2
        c.t = 150.0
        r.register("new")
        assert old.cancelled() and r.pending_count == 2
        assert settled == [("old", False, "ttl")]
    run(go())


def test_reregister_and_cancel_all():
    async def go():
        settled = []
        r = m.BatchRegistry(Clock(), on_settle=lambda *a: settled.append(a))
        first = r.register("b")
        second = r.register("b")
        assert first.cancelled() and not second.done() and r.pending_count == 1
        r.register("c")
        assert r.cancel_all("soak_trip") == 2 and r.cancel_all() == 0
        assert second.cancelled() and r.pending_count == 0
        assert sorted(settled) == [("b", False, "cancel_all:soak_trip"),
                                   ("c", False, "cancel_all:soak_trip")]
    run(go())


# -- the race -------------------------------------------------------------------------------

async def arm(delay: float, value=None, exc: BaseException = None, log: list = None, tag=""):
    try:
        await asyncio.sleep(delay)
        if exc is not None:
            raise exc
        return value
    finally:
        if log is not None:
            log.append(tag)


def test_race_takes_the_first_value_and_cleans_up():
    async def go():
        log = []
        got = await m.first_non_none(arm(0.5, "from-poll", log=log, tag="poll"),
                                     arm(0.01, "from-hook", log=log, tag="hook"))
        assert got == "from-hook" and sorted(log) == ["hook", "poll"]   # the loser was awaited
        got = await m.first_non_none(arm(0.01, "from-poll"), arm(5, "late"))
        assert got == "from-poll"
    run(go())


def test_failed_or_empty_arm_yields():
    async def go():
        assert await m.first_non_none(arm(0.05, "poll"), arm(0, exc=KeyError("unregistered"))) == "poll"
        assert await m.first_non_none(arm(0, None), arm(0.05, "hook")) == "hook"
        assert await m.first_non_none(arm(0, exc=RuntimeError("blip")), arm(0.05, "hook")) == "hook"
        assert await m.first_non_none(arm(0, None), arm(0.01, None)) is None
    run(go())


def test_breaker_from_the_poll_arm_is_not_swallowed():
    async def go():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        log = []
        with pytest.raises(m.BreakerTripped):
            await m.first_non_none(arm(0.02, exc=m.BreakerTripped("stalled")),
                                   arm(30, "never", log=log, tag="hook"))
        assert loop.time() - t0 < 5 and log == ["hook"]    # did not wait for the webhook arm
        # A breaker-typed error from the WEBHOOK arm is not fatal.
        assert await m.first_non_none(arm(0.05, "poll"), arm(0, exc=m.BreakerTripped("x"))) == "poll"
    run(go())


# -- the signature ----------------------------------------------------------------------------

def test_valid_signature_and_rotation():
    body = b'{"type":"batch.completed","data":{"batch_id":"b1"}}'
    assert m.verify_webhook(SECRET, headers(1_000_000, body), body, now_s=1_000_010)
    rotated = "v1,AAAA " + sign("msg_1", "1000000", body) + " v2,zzz"
    assert m.verify_webhook(SECRET, headers(1_000_000, body, rotated), body, now_s=1_000_000)


@pytest.mark.parametrize("case", ["tampered", "stale", "epoch", "no_secret", "bad_secret",
                                  "no_header", "ts_text", "not_utf8", "non_ascii_sig", "no_v1"])
def test_rejections(case):
    body = b'{"type":"batch.completed"}'
    h, secret, b, now = headers(1_000_000, body), SECRET, body, 1_000_000.0
    if case == "tampered":
        b = b'{"type":"batch.failed"}'
    elif case == "stale":
        now = 1_000_000 + 301
    elif case == "epoch":                     # the replay the real receiver accepted (probe c2)
        h = headers(1, body)
    elif case == "no_secret":
        secret = ""
    elif case == "bad_secret":
        secret = "whsec_***not-base64***"
    elif case == "no_header":
        del h["webhook-signature"]
    elif case == "ts_text":
        h["webhook-timestamp"] = "yesterday"
    elif case == "not_utf8":
        b = b"\xff\xfe"
        h = headers(1_000_000, body)
    elif case == "non_ascii_sig":
        h["webhook-signature"] = "v1,éé"
    elif case == "no_v1":
        h["webhook-signature"] = h["webhook-signature"].replace("v1,", "v0,")
    assert m.verify_webhook(secret, h, b, now_s=now) is False


# -- oracles ------------------------------------------------------------------------------------

@pytest.mark.oracle
def test_poll_interval_agrees_with_the_real_provider(monkeypatch):
    dw = pytest.importorskip("backend.core.ouroboros.governance.doubleword_provider")
    for k in ("BASE_S", "NETWORK_BASE_S", "MULTIPLIER", "CAP_S", "JITTER_FRACTION"):
        monkeypatch.delenv(f"JARVIS_DW_POLL_{k}", raising=False)
    assert dw._DW_MAX_WAIT_S == m.DW_MAX_WAIT_S
    for u in (0.0, 0.2, 0.5, 0.77, 0.999):
        monkeypatch.setattr(random, "random", lambda u=u: u)
        for a in range(10):
            assert dw.DoublewordProvider._next_poll_interval(a) == pytest.approx(
                m.next_poll_interval(a, u))


@pytest.mark.oracle
def test_registry_agrees_with_the_real_one(monkeypatch):
    bfr = pytest.importorskip("backend.core.ouroboros.governance.batch_future_registry")
    clock = Clock()
    monkeypatch.setattr(bfr, "time", types.SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(bfr.BatchFutureRegistry, "_settle_claim",
                        staticmethod(lambda *a, **k: None))       # never touch the durable ledger

    async def go():
        rng = random.Random(4063)
        real, mine = bfr.BatchFutureRegistry(ttl_s=50), m.BatchRegistry(clock, ttl_s=50)
        ids = [f"b{i}" for i in range(6)]
        live = set()
        for _ in range(300):
            clock.t += rng.choice([0, 1, 10, 30])
            op, bid = rng.choice(["reg", "reg", "res", "rej", "all"]), rng.choice(ids)
            if op == "reg" and bid in live:
                continue                       # replacement semantics differ by design
            if op == "reg":
                real.register(bid), mine.register(bid)
            elif op == "res":
                assert real.resolve(bid, "f") == mine.resolve(bid, "f")
            elif op == "rej":
                assert real.reject(bid, "failed") == mine.reject(bid, "failed")
            else:
                assert real.cancel_all() == mine.cancel_all()
            live = set(real._futures)
            assert set(real._futures) == set(mine._futures)
            assert real.pending_count == mine.pending_count
        for f in list(real._futures.values()):
            f.cancel()
        mine.cancel_all()
    run(go())
