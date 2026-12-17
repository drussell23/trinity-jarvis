"""No request is sent to a Claude model Anthropic has retired.

2026-11-23: seven requests from ``backend/core/ouroboros/claude_fallback.py``
went to ``claude-sonnet-4-20250514`` (retired 2026-06-15) and failed with
``not_found_error``. That model was written into the code as a default. A
model written into code is one Anthropic can retire under us; a model named in
the policy file (``brain_selection_policy.yaml``) is checked against the one
price table and changed in one place.

These tests hold that:

* every Claude model the policy names for a job is one the price table prices;
* the engine's and the assistant's defaults are resolved from the policy;
* forecasters price a model from the one price table;
* no file names more unpriced Claude ids than it did when the guard began
  (``tests/unpriced_models_baseline.json``), and no new file names any.
"""
from __future__ import annotations

import asyncio
import json
import types

import pytest

from backend.core import paid_prices
from tests import paid_egress


def _policy():
    import yaml

    from backend.core.ouroboros.governance.provider_topology import _locate_policy_yaml
    return yaml.safe_load(_locate_policy_yaml().read_text(encoding="utf-8"))


def _priced():
    return set(paid_prices.priced_models("claude"))


# ================================================================== the policy names only live models
def test_every_claude_model_the_policy_names_is_priced():
    policy, priced = _policy(), _priced()
    named = []
    for job, spec in (policy["assistant_models"]["jobs"] or {}).items():
        if spec.get("provider") == "claude":
            named += [(f"assistant_models.{job}", spec.get("model")), (f"assistant_models.{job}.conserve", spec.get("conserve"))]
    for job, spec in (policy["claude_lane"]["jobs"] or {}).items():
        if spec.get("provider", "claude") == "claude" and spec.get("model"):
            named.append((f"claude_lane.{job}", spec["model"]))
    named = [(where, model) for where, model in named if model]
    assert named, "the policy names no Claude model at all"
    unpriced = [(where, model) for where, model in named if model not in priced]
    assert unpriced == [], f"the policy names models the price table does not price (retired?): {unpriced}"


def test_every_claude_model_named_anywhere_in_the_policy_is_priced():
    """Not only the jobs: any value in the policy file that is a Claude model id
    (the economic router's cheap model, gated models, ...)."""
    priced = _priced()
    found = []

    def walk(node, where):
        if isinstance(node, dict):
            for key, value in node.items():
                if where == "paid_model_prices":
                    continue                                   # the table itself
                walk(value, f"{where}.{key}" if where else str(key))
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, f"{where}[{i}]")
        elif isinstance(node, str) and paid_egress._CLAUDE_ID.match(node.strip()):
            found.append((where, node.strip()))
    walk(_policy(), "")
    assert found, "the walk found no Claude model in the policy at all"
    unpriced = [(where, model) for where, model in found if model not in priced]
    assert unpriced == [], f"the policy names Claude models the price table does not price: {unpriced}"


def test_the_retired_model_is_priced_by_nobody():
    assert "claude-sonnet-4-20250514" not in _priced()
    assert paid_prices.realtime_per_token("claude-sonnet-4-20250514") is None


# ================================================================== the engine's defaults
def test_the_fallback_that_sent_the_retired_model_now_sends_the_engines_own(monkeypatch):
    from backend.core.ouroboros import claude_fallback
    from backend.core.ouroboros.governance import aegis_provider_bridge, metered_claude, paid_lanes

    sent = {}

    class Messages:
        async def create(self, **kwargs):
            sent.update(kwargs, job=metered_claude.job())
            return types.SimpleNamespace(content=[types.SimpleNamespace(text="{}")])

    async def no_lease(**kwargs):
        return None
    monkeypatch.setattr(paid_lanes, "allowed_verdict", lambda provider: paid_lanes.LaneVerdict(True, "test"))
    monkeypatch.setattr(aegis_provider_bridge, "make_async_anthropic_client",
                        lambda **kwargs: types.SimpleNamespace(messages=Messages()))
    monkeypatch.setattr(aegis_provider_bridge, "acquire_call_lease", no_lease)
    assert asyncio.run(claude_fallback.claude_inference("x", caller_id="synthesis_engine")) == "{}"
    assert sent["model"] == metered_claude.default_model() and sent["model"] in _priced()
    assert sent["job"] == f"{metered_claude.JOB_PREFIX}:synthesis_engine"     # held under the caller that asked
    asyncio.run(claude_fallback.claude_inference("x", model="claude-haiku-5-5"))
    assert sent["model"] == "claude-haiku-5-5"                                # a caller's own model is kept


def test_the_engines_other_defaults_are_the_policys():
    from backend.core.ouroboros.governance import fast_path_qa, metered_claude
    from backend.core.ouroboros.governance.governed_loop_service import GovernedLoopConfig
    from backend.core.ouroboros.governance.m10.bridge_adapters import synthesis_model
    from backend.core.ouroboros.governance.providers import ClaudeProvider
    from backend.core.ouroboros.governance.self_immunization import LLMMutationProvider

    engine = metered_claude.default_model()
    assert engine in _priced()
    assert GovernedLoopConfig().claude_model == engine
    assert ClaudeProvider(api_key="test-key-not-real")._configured_model == engine
    assert ClaudeProvider(api_key="test-key-not-real", model="claude-haiku-5-5")._configured_model == "claude-haiku-5-5"
    assert LLMMutationProvider(client=object())._model == engine
    assert fast_path_qa.model_name() == engine
    assert synthesis_model() == engine


# ================================================================== the assistant's defaults
def test_the_interactive_router_resolves_each_complexity_from_the_policy(monkeypatch):
    from backend.core import interactive_brain_router as ibr
    from backend.core.voice_brain_lane import job_model

    monkeypatch.delenv("JARVIS_INTERACTIVE_CLAUDE_MODEL", raising=False)
    for complexity in ("trivial", "light", "heavy", "complex"):
        assert ibr.claude_model_for(complexity) == job_model(f"interactive_{complexity}")[1]
        assert ibr.claude_model_for(complexity) in _priced()
    assert ibr.claude_model_for("unheard-of") == job_model("interactive_light")[1]
    monkeypatch.setenv("JARVIS_INTERACTIVE_CLAUDE_MODEL", "claude-opus-5-5")
    assert ibr.claude_model_for("heavy") == "claude-opus-5-5"                # the operator's word wins


def test_an_unconfigured_policy_names_no_model_rather_than_a_guess(monkeypatch):
    from backend.core import interactive_brain_router as ibr
    from backend.core import voice_brain_lane

    def nothing(job):
        raise voice_brain_lane.BrainFault("not_configured", job)
    monkeypatch.delenv("JARVIS_INTERACTIVE_CLAUDE_MODEL", raising=False)
    monkeypatch.setattr(voice_brain_lane, "job_model", nothing)
    assert ibr.claude_model_for("heavy") == ""


def test_the_assistants_cloud_paths_ask_the_one_resolver(monkeypatch):
    from backend.core import agentic_config, interactive_brain_router as ibr, prime_router
    from backend.core.jarvis_prime_client import JarvisPrimeConfig
    from backend.core.voice_brain_lane import job_model
    from backend.intelligence import unified_model_serving as ums

    for name in ("JARVIS_INTERACTIVE_CLAUDE_MODEL", "CLAUDE_DEFAULT_MODEL", "JARVIS_COMPUTER_USE_MODEL",
                 "JARVIS_REASONING_MODEL", "CLAUDE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    heavy = ibr.claude_model_for("heavy")
    assert job_model(prime_router._cloud_job())[1] == heavy
    assert ums._claude_model() == heavy
    assert JarvisPrimeConfig().claude_model == heavy
    assert agentic_config.ComputerUseConfig().model_name == job_model("computer_use")[1]
    assert agentic_config.AutonomyConfig().reasoning_model == job_model("interactive_complex")[1]
    monkeypatch.setenv("CLAUDE_MODEL", "claude-sonnet-4-20250514")             # the old .env pin is read by none of them
    assert job_model(prime_router._cloud_job())[1] == heavy and JarvisPrimeConfig().claude_model == heavy


def test_model_serving_prices_its_calls_from_the_one_table(monkeypatch):
    from backend.intelligence import unified_model_serving as ums

    monkeypatch.delenv("CLAUDE_DEFAULT_MODEL", raising=False)
    model = ums._claude_model()

    class Messages:
        async def create(self, **kwargs):
            assert kwargs["model"] == model
            return types.SimpleNamespace(content=[types.SimpleNamespace(text="ok")],
                                         usage=types.SimpleNamespace(input_tokens=1000, output_tokens=100))

    client = ums.ClaudeClient(api_key="test-key-not-real")
    client._client = types.SimpleNamespace(messages=Messages())
    monkeypatch.setattr(ums, "COST_TRACKING_ENABLED", True)
    out = asyncio.run(client.generate(ums.ModelRequest(messages=[{"role": "user", "content": "hi"}])))
    assert out.success and out.model_name == model
    rate = paid_prices.realtime_per_token(model)
    assert out.estimated_cost_usd == pytest.approx(1000 * rate[0] + 100 * rate[1])


# ================================================================== forecasters read the one table
def test_both_forecasters_price_a_claude_model_from_the_price_table():
    from backend.core.ouroboros.aegis import pricing
    from backend.core.ouroboros.governance import s2_predictive_budget as s2

    rate = paid_prices.realtime_per_token("claude-sonnet-5-5")
    assert rate == pytest.approx((2.00 / 1e6, 10.00 / 1e6))
    pricing.reset_cache_for_tests()
    got = pricing.cost_per_token_usd_sync(route="standard", model="claude-sonnet-5-5")   # cold: no yaml read yet
    assert (got.input_usd_per_token, got.output_usd_per_token) == pytest.approx(rate)
    got = asyncio.run(pricing.cost_per_token_usd(route="standard", model="claude-sonnet-5-5"))
    assert (got.input_usd_per_token, got.output_usd_per_token) == pytest.approx(rate)
    got = pricing.cost_per_token_usd_sync(route="standard", model="claude-sonnet-5-5")   # warm
    assert (got.input_usd_per_token, got.output_usd_per_token) == pytest.approx(rate)
    pricing.reset_cache_for_tests()
    assert s2._lookup_pricing("standard", "claude-sonnet-5-5") == pytest.approx(rate)
    # A model only the s2 rows hold is still priced by its row.
    row = s2._lookup_pricing("standard", "nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B-NVFP4")
    assert row == pytest.approx((0.0000005, 0.0000022))


def test_the_first_tier_is_the_realtime_rate():
    assert paid_prices.realtime_per_token("claude-haiku-5-5") == pytest.approx((0.10 / 1e6, 0.50 / 1e6))
    assert paid_prices.realtime_per_token("") is None


# ================================================================== the ratchet
def test_no_file_names_more_unpriced_claude_models_than_it_did():
    base = json.loads(paid_egress.UNPRICED_BASELINE.read_text(encoding="utf-8"))
    now = paid_egress.scan_unpriced(paid_egress.priced_everywhere())
    grew = {rel: (base.get(rel, 0), n) for rel, n in now.items() if n > base.get(rel, 0)}
    assert grew == {}, ("these files name paid models the price table does not price (retired, or never "
                        f"real): name the model in brain_selection_policy.yaml instead -- {grew}")
    lower = {rel: (n, now.get(rel, 0)) for rel, n in base.items() if now.get(rel, 0) < n}
    assert lower == {}, f"lower the baseline: python -m tests.paid_egress --unpriced -- {lower}"


def test_the_scan_counts_code_not_docstrings_and_not_priced_models():
    text = '''"""claude-sonnet-4-20250514 in a docstring"""
A = "claude-sonnet-4-20250514"
B = "claude-sonnet-5-5"
def f():
    """claude-3-haiku-20240307"""
    return "claude-3-haiku-20240307"
'''
    found = paid_egress.unpriced_model_ids(text, {"claude-sonnet-5-5"})
    assert dict(found) == {"claude-sonnet-4-20250514": 1, "claude-3-haiku-20240307": 1}


def test_the_files_fixed_here_name_no_unpriced_model():
    base = json.loads(paid_egress.UNPRICED_BASELINE.read_text(encoding="utf-8"))
    fixed = ("backend/core/ouroboros/claude_fallback.py", "backend/core/prime_router.py", "backend/core/prime_client.py",
             "backend/core/jarvis_prime_client.py", "backend/core/interactive_brain_router.py",
             "backend/intelligence/unified_model_serving.py", "backend/core/mind_client.py",
             "backend/core/agentic_config.py")
    assert [rel for rel in fixed if rel in base] == []
    assert [rel for rel in base if rel.startswith("backend/core/ouroboros/governance/")] == []
