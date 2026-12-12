"""Tests for Exercise 5.3. Run: pytest docs/architecture/paper_assets/exercises/part-v -k ex_5_3"""
from __future__ import annotations

import asyncio
import hashlib
import random
import types

import pytest

from _exlib import load

m = load("ex_5_3_dream_gates")


def gi(**kw):
    base = dict(now=10_000.0, last_user_return=0.0, has_dw=True, has_claude=False, local_lane=False,
                snapshot=True, prime_status="healthy", prime_model_loaded=True, prime_uptime_s=900.0,
                idle_s=400.0, should_yield=False, compute_minutes=0.0)
    base.update(kw)
    return m.GateInputs(**base)


def test_gate_order_and_boundaries():
    assert m.can_dream(gi()) == (True, "all_gates_passed")
    assert m.can_dream(gi(last_user_return=9_940.1, idle_s=0.0)) == (False, "flap_damping")   # gate 0 first
    assert m.can_dream(gi(last_user_return=9_940.0))[0] is True                               # exactly 60 s
    assert m.can_dream(gi(idle_s=299.9)) == (False, "user_active")
    assert m.can_dream(gi(idle_s=300.0))[0] is True
    assert m.can_dream(gi(should_yield=True, compute_minutes=500)) == (False, "resource_yield")
    assert m.can_dream(gi(compute_minutes=119.99))[0] is True
    assert m.can_dream(gi(compute_minutes=120.0)) == (False, "budget")


def test_legacy_path_only_without_any_backend():
    legacy = dict(has_dw=False, has_claude=False, local_lane=False)
    # §30.3: the supervisor builds the engine with no providers; its prime slot is a placeholder.
    assert m.can_dream(gi(prime_status="unknown", **legacy)) == (False, "prime_unhealthy")
    assert m.can_dream(gi(snapshot=False, **legacy)) == (False, "no_snapshot")
    assert m.can_dream(gi(prime_model_loaded=False, **legacy)) == (False, "model_not_loaded")
    assert m.can_dream(gi(prime_model_loaded=False, idle_s=0.0, **legacy)) == (False, "model_not_loaded")
    assert m.can_dream(gi(prime_uptime_s=299.0, **legacy)) == (False, "vm_cold")
    assert m.can_dream(gi(prime_uptime_s=299.0, idle_s=10.0, **legacy)) == (False, "user_active")
    # Any backend skips both legacy gates, whatever the snapshot says.
    for alt in (dict(has_dw=True), dict(has_claude=True), dict(local_lane=True)):
        kw = dict(legacy, **alt)
        assert m.can_dream(gi(snapshot=False, prime_uptime_s=0.0, **kw)) == (True, "all_gates_passed")


def test_dormant_predicate_fires_only_on_model_not_loaded():
    fired = {code for code, text in m.REASONS.items() if m.emits_dormant(text)}
    assert fired == {"model_not_loaded"}
    assert m.emits_dormant("PRIME offline") and not m.emits_dormant("Prime not healthy: status=unknown")


def test_exhaustion_cooldown_doubles_then_caps():
    assert [m.exhaustion_cooldown(k) for k in range(1, 8)] == [60, 120, 240, 480, 960, 1800, 1800]
    assert m.exhaustion_cooldown(10_000) == 1800              # the exponent cap keeps this finite and cheap
    assert m.exhaustion_cooldown(3, base=5.0, cap=1e9) == 20.0
    assert m.exhaustion_cooldown(30, base=1.0, cap=1e12) == 2 ** 16


def test_job_key_is_sha256_of_colon_join():
    k = m.job_key("a" * 40, "0123456789abcdef", "general_improvement", "dw:Qwen3.5-397B")
    assert k == hashlib.sha256(("a" * 40 + ":0123456789abcdef:general_improvement:dw:Qwen3.5-397B").encode()).hexdigest()
    assert len(k) == 64
    assert m.job_key("s", "p", "a:b", "c") == m.job_key("s", "p", "a", "b:c")   # the join is not injective


def test_prompt_family_and_model_class():
    assert m.prompt_family([]) == "general_improvement"
    assert m.prompt_family([("success_pattern", 1, False), ("failure_pattern", 1, False)]) == "success_extension"
    assert m.prompt_family([("success_pattern", 1, False), ("failure_pattern", 2, False)]) == "failure_repair"
    assert m.prompt_family([("failure_pattern", 5, True), (" Timing_Pattern ", 1, False)]) == "timing_pattern"
    # ten expired insights with more evidence hide a live one ranked eleventh
    hidden = [("failure_pattern", 9, True)] * 10 + [("success_pattern", 1, False)]
    assert m.prompt_family(hidden) == "general_improvement"
    assert m.prompt_family([("", 3, False), ("file_fragility", 1, False)]) == "fragility_hardening"
    assert m.model_class(None, None) == "unwired"
    assert m.model_class(" Qwen ", "opus") == "dw:Qwen"
    assert m.model_class("", "opus") == "dw"                  # the first wired provider decides
    assert m.model_class(None, " sonnet ") == "claude:sonnet"


def test_registry_dedup_staleness_and_fifo_resume():
    r = m.JobRegistry()
    assert r.pick("", "p", "f", "c") is None
    cand = r.pick("h1", "p1", "general_improvement", "unwired", repo="jarvis")
    assert cand == {"repo": "jarvis", "repo_sha": "h1", "policy_hash": "p1",
                    "prompt_family": "general_improvement", "model_class": "unwired"}
    k = m.job_key("h1", "p1", "general_improvement", "unwired")
    assert not r.is_completed(k, "h1", "p1")
    r.store(k, "h1", "p1")
    assert r.is_completed(k, "h1", "p1")
    assert not r.is_completed(k, "h2", "p1") and k not in r.completed()   # stale: key removed
    r.store(k, "h1", "p1")
    assert not r.is_completed(k, "h1", "p2") and k not in r.completed()
    r.save_interrupted("k1", {"repo_sha": "old"})
    r.save_interrupted("k2", {"repo_sha": "older"})
    r.save_interrupted("k1", {"repo_sha": "old-again"})        # replaced, keeps its place
    assert r.pick("", "", "f", "c") == {"repo_sha": "old-again"}   # resumes even with no HEAD
    assert r.pick("h", "p", "f", "c") == {"repo_sha": "older"}
    assert r.pick("h", "p", "f", "c")["repo_sha"] == "h"


def test_property_a_key_built_from_a_candidate_is_never_stale_for_that_candidate():
    rng = random.Random(53)
    r = m.JobRegistry()
    for _ in range(500):
        c = r.pick(rng.choice(["h1", "h2", "h3"]), rng.choice(["p1", "p2"]),
                   rng.choice(["failure_repair", "general_improvement"]), rng.choice(["dw:q", "unwired"]))
        k = m.job_key(c["repo_sha"], c["policy_hash"], c["prompt_family"], c["model_class"])
        if not r.is_completed(k, c["repo_sha"], c["policy_hash"]):
            r.store(k, c["repo_sha"], c["policy_hash"])
        assert r.is_completed(k, c["repo_sha"], c["policy_hash"])


def test_randomized_gates_against_a_table_model():
    rng = random.Random(30)
    for _ in range(3000):
        g = m.GateInputs(now=1000.0, last_user_return=rng.choice([0.0, 900.0, 950.0, 939.0]),
                         has_dw=rng.random() < 0.3, has_claude=rng.random() < 0.3, local_lane=rng.random() < 0.2,
                         snapshot=rng.random() < 0.8, prime_status=rng.choice(["healthy", "unknown"]),
                         prime_model_loaded=rng.random() < 0.7, prime_uptime_s=rng.choice([0.0, 299.0, 300.0]),
                         idle_s=rng.choice([0.0, 299.0, 300.0, 9999.0]), should_yield=rng.random() < 0.2,
                         compute_minutes=rng.choice([0.0, 119.0, 120.0]))
        legacy = not (g.has_dw or g.has_claude or g.local_lane)
        checks = [
            (g.last_user_return > 0 and g.now - g.last_user_return < 60, "flap_damping"),
            (legacy and not g.snapshot, "no_snapshot"),
            (legacy and g.prime_status != "healthy", "prime_unhealthy"),
            (legacy and not g.prime_model_loaded, "model_not_loaded"),
            (g.idle_s < 300, "user_active"),
            (legacy and g.prime_uptime_s < 300, "vm_cold"),
            (g.should_yield, "resource_yield"),
            (g.compute_minutes >= 120, "budget"),
        ]
        want = next(((False, code) for hit, code in checks if hit), (True, "all_gates_passed"))
        assert m.can_dream(g) == want


# ---------------------------------------------------------------- oracle: the real DreamEngine

def _de():
    return pytest.importorskip("backend.core.ouroboros.consciousness.dream_engine")


_PREFIX = {
    "Flap damping": "flap_damping", "No health snapshot": "no_snapshot", "Prime not healthy": "prime_unhealthy",
    "Prime model not loaded": "model_not_loaded", "User active": "user_active", "VM uptime too short": "vm_cold",
    "ResourceGovernor says yield": "resource_yield", "Dream minutes budget exhausted": "budget",
    "all_gates_passed": "all_gates_passed",
}


def _engine(de, tmp_path, monkeypatch, **kw):
    from backend.core.ouroboros.consciousness.types import ConsciousnessConfig
    from backend.core.ouroboros.consciousness.dream_metrics import DreamMetricsTracker
    for var in ("IDLE_THRESHOLD_S", "REENTRY_COOLDOWN_S", "MAX_MINUTES_PER_DAY"):
        monkeypatch.delenv(f"JARVIS_CONSCIOUSNESS_DREAM_{var}", raising=False)
    mem = types.SimpleNamespace(get_pattern_summary=lambda: types.SimpleNamespace(top_patterns=()))
    return de.DreamEngine(health_cortex=kw.pop("cortex", None), memory_engine=kw.pop("memory", mem),
                          activity_monitor=kw.pop("monitor", None), resource_governor=kw.pop("governor", None),
                          metrics_tracker=DreamMetricsTracker(), config=ConsciousnessConfig.from_env(),
                          persistence_dir=tmp_path / "dreams", **kw)


@pytest.mark.oracle
def test_constants_and_key_match_the_real_engine(monkeypatch):
    de = _de()
    from backend.core.ouroboros.consciousness.types import ConsciousnessConfig, compute_job_key
    for var in ("BASE_S", "MAX_S"):
        monkeypatch.delenv(f"JARVIS_DREAM_EXHAUSTION_BACKOFF_{var}", raising=False)
    for var in ("IDLE_THRESHOLD_S", "REENTRY_COOLDOWN_S", "MAX_MINUTES_PER_DAY"):
        monkeypatch.delenv(f"JARVIS_CONSCIOUSNESS_DREAM_{var}", raising=False)
    cfg = ConsciousnessConfig.from_env()
    assert (cfg.dream_idle_threshold_s, cfg.dream_reentry_cooldown_s, cfg.dream_max_minutes_per_day) == (
        m.DREAM_IDLE_THRESHOLD_S, m.DREAM_REENTRY_COOLDOWN_S, m.DREAM_MAX_MINUTES)
    assert (de._exhaustion_backoff_base_s(), de._exhaustion_backoff_max_s(), de._DREAM_LOOP_INTERVAL_S) == (
        m.BACKOFF_BASE_S, m.BACKOFF_MAX_S, m.LOOP_INTERVAL_S)
    assert de._PROMPT_FAMILY_BY_INSIGHT == m.PROMPT_FAMILY_BY_INSIGHT
    assert (de._PROMPT_FAMILY_NEUTRAL, de._MODEL_CLASS_UNKNOWN) == (m.PROMPT_FAMILY_NEUTRAL, m.MODEL_CLASS_UNKNOWN)
    rng = random.Random(4)
    for _ in range(100):
        parts = ["".join(rng.choice("ab:0f") for _ in range(rng.randint(0, 6))) for _ in range(4)]
        assert m.job_key(*parts) == compute_job_key(*parts)


@pytest.mark.oracle
def test_gates_agree_with_the_real_can_dream(tmp_path, monkeypatch):
    de = _de()
    clock = [0.0]
    monkeypatch.setattr(de, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    rng = random.Random(77)
    for _ in range(400):
        g = m.GateInputs(now=1000.0, last_user_return=rng.choice([0.0, 900.0, 950.0, 940.0]),
                         has_dw=rng.random() < 0.3, has_claude=rng.random() < 0.3, local_lane=rng.random() < 0.2,
                         snapshot=rng.random() < 0.8, prime_status=rng.choice(["healthy", "unknown", "degraded"]),
                         prime_model_loaded=rng.random() < 0.7, prime_uptime_s=rng.choice([0.0, 299.0, 300.0, 5e4]),
                         idle_s=rng.choice([0.0, 299.0, 300.0, 9999.0]), should_yield=rng.random() < 0.2,
                         compute_minutes=rng.choice([0.0, 119.0, 120.0, 400.0]))
        prime = types.SimpleNamespace(status=g.prime_status,
                                      details={"model_loaded": g.prime_model_loaded, "uptime_s": g.prime_uptime_s})
        snap = types.SimpleNamespace(prime=prime) if g.snapshot else None

        async def should_yield(v=g.should_yield):
            return v

        eng = _engine(de, tmp_path, monkeypatch,
                      cortex=types.SimpleNamespace(get_snapshot=lambda s=snap: s),
                      monitor=types.SimpleNamespace(last_activity_s=lambda v=g.idle_s: v),
                      governor=types.SimpleNamespace(should_yield=should_yield),
                      dw_provider=object() if g.has_dw else None,
                      claude_provider=object() if g.has_claude else None)
        monkeypatch.setattr(de, "_local_lane_enabled", lambda v=g.local_lane: v)
        eng._metrics_tracker.record_compute_time(g.compute_minutes)
        eng._last_user_return = g.last_user_return
        clock[0] = g.now
        ok, reason = asyncio.run(eng._can_dream())
        code = next(c for p, c in _PREFIX.items() if reason.startswith(p))
        assert (ok, code) == m.can_dream(g)
        if not ok:
            assert m.emits_dormant(reason) == m.emits_dormant(m.REASONS[code])


@pytest.mark.oracle
def test_derived_axes_and_registry_agree_with_the_real_engine(tmp_path, monkeypatch):
    de = _de()
    from datetime import datetime, timezone
    from backend.core.ouroboros.consciousness.memory_engine import MemoryEngine
    from backend.core.ouroboros.consciousness.types import ImprovementBlueprint, MemoryInsight
    rng = random.Random(8)
    for trial in range(60):
        mem = MemoryEngine(ledger=None, persistence_dir=tmp_path / f"mem{trial}", repo_path=str(tmp_path))
        spec = [(rng.choice(["failure_pattern", "success_pattern", "file_fragility", "timing_pattern", ""]),
                 rng.randint(1, 3), rng.random() < 0.4) for _ in range(rng.randint(0, 14))]
        now = datetime.now(timezone.utc).isoformat()
        mem._insights = [MemoryInsight(insight_id=str(i), category=c, content="x", confidence=0.5, evidence_count=e,
                                       last_seen_utc="2020-01-01T00:00:00+00:00" if x else now)
                         for i, (c, e, x) in enumerate(spec)]
        dw = rng.choice([None, "", " Qwen "])
        cl = rng.choice([None, "", "opus"])
        eng = _engine(de, tmp_path, monkeypatch, memory=mem,
                      dw_provider=None if dw is None else types.SimpleNamespace(_model=dw),
                      claude_provider=None if cl is None else types.SimpleNamespace(_model=cl))
        assert eng._derive_prompt_family() == m.prompt_family(spec)
        assert eng._derive_model_class() == m.model_class(dw, cl)

    eng = _engine(de, tmp_path, monkeypatch)
    reg = m.JobRegistry()
    fields = dict(title="t", description="", category="c", priority_score=0.5, target_files=(), estimated_effort="small",
                  estimated_cost_usd=0.01, repo="jarvis", computed_at_utc="", ttl_hours=24.0, model_used="m",
                  oracle_neighborhood={}, suggested_approach="", risk_assessment="")
    for _ in range(600):
        op = rng.random()
        head, pol = rng.choice(["", "h1", "h2"]), rng.choice(["", "p1", "p2"])
        key = rng.choice(["k1", "k2", "k3"])
        if op < 0.25:
            eng._blueprints[key] = ImprovementBlueprint(blueprint_id=key, repo_sha=head, policy_hash=pol, **fields)
            eng._completed_keys.add(key)
            reg.store(key, head, pol)
        elif op < 0.5:
            assert eng._is_job_completed(key, head, pol) == reg.is_completed(key, head, pol)
        elif op < 0.7:
            cand = {"repo_sha": head, "n": rng.random()}
            eng._save_interrupted(key, cand)
            reg.save_interrupted(key, cand)
        else:
            eng._current_head, eng._current_policy_hash = head, pol
            assert eng._pick_candidate() == reg.pick(head, pol, "general_improvement", "unwired",
                                                     repo=eng._repo_name())
        assert eng._completed_keys == set(reg.completed())
