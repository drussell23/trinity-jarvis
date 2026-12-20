"""A Gmail question reaches Gmail, and JARVIS says what is true about it.

2026-10-14 21:02: "what is on my gmail? anything important?" got
"I don't have access to your Gmail account ... log into Gmail manually".
Traced:

* the workspace agent was not in the Mind's catalogue while its packages
  were missing, so email questions went to the screen and to plain chat;
* a step's action never reached its agent ("Unknown context action: ");
* a live agent was dispatched to uninitialised (no Google client);
* an error result read as success, a partial answer was thrown away, and a
  task whose handler had answered fell through to a model that guessed.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.core import agent_bindings as ab
from backend.core import runtime_task_orchestrator as rto_mod
from backend.core.runtime_task_orchestrator import (
    RuntimeTaskOrchestrator, StepResolution, TaskResolution, TaskResult,
)


def _binding(**kw):
    base = dict(agent_id="mail_agent", module="json", class_name="Agent", agent_type="workspace",
                capabilities={"read_email", "handle_workspace_query"})
    base.update(kw)
    return ab.AgentBinding(**base)


@pytest.fixture
def bindings(monkeypatch):
    table = {}
    monkeypatch.setattr(ab, "get_agent_bindings", lambda: table)
    monkeypatch.setattr(ab, "_catalogue", None)
    return table


# ------------------------------------------------------ the Mind's catalogue
def test_an_agent_only_not_set_up_is_offered_and_says_so(bindings):
    bindings["mail_agent"] = _binding(requires=["a_package_that_is_not_installed"])
    bindings["mac_agent"] = _binding(agent_id="mac_agent", platforms=["no_such_os"])
    catalogue = ab.capability_catalogue()
    assert "mail_agent" in catalogue and "not set up on this host" in catalogue
    assert "mac_agent" not in catalogue                    # can never run here
    assert ab.binding_for_capability("read_email").agent_id == "mail_agent"


# ----------------------------------------------------------- the dispatch
def test_dispatch_to_an_agent_not_set_up_says_what_it_needs(bindings, monkeypatch):
    from backend.core import optional_dependencies as od
    noted = []
    monkeypatch.setattr(od, "note_missing", lambda pkg, feature, **kw: noted.append(pkg))
    bindings["mail_agent"] = _binding(requires=["a_package_that_is_not_installed"])
    result = asyncio.run(RuntimeTaskOrchestrator()._dispatch_to_agent("mail_agent", "what is new", {}))
    assert result["success"] is False and "not set up" in result["result"]
    assert noted == ["a_package_that_is_not_installed"]


def _capture_agent(orch, monkeypatch):
    seen = {}

    class _Agent:
        async def execute_task(self, payload):
            seen.update(payload)
            return {"success": True}

    async def live(name):
        return _Agent()
    monkeypatch.setattr(orch, "_get_live_agent", live)
    return seen


def test_an_agent_with_an_entry_gets_the_request_in_the_users_words(bindings, monkeypatch):
    bindings["mail_agent"] = _binding(entry="handle_workspace_query")
    orch = RuntimeTaskOrchestrator()
    seen = _capture_agent(orch, monkeypatch)
    asyncio.run(orch._dispatch_to_agent("mail_agent", "what is on my gmail?",
                                        {"goal": "what is on my gmail?", "capability": "read_email"}))
    assert seen["action"] == "handle_workspace_query" and seen["query"] == "what is on my gmail?"


def test_otherwise_the_chosen_capability_is_the_action(bindings, monkeypatch):
    bindings["ctx"] = _binding(agent_id="ctx", capabilities={"get_context", "get_history"})
    orch = RuntimeTaskOrchestrator()
    seen = _capture_agent(orch, monkeypatch)
    asyncio.run(orch._dispatch_to_agent("ctx", "what was I doing", {"goal": "x", "capability": "get_history"}))
    assert seen["action"] == "get_history"


def test_a_created_agent_is_initialised_before_use(bindings, monkeypatch):
    calls = []

    class _Agent:
        _initialized = False

        async def initialize(self):
            calls.append("init")
            self._initialized = True

    binding = _binding(entry="handle_workspace_query")
    monkeypatch.setattr(ab.AgentBinding, "instantiate", lambda self: _Agent())
    bindings["mail_agent"] = binding
    agent = asyncio.run(RuntimeTaskOrchestrator()._get_live_agent("mail_agent"))
    assert calls == ["init"] and agent._initialized


# --------------------------------------------------------- reading results
def test_an_error_result_is_a_failure_with_what_to_do():
    failure = RuntimeTaskOrchestrator._result_failure({
        "error": "Google Workspace email is not connected: no Google sign-in yet",
        "action_required": "Run: setup"})
    assert failure == "Google Workspace email is not connected: no Google sign-in yet (Run: setup)"
    assert RuntimeTaskOrchestrator._result_failure({"success": True, "error": ""}) is None
    assert RuntimeTaskOrchestrator._result_failure({"emails": []}) is None


def _step(result=None, error=None):
    return StepResolution(step_goal="g", resolution=TaskResolution.EXISTING_AGENT, agent_name="a",
                          capability_used="c", synthesized=False, result=result, error=error)


def test_a_partial_task_keeps_what_the_working_steps_found():
    summary = RuntimeTaskOrchestrator._build_summary("q", [
        _step(result={"success": True, "result": "Your inbox is open: 3 unread from Alex"}),
        _step(error="Unknown context action: "),
    ])
    assert "3 unread from Alex" in summary and "couldn't do all of it" in summary


def test_a_handled_task_answers_instead_of_falling_through():
    from backend.api.unified_command_processor import UnifiedCommandProcessor
    task = TaskResult(task_id="t", original_query="q", success=False, total_elapsed_s=0,
                      plan_reasoning="", summary="Gmail is not connected (Run: setup)",
                      steps=[_step(result={"error": "not connected"}, error="not connected")])
    reply = UnifiedCommandProcessor._runtime_task_response(task)
    assert reply is not None and reply["response"].startswith("Gmail is not connected")
    nothing_ran = TaskResult(task_id="t", original_query="q", success=False, total_elapsed_s=0,
                             plan_reasoning="", summary="x", steps=[_step(error="no handler")])
    assert UnifiedCommandProcessor._runtime_task_response(nothing_ran) is None


# --------------------------------------------------------------- the calendar
def test_the_day_asked_about_is_the_day_fetched():
    """'tomorrow' failed fromisoformat and silently became today."""
    from datetime import date
    from backend.system.google_workspace import resolve_day
    wednesday = date(2026, 10, 14)
    assert resolve_day("tomorrow", wednesday) == date(2026, 10, 15)
    assert resolve_day("2026-10-20", wednesday) == date(2026, 10, 20)
    assert resolve_day("Friday", wednesday) == date(2026, 10, 16)
    assert resolve_day("wednesday", wednesday) == wednesday           # today included
    assert resolve_day(None, wednesday) == wednesday


def test_a_day_runs_local_midnight_to_local_midnight():
    """Local midnight was sent stamped Z (UTC): in Pacific time 'today' ran
    5 PM yesterday to 5 PM today."""
    from datetime import date, datetime
    from backend.system.google_workspace import local_day_window
    start, end = local_day_window(date(2026, 10, 14))
    assert start.tzinfo is not None and start.hour == 0 and end.date() == date(2026, 10, 15)
    assert start.isoformat().endswith(datetime(2026, 10, 14).astimezone().strftime("%z")[:3] + ":"
                                      + datetime(2026, 10, 14).astimezone().strftime("%z")[3:])
