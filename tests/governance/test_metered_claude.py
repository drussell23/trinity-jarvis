"""Every Claude request Ouroboros makes goes through the one paid seam
(``governance/metered_claude.py``, at the ONE client factory).

The real SDK is used throughout, over a mock HTTP transport: no test reaches
Anthropic, and what is sent is read off the wire.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import functools
import json
import sqlite3
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

httpx = pytest.importorskip("httpx")
anthropic = pytest.importorskip("anthropic")

from backend.core import spend_ledger as sl  # noqa: E402
from backend.core import voice_brain_lane as lane  # noqa: E402
from backend.core.ouroboros.governance import metered_claude as mc  # noqa: E402
from backend.core.ouroboros.governance import paid_lanes  # noqa: E402
from backend.core.ouroboros.governance.aegis_provider_bridge import make_async_anthropic_client  # noqa: E402

MODEL = "claude-haiku-5-5"
OV = REPO / "backend" / "core" / "ouroboros"


@pytest.fixture(autouse=True)
def _untiered(request, monkeypatch):
    """Most tests here are of the seam, not the tiers: the engine's tiers are
    taken out of the policy so a request is sent to the model it names. A
    test of the tiers asks for ``real_tiers``."""
    if "real_tiers" in request.fixturenames:
        return
    from backend.core import policy_file

    real = policy_file.section

    def without(name):
        found = real(name)
        if name == "claude_lane" and isinstance(found, dict):
            jobs = {k: v for k, v in (found.get("jobs") or {}).items() if not str(k).startswith("ouroboros")}
            return {**found, "jobs": jobs}
        return found
    monkeypatch.setattr(policy_file, "section", without)


@pytest.fixture
def real_tiers():
    """The policy file's own tiers."""


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    from tests.support import fake_credentials as fake

    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "true")
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_CLAUDE_DAILY_CAP_USD",
                "JARVIS_AEGIS_URL", "JARVIS_AEGIS_ENABLED", sl.BUDGET_TZ_ENV, "JARVIS_SPEND_HOLD_TTL_S"):
        monkeypatch.delenv(env, raising=False)
    paid_lanes.reset_for_tests()
    yield path
    asyncio.run(sl.close_ledger())
    paid_lanes.reset_for_tests()


def rows(path):
    if not path.exists():
        return []
    db = sqlite3.connect(str(path))
    try:
        return [(provider, model, job, state, json.loads(detail or "{}")) for provider, model, job, state, detail in
                db.execute("SELECT provider, model, job, state, detail FROM holds ORDER BY rowid")]
    finally:
        db.close()


def answered(text="Hello.", *, input_tokens=30, output_tokens=7, cache_read=0):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": MODEL,
            "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens,
                      "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": 0}}


def sse(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


STREAMED = sse(
    {"type": "message_start", "message": {**answered(""), "content": [], "stop_reason": None,
                                          "usage": {"input_tokens": 30, "output_tokens": 1}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hello"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": " there."}},
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 9}},
    {"type": "message_stop"})


class Wire:
    """What reached the transport, and what it answers."""

    def __init__(self, status=200, body=None, stream=False):
        self.requests, self.status, self.body, self.stream = [], status, body, stream

    def __call__(self, request):
        self.requests.append(json.loads(request.content or b"{}"))
        if self.stream:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=STREAMED)
        return httpx.Response(self.status, json=self.body if self.body is not None else answered())


def client_on(wire):
    return make_async_anthropic_client(api_key="test-key", http_client=httpx.AsyncClient(transport=httpx.MockTransport(wire)),
                                       max_retries=0)


def ask(client, **over):
    return client.messages.create(**{"model": MODEL, "max_tokens": 64,
                                     "messages": [{"role": "user", "content": "say hello"}], **over})


# ================================================================== the one factory
def test_the_factory_makes_a_client_that_is_the_sdks_own_and_on_the_seam():
    client = make_async_anthropic_client(api_key="test-key")
    # The metered client, built by the Anthropic seam (backend.core.anthropic_seam):
    # its guarded subclass of it, bound to the key, so every request is checked.
    assert isinstance(client, anthropic.AsyncAnthropic) and type(client).__mro__[1] is mc.metered_class()
    assert type(client).__qualname__.endswith("[seam]") and type(client.messages).__name__ == "MeteredMessages"
    faster = client.with_options(timeout=5.0)                  # a copy is a client of its own: metered too
    assert type(faster) is type(client) and type(faster.messages).__name__ == "MeteredMessages"


def test_nothing_else_under_the_engine_builds_an_anthropic_client():
    """The seal is at the factory, so it holds only while the factory is the
    one place a client is made: read from the source."""
    builders = []
    for path in sorted(OV.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                if name in ("AsyncAnthropic", "Anthropic", "AnthropicBedrock", "AsyncAnthropicBedrock", "AnthropicVertex",
                            "AsyncAnthropicVertex"):
                    builders.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert all(b.startswith("backend/core/ouroboros/governance/aegis_provider_bridge.py:") for b in builders), builders
    bridge = (OV / "governance" / "aegis_provider_bridge.py").read_text(encoding="utf-8")
    factory = bridge[bridge.index("def make_async_anthropic_client("):]
    assert "AsyncAnthropic = metered_class()" in factory and "from anthropic import AsyncAnthropic" not in factory


def test_the_engine_reaches_for_no_surface_that_is_not_metered():
    used = []
    for path in sorted((OV / "governance").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "beta" and isinstance(node.value, ast.Name) \
                    and "client" in node.value.id.lower():
                used.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert used == []


# ================================================================== one call, one hold
def test_a_request_is_held_priced_and_settled_at_what_the_provider_reported(ledger):
    wire = Wire(body=answered(input_tokens=30, output_tokens=7, cache_read=3000))
    response = asyncio.run(ask(client_on(wire)))
    assert response.content[0].text == "Hello." and len(wire.requests) == 1
    [(provider, model, job, state, detail)] = rows(ledger)
    assert (provider, model, job, state) == ("claude", MODEL, "ouroboros:generation", "settled")
    assert detail["usage"]["input"] == 30 and detail["usage"]["output"] == 7 and detail["usage"]["cache_read"] == 3000
    assert "settled_at" not in detail                         # its own report, not an estimate


def test_the_job_names_what_the_call_was_for(ledger):
    async def scenario():
        client = client_on(Wire())
        with mc.purpose("  adversarial   review "):
            await ask(client)
        await ask(client)
    asyncio.run(scenario())
    assert [job for _p, _m, job, _s, _d in rows(ledger)] == ["ouroboros:adversarial review", "ouroboros:generation"]


class _Rewriting:
    """The paid seam, with what it sanitized standing in for the redactor's
    work: every "hello" in the words it was given is taken out."""

    def __init__(self, real, seen):
        self.real, self.seen = real, seen

    def __call__(self, provider, model, **kw):
        self.seen.append({k: kw[k] for k in ("job", "payload", "max_output_tokens", "tools")})
        inner = self.real(provider, model, **kw)
        outer = self

        class Seam:
            async def __aenter__(self):
                paid = await inner.__aenter__()
                paid.payload = json.loads(json.dumps(paid.payload).replace("hello", "[REDACTED]"))
                return paid

            async def __aexit__(self, *exc):
                return await inner.__aexit__(*exc)
        return Seam()


def test_the_words_leave_as_the_seam_sanitized_them_and_everything_else_as_given(ledger, monkeypatch):
    seen = []
    monkeypatch.setattr(lane, "paid_call", _Rewriting(lane.paid_call, seen))
    wire = Wire()
    tools = [{"name": "read_file", "description": "Read a file.", "input_schema": {"type": "object", "properties": {}}}]
    asyncio.run(ask(client_on(wire), system="You say hello.", tools=tools, temperature=0.0))
    # The seam was given every part that carries words, the limit and the tools (they are priced)...
    assert seen == [{"job": "ouroboros:generation", "max_output_tokens": 64, "tools": tools,
                     "payload": {"messages": [{"role": "user", "content": "say hello"}], "system": "You say hello."}}]
    # ...and what reached the wire is what it handed back, not what the caller wrote.
    [sent] = wire.requests
    assert sent["system"] == "You say [REDACTED]." and sent["messages"][0]["content"] == "say [REDACTED]"
    from backend.core import prompt_layout
    assert sent["tools"] == prompt_layout.canonical(tools)                # in their one canonical form
    assert sent["max_tokens"] == 64 and sent["model"] == MODEL
    # ...but for what its MODEL's API refuses (core.model_profile): this one takes no sampling parameters.
    assert "temperature" not in sent


def test_a_streams_words_are_the_seams_too(ledger, monkeypatch):
    seen = []
    monkeypatch.setattr(lane, "paid_call", _Rewriting(lane.paid_call, seen))
    wire = Wire(stream=True)

    async def scenario():
        async with client_on(wire).messages.stream(model=MODEL, max_tokens=64, system="You say hello.",
                                                   messages=[{"role": "user", "content": "say hello"}]) as stream:
            return await stream.get_final_text()
    assert asyncio.run(scenario()) == "Hello there."
    assert wire.requests[0]["system"] == "You say [REDACTED]." and wire.requests[0]["messages"][0]["content"] == "say [REDACTED]"
    assert seen[0]["max_output_tokens"] == 64 and seen[0]["payload"]["system"] == "You say hello."


@pytest.mark.parametrize("change, kind", [
    ({"model": "claude-nobody-priced-this"}, "unpriced"),
])
def test_a_model_with_no_price_is_never_sent(ledger, change, kind):
    wire = Wire()
    with pytest.raises(lane.BrainFault) as fault:
        asyncio.run(ask(client_on(wire), **change))
    assert fault.value.kind == kind and wire.requests == [] and rows(ledger) == []


def test_with_the_paid_lanes_switched_off_nothing_is_sent(ledger, monkeypatch):
    """Twice over: a client made while the lanes were on does not send once
    they are off (the seam asks at every call), and none is made while they are."""
    wire = Wire()
    client = client_on(wire)
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "false")
    paid_lanes.reset_for_tests()
    with pytest.raises(lane.BrainFault) as fault:
        asyncio.run(ask(client))
    assert fault.value.kind == "lane_off" and wire.requests == [] and rows(ledger) == []
    with pytest.raises(paid_lanes.PaidLaneDisabled):
        client_on(wire)


def test_past_todays_cap_nothing_is_sent(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "0.0000001")
    wire = Wire()
    with pytest.raises(lane.BrainFault) as fault:
        asyncio.run(ask(client_on(wire)))
    assert fault.value.kind == "spend_cap" and wire.requests == []


def test_a_refusal_by_the_provider_is_the_sdks_own_error_and_the_hold_is_released(ledger):
    """The engine's retry and failover read the SDK's error types: they pass through untouched."""
    wire = Wire(status=429, body={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}})
    with pytest.raises(anthropic.RateLimitError):
        asyncio.run(ask(client_on(wire)))
    [(_p, _m, _job, state, _d)] = rows(ledger)
    assert state == "released" and len(wire.requests) == 1


# ================================================================== streams
def test_a_stream_is_the_sdks_own_stream_inside_one_hold_settled_when_it_is_left(ledger):
    wire = Wire(stream=True)

    closed_when_left = []

    async def scenario():
        async with client_on(wire).messages.stream(model=MODEL, max_tokens=64,
                                                   messages=[{"role": "user", "content": "say hello"}]) as stream:
            assert hasattr(stream, "response") and hasattr(stream, "text_stream")     # the engine reaches for these
            said = await stream.get_final_text()
        closed_when_left.append(rows(ledger)[0][3])           # settled on leaving the block, not when the loop ends
        return said
    assert asyncio.run(scenario()) == "Hello there." and closed_when_left == ["settled"]
    [(provider, _m, job, state, detail)] = rows(ledger)
    assert (provider, job, state) == ("claude", "ouroboros:generation", "settled") and wire.requests[0]["stream"] is True
    assert detail["usage"]["input"] == 30 and detail["usage"]["output"] == 9 and "settled_at" not in detail


def test_a_stream_left_early_is_settled_on_the_prompt_the_provider_counted(ledger):
    wire = Wire(stream=True)

    async def scenario():
        async with client_on(wire).messages.stream(model=MODEL, max_tokens=64,
                                                   messages=[{"role": "user", "content": "say hello"}]) as stream:
            async for _event in stream:
                raise RuntimeError("the engine stopped reading")
    with pytest.raises(RuntimeError):
        asyncio.run(scenario())
    [(_p, _m, _job, state, detail)] = rows(ledger)
    assert state == "settled" and detail["settled_at"] == "cut short: prompt + what it wrote"
    assert detail["usage"]["input"] == 30                      # as counted, not the ceiling it was held at


def test_what_ends_a_stream_is_told_to_the_seam_as_it_was(ledger):
    """A stream ended by the provider's refusal is released (not billed);
    the seam can only tell when it is given the error that ended it."""
    wire = Wire(stream=True)

    async def scenario():
        async with client_on(wire).messages.stream(model=MODEL, max_tokens=64,
                                                   messages=[{"role": "user", "content": "say hello"}]):
            response = httpx.Response(429, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
            raise anthropic.RateLimitError("slow down", response=response, body=None)
    with pytest.raises(anthropic.RateLimitError):
        asyncio.run(scenario())
    assert [state for _p, _m, _j, state, _d in rows(ledger)] == ["released"]


def test_a_stream_the_provider_refuses_to_open_releases_its_hold(ledger):
    wire = Wire(status=429, body={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}})

    async def scenario():
        async with client_on(wire).messages.stream(model=MODEL, max_tokens=64,
                                                   messages=[{"role": "user", "content": "x"}]):
            raise AssertionError("never entered")
    with pytest.raises(anthropic.RateLimitError):
        asyncio.run(scenario())
    [(_p, _m, _job, state, _d)] = rows(ledger)
    assert state == "released" and len(wire.requests) == 1    # refused before generating: not billed, and not left held


def test_a_stream_that_may_not_be_opened_holds_nothing(ledger):
    wire = Wire(stream=True)

    async def scenario():
        async with client_on(wire).messages.stream(model="claude-nobody-priced-this", max_tokens=64,
                                                   messages=[{"role": "user", "content": "x"}]):
            raise AssertionError("never entered")
    with pytest.raises(lane.BrainFault) as fault:
        asyncio.run(scenario())
    assert fault.value.kind == "unpriced" and wire.requests == [] and rows(ledger) == []


# ================================================================== what is not metered is refused
def test_what_is_not_metered_is_refused_not_passed_through(ledger):
    wire = Wire()
    client = client_on(wire)
    with pytest.raises(lane.BrainFault) as raw:
        asyncio.run(ask(client, stream=True))
    assert raw.value.kind == "not_configured" and "raw streamed create" in raw.value.detail
    with pytest.raises(lane.BrainFault) as beta:
        client.beta
    assert "beta surface" in beta.value.detail
    assert wire.requests == [] and rows(ledger) == []


# ================================================================== the engine's pool, and one goal's budget
def _task_ids(path):
    db = sqlite3.connect(str(path))
    try:
        return [row[0] for row in db.execute("SELECT task_id FROM holds ORDER BY rowid")]
    finally:
        db.close()


def test_every_call_made_for_one_goal_is_held_to_that_goals_budget(ledger):
    """The operation a call is made for is set where its generation begins
    (``providers``); the ledger then holds every call made for it together."""
    async def scenario():
        client = client_on(Wire())
        await ask(client)                                      # no goal known: its pool's share only
        token = mc.goal_var.set("op-0199-abc")
        try:
            await ask(client)
            with mc.purpose("review"):
                await ask(client)
        finally:
            mc.goal_var.reset(token)
    asyncio.run(scenario())
    assert _task_ids(ledger) == ["", "ouroboros:op-0199-abc", "ouroboros:op-0199-abc"]


def test_a_goal_that_has_used_its_budget_sends_nothing_more(ledger, monkeypatch):
    from backend.core import task_budget

    real = task_budget.limits
    monkeypatch.setattr(task_budget, "limits", lambda profile=None: (0.0, 1e-12, 40) if profile == "ouroboros_goal"
                        else real(profile))
    wire = Wire()

    async def scenario():
        client = client_on(wire)
        token = mc.goal_var.set("op-0200-spent")
        try:
            with pytest.raises(lane.BrainFault) as fault:
                await ask(client)
        finally:
            mc.goal_var.reset(token)
        await ask(client)                                      # another piece of work is not held to that goal
        return fault.value
    fault = asyncio.run(scenario())
    assert fault.kind == "task_budget_exhausted" and len(wire.requests) == 1


def test_the_engine_spends_from_its_own_pool_and_waits_for_the_user(ledger, monkeypatch):
    from backend.core import policy_file, spend_pools

    real = policy_file.section
    pools = {"default": "live_interactive", "pools": {
        "live_interactive": {}, "ouroboros_autonomous": {"jobs": ["ouroboros"], "daily_cap_usd": 1e-12}}}
    monkeypatch.setattr(policy_file, "section", lambda name: pools if name == "spend_pools" else real(name))
    wire = Wire()
    with pytest.raises(lane.BrainFault) as spent:
        asyncio.run(ask(client_on(wire)))
    assert spent.value.kind == "spend_cap" and "ouroboros_autonomous pool" in spent.value.detail and wire.requests == []
    pools["pools"]["ouroboros_autonomous"] = {"jobs": ["ouroboros"], "yields_to_live_s": 120}
    spend_pools.reset_for_tests()
    spend_pools.live_signal(lambda: "a spoken command is running")
    try:
        with pytest.raises(lane.BrainFault) as waits:
            asyncio.run(ask(client_on(wire)))
    finally:
        spend_pools.reset_for_tests()
    # Not a failure but timing: it waits for the user (live_preemption turns it into the yield).
    assert waits.value.kind == "yield_to_live" and "waits: a spoken command is running" in waits.value.detail
    assert waits.value.waits_s > 0
    assert wire.requests == []
    asyncio.run(ask(client_on(wire)))                          # nobody is being served now: it goes
    assert len(wire.requests) == 1


def test_the_goal_is_set_where_an_operations_generation_begins():
    source = (REPO / "backend/core/ouroboros/governance/providers.py").read_text(encoding="utf-8")
    assert "_metered.goal_of(context), asked=_metered.asked_by_a_person(context), ctx=context, touched=repair_context)" in source


# ================================================================== phase tiers, from the policy
def test_each_phase_is_sent_to_its_tiers_model_effort_and_thinking_with_no_sampling_parameter(ledger, real_tiers):
    """Read from the real policy file; no environment variable pins the engine's model."""
    wire = Wire()

    async def scenario():
        client = client_on(wire)
        for phase in ("plan", "generate", "review"):
            with mc.purpose(phase):
                await ask(client, model=mc.default_model(), temperature=0.2, top_p=0.9,      # the engine's default
                          thinking={"type": "enabled", "budget_tokens": 2048})
    asyncio.run(scenario())
    from backend.core.claude_lane_transport import how_asked
    for sent, phase in zip(wire.requests, ("plan", "generate", "review")):
        tier = how_asked(f"ouroboros:{phase}")
        assert sent["model"] == tier["model"] and sent["output_config"] == {"effort": tier["effort"]}
        assert sent["thinking"] == {"type": tier["thinking"]}
        assert "temperature" not in sent and "top_p" not in sent
    assert [p for _pr, p, _j, _s, _d in rows(ledger)] == [how_asked(f"ouroboros:{p}")["model"] for p in
                                                          ("plan", "generate", "review")]


def test_a_caller_that_names_a_model_of_its_own_keeps_it_and_is_asked_as_it_asked(ledger, real_tiers):
    """Another lane (a hosted endpoint) or a tool configured with its own
    model is not routed by the engine's tiers."""
    wire = Wire()
    with mc.purpose("plan"):
        asyncio.run(ask(client_on(wire), temperature=0.3))
    [sent] = wire.requests
    # Its own model, and none of the plan tier's effort or thinking -- only what
    # that model's own profile requires (it takes no sampling parameters).
    assert sent["model"] == MODEL and "temperature" not in sent and "output_config" not in sent
    assert "thinking" not in sent and "extra_body" not in sent


def test_a_provider_configured_with_the_engines_default_takes_each_phases_tier(real_tiers):
    from backend.core.ouroboros.governance.providers import ClaudeProvider
    from backend.core.claude_lane_transport import how_asked
    engine = ClaudeProvider.__new__(ClaudeProvider)
    engine._configured_model = mc.default_model()
    with mc.purpose("plan"):
        assert engine._model == how_asked("ouroboros:plan")["model"]
    own = ClaudeProvider.__new__(ClaudeProvider)
    own._configured_model = "claude-sonnet-4-6"
    with mc.purpose("plan"):
        assert own._model == "claude-sonnet-4-6"


def test_the_frontier_plans_and_reviews_and_the_fast_tier_generates(real_tiers):
    from backend.core.claude_lane_transport import how_asked
    plan, review, generate = (how_asked(f"ouroboros:{p}")["model"] for p in ("plan", "review", "generate"))
    from backend.core.paid_prices import price_of
    frontier, fast = price_of("claude", plan), price_of("claude", generate)
    assert plan == review and frontier is not None and fast is not None
    rate = lambda price: price.rates("realtime", 1000).input                        # noqa: E731
    assert rate(fast) < rate(frontier)


def test_a_local_phase_is_never_sent_to_claude(ledger, real_tiers):
    wire = Wire()
    with pytest.raises(lane.BrainFault) as fault:
        with mc.purpose("triage"):
            asyncio.run(ask(client_on(wire), model=mc.default_model()))
    assert "served by local, never by Claude" in fault.value.detail and wire.requests == [] and rows(ledger) == []


def test_an_operators_model_pin_still_wins_over_the_tier(ledger, monkeypatch, real_tiers):
    from backend.core.ouroboros.governance import sovereign_override
    monkeypatch.setattr(sovereign_override, "pinned_for", lambda provider: MODEL if provider == "claude" else "")
    wire = Wire()
    token = mc.asked_var.set(True)                                      # an interactive session's own work
    try:
        with mc.purpose("plan"):
            asyncio.run(ask(client_on(wire), model=mc.default_model()))  # the plan tier would be the frontier model
    finally:
        mc.asked_var.reset(token)
    assert wire.requests[0]["model"] == MODEL != mc.tier("ouroboros:plan")["model"]


def test_a_repair_escalates_to_the_frontier_only_after_a_repair_of_the_same_goal_failed(ledger, real_tiers):
    from backend.core.claude_lane_transport import how_asked
    wire = Wire()

    async def scenario():
        client = client_on(wire)
        for goal in ("goal:a", "goal:a", "goal:a", "goal:b"):
            mc.enter("repair", goal)
            await ask(client, model=mc.default_model())
    asyncio.run(scenario())
    repair, escalated = how_asked("ouroboros:repair"), how_asked("ouroboros:repair_escalated")
    assert repair["model"] != escalated["model"]
    assert [r["model"] for r in wire.requests] == [repair["model"], escalated["model"], escalated["model"],
                                                   repair["model"]]


def test_there_is_no_model_pin_in_the_environment_or_the_loops_config(real_tiers):
    source = (REPO / "backend/core/ouroboros/governance/governed_loop_service.py").read_text(encoding="utf-8")
    assert "JARVIS_GOVERNED_CLAUDE_MODEL" not in source and "claude_model=_default_engine_model()" in source
    from backend.core.ouroboros.governance.governed_loop_service import _default_engine_model
    from backend.core.claude_lane_transport import how_asked
    assert _default_engine_model() == how_asked("ouroboros")["model"]


def test_the_phase_is_named_where_each_kind_of_call_is_made():
    governance = REPO / "backend/core/ouroboros/governance"
    assert 'with _purpose("plan", ctx):' in (governance / "plan_generator.py").read_text(encoding="utf-8")
    assert 'with _purpose("expand"):' in (governance / "context_expander.py").read_text(encoding="utf-8")
    assert 'with _purpose("review"):' in (governance / "self_critique.py").read_text(encoding="utf-8")
    providers = (governance / "providers.py").read_text(encoding="utf-8")
    assert '_metered.enter("repair" if repair_context is not None' in providers


def test_the_tools_are_sent_in_one_canonical_form(ledger):
    from backend.core import prompt_layout
    wire = Wire()
    tools = [{"name": "read_file", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
              "description": "Read."}]
    asyncio.run(ask(client_on(wire), tools=tools))
    assert wire.requests[0]["tools"] == prompt_layout.canonical(tools)
    assert list(wire.requests[0]["tools"][0]) == ["description", "input_schema", "name"]   # the order, not only the content


# ================================================================== one goal, one budget
def test_every_operation_of_one_signed_goal_is_held_to_one_budget(ledger):
    import types
    first = types.SimpleNamespace(op_id="op-1", intake_evidence_json='{"goal_id": "roadmap-7", "x": 1}')
    second = types.SimpleNamespace(op_id="op-2", intake_evidence_json='{"goal_id": "roadmap-7"}')
    loose = types.SimpleNamespace(op_id="op-3", intake_evidence_json="")
    assert mc.goal_of(first) == mc.goal_of(second) == "goal:roadmap-7" and mc.goal_of(loose) == "op:op-3"
    assert mc.goal_of(types.SimpleNamespace(op_id="", intake_evidence_json="not json")) == ""

    async def scenario():
        client = client_on(Wire())
        for ctx in (first, second, loose):
            mc.enter("generate", mc.goal_of(ctx))
            await ask(client)
    asyncio.run(scenario())
    assert _task_ids(ledger) == ["ouroboros:goal:roadmap-7", "ouroboros:goal:roadmap-7", "ouroboros:op:op-3"]


def test_a_goal_that_used_its_budget_in_one_operation_has_none_in_the_next(ledger, monkeypatch):
    from backend.core import task_budget
    real = task_budget.limits
    # Room for the first call's hold; what it then cost leaves none for another.
    monkeypatch.setattr(task_budget, "limits", lambda profile=None: (0.0, 2e-4, 40) if profile == "ouroboros_goal"
                        else real(profile))
    wire = Wire(body=answered(input_tokens=200_000, output_tokens=100))   # it cost more than it held

    async def scenario():
        client = client_on(wire)
        mc.enter("generate", "goal:g")
        await ask(client)                                   # the first operation spends the goal's budget
        mc.enter("repair", "goal:g")
        with pytest.raises(lane.BrainFault) as fault:
            await ask(client)                               # a second operation of the same goal: none left
        return fault.value
    assert asyncio.run(scenario()).kind == "task_budget_exhausted" and len(wire.requests) == 1


def test_work_a_person_asked_for_is_the_users_own_and_never_waits_for_itself(ledger, monkeypatch):
    import types
    from backend.core import spend_pools
    spend_pools.reset_for_tests()
    spend_pools.live_signal(lambda: "a spoken command is running")
    wire = Wire()
    try:
        async def scenario():
            client = client_on(wire)
            mc.enter("generate", "goal:asked", asked=mc.asked_by_a_person(types.SimpleNamespace(signal_source="voice_human")))
            await ask(client)
            mc.enter("generate", "goal:auto", asked=mc.asked_by_a_person(types.SimpleNamespace(signal_source="ai_miner")))
            with pytest.raises(lane.BrainFault):
                await ask(client)
        asyncio.run(scenario())
    finally:
        spend_pools.reset_for_tests()
    assert len(wire.requests) == 1
    jobs = [job for _p, _m, job, _s, _d in rows(ledger)]
    assert jobs[0] == "ouroboros_asked:generate" and spend_pools.pool_of(jobs[0]).default
    assert _task_ids(ledger)[0] == "ouroboros:goal:asked"            # still held to one goal's budget


# ================================================================== the operator's pin is interactive (PR A)
def test_an_interactive_pin_never_reaches_unattended_background_work(ledger, monkeypatch, real_tiers):
    from backend.core.ouroboros.governance import sovereign_override
    monkeypatch.setattr(sovereign_override, "pinned_for", lambda provider: MODEL if provider == "claude" else "")
    wire = Wire()

    async def scenario():
        client = client_on(wire)
        mc.enter("plan", "goal:night", asked=False)          # a sensor's goal: nobody asked for it now
        await ask(client, model=mc.default_model())
        mc.enter("plan", "goal:asked", asked=True)            # the operator asked: their pin
        await ask(client, model=mc.default_model())
    asyncio.run(scenario())
    assert [r["model"] for r in wire.requests] == [mc.tier("ouroboros:plan")["model"], MODEL]
    assert mc.operator_pin() == ""                                      # here, nobody asked
    token = mc.asked_var.set(True)
    try:
        assert mc.operator_pin() == MODEL
    finally:
        mc.asked_var.reset(token)


# ================================================================== Message Batches (PR B)
def batch_json(status="in_progress", **over):
    return {"id": "msgbatch_1", "type": "message_batch", "processing_status": status,
            "request_counts": {"processing": 0, "succeeded": 2, "errored": 1, "canceled": 0, "expired": 0},
            "ended_at": None, "created_at": "2026-11-24T00:00:00Z", "expires_at": "2026-11-25T00:00:00Z",
            "cancel_initiated_at": None, "archived_at": None,
            "results_url": "https://api.anthropic.com/v1/messages/batches/msgbatch_1/results", **over}


def results_jsonl():
    good = [{"custom_id": c, "result": {"type": "succeeded", "message": answered(input_tokens=1000, output_tokens=200)}}
            for c in ("a", "b")]
    bad = {"custom_id": "c", "result": {"type": "errored",
                                        "error": {"type": "error", "error": {"type": "api_error", "message": "x"}}}}
    return "\n".join(json.dumps(r) for r in (*good, bad)).encode()


class BatchWire:
    def __init__(self, create_status=200):
        self.created, self.create_status = [], create_status

    def __call__(self, request):
        path = request.url.path
        if request.method == "POST" and path.endswith("/messages/batches"):
            self.created.append(json.loads(request.content))
            if self.create_status != 200:
                return httpx.Response(self.create_status, json={"type": "error", "error": {
                    "type": "invalid_request_error", "message": "no"}})
            return httpx.Response(200, json=batch_json())
        if path.endswith("/results"):
            return httpx.Response(200, headers={"content-type": "application/binary"}, content=results_jsonl())
        return httpx.Response(200, json=batch_json("ended", ended_at="2026-11-24T01:00:00Z"))


def batch_requests(model=MODEL, n=3, text="summarize this"):
    return [{"custom_id": c, "params": {"model": model, "max_tokens": 100,
                                        "messages": [{"role": "user", "content": text}]}} for c in "abc"[:n]]


def held(path):
    if not path.exists():
        return []
    db = sqlite3.connect(str(path))
    try:
        return db.execute("SELECT state, mode, reserved_usd, actual_usd, ref, expires_at - created_at, day, job "
                          "FROM holds ORDER BY rowid").fetchall()
    finally:
        db.close()


def test_a_batch_is_held_at_submission_at_the_batch_rate_for_its_window_and_named_by_its_id(ledger):
    from backend.core import paid_prices
    wire = BatchWire()

    async def scenario():
        with mc.purpose("benchmark"):
            return await client_on(wire).messages.batches.create(requests=batch_requests())
    batch = asyncio.run(scenario())
    assert batch.id == "msgbatch_1" and len(wire.created[0]["requests"]) == 3
    [(state, mode, reserved, actual, ref, ttl, day, job)] = held(ledger)
    assert (state, mode, ref, job) == ("held", "batch", "msgbatch_1", "ouroboros:benchmark")
    assert ttl == pytest.approx(mc.batch_window_s())                           # the batch's window, not the call TTL
    price = paid_prices.price_of("claude", MODEL)
    assert reserved == pytest.approx(price.upper_bound(lane.prompt_ceiling_tokens(
        {"requests": [{"messages": r["params"]["messages"]} for r in batch_requests()]}, None), 300, "batch"))
    assert reserved < price.upper_bound(lane.prompt_ceiling_tokens(
        {"requests": [{"messages": r["params"]["messages"]} for r in batch_requests()]}, None), 300, "realtime")


def test_a_batch_is_settled_from_its_succeeded_results_when_they_are_read_to_the_end(ledger):
    from backend.core import paid_prices
    wire = BatchWire()

    async def scenario():
        client = client_on(wire)
        await client.messages.batches.create(requests=batch_requests())
        entries = [e async for e in await client.messages.batches.results("msgbatch_1")]
        return entries
    entries = asyncio.run(scenario())
    assert [e.result.type for e in entries] == ["succeeded", "succeeded", "errored"]
    [(state, _mode, _reserved, actual, _ref, _ttl, _day, _job)] = held(ledger)
    billed = paid_prices.price_of("claude", MODEL).cost(paid_prices.Usage(input=2000, output=400), "batch")
    assert state == "settled" and actual == pytest.approx(billed)           # the errored request is not billed


def test_a_batch_read_only_in_part_stays_held(ledger):
    wire = BatchWire()

    async def scenario():
        client = client_on(wire)
        await client.messages.batches.create(requests=batch_requests())
        results = await client.messages.batches.results("msgbatch_1")
        async for _entry in results:
            break
    asyncio.run(scenario())
    assert held(ledger)[0][0] == "held"


def test_a_batch_hold_outlives_its_process_and_is_settled_by_another(ledger):
    wire = BatchWire()
    asyncio.run(client_on(wire).messages.batches.create(requests=batch_requests()))
    asyncio.run(sl.close_ledger())
    db = sqlite3.connect(str(ledger))
    db.execute("UPDATE holds SET owner_pid = 999999, owner_started_at = 1")  # its process is gone
    db.commit()
    db.close()
    asyncio.run(sl.standing("claude"))                                      # lapses what has lapsed
    assert held(ledger)[0][0] == "held"                                     # not this one: the provider has the work

    async def later():
        return [e async for e in await client_on(wire).messages.batches.results("msgbatch_1")]
    asyncio.run(later())
    assert held(ledger)[0][0] == "settled"


def test_a_batch_past_its_window_counts_at_what_it_held_and_a_late_reading_still_settles_it(ledger):
    wire = BatchWire()
    asyncio.run(client_on(wire).messages.batches.create(requests=batch_requests()))
    db = sqlite3.connect(str(ledger))
    db.execute("UPDATE holds SET expires_at = created_at")
    db.commit()
    db.close()
    asyncio.run(sl.standing("claude"))
    state, _m, reserved, actual, _r, _t, day, _j = held(ledger)[0]
    assert state == "lapsed" and actual == pytest.approx(reserved)

    async def later():
        return [e async for e in await client_on(wire).messages.batches.results("msgbatch_1")]
    asyncio.run(later())
    from backend.core import paid_prices
    billed = paid_prices.price_of("claude", MODEL).cost(paid_prices.Usage(input=2000, output=400), "batch")
    state, _m, reserved, actual, _r, _t, day_after, _j = held(ledger)[0]
    assert state == "settled" and actual == pytest.approx(billed)          # what was billed, not what was held
    assert day_after == day                                                 # the day it was reserved, still


def test_a_batch_the_provider_refused_is_released(ledger):
    with pytest.raises(anthropic.BadRequestError):
        asyncio.run(client_on(BatchWire(create_status=400)).messages.batches.create(requests=batch_requests()))
    assert held(ledger)[0][0] == "released"


def test_a_batch_of_more_than_one_model_or_none_is_refused_before_anything_is_sent(ledger):
    wire = BatchWire()
    mixed = batch_requests() + batch_requests(model="claude-sonnet-5-5")[:1]
    for requests in (mixed, []):
        with pytest.raises(lane.BrainFault) as refused:
            asyncio.run(client_on(wire).messages.batches.create(requests=requests))
        assert "more than one model" in refused.value.detail
    assert wire.created == [] and held(ledger) == []


def test_a_batchs_words_leave_as_the_seam_sanitized_them(ledger):
    from tests.support import fake_credentials as fake
    wire = BatchWire()
    asyncio.run(client_on(wire).messages.batches.create(
        requests=batch_requests(text=f"my key is {fake.ANTHROPIC_KEY} please")))
    sent = json.dumps(wire.created[0])
    assert fake.ANTHROPIC_KEY not in sent and "please" in sent


def test_a_batch_over_the_days_cap_is_refused_before_it_is_sent(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "0.000001")
    wire = BatchWire()
    with pytest.raises(lane.BrainFault) as refused:
        asyncio.run(client_on(wire).messages.batches.create(requests=batch_requests()))
    assert refused.value.kind in ("spend_cap", "pool_exhausted") and wire.created == []


# ================================================================== the legacy integration's Claude provider (PR B1)
def test_the_legacy_integrations_claude_provider_is_on_the_seam(ledger, monkeypatch, real_tiers):
    """MultiProviderLLMClient's "anthropic" provider used to POST to the API
    host itself; it now asks the metered client, with the policy's model."""
    from backend.core.ouroboros import integration
    from backend.core.ouroboros.governance import aegis_provider_bridge

    wire = Wire()
    monkeypatch.setattr(aegis_provider_bridge, "make_async_anthropic_client", lambda **kwargs: client_on(wire))
    client = integration.MultiProviderLLMClient.__new__(integration.MultiProviderLLMClient)
    [static] = [p for p in integration.IntegrationConfig.PROVIDERS if p["name"] == "anthropic"]
    assert static["model"] == "" and static["api_base"] == ""                  # nothing named in code
    text = asyncio.run(client._call_provider({**static, "name": "anthropic-intelligent"}, "fix it", "be brief", 0.7, 64))
    assert text == "Hello."
    [sent] = wire.requests
    assert sent["model"] == mc.tier("ouroboros:legacy_integration")["model"] and sent["system"] == "be brief"
    assert "temperature" not in sent
    [(provider, _model, job, state, _detail)] = rows(ledger)
    assert (provider, job, state) == ("claude", "ouroboros:legacy_integration", "settled")
    source = (OV / "integration.py").read_text(encoding="utf-8")
    assert "api.anthropic.com" not in source and "claude-3-" not in source


# ================================================================== the lease is of the call's own price (2026-12-31)
CUT = sse(
    {"type": "message_start", "message": {**answered(""), "content": [], "stop_reason": None,
                                          "usage": {"input_tokens": 44188, "output_tokens": 1}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": '{"schema_version":'}})


def ending_in(error_type):
    return CUT + sse({"type": "error", "error": {"type": error_type, "message": "answer cut at $0.075000"}})


class Proxy:
    """Aegis's client: what it was asked to size, and what it answers."""

    def __init__(self, refuses=None):
        self.asked, self.refuses = [], refuses

    async def resize_lease(self, token, *, estimated_cost_usd, max_cost_usd):
        self.asked.append((token, estimated_cost_usd, max_cost_usd))
        if self.refuses:
            raise self.refuses
        return "sized"


@pytest.fixture
def proxied(ledger, monkeypatch):
    """The engine behind Aegis; returns what a proxy is installed with."""
    from backend.core.ouroboros.aegis import client as aegis_client
    monkeypatch.setenv("JARVIS_AEGIS_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(aegis_client, "is_enabled", lambda: True)

    def install(proxy):
        async def get():
            return proxy
        monkeypatch.setattr(aegis_client.AegisClient, "get", staticmethod(get))
        return proxy
    return install


class Leases(Wire):
    """A wire that keeps each request's lease header, and streams *content*."""

    def __init__(self, content=None):
        super().__init__(stream=content is not None)
        self.leases, self.kept, self.content = [], [], content

    def __call__(self, request):
        self.leases.append(request.headers.get("X-JARVIS-Lease"))
        self.kept.append(request.headers.get("X-Kept"))
        if self.content is None:
            return super().__call__(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=self.content)


async def streamed(client, headers=None, **over):
    async with client.messages.stream(**{"model": MODEL, "max_tokens": 64, "extra_headers": headers or {},
                                         "messages": [{"role": "user", "content": "write it"}], **over}) as stream:
        return "".join([text async for text in stream.text_stream])


GUESS = {"X-JARVIS-Lease": "guess", "X-Kept": "yes"}


@pytest.mark.parametrize("way", ["create", "stream"])
def test_a_call_leaves_under_a_lease_of_what_it_can_cost(proxied, ledger, way):
    proxy, wire = proxied(Proxy()), Leases(STREAMED if way == "stream" else None)
    client = client_on(wire)
    long = {"max_tokens": 16000, "extra_headers": GUESS}          # far more than such a call usually writes
    asyncio.run(streamed(client, **long) if way == "stream" else ask(client, **long))
    (token, price, most), = proxy.asked
    assert wire.leases == ["sized"] and token == "guess" and wire.kept == ["yes"]
    assert 0 < price < most
    from backend.core import paid_prices
    assert most > paid_prices.price_of("claude", MODEL).cost(paid_prices.Usage(output=16000))   # its whole output cap


@pytest.mark.parametrize("way", ["create", "stream"])
def test_a_refused_lease_sends_nothing_and_costs_nothing(proxied, ledger, way):
    refused = RuntimeError("lease denied: hourly burn cap exceeded")
    proxied(Proxy(refused))
    wire = Leases(STREAMED if way == "stream" else None)
    with pytest.raises(RuntimeError, match="lease denied"):
        asyncio.run(streamed(client_on(wire), GUESS) if way == "stream" else ask(client_on(wire), extra_headers=GUESS))
    assert wire.leases == [] and [r[3] for r in rows(ledger)] == ["released"]


def test_a_call_with_no_lease_or_no_proxy_is_sent_as_it_is(ledger, proxied, monkeypatch):
    proxy, wire = proxied(Proxy()), Leases()
    asyncio.run(ask(client_on(wire)))
    from backend.core.ouroboros.aegis import client as aegis_client
    monkeypatch.setattr(aegis_client, "is_enabled", lambda: False)
    asyncio.run(ask(client_on(wire), extra_headers=GUESS))
    assert proxy.asked == [] and wire.leases == [None, "guess"]


def test_an_answer_cut_by_the_spending_limit_is_a_fault_that_waits_for_money(ledger):
    from backend.core.ouroboros.aegis.forwarding import COST_CUT
    with pytest.raises(lane.BrainFault) as caught:
        asyncio.run(streamed(client_on(Leases(ending_in(COST_CUT)))))
    assert caught.value.kind == "spend_cap" and "$0.075000" in caught.value.detail
    assert isinstance(caught.value.__cause__, anthropic.APIStatusError)
    (row,) = rows(ledger)
    assert row[3] == "settled" and row[4]["usage"]["input"] == 44188        # what was used is still paid for


def test_any_other_error_in_a_stream_is_the_sdks_own(ledger):
    with pytest.raises(anthropic.APIStatusError, match="answer cut"):
        asyncio.run(streamed(client_on(Leases(ending_in("overloaded_error")))))
    assert [(r[3], r[4]["usage"]["input"]) for r in rows(ledger)] == [("settled", 44188)]      # it had begun: billed


def test_a_call_refused_before_it_began_costs_nothing(ledger):
    def refuses(request):
        return httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})
    with pytest.raises(anthropic.APIStatusError):
        asyncio.run(streamed(client_on(refuses)))
    assert [r[3] for r in rows(ledger)] == ["released"]


@pytest.mark.parametrize("body", [None, "text", {}, {"error": None}, {"error": "text"}, {"error": {"type": "other"}}])
def test_only_the_proxys_own_words_are_a_cut(body):
    assert mc._cut_off(type("E", (Exception,), {"body": body})()) is None and mc._cut_off(None) is None


async def _provider(rest, request):
    """A provider that counts 44,188 prompt tokens, then -- once *rest* is set -- answers."""
    from aiohttp import web
    out = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await out.prepare(request)
    await out.write(CUT)
    await rest.wait()
    await out.write(STREAMED[STREAMED.index(b"event: content_block_delta"):])
    return out


@contextlib.asynccontextmanager
async def _real_proxy(tmp_path, monkeypatch, rest):
    """The real Aegis daemon and its client, between the engine and :func:`_provider`."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from backend.core.ouroboros.aegis import client as aegis_client
    from backend.core.ouroboros.aegis.budget_state_machine import BudgetCaps, ImmutableBudgetStateMachine
    from backend.core.ouroboros.aegis.daemon import build_app
    from backend.core.ouroboros.aegis.upstream_registry import ENV_AEGIS_UPSTREAM_ANTHROPIC_URL
    upstream = web.Application()
    upstream.router.add_post("/v1/messages", functools.partial(_provider, rest))
    caps = BudgetCaps(session_cap_usd=5.0, hourly_burn_cap_usd=1.5, route_caps_usd={}, overrun_multiplier=1.5)
    budget = ImmutableBudgetStateMachine(caps=caps, wal_path=tmp_path / "wal.jsonl")
    async with contextlib.AsyncExitStack() as servers:
        claude = await servers.enter_async_context(TestServer(upstream))
        monkeypatch.setenv(ENV_AEGIS_UPSTREAM_ANTHROPIC_URL, str(claude.make_url("")).rstrip("/"))      # read as it is built
        app = build_app(budget=budget, bootstrap_psk="psk", lease_ttl_s=300, session_ttl_s=300, forwarding_enabled=True)
        aegis = await servers.enter_async_context(TestServer(app))
        monkeypatch.setenv("JARVIS_AEGIS_URL", str(aegis.make_url("")).rstrip("/"))
        monkeypatch.setattr(aegis_client, "is_enabled", lambda: True)
        proxy = aegis_client.AegisClient(aegis_url=str(aegis.make_url("")), bootstrap_psk="psk")
        monkeypatch.setattr(aegis_client.AegisClient, "get", staticmethod(lambda: asyncio.sleep(0, proxy)))
        try:
            yield
        finally:
            rest.set()
            await proxy.close()


async def _through_a_real_proxy(tmp_path, monkeypatch, *, sized):
    """One streamed call whose lease was asked for with the $0.05 guess."""
    from backend.core.ouroboros.governance import aegis_provider_bridge as bridge
    rest = asyncio.Event()
    async with _real_proxy(tmp_path, monkeypatch, rest):
        if sized:
            rest.set()
        else:                                          # the answer is still being written when the cut comes
            monkeypatch.setattr(bridge, "size_call_lease", lambda sent, **_: asyncio.sleep(0, sent))
        lease = await bridge.acquire_call_lease(op_id="op-1", route="standard", estimated_cost_usd=0.05)
        return await streamed(make_async_anthropic_client(max_retries=0), {"X-JARVIS-Lease": lease},
                              model="claude-sonnet-5-5", max_tokens=16000,
                              messages=[{"role": "user", "content": "one line of a file\n" * 9000}])


def test_last_nights_call_is_answered_whole(ledger, tmp_path, monkeypatch):
    assert asyncio.run(_through_a_real_proxy(tmp_path, monkeypatch, sized=True)) == '{"schema_version":Hello there.'


def test_last_nights_call_under_the_guess_is_cut_and_says_so(ledger, tmp_path, monkeypatch):
    with pytest.raises(lane.BrainFault, match="answer cut at"):
        asyncio.run(_through_a_real_proxy(tmp_path, monkeypatch, sized=False))


# ================================================================== what the operation says about its calls
@pytest.fixture
def heard(monkeypatch):
    """What the operation under way says about its calls, in order."""
    from backend.core.ouroboros.governance import op_events
    said = []
    monkeypatch.setattr(op_events, "called", lambda op, who, model: said.append(("asks", op, who, model)))
    monkeypatch.setattr(op_events, "answered", lambda op, who, model, *, ok, tokens_out=0, usd=0.0:
                        said.append(("told", op, ok, tokens_out, usd)))
    monkeypatch.setattr(op_events, "because", lambda op, cause, **_: said.append(("because", op, cause)))
    return said


def _for_op(work):
    from backend.core.ouroboros.governance import live_preemption

    async def scenario():
        with live_preemption.bound("op-7"):
            return await work()
    return asyncio.run(scenario())


def test_a_call_names_its_model_and_what_it_cost(ledger, heard):
    _for_op(lambda: ask(client_on(Wire(body=answered(input_tokens=30, output_tokens=7)))))
    (asks, told) = heard
    assert asks == ("asks", "op-7", "claude", MODEL)
    assert told[:4] == ("told", "op-7", True, 7) and told[4] > 0


def test_a_call_the_provider_refuses_was_not_answered(ledger, heard):
    with pytest.raises(Exception):
        _for_op(lambda: ask(client_on(Wire(status=400, body={"error": {"type": "invalid_request_error", "message": "no"}}))))
    assert heard[-1] == ("told", "op-7", False, 0, 0.0)


def test_a_call_that_may_not_be_made_says_why_and_asks_nobody(ledger, heard):
    with pytest.raises(Exception):
        _for_op(lambda: ask(client_on(Wire()), model="claude-never-priced"))
    assert heard == [("because", "op-7", "unpriced")]


@pytest.mark.parametrize("ends,ok", [(asyncio.CancelledError(), None), (GeneratorExit(), None), (ValueError("x"), False)])
def test_a_call_we_stopped_is_not_one_that_failed(monkeypatch, heard, ends, ok):
    monkeypatch.setattr(mc, "_held", lambda paid, entry: None)
    paid = types.SimpleNamespace(provider="claude", model="m", usage=None, input_usage=None, was_sent=True)
    with pytest.raises(type(ends)):
        with mc._told(paid, None, "op-7"):
            raise ends
    assert heard[-1] == ("told", "op-7", ok, 0, 0.0)


def test_a_held_call_is_told_to_whoever_follows_the_spending(monkeypatch, heard):
    from backend.core.ouroboros.governance import budget_desk, finishing_money
    told = []
    monkeypatch.setattr(budget_desk, "held", lambda: told.append("desk"))
    monkeypatch.setattr(finishing_money, "used", told.append)
    paid = types.SimpleNamespace(provider="claude", model="m", usage=None, input_usage=None, was_sent=True, hold="h-1")
    with mc._told(paid, "stop here", "op-7"):
        assert told == ["desk", "h-1"] and paid.preemption == "stop here"


def test_a_call_with_no_price_for_what_it_used_costs_nothing_known():
    price = types.SimpleNamespace(cost=lambda usage, mode: None)
    assert mc._cost(types.SimpleNamespace(usage=types.SimpleNamespace(output=5), price=price, mode="batch")) == (5, 0.0)


def test_a_yield_to_the_user_resumes_and_is_not_why_it_failed(heard):
    from backend.core.ouroboros.governance import live_preemption
    fault = lane.BrainFault("yield_to_live", "a voice turn")
    with pytest.raises(type(live_preemption.yield_error("op-7"))):
        mc._refused(fault, "op-7", True)
    assert heard == []
    mc._refused(fault, "op-7", False)
    assert heard == [("because", "op-7", "yield_to_live")]


def test_a_call_that_was_never_sent_was_not_answered(monkeypatch, heard):
    monkeypatch.setattr(mc, "_held", lambda paid, entry: None)
    with mc._told(types.SimpleNamespace(provider="claude", model="m", usage=None, input_usage=None, was_sent=False), None, "op-7"):
        pass
    assert heard[-1][2] is False


def test_an_answer_cut_by_the_spending_limit_says_so_on_its_operation(ledger, heard):
    from backend.core.ouroboros.aegis.forwarding import COST_CUT
    with pytest.raises(lane.BrainFault):
        _for_op(lambda: streamed(client_on(Leases(ending_in(COST_CUT)))))
    assert heard[-1] == ("because", "op-7", "spend_cap") and heard[-2][:4] == ("told", "op-7", False, 1)
    (row,) = rows(ledger)
    assert row[3] == "settled" and heard[-2][4] > 0
