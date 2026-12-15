"""A step refused by decision ends the task; it is never planned again, and never done another way.

2026-11-23 12:32 and 12:33, live. JARVIS was not sure "texas edit" meant
TextEdit and declined the step with a question. The question went back to the
planner as a failed step: it planned the same step three more times, each
declined the same way, and the user heard nothing for sixteen and eighteen
seconds. The second time the planner then wrote an AppleScript and ran it as
a shell command -- the document was changed by a path that never asked.

Also here, from the same session: dictated words taken for a misheard app
name ("text i love" for TextEdit), and an open's sentence about its Open
dialog read as a reason to skip the typing.
"""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.core import agent_bindings
from backend.core import app_readiness as ar
from backend.core import desktop_open
from backend.core import refusal as rf
from backend.core import runtime_task_orchestrator as rto_mod
from backend.core import spoken_names as sn
from backend.core import voice_brain_lane as lane
from backend.core import voice_deep_brain as vdb

QUESTION = ('I didn\'t do that: I heard "texas edit", and that isn\'t clearly the app TextEdit. '
            "Did you mean TextEdit? Say it again and I'll do it.")
HEARD = "hey jarvis in the next line in texas edit write i love dogs"


def plan(*capabilities: str) -> List[Dict[str, Any]]:
    return [{"goal": f"do {cap}", "capability": cap, "dependencies": [], "step_id": f"s{i + 1}", "condition": "",
             "args": {}, "agent": "stand_in"} for i, cap in enumerate(capabilities)]


@pytest.fixture
def orchestrator(monkeypatch):
    """The real orchestrator, with the audit, the resolver and the agents stood in for."""
    rto = rto_mod.RuntimeTaskOrchestrator()
    rto.ran: List[str] = []
    rto.refuses: Dict[int, rf.Refusal] = {}

    async def authorize(plan_steps, query):
        declined = {i: r.said for i, r in rto.refuses.items()}
        return rto_mod._Authorized([dict(s) for s in plan_steps], declined=declined, refusals=dict(rto.refuses))

    async def resolve(step, ctx):
        return rto_mod.StepResolution(step_goal=step["goal"], resolution=rto_mod.TaskResolution.EXISTING_AGENT,
                                      agent_name="stand_in", capability_used=step.get("capability"),
                                      synthesized=False)

    async def dispatch(agent, goal, step):
        rto.ran.append(str(step.get("capability")))
        return {"success": True, "result": f"{step.get('capability')} done"}

    async def nothing(*_a, **_k):
        return None
    monkeypatch.setattr(rto, "_authorize", authorize)
    monkeypatch.setattr(rto, "_resolve_step", resolve)
    monkeypatch.setattr(rto, "_dispatch_to_agent", dispatch)
    monkeypatch.setattr(rto, "_record_outcome", nothing)
    return rto


# -- the refusal, typed ---------------------------------------------------------------------------

def test_a_refusal_is_terminal_and_never_replanned_whatever_its_kind():
    for kind in (rf.QUESTION, rf.NOT_APPROVED, rf.POLICY):
        refusal = rf.Refusal(kind, "x")
        assert refusal.is_terminal is True and refusal.allow_replan is False
    assert rf.Refusal(rf.QUESTION, "x").halts_plan is True            # nothing of the plan is understood yet
    assert rf.Refusal(rf.NOT_APPROVED, "x").halts_plan is False       # decided before anything ran: the rest goes on
    assert rf.Refusal(rf.POLICY, "x").halts_plan is False


def test_what_is_said_of_a_refusal_goes_through_the_scrub():
    said = rf.Refusal(rf.NOT_APPROVED, "not done -- it needed your approval (remember fact: my access code is "
                                       "four eight one five nine two), and it was not approved").spoken()
    assert "four eight one five nine two" not in said and "[REDACTED" in said and said.startswith("not done")
    assert rf.Refusal(rf.QUESTION, QUESTION).spoken() == QUESTION


@pytest.mark.parametrize("result, asks", [
    ({"success": False, "result": QUESTION, "addressed_to_user": True}, True),
    ({"success": True, "result": "Which one?", "addressed_to_user": True}, False),     # it worked: words to pass on
    ({"success": False, "result": "it would not open"}, False),                        # a failure: the planner's
    ({"success": False, "result": "", "addressed_to_user": True}, False),
    ("Did you mean TextEdit?", False), (None, False),
])
def test_a_handlers_question_for_the_user_is_a_refusal_not_a_failure(result, asks):
    got = rf.of_result(result)
    assert (got is not None) is asks
    if asks:
        assert got.kind == rf.QUESTION and got.said == QUESTION


# -- the orchestrator runs nothing of a plan that asks a question ---------------------------------

async def test_a_question_halts_the_whole_plan_before_any_step(orchestrator, caplog):
    caplog.set_level("INFO", logger=rto_mod.__name__)
    orchestrator.refuses = {1: rf.Refusal(rf.QUESTION, QUESTION)}
    result = await orchestrator.execute(HEARD, context={"plan": plan("open_for_user", "operate_app", "run_command")})
    assert orchestrator.ran == []                                    # not the open before it, not the shell after
    assert result.success is False and result.summary == QUESTION
    first, asked, last = result.steps
    assert asked.refusal.kind == rf.QUESTION and asked.error == QUESTION
    assert first.refusal is None and first.error == rto_mod._HALTED and last.error == rto_mod._HALTED
    assert all(s.resolution is rto_mod.TaskResolution.DECLINED for s in result.steps)
    assert any("HALTED before any step (question)" in r.getMessage() for r in caplog.records)


async def test_a_step_the_user_did_not_approve_is_not_run_and_the_rest_goes_on(orchestrator):
    orchestrator.refuses = {1: rf.Refusal(rf.NOT_APPROVED, "not done -- it needed your approval, and it was not approved")}
    result = await orchestrator.execute("x", context={"plan": plan("open_for_user", "send_email", "check_calendar")})
    assert orchestrator.ran == ["open_for_user", "check_calendar"]   # never the send
    assert result.steps[1].refusal.kind == rf.NOT_APPROVED and result.steps[0].refusal is None


async def test_the_real_audit_types_every_decline(monkeypatch):
    from backend.core import headless_command
    from backend.core.agentic_safety_gate import PlanAudit, StepAssessment

    class Gate:
        async def audit_plan(self, steps, goal=""):
            audit = PlanAudit(steps=[StepAssessment(0, "operate app: TextEdit", "action", "yellow", "x", False),
                                     StepAssessment(1, "send email: hi", "action", "red", "communicates", True)])
            audit.unresolved[0] = QUESTION
            return audit

        async def confirm(self, audit, goal=""):
            return False
    monkeypatch.setattr(headless_command, "action_gate", lambda: Gate())
    rto = rto_mod.RuntimeTaskOrchestrator.__new__(rto_mod.RuntimeTaskOrchestrator)
    out = await rto._authorize([{"goal": "g1", "capability": "operate_app", "args": {"app": "TextEdit"}},
                                {"goal": "g2", "capability": "send_email", "args": {}}], HEARD)
    assert out.refusals[0] == rf.Refusal(rf.QUESTION, QUESTION) and out.declined[0] == QUESTION
    assert out.refusals[1].kind == rf.NOT_APPROVED and "send email: hi" in out.refusals[1].said
    assert set(out.refusals) == set(out.declined) == {0, 1}


# -- the deep brain's task ends on it: no further round to plan again, or reach for a shell ------

def task(*capabilities: str) -> Any:
    deep = vdb.DeepTask(HEARD, decision=lane.LaneDecision(True, ""))
    deep._allowed = {cap: "stand_in" for cap in capabilities}
    for i, cap in enumerate(capabilities):
        deep.report.add(vdb.StepRecord(sid=f"s{i + 1}", goal=f"do {cap}", capability=cap, after=[], only_if="",
                                       args={}, retry_of=""))
    return deep


def resolution(error: str = "", refusal: Any = None) -> Any:
    return rto_mod.StepResolution(step_goal="g", resolution=rto_mod.TaskResolution.DECLINED, agent_name=None,
                                  capability_used="operate_app", synthesized=False, error=error or None,
                                  refusal=refusal)


def test_a_refused_step_ends_the_task_with_the_refusals_words():
    deep = task("operate_app", "run_command")
    asked = rf.Refusal(rf.QUESTION, QUESTION)
    deep._reconcile(["s1", "s2"], SimpleNamespace(steps=[resolution(QUESTION, asked),
                                                         resolution(rto_mod._HALTED)]))
    one, two = deep.report.steps["s1"], deep.report.steps["s2"]
    assert (one.status, one.detail) == (vdb.REFUSED, QUESTION)
    assert two.status == vdb.NOT_STARTED and "refused first" in two.detail
    assert deep.refused == ("s1", asked)
    outcome = deep._outcome(None)
    assert (outcome.status, outcome.spoken, outcome.detail) == ("refused", QUESTION, rf.QUESTION)
    assert not deep.report.any_executed


def test_a_step_the_user_did_not_approve_ends_the_planning_and_is_told_from_the_report():
    deep = task("open_for_user", "send_email")
    deep.report.steps["s1"].status = vdb.DONE
    declined = rf.Refusal(rf.NOT_APPROVED, "not done -- it needed your approval, and it was not approved")
    done = rto_mod.StepResolution(step_goal="g", resolution=rto_mod.TaskResolution.EXISTING_AGENT, agent_name="x",
                                  capability_used="open_for_user", synthesized=False, result={"success": True})
    deep._reconcile(["s1", "s2"], SimpleNamespace(steps=[done, resolution(declined.said, declined)]))
    assert deep.report.steps["s2"].status == vdb.REFUSED and deep.refused[1] is declined   # no further round
    outcome = deep._outcome(None)
    assert outcome.status == "failed" and outcome.answer == "" and outcome.spoken == ""   # the summary says both
    assert outcome.detail == rf.NOT_APPROVED and not deep.report.bound                    # never "a limit was reached"
    assert any("Not done" in line for line in deep.report.facts())


async def test_the_planning_loop_is_told_to_stop_and_no_later_step_can_start(monkeypatch):
    deep = task("operate_app")
    asked = rf.Refusal(rf.QUESTION, QUESTION)

    class Orchestrator:
        async def execute(self, query, context=None):
            return SimpleNamespace(steps=[resolution(QUESTION, asked)])

    async def ensure():
        return Orchestrator()
    monkeypatch.setattr(rto_mod, "ensure_runtime_task_orchestrator", ensure)
    from backend.hud.tool_definitions import ToolCall
    call = ToolCall(name=vdb.RUN_STEPS, call_id="c1", args={"steps": [
        {"id": "s1", "goal": "do operate_app", "capability": "operate_app", "args": {"app": "TextEdit"}}]})
    result = await deep._run_plan(call)
    assert result.pending is True and result.success is False       # the tool loop ends here (as on a pause)

    import time
    deep._deadline = time.monotonic() + 60.0
    # Were the planner given another round all the same -- the same step again,
    # or a shell command in its place -- nothing of it starts.
    deep.report.add(vdb.StepRecord(sid="s9", goal="osascript ...", capability="run_command", after=[], only_if="",
                                   args={}, retry_of=""))
    hooks = vdb._ChainHooks(deep, ["s9"], {})
    with pytest.raises(rto_mod.StepNotRun) as held:
        await hooks.before_step(0, {"goal": "osascript ...", "capability": "run_command"}, {})
    assert held.value.kind == "held" and deep.report.steps["s9"].status == vdb.NOT_STARTED


async def test_a_step_whose_own_handler_asks_the_user_ends_the_task_the_same_way():
    deep = task("close_for_user")
    hooks = vdb._ChainHooks(deep, ["s1"], {})
    deep.report.steps["s1"].status = vdb.RUNNING
    await hooks.after_step(0, {"goal": "close it", "capability": "close_for_user"},
                           {"success": False, "result": QUESTION, "addressed_to_user": True, "closed": []},
                           QUESTION)
    assert deep.report.steps["s1"].status == vdb.REFUSED and deep.refused[1].kind == rf.QUESTION
    assert deep._outcome(None).status == "refused"


def test_the_users_answer_makes_planning_theirs_again():
    deep = task("operate_app")
    deep.refuse("s1", rf.Refusal(rf.QUESTION, QUESTION))
    deep.refuse("s1", rf.Refusal(rf.POLICY, "another"))               # the first refusal is the one said
    assert deep.refused[1].said == QUESTION
    import inspect
    amended = inspect.getsource(vdb.DeepTask)
    reset = amended.index("self.finished, self.answer, self.fault, self.paused = False")
    assert "self.refused = None" in amended[reset:reset + 400]


async def test_the_turn_says_the_refusal_at_once_and_plans_nothing_more():
    from backend.core import voice_two_brain as tb

    said: List[str] = []

    class Turn:
        voice = SimpleNamespace(say=None)

        def _result(self, *, success, **_k):
            return {"success": success, "response": " ".join(said)}

    async def say(text):
        said.append(text)
    turn = Turn()
    turn.voice = SimpleNamespace(say=say)
    out = await tb.VoiceTurn._refused(turn, vdb.DeepOutcome("refused", detail=rf.QUESTION, spoken=QUESTION))
    assert said == [QUESTION] and out == {"success": False, "response": QUESTION}
    source = __import__("inspect").getsource(tb)
    assert source.count('if outcome.status == "refused":') == 2      # a reflex step and a planned task alike
    assert '"refused"' in source[source.index("_UNSPOKEN = frozenset"):][:200]   # never narrated as progress


# -- a name is not looked for in what the user dictated, nor doubted when it is in front ----------

DICTATED = ("hey jarvis you remove live test one and just replace it with i love dogs i want you to keep live test "
            "wide and then add under that text i love dock dock docks it's okay")
STEP = {"app_name": "TextEdit", "goal": 'In the TextEdit document keep the line "live test one" and under it add the '
                                   'line "i love dogs" (it may read "i love dock dock docks").'}


def test_the_words_a_step_was_told_to_write_are_read_from_its_own_arguments():
    assert sn.dictated_in(STEP, {"app_name"}) == ["live test one", "i love dogs", "i love dock dock docks"]
    assert sn.dictated_in({"app_name": 'the "odd" app', "text": "it's the operator's 'quoted part' here"},
                          {"app_name"}) == ["quoted part"]
    assert sn.dictated_in({"goal": "type “hello there”"}) == ["hello there"]
    assert sn.dictated_in(None) == [] and sn.dictated_in({"n": 3}) == []


def test_dictated_words_are_never_a_misheard_name():
    assert sn.heard_as("TextEdit", DICTATED).heard == "text i love"            # as it was, live
    after = sn.heard_as("TextEdit", DICTATED, sn.dictated_in(STEP, {"app_name"}))
    assert "love" not in after.heard and "i" not in after.heard.split()
    # ...and a name the user DID mishear-say is still caught, dictation or not.
    assert sn.heard_as("Spotify", "close sporty fly", ["never mind"]).state == sn.ALIKE
    assert sn.heard_as("Notes", "open notes and write \"notes for monday\"", ["notes for monday"]).state == sn.SAID


def test_a_name_that_only_sounds_right_is_acted_on_when_it_is_the_app_in_front():
    assert sn.heard_as("TextEdit", HEARD).state == sn.ALIKE
    assert sn.unsaid("TextEdit", sn.APP, HEARD, front="TextEdit") == ""       # the user is looking at it
    assert sn.unsaid("TextEdit", sn.APP, HEARD, front="text edit") == ""
    asked = sn.unsaid("TextEdit", sn.APP, HEARD, front="Terminal")
    assert asked.startswith('I didn\'t do that: I heard "texas edit"')        # something else is in front: asked
    assert sn.unsaid("TextEdit", sn.APP, HEARD, front="") == asked            # nothing known: asked
    # Being in front settles an app, never a person a message would go to.
    assert sn.unsaid("Brandon", sn.PERSON, "message branded", front="Brandon") != ""


def test_the_step_check_uses_both(monkeypatch):
    # The name argument a contract declares is the only place a name is read from...
    assert agent_bindings.resolve_action("operate_app").contract.names == {"app_name": sn.APP}
    monkeypatch.setattr(sn, "in_front", lambda: "")
    asked = sn.unsaid_in_step("operate_app", STEP, DICTATED)
    assert "text i love" not in asked                                 # ...and never from what the step was told to write
    bare = dict(STEP, goal="keep the first line and add the second under it")      # nothing quoted: nothing dictated
    assert '"text i love"' in sn.unsaid_in_step("operate_app", bare, DICTATED)
    monkeypatch.setattr(sn, "in_front", lambda: "TextEdit")
    assert sn.unsaid_in_step("operate_app", STEP, DICTATED) == ""
    assert sn.unsaid_in_step("operate_app", {"app_name": "TextEdit", "goal": "write i love dogs"}, HEARD) == ""


def test_the_app_in_front_is_read_from_what_is_already_known(monkeypatch):
    from backend.core import desktop_watch

    class Watch:
        state = SimpleNamespace(app="TextEdit")

        def start(self):
            raise AssertionError("a check of a name started the desktop watch")
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: Watch())
    assert sn.in_front() == "TextEdit"
    Watch.state = None
    assert sn.in_front() == ""


# -- what an opened app is ready for is typed; the hands' step does not wait on a model's reading --

@pytest.mark.parametrize("state, proceed, first_action", [
    (ar.READY_WITH_WINDOW, True, "work_in_window"),
    (ar.READY_WITH_OPEN_PANEL, True, "press_new_document"),
    (ar.READY_WINDOWLESS, True, "make_new_document_or_window"),
    (ar.READY_MINIMIZED_OR_OTHER_SPACE, True, "bring_forward"),
    (ar.LAUNCHING, False, None), (ar.NOT_RUNNING, False, None), (ar.UNKNOWN, False, None),
])
def test_readiness_is_handed_on_as_typed_fields(state, proceed, first_action):
    got = ar.handoff(state)
    assert got["readiness_state"] == state and got["hands_can_proceed"] is proceed
    assert (got["available_local_actions"] or [None])[0] == first_action
    assert json.loads(json.dumps(got)) == got                         # plain data: it goes into a step's result


def test_an_opens_result_carries_them_and_its_words_do_not_read_as_a_blocker():
    assert ar.handoff("") == {}
    plain = desktop_open.OpenOutcome(True, "app", "Notes", "Notes", "open -a")
    assert plain.handoff() == {}
    panel = desktop_open.OpenOutcome(True, "app", "text edit", "TextEdit", "launch_services",
                                     readiness=ar.READY_WITH_OPEN_PANEL)
    assert panel.handoff() == {"readiness_state": ar.READY_WITH_OPEN_PANEL, "hands_can_proceed": True,
                               "available_local_actions": ["press_new_document", "choose_a_file", "cancel_dialog"]}
    for state in (ar.READY_WITH_OPEN_PANEL, ar.READY_WINDOWLESS):
        words = desktop_open.OpenOutcome(True, "app", "x", "TextEdit", "launch_services", readiness=state).describe()
        assert "it is ready" in words and "no document" not in words


def hooks_for(capability: str, *, only_if: str = "", after=("s1",)) -> Any:
    deep = vdb.DeepTask("open text edit and type live test one", decision=lane.LaneDecision(True, ""))
    deep.report.add(vdb.StepRecord(sid="s1", goal="Open TextEdit", capability="open_for_user", after=[],
                                   only_if="", args={}, retry_of=""))
    deep.report.add(vdb.StepRecord(sid="s2", goal="type live test one", capability=capability, after=list(after),
                                   only_if=only_if, args={}, retry_of=""))
    import time
    deep._deadline = time.monotonic() + 60.0
    return vdb._ChainHooks(deep, ["s1", "s2"], {}), deep.report.steps["s2"]


OPENED = {"success": True, "result": "Opened TextEdit; it is ready, at its Open dialog (New Document makes a document)",
          "opened": "TextEdit", **ar.handoff(ar.READY_WITH_OPEN_PANEL)}


def test_the_hands_declare_that_they_open_and_read_their_app_themselves():
    assert agent_bindings.opens_its_app("operate_app") is True
    assert agent_bindings.opens_its_app("open_for_user") is False
    assert agent_bindings.opens_its_app("send_email") is False and agent_bindings.opens_its_app("no_such") is False


@pytest.mark.parametrize("capability, only_if, parents, decided", [
    ("operate_app", "", {0: OPENED}, True),                                    # the live turn: no model asked
    ("operate_app", "", {0: dict(OPENED, readiness_state=ar.READY_WINDOWLESS)}, True),
    ("operate_app", "only if the document is empty", {0: OPENED}, False),      # its own condition: judged
    ("send_email", "", {0: OPENED}, False),                                    # not a step that works in the app
    ("operate_app", "", {0: {"success": True, "result": "Opened TextEdit"}}, False),          # untyped: judged
    ("operate_app", "", {0: dict(OPENED, hands_can_proceed=False)}, False),
    ("operate_app", "", {0: dict(OPENED, success=False)}, False),
    ("operate_app", "", {0: "Opened TextEdit"}, False),
    ("operate_app", "", {}, False),                                            # its parent ran in an earlier round
])
def test_the_hands_step_runs_on_typed_readiness_without_a_model_deciding(capability, only_if, parents, decided):
    hooks, rec = hooks_for(capability, only_if=only_if)
    assert hooks._ready_by_contract(rec, parents) is decided


def test_a_parent_from_an_earlier_round_is_not_decided_by_the_one_that_is_here():
    hooks, rec = hooks_for("operate_app", after=("s0", "s1"))        # s0's result is given in words, not typed
    assert hooks._ready_by_contract(rec, {1: OPENED}) is False
    hooks, rec = hooks_for("operate_app", after=("s1",))
    assert hooks._ready_by_contract(rec, {0: OPENED}) is True


async def test_no_decision_is_asked_when_the_contract_decides(monkeypatch):
    hooks, rec = hooks_for("operate_app")
    asked: List[str] = []

    async def decide(rec_, parents, given):
        asked.append(rec_.sid)
        return False, rec_.goal, "TextEdit is showing its Open dialog, so there is no document to type into yet."

    async def admitted(rec_, step, goal=None):
        return None
    monkeypatch.setattr(hooks._task, "decide", decide)
    monkeypatch.setattr(hooks, "_admit", admitted)
    goal = await hooks.before_step(1, {"goal": rec.goal, "capability": "operate_app"}, {0: OPENED})
    assert asked == [] and goal == "type live test one" and rec.status == vdb.RUNNING     # not skipped
    # A step the contract does not decide is still asked, and may still be skipped.
    hooks, rec = hooks_for("operate_app", only_if="only if the document is empty")
    monkeypatch.setattr(hooks._task, "decide", decide)
    monkeypatch.setattr(hooks, "_admit", admitted)
    with pytest.raises(rto_mod.StepNotRun):
        await hooks.before_step(1, {"goal": rec.goal, "capability": "operate_app"}, {0: OPENED})
    assert asked == ["s2"] and rec.status == vdb.SKIPPED


async def test_a_model_that_is_asked_is_given_the_readiness_as_a_fact(monkeypatch):
    deep = vdb.DeepTask("x", decision=lane.LaneDecision(True, ""))
    rec = vdb.StepRecord(sid="s2", goal="email the note", capability="send_email", after=["s1"], only_if="",
                         args={}, retry_of="")
    shown: List[str] = []

    async def stream(messages, tools, caller, **_k):
        shown.append(messages[1]["content"])
        call = SimpleNamespace(name=vdb.DECIDE_STEP, parsed_arguments=lambda: {"run": True, "goal": rec.goal})
        return "", SimpleNamespace(tool_calls=[call])
    monkeypatch.setattr(deep, "_stream", stream)
    run, _goal, _why = await deep.decide(rec, {"s1": OPENED}, {})
    assert run is True
    assert "s1: FACT -- the app is ready to be worked in (state ready_with_open_panel" in shown[0]
    assert "press_new_document" in shown[0] and "not a reason to skip" in shown[0]
    shown.clear()
    await deep.decide(rec, {"s1": {"success": True, "result": "3 events"}}, {})
    assert "FACT" not in shown[0]
