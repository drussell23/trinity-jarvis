"""One task inside one app, dispatched by the conversational brain's own
decision call (``backend.core.direct_dispatch``) with no planning call and no
judging call -- held, in code, to the effect it claimed; and a finished
step's own words said with no model in between (``backend.core.step_speech``).

Live, 2026-11-23: "bring TextEdit to the front" took 5.7 s, of which the
planner's call before the step and its call after it were about two; a typing
turn paid a judging call as well. Nothing here is trusted on the model's word:
the claim only ADMITS a task to the lane, and the hands stop -- before doing
it -- at any operation the causal ledger's policy classes as side-effecting.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core import app_hands as h  # noqa: E402
from backend.core import desktop_open  # noqa: E402
from backend.core import direct_dispatch as dd  # noqa: E402
from backend.core import intent_audit  # noqa: E402
from backend.core import step_speech as ss  # noqa: E402
from tests.core.test_app_hands import Actuator, Gate, brain_says, run  # noqa: E402
from tests.core.test_app_step_contract import FAIL, area, ask, field, window  # noqa: E402
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture

LOCAL = intent_audit.CHANGES_LOCAL


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    async def open_app(name):
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.05")
    for env in ("JARVIS_CONFIRM_EFFECTS", "JARVIS_DIRECT_APP_DISPATCH_ENABLED", "JARVIS_STEP_SPEECH_MAX_CHARS"):
        monkeypatch.delenv(env, raising=False)
    h.reset_for_tests()
    yield
    h.reset_for_tests()


def dispatch(**over) -> dd.DirectAppDispatch:
    return dd.DirectAppDispatch.parse({"say": "On it.", "app_name": "TextEdit", "goal": "type hello",
                                       "effect": LOCAL, "data_impact": intent_audit.IMPACT_NONE, **over})


def hands(views, *answers, goal="do it", app="textedit", **actuator):
    act = Actuator(views, **actuator)
    brain = brain_says(*answers)
    return run(act, Gate(), brain, app=app, goal=goal), act, brain


SEND = {"id": "e9", "kind": "button", "label": "Send", "can": ["press"], "role": "AXButton"}
PLAIN = {"id": "e8", "kind": "button", "label": "Bold", "can": ["press"], "role": "AXButton"}


# ================================================================== the typed dispatch
def test_a_dispatch_is_exactly_its_typed_shape():
    d = dispatch(goal="  type   hello ")
    assert (d.app_name, d.goal, d.effect, d.say) == ("TextEdit", "type hello", LOCAL, "On it.")
    for bad in ({"app_name": 3}, {"goal": ["x"]}, {"effect": None}, {"extra": "x"}):
        with pytest.raises(ValueError):
            dispatch(**bad)
    with pytest.raises(ValueError):
        dd.DirectAppDispatch.parse("type hello in TextEdit")


def test_a_task_that_changes_only_this_computer_or_only_reads_may_run():
    assert dispatch().problem("type hello in text edit") == ""
    assert dispatch(effect=intent_audit.READS, goal="read the title").problem("what is the title in text edit") == ""


@pytest.mark.parametrize("effect", [intent_audit.COMMUNICATES, intent_audit.DELETES, intent_audit.SPENDS,
                                    intent_audit.ACCOUNT_SECURITY, intent_audit.UNKNOWN, "", "harmless", "CHANGES_LOCAL"])
def test_a_task_claimed_to_be_anything_that_asks_or_anything_else_is_planned(effect):
    why = dispatch(effect=effect).problem("type hello")
    assert "judged and asked about first" in why


def test_what_may_run_follows_what_the_user_is_asked_about(monkeypatch):
    """The admitted effects are the audit's own vocabulary less what asks:
    an operator who is asked about local changes too gets no direct lane for them."""
    assert dd.admitted_effects() == [intent_audit.READS, intent_audit.CHANGES_LOCAL]
    monkeypatch.setenv("JARVIS_CONFIRM_EFFECTS", "changes_local,communicates")
    assert dd.admitted_effects() == [intent_audit.READS, intent_audit.DELETES, intent_audit.SPENDS,
                                     intent_audit.ACCOUNT_SECURITY]        # (the operator's own choice of what asks)
    assert "judged and asked about first" in dispatch().problem("type hello")


def test_a_dispatch_with_no_app_or_nothing_to_do_is_planned():
    assert dispatch(app_name=" ").problem("x") == "it names no app"
    assert dispatch(goal="").problem("x") == "it says nothing to do"


@pytest.mark.parametrize("goal, words", [
    ("write thanks and send it", "in messages write thanks"),         # the goal names it
    ("write thanks", "in messages write thanks and send it to Sam"),  # the user's words do
    ("Delete the draft", "get rid of that draft"),
    ("put it in the trash", "bin it"),
])
def test_a_task_that_names_something_sent_away_or_changed_for_good_is_planned_whatever_it_claims(goal, words):
    why = dispatch(goal=goal).problem(words)
    assert why.startswith("it names something that is judged first (")


def test_the_words_that_send_a_task_to_the_judged_path_are_the_policys_own():
    """The vocabulary is the causal ledger's (``vision_loop.effects``): the
    same one the hands' ceiling enforces operation by operation -- none of it
    is written in this module."""
    from backend.vision.causal_ledger import effects_policy

    words = effects_policy()["side_effect_words"]
    assert words and all(dd.names_a_side_effect(f"please {w} it") == w for w in words)
    assert dd.names_a_side_effect("type hello on a new page") == ""
    source = (REPO / "backend/core/direct_dispatch.py").read_text(encoding="utf-8")
    assert not any(f'"{w}"' in source for w in words)


def test_a_policy_that_cannot_be_read_plans_everything(monkeypatch):
    from backend.vision import causal_ledger

    def unread():
        raise ValueError("no policy")
    monkeypatch.setattr(causal_ledger, "effects_policy", unread)
    assert dd.names_a_side_effect("type hello") == "?"
    assert dispatch().problem("type hello").startswith("it names something that is judged first")
    monkeypatch.setattr(intent_audit, "confirm_effects", unread)
    assert "could not be read" in dispatch().problem("type hello")


def test_the_tool_is_static_names_every_effect_and_says_what_to_say_first():
    tool = dd.tool()
    assert tool == dd.tool() and tool["function"]["name"] == dd.TOOL
    params = tool["function"]["parameters"]
    assert list(params["properties"]) == ["say", "app_name", "goal", "effect", "data_impact"]
    assert params["properties"]["effect"]["enum"] == list(intent_audit.EFFECTS)
    assert params["properties"]["data_impact"]["enum"] == list(intent_audit.DATA_IMPACTS)
    assert sorted(params["required"]) == sorted(params["properties"])
    described = tool["function"]["description"]
    assert all(effect in described for effect in intent_audit.EFFECTS)          # prompt and schema in step
    assert all(impact in described for impact in intent_audit.DATA_IMPACTS)
    assert not any(ch.isdigit() for ch in described)
    from backend.core import agent_bindings
    apps = {"textedit", "notes", "safari", "messages", "chrome", "finder", "spotify", "whatsapp"}
    assert not apps & set(described.casefold().replace(",", " ").split()), "the tool names no app"
    assert agent_bindings.resolve_action(dd.CAPABILITY).contract is not None    # it runs a real capability


def test_the_lane_is_a_policy_switch_the_environment_can_override(monkeypatch):
    assert dd.enabled() is True
    monkeypatch.setenv("JARVIS_DIRECT_APP_DISPATCH_ENABLED", "false")
    assert dd.enabled() is False
    monkeypatch.delenv("JARVIS_DIRECT_APP_DISPATCH_ENABLED")
    from backend.core import policy_file

    def unread(name):
        raise OSError("no file")
    monkeypatch.setattr(policy_file, "section", unread)
    assert dd.enabled() is False                                                # unread: everything is planned


# ================================================================== the ceiling, in the context
def test_a_ceiling_holds_only_the_dispatched_capability_and_only_while_it_is_held():
    assert dd.current() is None and dd.ceiling_for(dd.CAPABILITY) == ""
    with dd.scope(LOCAL) as bound:
        assert dd.current() is bound and bound.held
        assert dd.ceiling_for(dd.CAPABILITY) == LOCAL and dd.ceiling_for("send_email") == ""
        bound.lift("it needs mail", ["type 'Body': done"])
        assert not bound.held and dd.ceiling_for(dd.CAPABILITY) == ""           # the planner's now: judged
        assert bound.escalated == "it needs mail" and bound.done == ["type 'Body': done"]
    assert dd.current() is None


def test_a_task_keeps_one_ledger_for_each_app_and_nothing_is_kept_outside_one():
    made: List[object] = []

    def make():
        made.append(object())
        return made[-1]
    assert dd.ledger_for("TextEdit", make) is not dd.ledger_for("TextEdit", make)   # outside a task: each its own
    with dd.scope(LOCAL) as bound:
        first = dd.ledger_for("TextEdit", make)
        assert dd.ledger_for("textedit", make) is first and dd.ledger_for("Notes", make) is not first
        bound.lift("planned")
        assert dd.ledger_for("TEXTEDIT", make) is first                         # kept across the hand-over


def test_the_ceiling_reaches_a_task_started_inside_it():
    async def inner():
        return dd.ceiling_for(dd.CAPABILITY)

    async def outer():
        with dd.scope(LOCAL):
            return await asyncio.gather(inner(), asyncio.ensure_future(inner()))
    assert asyncio.run(outer()) == [LOCAL, LOCAL]


# ================================================================== the hands under a ceiling
def test_under_a_ceiling_what_sends_is_not_pressed_and_the_task_asks_to_be_planned():
    views = [window(area("hi"), SEND)]
    with dd.scope(LOCAL):
        out, act, _ = hands(views, ask({"op": "press", "id": "e9"}, finish=True, summary="Sent it."))
    assert out.ended == h.NEEDS_PLAN and not out.ok
    assert act.acts() == []                                                     # nothing was pressed
    assert out.as_result()["needs_plan"] is True and "check with you first" in out.summary
    assert out.steps[-1].endswith("not done -- that is checked first")


def test_the_same_press_runs_when_the_task_was_planned_and_judged():
    out, act, _ = hands([window(area("hi"), SEND), window(area(""))],
                        ask({"op": "press", "id": "e9"}, finish=True, summary="Sent it."))
    assert out.ok and [c.get("op") for c in act.acts()] == ["press"]


@pytest.mark.parametrize("op", [{"op": "keys", "keys": "return"}, {"op": "keys", "keys": "cmd+s"},
                                {"op": "type", "id": "e1", "text": "hi\nthere", "mode": "append"},
                                {"op": "menu", "path": ["File", "Delete Note"]}])
def test_under_a_ceiling_every_operation_the_policy_calls_side_effecting_stops_the_task(op):
    with dd.scope(LOCAL):
        out, act, _ = hands([window(area("hi"))], ask(op, finish=True, summary="Done."))
    assert out.ended == h.NEEDS_PLAN and act.acts() == []


def test_under_a_ceiling_what_only_changes_this_computer_is_done_and_what_follows_it_is_not():
    """The reversible work is done and verified; the task stops at the first
    operation that is not, with that work kept."""
    views = [window(area(""), PLAIN, SEND), window(area("hello"), PLAIN, SEND)]
    with dd.scope(LOCAL) as bound:
        out, act, _ = hands(views, ask({"op": "type", "id": "e1", "text": "hello", "mode": "replace_all"},
                                       {"op": "press", "id": "e9"}, finish=True, summary="Sent hello."), reflect=True)
        ledger = bound.ledgers["textedit"]
    assert out.ended == h.NEEDS_PLAN
    assert [c.get("op") for c in act.acts()] == ["set"]                         # typed; Send never pressed
    assert [(s.intent, s.outcome) for s in ledger.steps] == [("type", "done"), ("press", "refused")]
    assert out.summary != "Sent hello."                                         # the pre-written summary does not stand


def test_a_local_task_finishes_under_a_ceiling_and_says_so_in_its_own_words():
    views = [window(area("")), window(area("hello"))]
    with dd.scope(LOCAL):
        out, act, _ = hands(views, ask({"op": "type", "id": "e1", "text": "hello", "mode": "replace_all"},
                                       finish=True, summary="I typed hello in the document."), reflect=True)
    assert out.ok
    assert ss.line(out.as_result()) == "I typed hello in the document."


def test_with_no_ledger_to_class_an_operation_a_ceiling_stops_at_the_first(monkeypatch):
    from backend.vision import causal_ledger

    def unread(*_a, **_k):
        raise ValueError("no policy")
    monkeypatch.setattr(causal_ledger, "CausalLedger", unread)
    with dd.scope(LOCAL):
        out, act, _ = hands([window(area(""), PLAIN)], ask({"op": "press", "id": "e8"}, finish=True, summary="Bold."))
    assert out.ended == h.NEEDS_PLAN and act.acts() == []


def test_the_hands_can_ask_for_the_planner_themselves():
    """A second app, or something this one cannot do: an ending of its own,
    for every hands run -- not a failure, and not a question."""
    out, act, _ = hands([window(area("draft"))],
                        ask({"op": "escalate_planner", "summary": "The address is in Contacts, not here."}))
    assert out.ended == h.NEEDS_PLAN and act.acts() == []
    result = out.as_result()
    assert result["needs_plan"] is True and result["success"] is False
    assert result["error"] == "The address is in Contacts, not here." and "addressed_to_user" not in result
    assert ss.of_result(result) is None                                         # nothing to say as done


def test_a_run_started_after_the_hand_over_is_told_what_was_done_and_does_not_type_it_again():
    """The causal ledger goes with the task: the planner's hands see what the
    first run did, and the same text into the same field is refused in code."""
    typed = {"op": "type", "id": "e1", "text": "hello", "mode": "replace_all"}
    with dd.scope(LOCAL) as bound:
        first, _, _ = hands([window(area(""), SEND), window(area("hello"), SEND)],
                            ask(typed, {"op": "press", "id": "e9"}, finish=True, summary="Sent."), reflect=True)
        assert first.ended == h.NEEDS_PLAN
        bound.lift(first.summary, first.steps)
        again, act, brain = hands([window(area("hello"), SEND), window(area("hello"), SEND), window(area(""))],
                                  ask(typed), ask({"op": "press", "id": "e9"}, finish=True, summary="Sent hello."))
    assert "Signals:" in brain.shown[0]
    assert "- done earlier for this request, never repeat: type" in brain.shown[0]
    assert "(5 characters)" in brain.shown[0] and "hello" not in brain.shown[0].split("Signals:")[1].split("WINDOW")[0]
    assert "not typed again: s1 already typed it for this request" in brain.shown[1]
    assert [c.get("op") for c in act.acts()] == ["press"]                       # Send, once, now that it is the planner's
    assert again.ok and again.summary == "Sent hello."


def test_outside_a_dispatched_task_a_run_carries_nothing():
    typed = {"op": "type", "id": "e1", "text": "hello", "mode": "replace_all"}
    hands([window(area("")), window(area("hello"))], ask(typed, finish=True, summary="ok"), reflect=True)
    out, act, brain = hands([window(area("")), window(area("hello"))], ask(typed, finish=True, summary="ok"),
                            reflect=True)
    assert out.ok and "done earlier" not in brain.shown[0] and len(act.acts()) == 1


# ================================================================== a step's own words
def result(text, *, ready=True, synthesis=False, success=True) -> Dict[str, Any]:
    return ss.attach({"success": success, "result": text}, text, is_user_ready=ready, requires_synthesis=synthesis)


def test_a_finished_steps_own_words_are_said_as_they_are():
    assert ss.line(result("I typed hello in the new document.")) == "I typed hello in the new document."
    assert ss.line(result("  TextEdit   is open.  ")) == "TextEdit is open."


def test_words_not_written_for_the_user_or_needing_other_results_worked_in_go_to_the_model():
    assert ss.line(result("3 rows matched", ready=False)) == ""
    assert ss.line(result("Opened it.", synthesis=True)) == ""
    assert ss.line(result("I couldn't open it.", success=False)) == ""
    assert ss.line({"success": True, "result": "Done."}) == ""                  # no contract: nothing is claimed
    assert ss.line(None) == "" and ss.line("Done.") == ""


@pytest.mark.parametrize("contract", [
    "Done.", {"spoken_summary": "Done."}, {"spoken_summary": "Done.", "is_user_ready": "yes", "requires_synthesis": False},
    {"spoken_summary": 3, "is_user_ready": True, "requires_synthesis": False},
    {"spoken_summary": "Done.", "is_user_ready": True, "requires_synthesis": None}])
def test_a_contract_that_is_not_exactly_its_three_typed_fields_claims_nothing(contract):
    assert ss.of_result({"success": True, ss.KEY: contract}) is None
    assert ss.line({"success": True, ss.KEY: contract}) == ""


@pytest.mark.parametrize("text", [
    '{"ok": true, "typed": 5}', "Typed [[secret:spoken_code:ABCDEFGHJKMNPQRSTVWXYZ2345]] into the field.",
    "Your code is [REDACTED].", "Done:\n- one\n- two", "Opened `notes.txt`", "<b>Done</b>", "a | b", "12345", "",
    "x" * 400, "C:\\Users\\example opened"])
def test_data_markup_placeholders_and_long_reports_are_never_said_as_they_are(text):
    assert ss.sayable(text) == "" and ss.line(result(text)) == ""


def test_a_line_the_one_scrub_would_change_is_not_said(monkeypatch):
    """A code the hands' brain copied into its summary instead of calling it
    "your code": the scrub takes it out, so the line is not said as it is."""
    assert ss.line(result("I typed your code 482913 into the field.")) == ""
    assert ss.line(result("I typed your code into the field.")) == "I typed your code into the field."
    from backend.core import voice_memory

    def broken(text, known=frozenset()):
        raise RuntimeError("no redactor")
    monkeypatch.setattr(voice_memory, "scrub", broken)
    assert ss.line(result("I typed your code into the field.")) == ""           # unchecked: not said


def test_how_long_a_line_said_as_it_is_may_be_is_a_setting(monkeypatch):
    line = "I opened the document and typed the heading."
    assert ss.sayable(line) == line
    monkeypatch.setenv("JARVIS_STEP_SPEECH_MAX_CHARS", "20")
    assert ss.sayable(line) == ""


def test_the_hands_claim_their_words_only_for_a_goal_that_ended_done():
    done = h.HandsOutcome(h.DONE, "TextEdit", "I typed hello.").as_result()
    assert ss.of_result(done) == ss.StepSpeechContract("I typed hello.", True, False)
    for ended in (h.FAILED, h.REFUSED, h.ASKED, h.NEEDS_SIGHT, h.NEEDS_PLAN, h.LIMIT):
        assert ss.of_result(h.HandsOutcome(ended, "TextEdit", "why").as_result()) is None


def test_only_a_report_of_one_finished_step_speaks_for_the_turn():
    """Several steps, or one that did not finish: there are results or
    failures to work in, and a model says how it went."""
    from backend.core import voice_deep_brain as vdb

    def report(*records):
        made = vdb.ChainReport()
        for record in records:
            made.add(record)
        return made

    def step(sid, status, line=""):
        return vdb.StepRecord(sid, "type hello", "operate_app", status=status, spoken_line=line)
    assert report(step("s1", vdb.DONE, "I typed hello.")).said_by_its_one_step() == "I typed hello."
    assert report().said_by_its_one_step() == ""
    assert report(step("s1", vdb.FAILED, "I typed hello.")).said_by_its_one_step() == ""
    assert report(step("s1", vdb.DONE, "I typed hello."), step("s2", vdb.FAILED)).said_by_its_one_step() == ""
    assert report(step("s1", vdb.DONE, "I typed hello."),
                  step("s2", vdb.DONE, "And saved it.")).said_by_its_one_step() == ""
    assert report(step("s1", vdb.DONE)).said_by_its_one_step() == ""               # no words of its own


# ================================================================== the gate and the orchestrator
ITEM = {"description": "type hello", "capability": "operate_app", "args": {"app_name": "TextEdit", "goal": "type hello"}}


def test_a_step_held_in_code_is_not_judged_by_the_model_and_its_names_are_still_checked(monkeypatch):
    from backend.core.agentic_safety_gate import AgenticSafetyGate

    judged: List[Any] = []
    named: List[Any] = []

    async def auditor(texts, goal=""):
        judged.append(list(texts))
        return []
    gate = AgenticSafetyGate(confirmation_timeout_s=1, auditor=auditor)
    monkeypatch.setattr(gate, "kill_switch_active", lambda: False)

    async def resolve_named(audit, plan):
        named.append([(s.index, s.tier) for s in audit.steps])
    monkeypatch.setattr(gate, "_resolve_named", resolve_named)
    audit = asyncio.run(gate.audit_plan([ITEM], "type hello in text edit", bound={0: LOCAL}))
    assert judged == []                                                         # no model call
    assert named == [[(0, "yellow")]]                                           # prepared as a step that changes something
    assert not audit.risky_steps and audit.steps[0].reason == "changes_local: held to it in code while it runs"
    audit = asyncio.run(gate.audit_plan([ITEM, ITEM], "x", bound={1: LOCAL}))   # only the step that is held
    assert len(judged) == 1 and len(judged[0]) == 1
    assert [s.tier for s in audit.steps] == ["red", "yellow"] and [s.index for s in audit.risky_steps] == [0]


def test_the_kill_switch_blocks_a_held_step_like_any_other(monkeypatch):
    from backend.core.agentic_safety_gate import AgenticSafetyGate

    async def auditor(texts, goal=""):
        return []
    gate = AgenticSafetyGate(confirmation_timeout_s=1, auditor=auditor)
    monkeypatch.setattr(gate, "kill_switch_active", lambda: True)

    async def resolve_named(audit, plan):
        return None
    monkeypatch.setattr(gate, "_resolve_named", resolve_named)
    assert asyncio.run(gate.audit_plan([ITEM], "x", bound={0: LOCAL})).is_blocked


def test_the_orchestrator_skips_the_judgement_only_while_the_task_is_held_to_what_never_asks(monkeypatch):
    from backend.core import headless_command, runtime_task_orchestrator as rto_mod
    from backend.core.agentic_safety_gate import PlanAudit

    calls: List[Dict[str, Any]] = []

    class FakeGate:
        async def audit_plan(self, items, goal="", **kw):
            calls.append(kw)
            return PlanAudit()

        async def confirm(self, audit, goal=""):
            return True
    monkeypatch.setattr(headless_command, "action_gate", lambda: FakeGate())
    rto = rto_mod.RuntimeTaskOrchestrator()
    steps = [{"id": "s1", "goal": "type hello", "capability": "operate_app",
              "args": {"app_name": "TextEdit", "goal": "type hello"}}]

    async def scenario():
        await rto._authorize(steps, "type hello in text edit")                  # planned: judged
        with dd.scope(LOCAL) as bound:
            await rto._authorize(steps, "type hello in text edit")              # dispatched: held, not judged
            bound.lift("it must be planned")
            await rto._authorize(steps, "type hello in text edit")              # the planner's again: judged
        with dd.scope(intent_audit.COMMUNICATES):
            await rto._authorize(steps, "send it")                              # a ceiling that asks holds nothing
    asyncio.run(scenario())
    assert calls == [{}, {"bound": {0: LOCAL}}, {}, {}]


def test_a_native_open_that_was_the_whole_request_claims_its_words_and_nothing_else_does(monkeypatch):
    import types

    from backend.core import runtime_task_orchestrator as rto_mod

    rto = rto_mod.RuntimeTaskOrchestrator()
    outcome = {"result": {"success": True, "result": "TextEdit is open and in front."}, "ok": True}

    async def open_then_see(goal, step, opened_box):
        opened_box.append(types.SimpleNamespace(ok=outcome["ok"], kind="app", app="TextEdit", target="TextEdit",
                                                resolved="TextEdit"))
        return dict(outcome["result"])
    monkeypatch.setattr(rto, "_open_then_see", open_then_see)
    whole = {"args": {"target_app": "TextEdit"}}
    done = asyncio.run(rto._dispatch_to_vision("open text edit", whole))
    assert ss.line(done) == "TextEdit is open and in front." and done["opened_app"] == "TextEdit"
    more = asyncio.run(rto._dispatch_to_vision("open text edit and find the bold button", {"args": {}}))
    assert ss.of_result(more) is None                                           # not a single open: a model says it
    outcome["result"] = {"success": False, "result": "TextEdit could not be opened."}
    assert ss.of_result(asyncio.run(rto._dispatch_to_vision("open text edit", whole))) is None
    outcome["result"], outcome["ok"] = {"success": True, "result": "Tried."}, False
    assert ss.of_result(asyncio.run(rto._dispatch_to_vision("open text edit", whole))) is None


# ================================================================== while the app opens
def test_the_goals_ledger_is_made_ready_off_the_loop_while_the_app_opens(monkeypatch):
    """What the first operation needs that does not depend on the window (the
    ledger's policy is a file read) is prepared alongside the open, on a
    worker thread -- the open is waiting on it here, so it can only finish
    if the two really run together."""
    import threading

    from backend.vision import causal_ledger

    made, ready, real = [], threading.Event(), causal_ledger.CausalLedger

    def ledger(*args, **kw):
        made.append(threading.current_thread() is threading.main_thread())
        ready.set()
        return real(*args, **kw)
    monkeypatch.setattr(causal_ledger, "CausalLedger", ledger)

    async def open_app(name):
        assert await asyncio.to_thread(ready.wait, 5), "the ledger was not being made while the app opened"
        return desktop_open.OpenOutcome(True, "app", name, "TextEdit", "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    out, act, _ = hands([window(area("")), window(area("hello"))],
                        ask({"op": "type", "id": "e1", "text": "hello", "mode": "replace_all"}, finish=True,
                            summary="Typed."), reflect=True, app="text edit")
    assert out.ok and made == [False]                                           # once, and never on the loop


def test_a_tasks_ledger_is_kept_under_the_name_the_app_resolved_to(monkeypatch):
    async def open_app(name):
        return desktop_open.OpenOutcome(True, "app", name, "TextEdit", "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    typed = {"op": "type", "id": "e1", "text": "hello", "mode": "replace_all"}
    with dd.scope(LOCAL) as bound:
        hands([window(area("")), window(area("hello"))], ask(typed, finish=True, summary="ok"), reflect=True,
              app="text edit")
        _, _, brain = hands([window(area("hello"))], FAIL, app="TextEdit")       # named another way: the same app
    assert list(bound.ledgers) == ["textedit"]
    assert "- done earlier for this request, never repeat: type" in brain.shown[0]


def test_an_app_that_does_not_open_ends_refused_with_nothing_done(monkeypatch):
    async def refuse(name):
        return desktop_open.OpenOutcome(False, "app", name, "", "open -a", error="no such application")
    monkeypatch.setattr(desktop_open, "open_app", refuse)
    out, act, _ = hands([window(area(""))], FAIL)
    assert out.ended == h.REFUSED and act.acts() == []
