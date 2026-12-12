"""Tests for Exercise 1.1. Run: pytest docs/architecture/paper_assets/exercises/part-i -k ex_1_1"""
from __future__ import annotations

import hashlib
import random
import types
import uuid

import pytest

from _exlib import load

m = load("ex_1_1_op_identity")


def _gen(times_ns, seed=0):
    it = iter(times_ns)
    rng = random.Random(seed)
    return m.Uuid7Generator(lambda: next(it), rng.getrandbits)


def test_version_variant_and_timestamp():
    t = 1_793_000_000_123_456_789            # a November 2026 instant, in ns
    u = _gen([t]).uuid7()
    assert u.version == 7 and u.variant == uuid.RFC_4122
    assert u.int >> 80 == t // 10**6


def test_frozen_clock_is_bumped_and_strictly_increasing():
    t = 1_793_000_000_000_000_000
    g = _gen([t] * 5)
    ids = [g.uuid7() for _ in range(5)]
    assert [u.int >> 80 for u in ids] == [t // 10**6 + k for k in range(5)]
    assert ids == sorted(ids) and len(set(ids)) == 5


def test_backwards_clock_never_goes_back():
    base = 1_793_000_000_000_000_000
    g = _gen([base + 10_000_000, base, base + 5_000_000, base + 20_000_000])
    ms = [g.uuid7().int >> 80 for _ in range(4)]
    b = base // 10**6
    assert ms == [b + 10, b + 11, b + 12, b + 20]


def test_operation_id_round_trip_and_hyphenated_origin():
    g = _gen([1_793_000_000_000_000_000, 1_793_000_000_001_000_000])
    a = m.operation_id(g, "cau")
    u, origin = m.parse_operation_id(a)
    assert a.startswith("op-") and origin == "cau" and a == f"op-{u}-cau"
    b = m.operation_id(g, "auto-goal")
    assert m.parse_operation_id(b)[1] == "auto-goal"
    assert m.timestamp_ms(b) == 1_793_000_000_001
    assert m.operation_id(_gen([0])).endswith("-jarvis")


@pytest.mark.parametrize("bad", [
    "", "op-", "op-123", "xx-01a1654f-3197-792d-9221-c3dd61eb3000-goal",
    "op-01a1654f-3197-792d-9221-c3dd61eb3000",           # no origin
    "op-01a1654f-3197-792d-9221-c3dd61eb3000-",          # empty origin
    "op-01a1654f-3197-492d-9221-c3dd61eb3000-cau",       # version 4, not 7
    "op-01a1654f3197792d9221c3dd61eb3000xxxx-cau",       # not hyphenated
])
def test_parse_rejects_malformed(bad):
    with pytest.raises(ValueError):
        m.parse_operation_id(bad)


def test_paper_commit_id_parses():
    # The Op-ID trailer of commit 08ce28b319, quoted in §4.1.
    u, origin = m.parse_operation_id("op-01a1654f-3197-792d-9221-c3dd61eb3000-goal")
    assert origin == "goal" and u.version == 7
    assert m.timestamp_ms("op-01a1654f-3197-792d-9221-c3dd61eb3000-goal") == 0x01a1654f3197


def test_string_order_is_time_order_across_origins():
    rng = random.Random(11)
    t, times = 1_793_000_000_000_000_000, []
    for _ in range(300):
        t += rng.choice([0, 0, 1, 250_000, 3_000_000, -2_000_000])   # repeats and regressions
        times.append(t)
    g = _gen(times, seed=3)
    ids = [m.operation_id(g, rng.choice(["cau", "jarvis", "goal", "lse"])) for _ in times]
    assert sorted(ids) == ids                     # mint order == string order, whatever the origin
    stamps = [m.timestamp_ms(i) for i in ids]
    assert all(b > a for a, b in zip(stamps, stamps[1:]))
    # Model of the bump: each stamp is max(previous + 1, clock).
    prev = None
    for raw, got in zip(times, stamps):
        want = raw // 10**6 if prev is None else max(prev + 1, raw // 10**6)
        assert got == want
        prev = want


def test_dedup_key():
    k = m.dedup_key("test_failure", ["b.py", "a.py"], {"signature": "s1"})
    assert k == hashlib.sha256(b"test_failure|a.py|b.py|s1").hexdigest()[:32]
    assert k == m.dedup_key("test_failure", ("a.py", "b.py"), {"signature": "s1", "other": 1})
    assert m.dedup_key("backlog", [], {}) == hashlib.sha256(b"backlog||").hexdigest()[:32]
    assert len(k) == 32 and k != m.dedup_key("test_failure", ["a.py", "b.py"], {})


def test_dedup_window():
    w = m.DedupWindow()
    assert not w.is_duplicate("k", "backlog", 0.0)
    w.register("k", 100.0)
    assert w.is_duplicate("k", "backlog", 699.9)
    assert not w.is_duplicate("k", "backlog", 700.0)          # strict: exactly 600 s is not a duplicate
    assert w.is_duplicate("k", "voice_human", 399.0)
    assert not w.is_duplicate("k", "voice_human", 400.0)      # voice has the shorter 300 s window
    off = m.DedupWindow(window_s=0.0)
    off.register("k", 1.0)
    assert not off.is_duplicate("k", "backlog", 1.0)


@pytest.mark.oracle
def test_dedup_key_matches_the_real_envelope():
    env = pytest.importorskip("backend.core.ouroboros.governance.intake.intent_envelope")
    rng = random.Random(5)
    for _ in range(50):
        files = tuple(rng.sample(["a.py", "b/c.py", "d.py", "tests/t.py"], rng.randint(0, 3)))
        ev = {"signature": str(rng.randint(0, 9))} if rng.random() < 0.7 else {}
        src = rng.choice(["test_failure", "backlog", "voice_human"])
        assert m.dedup_key(src, files, ev) == env._dedup_key(src, files, ev)


@pytest.mark.oracle
def test_generator_matches_the_uuid6_library(monkeypatch):
    uuid6 = pytest.importorskip("uuid6")
    pytest.importorskip("backend.core.ouroboros.governance.operation_id")
    t0 = 1_793_000_000_000_000_000
    times = [t0, t0, t0 + 400_000, t0 - 5_000_000, t0 + 9_000_000, t0 + 9_000_000]
    it_real, rng_real = iter(times), random.Random(9)
    monkeypatch.setattr(uuid6, "time", types.SimpleNamespace(time_ns=lambda: next(it_real)))
    monkeypatch.setattr(uuid6, "secrets", types.SimpleNamespace(randbits=rng_real.getrandbits))
    monkeypatch.setattr(uuid6, "_last_v7_timestamp", None)
    real = [uuid6.uuid7() for _ in times]
    mine = _gen(times, seed=9)
    assert [mine.uuid7() for _ in times] == [uuid.UUID(int=r.int) for r in real]


@pytest.mark.oracle
def test_real_ids_parse_and_sort():
    oid = pytest.importorskip("backend.core.ouroboros.governance.operation_id")
    ids = [oid.generate_operation_id("cau") for _ in range(200)]
    assert sorted(ids) == ids
    for i in ids[:5]:
        u, origin = m.parse_operation_id(i)
        assert origin == "cau" and u.version == 7
    assert m.parse_operation_id(oid.generate_operation_id())[1] == "jarvis"
