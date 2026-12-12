"""The vision agent stops when its user says so: within 150 ms, and no action starts after the stop.

Live session 2026-11-27 (reports/2026-11-27-live-session-problems.md, L6):
"never mind, cancel that" at 23:02:16 stopped the command
(``[CommandCancel] ... -> stopping``), yet interact_with_app kept planning,
activating and clicking in Notes until 23:03:02 -- its loop never asked the
command's stop signal (``backend.core.command_cancel``). Now every wait with
no effect on the world (the plan, the picture, the vision model, the pause
after an action, activating the app) is raced -- cut off where it waits --
and every action is preceded by a safe point.

No screen, app or model is touched: the screen and the model are stand-ins.
"""
from __future__ import annotations

import ast
import asyncio
import time
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import command_cancel as cc
from backend.neural_mesh.agents import native_app_control_agent as nac

REPO = Path(__file__).resolve().parents[2]
BOUND_S = 0.150


class Screen:
    """A screen whose waits take as long as the test says."""

    def __init__(self, *, look_s=0.0, settle_s=0.0, prepare_s=0.0) -> None:
        self.look_s, self.settle_s, self.prepare_s = look_s, settle_s, prepare_s
        self.done: List[str] = []

    async def prepare(self, step_delay):
        self.done.append("prepare")
        await asyncio.sleep(self.prepare_s)

    async def look(self, budget_s):
        self.done.append("look")
        await asyncio.sleep(self.look_s)
        return "picture"

    def to_point(self, detail, grid):
        return detail

    async def click(self, detail):
        self.done.append("click")
        return nac.Acted(True)

    async def type(self, text):
        self.done.append("type")
        return nac.Acted(True)

    async def key(self, combo):
        self.done.append("key")
        return nac.Acted(True)

    async def scroll(self, direction, amount):
        self.done.append("scroll")
        return nac.Acted(True)

    async def settle(self, budget_s):
        self.done.append("settle")
        await asyncio.sleep(self.settle_s)


def agent(*, plan_s=0.0, model_s=0.0, decision=None, on_decide=None):
    made = nac.NativeAppControlAgent.__new__(nac.NativeAppControlAgent)

    async def decompose(goal, app):
        await asyncio.sleep(plan_s)
        return ["click the body", "type the text"], False

    async def ask(*a, **k):
        await asyncio.sleep(model_s)
        if on_decide:
            on_decide()
        return dict(decision or {"action_type": "click", "detail": {"x": 1, "y": 2}, "message": "click"})

    async def remember(*a, **k):
        return None
    made._decompose_goal = decompose
    made._ask_jprime_for_action = ask
    made._remember_plan = remember
    made._note_last_action = lambda actions, worked: None
    return made


@pytest.fixture(autouse=True)
def registry():
    cc.reset_cancellation_registry()
    yield
    cc.reset_cancellation_registry()


async def run_and_cancel(made, screen, *, cancel_after_s, steps=5):
    """Run the agent's steps as the command 'cmd-1'; cancel it after
    *cancel_after_s*; return (outcome, seconds from the cancel to the stop)."""
    with cc.cancel_scope("cmd-1"):
        task = asyncio.ensure_future(made._run_steps(screen, "Notes", "edit the note", steps, 0.0))
        await asyncio.sleep(cancel_after_s)
        cancelled_at = time.monotonic()
        assert cc.cancel_command("cmd-1", "cancelled_by_the_user") == cc.CancelOutcome.STOPPING
        try:
            outcome: Any = await task
        except cc.CommandInterrupted as stop:
            outcome = stop
        return outcome, time.monotonic() - cancelled_at


def test_a_stop_during_the_vision_models_answer_ends_it_at_once_and_nothing_is_clicked():
    screen = Screen()
    outcome, took = asyncio.run(run_and_cancel(agent(model_s=10.0), screen, cancel_after_s=0.05))
    assert isinstance(outcome, cc.CommandInterrupted) and outcome.reason == "cancelled_by_the_user"
    assert took < BOUND_S and "click" not in screen.done


@pytest.mark.parametrize("waits", [dict(look_s=10.0), dict(settle_s=10.0)])
def test_a_stop_during_a_picture_or_the_pause_after_an_action_ends_it_at_once(waits):
    screen = Screen(**waits)
    outcome, took = asyncio.run(run_and_cancel(agent(), screen, cancel_after_s=0.05))
    assert isinstance(outcome, cc.CommandInterrupted) and took < BOUND_S
    clicks = screen.done.count("click")
    assert clicks <= 1 and screen.done[-1] in ("look", "settle")                   # nothing after the wait it was in


def test_a_stop_during_planning_ends_it_before_anything_is_looked_at():
    screen = Screen()
    outcome, took = asyncio.run(run_and_cancel(agent(plan_s=10.0), screen, cancel_after_s=0.05))
    assert isinstance(outcome, cc.CommandInterrupted) and took < BOUND_S and screen.done == []


def test_a_stop_between_the_decision_and_the_action_starts_no_action():
    """The stop lands as the model answers: the safe point before the action holds."""
    screen = Screen()
    made = agent(on_decide=lambda: cc.cancel_command("cmd-1", "cancelled_by_the_user"))

    async def go():
        with cc.cancel_scope("cmd-1"):
            return await made._run_steps(screen, "Notes", "edit", 5, 0.0)
    with pytest.raises(cc.CommandInterrupted):
        asyncio.run(go())
    assert screen.done == ["look"]                                                   # looked, never clicked


def test_a_task_cancelled_from_outside_ends_as_cancelled_not_as_a_stop():
    screen = Screen()

    async def go():
        task = asyncio.ensure_future(agent(model_s=10.0)._run_steps(screen, "Notes", "edit", 5, 0.0))
        await asyncio.sleep(0.05)
        began = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return time.monotonic() - began
    assert asyncio.run(go()) < BOUND_S and "click" not in screen.done


def test_without_a_stop_the_steps_run_as_before():
    screen = Screen()
    calls = {"n": 0}

    def decide():
        calls["n"] += 1
    made = agent(on_decide=decide, decision={"action_type": "click", "detail": {"x": 1}, "message": "m", "done": False})
    done = {"action_type": "", "detail": {}, "message": "done", "done": True}
    answers = iter([None, done, None, done])

    async def ask(*a, **k):
        nxt = next(answers)
        return dict(nxt) if nxt else {"action_type": "click", "detail": {"x": 1, "y": 2}, "message": "click"}
    made._ask_jprime_for_action = ask

    async def go():
        with cc.cancel_scope("cmd-2"):
            return await made._run_steps(screen, "Notes", "edit", 5, 0.0)
    result = asyncio.run(go())
    assert result["success"] is True and screen.done.count("click") == 2


# ------------------------------------------------------------------ the whole entry: lease, activation, the ledger
def test_a_stop_while_the_app_is_activated_ends_it_and_is_not_noted_as_a_failure(monkeypatch):
    from contextlib import asynccontextmanager

    from backend.core import app_hands, screen_lease
    noted = []
    released = []

    async def state(app):
        return None
    monkeypatch.setattr(app_hands, "app_state", state)
    monkeypatch.setattr(app_hands, "run_refusal", lambda *a, **k: "")
    monkeypatch.setattr(app_hands, "note_run", lambda *a, **k: noted.append(k))

    @asynccontextmanager
    async def acting(who):
        try:
            yield
        finally:
            released.append(who)
    monkeypatch.setattr(screen_lease, "acting", acting)
    screen = Screen(prepare_s=10.0)
    made = agent()
    made._app_inventory_service = None

    @asynccontextmanager
    async def screen_for(app):
        yield screen
    made._screen_for = screen_for

    async def go():
        with cc.cancel_scope("cmd-3"):
            task = asyncio.ensure_future(made._interact_with_app({"app_name": "Notes", "goal": "edit"}))
            await asyncio.sleep(0.05)
            began = time.monotonic()
            cc.cancel_command("cmd-3", "cancelled_by_the_user")
            with pytest.raises(cc.CommandInterrupted):
                await task
            return time.monotonic() - began
    assert asyncio.run(go()) < BOUND_S
    assert screen.done == ["prepare"] and noted == [] and released          # a stop is not a failed run


# ------------------------------------------------------------------ every wait raced, every action guarded
def _function(name: str) -> ast.AST:
    tree = ast.parse((REPO / "backend/neural_mesh/agents/native_app_control_agent.py").read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == name)


def test_every_wait_in_the_loop_is_raced_and_every_action_follows_a_safe_point():
    steps = _function("_steps")
    awaited = [ast.unparse(n.value) for n in ast.walk(steps) if isinstance(n, ast.Await)]
    for wait in ("self._decompose_goal", "screen.look", "self._ask_jprime_for_action", "screen.settle"):
        found = [a for a in awaited if wait in a]
        assert found and all(a.startswith("race(") for a in found), (wait, found)
    for action in ("screen.click", "screen.type", "screen.key", "screen.scroll"):
        assert any(a.startswith(action) for a in awaited), action                  # actions are never raced
    source = ast.unparse(steps)
    assert source.index("checkpoint()") < source.index("await screen.click")
    entry = ast.unparse(_function("_interact_unleased"))
    assert "await race(screen.prepare(step_delay))" in entry and entry.index("checkpoint()") < entry.index(
        "await race(screen.prepare")
