"""A web page asked for in a named browser opens in that browser.

2026-11-13 08:30, "open Safari and search for dogs": the planner asked the
open route for https://www.google.com/search?q=dogs with target_app
"Safari"; the route read the url from the step's arguments but looked for
the browser at the step's top level, found none, and opened Google Chrome
(the preferred browser) -- twice, as the planner retried. Before that, the
planner spent 75 s driving Safari by sight, because that capability never
said it was sight-driven and slow, and used Safari as its example.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from backend.core import desktop_open
from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator

URL = "https://www.google.com/search?q=dogs"


@pytest.fixture
def opened(monkeypatch):
    calls: List[Dict[str, Any]] = []

    async def open_url(url: str, *, browser: Optional[str] = None):
        calls.append({"url": url, "browser": browser})
        return desktop_open.OpenOutcome(True, "url", url, f"{url} in {browser}", "open -a", app=browser or "")

    monkeypatch.setattr(desktop_open, "open_url", open_url)
    monkeypatch.setattr(desktop_open, "preferred_browser", lambda: "Google Chrome")
    return calls


def run(step: Dict[str, Any]) -> Any:
    orchestrator = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)
    return asyncio.run(orchestrator._open_then_see("open safari and search for dogs", step, []))


def test_a_url_with_a_named_browser_opens_in_that_browser(opened):
    run({"args": {"url": URL, "target_app": "Safari"}})
    assert opened == [{"url": URL, "browser": "Safari"}]


def test_a_url_with_no_browser_named_opens_in_the_preferred_one(opened):
    run({"args": {"url": URL}})
    assert opened == [{"url": URL, "browser": "Google Chrome"}]


def test_the_planned_open_carries_the_browser_with_the_url():
    planned = RuntimeTaskOrchestrator._planned_open({"args": {"url": URL, "target_app": " Safari "}})
    assert planned == {"open": "url", "url": URL, "completes_goal": True, "browser": "Safari"}
    assert RuntimeTaskOrchestrator._planned_open({"args": {"target_app": "Safari"}})["open"] == "app"


def test_driving_an_app_by_sight_says_what_it_costs_and_where_opening_belongs():
    from backend.core.action_contract import declared_actions
    from backend.neural_mesh.agents.native_app_control_agent import NativeAppControlAgent

    contract = declared_actions(NativeAppControlAgent)["interact_with_app"]
    assert "BY SIGHT" in contract.summary and "tens of seconds" in contract.summary
    assert "open_for_user" in contract.summary
    assert "Safari" not in str(contract.requires)            # no longer the example app


# ---------------------------------------------------------------- a failed open ends there (2026-11-13 10:27)
@pytest.mark.parametrize("step", [
    {"args": {"target_app": "WhatsApp"}},                 # the planner's open
    {"target_app": "WhatsApp"},                           # a route's own extraction
])
def test_a_failed_launch_is_the_outcome_at_once_and_nothing_is_done_on_screen(monkeypatch, step):
    async def open_app(name):
        return desktop_open.OpenOutcome(False, "app", name, error="Unable to find application named 'WhatsApp'")

    def no_screen_work(*_a, **_k):
        raise AssertionError("screen work after a failed launch")

    monkeypatch.setattr(desktop_open, "open_app", open_app)
    from backend.vision import vision_activator
    monkeypatch.setattr(vision_activator.VisionActivator, "get_instance", no_screen_work)
    orchestrator = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)
    if "args" not in step:
        async def resolve(goal, s):
            return {}
        orchestrator._resolve_open_target = resolve
    result = asyncio.run(orchestrator._open_then_see("open WhatsApp", step, []))
    assert result["success"] is False and result["stop_reason"] == "open_failed"
    assert result["error"] == "Unable to find application named 'WhatsApp'"
    assert result["result"] == "Could not open WhatsApp: Unable to find application named 'WhatsApp'"
