"""Part 5 PR 4 (2026-11-16): a hold state in every confirmation, a judge with
a learned budget, and nothing said about an action before its gates decide.

The live exchange it answers (08:20): "move the TextEdit window to your
display and make a new TextEdit" -> "Moving TextEdit to my display ...
Moving TextEdit to Space 7 ... TextEdit is on your screen. Shall I move it?";
then "wait wait wait hold on jarvis" was planned as the move again, its
judgement ran out at a fixed 10 s, a code was asked for, "hold on" was told
the code twice, and it ran out into a refusal -- said as "Holding off,
nothing's moving. Moving the Untitled TextEdit window over now. I need your
go-ahead ...\""""
from __future__ import annotations

import asyncio
import time
import types
from typing import Any, Dict, List

import pytest

from backend.core import action_speech
from backend.core.action_speech import CLEARED, PENDING, WITHHELD, ActionSpeech
from tests.core.test_ghost_workspace_part4 import NOT_DIRECTED, _Brain, _consent_world  # noqa: F401
# world is a fixture; _pinned_marks (autouse) pins the voice gate's marks the turn tests are written for
from tests.core.test_voice_two_brain import _pinned_marks, go, on_it, plan, step, turn, world  # noqa: F401
from tests.core.dw_stub import StubDW, call, say


@pytest.fixture(autouse=True)
def _fresh():
    from backend.core import ghost_task, intent_audit, voice_two_brain as vtb
    ghost_task.reset_for_tests()
    vtb.reset_turn_memory()
    intent_audit._CLOCK = intent_audit.JudgeClock()
    yield
    ghost_task.reset_for_tests()
    vtb.reset_turn_memory()
    intent_audit._CLOCK = intent_audit.JudgeClock()


def _speech() -> "tuple[ActionSpeech, List[str]]":
    said: List[str] = []

    async def say_(text):
        said.append(text)
    return ActionSpeech(say_), said


# -- the speech gate ------------------------------------------------------------------------


def test_a_line_ahead_of_an_action_waits_for_its_gates():
    gate, said = _speech()

    async def go_():
        await gate.ahead("Moving it now.")
        assert said == [] and gate.state == PENDING
        await gate.cleared()
        assert said == ["Moving it now."]
        await gate.ahead("And the next one.")                       # cleared: at once
        assert said[-1] == "And the next one."
    asyncio.run(go_())


def test_an_ask_or_a_refusal_drops_what_was_said_ahead_and_what_comes_after():
    gate, said = _speech()

    async def go_():
        await gate.ahead("Moving TextEdit to my display.")
        gate.withhold("asking")
        await gate.ahead("Moving it over now.")
        assert gate.state == WITHHELD
        return said
    assert asyncio.run(go_()) == []
    assert gate.dropped == ["Moving TextEdit to my display.", "Moving it over now."]


def test_a_line_ahead_of_an_action_that_already_happened_is_stale():
    gate, said = _speech()

    async def go_():
        await gate.ahead("Sending it now.")
        gate.happened()
        assert gate.state == CLEARED and said == [] and gate.dropped == ["Sending it now."]
        gate.arm()                                                  # the next acting step
        await gate.ahead("Next.")
        assert said == [] and gate.state == PENDING
    asyncio.run(go_())


def test_outside_a_turn_the_gate_is_nothing():
    assert action_speech.current() is None and action_speech.state() == CLEARED

    async def go_():
        action_speech.withhold("x")
        action_speech.happened()
        action_speech.arm()
        await action_speech.cleared()
    asyncio.run(go_())                                               # no turn: no error, no effect


def test_the_narrator_says_intent_and_starts_only_once_cleared():
    from backend.core import voice_two_brain as tb

    gate, _ = _speech()

    class Voice:
        client = False
        reply = ""

    class Turn:
        voice = Voice()
        speech = gate
        # What the task is doing now, as the real turn keeps it.
        phase = ""
        note_phase = tb.VoiceTurn.note_phase
    n = tb._Narrator(Turn(), "t")
    n.observe("thinking", "I'll move the TextEdit window over")
    n.observe("step_started", "move TextEdit", key="s1")
    assert list(n._events) == []                                     # nothing decided yet: nothing said
    n.observe("step_done", "moved TextEdit", key="s1")
    assert list(n._events) == ["[step_done] moved TextEdit"]          # a fact is said whenever it is new
    asyncio.run(gate.cleared())
    n.observe("step_started", "write the note", key="s2")
    assert list(n._events)[-1] == "[step_started] write the note"


# -- the turn: the hand-over's "say" waits for the gates -------------------------------------

def _no_audit(monkeypatch):
    """The plan audit asks nothing (its own gate is tested below)."""
    from backend.core import runtime_task_orchestrator as rto_mod

    async def authorize(self, plan_steps, query):
        return rto_mod._Authorized([dict(s) for s in plan_steps])
    monkeypatch.setattr(rto_mod.RuntimeTaskOrchestrator, "_authorize", authorize)


def test_an_acting_step_that_asks_drops_the_move_announced_ahead(world, monkeypatch):
    _no_audit(monkeypatch)
    question = "TextEdit is on your screen. Shall I move it to my display while I work in it?"

    async def asks(goal):
        return {"success": False, "needs_consent": True, "question": question}
    world.agents.on("send_email", asks)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "move TextEdit", "say": "Moving TextEdit to my display."}))
            dw.script("plan", call("run_steps", plan(step("s1", "move TextEdit", "send_email"))))
            result, _ = await turn(world, dw, "move the text edit window to your display")
            return result
    result = go(scenario)
    assert result["pending"] is True
    assert "Moving TextEdit to my display." not in world.said           # never claimed, then asked
    assert world.said and question in world.said[-1]


def test_a_plan_that_only_reads_says_its_line_before_it_runs(world):
    order: List[str] = []

    async def reads(goal):
        order.append("ran")
        return {"success": True, "result": "free at 3"}
    world.agents.on("check_calendar", reads)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "calendar", "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("s1", "calendar", "check_calendar"))),
                      say("You're free at 3."))
            await turn(world, dw, "am I free at 3")
    go(scenario)
    # The request is acknowledged before the plan runs. Its own line was
    # cleared an instant after that acknowledgement: one of them is enough.
    assert world.heard_now == [on_it()] and world.said[-1] == "You're free at 3."
    assert "Checking." not in world.said


def test_an_acting_step_that_finished_first_does_not_say_it_is_starting(world, monkeypatch):
    _no_audit(monkeypatch)
    world.agents.on("send_email", lambda goal: _done("sent"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "email Sam", "say": "Sending it now."}))
            dw.script("plan", call("run_steps", plan(step("s1", "email Sam", "send_email"))), say("Sent to Sam."))
            await turn(world, dw, "email Sam")
    go(scenario)
    assert "Sending it now." not in world.said and world.said[-1] == "Sent to Sam."


async def _done(text):
    return {"success": True, "result": text}


def test_the_plan_audit_withholds_before_it_asks_for_approval(monkeypatch):
    from backend.core import headless_command, runtime_task_orchestrator as rto_mod

    gate, _ = _speech()
    seen: Dict[str, str] = {}

    class Gate:
        async def audit_plan(self, steps, query):
            return types.SimpleNamespace(is_blocked=False, blocking_reasons=[], messages=[], unresolved={},
                                         risky_steps=[types.SimpleNamespace(index=0, text="move TextEdit")])

        async def confirm(self, audit, query):
            seen["state"] = gate.state
            return False
    monkeypatch.setattr(headless_command, "action_gate", lambda: Gate())
    orchestrator = rto_mod.RuntimeTaskOrchestrator.__new__(rto_mod.RuntimeTaskOrchestrator)

    async def go_():
        await gate.ahead("Moving it now.")
        with action_speech.bound(gate):
            return await orchestrator._authorize(
                [{"goal": "move TextEdit", "capability": "operate_app"}], "move it")
    authorized = asyncio.run(go_())
    assert seen["state"] == WITHHELD and gate.dropped == ["Moving it now."]
    assert authorized.declined


def test_a_window_moved_with_consent_clears_what_was_said_ahead(monkeypatch):
    from backend.core import ghost_task

    _consent_world(monkeypatch)

    async def go_(words, brain):
        gate, said = _speech()
        await gate.ahead("Moving Notes to my display.")
        with action_speech.bound(gate):
            await ghost_task.run_in_background("Notes", "tidy", step_id="s1", words=words, audit_brain=brain)
        return gate, said
    gate, said = asyncio.run(go_("background my Notes window and tidy it",
                                 _Brain({"directs": True, "quote": "background my Notes window"})))
    assert said == ["Moving Notes to my display."] and gate.state == CLEARED
    gate, said = asyncio.run(go_("tidy my notes", _Brain(NOT_DIRECTED)))      # it must ask
    assert said == [] and gate.state == PENDING                   # nothing cleared it: never said


# -- WAIT_HOLD: the window's consent --------------------------------------------------------------

HOLD = {"answer": "hold", "quote": "hold on a second"}


def test_hold_on_keeps_the_question_open_and_begins_its_window_again(monkeypatch):
    from backend.core import ghost_task

    world_ = _consent_world(monkeypatch)
    asyncio.run(ghost_task.run_in_background("Preview", "export", step_id="s1", audit_brain=_Brain(NOT_DIRECTED)))
    monkeypatch.setenv("JARVIS_CONVERSATION_IDLE_S", "5")
    record = ghost_task.awaiting()[0]
    record.asked_at -= 4                                          # 1 s left of its window
    held = asyncio.run(ghost_task.record_replies("wait wait hold on a second", brain=_Brain(HOLD)))
    assert [r.state for r in held] == [ghost_task.WAIT_HOLD] and record.reply == "hold on a second"
    record.asked_at -= 10                                         # long past -- but held just now
    assert ghost_task.awaiting() == [record]
    early = asyncio.run(ghost_task.run_in_background("Preview", "export", step_id="s1",
                                                     audit_brain=_Brain(NOT_DIRECTED)))
    assert early.ended == ghost_task.REFUSED and "haven't answered" in early.summary
    assert world_.consents == [None]                                # held is not a yes: nothing moved
    granted = asyncio.run(ghost_task.record_replies("ok yes", brain=_Brain({"answer": "yes", "quote": "ok yes"})))
    assert [r.state for r in granted] == [ghost_task.GRANTED]


def test_a_hold_runs_out_with_the_conversations_window_from_the_hold(monkeypatch):
    from backend.core import ghost_task

    _consent_world(monkeypatch)
    asyncio.run(ghost_task.run_in_background("Preview", "export", step_id="s1", audit_brain=_Brain(NOT_DIRECTED)))
    asyncio.run(ghost_task.record_replies("hold on a second", brain=_Brain(HOLD)))
    monkeypatch.setenv("JARVIS_CONVERSATION_IDLE_S", "1")
    record = ghost_task._CONSENTS[ghost_task._consent_key("s1", "Preview")]
    record.asked_at -= 10
    record.held_at -= 5                                           # the later of the two: 5 s ago, past 1 s
    assert ghost_task.awaiting() == []


def test_a_hold_must_be_the_users_own_words():
    from backend.core import intent_audit

    async def go_():
        said = await intent_audit.consent_reply("Move it?", "hold on a second", brain=_Brain(HOLD))
        not_said = await intent_audit.consent_reply("Move it?", "what time is it",
                                                    brain=_Brain({"answer": "hold", "quote": "hold on"}))
        return said, not_said
    said, not_said = asyncio.run(go_())
    assert said.answer == intent_audit.HOLD and not_said.answer == intent_audit.UNCLEAR


def _paused_turn(text, monkeypatch, answer):
    from backend.core import ghost_task, intent_audit, voice_deep_brain as vdb, voice_two_brain as vtb

    task = vdb.DeepTask("move TextEdit", decision=vdb.lane.LaneDecision(allowed=True, reason="test"))
    ghost_task._CONSENTS["s1::textedit"] = ghost_task.ConsentRecord("s1", "TextEdit", "Shall I move it?",
                                                                    ghost_task.AWAITING)
    mem = vtb.turn_memory()
    mem.paused = (task, time.monotonic() - 30)
    monkeypatch.setattr(intent_audit, "_default_brain", _Brain(answer))
    the_turn = vtb.VoiceTurn(text)
    resumed: List[bool] = []

    async def work(*, resume):
        resumed.append(resume)
        return {"success": True}
    monkeypatch.setattr(the_turn, "_work", work)
    return the_turn, task, mem, resumed


def test_hold_on_is_answered_as_a_hold_never_planned_as_a_new_request(monkeypatch):
    from backend.core import voice_two_brain as vtb

    the_turn, task, mem, resumed = _paused_turn("wait wait wait hold on a second", monkeypatch, HOLD)
    before = mem.paused[1]
    result = asyncio.run(the_turn._answer_waiting(task))
    assert result["pending"] is True and resumed == []
    assert vtb._HOLD_SAID in the_turn.voice.reply
    assert mem.paused[0] is task and mem.paused[1] > before        # still waiting, from now


def test_a_yes_to_the_open_question_goes_on_with_the_task_without_a_brain_turn(monkeypatch):
    the_turn, task, mem, resumed = _paused_turn("yes go ahead", monkeypatch,
                                                {"answer": "yes", "quote": "yes go ahead"})
    asyncio.run(the_turn._answer_waiting(task))
    assert resumed == [True] and mem.paused is None and the_turn.deep is task


def test_words_that_do_not_answer_go_to_the_brains(monkeypatch):
    the_turn, task, mem, resumed = _paused_turn("what's the weather", monkeypatch, {"answer": "unclear"})
    assert asyncio.run(the_turn._answer_waiting(task)) is None and resumed == [] and mem.paused[0] is task


# -- WAIT_HOLD: the approval code ------------------------------------------------------------------


class _Surface:
    def __init__(self) -> None:
        self.said: List[str] = []

    def sink_for(self, _voice_id):
        async def deliver(text, _kind):
            self.said.append(text)
            return True                 # the voice took the line (``command_identity.VoiceSink``)
        return deliver


def _approval(monkeypatch, answers):
    from backend.core import intent_audit, voice_approval as va

    surface = _Surface()
    provider = va.VoiceApprovalProvider()
    monkeypatch.setattr(va.VoiceApprovalProvider, "_surface", staticmethod(lambda: surface))

    async def owner(_utterance, level=None):
        return None
    monkeypatch.setattr(va.VoiceApprovalProvider, "_owner_spoke", staticmethod(owner))

    async def shown(self, entry):
        return None
    monkeypatch.setattr(va.VoiceApprovalProvider, "_show", shown)
    monkeypatch.setattr(intent_audit, "_default_brain", _Brain(answers))
    return provider, surface


def _utterance():
    return types.SimpleNamespace(audio=b"RIFF", contaminated=False)


def test_hold_on_during_an_approval_begins_its_time_limit_again(monkeypatch):
    from backend.core.ouroboros.governance.approval_provider import ApprovalStatus

    provider, surface = _approval(monkeypatch, HOLD)
    context = types.SimpleNamespace(op_id="op-1", description="move TextEdit", intake_evidence_json="")

    async def go_():
        rid = await provider.request(context)
        waiting = asyncio.ensure_future(provider.await_decision(rid, 0.6))
        await asyncio.sleep(0.4)
        assert await provider.handle_turn(_utterance(), "hold on a second")
        await asyncio.sleep(0.4)                                      # past the first limit: still open
        assert not waiting.done()
        code = provider._requests[rid].code
        await provider.handle_turn(_utterance(), " ".join(code))
        return await waiting, provider._requests[rid]
    result, entry = asyncio.run(go_())
    assert result.status is ApprovalStatus.APPROVED and entry.holds == 1
    assert any("I'll wait" in line for line in surface.said)


def test_a_hold_never_outlasts_the_conversations_window(monkeypatch):
    from backend.core.ouroboros.governance.approval_provider import ApprovalStatus

    monkeypatch.setenv("JARVIS_CONVERSATION_IDLE_S", "1")
    provider, _ = _approval(monkeypatch, HOLD)
    context = types.SimpleNamespace(op_id="op-2", description="move TextEdit", intake_evidence_json="")

    async def go_():
        rid = await provider.request(context)
        waiting = asyncio.ensure_future(provider.await_decision(rid, 0.8))
        await asyncio.sleep(0.5)
        await provider.handle_turn(_utterance(), "hold on a second")   # wants 0.8 s more; 0.5 s are left
        started = time.monotonic()
        result = await waiting
        return result, time.monotonic() - started
    result, waited = asyncio.run(go_())
    assert result.status is ApprovalStatus.EXPIRED and waited < 0.75


def test_words_that_are_not_a_hold_are_told_the_code_as_before(monkeypatch):
    provider, surface = _approval(monkeypatch, {"answer": "unclear"})
    context = types.SimpleNamespace(op_id="op-3", description="move TextEdit", intake_evidence_json="")

    async def go_():
        rid = await provider.request(context)
        waiting = asyncio.ensure_future(provider.await_decision(rid, 0.5))
        await asyncio.sleep(0.1)
        await provider.handle_turn(_utterance(), "what was that")
        await waiting
        return provider._requests[rid]
    entry = asyncio.run(go_())
    assert entry.holds == 0 and any(line.startswith("To approve, say the code") for line in surface.said)


# -- the judge's budget --------------------------------------------------------------------------------


def test_the_judge_budget_is_the_ceiling_until_it_has_evidence_then_its_envelope(monkeypatch):
    from backend.core import intent_audit

    monkeypatch.delenv("JARVIS_INTENT_AUDIT_TIMEOUT_S", raising=False)
    monkeypatch.setenv("JARVIS_INTENT_AUDIT_TIMEOUT_MAX_S", "10")
    monkeypatch.setattr(intent_audit, "_brain_floor_s", lambda: 0.5)
    clock = intent_audit.JudgeClock()
    assert clock.budget_s() == 10.0                                    # no evidence: the ceiling
    for seconds in (1.0, 1.2, 0.9, 1.1, 1.0, 1.3):
        clock.observe(seconds)
    learned = clock.budget_s()
    assert 0.5 <= learned < 10.0                                       # tight: the judge's own envelope
    twin = intent_audit.JudgeClock()
    for seconds in (1.0, 1.2, 0.9, 1.1, 1.0, 1.3):
        twin.observe(seconds)
    assert twin.budget_s() == learned                                  # deterministic
    for _ in range(4):
        clock.observe(learned * 3)                                     # it ran out: counted at its budget
    assert clock.budget_s() > learned
    monkeypatch.setenv("JARVIS_INTENT_AUDIT_TIMEOUT_S", "2.5")
    assert clock.budget_s() == 2.5                                     # the operator's fixed budget wins


def test_a_judgement_that_runs_out_fails_closed_within_its_budget(monkeypatch):
    from backend.core import intent_audit

    monkeypatch.setenv("JARVIS_INTENT_AUDIT_TIMEOUT_S", "0.2")

    async def slow(messages, tools):
        await asyncio.sleep(5)

    async def go_():
        started = time.monotonic()
        verdicts = await intent_audit.audit(["move the TextEdit window"], words="move it", brain=slow)
        return verdicts, time.monotonic() - started
    verdicts, took = asyncio.run(go_())
    assert took < 1.0 and verdicts[0].effect == intent_audit.UNKNOWN and verdicts[0].needs_confirmation
    assert "0.2s" in verdicts[0].reason


# -- each gate decision, when a step that only reads comes after ------------------------------------
# A step that reads clears the turn: whatever was still held would be said then.
# So every decision that makes a held line untrue must have dropped it first.

def _then_read(world, monkeypatch, first):
    _no_audit(monkeypatch)
    world.agents.on("send_email", first).on("check_calendar", lambda goal: _done("free at 3"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "email Sam then check", "say": "Sending it now."}))
            # The read comes in the planner's next round, after it has seen how
            # the email went: nothing of the first round can block it.
            dw.script("plan", call("run_steps", plan(step("s1", "email Sam", "send_email"))),
                      call("run_steps", plan(step("s2", "calendar", "check_calendar"))),
                      say("That's done."))
            dw.script("summary", say("That's done."))
            await turn(world, dw, "email Sam then check my calendar")
    go(scenario)
    assert [c["capability"] for c in world.agents.calls][-1] == "check_calendar"   # the read ran: it cleared
    assert "Sending it now." not in world.said


def test_a_line_held_for_a_step_that_already_acted_is_not_said_by_a_later_read(world, monkeypatch):
    _then_read(world, monkeypatch, lambda goal: _done("sent"))


def test_a_line_held_for_a_step_that_failed_is_not_said_by_a_later_read(world, monkeypatch):
    async def fails(goal):
        return {"success": False, "error": "Mail is not set up"}
    _then_read(world, monkeypatch, fails)


def test_a_line_held_for_a_refused_step_is_not_said_by_a_later_read(world, monkeypatch):
    """The voice gate refuses the step that acts (and passes the read)."""
    from backend.core import voice_gate as vg

    acting = vg.requirement_for_capability("send_email")

    class Gate:
        async def admit(self, requirement, **_k):
            refused = requirement.level == acting.level
            return vg.GateDecision(level=requirement.level, mode=vg.MODE_ENFORCE,
                                   outcome=vg.OUTCOME_REFUSE if refused else vg.OUTCOME_PASS,
                                   reason="not the owner" if refused else "ok",
                                   spoken="That didn't sound like you." if refused else "")
    monkeypatch.setattr(vg, "get_voice_gate", lambda: Gate())
    assert vg.requirement_for_capability("check_calendar").level != acting.level
    _then_read(world, monkeypatch, lambda goal: _done("sent"))
    assert not [c for c in world.agents.calls if c["capability"] == "send_email"]     # refused, never ran


def test_a_step_that_acts_is_not_narrated_as_starting_after_a_read_cleared_the_turn(world, monkeypatch):
    _no_audit(monkeypatch)
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_INTERVAL_S", "0.2")

    async def slow(goal):
        await asyncio.sleep(0.5)
        return {"success": True, "result": goal}
    world.agents.on("check_calendar", slow).on("send_email", slow)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "check then email", "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("a", "calendar", "check_calendar"),
                                                     step("b", "email Sam", "send_email", after=["a"]))),
                      say("Done."))
            dw.script("decide", call("decide_step", {"run": True, "reason": "ok", "goal": "email Sam"}))
            for _ in range(10):
                dw.script("progress", say("Working."))
            await turn(world, dw, "check my calendar then email Sam")
            return dw
    dw = go(scenario)
    digests = "\n".join(e.body["messages"][1]["content"] for e in dw.of("progress"))
    assert "[step_started] calendar" in digests                    # a read, cleared: said as it starts
    assert "[step_started] email Sam" not in digests               # an act: not until its gates pass
    assert world.heard_now == [on_it()] and "Checking." not in world.said


def test_the_turn_answers_an_open_question_before_any_brain_reads_it(monkeypatch):
    the_turn, task, mem, resumed = _paused_turn("hold on a second", monkeypatch, HOLD)

    async def no_brain(*a, **k):
        raise AssertionError("the fast brain was asked")
    monkeypatch.setattr(the_turn.voice, "stream", no_brain)
    result = asyncio.run(the_turn._converse(""))
    assert result["pending"] is True and resumed == []


def test_a_judgement_that_runs_out_is_learned_at_its_budget(monkeypatch):
    from backend.core import intent_audit

    monkeypatch.setenv("JARVIS_INTENT_AUDIT_TIMEOUT_S", "0.1")
    seen: List[float] = []
    monkeypatch.setattr(intent_audit._CLOCK, "observe", seen.append)

    async def slow(messages, tools):
        await asyncio.sleep(2)

    async def quick(messages, tools):
        return types.SimpleNamespace(tool_calls=[])
    asyncio.run(intent_audit.consent_reply("Move it?", "yes", brain=slow))
    asyncio.run(intent_audit.consent_reply("Move it?", "yes", brain=quick))
    assert seen[0] == 0.1 and 0.0 <= seen[1] < 0.1               # ran out: its budget; answered: its time


def test_a_hold_judged_after_the_prompt_ran_out_does_not_say_it_will_wait(monkeypatch):
    from backend.core import intent_audit
    from backend.core.ouroboros.governance.approval_provider import ApprovalStatus

    provider, surface = _approval(monkeypatch, HOLD)
    slow_hold = _Brain(HOLD)

    async def late(messages, tools):
        await asyncio.sleep(0.4)                                        # judged past the prompt's limit
        return await slow_hold(messages, tools)
    monkeypatch.setattr(intent_audit, "_default_brain", late)
    context = types.SimpleNamespace(op_id="op-4", description="move TextEdit", intake_evidence_json="")

    async def go_():
        rid = await provider.request(context)
        waiting = asyncio.ensure_future(provider.await_decision(rid, 0.2))
        await asyncio.sleep(0.05)
        await provider.handle_turn(_utterance(), "hold on a second")
        return await waiting
    assert asyncio.run(go_()).status is ApprovalStatus.EXPIRED
    assert not any("I'll wait" in line for line in surface.said)
    assert surface.said[-1] == "No answer, so I haven't done it."   # nothing asked again after it closed
