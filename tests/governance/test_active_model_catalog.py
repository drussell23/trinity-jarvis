"""One active-model catalog decides what DoubleWord is asked for, and the
routing announcement names nothing it does not know.

Live session 2026-12-03 (bt-2026-12-03-185656):

* The boot surface probe asked for ``Qwen/Qwen3.5-35B-A3B-FP8`` because the
  promotion ledger still held it as promoted. The request was refused as
  unpriced before it left, and that LOCAL refusal was recorded as a degraded
  DoubleWord transport and flipped the topology breaker.
* The batch-storage probe uploaded outside a metered batch, was refused by
  the meter, and recorded ``upstream_degraded``.
* Every op announced "Routing light task to Qwen 2.5 Coder 7B on G-C-P" on a
  Mac where no such model or host existed.

These pin the contract: active = priced AND (when a fresh live catalog is
known) served; the probe, the ledger's readers and the ranked route lists all
ask that one test; a refusal of our own is never a health verdict.
"""
from __future__ import annotations

import json
import logging
import time

import pytest

from backend.core import paid_prices
from backend.core.ouroboros.governance import brain_selector as bs
from backend.core.ouroboros.governance import dw_entitlement_fallback as ef
from backend.core.ouroboros.governance import dw_surface_probes as sp
from backend.core.ouroboros.governance import preflight_probe as pp
from backend.core.ouroboros.governance import provider_topology as pt
from backend.core.ouroboros.governance.dw_surface_health import (
    SurfaceHealthLedger, SurfaceKind, SurfaceVerdict,
)

#: Gone from DoubleWord's catalog; what the ledger still remembered.
RETIRED = "Qwen/Qwen3.5-35B-A3B-FP8"


def _priced():
    models = paid_prices.priced_models("doubleword")
    assert len(models) >= 2, "the price table prices no DoubleWord models"
    return models


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setattr(pt, "_CALLER_REFUSALS_SAID", set())
    # The policy as the file declares it, whatever topology an earlier test left cached.
    monkeypatch.setattr(pt, "_CACHED_TOPOLOGY", None)
    monkeypatch.setenv("JARVIS_DW_PROMOTION_LEDGER_PATH", str(tmp_path / "promotion.json"))
    monkeypatch.setenv("JARVIS_DW_SURFACE_HEALTH_PATH", str(tmp_path / "surface.json"))
    for name in ("JARVIS_DW_SURFACE_PROBE_MODEL", "JARVIS_DW_TRUSTED_MODELS", "DOUBLEWORD_MODEL"):
        monkeypatch.delenv(name, raising=False)
    pt.clear_dynamic_catalog()
    yield
    pt.clear_dynamic_catalog()


def _ledger(tmp_path, promoted):
    (tmp_path / "promotion.json").write_text(json.dumps({
        "schema_version": "dw_promotion.1",
        "records": [{"model_id": m, "quarantine_origin": "ambiguous_metadata", "promoted": True,
                     "promoted_at_unix": 1.0, "last_event_unix": 1.0} for m in promoted],
    }), encoding="utf-8")


def _serve(models, *, age_s=0.0):
    pt.set_dynamic_catalog({}, fetched_at_unix=time.time() - age_s, served_model_ids=models)


# ====================================================================== the one test
def test_a_priced_model_is_active_before_any_catalog_is_fetched():
    assert pt.dw_inactive_reason(_priced()[0]) == ""


def test_an_unpriced_model_is_never_active():
    why = pt.dw_inactive_reason(RETIRED)
    assert RETIRED in why and "paid_model_prices" in why


def test_no_name_is_not_active():
    for nothing in ("", "   ", None):
        assert pt.dw_inactive_reason(nothing) == "no model is named"


def test_a_priced_model_the_live_catalog_does_not_list_is_not_active():
    kept, gone = _priced()[0], _priced()[1]
    _serve([kept])
    assert pt.dw_inactive_reason(kept) == ""
    why = pt.dw_inactive_reason(gone)
    assert gone in why and "live catalog" in why


def test_the_served_test_ignores_case_but_not_the_name():
    kept = _priced()[0]
    _serve([kept.upper()])
    assert pt.dw_inactive_reason(kept) == ""
    _serve([kept + "-dottxt"])
    assert pt.dw_inactive_reason(kept)


def test_a_stale_catalog_does_not_decide(monkeypatch):
    kept, other = _priced()[0], _priced()[1]
    monkeypatch.setenv("JARVIS_DW_CATALOG_MAX_AGE_S", "60")
    _serve([kept], age_s=600.0)
    assert pt.live_dw_model_ids() is None
    assert pt.dw_inactive_reason(other) == "", "an old catalog is not evidence the model is gone"


def test_an_empty_catalog_is_unmeasured_not_empty():
    _serve([])
    assert pt.live_dw_model_ids() is None
    assert pt.dw_inactive_reason(_priced()[0]) == ""


def test_a_catalog_that_cannot_be_read_never_refuses_a_priced_model(monkeypatch):
    def boom():
        raise RuntimeError("holder unreadable")
    monkeypatch.setattr(pt, "live_dw_model_ids", boom)
    assert pt.dw_inactive_reason(_priced()[0]) == ""


def test_the_served_set_survives_junk_input():
    pt.set_dynamic_catalog({}, fetched_at_unix=time.time(), served_model_ids=[None, "", "  ", _priced()[0]])
    assert pt.live_dw_model_ids() == frozenset({_priced()[0].lower()})
    pt.set_dynamic_catalog({}, fetched_at_unix=time.time(), served_model_ids=12)   # not iterable
    assert pt.live_dw_model_ids() is None


def test_active_models_keeps_order_and_names_each_drop_once(caplog):
    a, b = _priced()[1], _priced()[0]
    with caplog.at_level(logging.WARNING):
        assert pt.active_dw_models([a, RETIRED, b, RETIRED], who="the promotion ledger") == (a, b)
        assert pt.active_dw_models([RETIRED], who="the promotion ledger") == ()
    said = [r.getMessage() for r in caplog.records if RETIRED in r.getMessage()]
    assert len(said) == 1 and "the promotion ledger" in said[0]
    assert pt.active_dw_models(None) == () and pt.active_dw_models([]) == ()


def test_the_policy_resolver_refuses_a_model_the_live_catalog_dropped():
    model = pt.dw_model_for("generation")
    assert model, "the policy's generation model is priced"
    _serve([m for m in _priced() if m != model])
    assert pt.dw_model_for("generation") == ""
    _serve(_priced())
    assert pt.dw_model_for("generation") == model


def test_the_discovery_runner_publishes_what_the_catalog_serves():
    import ast
    import inspect

    from backend.core.ouroboros.governance import dw_discovery_runner as runner
    calls = [n for n in ast.walk(ast.parse(inspect.getsource(runner)))
             if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "set_dynamic_catalog"]
    assert calls and all(any(k.arg == "served_model_ids" for k in c.keywords) for c in calls)


# ====================================================================== the ledger remembers; it does not decide
def test_the_boot_probe_asks_about_the_policy_model_not_the_ledgers(tmp_path):
    _ledger(tmp_path, [RETIRED])
    model = pp._resolve_surface_probe_model()
    assert model == pt.dw_model_for("generation") and model != RETIRED
    assert paid_prices.price_of("doubleword", model) is not None


def _two_models_the_policy_does_not_generate_with():
    policy = pt.dw_model_for("generation")
    others = [m for m in _priced() if m != policy]
    return others[0], others[1]


def test_the_operator_override_names_the_probe_model(monkeypatch):
    chosen, generation = _two_models_the_policy_does_not_generate_with()
    monkeypatch.setenv("DOUBLEWORD_MODEL", generation)
    assert pp._resolve_surface_probe_model() == generation, "the probe asks about the model generation uses"
    monkeypatch.setenv("JARVIS_DW_SURFACE_PROBE_MODEL", chosen)
    assert pp._resolve_surface_probe_model() == chosen, "the probe's own override wins"


def test_the_fleet_battery_leads_with_the_operators_generation_model(monkeypatch):
    from backend.core.ouroboros.governance import fleet_repair_battery as frb
    _chosen, generation = _two_models_the_policy_does_not_generate_with()
    monkeypatch.setenv("DOUBLEWORD_MODEL", generation)
    assert frb.default_models()[0] == generation


def test_no_probe_model_when_the_catalog_dropped_the_policy_model():
    model = pt.dw_model_for("generation")
    _serve([m for m in _priced() if m != model])
    assert pp._resolve_surface_probe_model() is None


def test_the_entitlement_fallback_never_offers_a_retired_model(tmp_path):
    live = _priced()[0]
    _ledger(tmp_path, [RETIRED, live])
    assert tuple(ef.default_preference_order()) == (live,)


def test_a_trusted_seed_route_never_ranks_a_retired_model(tmp_path):
    live = _priced()[0]
    _ledger(tmp_path, [RETIRED, live])
    got = pt._trusted_seed_dw_models_for_route("background")
    assert RETIRED not in got


def test_a_route_never_ranks_a_catalog_model_the_table_does_not_price(monkeypatch):
    live = _priced()[0]
    monkeypatch.setenv("JARVIS_DW_CATALOG_AUTHORITATIVE", "true")
    monkeypatch.setattr(pt, "_pin_and_fleet_guarded", lambda route, result: tuple(result))
    pt.set_dynamic_catalog({"standard": ("brand-new/Unpriced-1B", live)}, fetched_at_unix=time.time(),
                           served_model_ids=["brand-new/Unpriced-1B", live])
    topo = pt.ProviderTopology(enabled=True, routes={}, callers={})
    assert topo.dw_models_for_route("standard") == (live,)


class _Provider:
    is_available = True

    def __init__(self):
        self.uploads = []
        self.scoped = []

    def _compose_jsonl_batch_entry(self, entry):
        return json.dumps(entry)

    async def _upload_file(self, jsonl, *, op_id=""):
        from backend.core.ouroboros.governance import metered_doubleword as md
        self.uploads.append(json.loads(jsonl)["body"]["model"])
        self.scoped.append(bool(md._batch_scope.get()))
        return "file-1"


async def test_boot_preflight_probes_only_active_promoted_models(tmp_path, monkeypatch):
    live = _priced()[0]
    _ledger(tmp_path, [RETIRED, live])
    asked = []

    async def fake_daemon(*, model_ids, **kwargs):
        asked.append(tuple(model_ids))
        return None

    monkeypatch.setattr(pp, "is_preflight_enabled", lambda: True)
    monkeypatch.setattr(pp, "_is_recovery_daemon_enabled", lambda: True)
    monkeypatch.setattr(pp, "_run_preflight_with_recovery_daemon", fake_daemon)
    await pp.run_boot_preflight(dw_provider=_Provider())
    assert asked == [(live,)]


async def test_boot_preflight_is_skipped_when_every_promoted_model_is_retired(tmp_path, monkeypatch):
    _ledger(tmp_path, [RETIRED])
    asked = []

    async def fake_daemon(**kwargs):
        asked.append(kwargs)

    monkeypatch.setattr(pp, "is_preflight_enabled", lambda: True)
    monkeypatch.setattr(pp, "_is_recovery_daemon_enabled", lambda: True)
    monkeypatch.setattr(pp, "_run_preflight_with_recovery_daemon", fake_daemon)
    assert await pp.run_boot_preflight(dw_provider=_Provider()) is None
    assert asked == []


# ====================================================================== a refusal of our own is not a verdict
async def test_a_sweep_for_an_inactive_model_sends_nothing_and_records_nothing(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(pp, "is_surface_health_enabled", lambda: True)
    ran = []

    async def sweep(**kwargs):
        ran.append(kwargs)
        return {}

    monkeypatch.setattr(sp, "run_surface_sweep", sweep)
    with caplog.at_level(logging.WARNING):
        assert await pp.run_surface_health_sweep(provider=_Provider(), model_id=RETIRED) is None
    assert ran == []
    assert any(RETIRED in r.getMessage() and "nothing was sent" in r.getMessage() for r in caplog.records)
    assert not (tmp_path / "surface.json").exists()


async def test_a_sweep_for_an_active_model_runs(monkeypatch):
    monkeypatch.setattr(pp, "is_surface_health_enabled", lambda: True)
    ran = []

    async def sweep(**kwargs):
        ran.append(kwargs["model_id"])
        return {"ok": True}

    monkeypatch.setattr(sp, "run_surface_sweep", sweep)
    assert await pp.run_surface_health_sweep(provider=_Provider(), model_id=_priced()[0]) == {"ok": True}
    assert ran == [_priced()[0]]


async def test_the_boot_sweep_never_flips_the_breaker_for_a_retired_override(monkeypatch):
    from backend.core.ouroboros.governance import dw_transport_disambiguator as td
    flipped = []
    monkeypatch.setattr(td, "_flip_topology_breaker", lambda *a, **k: flipped.append(a))
    monkeypatch.setattr(pp, "is_surface_health_enabled", lambda: True)
    monkeypatch.setenv("JARVIS_DW_SURFACE_PROBE_MODEL", RETIRED)
    assert await pp.run_boot_surface_health_sweep(dw_provider=_Provider()) is None
    assert flipped == []


async def test_the_batch_probe_uploads_inside_a_declared_batch_scope(monkeypatch):
    from backend.core.ouroboros.governance import metered_doubleword as md
    monkeypatch.setattr(sp, "_batch_probe_allowed", lambda: True)
    provider = _Provider()
    verdict, diag, _ms = await sp.probe_batch_storage(provider, _priced()[0])
    assert verdict is SurfaceVerdict.HEALTHY and "file-1" in diag
    assert provider.scoped == [True], "outside a scope the meter refuses the upload"
    assert md._batch_scope.get() is False, "the scope ends with the probe"


async def test_the_batch_scope_ends_when_the_upload_raises(monkeypatch):
    from backend.core.ouroboros.governance import metered_doubleword as md
    monkeypatch.setattr(sp, "_batch_probe_allowed", lambda: True)

    class Broken(_Provider):
        async def _upload_file(self, jsonl, *, op_id=""):
            raise ConnectionError("reset")

    verdict, diag, _ms = await sp.probe_batch_storage(Broken(), _priced()[0])
    assert verdict is SurfaceVerdict.UPSTREAM_DEGRADED and "ConnectionError" in diag
    assert md._batch_scope.get() is False


async def test_the_batch_probe_does_not_run_when_the_lane_may_not_be_called(monkeypatch):
    monkeypatch.setattr(sp, "_batch_probe_allowed", lambda: False)
    provider = _Provider()
    assert await sp.probe_batch_storage(provider, _priced()[0]) is None
    assert provider.uploads == []


def test_the_batch_probe_asks_the_paid_lane_authority(monkeypatch):
    from backend.core import paid_lanes
    asked = []
    monkeypatch.setattr(paid_lanes, "paid_lane_allowed", lambda p: asked.append(p) or False)
    assert sp._batch_probe_allowed() is False and asked == ["doubleword"]
    monkeypatch.setattr(paid_lanes, "paid_lane_allowed", lambda p: True)
    assert sp._batch_probe_allowed() is True

    def boom(p):
        raise RuntimeError("authority unreadable")
    monkeypatch.setattr(paid_lanes, "paid_lane_allowed", boom)
    assert sp._batch_probe_allowed() is False, "unreadable is not permission"


async def test_an_unmeasured_batch_surface_keeps_its_last_record(monkeypatch, tmp_path, caplog):
    led = SurfaceHealthLedger(path=tmp_path / "h.json")
    led.record(SurfaceKind.BATCH_STORAGE, SurfaceVerdict.HEALTHY, latency_ms=5, diagnostic="earlier")

    async def not_run(provider, model_id):
        return None

    async def stream(provider, model_id):
        return SurfaceVerdict.HEALTHY, "", 9

    async def auth():
        return SurfaceVerdict.HEALTHY, ""

    monkeypatch.setattr(sp, "probe_batch_storage", not_run)
    monkeypatch.setattr(sp, "probe_direct_streaming", stream)
    monkeypatch.setattr(sp, "probe_auth_sync", auth)
    with caplog.at_level(logging.INFO):
        snap = await sp.run_surface_sweep(provider=object(), model_id="m", ledger=led)
    assert led.verdict_for(SurfaceKind.BATCH_STORAGE).diagnostic == "earlier"
    assert snap[SurfaceKind.DIRECT_STREAMING].verdict is SurfaceVerdict.HEALTHY
    assert any("batch=not_measured" in r.getMessage() for r in caplog.records)


async def test_a_measured_batch_surface_is_recorded(monkeypatch, tmp_path):
    led = SurfaceHealthLedger(path=tmp_path / "h.json")

    async def batch(provider, model_id):
        return SurfaceVerdict.UPSTREAM_DEGRADED, "upload_returned_none", 3

    async def stream(provider, model_id):
        return SurfaceVerdict.HEALTHY, "", 9

    async def auth():
        return SurfaceVerdict.HEALTHY, ""

    monkeypatch.setattr(sp, "probe_batch_storage", batch)
    monkeypatch.setattr(sp, "probe_direct_streaming", stream)
    monkeypatch.setattr(sp, "probe_auth_sync", auth)
    await sp.run_surface_sweep(provider=object(), model_id="m", ledger=led)
    rec = led.verdict_for(SurfaceKind.BATCH_STORAGE)
    assert rec.verdict is SurfaceVerdict.UPSTREAM_DEGRADED and rec.diagnostic == "upload_returned_none"


# ====================================================================== the announcement
def _result(**kw):
    base = dict(brain_id="qwen_coder", model_name="qwen-2.5-coder-7b", fallback_model="",
                routing_reason="complexity_match_light", task_complexity="light")
    base.update(kw)
    return bs.BrainSelectionResult(**base)


def test_the_announcement_names_the_task_and_the_reason_and_no_model_or_host():
    said = _result().narration()
    assert "complexity match light" in said
    assert "a heavy_code task" in _result(task_complexity="heavy_code").narration()
    assert "a trivial task" in _result(task_complexity="trivial", routing_reason="x").narration()
    lowered = said.lower()
    for absent in ("qwen", "coder", "7b", "g-c-p", "gcp", "routing light task to"):
        assert absent not in lowered, said


def test_the_announcement_never_carries_the_slots_model_whatever_it_is():
    for model in ("claude-sonnet-5-5", "some-new-model-9000", ""):
        said = _result(model_name=model, fallback_model=model).narration()
        assert not model or model.replace("-", " ").title() not in said
        assert model not in said or not model


def test_a_queued_task_still_says_it_is_queued():
    said = _result(provider_tier="queued").narration()
    assert "queued" in said.lower() and "budget" in said.lower()


def test_the_pure_selection_announces_the_same_way():
    sel = bs.BrainSelection(brain_id="qwen_coder_32b", model_alias="qwen-2.5-coder-32b",
                            reason_code="cai_intent_bug_fix", complexity="heavy_code",
                            intent_type="code_generation")
    said = sel.narration()
    assert said == _result(task_complexity="heavy_code", routing_reason="cai_intent_bug_fix").narration()
    assert "32b" not in said.lower() and "g-c-p" not in said.lower()


def test_an_absent_reason_is_said_as_nothing_not_as_none():
    assert "None" not in _result(routing_reason=None).narration()


# ====================================================================== code names no model the table does not price
def test_the_scanner_counts_doubleword_ids_the_table_does_not_price():
    from tests import paid_egress
    live = _priced()[0]
    text = f'''"""{RETIRED} in a docstring"""
A = "{RETIRED}"
B = "{live}"
C = "claude-sonnet-4-20250514"
D = "not/a model id with spaces"
'''
    found = paid_egress.unpriced_model_ids(text, paid_egress.priced_everywhere())
    assert dict(found) == {RETIRED: 1, "claude-sonnet-4-20250514": 1}


def test_the_ban_list_is_the_price_table():
    from tests import paid_egress
    everywhere = set(paid_egress.priced_everywhere())
    assert set(_priced()) <= everywhere and set(paid_prices.priced_models("claude")) <= everywhere


def test_the_fleet_battery_and_the_messaging_router_ask_the_policy():
    from backend.core.ouroboros.governance import fleet_repair_battery as frb
    from backend.system import messaging_router as mr
    models = frb.default_models()
    assert models and all(paid_prices.price_of("doubleword", m) is not None for m in models)
    assert len(set(models)) == len(models)
    assert frb.DEFAULT_MODELS == models
    with pytest.raises(AttributeError):
        frb.NOT_A_NAME
    assert paid_prices.price_of("doubleword", mr._router_model()) is not None


def test_the_messaging_router_override_wins_and_a_dropped_model_means_no_agentic_tier(monkeypatch):
    from backend.system import messaging_router as mr
    monkeypatch.setenv("DOUBLEWORD_ROUTER_MODEL", "operator/Chosen-1B")
    assert mr._router_model() == "operator/Chosen-1B"
    monkeypatch.delenv("DOUBLEWORD_ROUTER_MODEL")
    _serve([m for m in _priced() if m != mr._router_model()])
    assert mr._router_model() == ""


def test_the_fleet_battery_drops_a_model_the_catalog_dropped():
    from backend.core.ouroboros.governance import fleet_repair_battery as frb
    first, second = frb.default_models()
    _serve([m for m in _priced() if m != first])
    assert frb.default_models() == (second,), "the dropped model leaves no empty name behind"
    _serve([m for m in _priced() if m != second])
    assert frb.default_models() == (first,)


async def test_the_battery_cascades_through_the_policy_models_when_none_are_given():
    from backend.core.ouroboros.governance import fleet_repair_battery as frb
    asked = []

    async def caller(model, messages, *, max_tokens):
        asked.append(model)
        raise RuntimeError("no provider in a test")

    result = await frb.repair_one(caller, frb.BATTERY[0])
    assert asked and tuple(asked) == frb.default_models()
    assert result.applied is False
    asked.clear()
    await frb.repair_one(caller, frb.BATTERY[0], models=("only-this",))
    assert asked == ["only-this"]
    asked.clear()
    result = await frb.repair_one(caller, frb.BATTERY[0], models=())
    assert asked == [] and result.note == "no_models", "an empty list given is an empty list, not the default"


def test_the_sentinel_monitors_the_policy_models_when_none_are_given(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import fleet_repair_battery as frb
    from backend.core.ouroboros.governance.fleet_repair_sentinel import RepairSentinel
    monkeypatch.setenv("JARVIS_FLEET_CALIBRATION_PATH", str(tmp_path / "c.json"))

    async def caller(model, messages, *, max_tokens):
        raise RuntimeError("no provider in a test")

    assert RepairSentinel(model_caller=caller).monitored_models == frb.default_models() != ()
    assert RepairSentinel(model_caller=caller, monitored_models=("m",)).monitored_models == ("m",)
    assert RepairSentinel(model_caller=caller, monitored_models=()).monitored_models == ()


async def test_the_messaging_router_sends_nothing_without_a_model(monkeypatch):
    import aiohttp

    from backend.system import messaging_router as mr
    opened = []

    class Session:
        def __init__(self, *a, **k):
            opened.append(1)

        async def __aenter__(self):
            raise ConnectionError("a test opens no connection")

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    router = object.__new__(mr.MessagingRouter)
    router._learned = {}
    monkeypatch.setattr(mr, "_router_model", lambda: "")
    assert await router._route_doubleword("Sam", "hello", ["Messages", "WhatsApp"], None) is None
    assert opened == [], "no model: no request"
    monkeypatch.setattr(mr, "_router_model", lambda: _priced()[0])
    assert await router._route_doubleword("Sam", "hello", ["Messages", "WhatsApp"], None) is None
    assert opened == [1], "with a model the agentic tier is tried"
