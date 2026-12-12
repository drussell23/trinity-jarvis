"""D-4.4 follow-ups: only an irreversible step is confirmed back, and a doubtful plan asks ONE question.

* Reversibility is the plan audit's own vocabulary (``intent_audit.EFFECTS``)
  and its own rule of what asks (``confirm_effects``): reaching someone,
  deleting, spending, account security, and anything unknown. Changing
  something on this Mac that can be undone -- opening an app, moving a
  window -- is not confirmed back. Each step carries what it can do
  (``effect_class``), recorded by the orchestrator's ``_authorize``: judged,
  or what its capability's ceiling declares.
* A doubtful plan's irreversible steps are asked about together, once; a yes
  grants each of them, each its own exact content, the answering voice, the
  question's lifetime.
"""
from __future__ import annotations

import asyncio
import json
import types
from typing import Any, Dict, List

import pytest

from backend.core import agent_bindings as ab
from backend.core import command_identity as ci
from backend.core import ghost_task, intent_audit, policy_file, refusal
from backend.core import voice_brain_lane as lane
from backend.voice import contextual_arbiter as ca
from backend.voice import hearing_confirm as hc

FOUND = {"enabled": True, "lifetime_s": 45.0, "compose_timeout_s": 1.0, "compose_max_tokens": 80,
         "max_question_chars": 200}
SEND = hc.Step("s1", "send_message", {"to": "Sam", "text": "running late"}, "Send Sam the message running late",
               "communicates")
DELETE = hc.Step("s2", "delete_file", {"path": "notes"}, "Delete the notes file", "deletes")
OPEN = hc.Step("s3", "open_for_user", {"app": "Notes"}, "Open Notes", "changes_local")
#: The real effect lookup, for the end-to-end tests (this file's fixture stands one in).
REAL_EFFECT_OF = ab.effect_of


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    ghost_task.reset_for_tests()
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(FOUND) if n == "asr_confirm"
                        else real(n, *a, **k))
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    yield
    ghost_task.reset_for_tests()


def composes(monkeypatch, answer: Any = None) -> List[str]:
    asked: List[str] = []

    async def call(role, messages, *, caller_id, tools=None, max_tokens=None, temperature=None):
        user = json.loads(messages[1]["content"])
        asked.append(user["about_to"])
        text = answer(user["about_to"]) if callable(answer) else answer
        return (text if text is not None else ""), types.SimpleNamespace(tool_calls=())
    monkeypatch.setattr(lane, "call", call)
    return asked


def task() -> Any:
    return types.SimpleNamespace(hearing_doubt=hc.Doubt(("next",), "jarvis text sam running late"))


def owner(standing="verified_owner") -> Any:
    return types.SimpleNamespace(standing=standing)


def barrier(t, step, plan=(), standing="verified_owner"):
    return asyncio.run(hc.barrier(t, step, owner(standing), plan=plan))


def answer(state=ghost_task.GRANTED):
    (record,) = ghost_task.awaiting()
    record.state = state
    return record


# -- reversibility -------------------------------------------------------------------------------------

@pytest.mark.parametrize("effect,asks", [("reads", False), ("changes_local", False), ("communicates", True),
                                         ("deletes", True), ("spends", True), ("account_security", True),
                                         ("unknown", True), ("", True), ("made_up", True)])
def test_only_what_cannot_simply_be_undone_is_irreversible(effect, asks):
    assert hc.irreversible(effect) is asks


def test_what_asks_is_the_plan_audits_own_rule(monkeypatch):
    monkeypatch.setenv("JARVIS_CONFIRM_EFFECTS", "deletes")
    assert not hc.irreversible("communicates") and hc.irreversible("deletes")
    assert hc.irreversible("unknown")                                 # what cannot be judged always asks


def test_a_fault_is_irreversible(monkeypatch):
    monkeypatch.setattr(intent_audit, "confirm_effects", lambda: 1 / 0)
    assert hc.irreversible("reads")


def test_opening_an_app_on_a_doubtful_turn_is_not_confirmed_back(monkeypatch):
    composes(monkeypatch, "never asked?")
    assert barrier(task(), OPEN).kind == hc.PROCEED and ghost_task.awaiting() == []
    assert barrier(task(), SEND).kind == hc.ASK
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_READS_PERSONAL)
    assert not hc.needs_confirm(SEND)                                  # it does not act at all


def test_the_orchestrator_records_what_every_step_can_do(monkeypatch):
    """_authorize: a step that only reads is READS; one whose ceiling would
    not ask is its ceiling; one that gates itself is UNKNOWN; a judged one
    is the audit's verdict -- and one the audit could not judge is UNKNOWN."""
    from backend.core import runtime_task_orchestrator as rto
    from backend.core import agentic_safety_gate as asg, headless_command
    effects = {"look": ab.EFFECT_NONE, "open_for_user": ab.EFFECT_ACTS, "run_command": ab.EFFECT_ACTS,
               "send_message": ab.EFFECT_ACTS, "mystery": ab.EFFECT_ACTS}
    monkeypatch.setattr(ab, "effect_of", lambda c: effects[c])
    monkeypatch.setattr(ab, "gates_itself", lambda c: c == "run_command")
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "changes_local" if c == "open_for_user" else "")

    class Gate:
        async def audit_plan(self, plan, goal="", bound=None):
            audit = asg.PlanAudit()
            audit.steps = [asg.StepAssessment(0, "send", "action", "yellow", "communicates: named", False,
                                              effect="communicates"),
                           asg.StepAssessment(1, "mystery", "action", "red", "could not be judged", True,
                                              effect="unknown")]
            return audit

        async def confirm(self, audit, goal=""):
            return True
    monkeypatch.setattr(headless_command, "action_gate", lambda: Gate())
    steps = [{"goal": g, "capability": c} for g, c in (("look", "look"), ("open notes", "open_for_user"),
                                                        ("ls", "run_command"), ("send Sam", "send_message"),
                                                        ("?", "mystery"))]
    out = asyncio.run(rto.RuntimeTaskOrchestrator()._authorize(steps, "q"))
    assert [s["effect_class"] for s in out.steps] == ["reads", "changes_local", "unknown", "communicates", "unknown"]


def test_a_gate_that_gives_no_verdicts_leaves_every_judged_step_unknown(monkeypatch):
    """_authorize never raises: an audit without per-step verdicts means the
    gate could not say what a step does -- unknown, so it asks."""
    from backend.core import runtime_task_orchestrator as rto, headless_command
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "")
    monkeypatch.setattr(ab, "gates_itself", lambda c: False)

    class Bare:
        async def audit_plan(self, plan, goal="", bound=None):
            return types.SimpleNamespace(is_blocked=False, blocking_reasons=[], messages=[], unresolved={},
                                         risky_steps=[])
    monkeypatch.setattr(headless_command, "action_gate", lambda: Bare())
    out = asyncio.run(rto.RuntimeTaskOrchestrator()._authorize([{"goal": "send Sam", "capability": "send"}], "q"))
    assert out.steps[0]["effect_class"] == "unknown"


def test_a_step_that_gates_itself_is_held_to_its_declared_ceiling(monkeypatch):
    """One rule for a step left as planned: it reads, or the most its
    capability can do -- whether or not it judges itself where it runs."""
    from backend.core import runtime_task_orchestrator as rto
    monkeypatch.setattr(ab, "gates_itself", lambda c: True)
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "changes_local")
    out = asyncio.run(rto.RuntimeTaskOrchestrator()._authorize([{"goal": "ls", "capability": "run_command"}], "q"))
    assert out.steps[0]["effect_class"] == "changes_local"


def test_a_plan_nothing_of_which_is_judged_still_records_what_it_can_do(monkeypatch):
    from backend.core import runtime_task_orchestrator as rto
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "changes_local")
    monkeypatch.setattr(ab, "gates_itself", lambda c: False)
    out = asyncio.run(rto.RuntimeTaskOrchestrator()._authorize([{"goal": "open notes",
                                                                 "capability": "open_for_user"}], "q"))
    assert out.steps[0]["effect_class"] == "changes_local"


def test_the_audit_keeps_each_judged_steps_effect(monkeypatch):
    from backend.core import agentic_safety_gate as asg

    class Verdict:
        def __init__(self, index, effect):
            self.index, self.effect, self.needs_confirmation, self.reason, self.message = index, effect, False, "r", None

        def preview(self, text):
            return text
    gate = asg.AgenticSafetyGate(confirmation_timeout_s=1.0)

    async def auditor(steps, goal=""):
        return [Verdict(0, "communicates")]
    monkeypatch.setattr(gate, "_intent_auditor", lambda: auditor)
    from backend.core import action_descriptor
    item = {"description": "send Sam", "capability": "send_message", "args": {}}
    out = asyncio.run(gate._assess_actions([(0, action_descriptor.describe(item, description="send Sam")),
                                            (1, action_descriptor.describe(item, description="x"))], "q"))
    assert [s.effect for s in out] == ["communicates", "unknown"]


# -- one question for the plan ---------------------------------------------------------------------------

def test_a_doubtful_plan_asks_once_about_all_its_irreversible_steps(monkeypatch):
    asked = composes(monkeypatch, lambda about: f"{about}?")
    verdict = barrier(task(), SEND, plan=(DELETE, OPEN))
    assert verdict.kind == hc.ASK and asked == ["Send Sam the message running late; Delete the notes file"]
    (record,) = ghost_task.awaiting()
    assert record.members == {"s1": SEND.digest, "s2": DELETE.digest}                # the open is not asked about


def test_one_yes_releases_each_step_of_the_question_once(monkeypatch):
    composes(monkeypatch, lambda about: f"{about}?")
    t = task()
    barrier(t, SEND, plan=(DELETE,))
    answer()
    assert barrier(t, SEND, plan=(DELETE,)).kind == hc.PROCEED
    assert barrier(t, DELETE).kind == hc.PROCEED                     # granted by the same yes, no new question
    assert ghost_task.awaiting() == []
    assert barrier(t, DELETE).kind == hc.ASK                         # used once


def test_a_step_changed_since_the_yes_is_asked_again_alone(monkeypatch):
    composes(monkeypatch, lambda about: f"{about}?")
    t = task()
    barrier(t, SEND, plan=(DELETE,))
    answer()
    assert barrier(t, SEND).kind == hc.PROCEED
    changed = hc.Step("s2", "delete_file", {"path": "everything"}, "Delete everything", "deletes")
    assert barrier(t, changed).kind == hc.ASK


def test_a_yes_from_another_voice_grants_none_of_it(monkeypatch):
    composes(monkeypatch, lambda about: f"{about}?")
    t = task()
    barrier(t, SEND, plan=(DELETE,))
    answer()
    assert barrier(t, SEND, plan=(DELETE,), standing="uncertain_or_missing").kind == hc.ASK
    assert t.hearing_grants == {}


def test_a_no_refuses_the_plan_and_grants_nothing(monkeypatch):
    composes(monkeypatch, lambda about: f"{about}?")
    t = task()
    barrier(t, SEND, plan=(DELETE,))
    answer(ghost_task.DENIED)
    verdict = barrier(t, SEND, plan=(DELETE,))
    assert (verdict.kind, verdict.refusal) == (hc.DECLINED, refusal.NOT_APPROVED) and t.hearing_grants == {}


def test_a_grant_runs_out_with_the_questions_lifetime(monkeypatch):
    composes(monkeypatch, lambda about: f"{about}?")
    t = task()
    barrier(t, SEND, plan=(DELETE,))
    answer()
    assert barrier(t, SEND).kind == hc.PROCEED
    t.hearing_grants["s2"] = hc.Grant(DELETE.digest, "verified_owner", 0.0)        # long past
    assert barrier(t, DELETE).kind == hc.ASK


def test_a_question_too_long_to_say_whole_asks_about_this_step_alone(monkeypatch):
    asked = composes(monkeypatch, lambda about: f"{about}?")
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(FOUND, max_question_chars=60)
                        if n == "asr_confirm" else real(n, *a, **k))
    many = [hc.Step(f"s{i}", "send_message", {"to": f"Person{i}"}, f"Send Person{i} the long message about the plan",
                    "communicates") for i in range(2, 6)]
    verdict = barrier(task(), SEND, plan=many)
    assert verdict.kind == hc.ASK and list(ghost_task.awaiting()[0].members) == ["s1"]
    assert asked[-1] == SEND.goal


# -- end to end: the real deep brain, its hooks and the orchestrator --------------------------------------

from tests.core.test_voice_two_brain import _pinned_marks, go, plan, step, turn, world  # noqa: E402,F401


def _doubtful() -> ci.Utterance:
    return ci.Utterance(client="page", audio=b"RIFF-doubt", spoken=True, contextual_reading=ca.Reading(
        "jarvis next sam and bob running late", "jarvis text sam and bob running late",
        (ca.Change(1, 1, "next", "text", "second_hearing"),), 0.9))


def test_a_doubtful_two_send_plan_asks_one_question_and_one_yes_sends_both(world, monkeypatch):
    from tests.core.dw_stub import StubDW, call, say
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    from tests.core.test_part5_pr4 import _no_audit
    monkeypatch.setattr(ab, "effect_of", REAL_EFFECT_OF)
    _no_audit(monkeypatch)
    monkeypatch.setattr(intent_audit, "_default_brain", Judge({"answer": "yes", "quote": "yes"}))
    questions: List[str] = []

    async def asks(goal, capability, args, doubt, found):
        questions.append(goal)
        return f"{goal}?"
    monkeypatch.setattr(hc, "compose", asks)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "text Sam and Bob running late", "say": ""}))
            dw.script("plan", call("run_steps", plan(step("s1", "send Sam running late", "send_email"),
                                                      step("s2", "send Bob running late", "send_email"))))
            first, _ = await turn(world, dw, "jarvis text sam and bob running late", utterance=_doubtful())
            sent_before = len(world.agents.calls)
            dw.script("turn", say("Sure."))
            dw.script("plan", say("Both sent."))
            await turn(world, dw, "yes", request_id="r2",
                       utterance=ci.Utterance(client="page", audio=b"RIFF-yes", spoken=True))
            return first, sent_before
    first, sent_before = go(scenario)
    assert first["pending"] is True and sent_before == 0
    assert questions == ["send Sam running late; send Bob running late"]              # ONE question
    assert [c["capability"] for c in world.agents.calls] == ["send_email", "send_email"]
    assert ghost_task.awaiting() == []


def test_a_step_already_done_is_never_asked_about_again():
    """At the hooks: the question covers this step and the plan's steps
    still to run -- not one that already ran (a yes before granted it)."""
    from backend.core import voice_deep_brain as vdb
    from backend.core.runtime_task_orchestrator import StepNotRun
    with ci.utterance_scope(_doubtful()):
        deep = vdb.DeepTask("text Sam and Bob", decision=lane.LaneDecision(allowed=True, reason="test"))
    for sid in ("s1", "s2", "s3"):
        deep.report.steps[sid] = vdb.StepRecord(sid, f"send {sid}", "send_message")
    deep.report.steps["s1"].status = vdb.DONE
    hooks = vdb._ChainHooks(deep, ["s1", "s2", "s3"], {})
    hooks.plan_authorized([{"goal": f"send {sid}", "capability": "send_message", "effect_class": "communicates"}
                           for sid in ("s1", "s2", "s3")])

    async def asks(goal, capability, args, doubt, found):
        return f"{goal}?"

    async def go_():
        from unittest import mock
        with mock.patch.object(hc, "compose", asks):
            with pytest.raises(StepNotRun):
                await hooks._hearing_confirmed(deep.report.steps["s2"], hooks._plan[1], owner())
    asyncio.run(go_())
    (record,) = ghost_task.awaiting()
    assert sorted(record.members) == ["s2", "s3"]                                       # s1 ran already


def test_the_authorized_plan_keeps_a_judged_reversible_step_out_of_the_question(world, monkeypatch):
    """The REAL _authorize, its audit judging s1 communicates and s2
    changes_local: the plan's one question is about s1 alone, and after the
    yes both run -- s2 never needed asking."""
    from tests.core.dw_stub import StubDW, call, say
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    from backend.core import agentic_safety_gate as asg, headless_command
    monkeypatch.setattr(ab, "effect_of", REAL_EFFECT_OF)
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "")
    monkeypatch.setattr(ab, "gates_itself", lambda c: False)

    class Gate:
        async def audit_plan(self, plan, goal="", bound=None):
            audit = asg.PlanAudit()
            audit.steps = [asg.StepAssessment(i, p["description"], "action", "yellow", "judged", False,
                                              effect="communicates" if "Sam" in p["description"] else "changes_local")
                           for i, p in enumerate(plan)]
            return audit

        async def confirm(self, audit, goal=""):
            return True
    monkeypatch.setattr(headless_command, "action_gate", lambda: Gate())
    monkeypatch.setattr(intent_audit, "_default_brain", Judge({"answer": "yes", "quote": "yes"}))
    questions: List[str] = []

    async def asks(goal, capability, args, doubt, found):
        questions.append(goal)
        return f"{goal}?"
    monkeypatch.setattr(hc, "compose", asks)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "text Sam, then save a draft", "say": ""}))
            dw.script("plan", call("run_steps", plan(step("s1", "send Sam running late", "send_email"),
                                                      step("s2", "save a draft for Bob", "send_email"))))
            await turn(world, dw, "jarvis text sam running late", utterance=_doubtful())
            dw.script("turn", say("Sure."))
            dw.script("plan", say("Done."))
            await turn(world, dw, "yes", request_id="r2",
                       utterance=ci.Utterance(client="page", audio=b"RIFF-yes", spoken=True))
    go(scenario)
    assert questions == ["send Sam running late"]                                       # s2 not asked about
    assert len(world.agents.calls) == 2


def test_a_doubtful_open_runs_without_a_question(world, monkeypatch):
    """The real _authorize records the open's ceiling (changes_local): no confirm-back."""
    from tests.core.dw_stub import StubDW, call
    monkeypatch.setattr(ab, "effect_of", REAL_EFFECT_OF)
    questions: List[str] = []

    async def asks(*a, **k):
        questions.append("asked")
        return "?"
    monkeypatch.setattr(hc, "compose", asks)
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "changes_local" if c == "send_email" else "")
    monkeypatch.setattr(ab, "gates_itself", lambda c: False)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "open notes", "say": ""}))
            dw.script("plan", call("run_steps", plan(step("s1", "open notes", "send_email"))))
            await turn(world, dw, "jarvis open notes", utterance=_doubtful())
    go(scenario)
    assert questions == [] and [c["capability"] for c in world.agents.calls] == ["send_email"]
