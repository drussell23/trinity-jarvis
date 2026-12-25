"""Every DoubleWord model comes from the policy, and an absent local model costs nothing.

Live session 2026-12-02: O+V still asked DoubleWord for Qwen3.5-397B (shut
down 2026-10-30, HTTP 410) and Qwen3.5-35B (gone from the catalog), because
nine code defaults named models; and the local tier spent 39 s per call on a
lane the operator then retired (``ollama rm qwen2.5-coder:7b``). These pin:
one resolver (env override, else the policy, refusing an unpriced model, never
guessing), every site routed through it, and a local model the engine does not
serve is never dispatched to, never named in the banner.
"""
from __future__ import annotations

import ast
import asyncio
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import paid_prices
from backend.core.ouroboros.governance import candidate_generator as cg
from backend.core.ouroboros.governance import local_inference_director as lid
from backend.core.ouroboros.governance import provider_topology as pt
from backend.core.ouroboros.governance import rt_gate

REPO = Path(__file__).resolve().parents[2]
RETIRED = ("Qwen/Qwen3.5-397B-A17B-FP8", "Qwen/Qwen3.5-35B-A3B-FP8", "Qwen/Qwen3-14B-FP8",
           "deepseek-ai/DeepSeek-V4.1-Flash")
CALLERS = ("generation", "json_healer", "hive_rem", "hive_flow", "hive_embedding",
           "compaction", "semantic_triage", "ouroboros_plan",
           "voice_fast", "voice_deep")


def _topology(callers):
    return pt.ProviderTopology(enabled=True, routes={}, callers={
        k: pt.CallerTopology(dw_model=v, reason="") for k, v in callers.items()})


@pytest.fixture
def policy(monkeypatch):
    """A topology of our making, with the said-once memory cleared."""
    monkeypatch.setattr(pt, "_CALLER_REFUSALS_SAID", set())
    for name in ("JARVIS_T_A", "JARVIS_T_B"):
        monkeypatch.delenv(name, raising=False)

    def use(callers):
        monkeypatch.setattr(pt, "get_topology", lambda: _topology(callers))
    return use


# ---------------------------------------------------------------- the resolver
def test_the_policy_model_is_used_when_priced(policy):
    policy({"job": "zai-org/GLM-5.3"})
    assert pt.dw_model_for("job") == "zai-org/GLM-5.3"
    assert pt.dw_model_for("  JOB ") == "zai-org/GLM-5.3"            # caller names are case-blind


def test_the_first_env_override_set_wins_as_given(policy, monkeypatch):
    policy({"job": "zai-org/GLM-5.3"})
    monkeypatch.setenv("JARVIS_T_B", "operator/choice")
    assert pt.dw_model_for("job", "JARVIS_T_A", "JARVIS_T_B") == "operator/choice"
    monkeypatch.setenv("JARVIS_T_A", "  first/choice  ")
    assert pt.dw_model_for("job", "JARVIS_T_A", "JARVIS_T_B") == "first/choice"
    monkeypatch.setenv("JARVIS_T_A", "   ")                            # blank is not an override
    assert pt.dw_model_for("job", "JARVIS_T_A") == "zai-org/GLM-5.3"


def test_an_unpriced_policy_model_is_refused_once_never_guessed(policy, caplog):
    policy({"job": "Qwen/Qwen3.5-397B-A17B-FP8"})
    with caplog.at_level(logging.WARNING):
        assert pt.dw_model_for("job") == ""
        assert pt.dw_model_for("job") == ""
    said = [r for r in caplog.records if "no DoubleWord model for 'job'" in r.getMessage()]
    assert len(said) == 1 and "paid_model_prices" in said[0].getMessage()


def test_an_undeclared_caller_gets_none_and_is_named(policy, caplog):
    policy({})
    with caplog.at_level(logging.WARNING):
        assert pt.dw_model_for("ghost") == ""
    assert "declares no doubleword_topology.callers entry" in caplog.text


def test_an_unreadable_policy_gets_none(policy, monkeypatch):
    def boom():
        raise RuntimeError("yaml gone")
    monkeypatch.setattr(pt, "get_topology", boom)
    assert pt.dw_model_for("generation") == ""


def test_every_shipped_caller_resolves_to_a_priced_model(monkeypatch):
    for name in ("DOUBLEWORD_MODEL", "OUROBOROS_TRIAGE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    pt.reload_topology()
    paid_prices.reload()
    for caller in CALLERS:
        model = pt.dw_model_for(caller)
        assert model and model not in RETIRED, caller
        assert paid_prices.price_of("doubleword", model) is not None, (caller, model)


def test_no_production_code_names_a_retired_doubleword_model():
    """String values (not docstrings or comments) in tracked backend code."""
    files = subprocess.run(["git", "ls-files", "backend/*.py"], cwd=REPO,
                           capture_output=True, text=True, check=True).stdout.split()
    found = []
    for rel in files:
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        if not any(r in text for r in RETIRED):
            continue
        tree = ast.parse(text)
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and n.body and isinstance(n.body[0], ast.Expr)
                and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in docs and node.value in RETIRED):
                found.append(f"{rel}:{node.lineno}")
    assert found == []


# ------------------------------------------------------------ the routed sites
def test_the_sites_ask_the_policy(policy, monkeypatch):
    policy({"generation": "nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B-NVFP4",
            "hive_rem": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
            "hive_flow": "zai-org/GLM-5.3", "hive_embedding": "Qwen/Qwen3-Embedding-8B"})
    for name in ("DOUBLEWORD_MODEL", "JARVIS_HIVE_REM_MODEL", "JARVIS_HIVE_FLOW_MODEL",
                 "JARVIS_HIVE_EMBEDDING_MODEL"):
        monkeypatch.delenv(name, raising=False)
    from backend.core.ouroboros.governance import fleet_evaluator
    from backend.hive.model_router import HiveModelRouter
    assert fleet_evaluator._default_model() == "nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B-NVFP4"
    router = HiveModelRouter()
    assert (router._rem_model, router._flow_model, router._embedding_model) == (
        "deepseek-ai/DeepSeek-V4.1-Flash-1017", "zai-org/GLM-5.3", "Qwen/Qwen3-Embedding-8B")
    monkeypatch.setenv("DOUBLEWORD_MODEL", "operator/model")
    assert fleet_evaluator._default_model() == "operator/model"


def test_the_provider_default_is_the_policy_answer(monkeypatch):
    from backend.core.ouroboros.governance import doubleword_provider as dp
    assert dp._DW_MODEL and dp._DW_MODEL not in RETIRED


def test_triage_takes_the_policy_model_then_the_operator_s(policy, monkeypatch):
    from backend.core.ouroboros.governance import semantic_triage as st
    policy({"semantic_triage": "google/gemma-4-31B-it"})
    assert st.SemanticTriageEngine(None, REPO)._effective_model == "google/gemma-4-31B-it"
    policy({"semantic_triage": "Qwen/Qwen3.5-35B-A3B-FP8"})              # unpriced: refused
    monkeypatch.setattr(st, "_TRIAGE_MODEL", "operator/triage")
    assert st.SemanticTriageEngine(None, REPO)._effective_model == "operator/triage"


def test_the_healer_without_a_model_calls_nothing(policy, monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import json_healer as jh
    monkeypatch.setenv("JARVIS_JSON_HEAL_LLM_ENABLED", "true")
    monkeypatch.setenv("JARVIS_JSON_HEAL_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("JARVIS_JSON_HEAL_MODEL", raising=False)
    calls = []

    async def heal_call(**kw):
        calls.append(kw)
        return '{"ok": true}'
    policy({})
    out = asyncio.run(jh.heal_json_with_llm('{"ok": tru', heal_call=heal_call))
    assert out.failure_reason == "no_model_declared" and calls == []
    policy({"json_healer": "google/gemma-4-31B-it"})
    out = asyncio.run(jh.heal_json_with_llm('{"ok": tru', heal_call=heal_call))
    assert out.success and calls[0]["model"] == "google/gemma-4-31B-it"


# --------------------------------------------- the local engine's own registry
TAGS = {"models": [{"name": "qwen2.5-coder:3b", "size": 1_900_000_000},
                   {"name": "jarvis-prime:latest", "size": 1_900_000_000},
                   {"name": "qwen3-coder-ov:30b", "size": 18_580_000_000}]}


@pytest.fixture
def registry(monkeypatch):
    """The engine's /api/tags, counted, with no remembered reads."""
    monkeypatch.setattr(cg, "_REGISTRY_READS", {})
    monkeypatch.delenv("JARVIS_LOCAL_MODEL_NAME", raising=False)
    monkeypatch.delenv("JARVIS_LOCAL_REGISTRY_TTL_S", raising=False)
    state = {"tags": TAGS, "reads": 0}

    async def fetch(endpoint, *, timeout_s):
        state["reads"] += 1
        return state["tags"]
    monkeypatch.setattr(cg, "_fetch_tags", fetch)
    return state


def _served(base="http://e:11434", configured=""):
    return asyncio.run(cg.local_served_model(base, configured))


def test_a_configured_model_is_dispatched_only_if_served(registry):
    assert _served(configured="qwen2.5-coder:3b") == "qwen2.5-coder:3b"
    assert _served(configured="qwen3-coder-ov") == "qwen3-coder-ov:30b"     # base tag
    assert _served(configured="qwen2.5-coder:7b") == ""                     # removed: not chosen
    assert _served(configured="qwen2.5-coder") == "qwen2.5-coder:3b"        # an untagged pin takes its base


def test_a_tagged_pin_is_never_served_by_another_tag_of_its_family():
    with pytest.raises(cg.ModelPinUnavailable):
        cg.resolve_active_model(TAGS, pin="qwen2.5-coder:7b")


def test_with_nothing_configured_the_one_selection_answers(registry):
    assert _served() == "qwen3-coder-ov:30b"                                 # largest


def test_an_engine_serving_nothing_or_unreachable_is_skipped(registry):
    registry["tags"] = {"models": []}
    assert _served(base="http://a") == ""
    registry["tags"] = None
    assert _served(base="http://b") == ""
    reads = registry["reads"]
    assert _served(base="  ") == "" and registry["reads"] == reads           # no engine: not asked


def test_the_registry_is_read_once_per_window(registry, monkeypatch):
    _served(configured="qwen2.5-coder:3b")
    _served(configured="qwen2.5-coder:7b")
    assert registry["reads"] == 1
    monkeypatch.setenv("JARVIS_LOCAL_REGISTRY_TTL_S", "0")
    _served()
    assert registry["reads"] == 2


def test_the_config_names_the_pin_then_the_boot_tag_never_a_coded_model(monkeypatch):
    monkeypatch.delenv("JARVIS_LOCAL_MODEL_NAME", raising=False)
    monkeypatch.setattr(cg, "_ACTIVE_MODEL_TAG", "")
    assert lid.LocalConfig.from_env().model_name == ""
    monkeypatch.setattr(cg, "_ACTIVE_MODEL_TAG", "qwen2.5-coder:3b")
    assert lid.LocalConfig.from_env().model_name == "qwen2.5-coder:3b"
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_NAME", " pinned:1b ")
    assert lid.LocalConfig.from_env().model_name == "pinned:1b"


class _Client:
    made = []

    def __init__(self, cfg):
        _Client.made.append(cfg.model_name)

    async def generate(self, prompt, **kw):
        return SimpleNamespace(content="local answer")

    async def aclose(self):
        return None


@pytest.fixture
def local_tier(monkeypatch):
    _Client.made = []
    monkeypatch.setenv("JARVIS_LOCAL_PRIME_ENABLED", "true")
    monkeypatch.setattr(lid, "LocalPrimeClient", _Client)
    monkeypatch.setattr(rt_gate, "_LOCAL_SKIPS_SAID", set())


def _try():
    return asyncio.run(rt_gate._try_local("p", caller_id="t", system_prompt="", max_tokens=8,
                                          response_format=None, timeout_s=1.0))


def test_a_model_the_engine_does_not_serve_is_never_called(local_tier, monkeypatch, caplog):
    async def nothing(base, configured=""):
        return ""
    monkeypatch.setattr(cg, "local_served_model", nothing)
    with caplog.at_level(logging.INFO, logger=rt_gate.logger.name):
        assert _try() is None and _try() is None
    assert _Client.made == []                                                 # no client, no timeout
    assert caplog.text.count("local tier skipped") == 1


def test_a_served_model_is_called_by_its_served_name(local_tier, monkeypatch):
    async def served(base, configured=""):
        return "qwen3-coder-ov:30b"
    monkeypatch.setattr(cg, "local_served_model", served)
    assert _try() == "local answer"
    assert _Client.made == ["qwen3-coder-ov:30b"]


# ------------------------------------------------------------ the boot banner
def _banner(monkeypatch, *, local_on, model):
    from backend.core.ouroboros.battle_test.harness import BattleTestHarness
    from backend.core.ouroboros.governance import paid_lanes
    monkeypatch.setenv("JARVIS_LOCAL_PRIME_ENABLED", "true" if local_on else "false")
    monkeypatch.setattr(cg, "resolve_display_model", lambda: model)
    monkeypatch.setattr(paid_lanes, "posture", lambda: {
        "mode": "paid+local", "lanes": {"claude": {"allowed": True, "reason": ""},
                                        "doubleword": {"allowed": True, "reason": ""}}})
    printed = []
    BattleTestHarness._announce_lane_posture(SimpleNamespace(_repl_print=printed.append))
    (line,) = printed
    return line


def test_the_banner_names_a_local_lane_only_when_it_is_on_with_a_model(monkeypatch):
    assert "local qwen2.5-coder:3b + paid claude, doubleword" in _banner(
        monkeypatch, local_on=True, model="qwen2.5-coder:3b")
    off = _banner(monkeypatch, local_on=False, model="qwen2.5-coder:3b")
    assert "Lanes — paid claude, doubleword" in off and "local" not in off
    none = _banner(monkeypatch, local_on=True, model="")
    assert "Lanes — paid claude, doubleword" in none and "local" not in none
