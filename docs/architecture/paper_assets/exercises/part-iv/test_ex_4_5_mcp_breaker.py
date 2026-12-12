"""Tests for Exercise 4.5. Run: pytest docs/architecture/paper_assets/exercises/part-iv -k ex_4_5"""
from __future__ import annotations

import asyncio
import random
import uuid

import pytest

from _exlib import load

m = load("ex_4_5_mcp_breaker")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_routing_longest_prefix_first():
    servers = ["gods_eye_view", "gods", "mavsim", "github"]
    assert m.server_of("mcp_gods_eye_view_flights", servers) == "gods_eye_view"
    assert m.route("mcp_gods_eye_view_flights", servers) == ("gods_eye_view", "flights")
    assert m.route("mcp_gods_list", servers) == ("gods", "list")
    assert m.server_of("mcp_nosuch_tool", servers) == ""
    assert m.route("mcp_nosuch_tool", servers) is None
    assert m.server_of("github_create_issue", servers) == ""        # no mcp_ prefix
    assert m.server_of("mcp_github", servers) == ""                 # no tool part
    assert m.qualify("github", "create_issue") == "mcp_github_create_issue"


def test_collision_hides_a_tool():
    # §22.7 Edge cases: server a_b with tool c and server a with tool b_c
    servers = ["a", "a_b"]
    assert m.qualify("a_b", "c") == m.qualify("a", "b_c") == "mcp_a_b_c"
    assert m.route("mcp_a_b_c", servers) == ("a_b", "c")             # a's b_c is unreachable


def test_trip_after_three_and_cooldown_doubling_with_cap():
    clk = Clock()
    b = m.Breaker(clk)
    for i in range(2):
        assert b.admit()
        b.record_failure("timeout")
        assert b.state == m.CLOSED
    b.record_failure("timeout")
    assert b.state == m.OPEN and b.retry_in_s() == 30.0 and not b.admit()
    cooldowns = []
    for _ in range(7):                     # every failed half-open trial re-trips
        clk.t = b.open_until
        assert b.state == m.HALF_OPEN and b.admit() and not b.admit()
        b.record_failure("malformed")
        cooldowns.append(b.retry_in_s())
    assert cooldowns == [60.0, 120.0, 240.0, 480.0, 600.0, 600.0, 600.0]
    clk.t = b.open_until
    assert b.admit()
    b.record_success()
    assert (b.state, b.failures, b.trips, b.last_reason) == (m.CLOSED, 0, 0, "")


def test_late_failures_retrip_without_a_trial():
    clk = Clock()
    b = m.Breaker(clk)
    assert all(b.admit() for _ in range(5))            # five calls in flight while CLOSED
    for _ in range(5):
        b.record_failure("timeout")
    assert b.trips == 3 and b.retry_in_s() == 120.0     # 30 * 2 ** (5 - 3)


def test_release_trial_and_a_late_success():
    clk = Clock()
    b = m.Breaker(clk)
    for _ in range(3):
        b.record_failure("x")
    clk.t = b.open_until
    assert b.admit() and not b.admit()
    b.release_trial()                                   # cancelled trial frees the slot
    assert b.admit()
    b.record_success()
    assert b.state == m.CLOSED


def test_guard_outcomes():
    clk = Clock()
    b = m.Breaker(clk)

    def boom():
        raise ValueError("bad " + "x" * 300)

    def slow():
        raise TimeoutError()

    o = m.guard(b, lambda: {"ok": 1}, valid=lambda r: isinstance(r, dict))
    assert o == m.Outcome(True, {"ok": 1}, "", m.CLOSED)
    o = m.guard(b, lambda: None, valid=lambda r: isinstance(r, dict))
    assert (o.ok, o.value, o.reason, o.state) == (False, None, "malformed", m.CLOSED)
    o = m.guard(b, boom)
    assert o.reason.startswith("error: ValueError: bad x") and len(o.reason) == 240
    o = m.guard(b, slow)
    assert (o.reason, o.state) == ("timeout", m.OPEN)
    calls = []
    o = m.guard(b, lambda: calls.append(1))
    assert (o.ok, o.reason, o.state, calls) == (False, "open: timeout (retry in 30s)", m.OPEN, [])
    o = m.guard(m.Breaker(clk), lambda: 1, valid=lambda r: 1 / 0)
    assert o.reason == "malformed"


def test_invariants_on_random_event_sequences():
    rng = random.Random(55)
    for _ in range(200):
        clk = Clock()
        b = m.Breaker(clk)
        in_flight = 0
        for _ in range(60):
            ev = rng.random()
            if ev < 0.3:
                if b.admit():
                    in_flight += 1
            elif ev < 0.55 and in_flight:
                in_flight -= 1
                b.record_failure("e")
            elif ev < 0.65 and in_flight:
                in_flight -= 1
                b.record_success()
            else:
                clk.t += rng.choice([1.0, 10.0, 31.0, 200.0])
            assert b.retry_in_s() <= 600.0
            if b.state == m.OPEN:
                assert b.retry_in_s() > 0 and not b.admit()
            if b.state == m.HALF_OPEN and b.trial_in_flight:
                assert not b.admit()


@pytest.mark.oracle
def test_breaker_agrees_with_the_real_one(monkeypatch):
    eb = pytest.importorskip("backend.core.ouroboros.governance.external_breaker")
    for var in ("JARVIS_EXTERNAL_BREAKER_THRESHOLD", "JARVIS_EXTERNAL_BREAKER_COOLDOWN_S",
                "JARVIS_EXTERNAL_BREAKER_MAX_COOLDOWN_S"):
        monkeypatch.delenv(var, raising=False)
    assert (eb.threshold(), eb.base_cooldown_s(), eb.max_cooldown_s()) == \
        (m.THRESHOLD, m.BASE_COOLDOWN_S, m.MAX_COOLDOWN_S)
    rng = random.Random(56)
    for _ in range(200):
        clk = Clock()
        ours, real = m.Breaker(clk), eb.ExternalBreaker("ex45", clock=clk)
        for _ in range(80):
            ev = rng.random()
            if ev < 0.3:
                assert ours.admit() == real.admit()
            elif ev < 0.5:
                ours.record_failure("e")
                real.record_failure("e")
            elif ev < 0.6:
                ours.record_success()
                real.record_success()
            elif ev < 0.65:
                ours.release_trial()
                real.release_trial()
            else:
                clk.t += rng.choice([1.0, 10.0, 31.0, 200.0, 700.0])
            snap = real.snapshot()
            assert (ours.state, ours.failures, ours.trips, ours.retry_in_s()) == \
                (snap["state"], snap["failures"], snap["trips"], snap["retry_in_s"])


@pytest.mark.oracle
def test_routing_agrees_with_the_real_client():
    mc = pytest.importorskip("backend.core.ouroboros.governance.mcp_tool_client")
    client = mc.GovernanceMCPClient.__new__(mc.GovernanceMCPClient)
    rng = random.Random(57)
    words = ["a", "b", "a_b", "gods", "gods_eye", "gods_eye_view", "x_y_z"]
    for _ in range(200):
        servers = rng.sample(words, rng.randint(0, len(words)))
        client._connections = {s: object() for s in servers}
        name = rng.choice(["mcp_", "", "mcp_a_"]) + "_".join(rng.choice(words) for _ in range(rng.randint(1, 3)))
        assert m.server_of(name, servers) == client.server_of(name)


@pytest.mark.oracle
def test_guard_reasons_agree_with_the_real_guard(monkeypatch):
    eb = pytest.importorskip("backend.core.ouroboros.governance.external_breaker")
    for var in ("JARVIS_EXTERNAL_BREAKER_THRESHOLD", "JARVIS_EXTERNAL_BREAKER_COOLDOWN_S"):
        monkeypatch.delenv(var, raising=False)
    key = "ex45:" + uuid.uuid4().hex                     # a fresh breaker in the real registry

    async def none_result():
        return None

    async def raises():
        raise KeyError("x")

    async def real_seq():
        out = []
        for c in (none_result, raises, none_result, none_result):
            o = await eb.guard(key, c, timeout=5.0, valid=lambda r: isinstance(r, dict))
            out.append((o.ok, o.reason, o.state))
        return out

    real = asyncio.run(real_seq())
    b = m.Breaker(Clock())

    def none_sync():
        return None

    def raises_sync():
        raise KeyError("x")

    ours = [(o.ok, o.reason, o.state) for o in
            (m.guard(b, c, valid=lambda r: isinstance(r, dict))
             for c in (none_sync, raises_sync, none_sync, none_sync))]
    assert ours == real
    assert real[-1] == (False, "open: malformed (retry in 30s)", "open")
