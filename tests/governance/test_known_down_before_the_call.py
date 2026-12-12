"""What cannot serve is known BEFORE a call is spent on it, and the immediate route never waits in a batch.

2026-12-06, an operator's chat on the IMMEDIATE route: the local engine was
up and served no model. Its health check asked only whether it answered, so
it was "healthy" and held the primary seat; the call prepared for 6.9 s,
failed ``HTTP 400: model is required``, and the paid lane took the work
7.2 s late.

* the local client is healthy only when the engine serves a model it may name,
  and refuses a call at once otherwise;
* a failed health probe is evidence in ANY state for as long as its prober
  vouches for it: the primary is not attempted while it stands;
* an IMMEDIATE operation is never put in a DoubleWord batch.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance import candidate_generator as cg
from backend.core.ouroboros.governance import doubleword_provider as dwp
from backend.core.ouroboros.governance import governed_loop_service as gls
from backend.core.ouroboros.governance import local_inference_director as lid
from backend.core.ouroboros.governance.candidate_generator import FailbackState, FailbackStateMachine, FailureMode
from backend.core.prime_client import PrimeStatus

BASE = "http://engine.invalid:1"


def run(coro):
    return asyncio.run(coro)


# -- the local engine: healthy means it can serve ------------------------------------------------------------

def client(monkeypatch, *, configured: str = "", served=()):
    """A local client whose engine's registry holds *served* (None: the engine cannot be asked)."""
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_BASE_URL", BASE)
    monkeypatch.setattr(lid, "_configured_local_model", lambda: configured)
    registry = {"tags": None if served is None else {"models": [{"name": n, "size": 1} for n in served]}, "asked": 0}

    async def fetch(base, timeout_s):
        registry["asked"] += 1
        assert base == BASE
        return registry["tags"]
    monkeypatch.setattr(cg, "_fetch_tags", fetch)
    monkeypatch.setattr(cg, "_REGISTRY_READS", {})
    return lid.LocalPrimeClient(lid.LocalConfig.from_env()), registry


def test_an_engine_that_answers_and_serves_nothing_is_not_healthy(monkeypatch):
    c, _ = client(monkeypatch, served=())
    assert run(c._check_health()) is PrimeStatus.UNAVAILABLE and run(c.served_model()) == ""


def test_an_engine_that_cannot_be_asked_is_not_healthy(monkeypatch):
    c, _ = client(monkeypatch, served=None)
    assert run(c._check_health()) is PrimeStatus.UNAVAILABLE


def test_an_engine_that_serves_the_configured_model_is_healthy(monkeypatch):
    c, _ = client(monkeypatch, configured="qwen-coder:7b", served=("other:1b", "qwen-coder:7b"))
    assert run(c._check_health()) is PrimeStatus.AVAILABLE and c._cfg.model_name == "qwen-coder:7b"


def test_an_engine_that_serves_only_other_models_is_not_healthy_for_a_configured_one(monkeypatch):
    c, _ = client(monkeypatch, configured="qwen-coder:7b", served=("other:1b",))
    assert run(c._check_health()) is PrimeStatus.UNAVAILABLE and c._cfg.model_name == "qwen-coder:7b"


def test_a_client_with_no_model_named_adopts_the_one_the_engine_serves(monkeypatch):
    c, _ = client(monkeypatch, served=("solo:3b",))
    assert c._cfg.model_name == ""
    assert run(c._check_health()) is PrimeStatus.AVAILABLE and c._cfg.model_name == "solo:3b"


def test_a_pin_without_a_tag_becomes_the_tag_the_engine_holds(monkeypatch):
    c, _ = client(monkeypatch, configured="qwen-coder", served=("other:1b", "qwen-coder:7b"))
    assert run(c._check_health()) is PrimeStatus.AVAILABLE and c._cfg.model_name == "qwen-coder:7b"
    assert run(c.served_model()) == "qwen-coder:7b"                        # and stays served under its full name


def test_a_registry_read_that_raises_is_not_healthy_and_never_raises(monkeypatch):
    c, _ = client(monkeypatch, served=("solo:3b",))

    async def broken(*_a, **_k):
        raise RuntimeError("registry")
    monkeypatch.setattr(cg, "local_served_model", broken)
    assert run(c.served_model()) == "" and run(c._check_health()) is PrimeStatus.UNAVAILABLE


def test_health_asks_the_registry_not_the_engines_status_line(monkeypatch):
    c, registry = client(monkeypatch, served=())

    async def never():
        raise AssertionError("health opened a session of its own")
    monkeypatch.setattr(c, "_ensure_session", never)
    assert run(c._check_health()) is PrimeStatus.UNAVAILABLE and registry["asked"] == 1


def test_a_call_to_an_engine_that_serves_nothing_is_refused_before_anything_is_prepared(monkeypatch):
    c, _ = client(monkeypatch, served=())
    prepared = []

    class Governor:
        async def memory_guard(self):
            prepared.append("memory")

    async def complete(**_k):
        prepared.append("request")
    c._governor = Governor()
    monkeypatch.setattr(c, "complete_guarded", complete)
    with pytest.raises(lid.LocalEngineError) as refused:
        run(c.generate("hello"))
    assert prepared == []                                                  # no guard, no request: nothing was waited on
    assert refused.value.status == 503 and "serves no model" in str(refused.value) and "configured: none" in str(refused.value)


def test_the_refusal_names_the_model_that_was_wanted(monkeypatch):
    c, _ = client(monkeypatch, configured="qwen-coder:7b", served=("other:1b",))
    with pytest.raises(lid.LocalEngineError, match="configured: qwen-coder:7b"):
        run(c.generate("hello"))


def test_a_call_to_an_engine_that_serves_goes_through_naming_the_served_model(monkeypatch):
    c, _ = client(monkeypatch, served=("solo:3b",))
    seen = {}

    async def complete(**kwargs):
        seen["model"] = c._cfg.model_name
        return SimpleNamespace(text="ok", total_ms=1.0, output_tokens=1, prompt_tokens=1, tokens_estimated=False,
                               finish_reason="stop")
    c._governor = None
    monkeypatch.setattr(c, "complete_guarded", complete)
    answer = run(c.generate("hello"))
    assert seen == {"model": "solo:3b"} and answer.model == "solo:3b" and answer.content == "ok"


def test_the_provider_seat_reads_that_health(monkeypatch):
    from backend.core.ouroboros.governance._governance_state import PrimeProviderState
    from backend.core.ouroboros.governance.providers import PrimeProvider
    provider = PrimeProvider.__new__(PrimeProvider)
    provider._state = PrimeProviderState.fresh()
    provider._client, _ = client(monkeypatch, served=())
    assert run(provider.health_probe()) is False
    provider._client, _ = client(monkeypatch, served=("solo:3b",))
    assert run(provider.health_probe()) is True


# -- the state machine: a probe's verdict stands for as long as it is vouched for ------------------------------

@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(cg.time, "monotonic", lambda: now["t"])
    return now


def test_a_failed_probe_while_ready_keeps_the_primary_from_being_attempted(clock):
    fsm = FailbackStateMachine()
    assert fsm.should_attempt_primary() and not fsm.known_down()
    fsm.record_probe_failure(stands_s=35.0)
    assert fsm.state is FailbackState.PRIMARY_READY                        # no transition: evidence, not a failure
    assert fsm.known_down() and not fsm.should_attempt_primary()
    assert fsm.recovery_eta() == 1035.0


def test_the_verdict_lapses_by_itself_exactly_when_its_time_is_up(clock):
    fsm = FailbackStateMachine()
    fsm.record_probe_failure(stands_s=35.0)
    clock["t"] = 1034.999
    assert fsm.known_down() and not fsm.should_attempt_primary()
    clock["t"] = 1035.0
    assert not fsm.known_down() and fsm.should_attempt_primary() and fsm.recovery_eta() == 0.0


def test_a_passing_probe_withdraws_the_verdict_in_any_state(clock):
    for prepare in (lambda f: None, lambda f: f.record_primary_failure(FailureMode.CONTENT_FAILURE)):
        fsm = FailbackStateMachine()
        prepare(fsm)
        fsm.record_probe_failure(stands_s=35.0)
        assert fsm.known_down()
        fsm.record_probe_success()
        assert not fsm.known_down()


def test_a_call_that_served_withdraws_the_verdict(clock):
    fsm = FailbackStateMachine()
    fsm.record_probe_failure(stands_s=35.0)
    fsm.record_primary_success()
    assert not fsm.known_down() and fsm.should_attempt_primary()


def test_a_newer_verdict_replaces_the_older_one(clock):
    fsm = FailbackStateMachine()
    fsm.record_probe_failure(stands_s=60.0)
    clock["t"] = 1010.0
    fsm.record_probe_failure(stands_s=10.0)
    assert fsm.recovery_eta() == 1020.0


@pytest.mark.parametrize("stands", [None, 0, -5.0, float("inf"), float("nan")])
def test_a_verdict_nobody_vouches_for_changes_nothing(clock, stands):
    fsm = FailbackStateMachine()
    if stands is None:
        fsm.record_probe_failure()
    else:
        fsm.record_probe_failure(stands_s=stands)
    assert not fsm.known_down() and fsm.should_attempt_primary() and fsm.recovery_eta() == 0.0


@pytest.mark.parametrize("stands", [None, 0, -5.0, float("inf"), float("nan")])
def test_a_verdict_nobody_vouches_for_leaves_a_standing_one_as_it_was(clock, stands):
    fsm = FailbackStateMachine()
    fsm.record_probe_failure(stands_s=60.0)
    clock["t"] = 1010.0
    fsm.record_probe_failure() if stands is None else fsm.record_probe_failure(stands_s=stands)
    assert fsm.known_down() and fsm.recovery_eta() == 1060.0


def test_a_passing_probe_still_leads_out_of_queue_only(clock):
    fsm = FailbackStateMachine()
    fsm._state = FailbackState.QUEUE_ONLY
    fsm.record_probe_success()
    assert fsm.state is FailbackState.PRIMARY_DEGRADED and fsm._consecutive_probes == 1


def test_a_degraded_primary_still_falls_back_on_a_failed_probe(clock):
    fsm = FailbackStateMachine()
    fsm.record_primary_failure(FailureMode.CONNECTION_ERROR)
    fsm.record_probe_success()
    assert fsm.state is FailbackState.PRIMARY_DEGRADED
    fsm.record_probe_failure(stands_s=15.0)
    assert fsm.state is FailbackState.FALLBACK_ACTIVE and fsm.known_down()


def test_a_backoff_that_ran_out_does_not_buy_a_call_while_the_probe_says_down(clock):
    fsm = FailbackStateMachine()
    fsm.record_primary_failure(FailureMode.TIMEOUT)
    clock["t"] = fsm._failure_eta() + 1.0                                  # the backoff is over
    assert fsm.should_attempt_primary()
    fsm.record_probe_failure(stands_s=10.0)
    assert not fsm.should_attempt_primary() and fsm.recovery_eta() == clock["t"] + 10.0


def test_the_later_of_the_backoff_and_the_verdict_is_when_recovery_is_expected(clock):
    fsm = FailbackStateMachine()
    fsm.record_primary_failure(FailureMode.CONNECTION_ERROR)
    fsm._recovery_delay_s = 120.0                                          # the backoff drawn (it is jittered)
    backoff = fsm._failure_eta()
    assert backoff == 1120.0
    fsm.record_probe_failure(stands_s=5.0)
    assert fsm.recovery_eta() == backoff                                   # the backoff is the later
    clock["t"] = 1004.0
    assert fsm.recovery_eta() == backoff
    clock["t"] = 1005.0
    assert fsm.recovery_eta() == backoff and not fsm.known_down()
    fsm.record_probe_failure(stands_s=500.0)
    assert fsm.recovery_eta() == 1505.0                                    # now the verdict is the later


def test_the_probe_cadence_does_not_follow_from_the_probes_own_verdict(clock):
    fsm = FailbackStateMachine()
    fsm.record_primary_failure(FailureMode.TIMEOUT)
    clock["t"] = fsm._failure_eta() + 1.0
    before = fsm.recommended_probe_interval()
    fsm.record_probe_failure(stands_s=500.0)
    assert fsm.recommended_probe_interval() == before == 5.0


def test_the_dispatch_spends_no_call_on_a_primary_known_down():
    from tests.test_ouroboros_governance.test_candidate_generator import (
        _make_context, _make_deadline, _make_mock_provider,
    )
    primary, fallback = _make_mock_provider(name="primary"), _make_mock_provider(name="fallback")
    gen = cg.CandidateGenerator(primary=primary, fallback=fallback)
    gen.fsm.record_probe_failure(stands_s=60.0)
    result = run(gen._try_primary_then_fallback(_make_context(), _make_deadline()))
    assert result.provider_name == "fallback"
    primary.generate.assert_not_awaited()
    fallback.generate.assert_awaited_once()


def test_the_dispatch_tries_the_primary_again_once_a_probe_passes():
    from tests.test_ouroboros_governance.test_candidate_generator import (
        _make_context, _make_deadline, _make_mock_provider,
    )
    primary, fallback = _make_mock_provider(name="primary"), _make_mock_provider(name="fallback")
    gen = cg.CandidateGenerator(primary=primary, fallback=fallback)
    gen.fsm.record_probe_failure(stands_s=60.0)
    gen.fsm.record_probe_success()
    result = run(gen._try_primary_then_fallback(_make_context(), _make_deadline()))
    assert result.provider_name == "primary"
    fallback.generate.assert_not_awaited()


@pytest.fixture(autouse=True)
def _no_deployed_topology(monkeypatch):
    from backend.core.ouroboros.governance import provider_topology
    monkeypatch.setattr(provider_topology, "get_topology", lambda: provider_topology._EMPTY_TOPOLOGY)


# -- the prober vouches until its next verdict can have arrived ------------------------------------------------

def service(fsm=None, *, base=30.0, healthy=None):
    """Just enough of the service for its probe loop."""
    async def probe():
        if isinstance(healthy, BaseException):
            raise healthy
        return healthy
    generator = None if fsm is None else SimpleNamespace(fsm=fsm, _primary=SimpleNamespace(health_probe=probe))
    cls = gls.GovernedLoopService
    stub = SimpleNamespace(_config=SimpleNamespace(health_probe_interval_s=base), _generator=generator,
                           _event_emitter=None, _PROBE_TIMEOUT_S=cls._PROBE_TIMEOUT_S, _PROBE_SITE=cls._PROBE_SITE)
    for name in ("_probe_interval_s", "_probe_verdict_stands_s", "_probe_health_once", "_emit_probe_result"):
        setattr(stub, name, getattr(cls, name).__get__(stub))
    return stub


def test_the_interval_is_the_state_machines_within_twice_the_base(clock):
    fsm = FailbackStateMachine()
    assert service(fsm)._probe_interval_s() == 30.0                        # ready: the normal cadence
    assert service(fsm, base=10.0)._probe_interval_s() == 20.0             # capped at twice the base
    assert service(None, base=12.0)._probe_interval_s() == 12.0            # no generator yet: the base
    fsm.record_primary_failure(FailureMode.TIMEOUT)
    clock["t"] = fsm._failure_eta() + 1.0
    assert service(fsm)._probe_interval_s() == 5.0                         # past the backoff: the floor


def test_a_verdict_stands_for_the_wait_plus_the_most_a_probe_may_take(clock):
    fsm = FailbackStateMachine()
    stub = service(fsm)
    assert stub._probe_verdict_stands_s() == 30.0 + stub._PROBE_TIMEOUT_S


def test_a_verdict_stands_for_the_wait_the_pacer_takes_not_the_raw_interval(clock, monkeypatch):
    """A base below the policy floor: the next probe is no sooner than the
    floor, so the verdict lasts the floor plus the probe's own time."""
    from backend.core import loop_guard
    fsm = FailbackStateMachine()
    stub = service(fsm, base=1.0)
    assert stub._probe_interval_s() == 2.0
    floor = loop_guard.policy().floor(stub._PROBE_SITE)
    assert floor > 2.0 and stub._probe_verdict_stands_s() == floor + stub._PROBE_TIMEOUT_S


def test_the_loop_waits_the_policy_floor_it_vouches_by(clock, monkeypatch):
    """The wait the loop takes and the term its verdict stands for come from one clamp."""
    from backend.core import loop_guard
    fsm = FailbackStateMachine()
    stub = service(fsm, base=1.0, healthy=False)
    waits = one_round(stub, monkeypatch)
    floor = loop_guard.policy().floor(stub._PROBE_SITE)
    assert waits[0] == floor > stub._probe_interval_s()
    assert fsm.recovery_eta() == 1000.0 + floor + stub._PROBE_TIMEOUT_S


@pytest.mark.parametrize("healthy", [True, False])
def test_each_probe_result_reaches_l3(clock, monkeypatch, healthy):
    emitted = []

    class _Emitter:
        async def emit(self, envelope):
            emitted.append(envelope)
    stub = service(FailbackStateMachine(), healthy=healthy)
    stub._event_emitter = _Emitter()
    run(stub._probe_health_once())
    assert [e.payload["success"] for e in emitted] == [healthy]


@pytest.mark.parametrize("broken", [float("nan"), 0.0, RuntimeError("fsm")])
def test_a_failed_probe_is_recorded_even_when_its_term_cannot_be_known(clock, monkeypatch, broken):
    fsm = FailbackStateMachine()
    if isinstance(broken, BaseException):
        def _raise():
            raise broken
        monkeypatch.setattr(fsm, "recommended_probe_interval", _raise)
    else:
        monkeypatch.setattr(fsm, "recommended_probe_interval", lambda: broken)
    recorded = []
    real = fsm.record_probe_failure
    monkeypatch.setattr(fsm, "record_probe_failure", lambda **kw: (recorded.append(kw), real(**kw)))
    stub = service(fsm, healthy=False)
    assert stub._probe_verdict_stands_s() is None
    run(stub._probe_health_once())
    assert recorded == [{"stands_s": None}] and not fsm.known_down()   # recorded, vouching for nothing


def one_round(stub, monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) > 1:
            raise asyncio.CancelledError
    monkeypatch.setattr(gls.asyncio, "sleep", sleep)
    run(gls.GovernedLoopService._health_probe_loop(stub))
    return waits


@pytest.mark.parametrize("answer", [False, RuntimeError("refused"), asyncio.TimeoutError()])
def test_the_loop_records_a_failed_probe_with_how_long_it_vouches(clock, monkeypatch, answer):
    fsm = FailbackStateMachine()
    stub = service(fsm, healthy=answer)
    waits = one_round(stub, monkeypatch)
    assert waits[0] == 30.0
    assert fsm.known_down() and fsm.recovery_eta() == 1000.0 + 30.0 + stub._PROBE_TIMEOUT_S
    assert not fsm.should_attempt_primary()


def test_the_loop_withdraws_the_verdict_on_a_passing_probe(clock, monkeypatch):
    fsm = FailbackStateMachine()
    fsm.record_probe_failure(stands_s=500.0)
    one_round(service(fsm, healthy=True), monkeypatch)
    assert not fsm.known_down() and fsm.should_attempt_primary()


def test_the_verdict_outlasts_the_wait_for_the_next_probe(clock, monkeypatch):
    """Whatever the state: the next probe is due no later than the verdict's end."""
    for prepare in (lambda f: None, lambda f: f.record_primary_failure(FailureMode.TIMEOUT),
                    lambda f: f.record_primary_failure(FailureMode.CONNECTION_ERROR)):
        fsm = FailbackStateMachine()
        prepare(fsm)
        stub = service(fsm, healthy=False)
        one_round(stub, monkeypatch)
        assert fsm._probe_down_until - clock["t"] >= stub._probe_interval_s()


# -- the immediate route is real-time only ----------------------------------------------------------------------

@pytest.fixture
def batch_plane_open(monkeypatch):
    monkeypatch.setattr(dwp, "dw_batch_plane_enabled", lambda: True)


@pytest.mark.parametrize("route", ["immediate", "IMMEDIATE", " Immediate "])
def test_an_immediate_op_is_never_put_in_a_batch_whatever_its_budget(batch_plane_open, monkeypatch, route):
    ctx = SimpleNamespace(provider_route=route, sla="")
    for veto_switch in (True, False):                                      # not the deadline heuristic's to switch off
        monkeypatch.setattr(dwp, "dw_temporal_veto_enabled", lambda on=veto_switch: on)
        for remaining in (None, 10.0, 300.0, 10_000.0):
            assert dwp._dw_temporal_veto(ctx, remaining) is True


@pytest.mark.parametrize("route", ["standard", "complex", "background", "speculative", "", None])
def test_other_routes_keep_the_deadline_rule(batch_plane_open, monkeypatch, route):
    monkeypatch.setattr(dwp, "dw_temporal_veto_enabled", lambda: True)
    monkeypatch.setattr(dwp, "_dw_batch_safe_ceiling_s", lambda: 50.0)
    ctx = SimpleNamespace(provider_route=route, sla="")
    assert dwp._dw_temporal_veto(ctx, 300.0) is False and dwp._dw_temporal_veto(ctx, None) is False
    assert dwp._dw_temporal_veto(ctx, 45.0) is True


def test_an_immediate_op_is_not_forced_into_a_batch(batch_plane_open):
    ctx = SimpleNamespace(provider_route="immediate", sla="", op_id="op-1")
    assert dwp._slice36_should_force_batch(ctx, model_id="any", remaining_budget_s=10_000.0) is False
