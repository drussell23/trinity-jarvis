"""The engine's Claude prompts are laid out to be read from the prompt cache (PR C).

The prefix audit (2026-11-24, read-only, offline) found that NOTHING the engine
sent Claude was cached: the cached system blocks were turned into their Python
repr by the adaptive system prompt, a retry's failure envelope was put AHEAD of
the base, the op's id stood at the front of every phase's first message, and a
repair shared generate's front only up to where the repair block was inserted
in the middle. These tests hold what replaced it: every builder declares its
stable tiers (``core.prompt_layout``) and the one client marks them by the
shared rule (``claude_lane_transport.cache_marked``).
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest

httpx = pytest.importorskip("httpx")

from backend.core import prompt_layout  # noqa: E402
from backend.core.claude_lane_transport import cache_marked, how_asked  # noqa: E402
from backend.core.ouroboros.governance import metered_claude as mc  # noqa: E402
from backend.core.ouroboros.governance.adaptive_system_prompt import compose_system_prompt  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_layout():
    from backend.core.ouroboros.governance import dw_cache_economics as econ
    resets = (prompt_layout.reset, econ.reset_default_tracker, econ.reset_stable_prefix_learner,
              econ.reset_cache_floor_learner)
    for reset in resets:
        reset()
    yield
    for reset in resets:
        reset()


def repeated(fn, times=2):
    """The shared rule marks a tier once its reuse has been seen: call twice."""
    out = None
    for _ in range(times):
        out = fn()
    return out


# ================================================================== the system prompt
def test_a_first_attempt_system_prompt_is_the_base_byte_for_byte_and_its_core():
    base = "You are a precise code modification engine. " * 40
    out = compose_system_prompt(base_system_prompt=base, ctx=MagicMock(strategic_memory_prompt=""))
    assert out == base and prompt_layout.declared(out) == (len(base),)


def test_a_retrys_failure_envelope_follows_the_cached_base_never_precedes_it():
    base = "You are a precise code modification engine. " * 40
    ctx = MagicMock(strategic_memory_prompt="the candidate removed a public symbol", attempt=2, op_id="op-x")
    out = compose_system_prompt(base_system_prompt=base, ctx=ctx)
    assert out.startswith(base) and "<previous_failure_context>" in out[len(base):]
    assert prompt_layout.declared(out) == (len(base),)          # the base is still the stable core


def test_content_blocks_given_as_the_base_are_their_text_never_their_repr():
    out = compose_system_prompt(base_system_prompt=[{"type": "text", "text": "BASE",
                                                     "cache_control": {"type": "ephemeral"}}],
                                ctx=MagicMock(strategic_memory_prompt=""))
    assert out == "BASE"


# ================================================================== generate and repair share their front
def ctx_for(tmp_path, op_id="op-0001", **over):
    import dataclasses

    from backend.core.ouroboros.governance.op_context import OperationContext

    (tmp_path / "module.py").write_text("def existing_function():\n    return 1\n" * 30)
    made = OperationContext.create(target_files=("module.py",),
                                   description="Make existing_function return 2 and keep its callers working",
                                   signal_source="ai_miner")
    return dataclasses.replace(made, op_id=op_id, **over)


def repair():
    from backend.core.ouroboros.governance.op_context import RepairContext
    return RepairContext(iteration=1, max_iterations=3, failure_class="test", failure_signature_hash="ab" * 32,
                         failing_tests=("tests/test_module.py::test_two",),
                         failure_summary="AssertionError: 1 != 2", current_candidate_content="x = 1\n",
                         current_candidate_file_path="module.py")


def test_a_repair_shares_its_generates_whole_front_and_two_ops_share_it_too(tmp_path):
    from backend.core.ouroboros.governance.providers import _build_codegen_prompt

    generate = _build_codegen_prompt(ctx=ctx_for(tmp_path), repo_root=tmp_path, repo_roots=None)
    fixed = _build_codegen_prompt(ctx=ctx_for(tmp_path), repo_root=tmp_path, repo_roots=None,
                                  repair_context=repair())
    other_op = _build_codegen_prompt(ctx=ctx_for(tmp_path, op_id="op-0002"), repo_root=tmp_path, repo_roots=None)
    [front] = prompt_layout.declared(generate)
    assert fixed[:front] == generate[:front] == other_op[:front]               # the stable core, byte for byte
    assert "Op-ID: op-0001" not in generate[:front]                            # the op's id is the tail
    assert "REPAIR ITERATION 1/3" in fixed[front:] and "## Output Schema" in generate[:front]
    assert generate[front:].strip() == "Op-ID: op-0001"


def test_a_retrys_memory_and_a_correction_are_the_tail_too(tmp_path):
    from backend.core.ouroboros.governance.providers import _build_codegen_prompt

    first = _build_codegen_prompt(ctx=ctx_for(tmp_path), repo_root=tmp_path, repo_roots=None)
    retry = _build_codegen_prompt(ctx=ctx_for(tmp_path, strategic_memory_prompt="LAST TIME: removed a symbol",
                                              syntax_retry_feedback="line 3: unexpected indent"),
                                  repo_root=tmp_path, repo_roots=None)
    [front] = prompt_layout.declared(first)
    assert prompt_layout.declared(retry) == (front,) and retry[:front] == first[:front]   # the same core, exactly
    assert "LAST TIME" in retry[front:] and "Correction Required" in retry[front:]


def test_the_lean_prompt_keeps_its_op_id_and_a_retrys_memory_in_its_tail(tmp_path):
    from backend.core.ouroboros.governance.providers import _build_lean_codegen_prompt

    first = _build_lean_codegen_prompt(ctx_for(tmp_path), repo_root=tmp_path)
    retry = _build_lean_codegen_prompt(ctx_for(tmp_path, strategic_memory_prompt="LAST TIME: removed a symbol"),
                                       repo_root=tmp_path)
    other = _build_lean_codegen_prompt(ctx_for(tmp_path, op_id="op-0002"), repo_root=tmp_path)
    [front] = prompt_layout.declared(first)
    assert prompt_layout.declared(retry) == (front,) == prompt_layout.declared(other)
    assert first[:front] == retry[:front] == other[:front] and "Op-ID" not in first[:front]
    assert "LAST TIME" in retry[front:] and first[front:].strip() == "Op-ID: op-0001"


def test_the_plan_prompts_of_two_ops_differ_only_in_their_tail(tmp_path):
    from backend.core.ouroboros.governance.plan_generator import PlanGenerator

    pg = PlanGenerator(generator=MagicMock(), repo_root=tmp_path)
    one, two = (pg._build_plan_prompt(ctx_for(tmp_path, op_id=i)) for i in ("op-a", "op-b"))
    [front] = prompt_layout.declared(one)
    assert one[:front] == two[:front] and one[front:].strip() == "Op-ID: op-a"


# ================================================================== the one client marks them
def declared_request(model="claude-sonnet-5-5"):
    system = prompt_layout.compose("You are a precise code modification engine. " * 60)
    first = prompt_layout.compose("## Task\nGoal: fix it\n\n" + "context line\n" * 400, "", "Op-ID: op-1")
    return {"model": model, "max_tokens": 64, "system": system,
            "messages": [{"role": "user", "content": first}]}


def test_declared_tiers_are_marked_once_their_reuse_is_seen_and_the_text_is_unchanged():
    request = declared_request()
    first, marked_first = cache_marked(request)
    assert marked_first == 0 and first["system"] == request["system"]          # seen once: not paid for yet
    second, marked = cache_marked(request)
    assert isinstance(second["system"], list) and second["system"][0].get("cache_control")
    blocks = second["messages"][0]["content"]
    assert blocks[0].get("cache_control") and not blocks[-1].get("cache_control")     # the tail is never marked
    assert "".join(b["text"] for b in second["system"]) == request["system"]
    assert "".join(b["text"] for b in blocks) == request["messages"][0]["content"]
    assert marked == len(request["system"]) + len(blocks[0]["text"])


def test_nothing_is_marked_when_the_lifetime_is_zero_or_nothing_is_declared(monkeypatch):
    from backend.core import claude_lane_transport as clt
    request = declared_request()
    monkeypatch.setattr(clt, "cache_lifetime_s", lambda: 0.0)
    assert repeated(lambda: cache_marked(request))[1] == 0
    monkeypatch.undo()
    plain = {"model": "claude-sonnet-5-5", "max_tokens": 64, "system": "undeclared " * 200,
             "messages": [{"role": "user", "content": "undeclared " * 200}]}
    out, marked = repeated(lambda: cache_marked(plain))
    assert marked == 0 and out == plain


def test_the_metered_client_sends_the_marked_request_and_learns_what_it_read(monkeypatch, tmp_path):
    from backend.core import spend_ledger as sl
    from backend.core.ouroboros.governance import paid_lanes
    from backend.core.ouroboros.governance.aegis_provider_bridge import make_async_anthropic_client
    from tests.support import fake_credentials as fake

    monkeypatch.setattr(sl, "ledger_path", lambda: tmp_path / "ledger.db")
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "true")
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_CLAUDE_DAILY_CAP_USD",
                "JARVIS_AEGIS_URL", "JARVIS_AEGIS_ENABLED"):
        monkeypatch.delenv(env, raising=False)
    paid_lanes.reset_for_tests()
    sent, learned = [], []
    from backend.core.ouroboros.governance import doubleword_provider as dwp
    monkeypatch.setattr(dwp, "dw_cache_outcome", lambda model, size, usage: learned.append((model, size, usage)))

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": "{}"}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 40, "output_tokens": 2, "cache_read_input_tokens": 900,
                      "cache_creation_input_tokens": 0}})

    async def scenario():
        client = make_async_anthropic_client(api_key="test-key", max_retries=0,
                                             http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with mc.purpose("generate"):
            for _ in range(2):
                await client.messages.create(**declared_request())
    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(sl.close_ledger())
        paid_lanes.reset_for_tests()
    assert isinstance(sent[0]["system"], str)                                  # first sighting: plain
    assert isinstance(sent[1]["system"], list) and sent[1]["system"][0]["cache_control"]["type"] == "ephemeral"
    assert sent[1]["messages"][0]["content"][0]["cache_control"]["type"] == "ephemeral"
    [(model, size, usage)] = learned                                           # only the marked call teaches
    assert model == "claude-sonnet-5-5" and size > 0 and usage["prompt_tokens_details"]["cached_tokens"] == 900


# ================================================================== each phase asked as its tier
def test_a_phase_that_thinks_gets_its_tiers_room_and_generation_keeps_its_own(monkeypatch):
    monkeypatch.setattr(mc, "operator_pin", lambda: "")
    with mc.purpose("plan"):
        plan = mc.as_tiered({"model": mc.default_model(), "max_tokens": 512, "messages": []})
    with mc.purpose("generate"):
        generate = mc.as_tiered({"model": mc.default_model(), "max_tokens": 12345, "messages": []})
    assert plan["max_tokens"] == how_asked("ouroboros:plan")["max_tokens"] > 512
    assert generate["max_tokens"] == 12345


def test_the_live_self_critique_is_asked_as_the_review_tier():
    review, critique = how_asked("ouroboros:review"), how_asked("ouroboros:self_critique")
    assert critique == review and critique["model"] == "claude-opus-5-5"


def test_plan_asks_with_a_neutral_system_text_each_prompt_names_its_own_schema():
    from backend.core.ouroboros.governance import providers
    text = providers._PLAN_SYSTEM_PROMPT
    assert "expansion.1" not in text and "JSON" in text
    import inspect
    source = inspect.getsource(providers.ClaudeProvider.plan)
    assert "max_tokens=512" not in source and "system=_PLAN_SYSTEM_PROMPT" in source


def test_the_provider_no_longer_shapes_its_own_cache_blocks():
    from backend.core.ouroboros.governance import providers
    assert not hasattr(providers.ClaudeProvider, "_build_cached_system_blocks")


def test_the_micro_repair_is_asked_as_its_own_phase_with_bounded_room():
    """plan()'s one caller outside a named phase: without one it would be held
    at the provider's whole output budget against the goal's cap."""
    import ast
    from pathlib import Path

    micro, base = how_asked("ouroboros:micro_repair"), how_asked("ouroboros")
    assert micro["model"] == base["model"] and micro["effort"] == base["effort"]
    assert 0 < micro["max_tokens"] < how_asked("ouroboros:plan")["max_tokens"]
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/interactive_repair.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    inside = []
    for node in ast.walk(tree):
        if isinstance(node, ast.With) and any(
                isinstance(item.context_expr, ast.Call) and getattr(item.context_expr.func, "id", "") == "purpose"
                and [getattr(a, "value", None) for a in item.context_expr.args] == ["micro_repair"]
                for item in node.items):
            inside += [n for n in ast.walk(node) if isinstance(n, ast.Call)
                       and getattr(n.func, "attr", "") == "plan"]
    assert inside, "the micro-repair's plan() call is not inside its phase"
