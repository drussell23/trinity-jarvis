"""D-4.4: a doubtful hearing confirmed back before it changes the world.

Judged at the deep brain's per-step barrier on what the step WILL do (its
declared effect, post-arbiter), from the request's own hearing. The question
is a consent record answered first by the next words: short-lived,
content-hashed, owner-bound, used once, closed by unrelated speech.
"""
from __future__ import annotations

import asyncio
import time
import types
from typing import Any, Dict, List

import pytest

from backend.core import agent_bindings as ab
from backend.core import command_identity as ci
from backend.core import ghost_task, intent_audit, policy_file, refusal
from backend.core import voice_brain_lane as lane
from backend.voice import contextual_arbiter as ca
from backend.voice import hearing_confirm as hc
from backend.voice import second_hearing as sh

FOUND = {"enabled": True, "lifetime_s": 45.0, "compose_timeout_s": 1.0, "compose_max_tokens": 80,
         "max_question_chars": 200}
GOAL = "Set a reminder at 4:15 PM to call Sam"
ARGS = {"time": "16:15", "title": "call Sam"}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    ghost_task.reset_for_tests()
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(FOUND) if n == "asr_confirm"
                        else real(n, *a, **k))
    yield
    ghost_task.reset_for_tests()


def reading(changes=(("had", "set"),), ambiguous=()) -> ca.Reading:
    return ca.Reading("jarvis had a reminder", "jarvis set a reminder",
                      tuple(ca.Change(1, 1, o, n, "alternatives") for o, n in changes), 0.8, tuple(ambiguous))


def task_with(doubt) -> Any:
    return types.SimpleNamespace(hearing_doubt=doubt)


def decision(standing="verified_owner") -> Any:
    return types.SimpleNamespace(standing=standing)


def _composes(monkeypatch, answer: Any, seen: List[Any] = None) -> None:
    async def call(role, messages, *, caller_id, tools=None, max_tokens=None, temperature=None):
        if seen is not None:
            seen.append({"role": role, "messages": messages, "max_tokens": max_tokens})
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, float):
            await asyncio.sleep(answer)
        return (answer if isinstance(answer, str) else ""), types.SimpleNamespace(tool_calls=())
    monkeypatch.setattr(lane, "call", call)


def run(coro):
    return asyncio.run(coro)


# -- the doubt ---------------------------------------------------------------------------------

def test_a_reading_that_changed_or_left_words_unclear_is_doubt_and_a_clean_one_is_not():
    changed = hc.doubt_of(ci.Utterance(client="m", spoken=True, contextual_reading=reading()))
    assert changed.words == ("set",) and changed.reading == "jarvis set a reminder"
    unclear = hc.doubt_of(ci.Utterance(client="m", spoken=True, contextual_reading=reading((), ("it",))))
    assert unclear.words == ("it",)
    assert hc.doubt_of(ci.Utterance(client="m", spoken=True, contextual_reading=reading(()))) is None
    assert hc.doubt_of(ci.Utterance(client="m", spoken=True)) is None and hc.doubt_of(None) is None


def test_a_second_hearing_that_disagreed_with_no_reading_is_doubt():
    disagree = sh.Hearing("jarvis had a reminder", "jarvis set a reminder", "had", 0.3, 0.8)
    doubt = hc.doubt_of(ci.Utterance(client="m", spoken=True, second_hearing=disagree))
    assert doubt.words == ("had",) and doubt.reading == disagree.second            # the one that won
    agree = sh.Hearing("jarvis set a reminder", "jarvis set a reminder", "set", 0.4, 0.8)
    assert hc.doubt_of(ci.Utterance(client="m", spoken=True, second_hearing=agree)) is None
    lost = sh.Hearing("jarvis had a reminder", "jarvis sat a reminder", "had", 0.3, 0.1)
    assert hc.doubt_of(ci.Utterance(client="m", spoken=True, second_hearing=lost)).reading == lost.first


def test_an_unreadable_hearing_is_doubt():
    class Broken:
        @property
        def contextual_reading(self):
            raise RuntimeError("torn")
    assert hc.doubt_of(Broken()) == hc.Doubt((), "")


def test_acting_is_the_capabilitys_declared_effect(monkeypatch):
    effects = {"look": ab.EFFECT_NONE, "read_mail": ab.EFFECT_READS_PERSONAL, "send": ab.EFFECT_ACTS,
               "enrol": ab.EFFECT_ENROLLS}
    monkeypatch.setattr(ab, "effect_of", lambda c: effects[c])
    assert [hc.acts(c) for c in effects] == [False, False, True, True]
    assert hc.acts("look", requires_vision=True)                     # operating the screen acts
    monkeypatch.setattr(ab, "effect_of", lambda c: 1 / 0)
    assert hc.acts("anything")                                       # unknown acts


def test_the_digest_is_the_steps_exact_content():
    one = hc.digest("send", ARGS, GOAL)
    assert one == hc.digest("send", dict(reversed(list(ARGS.items()))), GOAL)   # argument order is not content
    assert len({one, hc.digest("send", dict(ARGS, time="16:50"), GOAL), hc.digest("call", ARGS, GOAL),
                hc.digest("send", ARGS, GOAL + " today")}) == 4


# -- the question ------------------------------------------------------------------------------

def test_a_composed_question_must_restate_every_number_and_name():
    good = "Set a reminder at 4:15 PM to call Sam?"
    assert hc.checked(good, GOAL, FOUND) == good
    assert hc.checked(good, GOAL, dict(FOUND, max_question_chars=len(good))) == good       # the policy's bound
    assert hc.checked(good, GOAL, dict(FOUND, max_question_chars=len(good) - 1)) == ""
    for bad in ("Set a reminder at 4:50 PM to call Sam?", "Set a reminder at 4:15 PM to call him?",
                "Set a reminder at 4:15 PM to call Sam.", "Shall I? Set it at 4:15 PM for Sam?", "",
                "Set a reminder at 4:15 PM to call Sam, " + "really " * 30 + "now?"):    # all there, too long
        assert hc.checked(bad, GOAL, FOUND) == "", bad


def test_the_fast_brain_composes_it_from_the_step_and_the_hearing(monkeypatch):
    seen: List[Any] = []
    _composes(monkeypatch, "Set a reminder at 4:15 PM to call Sam?", seen)
    doubt = hc.Doubt(("set",), "jarvis set a reminder")
    assert run(hc.compose(GOAL, "set_reminder", ARGS, doubt, FOUND)) == "Set a reminder at 4:15 PM to call Sam?"
    (asked,) = seen
    assert asked["role"] == lane.FAST and asked["max_tokens"] == 80 and asked["messages"][0]["content"] == hc.SYSTEM
    user = asked["messages"][1]["content"]
    assert GOAL in user and '"unsure_of": ["set"]' in user and "16:15" in user


@pytest.mark.parametrize("answer", ["Set a reminder at 4:50 PM?", lane.BrainFault("lane_off", "off"),
                                    RuntimeError("boom"), 5.0])
def test_a_question_that_does_not_hold_is_said_from_the_steps_goal(monkeypatch, answer):
    _composes(monkeypatch, answer)
    began = time.monotonic()
    question = run(hc.compose(GOAL, "set_reminder", ARGS, hc.Doubt(("set",), ""), FOUND))
    assert question == "Just to check, before I do it: Set a reminder at 4:15 PM to call Sam?"
    assert time.monotonic() - began < 3                              # bounded by compose_timeout_s


SECRET_GOAL = "Send Sam the code 482913 now"


def test_a_secret_in_the_step_is_never_asked_for_sent_or_said(monkeypatch):
    """The restate rule reads the goal AS IT MAY BE SAID: a redacted code is
    never required, never shown to the model, and never in the question --
    whichever question is said."""
    seen: List[Any] = []
    for answer in ("Send Sam the code 482913 now?", "", lane.BrainFault("lane_off", "off")):
        _composes(monkeypatch, answer, seen)
        question = run(hc.compose(SECRET_GOAL, "send", {"code": "482913", "to": "Sam"}, hc.Doubt((), ""), FOUND))
        assert "482913" not in question and "Sam" in question and question.endswith("?"), (answer, question)
    assert seen and all("482913" not in m["messages"][1]["content"] for m in seen)


def test_a_question_without_the_secret_is_said_as_composed(monkeypatch):
    """A redacted secret is never one to restate: the fast brain's question
    that leaves it out holds, rather than falling back to the goal."""
    _composes(monkeypatch, "Send Sam the code now?")
    assert run(hc.compose(SECRET_GOAL, "send", {"to": "Sam"}, hc.Doubt((), ""), FOUND)) == "Send Sam the code now?"


def test_a_secret_named_only_by_the_goal_is_not_shown_for_an_argument(monkeypatch):
    """The argument's own name does not call it a secret; the goal does."""
    seen: List[Any] = []
    _composes(monkeypatch, "", seen)
    run(hc.compose(SECRET_GOAL, "send", {"value": "482913", "to": "Sam"}, hc.Doubt((), ""), FOUND))
    assert "482913" not in seen[0]["messages"][1]["content"]


def test_a_secret_named_only_by_the_steps_arguments_is_not_said():
    """A goal that repeats an argument's secret without calling it one."""
    question = hc.checked("Type hunter2 into Safari?", "Type hunter2 into Safari", FOUND,
                          {"text": "hunter2", "password": "hunter2"})
    assert "hunter2" not in question


def test_a_goal_that_cannot_be_checked_for_secrets_is_not_asked_about(acting, monkeypatch):
    from backend.core import action_descriptor
    monkeypatch.setattr(action_descriptor, "scrubbed", lambda text, beside=(): action_descriptor.UNREADABLE)
    assert run(hc.compose(GOAL, "c", ARGS, hc.Doubt((), ""), FOUND)) == ""
    verdict = barrier(task_with(hc.Doubt(("set",), "")))
    assert (verdict.kind, verdict.refusal) == (hc.DECLINED, refusal.POLICY) and ghost_task.awaiting() == []


def test_a_goal_too_long_to_restate_is_cut_to_the_bound(monkeypatch):
    _composes(monkeypatch, "")
    question = run(hc.compose("x " * 200, "c", {}, hc.Doubt((), ""), dict(FOUND, max_question_chars=40)))
    assert len(question) <= 40 and question.endswith("?")


def test_a_stopped_turn_stops_the_composing(monkeypatch):
    from backend.core import command_cancel as cc
    _composes(monkeypatch, 5.0)
    cc.reset_cancellation_registry()

    async def go():
        with cc.cancel_scope("cmd-hc"):
            asyncio.get_running_loop().call_later(0.05, cc.cancel_command, "cmd-hc", "test")
            with pytest.raises(cc.CommandInterrupted):
                await hc.compose(GOAL, "c", ARGS, hc.Doubt((), ""), dict(FOUND, compose_timeout_s=5))
    run(go())


# -- the barrier -------------------------------------------------------------------------------

@pytest.fixture
def acting(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_NONE if c == "look" else ab.EFFECT_ACTS)
    _composes(monkeypatch, "Set a reminder at 4:15 PM to call Sam?")


def barrier(task, *, cap="set_reminder", args=ARGS, goal=GOAL, standing="verified_owner", effect_class="communicates",
            plan=()):
    return run(hc.barrier(task, hc.Step("s1", cap, args, goal, effect_class), decision(standing), plan=plan))


def grant(answer=ghost_task.GRANTED):
    (record,) = ghost_task.awaiting()
    record.state = answer
    return record


def test_a_sure_hearing_or_a_step_that_does_not_act_runs(acting):
    assert barrier(task_with(None)).kind == hc.PROCEED
    assert barrier(task_with(hc.Doubt(("set",), "")), cap="look").kind == hc.PROCEED
    assert ghost_task.awaiting() == []


def test_a_doubtful_acting_step_is_asked_as_a_short_lived_record(acting):
    task = task_with(hc.Doubt(("set",), "jarvis set a reminder"))
    verdict = barrier(task)
    assert verdict.kind == hc.ASK and verdict.question == "Set a reminder at 4:15 PM to call Sam?"
    (record,) = ghost_task.awaiting()
    assert (record.question, record.lifetime_s, record.owner, record.lapses_on_other) == (
        verdict.question, 45.0, "verified_owner", True)
    assert record.members == {"s1": hc.digest("set_reminder", ARGS, GOAL)} and record.step == "s1"


def test_a_yes_from_the_same_voice_for_the_same_step_runs_it_once(acting):
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)
    grant()
    assert barrier(task).kind == hc.PROCEED
    assert barrier(task).kind == hc.ASK                              # used once: asked again


def test_a_yes_for_a_step_changed_since_is_asked_again(acting):
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)
    grant()
    assert barrier(task, args=dict(ARGS, time="16:50")).kind == hc.ASK


def test_a_yes_from_a_voice_that_stands_otherwise_is_asked_again(acting):
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)
    grant()
    assert barrier(task, standing="uncertain_or_missing").kind == hc.ASK


def test_a_no_refuses_it_as_not_approved(acting):
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)
    grant(ghost_task.DENIED)
    verdict = barrier(task)
    assert (verdict.kind, verdict.said, verdict.refusal) == (hc.DECLINED, hc.DECLINED_SAID, refusal.NOT_APPROVED)


def test_a_question_left_unanswered_past_its_lifetime_is_asked_again_never_run(acting):
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)
    (record,) = ghost_task.awaiting()
    record.state = ghost_task.GRANTED
    record.asked_at -= 60
    record.state = ghost_task.AWAITING
    assert ghost_task.awaiting() == []                               # expired at 45 s
    assert barrier(task).kind == hc.ASK


def test_each_task_and_step_has_its_own_question(acting):
    one, two = task_with(hc.Doubt(("set",), "")), task_with(hc.Doubt(("set",), ""))
    barrier(one)
    barrier(two)
    assert len(ghost_task.awaiting()) == 2 and hc.key_of(one, "s1") != hc.key_of(two, "s1")


def test_switched_off_runs_and_an_unreadable_policy_refuses(acting, monkeypatch):
    task = task_with(hc.Doubt(("set",), ""))
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(FOUND, enabled=False))
    assert barrier(task).kind == hc.PROCEED
    for bad in ({}, dict(FOUND, lifetime_s=0), dict(FOUND, max_question_chars=0)):
        monkeypatch.setattr(policy_file, "section", lambda n, *a, b=bad, **k: dict(b))
        verdict = barrier(task)
        assert (verdict.kind, verdict.refusal, verdict.said) == (hc.DECLINED, refusal.POLICY, hc.UNCONFIRMABLE_SAID)


def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    assert hc.policy() is not None


# -- the consent record: a lapse on unrelated speech -------------------------------------------

def test_unrelated_speech_closes_a_confirm_back_but_not_a_window_question(acting, monkeypatch):
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)
    ghost_task._CONSENTS["s9::textedit"] = ghost_task.ConsentRecord("s9", "TextEdit", "Move it?", ghost_task.AWAITING)
    changed = run(ghost_task.record_replies("what's the weather", brain=Judge({"answer": "unclear"})))
    assert changed == [] and [r.app for r in ghost_task.awaiting()] == ["TextEdit"]
    assert barrier(task).kind == hc.ASK                              # never a yes


def test_a_hold_keeps_a_confirm_back_open(acting):
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)
    changed = run(ghost_task.record_replies("hold on a second",
                                            brain=Judge({"answer": "hold", "quote": "hold on a second"})))
    assert [r.state for r in changed] == [ghost_task.WAIT_HOLD] and len(ghost_task.awaiting()) == 1


def test_answer_at_uses_an_answer_once_and_reports_an_expired_question():
    ghost_task.ask("k", ghost_task.ConsentRecord("s1", "", "Q?", lifetime_s=1.0))
    assert ghost_task.answer_at("k").state == ghost_task.AWAITING and ghost_task.answer_at("k") is not None
    ghost_task._CONSENTS["k"].asked_at -= 5
    assert ghost_task.answer_at("k").state == ghost_task.EXPIRED and ghost_task.answer_at("k") is None
    ghost_task.ask("k", ghost_task.ConsentRecord("s1", "", "Q?", lifetime_s=1.0)).state = ghost_task.DENIED
    assert ghost_task.answer_at("k").state == ghost_task.DENIED and ghost_task.answer_at("k") is None


# -- the turn, end to end ----------------------------------------------------------------------

from tests.core.test_voice_two_brain import _pinned_marks, go, plan, step, turn, world  # noqa: E402,F401


def _doubtful(reading_=None) -> ci.Utterance:
    return ci.Utterance(client="page", audio=b"RIFF-doubt", spoken=True,
                        contextual_reading=reading_ if reading_ is not None else reading())


def _two_turns(world_, monkeypatch, reply: str, answer: Dict[str, Any], *, first=None):
    from tests.core.dw_stub import StubDW, call, say
    from tests.core.test_part5_pr4 import _no_audit
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    _no_audit(monkeypatch)
    monkeypatch.setattr(intent_audit, "_default_brain", Judge(answer))
    asked: List[str] = []

    async def compose(goal, capability, args, doubt, found):
        asked.append(goal)
        return "Send Sam the message running late?"
    monkeypatch.setattr(hc, "compose", compose)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "text Sam running late", "say": ""}))
            dw.script("plan", call("run_steps", plan(step("s1", "send Sam running late", "send_email"))))
            first_result, _ = await turn(world_, dw, "jarvis text sam running late",
                                         utterance=first if first is not None else _doubtful())
            ran_after_first = len(world_.agents.calls)
            said_after_first = list(world_.said)
            dw.script("turn", say("Sure."))
            dw.script("plan", say("Done: sent."))
            second, _ = await turn(world_, dw, reply, request_id="r2",
                                   utterance=ci.Utterance(client="page", audio=b"RIFF-reply", spoken=True))
            return first_result, ran_after_first, said_after_first, second
    return go(scenario), asked


def test_a_doubtful_send_waits_for_the_yes_then_runs(world, monkeypatch):
    (first, ran_first, said_first, _second), asked = _two_turns(
        world, monkeypatch, "yes", {"answer": "yes", "quote": "yes"})
    assert first["pending"] is True and ran_first == 0                # nothing sent on the doubt
    assert asked == ["send Sam running late"] and "Send Sam the message running late?" in said_first[-1]
    assert [c["capability"] for c in world.agents.calls] == ["send_email"]


def test_a_no_sends_nothing(world, monkeypatch):
    (_first, _ran, _said, _second), _asked = _two_turns(world, monkeypatch, "no", {"answer": "no", "quote": "no"})
    assert world.agents.calls == [] and hc.DECLINED_SAID in " ".join(world.said)


def test_unrelated_speech_sends_nothing_and_closes_the_question(world, monkeypatch):
    (_first, _ran, _said, _second), _asked = _two_turns(world, monkeypatch, "what's the weather",
                                                        {"answer": "unclear"})
    assert world.agents.calls == [] and ghost_task.awaiting() == []


def test_a_sure_request_sends_without_asking(world, monkeypatch):
    (first, ran_first, _said, _second), asked = _two_turns(
        world, monkeypatch, "thanks", {"answer": "unclear"},
        first=ci.Utterance(client="page", audio=b"RIFF-sure", spoken=True))
    assert asked == [] and ran_first == 1 and first.get("pending") is not True


def test_the_doubt_is_the_requests_own_never_the_resuming_turns():
    from backend.core import voice_deep_brain as vdb
    with ci.utterance_scope(_doubtful()):
        task = vdb.DeepTask("text Sam", decision=lane.LaneDecision(allowed=True, reason="test"))
    with ci.utterance_scope(ci.Utterance(client="page", spoken=True)):
        assert task.hearing_doubt == hc.Doubt(("set",), "jarvis set a reminder")


# -- a yes with too little clear speech (Step 1 item 2c) -------------------------------------------------

def test_a_yes_with_too_little_speech_never_grants_and_is_asked_for_a_longer_reply(acting):
    from backend.core.voice_gate import NOT_ENOUGH_SPEECH_CONFIRM
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)                                                   # asked of the owner
    grant()
    verdict = barrier(task, standing="insufficient_speech")         # a 0.3 s "yes", or the TV
    assert verdict.kind == hc.ASK and verdict.question.startswith(NOT_ENOUGH_SPEECH_CONFIRM)
    (record,) = ghost_task.awaiting()
    assert record.owner == "verified_owner"                         # still the question's voice
    grant()
    assert barrier(task).kind == hc.PROCEED                          # "yes, go ahead" from the owner


def test_too_little_speech_never_grants_even_a_question_asked_with_too_little(acting):
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task, standing="insufficient_speech")
    grant()
    assert barrier(task, standing="insufficient_speech").kind == hc.ASK
    assert hc.can_grant("verified_owner") and hc.can_grant("uncertain_or_missing")
    assert not hc.can_grant("insufficient_speech")


def test_a_question_asked_again_for_a_longer_reply_is_still_the_requests_hearing(acting, monkeypatch):
    told: List[Any] = []
    real = hc._outcome_of
    monkeypatch.setattr(hc, "_outcome_of", lambda doubt, owner: told.append(owner) or real(doubt, owner))
    task = task_with(hc.Doubt(("set",), ""))
    barrier(task)
    grant()
    barrier(task, standing="insufficient_speech")
    assert told == ["verified_owner", "verified_owner"]             # learned as the owner's hearing, never the TV's
