"""Agentic voice tasks plan from the agents' OWN action contracts.

The live session of 2026-11-08 ("open Safari", "open Gmail in Chrome"): the
deep brain planned from capability labels while each agent executed its own
action names and fields, so every step failed in a new way ("Unknown action
'native_app_control'", "app_name is required", "Unknown action 'open_app'",
"execute_task requires an 'action' key", "Unknown spatial action:
get_active_app"), a page about Safari opened in Chrome was accepted as Done,
each retry was narrated, and the loop ran to its round and time limits.

Here: the contracts (``backend.core.action_contract``) are the one source for
the planner's catalogue, the dispatch payload and pre-dispatch validation; a
result is judged against the action's postcondition; progress narrates what
is new, once; the summary states the outcome once; and a step that failed the
same way ``JARVIS_VOICE_DEEP_REPEAT_LIMIT`` times is not planned that way again.

DoubleWord is ``tests.core.dw_stub`` (real HTTP on loopback); agents are the
real classes with their handlers recorded; nothing is opened, said or sent.
"""
from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core import look_and_act
from backend.core import action_contract as acm  # noqa: E402
from backend.core import agent_bindings as ab  # noqa: E402
from backend.core import desktop_open  # noqa: E402
from backend.core import runtime_task_orchestrator as rto_mod  # noqa: E402
from backend.core import voice_deep_brain as vdb  # noqa: E402
from backend.core import voice_two_brain as tb  # noqa: E402
from tests.core.dw_stub import StubDW, call, refuse, say  # noqa: E402
from tests.core.test_voice_two_brain import go, plan, turn, world  # noqa: E402,F401

REAL_CATALOGUE = vdb.capability_catalogue_text

#: The labels the live session planned with, none of which is an action.
LIVE_LABELS = ("native_app_control", "app_control", "open_app", "native_app_control_agent",
               "app_inventory", "get_active_app", "switch_space", "desktop_open")


def step(sid, goal, capability, args=None, **extra):
    out = {"id": sid, "goal": goal, "capability": capability}
    if args is not None:
        out["args"] = args
    out.update(extra)
    return out


def tool_replies(exchange):
    """The tool results the planner was shown in this request."""
    return [m["content"] for m in exchange.body["messages"] if m.get("role") == "tool"]


# ------------------------------------------------------------------ fixtures
class Handlers:
    """What ``look_and_act.interact_with_app`` was asked, in place of working by sight."""

    def __init__(self):
        self.calls = []
        self.results = []

    async def interact(self, payload):
        self.calls.append(dict(payload))
        if self.results:
            return self.results.pop(0)
        return {"success": True, "app": payload.get("app_name"), "steps_taken": 1,
                "final_message": f"worked in {payload.get('app_name')}"}


def stand_in_for_sight(monkeypatch, answer):
    """*answer* carries out ``interact_with_app``, under its real contract."""
    async def interact_with_app(payload):
        return await answer(payload)
    setattr(interact_with_app, acm.ATTR, getattr(look_and_act.interact_with_app, acm.ATTR))
    monkeypatch.setattr(look_and_act, "interact_with_app", interact_with_app)


@pytest.fixture
def live(world, monkeypatch):
    """The two-brain world with the REAL dispatch and catalogue: the planner
    sees the derived catalogue, steps reach real agent classes. Its apps are
    ones the hands found unreadable (core.app_readability), so working by
    sight -- the hands' fallback -- may be planned: these scenarios are about
    contracts, retries and narration, not about choosing the hands."""
    from backend.core import app_readability
    monkeypatch.setattr(app_readability, "readable", lambda app: False)
    monkeypatch.setattr(vdb, "capability_catalogue_text", REAL_CATALOGUE)
    rto = rto_mod.get_runtime_task_orchestrator()
    monkeypatch.setattr(rto, "_dispatch_to_agent", type(rto)._dispatch_to_agent.__get__(rto))   # the real dispatch
    handlers = Handlers()
    stand_in_for_sight(monkeypatch, lambda payload: handlers.interact(payload))
    opened = []

    async def open_app(name):
        opened.append(("app", name))
        return desktop_open.OpenOutcome(True, "app", name, name, "activate")

    monkeypatch.setattr(desktop_open, "open_app", open_app)
    world.handlers, world.opened, world.rto = handlers, opened, rto
    return world


def scripted_turn(dw, task, say_now="On it."):
    dw.script("turn", call("delegate", {"task": task, "say": say_now}))


# ============================================================ one source of truth
def test_the_catalogue_and_dispatch_are_derived_from_the_same_contracts():
    """For every name the planner may use: the catalogue shows the exact
    action and argument schema the agent declares, and the payload dispatch
    builds names that same action -- so the two cannot disagree."""
    allowed = ab.plannable_actions()
    catalogue = ab.planning_catalogue(allowed)
    rto = rto_mod.RuntimeTaskOrchestrator()
    assert allowed, "something must be plannable"
    checked_declared = 0
    for name, agent_id in allowed.items():
        resolved = ab.resolve_action(name)
        assert resolved.binding is not None and resolved.binding.agent_id == agent_id, name
        assert f"    {name}:" in catalogue, name
        if resolved.legacy:
            assert name in {c.lower() for c in resolved.binding.capabilities}
            continue
        contract = resolved.contract
        assert contract is not None, name
        if not contract.entry:
            checked_declared += 1
            assert json.dumps(contract.schema(), ensure_ascii=False, sort_keys=True) in catalogue
            assert contract.name == name   # a declared agent is planned by action, never by label
        if resolved.binding.route:
            executor = ab._route_executor()
            assert contract.name in acm.declared_actions(executor)
            continue
        payload, _ = rto._agent_payload(agent_id, "g", {"goal": "g", "capability": name})
        assert payload["action"] == contract.name
        binding = resolved.binding
        owner = binding.tools() if binding.is_tools else getattr(binding.tools(), binding.class_name)
        assert contract.name == binding.entry if contract.entry else acm.declared_actions(owner)[contract.name].handler
    assert checked_declared >= 10


def test_every_declared_action_routes_to_the_agent_that_declares_it():
    for agent_id, binding in ab.get_agent_bindings().items():
        for name in ab.binding_contracts(binding):
            assert name in {c.lower() for c in binding.capabilities}, (agent_id, name)
            assert ab.binding_for_capability(name).agent_id == agent_id


def test_labels_that_name_no_action_are_never_offered_to_the_planner():
    allowed = ab.plannable_actions()
    for label in LIVE_LABELS:
        assert label not in allowed, label
    for action in ("interact_with_app", "open_for_user", "check_app", "is_running",
                   "switch_to_app", "find_window", "get_spatial_context"):
        assert action in allowed, action


def test_a_label_of_a_one_action_agent_means_that_action_and_an_ambiguous_one_none():
    assert ab.resolve_action("open_app").contract.name == "interact_with_app"
    spatial = ab.resolve_action("get_active_app")
    assert spatial.contract is None and not spatial.legacy
    fix = spatial.correction("get_active_app")
    assert {a["action"] for a in fix["actions"]} >= {"get_spatial_context", "switch_to_app"}
    assert ab.resolve_action("no_such_thing").binding is None


def test_the_run_steps_tool_takes_args_and_retry_of():
    items = vdb.run_steps_tool(["x"])["function"]["parameters"]["properties"]["steps"]["items"]
    assert items["properties"]["args"]["type"] == "object"
    assert "retry_of" in items["properties"]


# ============================================================ the contract itself
def test_problems_name_what_is_wrong():
    c = acm.ActionContract("act", requires={"app_name": "x"}, optional={
        "n": {"type": "boolean", "description": ""}, "url": "u", "path": "p"},
        one_of=("url", "path"))
    assert c.problems({"app_name": "Safari", "url": "https://a"}) == []
    found = c.problems({"app_name": "", "n": "yes"}, supplied={"action": "open_app", "n": "yes"})
    assert "'action' is not an argument of act" in found
    assert "'app_name' is required and was not given" in found
    assert "'n' must be true or false" in found
    assert any("one of 'url', 'path'" in f for f in found)


def test_a_declaration_may_not_take_the_dispatchers_own_fields():
    with pytest.raises(ValueError):
        acm.agent_action("x", requires={"action": "no"})(lambda self, p: None)
    with pytest.raises(ValueError):
        acm.agent_action("x", one_of=("url",))(lambda self, p: None)


@pytest.mark.parametrize("asked,got,match", [
    ("Safari", "Safari", True),
    ("Chrome", "Google Chrome", True),
    ("Safari", "/Applications/Safari.app", True),
    ("Safari", "Google Chrome", False),
    ("Safari", ["Notes", "Safari"], True),
    ("Safari", "", False),
])
def test_names_match_compares_the_names_words(asked, got, match):
    assert acm.names_match(asked, got) is match


def test_unmet_reports_what_was_asked_and_what_came_back():
    c = acm.ActionContract("open", optional={"target_app": "a"}, confirms={"target_app": "opened_app"})
    assert c.unmet({"target_app": "Safari"}, {"opened_app": "Safari"}) == ""
    assert "Google Chrome" in c.unmet({"target_app": "Safari"}, {"opened_app": "Google Chrome"})
    assert "does not show it" in c.unmet({"target_app": "Safari"}, {"success": True})
    assert c.unmet({}, {"success": True}) == ""


# ============================================================ the agents run only what they declare
def test_an_agent_and_a_tool_module_run_only_what_they_declare(monkeypatch):
    from backend.neural_mesh.agents.app_inventory_service import AppInventoryService
    from backend.neural_mesh.agents.spatial_awareness_agent import SpatialAwarenessAgent

    handlers = Handlers()

    async def run(payload):
        return await acm.dispatch_action(look_and_act, payload)

    async def scenario():
        with pytest.raises(ValueError, match=r"Unknown action 'open_app'\. Supported: 'interact_with_app'"):
            await run({"action": "open_app"})
        with pytest.raises(ValueError, match="requires an 'action'"):
            await run({"goal": "open Safari"})
        misfit = await run({"action": "interact_with_app", "goal": "open Safari"})
        stand_in_for_sight(monkeypatch, handlers.interact)       # nothing below touches the screen
        ran = await run({"action": "interact_with_app", "goal": "open it",
                         "app_name": "Safari"})
        with pytest.raises(ValueError, match="Unknown action 'get_active_app'"):
            await SpatialAwarenessAgent().execute_task({"action": "get_active_app"})
        with pytest.raises(ValueError, match="requires 'app_name'"):
            await AppInventoryService().execute_task({"action": "check_app"})
        return misfit, ran, None
    misfit, ran, inventory = asyncio.run(scenario())
    # the misfit reached the handler, whose own check refused it (the
    # orchestrator refuses it earlier, against the same contract: below)
    assert misfit["success"] is False and "app_name" in misfit["error"]
    assert misfit["steps_taken"] == 0 and handlers.calls[0]["app_name"] == "Safari"
    assert ran["success"] is True and len(handlers.calls) == 1
    assert inventory is None


def test_the_fast_path_label_is_dispatched_as_the_declared_action_with_its_fields(monkeypatch):
    """The Mind's "open_app" with the classifier's target_app reaches
    interact_with_app with app_name; without it nothing runs."""
    rto = rto_mod.RuntimeTaskOrchestrator()
    payload, problems = rto._agent_payload(
        "native_app_control_agent", "open Safari",
        {"goal": "open Safari", "capability": "open_app", "target_app": "Safari"})
    assert payload["action"] == "interact_with_app" and payload["app_name"] == "Safari"
    assert problems == []
    _, problems = rto._agent_payload("native_app_control_agent", "open Safari",
                                     {"goal": "open Safari", "capability": "open_app"})
    assert any("app_name" in p for p in problems)

    calls = []

    async def ran(payload):
        calls.append(payload)
        return {"success": True}
    stand_in_for_sight(monkeypatch, ran)
    result = asyncio.run(rto._dispatch_to_agent(
        "native_app_control_agent", "open Safari", {"goal": "open Safari", "capability": "open_app"}))
    assert result["success"] is False and "app_name" in result["error"] and calls == []


def test_a_planned_step_runs_on_its_planned_agent_or_not_at_all():
    rto = rto_mod.RuntimeTaskOrchestrator()
    good = asyncio.run(rto._resolve_step({"goal": "check", "capability": "check_app",
                                          "agent": "app_inventory_service"}, {}))
    assert good.agent_name == "app_inventory_service" and good.error is None
    wrong = asyncio.run(rto._resolve_step({"goal": "check", "capability": "check_app",
                                           "agent": "native_app_control_agent"}, {}))
    assert wrong.resolution == rto_mod.TaskResolution.UNRESOLVABLE
    assert "would run on app_inventory_service" in wrong.error
    gone = asyncio.run(rto._resolve_step({"goal": "x", "capability": "no_such_thing",
                                          "agent": "native_app_control_agent"}, {}))
    assert gone.resolution == rto_mod.TaskResolution.UNRESOLVABLE and "nothing here runs" in gone.error


# ============================================================ success means the goal was met
def test_the_live_safari_page_in_chrome_is_a_failure_by_the_open_postcondition():
    """The exact result the live session accepted as Done."""
    log_result = {"success": True, "result": "Opened https://www.apple.com/safari/ in Google Chrome",
                  "stop_reason": "goal_satisfied", "opened": "https://www.apple.com/safari/ in Google Chrome"}
    outcome = desktop_open.OpenOutcome(True, "url", "https://www.apple.com/safari/",
                                       "https://www.apple.com/safari/ in Google Chrome", "open -a",
                                       app="Google Chrome")
    result = rto_mod.RuntimeTaskOrchestrator._with_open_evidence(log_result, outcome)
    assert result["opened_kind"] == "url" and result["opened_app"] == "Google Chrome"
    step_ = {"goal": "Open the Safari app", "capability": "open_for_user",
             "args": {"target_app": "Safari"}}
    why = rto_mod.RuntimeTaskOrchestrator._postcondition_failure(step_, result)
    assert "Safari" in why and "Google Chrome" in why


def test_a_page_opened_in_the_default_browser_instead_of_safari_is_reported_failed(live, monkeypatch):
    """Planned: open the Safari app's page in Safari. `open -a Safari` fails,
    the default browser shows it: success:true from the route, and still not
    what was asked -- reported failed with the reason, never Done."""
    async def run(argv, timeout):
        return (1, "Unable to find application named 'Safari'") if argv[:2] == ["open", "-a"] else (0, "")
    monkeypatch.setattr(desktop_open, "_run", run)
    monkeypatch.setattr(desktop_open, "_IS_MACOS", True)
    monkeypatch.setattr(desktop_open, "_IS_WINDOWS", False)
    target = {"target_app": "Safari", "url": "https://www.apple.com/safari/"}

    async def scenario():
        async with StubDW() as dw:
            scripted_turn(dw, "open Safari", "Opening Safari.")
            dw.script("plan", call("run_steps", plan(step("s1", "Open Safari", "open_for_user", target))),
                      say("Safari could not be confirmed."))
            dw.script("summary", say("I opened the page, but not in Safari."))
            result, _ = await turn(live, dw, "open safari")
            return result, dw
    result, dw = go(scenario)
    facts = result["facts"]
    assert facts[0].startswith("Did not work: Open Safari")
    assert "asked for target_app 'Safari'" in facts[0]
    assert not any(f.startswith("Done:") for f in facts) and result["success"] is False
    seen = tool_replies(dw.of("plan")[1])[0]
    assert '"status": "failed"' in seen and "target_app" in seen


def test_an_app_opened_as_asked_is_done_with_its_evidence(live):
    async def scenario():
        async with StubDW() as dw:
            scripted_turn(dw, "open Safari", "Opening Safari.")
            dw.script("plan", call("run_steps", plan(step("s1", "Open Safari", "open_for_user",
                                                          {"target_app": "Safari"}))),
                      say("Safari is open."))
            dw.script("summary", say("Safari is open."))
            result, _ = await turn(live, dw, "open safari")
            return result
    result = go(scenario)
    assert live.opened == [("app", "Safari")]          # the app itself, no resolver, no page
    assert result["facts"][0].startswith("Done: Open Safari") and '"opened_app": "Safari"' in result["facts"][0]
    assert result["success"] is True


# ============================================================ corrected before dispatch
def test_a_wrong_action_is_corrected_before_dispatch_and_then_runs_with_its_fields(live):
    """GLM plans the live session's labels and a missing app_name: each comes
    back unrun with what the action takes; the corrected step runs once,
    with app_name; nothing invalid reached an agent or the narrator."""
    events = []
    real_emit = vdb.DeepTask.emit

    def emit(self, kind, text, *, key=""):
        events.append((kind, text))
        return real_emit(self, kind, text, key=key)

    import unittest.mock as um
    with um.patch.object(vdb.DeepTask, "emit", emit):
        async def scenario():
            async with StubDW() as dw:
                scripted_turn(dw, "open Safari", "Opening Safari.")
                dw.script("plan",
                          call("run_steps", plan(step("s1", "Open the Safari app", "open_app"))),
                          call("run_steps", plan(step("s1", "Open the Safari app", "interact_with_app", {}))),
                          call("run_steps", plan(step("s1", "Open the Safari app", "interact_with_app",
                                                      {"app_name": "Safari", "action": "open_app"}))),
                          call("run_steps", plan(step("s1", "Open the Safari app", "interact_with_app",
                                                      {"app_name": "Safari"}))),
                          say("Safari is open."))
                dw.script("summary", say("Safari is open."))
                result, _ = await turn(live, dw, "open safari")
                return result, dw
        result, dw = go(scenario)
    plans = dw.of("plan")
    first, second, third = (json.loads(tool_replies(plans[i])[-1].split("NOT RUN: ", 1)[1])
                            for i in (1, 2, 3))
    assert "not one of its actions" in first["steps"][0]["problems"][0]
    assert first["steps"][0]["actions"][0]["action"] == "interact_with_app"
    assert "'app_name' is required and was not given" in second["steps"][0]["problems"]
    assert second["steps"][0]["takes"]["required"] == ["app_name"]
    assert "'action' is not an argument of interact_with_app" in third["steps"][0]["problems"]
    # the planner saw the action in its catalogue and its exact contract in
    # the typed tool -- once, not again in the system prompt
    system = plans[0].system
    assert "interact_with_app:" in system and "args:" not in system
    steps = plans[0].body["tools"][0]["function"]["parameters"]["properties"]["steps"]["items"]["anyOf"]
    [typed] = [s for s in steps if s["properties"]["capability"]["enum"] == ["interact_with_app"]]
    assert typed["properties"]["args"]["required"] == ["app_name"]
    assert "open_app" not in json.dumps(plans[0].body["tools"])
    # exactly one dispatch, with the declared action and field
    assert len(live.handlers.calls) == 1
    sent = live.handlers.calls[0]
    assert sent["action"] == "interact_with_app" and sent["app_name"] == "Safari"
    assert sent["goal"] == "Open the Safari app"
    assert [k for k, _ in events if k.startswith("step_")] == ["step_started", "step_done"]
    assert result["facts"] == [result["facts"][0]] and result["facts"][0].startswith("Done:")


# ============================================================ narration and summary, once
def test_a_retried_failure_is_not_narrated_and_the_outcome_is_said_once(live, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_INTERVAL_S", "0.1")
    live.handlers.results = [{"success": False, "error": "All vision paths exhausted",
                              "app": "Google Chrome"}]
    slow = live.handlers.interact

    async def interact(payload):
        await asyncio.sleep(0.6)
        return await slow(payload)
    stand_in_for_sight(monkeypatch, interact)
    real_open = desktop_open.open_app

    async def open_app(name):
        await asyncio.sleep(0.6)
        return await real_open(name)
    monkeypatch.setattr(desktop_open, "open_app", open_app)

    async def scenario():
        async with StubDW() as dw:
            scripted_turn(dw, "open Chrome", "Opening Chrome.")
            dw.script("plan",
                      call("run_steps", plan(step("s1", "Open Chrome", "interact_with_app",
                                                  {"app_name": "Google Chrome"}))),
                      call("run_steps", plan(step("s2", "Open Chrome", "open_for_user",
                                                  {"target_app": "Google Chrome"}, retry_of="s1"))),
                      say("Chrome is open."))
            for _ in range(10):
                dw.script("progress", say("Opening Chrome now."))
            dw.script("summary", say("Chrome is open."))
            result, voiced = await turn(live, dw, "open chrome")
            return result, voiced, dw
    result, voiced, dw = go(scenario)
    digests = [e.body["messages"][1]["content"] for e in dw.of("progress")]
    joined = "\n".join(digests)
    assert "[step_failed]" not in joined and "[plan]" not in joined
    # A step that acts is never narrated as starting -- its gates decide it
    # first (Part 5 PR 4, backend.core.action_speech); what it did is.
    assert "[step_started]" not in joined and joined.count("[step_done]") == 1
    for later in digests[1:]:
        assert "Already told the user:" in later
    # The planner saw the retry succeed: its own reply is said, once, and no
    # summary rewrites it (2026-11-13).
    assert not dw.of("summary")
    assert live.said.count("Chrome is open.") == 1 and voiced.count("Chrome is open.") == 1
    # the transcript keeps every attempt; only speech is deduplicated
    assert [f.split(":")[0] for f in result["facts"]] == ["Did not work", "Done"]


def test_the_summary_fallback_speaks_each_outcome_once_in_its_own_words(live):
    live.handlers.results = [{"success": False, "error": "it would not activate"},
                             {"success": False, "error": "it would not activate"}]

    async def scenario():
        async with StubDW() as dw:
            scripted_turn(dw, "open Notes", "Opening Notes.")
            dw.script("plan",
                      call("run_steps", plan(step("s1", "Open Notes", "interact_with_app",
                                                  {"app_name": "Notes"}))),
                      call("run_steps", plan(step("s2", "Open Notes", "interact_with_app",
                                                  {"app_name": "Notes", "goal": "open it"},
                                                  retry_of="s1"))),
                      say(""))                    # no reply of its own: the summary path
            dw.script("summary", refuse(500))
            result, _ = await turn(live, dw, "open notes")
            return result
    result = go(scenario)
    spoken = live.said[-1]
    assert spoken.count("Did not work") == 1 and spoken.count("it would not activate") == 1
    assert "tried 2 times" in spoken and "{" not in spoken
    assert len([f for f in result["facts"] if f.startswith("Did not work")]) == 2


def test_narrator_takes_only_what_is_new():
    class Voice:
        client = False
        reply = ""

    class Turn:
        voice = Voice()
        # Cleared by its gates (backend.core.action_speech): what is new is
        # what this test is about; held speech is test_part5_pr4's.
        speech = types.SimpleNamespace(state=tb.CLEARED)
        # What the task is doing now, as the real turn keeps it.
        phase = ""
        note_phase = tb.VoiceTurn.note_phase
    n = tb._Narrator(Turn(), "t")
    n.observe("thinking", "planning")
    n.observe("plan", "s1: open")
    n.observe("step_started", "open Chrome", key="s1")
    n.observe("thinking", "the first attempt failed, retrying")
    n.observe("step_failed", "open Chrome: no", key="s1")
    n.observe("step_started", "open Chrome another way", key="s1")
    n.observe("step_done", "open Chrome another way: ok", key="s1")
    n.observe("step_done", "open Chrome another way: ok", key="s1")
    assert list(n._events) == ["[thinking] planning", "[step_started] open Chrome",
                               "[step_done] open Chrome another way: ok"]


# ============================================================ bounded re-planning
@pytest.mark.parametrize("limit", ["2", "3"])
def test_the_same_failure_is_not_planned_again_the_same_way(live, monkeypatch, limit):
    monkeypatch.setenv("JARVIS_VOICE_DEEP_REPEAT_LIMIT", limit)
    n = int(limit)
    live.handlers.results = [{"success": False, "error": "All vision paths exhausted"}] * 10
    same = {"app_name": "Google Chrome"}

    async def scenario():
        async with StubDW() as dw:
            scripted_turn(dw, "open Gmail in Chrome", "Opening Gmail.")
            # (Each plan's instruction in words the user said: a number in an
            # instruction is the user's or asked about -- backend.core.spoken_numbers.)
            dw.script("plan", *[call("run_steps", plan(step(f"s{i}", "Open Gmail in Chrome",
                                                            "interact_with_app", same)))
                                for i in range(n + 3)])
            dw.script("summary", say("I couldn't open Gmail in Chrome."))
            result, _ = await turn(live, dw, "open gmail in chrome")
            return result, dw
    result, dw = go(scenario)
    assert len(live.handlers.calls) == n                   # never a third (n+1th) identical run
    refused = tool_replies(dw.of("plan")[n + 1])[-1]
    assert "will not be run that way again" in refused and "all vision paths exhausted" in refused
    # the history the planner got after each failure is structured
    first = json.loads(tool_replies(dw.of("plan")[1])[-1])["steps"][0]
    assert first["failed_this_way"] == {"capability": "interact_with_app", "args": same, "times": 1,
                                        "errors": ["All vision paths exhausted"]}
    # plans that only repeat what failed end the task: an adaptive bound, said once
    assert result["facts"][-1].startswith("Stopped early: the same steps kept failing the same way")
    assert len(dw.of("plan")) == 2 * n        # n runs, then n refused repeats in a row
    assert len(dw.of("summary")) == 1


def test_another_way_after_two_failures_is_still_allowed(live):
    live.handlers.results = [{"success": False, "error": "nope"}] * 2

    async def scenario():
        async with StubDW() as dw:
            scripted_turn(dw, "open Chrome")
            dw.script("plan",
                      call("run_steps", plan(step("s1", "a", "interact_with_app", {"app_name": "Chrome"}))),
                      call("run_steps", plan(step("s2", "b", "interact_with_app", {"app_name": "Chrome"}))),
                      call("run_steps", plan(step("s3", "c", "open_for_user", {"target_app": "Chrome"}))),
                      say("Chrome is open."))
            dw.script("summary", say("Chrome is open."))
            result, _ = await turn(live, dw, "open chrome")
            return result
    result = go(scenario)
    assert len(live.handlers.calls) == 2 and live.opened == [("app", "Chrome")]
    assert result["facts"][-1].startswith("Done: c")


def test_outcome_groups_retries_and_states_each_reason_once():
    report = vdb.ChainReport()
    for i, why in enumerate(["no app_name", "no app_name", "vision failed"]):
        rec = vdb.StepRecord(sid=f"s{i}", goal="open Gmail", capability="interact_with_app",
                             retry_of=f"s{i - 1}" if i else "", status=vdb.FAILED, detail=why,
                             ran_goal="open Gmail")
        report.add(rec)
    report.add(vdb.StepRecord(sid="t", goal="say hi", capability="x", status=vdb.DONE,
                              ran_goal="say hi", result_message="hi"))
    assert report.outcome(spoken=True) == [
        "Did not work: open Gmail (no app_name; vision failed) -- tried 3 times.",
        "Done: say hi. hi"]
    assert len(report.facts()) == 4                     # the record keeps every attempt
