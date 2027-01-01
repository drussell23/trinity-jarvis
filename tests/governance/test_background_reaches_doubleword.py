"""Background jobs reach the DoubleWord models the live catalog assigned them.

Live trial, 2026-12-31: every background job died at GENERATE. The static
"no DoubleWord" entry hid the catalog's models, the idle cascade then sent the
job to Claude, and the cost contract refused Claude for a job that writes."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance import candidate_generator as cg
from backend.core.ouroboros.governance import provider_heartbeat as ph
from backend.core.ouroboros.governance import provider_topology as pt

MODELS = ("maker/cheap-coder", "maker/second-coder")


@pytest.fixture(autouse=True)
def _as_in_the_live_run(monkeypatch):
    for name in ("JARVIS_TOPOLOGY_SENTINEL_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED",
                 "JARVIS_DW_CATALOG_AUTHORITATIVE", "JARVIS_TOPOLOGY_BG_CASCADE_ENABLED",
                 "JARVIS_JPRIME_HEALTHY", "JARVIS_DW_CATALOG_MAX_AGE_S"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED", "true")
    monkeypatch.setattr(pt, "_DYNAMIC_CATALOG", None)
    monkeypatch.setattr(pt, "dw_inactive_reason", lambda model: "")
    monkeypatch.setattr(pt, "_pin_and_fleet_guarded", lambda route, ranked: ranked)
    monkeypatch.setattr(pt, "_trusted_seed_dw_models_for_route", lambda route: ())
    monkeypatch.setattr(cg, "_claude_config_disabled", lambda: False)
    from backend.core import paid_prices
    monkeypatch.setattr(paid_prices, "realtime_per_token", lambda model: (1e-7, 1e-6))
    from backend.core import spend_pools
    monkeypatch.setattr(spend_pools, "live_now", lambda: "")


def _catalog(age_s: float = 0.0, **routes) -> None:
    pt.set_dynamic_catalog(routes, fetched_at_unix=time.time() - age_s)


def _idle_topology() -> pt.ProviderTopology:
    """The shipped policy, with the idle cascade's conditions met."""
    topology = pt.get_topology()
    cascade = dataclasses.replace(topology.idle_cascade, min_autonomous_headroom_usd=0.0)
    return dataclasses.replace(topology, idle_cascade=cascade)


# -- the catalog serves the route ---------------------------------------------

def test_every_decision_agrees_that_the_catalog_serves_background():
    _catalog(background=MODELS)
    topology = pt.get_topology()
    assert topology.catalog_models_for_route(" Background ") == MODELS
    assert topology.is_dw_blocked_for_route("background")[0] is False
    assert topology.is_dw_blocked_for_route("background", is_read_only=False)[0] is False
    assert topology.model_for_route_unified("background") == MODELS[0]
    assert cg._slice23_should_activate_sentinel("background") == (True, "catalog_assigned")


def test_a_route_the_policy_does_not_list_spends_nothing_on_the_catalog(monkeypatch):
    """Its models are cheap enough: what keeps them out is the list."""
    from backend.core import paid_prices
    monkeypatch.setattr(paid_prices, "realtime_per_token", lambda model: (1e-8, 1e-8))
    _catalog(speculative=MODELS)
    assert pt._catalog_ranked("speculative") == MODELS
    topology = pt.get_topology()
    assert topology.catalog_models_for_route("speculative") == ()
    assert topology.is_dw_blocked_for_route("speculative")[0] is True
    assert cg._slice23_should_activate_sentinel("speculative")[0] is False


@pytest.mark.parametrize("off", ["false", "0", "no", "off", " OFF "])
def test_an_explicit_off_still_wins(monkeypatch, off):
    _catalog(background=MODELS)
    monkeypatch.setenv("JARVIS_TOPOLOGY_SENTINEL_ENABLED", off)
    topology = pt.get_topology()
    assert topology.catalog_models_for_route("background") == ()
    assert topology.is_dw_blocked_for_route("background")[0] is True


def test_an_old_an_empty_and_a_switched_off_catalog_serve_nothing(monkeypatch):
    topology = pt.get_topology()
    assert topology.catalog_models_for_route("background") == ()
    _catalog(age_s=10 ** 6, background=MODELS)
    assert topology.catalog_models_for_route("background") == ()
    _catalog(background=())
    assert topology.catalog_models_for_route("background") == ()
    _catalog(background=MODELS)
    monkeypatch.setenv("JARVIS_DW_CATALOG_AUTHORITATIVE", "false")
    assert topology.catalog_models_for_route("background") == ()


def test_a_disabled_topology_serves_nothing():
    _catalog(background=MODELS)
    assert pt.ProviderTopology(enabled=False, catalog_routes=("background",)).catalog_models_for_route("background") == ()


def test_a_model_without_a_price_is_not_asked_for(monkeypatch):
    _catalog(background=MODELS)
    monkeypatch.setattr(pt, "dw_inactive_reason", lambda model: "no price" if model == MODELS[0] else "")
    assert pt.get_topology().catalog_models_for_route("background") == MODELS[1:]


@pytest.mark.parametrize("usd_per_m, limit, kept", [
    (10.0, 2.50, False), (2.51, 2.50, False), (2.50, 2.50, True), (0.6, 2.50, True), (None, 2.50, False),
    (10.0, None, True), (None, None, True)])
def test_the_price_limit_goes_by_what_the_meter_charges(monkeypatch, usd_per_m, limit, kept):
    """Kimi is listed without a price and charged at $10.00: it was ranked for a route limited to $2.50."""
    from backend.core import paid_prices
    from backend.core.ouroboros.governance import dw_catalog_classifier as classifier
    _catalog(background=MODELS[:1])
    monkeypatch.setattr(paid_prices, "realtime_per_token",
                        lambda model: None if usd_per_m is None else (99.0, usd_per_m / 1_000_000))
    monkeypatch.setattr(classifier, "gate_for_route",
                        lambda route: classifier.EligibilityGate(max_out_price_per_m=limit))
    want = MODELS[:1] if kept else ()
    assert pt.get_topology().catalog_models_for_route("background") == want
    assert pt.get_topology().dw_models_for_route("background") == want


def test_the_operators_limit_for_background_holds_on_the_real_prices(monkeypatch):
    monkeypatch.undo()
    from backend.core import paid_prices
    listed = paid_prices.priced_models("doubleword")
    kept = pt._within_price_limit("background", listed)
    assert "moonshotai/Kimi-K3.1-Pro" in listed and "moonshotai/Kimi-K3.1-Pro" not in kept
    assert kept and all(paid_prices.realtime_per_token(m)[1] * 1_000_000 <= 2.50 + 1e-9 for m in kept)


def test_the_fleet_guard_has_the_last_word(monkeypatch):
    _catalog(background=MODELS)
    monkeypatch.setattr(pt, "_pin_and_fleet_guarded", lambda route, ranked: ranked[::-1])
    assert pt.get_topology().catalog_models_for_route("background") == MODELS[::-1]


def test_an_unreadable_topology_is_a_no(monkeypatch):
    def broken():
        raise RuntimeError("unreadable")
    monkeypatch.setattr(pt, "get_topology", broken)
    assert cg._catalog_serves("background") is False


@pytest.mark.parametrize("raw, names", [(None, ()), ("background", ()), ({"a": 1}, ()),
                                        ([" Background ", "", 3, "complex"], ("background", "complex"))])
def test_the_route_list_is_read_strictly(raw, names):
    assert pt._parse_route_names(raw) == names


# -- Claude is never handed a background job that writes ----------------------

def test_work_that_writes_waits_and_work_that_reads_may_go_to_claude():
    topology = _idle_topology()
    assert topology.effective_fallback_for_route("background") == "cascade_to_claude"
    assert topology.fallback_for_op("background", is_read_only=False) == "queue"
    assert topology.fallback_for_op("background", is_read_only=True) == "cascade_to_claude"
    assert topology.fallback_for_op("standard", is_read_only=False) == topology.fallback_tolerance_for_route("standard")


def test_with_no_catalog_a_job_that_writes_is_not_sent_to_claude():
    topology = _idle_topology()
    assert topology.is_dw_blocked_for_route("background", is_read_only=False)[::2] == (True, "skip_and_queue")
    assert topology.is_dw_blocked_for_route("background", is_read_only=True)[::2] == (True, "cascade_to_claude")


# -- the whole dispatch --------------------------------------------------------

class _Claude:
    provider_name = "claude-api"

    async def generate(self, *args, **kwargs):
        raise AssertionError("Claude was asked for a background job that writes")


def _generator(monkeypatch, walk):
    gen = cg.CandidateGenerator.__new__(cg.CandidateGenerator)
    gen._fallback = _Claude()

    async def nothing(*args, **kwargs):
        return None
    monkeypatch.setattr(gen, "_local_then_paid", nothing, raising=False)
    monkeypatch.setattr(gen, "_try_free_lane_dispatch", nothing, raising=False)
    monkeypatch.setattr(gen, "_dispatch_via_sentinel", walk, raising=False)
    return gen


def _job():
    return SimpleNamespace(op_id="op-1", provider_route="background", is_read_only=False,
                           task_complexity="simple", target_files=(), description="write a test")


def _dispatch(gen):
    from datetime import datetime, timedelta, timezone
    return asyncio.run(gen._generate_dispatch(_job(), datetime.now(timezone.utc) + timedelta(seconds=30)))


def test_the_failed_job_of_the_live_trial_now_walks_the_catalogs_models(monkeypatch):
    _catalog(background=MODELS)
    asked = []

    async def walk(context, deadline, route):
        asked.append(route)
        return "written by DoubleWord"
    assert _dispatch(_generator(monkeypatch, walk)) == "written by DoubleWord"
    assert asked == ["background"]


def test_before_the_catalog_is_read_the_job_ends_cleanly(monkeypatch):
    async def walk(*args):
        raise AssertionError("no models to walk")
    monkeypatch.setattr(pt, "get_topology", lambda topology=_idle_topology(): topology)
    with pytest.raises(RuntimeError, match="background_dw_blocked_by_topology"):
        _dispatch(_generator(monkeypatch, walk))


# -- the health check -----------------------------------------------------------

def _answer(message, **extra):
    return {"choices": [{"message": message, "finish_reason": "length"}], **extra}


@pytest.mark.parametrize("data, alive", [
    (_answer({"content": "1"}), True),
    (_answer({"content": "", "reasoning": "We"}), True),
    (_answer({"content": None, "reasoning_details": [{"text": "We"}]}), True),
    (_answer({"content": ""}, usage={"completion_tokens": 1}), True),
    (_answer({"content": " "}, usage={"completion_tokens": 2}), True),
    (_answer({"content": ""}, usage={"completion_tokens": 0}), False),
    (_answer({"content": ""}, usage={"completion_tokens": "1"}), False),
    (_answer({"content": ""}, usage="none"), False),
    (_answer({"content": ""}), False),
    ({"choices": [], "usage": {"completion_tokens": 1}}, False),
    ({"error": "down"}, False),
    ([], False),
])
def test_a_thinking_models_single_token_is_an_answer(monkeypatch, data, alive):
    async def transport():
        return "http://probe", {}
    monkeypatch.setattr(ph, "_resolve_dw_probe_transport", transport)
    monkeypatch.setattr(ph, "_http_post_json", lambda *args: json.dumps(data))
    assert bool(asyncio.run(ph._default_dw_inference_dispatch()).strip()) is alive
