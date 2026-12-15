"""An interruption is merged into the work it interrupted: the task goes on
from where it stopped -- redirected by the user's new words, or simply carried
on after an acknowledgement -- instead of being planned again; the reply's
unsaid remainder is kept; and the two turns read as one piece of work in the
traces. Through the real transport (``tests.core.dw_stub``), like the rest of
the two-brain tests whose world this borrows."""
from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest

from backend.core import command_cancel as cc
from backend.core import command_identity as ci
from backend.core import tracing
from backend.core import turn_trace
from backend.core import voice_brain_lane as lane
from backend.core import voice_deep_brain as vdb
from backend.core.prompt_layout import marked_chars
from backend.core import voice_two_brain as tb
from tests.core.dw_stub import StubDW, call, say
from tests.core.test_voice_two_brain import (  # noqa: F401 -- fixtures and the turn helpers
    CAL, SPOKEN, _pinned_marks, chain_plan, go, ok, plan, step, turn, world,
)


def _tools(exchange) -> set:
    return {t["function"]["name"] for t in exchange.body.get("tools") or []}


def _whole(messages) -> None:
    """Every tool call in *messages* was answered (a provider refuses one that was not)."""
    asked = [c["id"] for m in messages if m.get("role") == "assistant" for c in m.get("tool_calls") or ()]
    answered = [m.get("tool_call_id") for m in messages if m.get("role") == "tool"]
    assert sorted(asked) == sorted(answered), (asked, answered)


async def _interrupted_mid_chain(world, dw, request_id="r9"):
    """CAL delegated and planned as a three-step chain, stopped while its first step runs."""
    gate = asyncio.Event()

    async def long_read(goal):
        gate.set()
        await asyncio.sleep(0.2)                  # a side effect in flight finishes
        return {"success": True, "result": "free at 3"}
    world.agents.on("check_calendar", long_read)
    dw.script("turn", call("delegate", {"task": CAL, "say": "Checking."}))
    dw.script("plan", call("run_steps", chain_plan()))
    task = asyncio.ensure_future(turn(world, dw, CAL, request_id=request_id))
    await gate.wait()
    cc.note_heard(request_id, "Check", unsaid="ing.", resay="Checking.")
    assert cc.cancel_command(request_id, cc.REASON_BARGE_IN) == cc.CancelOutcome.STOPPING
    return await task


# -- redirected by new words --------------------------------------------------------------------

def _unmarked(messages):
    """*messages* as words: a system prompt sent as text blocks (marked for a
    provider's cache) read back as the one text it is."""
    def text(content):
        if isinstance(content, list):
            return "".join(str(block.get("text") or "") for block in content)
        return content
    return [{**m, "content": text(m.get("content"))} for m in messages]


def test_an_interrupted_task_goes_on_changed_as_the_user_says_without_being_planned_again(world):
    async def scenario():
        async with StubDW() as dw:
            first, _ = await _interrupted_mid_chain(world, dw)
            note = tb.turn_memory().interrupted_note()
            assert note is not None and note.deep is not None and note.turn_id == "r9"
            dw.script("turn", call("amend_task", {"say": "Okay, four.", "change": "make it 4pm instead of 3"}))
            dw.script("plan", call("run_steps", plan(step("s4", "email Sam that I can meet at 4pm", "send_email"))),
                      say("I've emailed Sam for four o'clock."))
            second, voiced = await turn(world, dw, "no wait, make it four", request_id="r10")
            return first, second, voiced, dw
    first, second, voiced, dw = go(scenario)
    assert first["interrupted"] is True
    # The calendar was read ONCE: what was done is not done again.
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar", "send_email"]
    turn2 = dw.of("turn")[1]
    assert "amend_task" in _tools(turn2) and "amend_task" not in _tools(dw.of("turn")[0])
    assert 'not yet said when they spoke: "ing."' in turn2.system and "call amend_task" in turn2.system
    plans = dw.of("plan")
    before, after = plans[0].body["messages"], plans[-2].body["messages"]
    # The SAME planning conversation went on: its beginning is word for word
    # the first plan's, and the plan that ran with every step's outcome is in it.
    # (From its second use the system prompt's stable front is marked for the
    # provider's cache -- 4c9f8a673b -- so it is sent as text blocks: the same
    # words, cut where the cache point falls.)
    assert _unmarked(after[:len(before)]) == _unmarked(before)
    assert not marked_chars(before) and marked_chars(after)
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in after)
    delta = after[-1]
    assert delta["role"] == "user" and "The user interrupted." in delta["content"]
    assert 'they had heard: "Check"' in delta["content"] and 'Not yet said to them: "ing."' in delta["content"]
    assert 'They now say: "make it 4pm instead of 3"' in delta["content"]
    assert "s1" in delta["content"] and "s2" in delta["content"]              # where every step stands
    _whole(after)
    # ("Okay, four." says what is about to be done to someone else: held for the
    # step's own gate, as every such line is -- ``action_speech``.)
    assert second["success"] is True and voiced == "I've emailed Sam for four o'clock."
    assert second["actions"][0]["name"] == tb.DELEGATE and "changed by the user" in second["actions"][0]["arguments"]["task"]
    assert tb.turn_memory().interrupted_note() is None                         # it served exactly this turn


def test_new_words_about_something_else_are_a_new_task_and_the_old_one_is_let_go(world):
    async def scenario():
        async with StubDW() as dw:
            await _interrupted_mid_chain(world, dw)
            dw.script("turn", say("It is nine o'clock."))
            result, voiced = await turn(world, dw, "what time is it", request_id="r10")
            dw.script("turn", say("Sure."))
            await turn(world, dw, "thanks", request_id="r11")
            return result, voiced, dw
    result, voiced, dw = go(scenario)
    assert voiced == "It is nine o'clock." and result["success"] is True
    assert "amend_task" in _tools(dw.of("turn")[1]) and "amend_task" not in _tools(dw.of("turn")[2])
    assert len(dw.of("plan")) == 1                                             # nothing more was planned


# -- carried on after an acknowledgement ---------------------------------------------------------

def _acknowledging(stopped: str) -> ci.Utterance:
    return dataclasses.replace(SPOKEN, acknowledges=stopped)


def test_an_acknowledgement_that_stopped_a_task_lets_it_carry_on(world):
    async def scenario():
        async with StubDW() as dw:
            await _interrupted_mid_chain(world, dw)
            world.agents.on("send_email", ok("sent"))
            from tests.core.test_voice_two_brain import decide_as_given
            dw.script("decide", decide_as_given)
            dw.script("plan", call("run_steps", plan(
                step("s5", "email Sam that I can meet at 3pm", "send_email"))), say("I've emailed Sam."))
            result, voiced = await turn(world, dw, "uh-huh", utterance=_acknowledging("r9"), request_id="r10")
            return result, voiced, dw
    result, voiced, dw = go(scenario)
    assert len(dw.of("turn")) == 1                         # "uh-huh" was never put to the fast brain as a request
    delta = dw.of("plan")[-2].body["messages"][-1]["content"]
    assert "They only acknowledged" in delta and "They now say" not in delta
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar", "send_email"]
    assert voiced == "I've emailed Sam." and result["success"] is True


def test_an_acknowledgement_that_cut_a_written_reply_has_the_rest_said_with_no_model_call(world):
    async def scenario():
        async with StubDW() as dw:
            tb.turn_memory().note_interrupted("", "Your first meeting", [], unsaid="is at nine with Sam.",
                                              resay="Your first meeting is at nine with Sam.", turn_id="r1")
            result, voiced = await turn(world, dw, "yeah", utterance=_acknowledging("r1"), request_id="r2")
            return result, voiced, dw
    result, voiced, dw = go(scenario)
    assert dw.exchanges == []                              # written already: said as it was written
    assert world.said == ["Your first meeting is at nine with Sam."] and voiced == world.said[0]
    assert result["success"] is True and result["command_type"] == "CONVERSATION"


def test_a_reply_cut_while_it_was_being_written_is_finished_at_a_low_temperature(world, monkeypatch):
    async def scenario():
        async with StubDW() as dw:
            tb.turn_memory().note_interrupted("", "Once upon", [], unsaid="a time", resay="Once upon a time",
                                              turn_id="r1", complete=False)
            dw.script("progress", say("Once upon a time there was a fox."))
            result, voiced = await turn(world, dw, "mm-hmm", utterance=_acknowledging("r1"), request_id="r2")
            monkeypatch.setenv("JARVIS_VOICE_CONTINUATION_TEMPERATURE", "0.05")
            tb.turn_memory().note_interrupted("", "Once upon", [], unsaid="a time", resay="Once upon a time",
                                              turn_id="r3", complete=False)
            dw.script("progress", say("Once upon a time."))
            await turn(world, dw, "mm-hmm", utterance=_acknowledging("r3"), request_id="r4")
            return result, voiced, dw
    result, voiced, dw = go(scenario)
    first, second = dw.exchanges
    assert first.body["temperature"] == 0.2 and second.body["temperature"] == 0.05
    told = json.loads(first.body["messages"][1]["content"])
    assert told["they_heard"] == "Once upon" and told["you_had_written"] == "Once upon a time"
    assert not first.body.get("tools") and voiced == "Once upon a time there was a fox."
    # No other call carries a temperature: the model's own stands everywhere else.
    assert tb.continuation_temperature() == 0.05


def test_an_ordinary_call_sends_no_temperature(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("It is nine."))
            await turn(world, dw, "what time is it")
            return dw
    assert "temperature" not in go(scenario).of("turn")[0].body


def test_an_acknowledgement_of_something_else_or_of_nothing_is_just_a_turn(world):
    async def scenario():
        async with StubDW() as dw:
            tb.turn_memory().note_interrupted("", "Hello", [], unsaid="there", resay="Hello there", turn_id="r1")
            dw.script("turn", say("Yes?"), say("Yes?"))
            _, a = await turn(world, dw, "yeah", utterance=_acknowledging("r-other"), request_id="r2")
            _, b = await turn(world, dw, "yeah", utterance=_acknowledging("r1"), request_id="r3")   # note already used
            return a, b
    assert go(scenario) == ("Yes?", "Yes?")


# -- what a stop leaves behind --------------------------------------------------------------------

def test_a_stop_that_lands_after_a_later_turn_began_leaves_no_note(world):
    async def scenario():
        async with StubDW() as dw:
            gate = asyncio.Event()

            async def long_read(goal):
                gate.set()
                await asyncio.sleep(0.2)
                return {"success": True, "result": "free"}
            world.agents.on("check_calendar", long_read)
            dw.script("turn", call("delegate", {"task": CAL, "say": "Checking."}))
            dw.script("plan", call("run_steps", chain_plan()))
            task = asyncio.ensure_future(turn(world, dw, CAL, request_id="r9"))
            await gate.wait()
            cc.cancel_command("r9", cc.REASON_BARGE_IN)
            tb.turn_memory().turn_began()            # the user's next turn began while the step finished
            await task
    go(scenario)
    assert tb.turn_memory().interrupted is None


def test_a_call_cut_off_before_its_result_was_written_is_answered_with_what_its_steps_did():
    task = vdb.DeepTask("do two things", decision=lane.LaneDecision(True, "test"))
    task.report.add(vdb.StepRecord(sid="s1", goal="read the calendar", capability="check_calendar",
                                   status=vdb.DONE, ran_goal="read the calendar", result_text="free at 3"))
    task.report.add(vdb.StepRecord(sid="s2", goal="email Sam", capability="send_email", status=vdb.NOT_STARTED,
                                   detail="you interrupted"))
    task._messages = [
        {"role": "system", "content": "planner"}, {"role": "user", "content": "Request: do two things"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "run_steps", "arguments": json.dumps({"steps": [{"id": "s1"}, {"id": "s2"}]})}}]}]
    task.finished, task.answer, task.paused = True, "old", ("s2", "say it again")
    task.redirect("send it to Bob instead", heard="I have", unsaid="emailed Sam.", told=lambda: "new voice")
    _whole(task._messages)
    answer = task._messages[3]
    assert answer["role"] == "tool" and "free at 3" in answer["content"] and "INTERRUPTED" in answer["content"]
    assert 'They now say: "send it to Bob instead"' in task._messages[-1]["content"]
    assert (task.finished, task.answer, task.paused, task.fault) == (False, "", None, None)
    assert task.told() == "new voice" and task.begun
    task.redirect("and cc Ann")                               # twice: nothing is answered twice
    _whole(task._messages)
    assert not vdb.DeepTask("x", decision=lane.LaneDecision(True, "test")).begun


def test_a_task_that_never_began_planning_is_not_kept(world):
    memory = tb.TurnMemory()
    unbegun = vdb.DeepTask("x", decision=lane.LaneDecision(True, "test"))
    memory.note_interrupted("x", "heard", [], deep=unbegun, turn_id="r1")
    assert memory.interrupted_note().deep is None


# -- in the traces --------------------------------------------------------------------------------

@pytest.fixture
def traces(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    turn_trace.reset_for_tests()
    tracing.Tracer._reset_instance()
    yield tmp_path / "turn-traces.jsonl"
    turn_trace.reset_for_tests()
    tracing.Tracer._reset_instance()


def test_the_interruption_and_the_turn_that_goes_on_are_one_piece_of_work_in_the_traces(traces):
    async def scenario():
        async with turn_trace.turn("cmd-1", text="check my calendar") as first:
            turn_trace.interruption("cmd-1", kind="barge_in", heard="You have three", unsaid="meetings tomorrow.",
                                    word_index=2)
            turn_trace.interruption("cmd-1", kind="barge_in", heard="later", unsaid="ignored")   # once per turn
            first_context = first.span.context
        async with turn_trace.turn("cmd-2", text="make it four") as second:
            turn_trace.continues("cmd-1", how="redirected by the user's new words")
            link = second.span.links
        await asyncio.sleep(0.05)
        return first_context, link
    first_context, links = asyncio.run(scenario())
    one, two = (json.loads(line) for line in traces.read_text().splitlines())
    cut = one["interruption"]
    assert (cut["kind"], cut["heard_chars"], cut["unsaid_chars"], cut["word_index"]) == ("barge_in", 14, 18, 2)
    assert cut["heard_tail"] == "You have three" and cut["unsaid_head"] == "meetings tomorrow." and cut["at_ms"] >= 0
    assert "interruption" not in two and "continues" not in one
    assert two["continues"]["turn_id"] == "cmd-1" and two["continues"]["trace_id"] == first_context.trace_id
    [link] = links
    assert (link.trace_id, link.span_id) == (first_context.trace_id, first_context.span_id)
    assert link.attributes["relation"] == "continues"
    assert "stopped at" in turn_trace.summary(one) and "goes on from cmd-1" in turn_trace.summary(two)


def test_a_span_link_is_kept_once_and_serialised():
    tracer = tracing.Tracer()
    other = tracing.TraceContext.new_root("earlier")
    with tracer.start_span("later") as span:
        span.add_link(other, {"relation": "continues", "n": 1})
        span.add_link(other)
    assert span.to_dict()["links"] == [{"trace_id": other.trace_id, "span_id": other.span_id,
                                        "attributes": {"relation": "continues", "n": "1"}}]
    assert span.context.trace_id != other.trace_id


def test_outside_a_turn_nothing_is_recorded_and_nothing_raises(traces):
    turn_trace.interruption("nobody", kind="barge_in", heard="x", unsaid="y")
    turn_trace.continues("nobody", how="x")
    assert not traces.exists()
