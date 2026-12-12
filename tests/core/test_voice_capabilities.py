"""The voice brains know what JARVIS can do, from the declarations that do it.

Live session, 2026-11-09: asked for the latest news, JARVIS ran the searches
but (1) the conversational brain said "I can't look that up myself" -- its
prompt said it could not act and never mentioned the web; (2) every first
plan failed "Missing required query" -- the web agent declared no arguments,
so the planner sent none, and its research verb read only ``query``; (3) the
spoken answer said the news "has been gathered" and nothing of it -- the
research result had no message field, so the summary was given none of it.
"""
from __future__ import annotations

import asyncio
import json
import types

import pytest

from backend.core import agent_bindings as ab
from backend.core import voice_deep_brain as vdb
from backend.core import voice_two_brain as tb
from backend.core.action_contract import declared_actions


@pytest.fixture(scope="module")
def allowed():
    return ab.plannable_actions()


# --------------------------------------------------------------- the web agent

def test_the_web_agent_declares_what_it_does_with_its_arguments(allowed):
    from backend.neural_mesh.agents.web_search_agent import WebSearchAgent

    declared = declared_actions(WebSearchAgent)
    assert {"web_research", "read_web_page"} <= set(declared)
    assert allowed.get("web_research") == "web_search_agent" and allowed.get("read_web_page") == "web_search_agent"
    schemas = ab.action_arg_schemas(allowed)
    assert "query" in schemas["web_research"]["properties"] and "required" not in schemas["web_research"]
    assert schemas["read_web_page"]["required"] == ["url"]


class _Service:
    def __init__(self):
        self.queries = []

    async def research(self, *, query, max_results, max_sources, include_types):
        self.queries.append(query)
        return {"query": query, "summary": "raw page text", "sources": [
            {"url": "https://example.org/a", "title": "A", "read_success": True, "content_excerpt": "fact one"}]}

    async def read_page(self, *, url, max_chars):
        return {"url": url, "title": "T", "text": "page"}


def _agent(monkeypatch):
    from backend.neural_mesh.agents import web_search_agent as wsa

    agent = wsa.WebSearchAgent.__new__(wsa.WebSearchAgent)
    agent._service = _Service()
    agent._history, agent._history_limit = [], 10
    agent.knowledge_graph = None

    async def compose(self, goal, report, sources):
        return f"answer to {goal} [1]"
    monkeypatch.setattr(wsa.WebSearchAgent, "_compose_answer", compose)
    return agent


def test_research_answers_from_the_goal_when_no_query_is_given(monkeypatch):
    agent = _agent(monkeypatch)
    out = asyncio.run(agent.execute_task({"action": "web_research", "goal": "latest NBA news"}))
    assert agent._service.queries == ["latest NBA news"]
    assert out["answer"] == "answer to latest NBA news [1]" and out["sources"][0]["url"] == "https://example.org/a"
    assert out["result"].startswith("answer to latest NBA news [1]") and "Sources:" in out["result"]


def test_a_goal_without_a_verb_means_find_out_and_answer(monkeypatch):
    agent = _agent(monkeypatch)
    for action in ("", "execute"):
        out = asyncio.run(agent.execute_task({"action": action, "goal": "who won"}))
        assert out["action"] == "web_answer"


def test_undeclared_verbs_do_not_exist_and_a_page_needs_its_url(monkeypatch):
    agent = _agent(monkeypatch)
    with pytest.raises(ValueError, match="Unknown action"):
        asyncio.run(agent.execute_task({"action": "research_report", "goal": "x"}))
    with pytest.raises(ValueError, match="url"):
        asyncio.run(agent.execute_task({"action": "read_web_page"}))
    out = asyncio.run(agent.execute_task({"action": "read_web_page", "url": "https://example.org"}))
    assert out["result"]["url"] == "https://example.org"


def test_research_with_nothing_to_look_up_is_refused(monkeypatch):
    agent = _agent(monkeypatch)
    with pytest.raises(ValueError, match="look up"):
        asyncio.run(agent.execute_task({"action": "web_research"}))


# --------------------------------------------------------------- the planner's call

def test_run_steps_is_typed_by_each_capabilitys_contract(allowed):
    names = sorted(allowed)
    schemas = ab.action_arg_schemas(allowed)
    tool = vdb.run_steps_tool(names, schemas)
    variants = tool["function"]["parameters"]["properties"]["steps"]["items"]["anyOf"]
    by_cap = {v["properties"]["capability"]["enum"][0]: v for v in variants}
    assert set(by_cap) == set(names)
    page = by_cap["read_web_page"]
    assert "args" in page["required"] and page["properties"]["args"]["required"] == ["url"]
    research = by_cap["web_research"]
    assert "args" not in research["required"]                 # its goal is enough
    undeclared = [c for c, s in schemas.items() if s is None]
    for c in undeclared:
        assert by_cap[c]["properties"]["args"]["type"] == "object"
    # every variant carries the common step fields
    assert all({"id", "goal", "capability"} <= set(v["required"]) for v in variants)
    json.dumps(tool)                                           # serialisable as sent


def test_without_schemas_the_step_stays_untyped():
    tool = vdb.run_steps_tool(["a", "b"])
    item = tool["function"]["parameters"]["properties"]["steps"]["items"]
    assert item["properties"]["capability"]["enum"] == ["a", "b"]


# --------------------------------------------------------------- what is said

@pytest.mark.parametrize("result, says", [
    ({"status": "success", "result": "Opened Maps"}, "Opened Maps"),
    ({"status": "success", "answer": "It rained."}, "It rained."),
    ({"status": "success", "action": "calendar", "events": [{"title": "Standup"}]}, "Standup"),
    ({"status": "success", "action": "x"}, ""),
    ("plain words", "plain words"),
])
def test_what_a_step_says_is_what_came_back(result, says):
    said = vdb._said_by(result)
    assert (says in said) if says else said == ""
    assert "\"status\"" not in said


# --------------------------------------------------------------- the conversational brain

def test_the_fast_brain_is_told_what_it_can_do_from_the_registry(monkeypatch):
    tb._ABILITIES = (0, "")
    can = asyncio.run(tb.abilities())
    assert "live web" in can and "Open something on the user's screen" in can
    system = tb.fast_system(can)
    assert "What you can do:" in system and can in system
    assert "Never tell the user you cannot do something listed there" in system
    desc = tb.delegate_tool(can)["function"]["description"]
    assert can in desc
    # cached per bindings load: a second call does not rebuild
    calls = []
    monkeypatch.setattr(ab, "abilities_text", lambda allowed: calls.append(1) or "rebuilt")
    assert asyncio.run(tb.abilities()) == can and not calls
    ab.reload_bindings()
    assert asyncio.run(tb.abilities()) == "rebuilt" and calls == [1]
    tb._ABILITIES = (0, "")


def test_with_nothing_loaded_the_prompt_says_so():
    assert "nothing is loaded" in tb.fast_system("")


# --------------------------------------------------------------- an endpoint that refuses the typed schema

def _planning_task(monkeypatch, faults):
    from backend.core import voice_brain_lane as lane

    task = vdb.DeepTask("look something up", decision=lane.LaneDecision(True, "test"))
    task._allowed = {"web_research": "web_search_agent", "read_web_page": "web_search_agent"}
    task._arg_schemas = ab.action_arg_schemas(task._allowed)
    monkeypatch.setattr(lane, "brain_config",
                        lambda role: lane.BrainConfig(role=role, model="deep-model", reasoning_effort="", max_tokens=1))
    seen = []

    async def stream(self, messages, tools, caller, *, emit_thinking):
        items = tools[0]["function"]["parameters"]["properties"]["steps"]["items"]
        seen.append("typed" if "anyOf" in items else "untyped")
        if faults:
            raise faults.pop(0)
        return "", types.SimpleNamespace(tool_calls=[], usage={})
    monkeypatch.setattr(vdb.DeepTask, "_stream", stream)
    return task, seen


def test_a_refused_typed_schema_is_learned_and_the_call_made_untyped(monkeypatch):
    from backend.core import voice_brain_lane as lane

    vdb._UNTYPED_MODELS.clear()
    task, seen = _planning_task(monkeypatch, [lane.BrainFault("server", "schema not supported", 400)])
    asyncio.run(task._plan_call(0))
    assert seen == ["typed", "untyped"] and "deep-model" in vdb._UNTYPED_MODELS
    asyncio.run(task._plan_call(1))                      # learned: straight to untyped
    assert seen == ["typed", "untyped", "untyped"]
    vdb._UNTYPED_MODELS.clear()


@pytest.mark.parametrize("status, kind", [(500, "server"), (402, "economic"), (429, "rate_limited"),
                                          (0, "unreachable")])
def test_any_other_fault_is_the_turns(monkeypatch, status, kind):
    from backend.core import voice_brain_lane as lane

    vdb._UNTYPED_MODELS.clear()
    task, seen = _planning_task(monkeypatch, [lane.BrainFault(kind, "x", status)])
    with pytest.raises(lane.BrainFault):
        asyncio.run(task._plan_call(0))
    assert seen == ["typed"] and not vdb._UNTYPED_MODELS


# --------------------------------------------------------------- the planner's prompt, each fact once (2026-11-13)
def test_only_agents_with_declared_actions_or_an_entry_are_planned(allowed):
    """An agent that declares no action and takes no request in the user's
    words offers nothing to plan: nine such (the tier router, the intent
    classifiers, the health and pattern monitors) were a third of the prompt."""
    bindings = ab.get_agent_bindings()
    for name, agent_id in allowed.items():
        binding = bindings[agent_id]
        assert ab.binding_contracts(binding) or binding.entry, (name, agent_id)
    for internal in ("decide_tier", "classify_intent", "check_health", "detect_patterns"):
        assert internal not in allowed


def test_the_typed_tool_says_what_each_step_field_means_once(allowed):
    tool = vdb.run_steps_tool(sorted(allowed), ab.action_arg_schemas(allowed))
    variants = tool["function"]["parameters"]["properties"]["steps"]["items"]["anyOf"]
    for variant in variants:
        for field in vdb._STEP_FIELDS:
            assert "description" not in variant["properties"][field], field
    description = tool["function"]["description"]
    for field, spec in vdb._STEP_FIELDS.items():
        assert description.count(spec["description"]) == 1, field
    untyped = vdb.run_steps_tool(sorted(allowed))
    assert "Each step's fields" not in untyped["function"]["description"]
    assert untyped["function"]["parameters"]["properties"]["steps"]["items"]["properties"]["after"]["description"]


def test_the_catalogue_leaves_the_args_to_a_typed_tool(allowed):
    full = ab.planning_catalogue(allowed)
    lean = ab.planning_catalogue(allowed, with_args=False)
    assert "args:" in full and "args:" not in lean
    assert "read_web_page:" in lean and "returns:" in lean


def test_planning_untyped_puts_the_args_back_in_the_catalogue_once(monkeypatch):
    from backend.core import voice_brain_lane as lane

    vdb._UNTYPED_MODELS.clear()
    task, seen = _planning_task(monkeypatch, [lane.BrainFault("server", "schema not supported", 400)])
    lean = ab.planning_catalogue(task._allowed, with_args=False)
    task._catalogue_has_args = False
    task._messages = [{"role": "system", "content": f"{vdb._PLANNER_SYSTEM}{lean}\n\nIt is now noon."},
                      {"role": "user", "content": "Request: x"}]
    asyncio.run(task._plan_call(0))
    system = task._messages[0]["content"]
    assert seen == ["typed", "untyped"] and system.count("args:") == len(task._allowed)
    assert system.startswith(vdb._PLANNER_SYSTEM) and system.endswith("\n\nIt is now noon.")
    asyncio.run(task._plan_call(1))
    assert task._messages[0]["content"] == system              # once
    vdb._UNTYPED_MODELS.clear()
