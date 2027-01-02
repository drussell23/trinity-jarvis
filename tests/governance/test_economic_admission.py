"""A paid call is held at a prediction, and being unable to pay is never a provider fault.

The live case (bt-2026-12-03-185656): a trivial owner goal under a $0.40
session budget was refused at a flat ``est=$0.5000``, the refusal tripped
``circuit_breaker_tripped:terminal_structural``, was recorded as
``all_providers_exhausted`` and parked the operation in a provider cooldown.

Nothing here reaches a provider: the lanes are stand-ins that go through the
real gates (the session-budget preflight, the metered paid seam, the spend
ledger in ``tmp_path``).
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.core import paid_prices as pp
from backend.core import policy_file
from backend.core import spend_estimate as se
from backend.core import spend_ledger as sl
from backend.core import voice_brain_lane as lane
from backend.core.ouroboros.governance import candidate_generator as cg
from backend.core.ouroboros.governance import claude_circuit_breaker as ccb
from backend.core.ouroboros.governance import economic_admission as ea
from backend.core.ouroboros.governance import metered_claude as mc
from backend.core.ouroboros.governance import paid_lanes
from backend.core.ouroboros.governance import session_budget_authority as sba
from backend.core.ouroboros.governance.phase_runners.generate_runner import economic_terminal

M = 1_000_000
SONNET, GLM = "claude-sonnet-5-5", "zai-org/GLM-5.3"
WORDS = [{"role": "user", "content": "x" * 4000}]
SAFETY = 1.25                           # allocator.reserve_safety_factor
COLD_OUTPUT = 3072                      # allocator.cold_start: 2048 tokens x 1.5


@pytest.fixture(autouse=True)
def gates(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    ccb.reset_singleton_for_tests()                          # another test may have left Claude's breaker open
    monkeypatch.setenv("JARVIS_DW_SURFACE_HEALTH_PATH", str(tmp_path / "dw_surface_health.json"))
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    for env in ("JARVIS_CLAUDE_DAILY_CAP_USD", "JARVIS_DW_DAILY_CAP_USD", "JARVIS_CLAUDE_ENABLED", "JARVIS_DW_ENABLED",
                paid_lanes.MASTER_ENV, "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_PROVIDER_DOUBLEWORD_DISABLED"):
        monkeypatch.delenv(env, raising=False)
    se.reset()
    sba.reset_for_tests()
    yield path
    sba.reset_for_tests()
    se.reset()
    asyncio.run(sl.close_ledger())


def run(coro):
    return asyncio.run(coro)


def rows(path):
    with sqlite3.connect(str(path)) as db:
        return db.execute("SELECT model, state, reserved_usd, actual_usd, detail FROM holds ORDER BY created_at").fetchall()


_POLICY_SECTION = policy_file.section


def allocator(monkeypatch, **changes):
    """The policy file's allocator section with *changes* (None removes a key)."""
    real = _POLICY_SECTION
    section = dict(real("allocator"))
    for key, value in changes.items():
        if value is None:
            section.pop(key, None)
        else:
            section[key] = value
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == "allocator" else real(name))
    se.reset()


async def call(model=GLM, provider="doubleword", *, job="t", max_out=16000, output=None, emitted=0, admit=None,
               sent=True, prompt=1000):
    """One paid call through the real seam; *output* is what its provider reports."""
    async with lane.paid_call(provider, model, job=job, payload=WORDS, max_output_tokens=max_out, admit=admit) as paid:
        if sent:
            paid.sent()
        if emitted:
            paid.emitted("y" * emitted)
        if output is not None:
            paid.report(pp.Usage(input=prompt, output=output))
        return paid


def glm(prompt, output):
    return (prompt * 1.40 + output * 4.40) / M


PROMPT = lane.prompt_ceiling_tokens(WORDS)


# ------------------------------------------------------------------ the estimate
def test_cold_start_holds_the_policy_prior_widened_not_the_output_cap():
    paid = run(call(output=300))
    assert (paid.estimate.basis, paid.estimate.output_tokens) == (se.PRIOR, COLD_OUTPUT)
    assert paid.hold.reserved_usd == pytest.approx(SAFETY * glm(PROMPT, COLD_OUTPUT))
    assert paid.estimate.ceiling_usd == pytest.approx(glm(PROMPT, 16000)) and paid.hold.reserved_usd < paid.estimate.ceiling_usd


def test_a_prediction_never_exceeds_the_calls_own_output_cap():
    paid = run(call(max_out=500, output=100))
    assert paid.estimate.output_tokens == 500
    assert paid.hold.reserved_usd == pytest.approx(glm(PROMPT, 500)) == pytest.approx(paid.estimate.ceiling_usd)


def test_a_class_with_history_is_held_at_the_policy_quantile_of_what_it_reported():
    async def scenario():
        for output in range(100, 1001, 100):            # ten settled calls: 100 .. 1000 tokens
            await call(output=output)
        se.reset()
        return await call(output=100)
    paid = run(scenario())
    assert paid.estimate.basis == "calibrated:class" and paid.estimate.samples == 10
    assert paid.estimate.output_tokens == 900            # the 0.9 quantile (nearest rank), not the max or the mean
    assert paid.hold.reserved_usd == pytest.approx(SAFETY * glm(PROMPT, 900))


def test_too_little_history_is_still_cold(monkeypatch):
    async def scenario():
        for _ in range(4):                               # allocator.min_samples is 5
            await call(output=100)
        se.reset()
        four = await call(output=100)
        se.reset()
        return four, await call(output=100)
    four, five = run(scenario())
    assert four.estimate.basis == se.PRIOR
    assert (five.estimate.basis, five.estimate.output_tokens) == ("calibrated:class", 100)


def test_the_narrowest_slice_of_history_with_enough_calls_wins():
    async def scenario():
        with se.class_scope("immediate:trivial"):
            for _ in range(5):
                await call(output=50)
        for _ in range(5):
            await call(output=2000)
        se.reset()
        with se.class_scope("immediate:trivial"):
            same_class = await call(output=50)
        with se.class_scope("complex:heavy_code"):
            same_job = await call(output=50)
        other_model = await call("deepseek-ai/DeepSeek-V4.1-Flash", output=50)
        return same_class, same_job, other_model
    same_class, same_job, other_model = run(scenario())
    assert (same_class.estimate.basis, same_class.estimate.output_tokens) == ("calibrated:class", 50)
    assert same_class.estimate.task_class == "t|immediate:trivial"
    assert (same_job.estimate.basis, same_job.estimate.output_tokens) == ("calibrated:job", 2000)
    assert (other_model.estimate.basis, other_model.estimate.output_tokens) == ("calibrated:job_any_model", 2000)


def test_another_jobs_history_teaches_this_job_nothing():
    async def scenario():
        for _ in range(6):
            await call(job="other", output=10)
        se.reset()
        return await call(job="t", output=10)
    assert run(scenario()).estimate.basis == se.PRIOR


def test_only_a_providers_own_report_is_history(gates):
    async def scenario():
        for _ in range(5):
            await call(emitted=40)                       # cut short: settled at an estimate, no report
        await call(sent=False)                           # never sent: released
        await call(output=700)
        async with lane.paid_call("doubleword", GLM, job="t", payload=WORDS, max_output_tokens=900) as cached:
            cached.sent()
            cached.report(pp.Usage(input=300, cache_read=700, cache_write=(("5m", 50),), output=80))
        return await sl.settled_usage("t", limit=50, max_age_s=3600)
    found = run(scenario())
    assert found == [(GLM, "t", 1050, 80), (GLM, "t", 1000, 700)]      # the whole prompt, however it was billed


def test_history_is_bounded_by_count_and_age_newest_first(gates):
    async def scenario():
        for output in (1, 2, 3):
            await call(output=output)
    run(scenario())
    assert [r[3] for r in run(sl.settled_usage("t", limit=2, max_age_s=3600))] == [3, 2]
    run(sl.close_ledger())
    with sqlite3.connect(str(gates)) as db:
        db.execute("UPDATE holds SET closed_at = closed_at - 7200 WHERE actual_usd = (SELECT MIN(actual_usd) FROM holds)")
    assert sorted(r[3] for r in run(sl.settled_usage("t", limit=50, max_age_s=3600))) == [2, 3]


def test_one_read_of_history_serves_until_its_ttl(monkeypatch):
    reads = []
    real = sl.settled_usage

    async def counted(job, **kw):
        reads.append(job)
        return await real(job, **kw)
    monkeypatch.setattr(sl, "settled_usage", counted)

    async def scenario():
        await call(output=10)
        await call(output=10)
    run(scenario())
    assert reads == ["t"]
    allocator(monkeypatch, calibration_ttl_s=0)
    run(scenario())
    assert reads == ["t", "t", "t"]


def test_under_use_is_given_back_and_over_use_is_billed_as_reported(gates):
    async def scenario():
        under = await call(output=300)
        after_under = await sl.standing("doubleword")
        over = await call(output=9000)
        return under, after_under, over, await sl.standing("doubleword")
    under, after_under, over, after = run(scenario())
    assert (after_under.spent_usd, after_under.held_usd) == (pytest.approx(glm(1000, 300)), 0.0)
    assert after_under.spent_usd < under.hold.reserved_usd
    assert after.spent_usd == pytest.approx(glm(1000, 300) + glm(1000, 9000)) and after.held_usd == 0.0
    assert glm(1000, 9000) > over.hold.reserved_usd      # a report is what was billed, above the hold
    kept = json.loads(rows(gates)[1][4])
    assert kept["class"] == "t" and kept["usage"]["output"] == 9000
    assert kept["estimate"] == {"usd": round(over.hold.reserved_usd, 6), "output": COLD_OUTPUT, "basis": se.PRIOR,
                                "samples": 0}


def test_a_stream_cut_short_past_its_prediction_is_settled_at_what_it_wrote_within_the_cap(gates):
    paid = run(call(emitted=10_000))
    [(_model, state, reserved, actual, detail)] = rows(gates)
    assert state == "settled" and json.loads(detail)["settled_at"]
    assert actual == pytest.approx(glm(PROMPT, 10_000)) and actual > reserved
    run(call(max_out=4000, emitted=10_000))
    assert rows(gates)[1][3] == pytest.approx(glm(PROMPT, 4000))          # never above the most it could cost

    async def reported_a_bigger_prompt():
        async with lane.paid_call("doubleword", GLM, job="t", payload=WORDS, max_output_tokens=4000) as paid:
            paid.sent()
            paid.report_input(pp.Usage(input=PROMPT * 3))
            paid.emitted("y" * 10_000)
    run(reported_a_bigger_prompt())
    assert rows(gates)[2][3] == pytest.approx(glm(PROMPT, 4000))


def test_a_report_that_cannot_be_priced_is_settled_at_the_most_the_call_could_cost(gates):
    async def scenario():
        async with lane.paid_call("claude", SONNET, job="t", payload=WORDS, max_output_tokens=16000) as paid:
            paid.sent()
            paid.report(pp.Usage(input=10, output=10, cache_write=(("7d", 5),)))      # no such cache TTL is priced
            return paid
    paid = run(scenario())
    [(_model, state, reserved, actual, _detail)] = rows(gates)
    assert state == "settled" and actual == pytest.approx(paid.estimate.ceiling_usd) and actual > reserved


def test_with_the_policy_off_or_unsound_every_call_is_held_at_its_ceiling(monkeypatch):
    for change in ({"enabled": False}, {"reserve_quantile": 0}, {"reserve_quantile": 1.5}, {"min_samples": 0},
                   {"history": 1}, {"cold_start": {"output_tokens": 0, "prompt_tokens": 8000, "widen": 1.5}},
                   {"cold_start": {"output_tokens": 2048, "prompt_tokens": 8000, "widen": 0.5}},
                   {"cold_start": {"output_tokens": 2048, "prompt_tokens": -1, "widen": 1.5}},
                   {"cold_start": None}):
        allocator(monkeypatch, **change)
        assert se.policy().enabled is False, change
        paid = run(call(output=10))
        assert paid.estimate.basis == se.CEILING and paid.hold.reserved_usd == pytest.approx(glm(PROMPT, 16000)), change
        assert se.least_usd("doubleword", GLM, 0.50) == 0.50
        assert run(se.forecast("doubleword", GLM, job="t")) is None


def test_a_job_held_at_its_ceiling_is_never_held_at_a_prediction(monkeypatch):
    """Speculative and preemptible calls (sight's hedge leg, a superseded look): a leg cut off
    before its provider reports usage is settled at its hold, so the hold must be the most it
    can cost. Other jobs keep their predictions."""
    allocator(monkeypatch, hold_at_ceiling=["look"])
    for job in ("look", "look:hedge"):
        paid = run(call(job=job, output=10))
        assert paid.estimate.basis == se.CEILING and paid.hold.reserved_usd == pytest.approx(glm(PROMPT, 16000)), job
    for job in ("t", "looking"):
        assert run(call(job=job, output=10)).estimate.basis == se.PRIOR, job


def test_the_shipped_policy_holds_sights_looks_at_their_ceiling():
    assert se.policy().at_ceiling("sight_understand") and se.policy().at_ceiling("sight_understand:x")


def test_a_mode_the_model_does_not_price_is_still_refused_unpriced():
    async def scenario():
        async with lane.paid_call("claude", SONNET, job="t", payload=WORDS, max_output_tokens=10, mode="async"):
            pass
    with pytest.raises(lane.BrainFault) as fault:
        run(scenario())
    assert fault.value.kind == "unpriced"


def test_before_a_prompt_exists_a_gate_asks_for_the_least_the_call_can_cost():
    assert se.least_usd("doubleword", GLM, 0.50) == pytest.approx(4.40 / M)
    assert se.least_usd("claude", SONNET, 0.50) == pytest.approx(pp.price_of("claude", SONNET).upper_bound(0, 1))
    assert se.least_usd("claude", "claude-sonnet-4-20250514", 0.50) == 0.50      # unpriced: the flat cap, as before
    assert se.least_usd("claude", SONNET, 0.50, mode="async") == 0.50


def test_a_forecast_prices_the_class_usual_call_on_each_lane():
    async def scenario():
        cold = await se.forecast("doubleword", GLM, job="t")
        for output in range(100, 1001, 100):
            await call(output=output, prompt=output * 10)
        se.reset()
        return cold, await se.forecast("doubleword", GLM, job="t"), await se.forecast("claude", SONNET, job="t")
    cold, warm, dear = run(scenario())
    assert (cold.basis, cold.usd) == (se.PRIOR, pytest.approx(glm(12000, COLD_OUTPUT)))
    assert (warm.basis, warm.usd) == ("calibrated:class", pytest.approx(glm(9000, 900)))   # each at its quantile
    assert dear.basis == "calibrated:job_any_model" and dear.usd > warm.usd
    assert run(se.forecast("claude", "claude-sonnet-4-20250514", job="t")) is None
    assert run(se.forecast("claude", SONNET, job="t", mode="async")) is None


def test_quantile_is_nearest_rank():
    assert [se.quantile([5, 1, 4, 2, 3], q) for q in (0.2, 0.5, 0.9, 1.0)] == [1, 3, 5, 5]
    assert se.quantile([7], 0.9) == 7 and se.quantile([1, 2], 0.01) == 1


# ------------------------------------------------------------------ the session budget, asked at the seam
class Budget:
    def __init__(self, remaining):
        self.remaining = remaining


def test_the_built_call_is_admitted_for_the_operation_its_preflight_named():
    sba.set_session_budget_provider(Budget(0.40))
    sba.acquire_reservation(op_id="op-a", signal_source="operator_chat", estimated_total_usd=0.30)

    def mine():
        sba.check_preflight(provider_name="claude", estimated_cost_usd=0.0001, op_id="op-a", signal_source="operator_chat")
        sba.admit_call(provider_name="claude", model=SONNET, estimated_cost_usd=0.20, basis="prior")   # its own runway

    def another():
        sba.check_preflight(provider_name="claude", estimated_cost_usd=0.0001, op_id="op-b")
        sba.admit_call(provider_name="claude", model=SONNET, estimated_cost_usd=0.20, basis="prior")

    import contextvars
    contextvars.copy_context().run(mine)
    with pytest.raises(sba.SessionBudgetPreflightRefused) as refused:
        contextvars.copy_context().run(another)          # op-a's $0.30 is not op-b's: $0.10 left
    assert (refused.value.model, refused.value.basis, refused.value.provider) == (SONNET, "prior", "claude")
    assert refused.value.estimated_cost_usd == pytest.approx(0.20)
    assert refused.value.session_remaining_usd == pytest.approx(0.10)


def test_a_free_local_operation_is_admitted_at_the_seam_too():
    sba.set_session_budget_provider(Budget(0.0))
    sba.check_preflight(provider_name="prime", estimated_cost_usd=0.5, op_id="op-l", compute_context=sba.LOCAL_OPEN_SOURCE)
    sba.admit_call(provider_name="prime", model="m", estimated_cost_usd=0.5)


def test_a_background_operation_keeps_its_ceiling_at_the_seam():
    sba.set_session_budget_provider(SimpleNamespace(remaining=1.0, budget_usd=1.0, total_cap=1.0))
    if sba.get_session_total_cap_usd() is None:
        pytest.skip("this budget stand-in does not expose a total cap")
    source = sorted(sba._BACKGROUND_TIER_SIGNAL_SOURCES)[0]
    sba.check_preflight(provider_name="claude", estimated_cost_usd=0.0001, op_id="op-bg", signal_source=source)
    with pytest.raises(sba.SessionBudgetPreflightRefused) as refused:
        sba.admit_call(provider_name="claude", model=SONNET, estimated_cost_usd=0.60)
    assert "background_spend_ceiling" in refused.value.reason and refused.value.model == SONNET


# ------------------------------------------------------------------ the typed verdict
def refusal(needed=0.5, left=0.3363, **kw):
    return sba.SessionBudgetPreflightRefused(provider="claude", estimated_cost_usd=needed, session_remaining_usd=left,
                                             model=SONNET, **kw)


def test_a_budget_refusal_is_an_economic_verdict_a_person_can_read():
    found = ea.refusal_of(refusal())
    assert found.verdict == ea.ALLOWANCE_INSUFFICIENT and found.reason_code == "economic_admission:allowance_insufficient"
    assert found.message == f"needs ≈$0.5000 on {SONNET}; $0.3363 left"
    assert ea.refusal_of(refusal(needed=0.0000044, left=0.0)).message == f"needs ≈<$0.0001 on {SONNET}; $0.0000 left"
    assert ea.Refusal(ea.ALLOWANCE_INSUFFICIENT, "claude", SONNET, 0.1, None).message == f"allowance insufficient on {SONNET}"


def test_a_wrapped_refusal_is_still_economic_and_a_provider_fault_never_is():
    try:
        try:
            raise refusal()
        except Exception as inner:
            raise RuntimeError("hedge arm failed") from inner
    except RuntimeError as wrapped:
        assert ea.refusal_of(wrapped).verdict == ea.ALLOWANCE_INSUFFICIENT
    server = RuntimeError("upstream 503")
    server.status_code = 503
    for fault in (server, TimeoutError(), asyncio.CancelledError(), lane.BrainFault("lane_off", "x"),
                  lane.BrainFault("yield_to_live", "x"), SimpleNamespace(kind="spend_cap"), None):
        assert ea.refusal_of(fault) is None and ea.refusals_of(fault) == () and (fault is None or ea.refused(fault) is None)


def test_the_ledgers_caps_and_a_halted_soak_are_economic_too():
    assert ea.refusal_of(lane.BrainFault("spend_cap", "claude is at today's cap")).verdict == ea.DAILY_CAP_REACHED
    assert ea.refusal_of(lane.BrainFault("task_budget_exhausted", "goal g")).verdict == ea.TASK_BUDGET_EXHAUSTED
    assert "today's cap" in ea.refusal_of(lane.BrainFault("spend_cap", "claude is at today's cap")).message
    halted = ea.refusal_of(refusal(reason="session_budget_preflight_refused:soak_circuit_tripped:cost"))
    assert halted.verdict == ea.SPEND_HALTED and halted.needed_usd is None and "spend halted" in halted.message


def test_every_lanes_refusal_is_kept_and_the_nearest_to_fitting_names_the_reason():
    dear, cheap = ea.Refusal(ea.ALLOWANCE_INSUFFICIENT, "claude", SONNET, 0.04, 0.001), \
        ea.Refusal(ea.ALLOWANCE_INSUFFICIENT, "doubleword", GLM, 0.02, 0.001)
    typed = ea.EconomicAdmissionRefused((dear,)).also(cheap)
    assert typed.refusals == (cheap, dear) and typed.refusal is cheap
    assert typed.operator_message == f"needs ≈$0.0200 on {GLM}; $0.0010 left; needs ≈$0.0400 on {SONNET}; $0.0010 left"
    assert ea.refused(typed).refusals == typed.refusals and ea.refusal_of(typed) is cheap
    capped = ea.EconomicAdmissionRefused((ea.Refusal(ea.DAILY_CAP_REACHED), dear))
    assert capped.refusal is dear and ea.refusal_of(capped) is dear


def test_the_operation_ends_with_the_typed_reason_and_a_provider_failure_does_not():
    typed = ea.refused(refusal(needed=0.0388, left=0.0005))
    reason, record = economic_terminal(typed, "immediate")
    assert reason == f"economic_admission:allowance_insufficient: needs ≈$0.0388 on {SONNET}; $0.0005 left"
    assert record == {"reason": "economic_admission:allowance_insufficient",
                      "message": f"needs ≈$0.0388 on {SONNET}; $0.0005 left", "route": "immediate"}
    assert economic_terminal(typed, "")[1]["route"] == "unknown"
    assert economic_terminal(RuntimeError("all_providers_exhausted:fallback_failed"), "immediate") is None
    assert len(economic_terminal(ea.EconomicAdmissionRefused((ea.Refusal(ea.DAILY_CAP_REACHED, detail="d" * 400),)), "x")[0]) == 200


def test_the_generate_phase_ends_the_operation_once_with_no_retry_and_no_cooldown(tmp_path):
    from unittest.mock import AsyncMock, MagicMock

    from backend.core.ouroboros.governance.op_context import OperationContext, OperationPhase
    from backend.core.ouroboros.governance.phase_runners.generate_runner import GENERATERunner

    (tmp_path / "x.py").write_text("x = 1\n")
    orch = MagicMock()
    orch._generator.generate = AsyncMock(side_effect=ea.refused(refusal(needed=0.0388, left=0.0005)))
    orch._record_ledger = AsyncMock()
    orch._config.max_generate_retries = 2
    orch._config.project_root = orch._config.execution_root = tmp_path
    orch._cost_governor.is_exceeded.return_value = False
    ctx = OperationContext.create(target_files=("x.py",), description="d", op_id="op-r")
    ctx = ctx.advance(OperationPhase.ROUTE).advance(OperationPhase.GENERATE)
    result = run(asyncio.wait_for(GENERATERunner(orch, None).run(ctx), 60))
    assert (result.status, result.next_phase) == ("fail", None)
    assert result.reason == f"economic_admission:allowance_insufficient: needs ≈$0.0388 on {SONNET}; $0.0005 left"
    assert result.next_ctx.phase is OperationPhase.CANCELLED and result.next_ctx.terminal_reason_code == result.reason
    assert orch._generator.generate.await_count == 1                     # asked once: retries were left, none used
    assert orch._record_ledger.await_args.args[2]["reason"] == "economic_admission:allowance_insufficient"


# ------------------------------------------------------------------ the live case, end to end
class Lane:
    """A provider stand-in that passes the real gates the real providers pass."""

    def __init__(self, name, model, fail=None):
        self.provider_name, self.lane, self._model, self.fail, self.calls = name, name, model, fail, 0

    async def generate(self, context, deadline, **_kw):
        self.calls += 1
        sba.check_preflight(provider_name=self.lane, estimated_cost_usd=se.least_usd(self.lane, self._model, 0.50),
                            op_id=context.op_id, signal_source=context.signal_source, model=self._model)
        async with mc._paid({"model": self._model, "messages": WORDS, "max_tokens": 16000}, provider=self.lane) as paid:
            if self.fail is not None:
                raise self.fail
            paid.sent()
            paid.report(pp.Usage(input=1000, output=300))
        return SimpleNamespace(candidates=({"file_path": "a.py", "full_content": "x"},), provider_name=self.lane,
                               generation_duration_s=0.1, cost_usd=0.0, model_id=self._model, is_noop=False,
                               tool_execution_records=())


class Watcher:
    def __init__(self):
        self.recorded = []

    async def record_exhaustion(self, *, reason="", op_id=None):
        self.recorded.append(reason)
        return False


class Stack:
    def __init__(self, monkeypatch, remaining, *, source="operator_chat", dw_fail=None, claude_fail=None):
        from backend.core.ouroboros.governance import ide_observability_stream as stream
        sba.set_session_budget_provider(Budget(remaining))
        self.dw, self.claude, self.watcher = Lane("doubleword", GLM, dw_fail), Lane("claude", SONNET, claude_fail), Watcher()
        self.gen = cg.CandidateGenerator(primary=self.dw, fallback=self.claude, tier0=self.dw,
                                         exhaustion_watcher=self.watcher)
        self.gen._generate_dispatch = self.gen._generate_immediate       # the route under test, inside generate()
        self.trips = []
        real = stream.publish_circuit_breaker_tripped
        monkeypatch.setattr(stream, "publish_circuit_breaker_tripped",
                            lambda **kw: (self.trips.append(kw.get("terminal_reason_code")), real(**kw))[1])
        monkeypatch.setattr(cg.asyncio, "sleep", _no_sleep)
        self.ctx = SimpleNamespace(op_id="op-01a23d4d-chat", provider_route="immediate", signal_source=source,
                                   signal_urgency="critical", task_complexity="trivial", provider_override="",
                                   is_read_only=False, target_files=())

    def go(self):
        return run(self.gen.generate(self.ctx, datetime.now(timezone.utc) + timedelta(seconds=60)))

    def untouched(self):
        """No provider was blamed: no trip, no exhaustion, no health change."""
        return (self.trips, self.watcher.recorded, self.gen._counters.exhaustion_events,
                self.gen.fsm.state, self.gen.fsm._consecutive_failures) == ([], [], 0, cg.FailbackState.PRIMARY_READY, 0)


_real_sleep = asyncio.sleep


async def _no_sleep(_s, *a, **kw):
    await _real_sleep(0)


def test_the_owners_trivial_goal_under_forty_cents_lands_on_the_cheaper_lane(monkeypatch, gates):
    stack = Stack(monkeypatch, 0.3363)                   # $0.40 budget, $0.064 spent: the live numbers
    result = stack.go()
    assert result.provider_name == "doubleword" and (stack.dw.calls, stack.claude.calls) == (1, 0)
    assert stack.untouched()
    [(model, state, reserved, actual, detail)] = rows(gates)
    assert (model, state) == (GLM, "settled") and actual == pytest.approx(glm(1000, 300)) and reserved < 0.3363
    assert json.loads(detail)["class"] == "ouroboros:generation|immediate:trivial"


def test_claude_alone_now_admits_it_too_where_the_flat_cap_refused(monkeypatch, gates):
    allocator(monkeypatch, immediate_asked_lanes="claude_only")
    stack = Stack(monkeypatch, 0.3363)
    assert stack.go().provider_name == "claude" and (stack.dw.calls, stack.claude.calls) == (0, 1)
    assert rows(gates)[0][2] < 0.3363 < 0.50 and stack.untouched()


def test_a_goal_nobody_asked_for_keeps_claude_direct(monkeypatch):
    stack = Stack(monkeypatch, 0.3363, source="test_failure")
    assert stack.go().provider_name == "claude" and stack.dw.calls == 0


def test_a_lane_that_is_switched_off_or_not_cheaper_is_not_put_first(monkeypatch):
    monkeypatch.setenv("JARVIS_DW_ENABLED", "false")
    paid_lanes.reset_for_tests() if hasattr(paid_lanes, "reset_for_tests") else None
    stack = Stack(monkeypatch, 0.3363)
    assert run(stack.gen._asked_goal_tries_primary_first(stack.ctx)) is False
    monkeypatch.delenv("JARVIS_DW_ENABLED")
    paid_lanes.reset_for_tests() if hasattr(paid_lanes, "reset_for_tests") else None
    assert run(stack.gen._asked_goal_tries_primary_first(stack.ctx)) is True
    stack.dw._model, stack.claude._model = SONNET, GLM                  # the "primary" is now the dearer model
    stack.dw.lane, stack.claude.lane = "claude", "doubleword"
    monkeypatch.setattr(se, "forecast", _swapped(se.forecast))
    assert run(stack.gen._asked_goal_tries_primary_first(stack.ctx)) is False
    stack.dw._model = "not-a-priced-model"
    assert run(stack.gen._asked_goal_tries_primary_first(stack.ctx)) is False


def _swapped(real):
    async def forecast(provider, model, **kw):
        return await real("claude" if model == SONNET else "doubleword", model, **kw)
    return forecast


def test_when_no_lane_can_be_paid_for_it_ends_typed_once_and_blames_no_provider(monkeypatch, gates):
    stack = Stack(monkeypatch, 0.0005)                   # more than one token, less than any built call
    with pytest.raises(ea.EconomicAdmissionRefused) as refused:
        stack.go()
    assert [(r.verdict, r.provider, r.model) for r in refused.value.refusals] == [
        (ea.ALLOWANCE_INSUFFICIENT, "doubleword", GLM), (ea.ALLOWANCE_INSUFFICIENT, "claude", SONNET)]
    assert refused.value.refusal.model == GLM and "$0.0005 left" in refused.value.operator_message
    assert refused.value.refusals[0].needed_usd == pytest.approx(
        SAFETY * glm(lane.prompt_ceiling_tokens({"messages": WORDS}), COLD_OUTPUT))
    assert "all_providers_exhausted" not in str(refused.value)
    assert (stack.dw.calls, stack.claude.calls) == (1, 1)                # asked once each: no retry storm
    assert stack.untouched() and rows(gates) == []                       # nothing held, nothing sent


def test_a_refusal_on_a_lane_already_serving_as_fallback_does_not_close_it(monkeypatch):
    stack = Stack(monkeypatch, 0.0005, source="test_failure")            # Claude direct
    stack.gen.fsm._state = cg.FailbackState.FALLBACK_ACTIVE
    with pytest.raises(ea.EconomicAdmissionRefused):
        stack.go()
    assert stack.gen.fsm.state is cg.FailbackState.FALLBACK_ACTIVE       # not QUEUE_ONLY: Claude did not fail
    assert (stack.trips, stack.watcher.recorded, stack.gen._counters.exhaustion_events) == ([], [], 0)


def test_an_empty_budget_fails_fast_before_any_call_is_built(monkeypatch, gates):
    stack = Stack(monkeypatch, 0.0)
    built = []
    real = lane.paid_call
    monkeypatch.setattr(lane, "paid_call", lambda *a, **kw: (built.append(a), real(*a, **kw))[1])
    with pytest.raises(ea.EconomicAdmissionRefused) as refused:
        stack.go()
    assert built == [] and (stack.dw.calls, stack.claude.calls) == (1, 1) and stack.untouched()
    assert refused.value.reason_code == "economic_admission:allowance_insufficient"


def test_the_ledgers_daily_cap_is_an_economic_end_not_an_outage(monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "0.000001")
    monkeypatch.setenv("JARVIS_DW_DAILY_CAP_USD", "0.000001")
    stack = Stack(monkeypatch, 5.0)
    with pytest.raises(ea.EconomicAdmissionRefused) as refused:
        stack.go()
    assert {r.verdict for r in refused.value.refusals} == {ea.DAILY_CAP_REACHED} and stack.untouched()
    assert (stack.dw.calls, stack.claude.calls) == (1, 1)


def _status(name, status):
    return type(name, (Exception,), {"status_code": status})(f"{name} {status}")


def test_a_dead_cheaper_lane_is_a_provider_fault_and_the_next_lane_serves(monkeypatch):
    stack = Stack(monkeypatch, 0.3363, dw_fail=_status("ServerError", 503))
    assert stack.go().provider_name == "claude"
    assert stack.dw.calls >= 1 and stack.claude.calls == 1
    assert stack.gen.fsm._consecutive_failures >= 1                       # liveness IS recorded against the provider
    assert not stack.untouched()


def test_a_provider_failure_after_a_refused_cheaper_lane_is_still_a_provider_failure(monkeypatch):
    stack = Stack(monkeypatch, 5.0, claude_fail=_status("AuthenticationError", 401))
    monkeypatch.setenv("JARVIS_DW_DAILY_CAP_USD", "0.000001")           # the cheaper lane: refused on cost
    with pytest.raises(RuntimeError, match="all_providers_exhausted:circuit_breaker_tripped:terminal_config"):
        stack.go()
    assert stack.trips == ["circuit_breaker_tripped:terminal_config"] and len(stack.watcher.recorded) == 1
    assert stack.dw.calls == 1 and stack.gen.fsm.state is cg.FailbackState.PRIMARY_READY   # DoubleWord was not blamed


def test_the_providers_ask_the_least_before_a_prompt_exists_not_the_flat_cap(tmp_path):
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordProvider

    provider = DoublewordProvider(api_key="test-dw-key", repo_root=tmp_path, max_cost_per_op=0.50, daily_budget=10.0)
    sba.set_session_budget_provider(Budget(0.10))
    provider._check_budget()                             # $0.10 can hold a call: decided at the seam, not here
    sba.set_session_budget_provider(Budget(0.0))
    with pytest.raises(sba.SessionBudgetPreflightRefused) as refused:
        provider._check_budget()
    assert refused.value.model == provider._model and refused.value.estimated_cost_usd < 0.0001


def test_claude_with_money_left_is_not_refused_before_its_prompt_is_built(tmp_path):
    import dataclasses

    from backend.core.ouroboros.governance.op_context import OperationContext
    from backend.core.ouroboros.governance.providers import ClaudeProvider

    provider = ClaudeProvider(api_key="test-key", repo_root=tmp_path, max_cost_per_op=0.50, daily_budget=10.0)
    class Reached(Exception):
        pass

    def reached():
        raise Reached()
    provider._ensure_client = reached                    # what follows the preflight: no client is built here
    sba.set_session_budget_provider(Budget(0.10))        # the flat $0.50 cap refused this before any prompt
    ctx = dataclasses.replace(OperationContext.create(target_files=("x.py",), description="d", op_id="op-p"),
                              provider_route="ide")
    with pytest.raises(Reached):
        run(provider.generate(ctx, datetime.now(timezone.utc) + timedelta(seconds=30)))
    sba.set_session_budget_provider(Budget(0.0))
    with pytest.raises(sba.SessionBudgetPreflightRefused) as refused:
        run(provider.generate(ctx, datetime.now(timezone.utc) + timedelta(seconds=30)))
    assert refused.value.model == provider._model


def test_a_real_auth_failure_still_trips_the_breaker_and_is_recorded_as_exhaustion(monkeypatch):
    stack = Stack(monkeypatch, 0.3363, source="test_failure", claude_fail=_status("AuthenticationError", 401))
    with pytest.raises(RuntimeError, match="all_providers_exhausted:circuit_breaker_tripped:terminal_config"):
        stack.go()
    assert stack.trips == ["circuit_breaker_tripped:terminal_config"]
    assert len(stack.watcher.recorded) == 1 and stack.gen._counters.exhaustion_events == 1


def test_a_real_5xx_still_ends_as_provider_exhaustion(monkeypatch):
    stack = Stack(monkeypatch, 0.3363, source="test_failure", claude_fail=_status("ServerError", 503))
    with pytest.raises(RuntimeError, match="all_providers_exhausted"):
        stack.go()
    assert stack.claude.calls >= 1 and len(stack.watcher.recorded) == 1
    assert stack.gen._counters.exhaustion_events == 1


def test_no_path_folds_a_refusal_into_the_exhaustion_taxonomy(monkeypatch):
    stack = Stack(monkeypatch, 0.3363)
    for lane_exc in ({"primary_exc": refusal()}, {"fallback_exc": refusal()},
                     {"primary_exc": TimeoutError(), "fallback_exc": refusal()}):
        with pytest.raises(ea.EconomicAdmissionRefused):     # the sentinel walk's exit, and any other
            stack.gen._raise_exhausted("fallback_skipped:budget_exhausted_non_transient", context=stack.ctx, **lane_exc)
    assert stack.untouched()
    with pytest.raises(RuntimeError, match="all_providers_exhausted:fallback_failed"):
        stack.gen._raise_exhausted("fallback_failed", context=stack.ctx, fallback_exc=TimeoutError())
    assert stack.gen._counters.exhaustion_events == 1


def test_a_typed_refusal_is_raised_as_itself_and_a_provider_fault_is_left_alone():
    assert cg._raise_if_economic(TimeoutError(), SimpleNamespace(op_id="op-s"), lane="fallback") is None
    typed = ea.refused(refusal())
    with pytest.raises(ea.EconomicAdmissionRefused) as again:
        cg._raise_if_economic(typed, SimpleNamespace(op_id="op-s"), lane="fallback")
    assert again.value is typed and typed.__cause__ is None
