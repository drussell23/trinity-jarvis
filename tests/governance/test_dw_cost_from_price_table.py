"""DoubleWord calls are costed from the one price table, per model (paper §114.8 defect 16).

``complete_sync`` (and four other accounting sites in the provider) priced
every DoubleWord model at one flat rate, 0.10 / 0.40 USD per million tokens,
whichever model served the call. The cost each call reports, the provider's
totals and its per-op budget now come from ``paid_model_prices``
(``backend.core.paid_prices``) at the model's own rate, in the mode the
request asked for -- the table the paid seam settles against.

No real provider is reached: a local aiohttp server answers, and the paid
seam is stood in (``tests.support.paid_seam_stand_in``).
"""
from __future__ import annotations

import logging

import pytest

from backend.core import paid_prices
from backend.core.ouroboros.governance import doubleword_provider as dwp

_USAGE = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}


@pytest.fixture(autouse=True)
def _held_by_the_seam(monkeypatch):
    from tests.support.paid_seam_stand_in import held_already
    held_already(monkeypatch)


def _two_priced_models():
    models = paid_prices.priced_models("doubleword")
    assert len(models) >= 2, "the price table prices at least two DoubleWord models"
    return models[0], models[1]


def _expected(model: str, mode: str) -> float:
    return paid_prices.price_of("doubleword", model).cost(paid_prices.usage_from_openai(_USAGE), mode)


async def _complete_sync_cost(model: str):
    """(the cost the call reported, the price mode its request asked for)."""
    from aiohttp import web
    from backend.core.ouroboros.governance.metered_doubleword import mode_of
    sent = {}

    async def serve(request):
        sent.update(await request.json())
        return web.json_response({"choices": [{"message": {"content": "ok"}}], "usage": _USAGE})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        dw = dwp.DoublewordProvider(api_key="test-key", base_url=f"http://127.0.0.1:{port}/v1",
                                    model="made-up/provider-default")   # the call's model is what is priced
        result = await dw.complete_sync("ping", system_prompt="a test", caller_id="cost_test", model=model,
                                        max_tokens=8, timeout_s=10.0)
        assert result.content == "ok"
        assert dw._stats.total_cost_usd == pytest.approx(result.cost_usd)
        return result.cost_usd, mode_of(sent)
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_complete_sync_costs_each_model_at_its_own_table_rate(monkeypatch):
    monkeypatch.delenv("JARVIS_DW_SERVICE_TIER_ENABLED", raising=False)
    monkeypatch.delenv("JARVIS_DW_RT_SERVICE_TIER", raising=False)
    first, second = _two_priced_models()
    costs = {}
    for model in (first, second):
        cost, mode = await _complete_sync_cost(model)
        assert cost == pytest.approx(_expected(model, mode)), model
        costs[model] = cost
    assert costs[first] != pytest.approx(costs[second])


def test_a_batch_is_costed_at_the_batch_rate_and_a_stream_at_its_mode():
    model, _ = _two_priced_models()
    for mode in ("batch", "async", "realtime"):
        assert dwp._priced_cost(model, _USAGE, mode) == pytest.approx(_expected(model, mode))
    assert dwp._priced_cost(model, _USAGE, "batch") < dwp._priced_cost(model, _USAGE, "realtime")


@pytest.mark.parametrize("body,mode", [({}, "async"), ({"service_tier": "priority"}, "realtime")])
def test_the_stream_accounting_uses_its_model_and_the_mode_its_body_asked_for(body, mode):
    model, _ = _two_priced_models()
    dw = dwp.DoublewordProvider(api_key="test-key", base_url="http://127.0.0.1:9/v1", model="not-this-one")
    dw._record_stream_cost(_USAGE, model, body)
    assert dw._stats.total_cost_usd == pytest.approx(_expected(model, mode))


def _calls_in(function: str):
    """The (model argument, mode argument) source of each _priced_cost call inside *function*."""
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(dwp))
    found = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function]
    assert len(found) == 1, function
    return [(ast.unparse(c.args[0]), ast.unparse(c.args[2])) for c in ast.walk(found[0])
            if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "_priced_cost"]


@pytest.mark.parametrize("function,model,mode", [
    ("poll_and_retrieve", "_s35p_model", "'batch'"),
    ("prompt_only", "effective_model", "'batch'"),
    ("_generate_raw", "_effective_model", "mode_of(body)"),
    ("complete_sync", "effective_model", "mode_of(body)"),
])
def test_every_accounting_site_prices_its_own_model_in_its_own_mode(function, model, mode):
    """The batch planes are billed at the batch rate, the realtime plane at the mode its body asked for."""
    assert _calls_in(function) == [(model, mode)]


def test_an_unpriced_model_costs_nothing_here_and_says_so(caplog):
    caplog.set_level(logging.WARNING)
    assert dwp._priced_cost("made-up/not-a-priced-model", _USAGE, "realtime") == 0.0
    assert any("not in paid_model_prices" in r.getMessage() for r in caplog.records)


def test_the_flat_rate_is_gone():
    assert not hasattr(dwp, "_DW_INPUT_COST_PER_M")
    assert not hasattr(dwp, "_DW_OUTPUT_COST_PER_M")
