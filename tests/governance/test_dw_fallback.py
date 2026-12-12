"""DoubleWord is an SSE-only, standby lane: local first, hard limit, no other spender."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance import doubleword_provider as dw
from backend.core.ouroboros.governance import dw_fallback as fb
from backend.core.ouroboros.governance import paid_lanes as pl
from backend.core.ouroboros.governance import providers
from backend.core.ouroboros.governance.aegis_provider_bridge import dw_authorization_header
from backend.core.ouroboros.governance.candidate_generator import CandidateGenerator
from backend.core.ouroboros.governance.op_context import GenerationResult


def _answer(cost=0.001):
    return GenerationResult(candidates=({"file_path": "a.py"},), provider_name="doubleword",
                            generation_duration_s=1.0, cost_usd=cost,
                            total_input_tokens=1000, total_output_tokens=100)


class _Fake:
    calls: list = []
    outcome = None
    closed = 0

    def __init__(self, **kwargs):
        self._max_cost_per_op = 0.02

    async def close(self):
        _Fake.closed += 1

    async def generate(self, context, deadline, prompt_override=None):
        _Fake.calls.append(prompt_override)
        if isinstance(_Fake.outcome, Exception):
            raise _Fake.outcome
        return _Fake.outcome


@pytest.fixture(autouse=True)
def lane(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_PAID_LANES_ENABLED", "false")
    monkeypatch.setenv("JARVIS_PAID_LANES_STANDBY", "doubleword")
    monkeypatch.setenv("JARVIS_STANDBY_DOUBLEWORD_API_KEY", "standby-key")
    monkeypatch.setenv("JARVIS_DW_FALLBACK_MODEL", "some/model")
    monkeypatch.setenv("JARVIS_DW_FALLBACK_LIFETIME_USD", "0.05")
    monkeypatch.setenv("JARVIS_DW_FALLBACK_LEDGER", str(tmp_path / "book.json"))
    monkeypatch.delenv("DOUBLEWORD_API_KEY", raising=False)
    monkeypatch.delenv("JARVIS_DW_BATCH_PLANE_ENABLED", raising=False)
    monkeypatch.setattr(providers, "_build_codegen_prompt", lambda ctx, **kw: "prompt")
    monkeypatch.setattr(dw, "DoublewordProvider", _Fake)
    _Fake.calls = []
    _Fake.outcome = _answer()


def _deadline(seconds=200):
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _ctx():
    return SimpleNamespace(op_id="op", target_files=(), provider_route="standard")


def _try():
    return asyncio.run(fb.try_generate(_ctx(), _deadline()))


# -- spending --

def test_an_answer_is_labelled_and_settles_to_its_reported_cost():
    res = _try()
    assert res.provider_name == fb.PROVIDER_LABEL and res.model_id == "some/model"
    assert fb.spent_usd() == pytest.approx(0.001)


def test_the_limit_refuses_before_anything_is_sent(monkeypatch):
    monkeypatch.setenv("JARVIS_DW_FALLBACK_LIFETIME_USD", "0.021")
    results = [_try() for _ in range(5)]
    assert results[0] is not None and results[-1] is None
    assert fb.spent_usd() <= 0.021


def test_the_limit_is_read_from_disk_not_from_memory(tmp_path, monkeypatch):
    book = tmp_path / "earlier_process.json"
    book.write_text('{"spent_usd": 0.05, "attempts": 9, "answers": 9}', encoding="utf-8")
    monkeypatch.setenv("JARVIS_DW_FALLBACK_LEDGER", str(book))
    assert _try() is None and not _Fake.calls


def test_the_provider_is_closed_however_the_attempt_ends():
    _Fake.closed = 0
    _try()
    _Fake.outcome = ConnectionError("dropped")
    _try()
    assert _Fake.closed == 2


def test_a_failure_of_unknown_cost_keeps_the_ceiling_on_the_books():
    _Fake.outcome = ConnectionError("dropped")
    assert _try() is None
    assert fb.spent_usd() == pytest.approx(0.02)


def test_an_account_refusal_charges_nothing():
    _Fake.outcome = dw.DoublewordInfraError("no funds", status_code=402)
    assert _try() is None
    assert fb.spent_usd() == 0.0


def test_an_answer_with_no_reported_cost_keeps_the_ceiling():
    _Fake.outcome = _answer(cost=0.0)
    _try()
    assert fb.spent_usd() == pytest.approx(0.02)


def test_a_cached_answer_costs_nothing_and_keeps_its_label():
    _Fake.outcome = GenerationResult(candidates=({"file_path": "a.py"},), generation_duration_s=0.0,
                                     provider_name="doubleword+cache", cost_usd=0.0)
    res = _try()
    assert fb.spent_usd() == 0.0
    assert res.provider_name == fb.PROVIDER_LABEL + "+cache"


def test_an_unlockable_record_refuses_the_attempt(monkeypatch):
    @fb.contextmanager
    def no_lock(path):
        yield False
    monkeypatch.setattr(fb, "flock_critical_section", no_lock)
    assert _try() is None and not _Fake.calls


@pytest.mark.parametrize("name", ["JARVIS_PAID_LANES_STANDBY", "JARVIS_STANDBY_DOUBLEWORD_API_KEY",
                                  "JARVIS_DW_FALLBACK_MODEL", "JARVIS_DW_FALLBACK_LIFETIME_USD"])
def test_any_missing_setting_keeps_the_lane_closed(monkeypatch, name):
    monkeypatch.delenv(name)
    assert _try() is None and not _Fake.calls


def test_too_little_runway_sends_nothing(monkeypatch):
    monkeypatch.setenv("JARVIS_DW_FALLBACK_MIN_RUNWAY_S", "500")
    assert _try() is None and not _Fake.calls


def test_the_prompt_is_redacted_before_it_leaves(monkeypatch):
    secret = "sk-ant-" + "a1B2c3D4" * 6
    monkeypatch.setattr(providers, "_build_codegen_prompt", lambda ctx, **kw: f'KEY = "{secret}"')
    _try()
    assert secret not in _Fake.calls[0]


# -- the authority --

def test_standby_is_off_outside_its_scope_and_on_inside():
    assert not pl.paid_lane_allowed("doubleword")
    assert pl.lane_credential("doubleword") == ""
    with pl.standby_scope("doubleword"):
        assert pl.paid_lane_allowed("doubleword")
        assert dw_authorization_header() == {"Authorization": "Bearer standby-key"}
    assert not pl.paid_lane_allowed("doubleword")
    assert pl.lane_credential("doubleword") == ""


def test_the_scope_opens_no_other_lane():
    with pl.standby_scope("doubleword"):
        assert not pl.paid_lane_allowed("claude")
    with pl.standby_scope("claude"):
        assert not pl.paid_lane_allowed("claude")


def test_standby_leaves_local_first_routing_alone():
    assert not pl.any_paid_lane_configured()


def test_a_lane_not_on_standby_stays_shut_inside_the_scope(monkeypatch):
    monkeypatch.setenv("JARVIS_PAID_LANES_STANDBY", "")
    with pl.standby_scope("doubleword"):
        assert not pl.paid_lane_allowed("doubleword")


# -- the transport --

def test_a_closed_batch_plane_vetoes_every_op(monkeypatch):
    ctx = SimpleNamespace()
    assert dw._dw_temporal_veto(ctx, None) is True
    assert dw._slice36_should_force_batch(ctx, remaining_budget_s=None) is False
    monkeypatch.setenv("JARVIS_DW_BATCH_PLANE_ENABLED", "true")
    assert dw._dw_temporal_veto(ctx, None) is False


def test_a_logprobs_rejection_is_learned_per_model_and_nothing_else_is():
    body = '{"error":{"message":"Unsupported parameter(s): `logprobs`, `top_logprobs`"}}'
    assert dw._dw_note_logprobs_rejection("m", 400, body) and "m" in dw._DW_LOGPROBS_REJECTED
    assert not dw._dw_note_logprobs_rejection("n", 402, body)
    assert not dw._dw_note_logprobs_rejection("n", 400, "bad schema")


# -- routing --

def _generator(local_result):
    gen = CandidateGenerator.__new__(CandidateGenerator)

    async def local(context, deadline):
        return local_result
    gen._try_local_primary = local
    gen._primary = SimpleNamespace(_repo_root=None, _repo_roots=None)
    return gen


def test_a_local_answer_never_reaches_the_paid_lane():
    answer = _answer()
    got = asyncio.run(_generator(answer)._local_then_paid(_ctx(), _deadline()))
    assert got is answer and not _Fake.calls


def test_a_failed_local_attempt_reaches_the_paid_lane():
    got = asyncio.run(_generator(None)._local_then_paid(_ctx(), _deadline()))
    assert got.provider_name == fb.PROVIDER_LABEL and len(_Fake.calls) == 1
