"""Tests for Exercise 8.1. Run: pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_1"""
from __future__ import annotations

import asyncio
import dataclasses
import random
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_8_1_coalescing")
E = m.Env


@pytest.mark.parametrize("env, want", [
    (E("backlog", "d", ("b.py", "a.py")), "a.py|b.py"),                         # probe of §53.1
    (E("security_advisory", "d", ("b.py", "a.py")), "src:security_advisory:a.py|b.py"),
    (E("swe_bench_pro", "d", (), evidence={"signature": "psf__requests-3362"}),
     "sig:swe_bench_pro:psf__requests-3362"),
    (E("swe_bench_pro", "d", (), evidence={"signature": "  inst-1 "}), "sig:swe_bench_pro:inst-1"),
    (E("vision_sensor", "d", (), idempotency_key="idem-1"), "uniq:idem-1"),
    (E("vision_sensor", "d", (), evidence={"signature": "   "}, idempotency_key="k"), "uniq:k"),
    (E("vision_sensor", "d", (), evidence={"signature": None}, idempotency_key="k"), "sig:vision_sensor:None"),
    (E("vision_sensor", "d", (), evidence={"signature": 0}, idempotency_key="k"), "sig:vision_sensor:0"),
])
def test_coalesce_key(env, want):
    assert m.coalesce_key(env) == want


def test_merge_single_is_unchanged():
    e = E("backlog", "one", ("a.py",), urgency="critical", lease_id="L1", routing_override="immediate")
    assert m.merge([e]) == (e, [])
    with pytest.raises(ValueError):
        m.merge([])


def test_merge_fields_and_the_urgency_quirk():
    a = E("test_failure", "fix A", ("a.py", "b.py"), urgency="critical", confidence=0.4,
          causal_id="op-1", lease_id="L1", routing_override="standard")
    b = E("backlog", "fix B", ("b.py", "c.py"), urgency="normal", confidence=0.9,
          causal_id="op-2", lease_id="L2", requires_human_ack=True)
    c = E("backlog", "fix C", ("a.py",), urgency="low", lease_id="L3")
    merged, absorbed = m.merge([a, b, c])
    assert merged.target_files == ("a.py", "b.py", "c.py")
    assert merged.description == "fix A | fix B | fix C"
    assert merged.confidence == 0.9 and merged.requires_human_ack is True
    assert merged.urgency == "low"            # critical + normal + low: nothing outranks the "low" start
    assert (merged.source, merged.causal_id, merged.lease_id) == ("test_failure", "op-1", "L1")
    assert merged.routing_override == ""      # dropped by the merge
    assert absorbed == ["L2", "L3"]
    m2, _ = m.merge([E("backlog", "x", ("a.py",), urgency="normal"),
                     E("backlog", "y", ("a.py",), urgency="normal")])
    assert m2.urgency == "low"                # the probe-1 result: normal + normal -> low


def test_window_boundary_is_inclusive():
    c = m.Coalescer(30.0)
    e = E("backlog", "one", ("a.py",))
    assert c.pop(e, 0.0) == []
    assert c.buffered() == {"a.py": 1}
    assert c.idle(29.999) == []
    assert c.idle(30.0) == [e]
    assert c.buffered() == {} and c.idle(100.0) == []


def test_same_key_merges_and_later_arrivals_do_not_extend_the_window():
    c = m.Coalescer(30.0)
    e1 = E("backlog", "one", ("b.py", "a.py"), lease_id="L1")
    e2 = E("test_failure", "two", ("a.py", "b.py"), lease_id="L2")
    assert c.pop(e1, 0.0) == [] and c.pop(e2, 25.0) == []
    out = c.idle(30.0)                        # 30 s after the FIRST arrival
    assert len(out) == 1 and out[0].description == "one | two"
    assert c.acked == ["L2"]


def test_high_bypasses_and_does_not_flush():
    c = m.Coalescer(30.0)
    slow = E("backlog", "slow", ("a.py",))
    assert c.pop(slow, 0.0) == []
    for t in (31.0, 32.0, 33.0):              # a steady stream of high pops: nothing flushes
        h = E("test_failure", f"h{t}", ("z.py",), urgency="high")
        assert c.pop(h, t) == [h]
    assert c.buffered() == {"a.py": 1}
    crit = E("test_failure", "crit", ("c.py",), urgency="critical")
    assert c.pop(crit, 34.0) == [slow]        # a buffered pop flushes; "critical" itself is buffered
    assert c.buffered() == {"c.py": 1}
    assert c.idle(64.0) == [crit]


def test_window_zero_dispatches_everything():
    c = m.Coalescer(0)
    e = E("backlog", "x", ("a.py",))
    assert c.pop(e, 5.0) == [e] and c.buffered() == {}


def test_flush_visits_keys_in_first_buffered_order():
    c = m.Coalescer(10.0)
    a, b = E("backlog", "a", ("a.py",)), E("backlog", "b", ("b.py",))
    c.pop(b, 0.0)
    c.pop(a, 1.0)
    assert c.idle(50.0) == [b, a]


def test_admission_parks_a_same_file_twin_so_the_buffer_never_merges():
    adm, c = m.Admission(), m.Coalescer(30.0)
    e1 = E("test_failure", "one", ("a.py",), causal_id="op-1")
    e2 = E("backlog", "two", ("a.py", "b.py"), causal_id="op-2")
    e3 = E("backlog", "three", ("b.py",), causal_id="op-3")
    assert adm.admit(e1) == "enqueued"
    assert adm.admit(e2) == "queued_behind"           # a.py is op-1's
    assert adm.holder("b.py") is None                 # all or nothing: e2 claimed nothing
    assert adm.admit(e3) == "enqueued"
    assert c.pop(e1, 0.0) == [] and c.idle(30.0) == [e1]   # alone: nothing to merge with
    assert adm.release("op-1") == [e2] and adm.holder("a.py") is None
    assert adm.admit(e2) == "queued_behind"           # now b.py is op-3's
    assert adm.release("op-3") == [e2]
    assert adm.admit(e2) == "enqueued"
    assert adm.release("op-9") == []


def test_admission_same_causal_id_and_no_claim_cases():
    adm = m.Admission()
    assert adm.admit(E("backlog", "x", ("a.py",), causal_id="op-1")) == "enqueued"
    assert adm.admit(E("backlog", "y", ("a.py",), causal_id="op-1")) == "enqueued"   # its own claim
    assert adm.admit(E("backlog", "z", ("a.py",), causal_id="")) == "enqueued"       # takes no claim
    assert adm.admit(E("swe_bench_pro", "w", (), causal_id="op-2")) == "enqueued"


def test_random_traffic_conserves_signals_and_respects_the_window():
    rng = random.Random(52)
    W = 30.0
    c = m.Coalescer(W)
    files = [("a.py",), ("b.py",), ("a.py", "b.py"), ("c.py",)]
    t, arrived, out = 0.0, {}, []
    for i in range(400):
        t += rng.choice([0.0, 0.5, 3.0, 12.0, 40.0])
        urg = rng.choice(["high", "normal", "normal", "low", "critical"])
        e = E("backlog", f"s{i}", rng.choice(files), urgency=urg, lease_id=f"L{i}")
        arrived[f"s{i}"] = (t, urg, m.coalesce_key(e))
        out.extend((t, g) for g in c.pop(e, t))
        if rng.random() < 0.3:                                  # an idle tick between pops
            t += rng.choice([0.1, 1.0])
            out.extend((t, g) for g in c.idle(t))
    out.extend((1e9, g) for g in c.idle(1e9))
    seen = []
    for when, g in out:
        parts = g.description.split(" | ")
        seen.extend(parts)
        keys = {arrived[p][2] for p in parts}
        assert len(keys) == 1                                   # a merge never mixes keys
        if len(parts) == 1 and arrived[parts[0]][1] == "high":
            assert when == arrived[parts[0]][0]                 # high: same step
        else:
            assert when - min(arrived[p][0] for p in parts) >= W   # never before the window
            assert all(arrived[p][1] != "high" for p in parts)
            if len(parts) > 1:
                assert g.urgency == "low"
    assert sorted(seen) == sorted(arrived)
    n_merged_away = sum(len(g.description.split(" | ")) - 1 for _, g in out)
    assert len(c.acked) == n_merged_away


# ---------------------------------------------------------------------------- oracle

def _real_env(source, desc, files, urgency="normal", signature=None, human=False, conf=0.5, route=""):
    ie = pytest.importorskip("backend.core.ouroboros.governance.intake.intent_envelope")
    ev = {} if signature is None else {"signature": signature}
    return ie.make_envelope(source=source, description=desc, target_files=tuple(files), repo="jarvis",
                            confidence=conf, urgency=urgency, evidence=ev, requires_human_ack=human,
                            routing_override=route)


def _mine(r):
    return E(r.source, r.description, tuple(r.target_files), urgency=r.urgency, confidence=r.confidence,
             causal_id=r.causal_id, idempotency_key=r.idempotency_key, lease_id=r.lease_id,
             evidence=dict(r.evidence), requires_human_ack=r.requires_human_ack,
             routing_override=r.routing_override)


@pytest.mark.oracle
def test_key_and_merge_agree_with_the_real_router():
    u = pytest.importorskip("backend.core.ouroboros.governance.intake.unified_intake_router")
    R = u.UnifiedIntakeRouter
    cases = [
        _real_env("backlog", "a", ("b.py", "a.py")),
        _real_env("security_advisory", "s", ("a.py",)),
        _real_env("swe_bench_pro", "p", (), signature="psf__requests-3362"),
        _real_env("swe_bench_pro", "q", ()),
    ]
    for r in cases:
        assert m.coalesce_key(_mine(r)) == R._coalesce_key(None, r)
    group = [
        _real_env("test_failure", "A", ("a.py", "b.py"), urgency="critical", conf=0.3, route="standard"),
        _real_env("backlog", "B", ("b.py", "c.py"), urgency="normal", conf=0.8, human=True),
        _real_env("backlog", "C", ("a.py",), urgency="low"),
    ]
    group = [dataclasses.replace(r, lease_id=f"L{i}") for i, r in enumerate(group)]
    acks = []
    stub = SimpleNamespace(_coalesce_buffer={"k": list(group)}, _coalesce_timestamps={"k": 0.0},
                           _wal=SimpleNamespace(update_status=lambda lid, st: acks.append((lid, st))))
    real = R._flush_coalesced(stub, "k")
    mine, absorbed = m.merge([_mine(r) for r in group])
    assert _mine(real) == mine
    assert acks == [(lid, "acked") for lid in absorbed]
    assert m.URGENCY_RANK == {"high": 0, "medium": 1, "low": 2}
    ext = pytest.importorskip("backend.core.ouroboros.governance.external_telemetry_guard")
    assert m.EXTERNAL_TELEMETRY_SOURCES == ext._EXTERNAL_SIGNAL_SOURCES


@pytest.mark.oracle
def test_admission_agrees_with_real_ingest(tmp_path, monkeypatch):
    u = pytest.importorskip("backend.core.ouroboros.governance.intake.unified_intake_router")
    monkeypatch.setenv("JARVIS_TRINITY_ROOT", str(tmp_path))
    (tmp_path / "a.py").write_text("x = 1\n")
    gls = SimpleNamespace(op_is_live=lambda op: True, _active_ops=set())
    router = u.UnifiedIntakeRouter(gls=gls, config=u.IntakeRouterConfig(project_root=tmp_path))
    assert router._coalesce_window_s == m.DEFAULT_WINDOW_S
    r1 = _real_env("test_failure", "one", ("a.py",), signature="s1")
    r2 = _real_env("backlog", "two", ("a.py",), signature="s2")

    async def go():
        return [await router.ingest(r1), await router.ingest(r2)]

    real = asyncio.run(go())
    adm = m.Admission()
    assert real == [adm.admit(_mine(r1)), adm.admit(_mine(r2))] == ["enqueued", "queued_behind"]
    assert [e.description for e in router._queued_behind[r1.causal_id]] == ["two"]
