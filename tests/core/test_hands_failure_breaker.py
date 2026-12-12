"""A broken way is said back, never retried blind (live-session problem 3).

The 2026-11-24 live session: in ONE command the planner started the hands
twice on the same goal, each run doing the same operations on the same
TextEdit window and failing the same way ("did not change after my last 3
operations"), then the agent by sight. Each hands run had a ledger of its
own, so nothing carried from one to the next.

Now the command (``task_budget.task_scope``) keeps one causal ledger per app
for every run of the hands and the agent by sight; a step that failed, or a
run that failed, is refused -- with its reason -- while the window is as it
was then, and at most ``max_failed_attempts`` times however it changes;
nothing more is tried once the task has failed ``max_failures`` steps.

Nothing here drives an app: the worker is a stand-in.
"""
from __future__ import annotations

import asyncio
import time
import types
from typing import Any, Dict

import pytest

from backend.core import app_hands as h
from backend.core import desktop_open, direct_dispatch, task_budget
from backend.vision import causal_ledger as cl
from backend.vision.loop_state import Signature
from tests.core.test_app_hands import Actuator, Gate, brain_says

EFFECTS = {"read_only_actions": ["screenshot"], "side_effect_keys": ["return"], "side_effect_words": ["send"],
           "max_failed_attempts": 2, "max_failures": 4}
A, B = Signature(None, ax="window-a"), Signature(None, ax="window-b")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    async def open_app(name):                                    # the app is "open": no real launcher
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0")
    h.reset_for_tests()
    yield
    h.reset_for_tests()


def book():
    return cl.CausalLedger(0.0, EFFECTS)


def fail(ledger, action="press", target="New", *, pre=A, outcome="failed", said="the press did nothing",
         verified=None):
    step = ledger.begin(turn=1, action=action, params={}, target=target, modality="ax_press", pre=pre)
    ledger.end(step, outcome=outcome, post=pre, said=said, verified=verified)
    return step


# ---------------------------------------------------------------- the failed step
def test_a_step_that_failed_is_refused_on_the_same_window_with_its_reason():
    ledger = book()
    fail(ledger)
    refused = ledger.admit("press", {}, "New", modality="ax_press", now=A)
    assert refused and "s1 failed on this same window" in refused and "the press did nothing" in refused
    assert refused.startswith("not retried the same way")
    assert ledger.admit("press", {}, "Other", modality="ax_press", now=A) is None      # another step: free
    assert ledger.admit("press", {}, "New", modality="pointer", now=A) is None        # another way: free


def test_a_reversible_step_is_held_too_not_only_one_with_a_side_effect():
    ledger = book()
    assert ledger.classify("press", {}, "New") == cl.REVERSIBLE
    fail(ledger)
    assert ledger.admit("press", {}, "New", modality="ax_press", now=A)


def test_once_the_window_changed_it_may_be_tried_again_up_to_the_ceiling():
    ledger = book()
    fail(ledger, pre=A)
    assert ledger.admit("press", {}, "New", modality="ax_press", now=B) is None       # something changed
    fail(ledger, pre=B)
    refused = ledger.admit("press", {}, "New", modality="ax_press", now=Signature(None, ax="window-c"))
    assert refused and "failed 2 times by ax_press in this task" in refused             # oscillation is bounded


def test_with_the_window_unreadable_a_failure_is_held_by_the_ceiling_alone():
    ledger = book()
    fail(ledger, pre=None)
    assert ledger.admit("press", {}, "New", modality="ax_press", now=A) is None
    assert ledger.admit("press", {}, "New", modality="ax_press", now=None) is None


def test_once_the_task_failed_as_many_steps_as_allowed_nothing_more_is_tried():
    ledger = book()
    for n in range(4):
        fail(ledger, target=f"button {n}")
    refused = ledger.admit("type", {"text": "x"}, "Body", modality="keyboard", now=B)
    assert refused and "already failed 4 steps" in refused


def test_a_step_done_but_not_seen_is_a_failure_and_a_verified_one_is_not():
    ledger = book()
    fail(ledger, outcome="done", verified=False, said="not seen: the window changed")
    assert ledger.failed(ledger.steps[-1])
    assert ledger.admit("press", {}, "New", modality="ax_press", now=A)
    ok = book()
    fail(ok, outcome="done", verified=True, said="the control has the cursor")      # verified, the window unchanged
    assert not ok.failed(ok.steps[-1]) and ok.admit("press", {}, "New", modality="ax_press", now=A) is None
    unknown = book()
    fail(unknown, outcome="done", verified=None)                                      # by the screen: unchanged
    assert unknown.failed(unknown.steps[-1])
    assert not book().failed(cl.Step("s9", 1, "press", "x", cl.REVERSIBLE, "ax_press", "k", outcome="refused"))


def test_the_ceilings_come_from_the_policy_and_are_required(monkeypatch, tmp_path):
    found = cl.effects_policy()
    assert found["max_failed_attempts"] >= 1 and found["max_failures"] >= found["max_failed_attempts"]
    import yaml
    from backend.core import policy_file
    real = policy_file.location().read_text(encoding="utf-8")
    whole = yaml.safe_load(real)
    del whole["vision_loop"]["effects"]["max_failures"]
    # A policy file without it (read through backend.core.policy_file: a file).
    path = tmp_path / "brain_selection_policy.yaml"
    path.write_text(yaml.safe_dump(whole), encoding="utf-8")
    monkeypatch.setattr(policy_file, "location", lambda: path)
    with pytest.raises(ValueError, match="max_failures"):
        cl.effects_policy()


# ---------------------------------------------------------------- the failed run
def test_a_run_that_failed_is_refused_on_the_same_window_and_said_back():
    ledger = book()
    ledger.note_run("hands", "Write  Milk", A, failed=True, why="TextEdit did not change")
    refused = ledger.run_refusal("hands", "write milk", A)
    assert refused and "failed a moment ago on this same window" in refused and "did not change" in refused
    assert ledger.run_refusal("hands", "write milk", B) is None            # the window changed
    assert ledger.run_refusal("sight", "write milk", A) is None            # another way of working
    assert ledger.run_refusal("hands", "write eggs", A) is None            # another goal
    ledger.note_run("hands", "write milk", B, failed=True, why="again")
    assert "failed 2 times" in ledger.run_refusal("hands", "write milk", Signature(None, ax="c"))


def test_a_run_that_did_not_fail_is_never_a_reason_to_refuse():
    ledger = book()
    ledger.note_run("hands", "write milk", A, failed=False, why="done")
    assert ledger.run_refusal("hands", "write milk", A) is None


# ---------------------------------------------------------------- one ledger per command
def test_the_command_keeps_one_ledger_per_app_for_every_run():
    made = []

    def make():
        made.append(object())
        return made[-1]
    assert direct_dispatch.ledger_for("TextEdit", make) is not direct_dispatch.ledger_for("TextEdit", make)
    assert not direct_dispatch.keeps_ledgers()
    with task_budget.task_scope("command-1"):
        assert direct_dispatch.keeps_ledgers()
        first = direct_dispatch.ledger_for("TextEdit", make)
        assert direct_dispatch.ledger_for("textedit", make) is first        # however the app is named
        assert direct_dispatch.ledger_for("Notes", make) is not first
    with task_budget.task_scope("command-2"):
        assert direct_dispatch.ledger_for("TextEdit", make) is not first    # a new command: a new ledger


def test_a_task_started_inside_the_command_shares_its_ledgers():
    async def main():
        with task_budget.task_scope("command"):
            outer = direct_dispatch.ledger_for("TextEdit", object)
            inner = await asyncio.ensure_future(asyncio.sleep(0, direct_dispatch.ledger_for("TextEdit", object)))
            return outer, inner
    outer, inner = asyncio.run(main())
    assert outer is inner


def test_a_directly_dispatched_task_outside_a_command_keeps_its_own():
    with direct_dispatch.scope("local"):
        first = direct_dispatch.ledger_for("TextEdit", object)
        assert direct_dispatch.ledger_for("TextEdit", object) is first


# ---------------------------------------------------------------- the hands, end to end
DOC = {"elements": [{"id": "e1", "kind": "button", "label": "New", "can": ["press"]},
                    {"id": "e2", "kind": "text area", "label": "Body", "can": ["set"]}]}


class Breaking(Actuator):
    """A worker whose press fails."""

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_act" and cmd.get("op") == "press":
            self.sent.append(dict(cmd))
            return {"ok": False, "error": "AXPress failed (-25205)"}
        return await super().request(cmd, timeout=timeout)


def counted(*ops):
    brain = brain_says(*ops)
    return brain


def operate(act, brain, goal="write milk in a new document"):
    return h.operate("textedit", goal, actuator=act, gate=Gate(), brain=brain)


def test_the_planner_starting_the_hands_again_on_the_same_failure_is_refused_before_any_model_call():
    async def main():
        with task_budget.task_scope("command"):
            act = Breaking([DOC])
            first = await operate(act, counted({"op": "press", "id": "e1"}, {"op": "fail", "summary": "New did nothing"}))
            again_brain = counted({"op": "press", "id": "e1"})
            started = time.monotonic()
            second = await operate(act, again_brain)
            return first, second, again_brain, time.monotonic() - started
    first, second, again_brain, took = asyncio.run(main())
    assert first.ended == h.FAILED
    assert second.ended == h.FAILED and "failed a moment ago on this same window" in second.summary
    assert "New did nothing" in second.summary
    assert again_brain.shown == []                                      # the model was never asked


def test_a_step_that_failed_in_an_earlier_run_is_refused_in_the_next_with_its_reason():
    async def main():
        with task_budget.task_scope("command"):
            act = Breaking([DOC])
            await operate(act, counted({"op": "press", "id": "e1"}, {"op": "fail", "summary": "no"}))
            presses = len([c for c in act.sent if c.get("op") == "press"])
            brain = counted({"op": "press", "id": "e1"}, {"op": "fail", "summary": "gave up"})
            out = await operate(act, brain, goal="make a new document")        # another goal, the same step
            return act, presses, out, brain
    act, presses, out, brain = asyncio.run(main())
    assert len([c for c in act.sent if c.get("op") == "press"]) == presses    # never pressed again
    assert any("failed on this same window" in s and "AXPress failed" in s for s in out.steps), out.steps
    assert "failed, never repeat it on this window: press 'New'" in brain.shown[0]     # told before choosing


def test_outside_a_command_every_run_starts_fresh_as_before():
    act = Breaking([DOC])
    asyncio.run(operate(act, counted({"op": "press", "id": "e1"}, {"op": "fail", "summary": "no"})))
    brain = counted({"op": "press", "id": "e1"}, {"op": "fail", "summary": "no"})
    out = asyncio.run(operate(act, brain))
    assert brain.shown and len([c for c in act.sent if c.get("op") == "press"]) == 2
    assert out.ended == h.FAILED


def test_a_run_refused_at_its_start_is_not_counted_as_another_failure():
    async def main():
        with task_budget.task_scope("command"):
            act = Breaking([DOC])
            await operate(act, counted({"op": "press", "id": "e1"}, {"op": "fail", "summary": "no"}))
            await operate(act, counted({"op": "fail", "summary": "x"}))
            return direct_dispatch.ledger_for("Textedit", object)
    ledger = asyncio.run(main())
    assert [r.failed for r in ledger.runs] == [True]


# ---------------------------------------------------------------- the agent by sight
def test_the_agent_by_sight_is_refused_on_the_same_failure_before_any_model_call(monkeypatch):
    from backend.neural_mesh.agents import native_app_control_agent as nac
    ran = []

    async def state(app, actuator=None):
        return A

    class Screen:
        async def prepare(self, delay):
            return None

    class Fake:
        _app_inventory_service = None

        def _screen_for(self, app):
            import contextlib

            @contextlib.asynccontextmanager
            async def screen():
                yield Screen()
            return screen()

        async def _run_steps(self, screen, app, goal, per_step, delay):
            ran.append(goal)
            return {"success": False, "error": "the click missed", "final_message": "the click missed",
                    "goal": goal, "app": app, "steps_taken": 3, "actions": []}
    monkeypatch.setattr(h, "app_state", state)
    payload = {"app_name": "TextEdit", "goal": "write milk"}

    async def main():
        with task_budget.task_scope("command"):
            first = await nac.NativeAppControlAgent._interact_unleased(Fake(), payload)
            second = await nac.NativeAppControlAgent._interact_unleased(Fake(), payload)
            return first, second
    first, second = asyncio.run(main())
    assert ran == ["write milk"]                                            # the second never ran
    assert first["success"] is False and second["success"] is False
    assert "the click missed" in second["error"] and "same window" in second["error"]


def test_a_run_that_reached_its_limit_is_a_failed_run_and_one_handed_on_is_not():
    from backend.core import ghost_mode
    with task_budget.task_scope("command"):
        for ended, failed in ((h.LIMIT, True), (h.FAILED, True), (h.NEEDS_SIGHT, False), (h.DONE, False)):
            run = h._Run(ghost_mode.USER, app="TextEdit", start=A)
            h._note_run(run, f"goal {ended}", h.HandsOutcome(ended, "TextEdit", "why", [], 0.1))
            assert direct_dispatch.ledger_for("TextEdit", object).runs[-1].failed is failed, ended


FOCUSED = {"elements": [{"id": "e1", "kind": "button", "label": "New", "can": ["press"]},
                        {"id": "e2", "kind": "text area", "label": "Body", "can": ["set"], "focused": True}]}


def test_a_step_verified_with_the_window_unchanged_is_not_a_failure():
    """Focusing the field that already has the cursor is verified at once,
    and changes nothing on screen: it is not held against the next run."""
    async def main():
        with task_budget.task_scope("command"):
            act = Actuator([FOCUSED])
            await operate(act, counted({"op": "focus", "id": "e2"}, {"op": "done", "summary": "focused"}))
            brain = counted({"op": "focus", "id": "e2"}, {"op": "done", "summary": "focused again"})
            out = await operate(act, brain, goal="put the cursor in the body")
            return act, out
    act, out = asyncio.run(main())
    assert out.ok, out.steps
    assert len([c for c in act.sent if c.get("op") == "focus"]) == 2


def test_the_agent_by_sight_that_succeeded_may_run_the_goal_again(monkeypatch):
    from backend.neural_mesh.agents import native_app_control_agent as nac
    ran = []

    async def state(app, actuator=None):
        return A

    class Screen:
        async def prepare(self, delay):
            return None

    class Fake:
        _app_inventory_service = None

        def _screen_for(self, app):
            import contextlib

            @contextlib.asynccontextmanager
            async def screen():
                yield Screen()
            return screen()

        async def _run_steps(self, screen, app, goal, per_step, delay):
            ran.append(goal)
            return {"success": True, "final_message": "done", "goal": goal, "app": app, "steps_taken": 2,
                    "actions": []}
    monkeypatch.setattr(h, "app_state", state)

    async def main():
        with task_budget.task_scope("command"):
            for _ in range(2):
                await nac.NativeAppControlAgent._interact_unleased(Fake(), {"app_name": "TextEdit", "goal": "g"})
    asyncio.run(main())
    assert ran == ["g", "g"]


def test_a_refusal_by_the_hands_own_rule_is_no_failure_of_the_step():
    ledger = book()
    fail(ledger, outcome="refused", said="use that first")
    assert not ledger.failed(ledger.steps[-1])
    assert ledger.admit("press", {}, "New", modality="ax_press", now=A) is None


def test_a_step_undone_on_purpose_may_be_retried_on_the_state_it_restored_within_the_ceiling():
    ledger = book()
    fail(ledger, outcome=cl.UNDONE, said="the field held the wrong text, and was emptied")
    assert ledger.failed(ledger.steps[-1])
    assert ledger.admit("press", {}, "New", modality="ax_press", now=A) is None       # the recovery
    fail(ledger, outcome=cl.UNDONE)
    assert "failed 2 times" in ledger.admit("press", {}, "New", modality="ax_press", now=A)   # bounded


def test_the_hands_say_which_refusals_are_theirs_and_which_writes_they_undid():
    import inspect
    src = inspect.getsource(h._last_resort_click)
    assert '"refused": True' in src
    assert '"undone": bool(emptied)' in inspect.getsource(h._holds_exactly)
    carry = inspect.getsource(h._carry_out)
    assert 'outcome = "refused" if done.get("refused") else UNDONE if done.get("undone") else "failed"' in carry
