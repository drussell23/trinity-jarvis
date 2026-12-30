"""While JARVIS works on a task, it speaks only into silence, and words said
meanwhile are judged against the task (backend/core/voice_two_brain.py).

2026-11-17 08:16, "tell me about the weather in my day": three progress lines
in a row -- "I'm now pulling...", "I'm now combining it...", "I'm reading..."
-- and "yeah that sounds good", said meanwhile, was planned as "a reply with
no prior context" and answered over the task.
"""

from __future__ import annotations

import asyncio
import time
import types
from typing import Any, List

import pytest

from backend.core import command_identity as ci
from backend.core import intent_audit as ia
from backend.core import voice_activity
from backend.core import voice_two_brain as tb
from backend.core.action_speech import CLEARED


# ------------------------------------------------------------ mutual silence (voice_activity)
def test_nobody_is_quiet_while_the_user_or_jarvis_speaks():
    voice_activity.note(voice_activity.HEARING, "so the")
    assert voice_activity.quiet_since() is None
    voice_activity.note(voice_activity.SPEAKING)
    assert voice_activity.quiet_since() is None


def test_quiet_runs_from_when_the_last_speaker_stopped():
    voice_activity.note(voice_activity.SPEAKING)
    time.sleep(0.2)                                          # a line playing for a while
    stopped = time.monotonic()
    voice_activity.note(voice_activity.THINKING)
    since = voice_activity.quiet_since()
    assert since is not None and abs(since - stopped) < 0.05  # from its end, not its start
    voice_activity.note(voice_activity.IDLE)
    assert voice_activity.quiet_since() == since            # still quiet since then


def test_a_surface_that_never_spoke_has_always_been_quiet():
    assert voice_activity.quiet_since() == 0.0


def test_a_stale_speaker_is_not_audible(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ACTIVITY_STALE_S", "0.01")
    voice_activity.note(voice_activity.HEARING)
    time.sleep(0.05)
    assert voice_activity.quiet_since() is not None


# ------------------------------------------------------------ the narrator's silence
def test_each_line_needs_a_longer_silence_up_to_the_ceiling(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_INTERVAL_S", "4")
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_BACKOFF", "2")
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_MAX_SILENCE_S", "20")
    assert [tb.progress_silence_s(n) for n in range(5)] == [4, 8, 16, 20, 20]


def test_the_backoff_never_shortens_and_the_ceiling_never_undercuts_the_first(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_INTERVAL_S", "5")
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_BACKOFF", "0.5")            # below 1: not a valid backoff
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_MAX_SILENCE_S", "1")
    assert tb.progress_backoff() == tb._PROGRESS_BACKOFF >= 1.0 and tb.progress_max_silence_s() == 5.0
    assert tb.progress_silence_s(3) == 5.0


class _Voice:
    client = True

    def __init__(self) -> None:
        self.said: List[str] = []
        self.at: List[float] = []

    @property
    def heard(self) -> str:
        return " ".join(self.said)

    async def stream(self, chunks, source):
        text = "".join([c async for c in chunks if c])
        if text:
            self.said.append(text)
            self.at.append(time.monotonic())
        return text


class _Turn:
    """What the narrator reads of its turn."""

    def __init__(self, lines=("Your calendar is in.",), write_s: float = 0.0) -> None:
        self.voice = _Voice()
        self.speech = types.SimpleNamespace(state=CLEARED)
        self.phase = ""
        self.asked: List[Any] = []
        self._lines = list(lines)
        self._write_s = write_s

    def note_phase(self, kind, text):
        self.phase = f"{kind}: {text}"

    async def fast_text(self, messages, caller, **kwargs):
        self.asked.append(messages)
        if self._write_s:
            await asyncio.sleep(self._write_s)
        yield self._lines.pop(0) if self._lines else ""


def _quick(monkeypatch, first="0.15", backoff="2", ceiling="5"):
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_INTERVAL_S", first)
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_BACKOFF", backoff)
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_MAX_SILENCE_S", ceiling)


def test_a_line_waits_while_the_user_is_speaking_and_is_said_once_they_stop(monkeypatch):
    _quick(monkeypatch)
    turn = _Turn()

    async def scenario():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        voice_activity.note(voice_activity.HEARING, "yeah that")
        narrator.observe("step_done", "calendar read", "s1")
        await asyncio.sleep(0.5)
        held = list(turn.voice.said)
        voice_activity.note(voice_activity.IDLE)
        await asyncio.sleep(0.4)
        await narrator.stop()
        return held
    held = asyncio.run(scenario())
    assert held == [] and turn.voice.said == ["Your calendar is in."]


def test_jarviss_own_voice_holds_a_line_too(monkeypatch):
    _quick(monkeypatch)
    turn = _Turn()

    async def scenario():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        voice_activity.note(voice_activity.SPEAKING)            # another line of JARVIS's is playing
        narrator.observe("step_done", "calendar read", "s1")
        await asyncio.sleep(0.5)
        held = list(turn.voice.said)
        voice_activity.note(voice_activity.THINKING)
        await asyncio.sleep(0.4)
        await narrator.stop()
        return held
    held = asyncio.run(scenario())
    assert held == [] and len(turn.voice.said) == 1


def test_each_further_line_waits_longer(monkeypatch):
    _quick(monkeypatch, first="0.1", backoff="4", ceiling="5")
    turn = _Turn(lines=["One.", "Two."])

    async def scenario():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        narrator.observe("step_done", "calendar read", "s1")
        await asyncio.sleep(0.25)
        narrator.observe("step_done", "forecast read", "s2")
        await asyncio.sleep(0.9)
        await narrator.stop()
    asyncio.run(scenario())
    assert turn.voice.said == ["One.", "Two."]
    assert turn.voice.at[1] - turn.voice.at[0] >= 0.4 * 0.95          # 0.1 x 4 after the first line


def test_the_ceiling_bounds_the_silence(monkeypatch):
    _quick(monkeypatch, first="0.1", backoff="100", ceiling="0.3")
    turn = _Turn(lines=["One.", "Two."])

    async def scenario():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        narrator.observe("step_done", "calendar read", "s1")
        await asyncio.sleep(0.2)
        narrator.observe("step_done", "forecast read", "s2")
        await asyncio.sleep(0.6)
        await narrator.stop()
    asyncio.run(scenario())
    assert turn.voice.said == ["One.", "Two."] and turn.voice.at[1] - turn.voice.at[0] < 0.55


def test_a_line_that_says_nothing_does_not_lengthen_the_next_silence(monkeypatch):
    _quick(monkeypatch, first="0.1", backoff="50", ceiling="20")
    turn = _Turn(lines=["", "Two."])

    async def scenario():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        narrator.observe("step_done", "calendar read", "s1")
        await asyncio.sleep(0.25)
        narrator.observe("step_done", "forecast read", "s2")
        await asyncio.sleep(0.4)
        await narrator.stop()
        return narrator.lines
    assert asyncio.run(scenario()) == 1 and turn.voice.said == ["Two."]


def test_a_line_is_written_from_what_the_user_heard(monkeypatch):
    _quick(monkeypatch, first="0.1")
    turn = _Turn(lines=["One.", "Two."])
    turn.voice.said.append("Looking that up.")

    async def scenario():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        narrator.observe("step_done", "calendar read", "s1")
        await asyncio.sleep(0.3)
        await narrator.stop()
    asyncio.run(scenario())
    assert "Already told the user: Looking that up." in turn.asked[0][1]["content"]


# ------------------------------------------------------------ the gate
def test_a_line_still_being_written_when_the_answer_is_ready_is_never_said(monkeypatch):
    _quick(monkeypatch, first="0.1")
    turn = _Turn(write_s=5.0)

    async def scenario():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        narrator.observe("step_done", "calendar read", "s1")
        await asyncio.sleep(0.2)                                  # it is writing now
        began = time.monotonic()
        await narrator.stop()                                     # the answer is ready
        return time.monotonic() - began
    took = asyncio.run(scenario())
    assert turn.asked and turn.voice.said == [] and took < 1.0


def test_a_line_waiting_for_its_silence_is_withdrawn_by_the_gate(monkeypatch):
    _quick(monkeypatch, first="30")
    turn = _Turn()

    async def scenario():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        narrator.observe("step_done", "calendar read", "s1")
        began = time.monotonic()
        await narrator.stop()
        return time.monotonic() - began
    assert asyncio.run(scenario()) < 1.0 and turn.asked == [] and turn.voice.said == []


# ------------------------------------------------------------ one ledger: what was heard
def test_the_voice_says_what_the_user_heard_word_precise_after_a_barge_in():
    from backend.core.command_cancel import note_heard, reset_heard_ledger

    async def sink(text, source):
        return True

    async def scenario():
        with ci.command_scope("cmd-heard"), ci.voice_scope(sink), ci.voiced_scope():
            voice = tb._Voice()
            await voice.say("Your calendar is clear today.")
            await voice.say("The forecast says rain after four.")
            before = voice.heard
            note_heard("cmd-heard", "Your calendar is clear today. The forecast")
            return before, voice.heard, voice.reply
    reset_heard_ledger()
    before, after, reply = asyncio.run(scenario())
    reset_heard_ledger()
    assert before == "Your calendar is clear today. The forecast says rain after four."
    assert after == "Your calendar is clear today. The forecast"             # cut mid-line: that is all
    assert reply == before                                                    # handed to the voice is not heard


def _done_report(goal: str, said: str):
    """A REAL ChainReport (no stand-in to drift from it): one step, done, with
    no words of its own to say -- so the summary is a model's to write."""
    from backend.core import voice_deep_brain as vdb
    report = vdb.ChainReport()
    report.add(vdb.StepRecord(sid="s1", goal=goal, capability="check_weather", status=vdb.DONE,
                              ran_goal=goal, result_message=said))
    return report


def _deep_task(task: str, report):
    """A DeepTask held to the real class's surface (create_autospec: a method it
    does not have, or a call that does not fit its signature, fails), with the
    two things its __init__ sets that a turn reads."""
    from unittest import mock
    from backend.core import voice_deep_brain as vdb
    deep = mock.create_autospec(vdb.DeepTask, instance=True)
    deep.task, deep.report = task, report
    return deep


def test_the_doubles_of_a_delegated_task_match_the_real_classes():
    """The real report is used, so its methods are the real ones; the task's
    stand-in has exactly DeepTask's methods, with their signatures and their
    async-ness."""
    import inspect
    from unittest import mock
    from backend.core import voice_deep_brain as vdb
    report = _done_report("check the forecast", "Done: forecast.")
    assert type(report) is vdb.ChainReport and report.said_by_its_one_step() == ""
    deep = _deep_task("the weather today", report)
    real = {n: f for n, f in inspect.getmembers(vdb.DeepTask, inspect.isfunction) if not n.startswith("__")}
    assert real, "DeepTask has methods to stand in for"
    for name, fn in real.items():
        stand_in = getattr(deep, name)
        assert inspect.signature(stand_in) == inspect.signature(fn).replace(
            parameters=list(inspect.signature(fn).parameters.values())[1:]), name
        # (inspect.iscoroutinefunction cannot be asked of a mock: its __code__ is a mock too)
        assert isinstance(stand_in, mock.AsyncMock) == inspect.iscoroutinefunction(fn), name
    with pytest.raises(AttributeError):
        deep.no_such_method_of_a_deep_task


def test_the_summary_is_told_what_the_user_heard_not_what_was_handed_to_the_voice(monkeypatch):
    """A fact cut off before it was heard is not "already told": the summary says it."""
    import json as _json

    from backend.core.command_cancel import note_heard, reset_heard_ledger

    async def sink(text, source):
        return True
    asked = []

    async def fast_text(self, messages, caller, **kwargs):
        asked.append(messages)
        yield "It rains after four."

    monkeypatch.setattr(tb.VoiceTurn, "fast_text", fast_text)

    async def scenario():
        with ci.command_scope("cmd-sum"), ci.voice_scope(sink), ci.voiced_scope():
            turn = tb.VoiceTurn("the weather")
            turn.deep = _deep_task("the weather today", _done_report("check the forecast", "Done: forecast."))
            await turn.voice.say("Your calendar is clear today.")
            await turn.voice.say("The forecast says rain after four.")
            note_heard("cmd-sum", "Your calendar is clear today.")           # cut before the forecast
            from backend.core.voice_deep_brain import DeepOutcome
            await turn._summarise(DeepOutcome("done"))
    reset_heard_ledger()
    asyncio.run(scenario())
    reset_heard_ledger()
    body = _json.loads(asked[0][1]["content"])
    assert body["already_told"] == "Your calendar is clear today."


def test_a_line_withdrawn_before_it_was_said_leaves_the_voice_free(monkeypatch):
    async def sink(text, source):
        return True

    async def slow():
        yield "The forecast"
        await asyncio.sleep(10)
        yield " says rain."

    async def scenario():
        with ci.command_scope("cmd-w"), ci.voice_scope(sink), ci.voiced_scope():
            voice = tb._Voice()
            task = asyncio.ensure_future(voice.stream(slow(), "voice_progress"))
            await asyncio.sleep(0.1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return voice.writing, voice.lock.locked(), voice.heard
    writing, locked, heard = asyncio.run(scenario())
    assert writing is False and locked is False and heard == ""


def test_without_a_client_voice_what_the_turn_will_say_is_what_counts():
    async def scenario():
        with ci.voiced_scope():
            voice = tb._Voice()
            await voice.say("Looking that up.")
            return voice.heard
    assert asyncio.run(scenario()) == "Looking that up."


# ------------------------------------------------------------ judging words said meanwhile
def _brain(args, seen=None):
    async def brain(messages, tools):
        if seen is not None:
            seen.append((messages, tools))
        call = types.SimpleNamespace(name=ia.MID_TASK_TOOL, parsed_arguments=lambda: args)
        return types.SimpleNamespace(tool_calls=[call])
    return brain


@pytest.mark.parametrize("words, args, kind", [
    ("yeah that sounds good", {"kind": "backchannel", "quote": "yeah that sounds good"}, ia.BACKCHANNEL),
    ("make it tomorrow instead", {"kind": "amend", "quote": "tomorrow instead", "change": "for tomorrow"},
     ia.AMEND),
    ("never mind, stop", {"kind": "cancel", "quote": "never mind"}, ia.CANCEL),
    ("what time is it", {"kind": "parallel", "quote": "what time is it"}, ia.PARALLEL),
])
def test_words_said_while_a_task_runs_are_one_of_four(words, args, kind):
    judged = asyncio.run(ia.mid_task_intent(words, goal="the weather today", brain=_brain(args)))
    assert judged.kind == kind and judged.quote == args["quote"]


def test_the_judgement_sees_the_task_what_it_is_doing_and_what_was_heard():
    seen: list = []
    asyncio.run(ia.mid_task_intent("okay", goal="the weather today", phase="working on: the forecast",
                                   heard="Looking that up.", brain=_brain({"kind": "backchannel", "quote": "okay"},
                                                                         seen)))
    asked = seen[0][0][1]["content"]
    assert "the weather today" in asked and "working on: the forecast" in asked and "Looking that up." in asked


@pytest.mark.parametrize("args, why", [
    ({"kind": "cancel", "quote": "stop everything now"}, "not the user's"),      # a quote they did not say
    ({"kind": "pause", "quote": "okay"}, "not judged"),                          # outside the four
    (None, "not judged"),                                                         # no answer
])
def test_anything_not_established_is_a_request_of_its_own(args, why):
    async def no_answer(messages, tools):
        return types.SimpleNamespace(tool_calls=[])
    brain = _brain(args) if args is not None else no_answer
    judged = asyncio.run(ia.mid_task_intent("okay", goal="the weather", brain=brain))
    assert judged.kind == ia.PARALLEL and why in judged.reason


def test_the_judgement_is_made_at_its_configured_temperature(monkeypatch):
    seen = {}

    async def brain(messages, tools, *, temperature=None):
        seen["temperature"] = temperature
        return types.SimpleNamespace(tool_calls=[])
    monkeypatch.setattr(ia, "_default_brain", brain)
    asyncio.run(ia.mid_task_intent("okay", goal="the weather"))
    assert seen["temperature"] == 0.0
    monkeypatch.setenv("JARVIS_MID_TASK_TEMPERATURE", "0.3")
    asyncio.run(ia.mid_task_intent("okay", goal="the weather"))
    assert seen["temperature"] == 0.3


def test_a_whole_call_of_a_brain_carries_its_temperature_to_the_stream(monkeypatch):
    from backend.core import voice_brain_lane as lane

    seen = {}

    async def stream(role, messages, **kwargs):
        seen.update(kwargs)
        yield types.SimpleNamespace(content="", final=True, tool_calls=())
    monkeypatch.setattr(lane, "stream", stream)
    monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(True, "test"))
    asyncio.run(lane.call(lane.FAST, [], caller_id="t", temperature=0.0))
    assert seen["temperature"] == 0.0


# ------------------------------------------------------------ routing against the running task
class _Running:
    """A turn whose task runs: what ActiveTurn reads of it."""

    def __init__(self, *, executed: bool = True) -> None:
        self.text = "tell me about the weather in my day"
        self.deep = types.SimpleNamespace(task="the weather and my calendar today", finished=False,
                                          report=types.SimpleNamespace(any_executed=executed, facts=lambda: [],
                                                                       turn_facts=lambda: [],
                                                                       outcome=lambda **_k: []))
        self.phase = "working on: the forecast"
        self.voice = types.SimpleNamespace(heard="I'll check your calendar and the forecast.")


@pytest.fixture
def running(monkeypatch):
    tb.reset_active_turns()
    stops = []
    running = _Running()
    active = tb.ActiveTurn(running, "cmd-weather", token=types.SimpleNamespace(cancelled=False))
    tb._ACTIVE[id(running)] = active

    def cancel_command(request_id, reason=""):
        from backend.core.command_cancel import CancelOutcome

        stops.append((request_id, reason))
        active.done.set()
        return CancelOutcome.STOPPING
    from backend.core import command_cancel
    monkeypatch.setattr(command_cancel, "cancel_command", cancel_command)
    yield types.SimpleNamespace(active=active, turn=running, stops=stops)
    tb.reset_active_turns()


def _judged(monkeypatch, kind, **fields):
    async def judged(words, **kwargs):
        return ia.MidTask(kind, quote=words, reason=kind, **fields)
    monkeypatch.setattr(ia, "mid_task_intent", judged)


def _route(words, prepare=None):
    said: list = []

    async def sink(text, source):
        said.append(text)
        return True

    async def scenario():
        with ci.command_scope("cmd-new"), ci.voice_scope(sink), ci.voiced_scope():
            turn = tb.VoiceTurn(words)
            if prepare is not None:
                prepare(turn)
            out = await turn._route_mid_task()
            return turn, out
    turn, out = asyncio.run(scenario())
    return turn, out, said


def test_following_along_is_absorbed_and_the_task_goes_on(monkeypatch, running):
    _judged(monkeypatch, ia.BACKCHANNEL)
    turn, out, said = _route("yeah that sounds good")
    assert out["absorbed"] is True and out["response"] == "" and said == []
    assert running.stops == [] and not running.active.done.is_set()


def test_asked_to_stop_the_task_stops_and_says_how_far_it_got_without_repeating_it(monkeypatch, running):
    _judged(monkeypatch, ia.CANCEL, say="Stopping.")
    seen = {}

    async def capture(self, outcome, *, told=None):
        seen.update(status=outcome.status, told=told, deep=self.deep)
    monkeypatch.setattr(tb.VoiceTurn, "_summarise", capture)
    turn, out, said = _route("never mind, stop")
    assert running.stops == [("cmd-weather", tb.REASON_CANCELLED)]
    assert said == ["Stopping."] and seen["status"] == "stopped" and seen["deep"] is running.turn.deep
    assert seen["told"].startswith("I'll check your calendar and the forecast.") and "Stopping." in seen["told"]


def test_a_stopped_task_that_had_done_nothing_is_just_confirmed(monkeypatch, running):
    running.turn.deep.report.any_executed = False
    _judged(monkeypatch, ia.CANCEL)
    turn, out, said = _route("cancel that")
    assert said == [tb._STOPPING_SAID] and out["success"] is True


def test_a_stop_is_said_at_once_not_when_the_step_under_way_ends(monkeypatch, running):
    # 2026-11-25 22:30: "cancel" was answered 9 s later -- the reply waited for
    # the step under way (an app's cold launch and placement) to end.
    running.turn.deep.report.any_executed = False
    _judged(monkeypatch, ia.CANCEL)
    order: list = []

    def cancel_command(request_id, reason=""):
        from backend.core.command_cancel import CancelOutcome

        running.stops.append((request_id, reason))
        asyncio.get_running_loop().call_later(0.2, lambda: (order.append("ended"), running.active.done.set()))
        return CancelOutcome.STOPPING
    from backend.core import command_cancel
    monkeypatch.setattr(command_cancel, "cancel_command", cancel_command)

    def prepare(turn):
        said_by = turn.voice.say

        async def say(text, **kw):
            order.append(("said", text))
            return await said_by(text, **kw)
        turn.voice.say = say
    turn, out, said = _route("cancel", prepare)
    assert order == [("said", tb._STOPPING_SAID), "ended"] and out["success"] is True
    assert running.stops == [("cmd-weather", tb.REASON_CANCELLED)]


def test_stop_is_false_when_nothing_is_left_and_otherwise_waits_for_the_end(monkeypatch):
    from backend.core import command_cancel
    from backend.core.command_cancel import CancelOutcome

    tb.reset_active_turns()
    active = tb.ActiveTurn(_Running(), "cmd-x", token=types.SimpleNamespace(cancelled=False))
    for outcome in (CancelOutcome.FINISHED, CancelOutcome.INVALID):
        monkeypatch.setattr(command_cancel, "cancel_command", lambda rid, reason="", o=outcome: o)
        assert asyncio.run(active.stop("t")) is False
    monkeypatch.setattr(command_cancel, "cancel_command", lambda rid, reason="": CancelOutcome.STOPPING)

    async def go():
        stopping = asyncio.ensure_future(active.stop("t"))
        await asyncio.sleep(0.02)
        assert not stopping.done()                       # it waits for the task's end
        active.done.set()
        return await stopping
    assert asyncio.run(go()) is True
    tb.reset_active_turns()


def test_a_change_to_the_task_takes_it_up_here_where_it_stood(monkeypatch, running):
    _judged(monkeypatch, ia.AMEND, change="only the morning", say="Okay, just the morning.")
    seen = {}

    async def go_on(self, deep, change, *, how, heard=None, turn_id=None):
        seen.update(deep=deep, change=change, heard=heard, turn_id=turn_id)
        return {"success": True, "went_on": True}
    monkeypatch.setattr(tb.VoiceTurn, "_go_on", go_on)
    turn, out, said = _route("only the morning")
    assert running.stops == [("cmd-weather", tb.REASON_AMENDED)] and out["went_on"] is True
    assert seen == {"deep": running.turn.deep, "change": "only the morning",
                    "heard": "I'll check your calendar and the forecast.", "turn_id": "cmd-weather"}


def test_a_request_of_its_own_is_answered_with_the_running_task_in_view(monkeypatch, running):
    _judged(monkeypatch, ia.PARALLEL)
    turn, out, said = _route("what time is it")
    assert out is None and running.stops == []
    assert "carrying out an earlier request" in turn.notes and "the weather and my calendar today" in turn.notes
    assert "without stopping it" in turn.notes


def test_a_task_that_ended_before_it_could_be_stopped_is_in_view_as_finished(monkeypatch, running):
    from backend.core import command_cancel
    from backend.core.command_cancel import CancelOutcome
    monkeypatch.setattr(command_cancel, "cancel_command", lambda rid, reason="": CancelOutcome.FINISHED)
    _judged(monkeypatch, ia.CANCEL)
    turn, out, said = _route("stop")
    assert out is None and "has just finished an earlier request" in turn.notes


def test_a_task_already_being_stopped_is_the_interruptions_to_answer(monkeypatch, running):
    running.active.token.cancelled = True                       # a barge-in got there first
    _judged(monkeypatch, ia.CANCEL)
    turn, out, said = _route("stop")
    assert out is None and running.stops == [] and turn.notes == ""


def test_with_no_task_running_nothing_is_judged(monkeypatch):
    tb.reset_active_turns()

    async def judged(words, **kwargs):
        raise AssertionError("not judged without a running task")
    monkeypatch.setattr(ia, "mid_task_intent", judged)
    turn, out, said = _route("what time is it")
    assert out is None


def test_a_turn_is_running_exactly_while_its_task_works(monkeypatch):
    tb.reset_active_turns()
    seen = {}

    async def work_on(self, deep, *, resume):
        seen["during"] = tb.running_turn()
        return {"success": True}
    monkeypatch.setattr(tb.VoiceTurn, "_work_on", work_on)

    async def scenario():
        with ci.command_scope("cmd-work"):
            turn = tb.VoiceTurn("the weather")
            turn.deep = types.SimpleNamespace(task="the weather today", decision=None)
            await turn._work(resume=False)
            return turn
    turn = asyncio.run(scenario())
    assert seen["during"] is not None and seen["during"].turn is turn and seen["during"].request_id == "cmd-work"
    assert seen["during"].goal == "the weather today" and tb.running_turn() is None
    assert tb.running_turn(other_than=turn) is None and tb._ACTIVE == {}       # gone, not just done
    assert seen["during"].done.is_set()
