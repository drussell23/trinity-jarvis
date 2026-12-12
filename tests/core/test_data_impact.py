"""What a step costs the user, judged beside what it does (live 2026-11-27 23:01:
"remove what's written there and put I like orange juice" was judged
changes_local -- local, so it ran unasked, and wiped the note).

* The plan audit names a data impact for every step, orthogonal to its
  effect; replacing or removing what the user already has asks, whatever
  the effect; what cannot be told asks; a step that only reads costs nothing.
* ONE rule (``intent_audit.asks``) for every reader: the verdict, the hearing
  confirm-back, the fast lane's admission.
* The orchestrator records the impact on each authorized step; the gate's
  approval says what the step costs.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from backend.core import direct_dispatch as dd
from backend.core import intent_audit as ia
from backend.voice import hearing_confirm as hc
from tests.core.test_intent_audit import ZACH, brain_says, judge

REPLACE = {"index": 0, "effect": "changes_local", "data_impact": "replaces_existing",
           "reason": "clears the open note and writes other text"}


# -- the vocabulary and the one rule -----------------------------------------------------------------------

@pytest.mark.parametrize("effect,impact,asks", [
    ("changes_local", "none", False), ("reads", "none", False),
    ("changes_local", "replaces_existing", True), ("changes_local", "removes_existing", True),
    ("changes_local", "unknown", True), ("changes_local", "made_up", True),
    ("deletes", "none", True), ("made_up", "none", True), ("reads", "replaces_existing", True)])
def test_a_step_asks_when_what_it_does_or_what_it_costs_asks(effect, impact, asks):
    assert ia.asks(effect, impact) is asks


def test_what_costs_ask_is_configured_but_unknown_always_asks(monkeypatch):
    monkeypatch.setenv("JARVIS_CONFIRM_DATA_IMPACTS", "removes_existing,made_up")
    assert ia.confirm_impacts() == {"removes_existing", "unknown"}
    assert not ia.impact_asks("replaces_existing") and ia.impact_asks("removes_existing")
    monkeypatch.setenv("JARVIS_CONFIRM_DATA_IMPACTS", "")
    assert ia.confirm_impacts() == {"unknown"} and not ia.impact_asks("removes_existing")


def test_every_impact_has_a_meaning_the_judge_is_given():
    assert set(ia.impact_meanings()) == set(ia.DATA_IMPACTS)
    shown = ia._system()
    for name, meaning in ia.impact_meanings().items():
        assert f"- {name}: {meaning}" in shown
    item = ia._tool()["function"]["parameters"]["properties"]["steps"]["items"]
    assert item["properties"]["data_impact"]["enum"] == list(ia.DATA_IMPACTS)
    assert "data_impact" in item["required"]


def test_the_label_says_the_cost_only_when_there_is_one():
    assert ia.described("changes_local") == "changes_local"
    assert ia.described("changes_local", "replaces_existing") == "changes_local, replaces_existing"


# -- the plan audit's verdict ---------------------------------------------------------------------------------

def test_tonights_note_wipe_is_asked_about():
    (v,) = judge(["remove what's written in the note and type I like orange juice"], brain_says(REPLACE))
    assert v.effect == ia.CHANGES_LOCAL and v.data_impact == ia.IMPACT_REPLACES and v.needs_confirmation


def test_a_local_edit_that_only_adds_runs_unasked():
    (v,) = judge(["write milk in a new note"], brain_says(dict(REPLACE, data_impact="none")))
    assert v.data_impact == ia.IMPACT_NONE and not v.needs_confirmation


def test_an_impact_not_named_asks_but_for_a_step_that_only_reads():
    v = judge(["edit the note", "read the note", "x"], brain_says(
        {"index": 0, "effect": "changes_local"}, {"index": 1, "effect": "reads"},
        {"index": 2, "effect": "changes_local", "data_impact": "made_up"}))
    assert [x.data_impact for x in v] == [ia.IMPACT_UNKNOWN, ia.IMPACT_NONE, ia.IMPACT_UNKNOWN]
    assert [x.needs_confirmation for x in v] == [True, False, True]


def test_a_message_the_users_words_state_is_still_asked_when_it_also_wipes_something():
    heard = "okay jarvis and whatsapp message zach saying testing jarvis"
    (sent,) = judge(["send testing jarvis to Zach"], brain_says(dict(ZACH, data_impact="none")), words=heard)
    assert sent.grounded and not sent.needs_confirmation
    (wiped,) = judge(["send testing jarvis to Zach"], brain_says(dict(ZACH, data_impact="removes_existing")),
                     words=heard)
    assert wiped.grounded and wiped.message is not None and wiped.needs_confirmation


def test_the_log_line_says_what_it_costs(caplog):
    import logging
    with caplog.at_level(logging.INFO, logger=ia.logger.name):
        judge(["wipe it"], brain_says(REPLACE))
    assert "0:changes_local, replaces_existing ASKS" in caplog.text


# -- the gate and the orchestrator ------------------------------------------------------------------------

def test_the_gate_asks_and_its_reason_says_what_it_costs():
    from backend.core import agentic_safety_gate as asg

    async def auditor(texts, goal=""):
        return [ia.Verdict(0, ia.CHANGES_LOCAL, "clears the note", data_impact=ia.IMPACT_REPLACES)]
    gate = asg.AgenticSafetyGate(confirmation_timeout_s=30.0, auditor=auditor)
    step = {"goal": "wipe the note", "capability": "operate_app", "args": {"app_name": "Notes"}}
    audit = asyncio.run(gate.audit_plan([step], goal="wipe the note"))
    (s,) = audit.steps
    assert s.needs_confirmation and s.tier == "red" and s.data_impact == ia.IMPACT_REPLACES
    assert s.reason == "changes_local, replaces_existing: clears the note" and audit.risky_steps == [s]


def test_the_orchestrator_records_what_each_step_costs(monkeypatch):
    from backend.core import agent_bindings as ab, agentic_safety_gate as asg, headless_command
    from backend.core import runtime_task_orchestrator as rto
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "")
    monkeypatch.setattr(ab, "gates_itself", lambda c: False)

    class Gate:
        async def audit_plan(self, plan, goal="", bound=None):
            return asg.PlanAudit(steps=[
                asg.StepAssessment(0, "a", "action", "yellow", "x", False, effect="changes_local",
                                   data_impact="none"),
                asg.StepAssessment(1, "b", "action", "yellow", "x", False, effect="changes_local")])

        async def confirm(self, audit, goal="", **kw):
            return True
    monkeypatch.setattr(headless_command, "action_gate", lambda: Gate())
    steps = [{"goal": "add milk", "capability": "operate_app", "args": {}},
             {"goal": "add eggs", "capability": "operate_app", "args": {}}]
    out = asyncio.run(rto.RuntimeTaskOrchestrator()._authorize(steps, "notes"))
    assert out.steps[0]["data_impact"] == "none" and "data_impact" not in out.steps[1]   # not judged: unrecorded


# -- the hearing confirm-back weighs both ---------------------------------------------------------------

def test_a_doubtful_hearing_confirms_a_step_that_costs_what_is_there(monkeypatch):
    from backend.core import agent_bindings as ab
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    wipe = hc.Step("s1", "operate_app", {}, "clear the note", "changes_local", data_impact="replaces_existing")
    add = hc.Step("s1", "operate_app", {}, "add milk", "changes_local", data_impact="none")
    unrecorded = hc.Step("s1", "operate_app", {}, "add milk", "changes_local")
    assert hc.needs_confirm(wipe) and not hc.needs_confirm(add) and not hc.needs_confirm(unrecorded)
    assert hc.irreversible("changes_local", "removes_existing") and not hc.irreversible("changes_local")
    assert hc.irreversible("made_up") and hc.irreversible("changes_local", "made_up")


def test_a_fault_in_the_rule_is_irreversible(monkeypatch):
    monkeypatch.setattr(ia, "asks", lambda *a: 1 / 0)
    assert hc.irreversible("changes_local", "none")


def test_a_planned_step_is_weighed_with_everything_the_plan_recorded():
    step = {"goal": "clear it", "capability": "operate_app", "args": {"app_name": "Notes"},
            "effect_class": "changes_local", "data_impact": "replaces_existing", "requires_vision": True}
    s = hc.Step.planned("s1", step)
    assert (s.capability, dict(s.args), s.goal, s.effect_class, s.data_impact, s.requires_vision) == (
        "operate_app", {"app_name": "Notes"}, "clear it", "changes_local", "replaces_existing", True)
    own = hc.Step.planned("s1", step, capability="other", args={"k": 1}, goal="other goal")
    assert (own.capability, dict(own.args), own.goal) == ("operate_app", {"app_name": "Notes"}, "clear it")
    bare = hc.Step.planned("s2", {"args": "not a map"}, capability="c", args={"k": 1}, goal="g")
    assert (bare.capability, dict(bare.args), bare.goal, bare.effect_class, bare.data_impact,
            bare.requires_vision) == ("c", {"k": 1}, "g", "", "", False)


# -- the fast lane --------------------------------------------------------------------------------------

def dispatch(**kw):
    return dd.DirectAppDispatch.parse({"say": "On it.", "app_name": "Notes", "goal": "type hello",
                                       "effect": "changes_local", **kw})


def test_the_fast_lane_runs_only_what_costs_nothing():
    assert dispatch(data_impact="none").problem("type hello in notes") == ""
    for impact in ("replaces_existing", "removes_existing", "unknown", ""):
        why = dispatch(data_impact=impact).problem("type hello in notes")
        assert "already there" in why and "judged" in why, impact
    assert "not given" in dispatch().problem("type hello in notes")


def test_the_fast_lane_states_the_impact_in_its_tool():
    fn = dd.tool()["function"]
    props = fn["parameters"]["properties"]
    assert props["data_impact"]["enum"] == list(ia.DATA_IMPACTS)
    assert fn["parameters"]["required"] == ["say", "app_name", "goal", "effect", "data_impact"]
    assert list(props)[0] == "say" and "data_impact" in fn["description"]


def test_the_fast_lane_refuses_a_field_it_does_not_know_and_reads_the_impact_as_text():
    with pytest.raises(ValueError, match="unknown field 'cost'"):
        dd.DirectAppDispatch.parse({"say": "", "app_name": "Notes", "goal": "g", "effect": "reads", "cost": "x"})
    with pytest.raises(ValueError, match="data_impact is not text"):
        dispatch(data_impact=3)
    assert dispatch(data_impact="  none ").data_impact == "none"
