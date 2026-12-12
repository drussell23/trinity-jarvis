"""A turn the user has moved on from says no more about how it is going.

2026-11-30 (live, video 1, 0:12-0:58): the user asked for a full-screen window
to be moved to JARVIS's display, then -- that task still trying -- asked for it
back. The newer turn was answered, and the older task went on narrating for
twenty-five seconds ("Trying again. Full screen off." -- "Still working on
that." -- "...now confirmed out of full screen mode."). Its STATUS lines are now
fenced by turn epoch; its ANSWER never is.

The voice, the brains and the daemon are stand-ins.
"""
from __future__ import annotations

import asyncio
import types
from typing import Any, List, Tuple

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.core import progress_feedback, turn_epoch
from backend.core import voice_gate


@pytest.fixture(autouse=True)
def fresh():
    turn_epoch.reset()
    yield
    turn_epoch.reset()


# ------------------------------------------------------------------ the epochs

def test_each_turn_let_through_begins_the_newest_epoch_once():
    assert turn_epoch.begin("a") == 1 and turn_epoch.begin("b") == 2
    assert turn_epoch.begin("a") == 1                                  # once: its epoch is kept
    assert turn_epoch.stale("a") and not turn_epoch.stale("b")
    assert not turn_epoch.stale("typed") and not turn_epoch.stale("")  # no voice began it: never stale
    assert turn_epoch.begin("") == 2 and turn_epoch.snapshot() == {"epoch": 2, "known": 2}


def test_the_record_is_bounded_and_the_oldest_forgotten(monkeypatch):
    monkeypatch.setattr(turn_epoch, "_LIMIT", 3)
    for c in ("a", "b", "c", "d"):
        turn_epoch.begin(c)
    assert not turn_epoch.stale("a")                                   # forgotten: unknown, so not stale
    assert turn_epoch.stale("b") and turn_epoch.stale("c") and not turn_epoch.stale("d")


def test_status_sources_are_how_a_command_is_going_never_its_answer():
    for status in (turn_epoch.STATUS, "voice_progress", "voice_feedback"):
        assert turn_epoch.is_status(status)
    for answer in ("voice_summary", "voice_fast_brain", "voice_reflex", "voice_continue", "reply",
                   "voice_two_brain", "voice_gate", "", None):
        assert not turn_epoch.is_status(answer)


# ------------------------------------------------------------------ the producers

def _two_brain_voice(monkeypatch, request_id: str):
    from backend.core import voice_two_brain as tb
    from backend.core.command_identity import command_request_id, command_voice
    from backend.core.supervisor import unified_voice_orchestrator as uvo
    sent: List[Tuple[str, str]] = []

    async def safe_say(text, *, source="", skip_dedup=False, **_):
        sent.append((source, text))
        return True
    monkeypatch.setattr(uvo, "safe_say", safe_say)
    tv = command_voice.set(lambda t, s="": None)
    tr = command_request_id.set(request_id)
    try:
        voice = tb._Voice()
    finally:
        command_voice.reset(tv)
        command_request_id.reset(tr)
    return voice, sent


def test_a_stale_turns_status_line_is_not_said_nor_recorded_and_its_answer_still_is(monkeypatch):
    voice, sent = _two_brain_voice(monkeypatch, "old")
    turn_epoch.begin("old")
    asyncio.run(voice.say_status("Trying again. Full screen off."))
    assert sent == [(turn_epoch.STATUS, "Trying again. Full screen off.")]   # current: said, as status
    turn_epoch.begin("new")
    asyncio.run(voice.say_status("Still working on that."))
    asyncio.run(voice.say("The Finder window is on my display."))
    assert sent[1:] == [("voice_two_brain", "The Finder window is on my display.")]
    assert voice.parts == ["Trying again. Full screen off.", "The Finder window is on my display."]


def test_the_action_speech_of_a_turn_speaks_as_status(monkeypatch):
    from backend.core import voice_two_brain as tb
    turn = tb.VoiceTurn("move it")
    assert turn.speech._say == turn.voice.say_status


@pytest.mark.parametrize("newer", [False, True])
def test_the_narrator_tells_nothing_more_once_a_newer_turn_has_begun(monkeypatch, newer):
    from backend.core import voice_activity
    from backend.core import voice_two_brain as tb
    from tests.core.test_mid_task_turns import _Turn, _quick
    _quick(monkeypatch)
    turn = _Turn()
    turn.voice.request_id = "old"
    voice_activity.note(voice_activity.IDLE)
    turn_epoch.begin("old")
    if newer:
        turn_epoch.begin("new")

    async def go():
        narrator = tb._Narrator(turn, "the weather")
        narrator.start()
        narrator.observe("step_done", "calendar read", "s1")
        await asyncio.sleep(0.5)
        await narrator.stop()
    asyncio.run(go())
    assert turn.voice.said == ([] if newer else ["Your calendar is in."])


def test_the_hedge_of_a_stale_turn_is_not_said(monkeypatch):
    from backend.core.command_identity import command_request_id
    from backend.core.supervisor import unified_voice_orchestrator as uvo
    sent: List[str] = []

    async def safe_say(text, **_):
        sent.append(text)
        return True
    monkeypatch.setattr(uvo, "safe_say", safe_say)
    turn_epoch.begin("old")

    async def hedge(command):
        token = command_request_id.set(command)
        try:
            return await progress_feedback._spoken("One second.")
        finally:
            command_request_id.reset(token)
    assert asyncio.run(hedge("old")) is True and sent == ["One second."]
    turn_epoch.begin("new")
    assert asyncio.run(hedge("old")) is False and sent == ["One second."]
    assert asyncio.run(hedge("new")) is True and len(sent) == 2


# ------------------------------------------------------------------ the voice: withdrawing what waits

def _loop():
    stopped: List[Tuple[str, str]] = []

    async def speak(key, text):
        return True

    async def stop_line(key, reason):
        stopped.append((key, reason))
    vl = mvl.VoiceLoop(speak=speak)
    vl.stop_line = stop_line
    return vl, stopped


def _judged(verdict: str) -> "asyncio.Future[Any]":
    f: "asyncio.Future[Any]" = asyncio.get_event_loop().create_future()
    f.set_result((verdict, "test"))
    return f


def test_a_newer_turn_let_through_withdraws_earlier_status_lines_not_yet_begun():
    vl, stopped = _loop()

    async def go():
        turn_epoch.begin("old")
        old = vl.sink_for("old")
        await old("Trying again. Full screen off.", turn_epoch.STATUS)       # old#1: begun
        vl.heard.started("old#1")
        await old("Still working on that.", turn_epoch.STATUS)               # old#2: waiting
        await old("It's on my display now.", "voice_summary")               # old#3: its answer, waiting
        await old("Now checking it.", "voice_progress")                     # old#4: waiting
        mine = vl.sink_for("new")
        await mine("One second.", "voice_feedback")                         # the new turn's own
        await vl._begin_epoch(_judged(voice_gate.TURN_PROCEED), "new")
    asyncio.run(go())
    assert stopped == [("old#2", mvl.REASON_STALE_STATUS), ("old#4", mvl.REASON_STALE_STATUS)]
    assert turn_epoch.stale("old") and not turn_epoch.stale("new")
    assert set(vl._status_keys) == {"new#1"}                               # old ones settled, its own kept


@pytest.mark.parametrize("verdict", [voice_gate.TURN_DROP, voice_gate.TURN_ASK_AGAIN])
def test_a_turn_not_let_through_begins_nothing(verdict):
    vl, stopped = _loop()

    async def go():
        turn_epoch.begin("old")
        await vl.sink_for("old")("Still working on that.", turn_epoch.STATUS)
        await vl._begin_epoch(_judged(verdict), "room")
    asyncio.run(go())
    assert stopped == [] and not turn_epoch.stale("old")


def test_a_turn_whose_judgement_was_cancelled_begins_nothing():
    vl, stopped = _loop()

    async def go():
        turn_epoch.begin("old")
        await vl.sink_for("old")("Still working on that.", turn_epoch.STATUS)
        judged: "asyncio.Future[Any]" = asyncio.get_event_loop().create_future()
        judged.cancel()
        await vl._begin_epoch(judged, "new")
    asyncio.run(go())
    assert stopped == [] and not turn_epoch.stale("old")


def test_a_voice_that_cannot_stop_lines_still_begins_the_epoch():
    vl, stopped = _loop()
    vl.stop_line = None

    async def go():
        turn_epoch.begin("old")
        await vl.sink_for("old")("Still working on that.", turn_epoch.STATUS)
        await vl._begin_epoch(_judged(voice_gate.TURN_PROCEED), "new")
    asyncio.run(go())
    assert turn_epoch.stale("old") and vl._status_keys == {}


def test_a_line_that_cannot_be_withdrawn_does_not_stop_the_rest():
    vl, _stopped = _loop()
    stopped: List[str] = []

    async def stop_line(key, reason):
        stopped.append(key)
        if key == "a#1":
            raise ConnectionError("link down")
    vl.stop_line = stop_line

    async def go():
        for c in ("a", "b"):
            turn_epoch.begin(c)
            await vl.sink_for(c)("Still working on that.", turn_epoch.STATUS)
        await vl._begin_epoch(_judged(voice_gate.TURN_PROCEED), "new")
    asyncio.run(go())
    assert stopped == ["a#1", "b#1"]


def test_the_status_record_is_bounded():
    vl, _ = _loop()

    async def go():
        sink = vl.sink_for("old")
        for _ in range(300):
            await sink("Still working on that.", turn_epoch.STATUS)
    asyncio.run(go())
    assert len(vl._status_keys) == 256 and "old#1" not in vl._status_keys and "old#300" in vl._status_keys


def test_the_turn_begins_its_epoch_once_its_speaker_is_let_through(monkeypatch):
    """Wired where the turn's voice is built: the epoch begins from the
    same judgement its lines wait behind."""
    import inspect
    source = inspect.getsource(mvl.VoiceLoop)
    assert "self._spawn(self._begin_epoch(judged, command_id))" in source


def test_a_status_line_of_a_command_no_voice_turn_began_is_never_withdrawn():
    vl, stopped = _loop()

    async def go():
        await vl.sink_for("typed")("Still working on that.", turn_epoch.STATUS)   # never begun by a turn
        await vl._begin_epoch(_judged(voice_gate.TURN_PROCEED), "new")
    asyncio.run(go())
    assert stopped == [] and "typed#1" in vl._status_keys


def test_reset_starts_the_epochs_over():
    turn_epoch.begin("a")
    turn_epoch.begin("b")
    turn_epoch.reset()
    assert turn_epoch.snapshot() == {"epoch": 0, "known": 0} and turn_epoch.begin("c") == 1
