"""Tests for Exercise 9.4. Run: pytest docs/architecture/paper_assets/exercises/part-ix -k ex_9_4"""
from __future__ import annotations

import asyncio
import random
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_9_4_coalesce")
_n = [0]


def env(src="backlog", files=("a.py",), urgency="normal", conf=0.5, sig="", ack=False, ro="", desc=None):
    _n[0] += 1
    i = _n[0]
    return m.Env(source=src, description=desc or f"d{i}", target_files=tuple(files), urgency=urgency,
                 confidence=conf, idempotency_key=f"ik{i}", lease_id=f"L{i}",
                 evidence={"signature": sig} if sig else {}, requires_human_ack=ack, routing_override=ro,
                 causal_id=f"op{i}", submitted_at=float(i))


def test_coalesce_key():
    assert m.coalesce_key(env(files=("b.py", "a.py"))) == "a.py|b.py"
    assert m.coalesce_key(env(src="security_advisory", files=("a.py",))) == "src:security_advisory:a.py"
    assert m.coalesce_key(env(src="swe_bench_pro", files=(), sig="  django-16255 ")) == "sig:swe_bench_pro:django-16255"
    e = env(src="vision_sensor", files=(), sig="   ")
    assert m.coalesce_key(e) == f"uniq:{e.idempotency_key}"


def test_merge_as_written():
    a, b = env(urgency="critical", conf=0.4, files=("a.py",), ro="complex"), env(urgency="normal", conf=0.9,
                                                                            files=("a.py", "c.py"), ack=True)
    merged, acked = m.merge([a, b])
    assert merged.urgency == "low"                     # critical + normal merge to "low"
    assert merged.routing_override == ""               # the first signal's override is gone
    assert merged.description == f"{a.description} | {b.description}"
    assert merged.target_files == ("a.py", "c.py") and merged.confidence == 0.9
    assert merged.requires_human_ack is True and acked == [b.lease_id]
    assert (merged.lease_id, merged.causal_id, merged.idempotency_key) == (a.lease_id, a.causal_id, a.idempotency_key)
    one = env(urgency="normal", ro="complex")
    assert m.merge([one]) == (one, [])                 # a group of one keeps everything
    assert m.merge([env(urgency="normal"), env(urgency="normal")])[0].urgency == "low"
    assert m.merge([env(urgency="low"), env(urgency="high")])[0].urgency == "high"


def test_merge_fixed():
    a, b, c = env(urgency="normal", ro="complex"), env(urgency="critical"), env(urgency="critical")
    merged, acked = m.merge([a, b, c], fixed=True)
    assert merged.urgency == "critical" and merged.routing_override == "complex"
    assert acked == [b.lease_id, c.lease_id]
    assert m.merge([env(urgency="low"), env(urgency="normal")], fixed=True)[0].urgency == "normal"


def test_window_from_first_arrival_and_inclusive_expiry():
    c = m.Coalescer(window_s=30.0)
    a, b, x = env(), env(), env()
    assert c.on_pop(a, 0.0) == []
    assert c.on_pop(b, 29.9) == []                     # joins the group opened at 0
    assert c.on_idle(29.99) == []
    out = c.on_idle(30.0)                              # exactly the window: flushed (>=)
    assert len(out) == 1 and out[0].description == f"{a.description} | {b.description}"
    assert c.acked == [b.lease_id] and c.buffer == {}
    assert c.on_pop(x, 31.0) == []                     # a new group, opened at 31
    assert c.on_idle(60.5) == [] and len(c.on_idle(61.0)) == 1


def test_high_bypasses_and_critical_waits():
    c = m.Coalescer()
    h, k = env(urgency="high"), env(urgency="critical", files=("z.py",))
    assert c.on_pop(h, 0.0) == [h]
    assert c.on_pop(k, 0.0) == [] and list(c.buffer) == ["z.py"]
    w = m.Coalescer(window_s=0.0)
    n = env()
    assert w.on_pop(n, 0.0) == [n] and w.buffer == {}


def test_flush_order_is_opening_order_and_a_pop_flushes_others():
    c = m.Coalescer(window_s=10.0)
    p, q, r = env(files=("p.py",)), env(files=("q.py",)), env(files=("r.py",))
    c.on_pop(p, 0.0)
    c.on_pop(q, 1.0)
    out = c.on_pop(r, 12.0)                            # r opens its own group; p and q are due
    assert out == [p, q] and list(c.buffer) == ["r.py"]


def test_high_pop_does_not_flush_due_groups():
    c = m.Coalescer(window_s=10.0)
    p, h = env(files=("p.py",)), env(urgency="high")
    c.on_pop(p, 0.0)
    assert c.on_pop(h, 50.0) == [h]                    # p is overdue but stays until the next flush
    assert c.on_idle(50.0) == [p]


def test_random_every_signal_dispatched_exactly_once():
    rng = random.Random(94)
    for fixed in (False, True):
        c = m.Coalescer(window_s=30.0, fixed=fixed)
        popped, out, t = [], [], 0.0
        for _ in range(500):
            t += rng.choice([0.0, 1.0, 5.0, 31.0])
            if rng.random() < 0.8:
                e = env(files=rng.choice([("a.py",), ("b.py",), ("a.py", "b.py"), ()]),
                        urgency=rng.choice(["critical", "high", "normal", "low"]),
                        sig=rng.choice(["", "s1", "s2"]), src=rng.choice(["backlog", "swe_bench_pro"]))
                popped.append(e)
                out += c.on_pop(e, t)
            else:
                out += c.on_idle(t)
        out += c.on_idle(t + 1e9)
        assert c.buffer == {}
        heads = [e.lease_id for e in out]
        assert sorted(heads + c.acked) == sorted(e.lease_id for e in popped)   # each exactly once
        for e in out:
            if not fixed and e.description.count(" | ") and e.urgency != "high":
                assert e.urgency == "low"


# ---- oracle: the real router ---------------------------------------------------------------------

def _real(monkeypatch):
    u = pytest.importorskip("backend.core.ouroboros.governance.intake.unified_intake_router")
    ie = pytest.importorskip("backend.core.ouroboros.governance.intake.intent_envelope")
    r = object.__new__(u.UnifiedIntakeRouter)          # no __init__: no WAL file, no sensors
    acked = []
    r._wal = SimpleNamespace(update_status=lambda lease, st: acked.append((lease, st)))
    r._coalesce_buffer, r._coalesce_timestamps = {}, {}
    return u, ie, r, acked


def _to_real(ie, e):
    return ie.IntentEnvelope(schema_version=ie.SCHEMA_VERSION, source=e.source, description=e.description,
                             target_files=e.target_files, repo="jarvis", confidence=e.confidence,
                             urgency=e.urgency, dedup_key="dk", causal_id=e.causal_id, signal_id="sg",
                             idempotency_key=e.idempotency_key, lease_id=e.lease_id, evidence=dict(e.evidence),
                             requires_human_ack=e.requires_human_ack, submitted_at=e.submitted_at,
                             routing_override=e.routing_override)


def _rand_env(rng):
    src = rng.choice(["backlog", "ai_miner", "security_advisory", "swe_bench_pro", "vision_sensor"])
    files = () if src in ("swe_bench_pro", "vision_sensor") else tuple(rng.sample(["a.py", "b.py", "c.py"],
                                                                                rng.randint(1, 2)))
    return env(src=src, files=files, urgency=rng.choice(["critical", "high", "normal", "low"]),
               conf=rng.choice([0.1, 0.5, 0.9]), sig=rng.choice(["", "s", " s "]), ack=rng.random() < 0.2,
               ro=rng.choice(["", "", "complex"]))


@pytest.mark.oracle
def test_oracle_key_and_merge(monkeypatch):
    u, ie, r, acked = _real(monkeypatch)
    rng = random.Random(41)
    for _ in range(300):
        group = [_rand_env(rng) for _ in range(rng.randint(1, 4))]
        reals = [_to_real(ie, e) for e in group]
        for e, x in zip(group, reals):
            assert m.coalesce_key(e) == r._coalesce_key(x)
        r._coalesce_buffer["k"], r._coalesce_timestamps["k"] = list(reals), 0.0
        acked.clear()
        got = r._flush_coalesced("k")
        mine, mine_acked = m.merge(group)
        for f in ("source", "description", "target_files", "urgency", "confidence", "idempotency_key",
                  "lease_id", "evidence", "requires_human_ack", "routing_override", "causal_id", "submitted_at"):
            assert getattr(mine, f) == getattr(got, f), f
        assert [lz for lz, _ in acked] == mine_acked and all(st == "acked" for _, st in acked)


@pytest.mark.oracle
def test_oracle_flush_expired(monkeypatch):
    u, ie, r, acked = _real(monkeypatch)
    clock = SimpleNamespace(t=0.0)
    monkeypatch.setattr(u, "time", SimpleNamespace(monotonic=lambda: clock.t))
    r._coalesce_window_s = 30.0
    sent = []

    async def dispatch(e):
        sent.append(e.lease_id)
    r._dispatch_one = dispatch
    c = m.Coalescer(window_s=30.0)
    rng = random.Random(43)
    mine_sent = []

    async def run():
        for _ in range(400):
            clock.t += rng.choice([0.0, 2.0, 10.0, 31.0])
            e = _rand_env(rng)
            if e.urgency == "high":
                continue                                 # the bypass branch is not part of the flush
            key = m.coalesce_key(e)                      # the buffering lines of :2629-2635, as written
            if key not in r._coalesce_buffer:
                r._coalesce_buffer[key] = []
                r._coalesce_timestamps[key] = clock.t
            r._coalesce_buffer[key].append(_to_real(ie, e))
            await r._flush_expired_coalesce_buffers()
            mine_sent.extend(x.lease_id for x in c.on_pop(e, clock.t))
            assert sent == mine_sent
    asyncio.run(run())
    assert len(sent) > 20
