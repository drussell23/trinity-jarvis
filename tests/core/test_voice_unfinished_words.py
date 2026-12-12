"""Words the user had not finished are not taken for the whole request
(live-session problem 5, the split).

2026-11-24 22:03: "jarvis open a calculator and work out a hundred and
twenty eight times" -- a pause -- "four six". The daemon ended the turn at
"times" (no word in the turn lexicon says an operator wants what follows),
and "four six", one second later, arrived while the first turn was still
deciding. A turn counted as running only once its WORK began, so the second
was answered on its own ("'Four six' -- noted. Not sure what you want done
with that") and the first was planned without its number.

Now: an operator leaves a turn open (``backend/config/turn_lexicon.json``),
and a turn is among the turns under way from the moment its words are
taken -- words that continue one still deciding are joined to it, and the
whole is answered once.
"""
from __future__ import annotations

import asyncio
import inspect
import types

import pytest

from backend.core import command_identity as ci
from backend.core import intent_audit as ia
from backend.core import voice_two_brain as tb
from tests.core.test_mid_task_turns import _judged, _route


class _Deciding:
    """A turn whose words were taken and that is still deciding: no task."""

    def __init__(self) -> None:
        self.text = "jarvis open a calculator and work out a hundred and twenty eight times"
        self.deep = None
        self.phase = "understanding the request"
        self.voice = types.SimpleNamespace(heard="")


@pytest.fixture
def deciding(monkeypatch):
    from backend.core import command_cancel
    from backend.core.command_cancel import CancelOutcome

    tb.reset_active_turns()
    stops = []
    turn = _Deciding()
    active = tb.ActiveTurn(turn, "cmd-128", token=types.SimpleNamespace(cancelled=False))
    tb._ACTIVE[id(turn)] = active
    world = types.SimpleNamespace(active=active, turn=turn, stops=stops, outcome=CancelOutcome.STOPPING,
                                  on_stop=None)

    def cancel_command(request_id, reason=""):
        stops.append((request_id, reason))
        if world.on_stop is not None:
            world.on_stop()
        active.done.set()
        return world.outcome
    monkeypatch.setattr(command_cancel, "cancel_command", cancel_command)
    yield world
    tb.reset_active_turns()


def test_a_turn_still_deciding_is_told_apart_and_said_as_such():
    turn = _Deciding()
    active = tb.ActiveTurn(turn, "cmd")
    assert active.deciding and "nothing has been done for it yet" in active.phase
    active.working = True
    assert not active.deciding and active.phase == "understanding the request"
    active.working = False
    turn.deep = types.SimpleNamespace(task="t")
    assert not active.deciding


def test_words_that_continue_a_turn_still_deciding_are_joined_to_it(monkeypatch, deciding):
    _judged(monkeypatch, ia.AMEND, change="multiply 128 by 46", say="Okay, times forty-six.")
    ahead = []

    def capture(turn):
        async def said_ahead(text):
            ahead.append(text)
        turn.speech.ahead = said_ahead
    turn, out, said = _route("four six", prepare=capture)
    assert out is None                                             # this turn goes on, with the whole
    assert deciding.stops == [("cmd-128", tb.REASON_JOINED)]
    assert turn.text == ("jarvis open a calculator and work out a hundred and twenty eight times four six")
    assert said == [] and ahead == []                              # nothing said for a request not yet answered


def test_the_joined_words_are_the_commands_words_for_every_check_of_what_was_said(monkeypatch, deciding):
    _judged(monkeypatch, ia.AMEND)
    words = {}

    async def scenario():
        with ci.command_scope("cmd-new"), ci.words_scope("four six"), ci.voice_scope(None), ci.voiced_scope():
            turn = tb.VoiceTurn("four six")
            await turn._route_mid_task()
            words["now"] = ci.command_words.get()
            return turn
    turn = asyncio.run(scenario())
    assert words["now"] == turn.text and "calculator" in words["now"] and words["now"].endswith("four six")
    assert turn.voice.guard is not None


def test_a_turn_that_began_its_work_meanwhile_is_changed_where_it_stands(monkeypatch, deciding):
    _judged(monkeypatch, ia.AMEND, change="multiply 128 by 46")
    deep = types.SimpleNamespace(task="open Calculator and work out 128 times", finished=False)

    def begin():
        deciding.turn.deep = deep
    deciding.on_stop = begin
    seen = {}

    async def go_on(self, d, change, *, how, heard=None, turn_id=None):
        seen.update(deep=d, change=change, turn_id=turn_id)
        return {"success": True, "went_on": True}
    monkeypatch.setattr(tb.VoiceTurn, "_go_on", go_on)
    turn, out, said = _route("four six")
    assert out["went_on"] and seen == {"deep": deep, "change": "multiply 128 by 46", "turn_id": "cmd-128"}
    assert turn.text == "four six"                                 # its plan stands: changed, not joined


def test_a_turn_that_answered_before_it_could_be_stopped_leaves_the_words_a_request(monkeypatch, deciding):
    from backend.core.command_cancel import CancelOutcome
    deciding.outcome = CancelOutcome.FINISHED
    _judged(monkeypatch, ia.AMEND)
    turn, out, said = _route("four six")
    assert out is None and turn.text == "four six" and "has just finished" in turn.notes


def test_a_request_of_its_own_said_meanwhile_is_not_joined(monkeypatch, deciding):
    _judged(monkeypatch, ia.PARALLEL)
    turn, out, said = _route("what time is it")
    assert out is None and deciding.stops == [] and turn.text == "what time is it"


def test_the_judge_is_told_the_earlier_turn_has_done_nothing_yet(monkeypatch, deciding):
    asked = {}

    async def judged(words, **kwargs):
        asked.update(kwargs)
        return ia.MidTask(ia.PARALLEL, reason="x")
    monkeypatch.setattr(ia, "mid_task_intent", judged)
    _route("four six")
    assert asked["goal"] == deciding.turn.text and "nothing has been done" in asked["phase"]


def test_a_turn_is_under_way_from_when_its_words_are_taken_to_its_end():
    src = inspect.getsource(tb.VoiceTurn.run)
    assert src.index("self._register()") < src.index("await self._route_mid_task()")
    assert "self._unregister()" in src.split("finally:")[-1]
    work = inspect.getsource(tb.VoiceTurn._work)
    assert "active = self._register()" in work and "active.working, active.token = True, current_cancel()" in work

    async def scenario():
        with ci.command_scope("cmd-a"):
            turn = tb.VoiceTurn("hello")
            first = turn._register()
            assert turn._register() is first and tb.running_turn() is first and first.deciding
            turn._unregister()
            return first
    tb.reset_active_turns()
    first = asyncio.run(scenario())
    assert first.done.is_set() and tb.running_turn() is None


# ---------------------------------------------------------------- the endpointer's words
def test_an_operator_leaves_the_turn_open_until_the_speakers_own_longest_pause():
    from backend.voice import turn_lexicon
    built = turn_lexicon.build()
    [operator] = [h for h in built["dangling_heads"] if h["class"] == "operator"]
    assert operator["strength"] == "extend"                        # "three times" CAN end a sentence
    assert {"times", "minus", "divided", "multiplied"} <= set(operator["words"])


def test_an_operator_names_nothing():
    from backend.core import spoken_names
    assert {"times", "minus"} <= spoken_names.function_words()
