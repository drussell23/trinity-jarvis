"""Heavy-reasoner slice — reasoning progress, adaptive think budgets, success-rate
promotion and the deep-reasoner route policy.

Grounded in a live probe of Kimi K3.1-Pro on DoubleWord realtime (2026-11-06):
936 ``reasoning_content`` chunks over 194.7 s, longest gap 3.1 s, then 101
``content`` chunks over 11.8 s. Before this slice the stream reader saw none of
that thinking, the stall budget was a flat 90 s, the attempt budget capped a heavy
model at 75 s, a cut-off thinker was zero-shot banned, and promotion demanded
sub-200 ms latency.
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import reasoning_stream as rsm
from backend.core.ouroboros.governance.reasoning_stream import (
    DeltaParts,
    ReasoningLatencyLedger,
    ReasoningStreamState,
    StreamPhase,
    attempt_runway_s,
    reasoner_route_eligible,
    split_delta,
    think_budget_s,
)

K3 = "moonshotai/Kimi-K3.1-Pro"
QWEN = "Qwen/Qwen3.5-35B-A3B"


@pytest.fixture(autouse=True)
def _hermetic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated ledgers, default knobs, and a controlled effort floor (the real one
    reads the catalog cache and the learned profile from disk)."""
    for v in ("JARVIS_DW_COGNITIVE_STALL_S", "JARVIS_STREAM_RUPTURE_TIMEOUT_THINKING_S",
              "JARVIS_PRIMARY_HEAVY_TTFT_SCALAR", "JARVIS_DW_REASONING_CENSORED_GROWTH",
              "JARVIS_DW_REASONING_DELTA_FIELDS", "JARVIS_DW_PROMOTION_SUCCESS_RATE_FLOOR",
              "JARVIS_DW_PROMOTION_SUCCESS_RATE_Z", "JARVIS_DW_PROMOTION_OUTCOME_WINDOW",
              "JARVIS_ADAPTIVE_HEAVY_MODEL_MARKERS"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("JARVIS_DW_REASONING_LATENCY_PATH", str(tmp_path / "rl.json"))
    monkeypatch.setenv("JARVIS_DW_PROMOTION_LEDGER_PATH", str(tmp_path / "pl.json"))
    floors: dict = {}
    monkeypatch.setattr(rsm, "_min_effort_floor", lambda mid: floors.get(mid, "none"))
    rsm.reset_reasoning_latency_ledger_for_tests(ReasoningLatencyLedger())
    yield floors
    rsm.reset_reasoning_latency_ledger_for_tests(None)


def _ledger() -> ReasoningLatencyLedger:
    return rsm.get_reasoning_latency_ledger()


# ---------------------------------------------------------------------------
# 1. Delta normalisation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("delta,content,reasoning", [
    ({"content": "x = 1"}, "x = 1", ""),
    ({"reasoning": "think"}, "", "think"),                       # DW Qwen
    ({"reasoning_content": "think"}, "", "think"),               # Moonshot K3
    ({"reasoning_details": [{"text": "a"}, {"text": "b"}]}, "", "ab"),
    ({"thinking": {"thinking": "t"}}, "", "t"),                  # structured part
    ({"reasoning_content": "r", "content": "c"}, "c", "r"),      # both in one chunk
    ({"content": None, "reasoning_content": None}, "", ""),
    ({"role": "assistant"}, "", ""),
    ({}, "", ""),
])
def test_split_delta_shapes(delta, content, reasoning):
    p = split_delta(delta)
    assert (p.content, p.reasoning) == (content, reasoning)
    assert p.progress == bool(content or reasoning)


def test_split_delta_never_raises_on_garbage():
    for junk in (None, "str", 5, [1, 2], {"reasoning_content": object()}):
        assert split_delta(junk) == DeltaParts()


def test_reasoning_fields_extend_by_env_without_replacing(monkeypatch):
    monkeypatch.setenv("JARVIS_DW_REASONING_DELTA_FIELDS", "chain_of_thought, content ,")
    fields = rsm.reasoning_delta_fields()
    assert fields[:4] == ("reasoning", "reasoning_content", "reasoning_details", "thinking")
    assert "chain_of_thought" in fields and "content" not in fields
    assert split_delta({"chain_of_thought": "x"}).reasoning == "x"


def test_delta_of_tolerates_missing_choices():
    assert rsm.delta_of({"choices": []}) == {}
    assert rsm.delta_of({"choices": [{"delta": {"content": "a"}}]}) == {"content": "a"}
    assert rsm.delta_of(None) == {}


# ---------------------------------------------------------------------------
# 2. Stream state machine (the edge cases the mandate names)
# ---------------------------------------------------------------------------

R, C = DeltaParts(reasoning="r"), DeltaParts(content="c")


def test_phases_and_think_time():
    s = ReasoningStreamState(0.0)
    assert s.phase is StreamPhase.AWAITING and s.rupture_phase() == "ttft"
    s.observe(R, 1.5)
    assert s.phase is StreamPhase.REASONING and s.rupture_phase() == "inter_chunk"
    s.observe(C, 196.0)
    assert s.phase is StreamPhase.ANSWERING
    assert s.think_s() == pytest.approx(194.5)


def test_stall_only_while_thinking_with_no_answer():
    s = ReasoningStreamState(0.0)
    s.observe(R, 0.0)
    assert not s.stalled(80.0, 90.0)
    assert s.stalled(91.0, 90.0)
    assert not s.stalled(10_000.0, 0.0)          # 0 disables (operator opt-out)
    s.observe(C, 100.0)
    assert not s.stalled(10_000.0, 90.0)         # answer started: never a stall


def test_interleaved_thinking_after_answer_is_progress_not_regression():
    s = ReasoningStreamState(0.0)
    s.observe(R, 1.0); s.observe(C, 5.0); s.observe(R, 6.0); s.observe(R, 7.0)
    assert s.phase is StreamPhase.ANSWERING
    assert s.think_s() == pytest.approx(4.0)     # think time frozen at first answer
    assert s.last_progress_at == 7.0


def test_both_parts_in_one_chunk_gives_zero_not_negative_think():
    s = ReasoningStreamState(0.0)
    s.observe(DeltaParts(content="c", reasoning="r"), 3.0)
    assert s.think_s() == 0.0 and s.phase is StreamPhase.ANSWERING


def test_silence_after_thinking_is_not_a_cognitive_stall():
    """Thinking stops, no answer: the state machine reports no stall for silence it
    cannot see; the transport watchdog (armed by progress) owns that case."""
    s = ReasoningStreamState(0.0)
    s.observe(R, 1.0)
    assert s.rupture_phase() == "inter_chunk"
    assert s.cut_while_reasoning()               # if cut now: censored sample
    s.mark_completed()
    assert not s.cut_while_reasoning()           # model ended it: not censored


def test_k3_probe_replay_survives_its_budget_but_not_the_flat_90s():
    """Replay the probe's timeline: 936 thinking chunks to 194.7 s, then the answer."""
    _ledger().record_censored(K3, 75.0)          # first attempt was cut at the 75 s cap
    budget = think_budget_s(K3)
    s = ReasoningStreamState(0.0)
    t, stalled_flat, stalled_adaptive = 1.57, False, False
    for _ in range(936):
        s.observe(R, t)
        stalled_flat |= s.stalled(t, 90.0)
        stalled_adaptive |= s.stalled(t, budget)
        t += 194.7 / 936
    s.observe(C, 196.27)
    assert stalled_flat, "the legacy flat 90 s would have cut K3 mid-thought"
    assert not stalled_adaptive, f"adaptive budget {budget:.0f}s must fit 195 s"
    assert s.think_s() == pytest.approx(194.7, abs=0.5)


# ---------------------------------------------------------------------------
# 3. Budgets
# ---------------------------------------------------------------------------

def test_non_reasoner_keeps_the_legacy_floor():
    assert think_budget_s(QWEN) == 90.0
    assert attempt_runway_s(QWEN, 75.0) == 75.0


def test_floor_zero_disables_the_watchdog(monkeypatch):
    monkeypatch.setenv("JARVIS_DW_COGNITIVE_STALL_S", "0")
    _ledger().record_censored(K3, 50.0)
    assert think_budget_s(K3) == 0.0
    assert attempt_runway_s(K3, 75.0) == 75.0


def test_declared_reasoner_cold_start_uses_heavy_prior(_hermetic):
    _hermetic[K3] = "high"                       # catalog: cannot turn thinking off
    assert think_budget_s(K3) == pytest.approx(90.0 * 2.5)   # existing heavy scalar
    assert attempt_runway_s(K3, 75.0) == pytest.approx(225.0 + 75.0)


def test_censored_sample_grows_budget_geometrically_up_to_ceiling():
    _ledger().record_censored(K3, 200.0)
    assert think_budget_s(K3) == pytest.approx(300.0)      # 200 × 1.5
    _ledger().record_censored(K3, 300.0)
    assert think_budget_s(K3) == pytest.approx(360.0)      # clamped: thinking ceiling


def test_ceiling_and_growth_are_env_tunable(monkeypatch):
    monkeypatch.setenv("JARVIS_STREAM_RUPTURE_TIMEOUT_THINKING_S", "500")
    monkeypatch.setenv("JARVIS_DW_REASONING_CENSORED_GROWTH", "2")
    _ledger().record_censored(K3, 200.0)
    assert think_budget_s(K3) == pytest.approx(400.0)
    monkeypatch.setenv("JARVIS_DW_REASONING_CENSORED_GROWTH", "0.5")   # invalid → 1.5
    assert think_budget_s(K3) == pytest.approx(300.0)


def test_learned_envelope_takes_over_and_supersedes_censored():
    led = _ledger()
    led.record_censored(K3, 120.0)
    for think in (190.0, 195.0, 200.0, 198.0):
        led.record_completed(K3, think, 12.0)
    assert led.censored_s(K3) == 0.0             # superseded by longer completions
    env = led.think_envelope_s(K3)
    assert env is not None and env >= 190.0
    assert think_budget_s(K3) >= 195.0
    assert led.answer_envelope_s(K3) == pytest.approx(12.0, rel=0.2)
    # runway = think budget + learned answer phase, not the legacy budget
    assert attempt_runway_s(K3, 75.0) == pytest.approx(think_budget_s(K3) + led.answer_envelope_s(K3))


def test_a_fast_reasoner_is_not_inflated():
    """Qwen reasons ~25 s: its budget stays at the floor (no runaway widening)."""
    for t in (21.0, 25.0, 34.0, 28.0):
        _ledger().record_completed(QWEN, t, 8.0)
    assert think_budget_s(QWEN) == pytest.approx(90.0)


def test_ledger_persists_and_survives_a_corrupt_file(tmp_path):
    p = tmp_path / "rl2.json"
    a = ReasoningLatencyLedger(p)
    a.record_completed(K3, 195.0, 12.0)
    a.record_censored(K3, 400.0, op_id="op-abc")
    b = ReasoningLatencyLedger(p)
    assert b.has_reasoning_evidence(K3) and b.censored_s(K3) == 400.0
    p.write_text("{not json")
    c = ReasoningLatencyLedger(p)
    assert not c.has_reasoning_evidence(K3)      # starts fresh, never raises


def test_was_cut_while_reasoning_matches_short_op_ids():
    _ledger().record_censored(K3, 75.0, op_id="op-0123456789abcdef-xyz")
    assert _ledger().was_cut_while_reasoning(K3, "op-0123456789abc")
    assert not _ledger().was_cut_while_reasoning(K3, "op-other")
    assert not _ledger().was_cut_while_reasoning(QWEN, "op-0123456789abc")


# ---------------------------------------------------------------------------
# 4. Deep-reasoner classification and route policy
# ---------------------------------------------------------------------------

def test_deep_reasoner_by_evidence_or_top_effort(_hermetic):
    assert not rsm.is_deep_reasoner(K3)
    _ledger().record_censored(K3, 120.0)         # thinks longer than the 90 s floor
    assert rsm.is_deep_reasoner(K3)
    _hermetic["openai/gpt-oss-120b"] = "low"     # forced thinking, but shallow
    assert rsm.is_reasoning_model("openai/gpt-oss-120b")
    assert not rsm.is_deep_reasoner("openai/gpt-oss-120b")
    _hermetic["x/locked"] = "high"
    assert rsm.is_deep_reasoner("x/locked")


@pytest.mark.parametrize("route,denied,ok", [
    ("complex", False, True), ("standard", False, False), ("standard", True, True),
    ("immediate", False, False), ("voice", False, False),
    ("background", False, False), ("speculative", False, False), ("", False, False),
])
def test_route_policy_and_kimi_delegation(route, denied, ok):
    from backend.core.ouroboros.governance.kimi_provider import kimi_route_eligible
    assert reasoner_route_eligible(route, dw_rt_denied=denied) is ok
    assert kimi_route_eligible(route, dw_rt_denied=denied) is ok


# ---------------------------------------------------------------------------
# 5. Success-rate promotion (replaces the 200 ms gate for deep reasoners)
# ---------------------------------------------------------------------------

def _pl():
    from backend.core.ouroboros.governance.dw_promotion_ledger import PromotionLedger
    led = PromotionLedger()
    led.load()
    return led


def test_wilson_minimum_is_derived_not_declared():
    from backend.core.ouroboros.governance import dw_promotion_ledger as pl
    assert pl.min_outcomes_for_floor() == 11
    assert pl.wilson_lower_bound(11, 11) >= 0.8 > pl.wilson_lower_bound(10, 10)
    assert pl.wilson_lower_bound(0, 0) == 0.0
    assert pl.min_outcomes_for_floor(0.9, 1.96) == 35


def test_deep_reasoner_promotes_on_success_rate_despite_slow_latency():
    _ledger().record_censored(K3, 150.0)         # deep reasoner by evidence
    led = _pl()
    led.register_quarantine(K3)
    for _ in range(11):
        led.record_success(K3, 195_000)          # 195 s "latency": the old gate's death
        led.record_outcome(K3, ok=True)
    assert led.is_eligible_for_promotion(K3)
    assert led.promote(K3)


def test_one_failure_delays_promotion_until_the_bound_recovers():
    _ledger().record_censored(K3, 150.0)
    led = _pl()
    led.register_quarantine(K3)
    led.record_outcome(K3, ok=False)
    for _ in range(11):
        led.record_outcome(K3, ok=True)
    assert not led.is_eligible_for_promotion(K3)  # 11/12: LB below 0.8
    n = 11
    while not led.success_rate_proven(K3):
        led.record_outcome(K3, ok=True); n += 1
        assert n < 40
    assert led.is_eligible_for_promotion(K3)


def test_non_reasoner_keeps_the_legacy_latency_gate():
    led = _pl()
    led.register_quarantine(QWEN)
    for _ in range(11):
        led.record_success(QWEN, 5_000)
        led.record_outcome(QWEN, ok=True)
    assert not led.is_eligible_for_promotion(QWEN)   # 5 s > 200 ms: unchanged


def test_recording_an_outcome_never_quarantines_a_model():
    """In this ledger a record's existence means "quarantined unless promoted"; an
    outcome must not create one (a healthy model would drop to SPECULATIVE)."""
    led = _pl()
    led.record_outcome(QWEN, ok=True)
    assert not led.is_quarantined(QWEN)
    assert led.snapshot(QWEN) is None
    assert led.outcome_history(QWEN) == (1,)


def test_outcomes_persist_and_pre_slice_files_still_load(tmp_path):
    from backend.core.ouroboros.governance.dw_promotion_ledger import PromotionLedger
    path = tmp_path / "pl.json"
    a = PromotionLedger(path=path)
    a.load()
    a.register_quarantine(K3)
    a.record_outcome(K3, ok=True); a.record_outcome(K3, ok=False)
    a.save()
    b = PromotionLedger(path=path); b.load()
    assert b.outcome_history(K3) == (1, 0) and b.is_quarantined(K3)
    raw = json.loads(path.read_text())
    raw.pop("outcomes")                          # a file written before this slice
    path.write_text(json.dumps(raw))
    c = PromotionLedger(path=path); c.load()
    assert c.is_quarantined(K3) and c.outcome_history(K3) == ()


# ---------------------------------------------------------------------------
# 6. Classifier: route policy + probation
# ---------------------------------------------------------------------------

def _card(mid, params, out_price=None):
    from backend.core.ouroboros.governance.dw_catalog_client import ModelCard
    return ModelCard(model_id=mid, family=mid.split("/")[0].lower(), parameter_count_b=params,
                     context_window=None, pricing_in_per_m_usd=None,
                     pricing_out_per_m_usd=out_price, supports_streaming=True,
                     raw_metadata_json="{}")


def _classify(*cards):
    from backend.core.ouroboros.governance.dw_catalog_classifier import DwCatalogClassifier
    from backend.core.ouroboros.governance.dw_catalog_client import CatalogSnapshot
    led = _pl()
    return led, DwCatalogClassifier().classify(CatalogSnapshot(1.0, tuple(cards)), led)


def test_unproven_deep_reasoner_ranks_last_on_complex_only():
    _ledger().record_censored(K3, 150.0)
    led, out = _classify(_card(K3, 2800.0), _card("Qwen/Qwen3.5-397B-A17B", 397.0))
    assert out.for_route("complex") == ("Qwen/Qwen3.5-397B-A17B", K3)   # probation
    for r in ("standard", "background", "speculative"):
        assert K3 not in out.for_route(r)


def test_proven_deep_reasoner_ranks_on_merit():
    _ledger().record_censored(K3, 150.0)
    led = _pl()
    for _ in range(11):
        led.record_outcome(K3, ok=True)
    led.save()
    _, out = _classify(_card(K3, 2800.0), _card("Qwen/Qwen3.5-397B-A17B", 397.0))
    assert out.for_route("complex")[0] == K3


def test_quarantined_deep_reasoner_gets_a_complex_landing_pad():
    """Ambiguous metadata quarantines a model to SPECULATIVE, which the route policy
    closes to deep reasoners; probation on COMPLEX is its way to earn promotion."""
    mid = "moonshotai/mystery-reasoner"
    _ledger().record_censored(mid, 150.0)
    _, out = _classify(_card(mid, None))
    assert mid in out.for_route("complex")
    assert mid not in out.for_route("speculative")


def test_non_reasoner_ranking_is_unchanged():
    _, out = _classify(_card("Qwen/Qwen3.5-397B-A17B", 397.0), _card("z/Big-500B", 500.0))
    assert set(out.for_route("complex")) == {"Qwen/Qwen3.5-397B-A17B", "z/Big-500B"}


def test_catalog_knows_k3_size():
    from backend.core.ouroboros.governance.dw_catalog_client import parse_parameter_count
    assert parse_parameter_count("moonshotai/kimi-k3") == 2800.0
    assert parse_parameter_count(K3) == 2800.0
    assert parse_parameter_count("moonshotai/Kimi-K2.6") == 1000.0


# ---------------------------------------------------------------------------
# 7. Candidate-generator seams
# ---------------------------------------------------------------------------

def test_primary_budget_gives_a_reasoner_its_runway(_hermetic):
    from backend.core.ouroboros.governance.candidate_generator import CandidateGenerator
    legacy = CandidateGenerator._compute_primary_budget(1000.0, model_id=QWEN)
    _hermetic[K3] = "high"
    k3 = CandidateGenerator._compute_primary_budget(1000.0, model_id=K3)
    assert legacy <= 75.0 + 1e-6
    assert k3 >= 225.0, "K3 needs its think budget, not the 75 s heavy cap"
    # still bound by the op's deadline and the fallback reserve
    assert CandidateGenerator._compute_primary_budget(120.0, model_id=K3) < 120.0


def test_adaptive_tier0_timeout_gives_a_reasoner_its_runway(_hermetic):
    from backend.core.ouroboros.governance import candidate_generator as cg
    base = cg._compute_adaptive_tier0_timeout_s(prompt_chars=9000, model_id=K3)
    _hermetic[K3] = "high"
    assert cg._compute_adaptive_tier0_timeout_s(prompt_chars=9000, model_id=K3) > base
    assert cg._compute_adaptive_tier0_timeout_s(prompt_chars=9000, model_id=QWEN) == \
        cg._compute_adaptive_tier0_timeout_s(prompt_chars=9000, model_id=QWEN)


def test_zero_shot_ban_spares_a_model_cut_mid_thought():
    from backend.core.ouroboros.governance import candidate_generator as cg
    _ledger().record_censored(K3, 75.0, op_id="op-0123456789abcdef")
    assert cg._cut_while_reasoning(K3, "op-0123456789abc")
    assert not cg._cut_while_reasoning(QWEN, "op-0123456789abc")
    src = inspect.getsource(cg)
    assert "and not _cut_while_reasoning(model_id, op_id_short)" in src


# ---------------------------------------------------------------------------
# 8. Provider wiring
# ---------------------------------------------------------------------------

def test_stream_loop_wiring_pins():
    from backend.core.ouroboros.governance import doubleword_provider as dw
    src = inspect.getsource(dw.DoublewordProvider._generate_realtime)
    assert "_split_sse_delta(_sse_delta_of(chunk))" in src
    assert "_think_budget_s(_effective_model)" in src
    assert "_rs.stalled(" in src and "_cognitive_stall_s > 0" in src
    assert "_rs.rupture_phase()" in src
    # every exit learns: cancellation (no outcome), transport stall, cognitive
    # stall, server error, and normal end
    assert src.count("self._note_reasoning_stream_end(") == 5
    assert "except asyncio.CancelledError:" in src and "model_fault=None" in src


def test_stream_end_hook_records_outcomes_and_censored(monkeypatch):
    from backend.core.ouroboros.governance import doubleword_provider as dw
    outcomes = []

    class _L:
        def record_outcome(self, mid, *, ok):
            outcomes.append((mid, ok))

    import backend.core.ouroboros.governance.dw_discovery_runner as dr
    monkeypatch.setattr(dr, "_get_or_create_ledger", lambda: _L())
    s = ReasoningStreamState(0.0)
    s.observe(R, 1.0)
    dw.DoublewordProvider._note_reasoning_stream_end(s, model_id=K3, op_id="op-1",
                                                     model_fault=None)
    assert _ledger().censored_s(K3) > 0 and outcomes == []    # our budget: no outcome
    s2 = ReasoningStreamState(0.0)
    s2.observe(R, 1.0); s2.observe(C, 2.0); s2.mark_completed()
    dw.DoublewordProvider._note_reasoning_stream_end(s2, model_id=K3, model_fault=False)
    dw.DoublewordProvider._note_reasoning_stream_end(None, model_id=K3, model_fault=True)
    assert outcomes == [(K3, True), (K3, False)]


class TestHealthProbeCountsThinking:
    @pytest.fixture(autouse=True)
    def _aegis(self, monkeypatch):
        from backend.core.ouroboros.governance import doubleword_provider as dwp

        async def _auth():
            return {}

        async def _lease(**kw):
            return {}
        monkeypatch.setattr(dwp, "_aegis_dw_session_auth_header", _auth)
        monkeypatch.setattr(dwp, "_aegis_acquire_call_lease", _lease)
        monkeypatch.setattr(dwp, "_aegis_merge_lease_headers", lambda a, b: {})
        monkeypatch.delenv("JARVIS_GRID_STABILITY_MIN_TOKENS", raising=False)

    async def test_thinking_only_stream_is_stable(self):
        from tests.governance.test_slice243_dw_stream_probe import _FakeResp, _MockDW
        line = lambda f, t: ('data: {"choices":[{"delta":{"%s":"%s"}}]}\n' % (f, t)).encode()  # noqa: E731
        resp = _FakeResp([line("reasoning_content", "hm"), line("reasoning_content", "so"),
                          line("reasoning_content", "ok"), b"data: [DONE]\n", b""])
        assert await _MockDW(resp).stream_health_probe() is True
