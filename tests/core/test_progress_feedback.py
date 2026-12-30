"""What a turn lets the user hear before its answer is decided in one place.

The turn here is a real traced turn (``turn_trace``), its voice a stand-in
that reports to the trace exactly as the real one does (a line sent, begun,
ended); the trace file is the test's own. Nothing is played or spoken.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.core import action_speech
from backend.core import progress_feedback as pf
from backend.core import turn_trace
from backend.core.progress_feedback import Feedback, Policy

TURN = "t-feedback"
ON = Policy(earcon=True, hedge_cue="One second.", work_cue="On it.")


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    monkeypatch.delenv("JARVIS_PROGRESS_CUE_AFTER_S", raising=False)
    monkeypatch.setattr(pf, "policy", lambda: ON)
    monkeypatch.setattr(pf, "_PLAYER", None)
    turn_trace.reset_for_tests()
    yield tmp_path / "turn-traces.jsonl"
    turn_trace.reset_for_tests()


class Voice:
    """The turn's voice: each line is sent and begins; :meth:`ends` ends it."""

    def __init__(self):
        self.said = []

    async def say(self, text):
        self.said.append(text)
        turn_trace.line_sent(TURN)
        turn_trace.line_started(TURN)

    def ends(self, ago: float = 0.0):
        turn_trace.line_finished(TURN)
        if ago:
            turn_trace._of(TURN).sound_at -= ago


def in_turn(body):
    """Run ``body(voice, feedback)`` inside one traced turn with its ladder bound."""
    async def go():
        voice = Voice()
        async with turn_trace.turn(TURN, text="open the report"):
            with pf.bound(Feedback(voice.say)) as feedback:
                return await body(voice, feedback)
    return asyncio.run(go())


# ------------------------------------------------------------------ the one acknowledgement
def test_the_first_to_ask_takes_the_turns_one_acknowledgement():
    async def body(voice, fb):
        first = await fb.acknowledge(pf.HEDGE, "One second.")
        voice.ends(ago=10.0)                                  # long over: still only one a turn
        second = await fb.acknowledge(pf.WORK, "On it.")
        third = await fb.acknowledge(pf.ANTICIPATED, "On it.")
        return first, second, third, voice.said, fb.acknowledged, fb.log
    first, second, third, said, stage, log = in_turn(body)
    assert (first, second, third) == (True, False, False)
    assert said == ["One second."] and stage == pf.HEDGE
    assert [e["why"] for e in log if not e["said"]] == ["already acknowledged (hedge)"] * 2


def test_two_who_ask_at_once_cannot_both_win():
    """The check and the claim are one step: a hedge firing and a tool call
    arriving in the same instant are one acknowledgement, not two."""
    async def body(voice, fb):
        slow = Voice()

        async def say(text):
            await asyncio.sleep(0.03)                         # the voice takes its time
            await slow.say(text)
        fb.voice(say)
        taken = await asyncio.gather(fb.acknowledge(pf.HEDGE, "One second."), fb.acknowledge(pf.WORK, "On it."),
                                     fb.acknowledge(pf.ANTICIPATED, "On it."))
        return taken, slow.said
    taken, said = in_turn(body)
    assert taken == [True, False, False] and said == ["One second."]


@pytest.mark.parametrize("before, why", [
    ("a reply already began", "the turn has already spoken"),
    ("a line is sounding", "the turn has already spoken"),
    ("stopped", "the command was stopped"),
    ("nothing to say", "nothing to say"),
])
def test_nothing_is_added_to_a_turn_that_has_spoken_or_was_stopped(monkeypatch, before, why):
    async def body(voice, fb):
        if before == "a reply already began":
            await voice.say("It is four o'clock.")
            voice.ends()
        elif before == "a line is sounding":
            await voice.say("Opening TextEdit.")
        elif before == "stopped":
            from backend.core import command_cancel
            monkeypatch.setattr(command_cancel, "interrupted", lambda: True)
        text = "" if before == "nothing to say" else "On it."
        return await fb.acknowledge(pf.WORK, text), voice.said, fb.log[-1]
    taken, said, noted = in_turn(body)
    assert taken is False and "On it." not in said and noted["why"] == why and noted["said"] is False


def test_a_line_from_another_turns_voice_still_sounding_refuses_it(monkeypatch):
    """Nothing of THIS turn was sent, but the voice is not free."""
    monkeypatch.setattr(turn_trace, "sound", lambda turn_id="": (turn_trace.SOUNDING, 0.0))

    async def body(voice, fb):
        return await fb.acknowledge(pf.WORK, "On it."), fb.log[-1]["why"]
    assert in_turn(body) == (False, "a line is being said")


def test_a_voice_that_fails_is_never_the_turns_failure():
    async def body(voice, fb):
        async def broken(text):
            raise RuntimeError("no daemon")
        fb.voice(broken)
        return await fb.acknowledge(pf.WORK, "On it.")
    assert in_turn(body) is False


# ------------------------------------------------------------------ never back to back with the step's own line
def test_with_no_acknowledgement_a_steps_line_is_said_as_before():
    async def body(voice, fb):
        return fb.may_announce(), pf.may_announce()
    assert in_turn(body) == ((True, ""), (True, ""))


def test_a_steps_line_is_not_said_straight_after_the_acknowledgement():
    async def body(voice, fb):
        await fb.acknowledge(pf.WORK, "On it.")
        sounding = fb.may_announce()
        voice.ends(ago=0.4)
        just_ended = fb.may_announce()
        turn_trace._of(TURN).sound_at -= action_speech.quiet_after_s()        # a real silence has passed
        after_quiet = fb.may_announce()
        return sounding, just_ended, after_quiet
    sounding, just_ended, after_quiet = in_turn(body)
    assert sounding == (False, "the acknowledgement is still being said")
    assert just_ended[0] is False and just_ended[1].startswith("acknowledged 0.")
    assert after_quiet == (True, "")


def test_a_turn_with_no_trace_of_its_voice_still_keeps_them_apart():
    """A turn run outside the voice loop has no record of when its lines
    start and end: the quiet is then counted from when the acknowledgement
    was handed to the voice."""
    async def go():
        said = []

        async def say(text):
            said.append(text)
        with pf.bound(Feedback(say)) as fb:
            gate = action_speech.ActionSpeech(say)
            await gate.ahead("Checking your calendar.")
            await fb.acknowledge(pf.WORK, "On it.")
            await gate.cleared()                              # cleared an instant later
            at_once = (list(said), list(gate.dropped), fb.may_announce()[1])
            fb._handed_at -= action_speech.quiet_after_s()    # a real silence later
            await gate.ahead("Adding the meeting.")
            return at_once, said
    (said_then, dropped, why), said = asyncio.run(go())
    assert said_then == ["On it."] and dropped == ["Checking your calendar."] and why.startswith("acknowledged 0.")
    assert said == ["On it.", "Adding the meeting."]


def test_once_something_else_was_said_the_acknowledgement_no_longer_counts():
    async def body(voice, fb):
        await fb.acknowledge(pf.WORK, "On it.")
        voice.ends()
        await voice.say("TextEdit is open.")                  # a real line of the turn
        voice.ends()
        return fb.may_announce()
    assert in_turn(body) == (True, "")


def test_the_speech_gate_drops_a_line_that_would_follow_the_acknowledgement_at_once():
    """PR 3's "about to" line: held until its step's first act, then said --
    unless the user was told "On it." a moment ago."""
    async def body(voice, fb):
        gate = action_speech.ActionSpeech(voice.say)
        await gate.ahead("Opening Safari.")                   # held: the step has not acted yet
        await fb.acknowledge(pf.WORK, "On it.")
        voice.ends(ago=0.3)
        await gate.acting()                                   # the step's first act, 0.3 s after "On it."
        early = (list(voice.said), list(gate.dropped))
        turn_trace._of(TURN).sound_at -= action_speech.quiet_after_s()
        await gate.ahead("Typing the note.")                  # a later line, after a real silence
        return early, voice.said, gate.dropped
    (said_early, dropped_early), said, dropped = in_turn(body)
    assert said_early == ["On it."] and dropped_early == ["Opening Safari."]
    assert said == ["On it.", "Typing the note."] and dropped == ["Opening Safari."]


def test_the_speech_gate_says_its_line_when_nothing_was_acknowledged():
    async def body(voice, fb):
        gate = action_speech.ActionSpeech(voice.say)
        await gate.ahead("Opening Safari.")
        await gate.cleared()
        return voice.said, gate.dropped
    assert in_turn(body) == (["Opening Safari."], [])


def test_the_watchdog_waits_out_the_acknowledgement_like_any_line(monkeypatch):
    """"On it." then "Still working on that." a breath later would be two
    cues back to back: the watchdog's quiet is measured from when the last
    line ENDED, and the acknowledgement is a line."""
    monkeypatch.setenv("JARVIS_PROGRESS_CUE_AFTER_S", "0.15")

    async def body(voice, fb):
        gate = action_speech.ActionSpeech(voice.say)
        await gate.cleared()
        gate.watch()
        await asyncio.sleep(0.05)
        await fb.acknowledge(pf.WORK, "On it.")               # sounding from 0.05 s
        await asyncio.sleep(0.2)                              # the watchdog's quiet would have run out by now
        while_sounding = list(voice.said)
        voice.ends()
        await asyncio.sleep(0.05)
        just_after = list(voice.said)
        await asyncio.sleep(0.25)                             # a full quiet since it ended
        gate.unwatch()
        return while_sounding, just_after, voice.said
    while_sounding, just_after, said = in_turn(body)
    assert while_sounding == ["On it."] and just_after == ["On it."]
    assert said == ["On it.", action_speech.progress_cue()]


# ------------------------------------------------------------------ stage 0: heard
def test_the_pulse_is_asked_of_the_audio_daemon_when_the_turn_is_accepted():
    asked = []

    async def player(kind, request_id):
        asked.append((kind, request_id))
        return True
    pf.cue_player(player)

    async def body(voice, fb):
        return await fb.heard(pf.CUE_PREFIX + TURN), fb.log
    taken, log = in_turn(body)
    assert taken is True and asked == [(pf.HEARD, "cue-" + TURN)]
    assert log == []                                          # what became of it is the daemon's to report


@pytest.mark.parametrize("case, why", [
    ("switched off", None),
    ("no daemon", "no audio daemon to play it"),
    ("a reply already began", "the turn has already spoken"),
    ("not taken", "the audio daemon did not take it"),
])
def test_the_pulse_is_not_played_when_it_would_be_late_or_cannot_be(monkeypatch, case, why):
    asked = []

    async def player(kind, request_id):
        asked.append(kind)
        return case != "not taken"
    if case != "no daemon":
        pf.cue_player(player)
    if case == "switched off":
        monkeypatch.setattr(pf, "policy", lambda: Policy(earcon=False, hedge_cue="One second.", work_cue="On it."))

    async def body(voice, fb):
        if case == "a reply already began":
            await voice.say("It is four o'clock.")
        return await fb.heard(pf.CUE_PREFIX + TURN), [e.get("why") for e in fb.log]
    taken, whys = in_turn(body)
    assert taken is False and whys == ([] if why is None else [why])
    assert asked == (["heard"] if case == "not taken" else [])


def test_a_player_that_fails_is_never_the_turns_failure():
    async def player(kind, request_id):
        raise ConnectionError("the daemon went away")
    pf.cue_player(player)

    async def body(voice, fb):
        return await fb.heard("cue-x")
    assert in_turn(body) is False


# ------------------------------------------------------------------ the certain cues
def test_a_hedge_that_fired_says_one_second():
    async def body(voice, fb):
        pf.hedge_fired()                                      # from inside the race: not waited for
        await asyncio.sleep(0.01)
        return voice.said, fb.acknowledged
    assert in_turn(body) == (["One second."], pf.HEDGE)


def test_a_tool_call_seen_says_on_it_once_however_many_fragments_follow():
    async def body(voice, fb):
        for _ in range(5):                                    # a tool call arrives in pieces
            pf.work_confirmed()
        await asyncio.sleep(0.01)
        return voice.said, len(fb.log)
    assert in_turn(body) == (["On it."], 1)


def test_a_hedge_and_then_a_tool_call_are_one_acknowledgement():
    """The second request answers with a tool call a moment after "One
    second.": the user has been told. "On it." does not follow."""
    async def body(voice, fb):
        pf.hedge_fired()
        await asyncio.sleep(0.01)
        pf.work_confirmed()
        await asyncio.sleep(0.01)
        return voice.said
    assert in_turn(body) == ["One second."]


def test_a_cue_the_policy_leaves_empty_is_not_said(monkeypatch):
    monkeypatch.setattr(pf, "policy", lambda: Policy(earcon=True, hedge_cue="", work_cue=""))

    async def body(voice, fb):
        pf.hedge_fired()
        pf.work_confirmed()
        await asyncio.sleep(0.01)
        return voice.said, fb.acknowledged, fb.log
    assert in_turn(body) == ([], "", [])                      # not even asked for: nothing is in the trace


def test_outside_a_turn_every_cue_is_a_no_op():
    async def go():
        pf.hedge_fired()
        pf.work_confirmed()
        await asyncio.sleep(0.01)
        return pf.current(), pf.may_announce()
    assert asyncio.run(go()) == (None, (True, ""))


# ------------------------------------------------------------------ one ladder a turn
def test_a_turn_has_one_ladder_however_often_it_is_bound():
    with pf.bound() as outer:
        with pf.bound(Feedback()) as inner:
            assert inner is outer and pf.current() is outer
        assert pf.current() is outer
    assert pf.current() is None


def test_the_voice_turn_uses_the_ladder_bound_where_its_words_were_accepted():
    from backend.core import voice_two_brain as vtb

    with pf.bound() as accepted:
        turn = vtb.VoiceTurn("open the report")
        assert turn.feedback is accepted
    assert vtb.VoiceTurn("typed, with no voice loop around it").feedback is not accepted


# ------------------------------------------------------------------ in the trace
def test_every_cue_asked_for_is_in_the_turns_trace(_clean):
    async def body(voice, fb):
        await fb.acknowledge(pf.HEDGE, "One second.")
        await fb.acknowledge(pf.WORK, "On it.")
        turn_trace.feedback(stage=pf.HEARD, said=True)        # as the voice loop writes the daemon's report
        voice.ends()

    async def go():
        in_turn_result = None
        voice = Voice()
        async with turn_trace.turn(TURN, text="open the report"):
            with pf.bound(Feedback(voice.say)) as fb:
                await body(voice, fb)
        for _ in range(100):
            if _clean.exists():
                return in_turn_result
            await asyncio.sleep(0.02)
    asyncio.run(go())
    record = json.loads(_clean.read_text().splitlines()[0])
    cues = [(c["stage"], c["said"], c.get("text"), c.get("why")) for c in record["feedback"]]
    assert cues == [("hedge", True, "One second.", None), ("work", False, "On it.", "already acknowledged (hedge)"),
                    ("heard", True, None, None)]
    assert all(isinstance(c["at_ms"], float) and c["at_ms"] >= 0 for c in record["feedback"])


def test_a_turn_that_asked_for_no_cue_has_none_in_its_trace(_clean):
    async def go():
        async with turn_trace.turn(TURN, text="what time is it"):
            pass
        for _ in range(100):
            if _clean.exists():
                return
            await asyncio.sleep(0.02)
    asyncio.run(go())
    assert "feedback" not in json.loads(_clean.read_text().splitlines()[0])


# ------------------------------------------------------------------ the policy
def test_the_policy_file_declares_the_cues(monkeypatch):
    monkeypatch.undo()
    monkeypatch.delenv("JARVIS_PROGRESS_EARCON_ENABLED", raising=False)
    found = pf.policy()
    # No stock line (operator decision 2026-12-28): the pulse says "heard", the model's own words the rest.
    assert found.earcon is True and found.hedge_cue == "" and found.work_cue == ""
    monkeypatch.setenv("JARVIS_PROGRESS_EARCON_ENABLED", "false")
    assert pf.policy().earcon is False and pf.policy().work_cue == ""


# ------------------------------------------------------------------ the fast brain's first word
def _fast_turn(monkeypatch, events):
    from backend.core import voice_brain_lane as lane
    from backend.core import voice_two_brain as vtb

    async def stream(role, messages, **kw):
        for event in events:
            yield event
    monkeypatch.setattr(lane, "stream", stream)

    async def body(voice, fb):
        turn = vtb.VoiceTurn("open the report")
        turn.feedback.voice(voice.say)
        async for _piece in turn.fast_text([{"role": "user", "content": "open the report"}], "turn"):
            pass
        await asyncio.sleep(0.01)
        return voice.said, turn.feedback is fb
    return in_turn(body)


def _event(**kw):
    return SimpleNamespace(**{"final": False, "content": "", "reasoning": "", "tool_call_fragment": False, **kw})


def test_a_fast_brain_that_begins_with_a_tool_call_is_acknowledged(monkeypatch):
    said, same = _fast_turn(monkeypatch, [
        _event(reasoning="the user wants an app opened"), _event(tool_call_fragment=True),
        _event(tool_call_fragment=True), _event(final=True, finish_reason="tool_calls", tool_calls=())])
    assert said == ["On it."] and same is True


def test_a_fast_brain_that_begins_with_words_is_not(monkeypatch):
    """It is answering: the answer is what the user hears."""
    said, _ = _fast_turn(monkeypatch, [
        _event(content="It is four"), _event(content=" o'clock."), _event(final=True, finish_reason="stop", tool_calls=())])
    assert said == []


# ------------------------------------------------------------------ the daemon's report, and the link
def test_what_became_of_the_pulse_is_written_into_its_turn(_clean):
    from backend.audio import mac_voice_loop as mvl

    async def speak(key, text):
        return True

    async def go():
        loop = mvl.VoiceLoop(speak=speak, processor=SimpleNamespace())
        async with turn_trace.turn(TURN, text="open the report"):
            await loop.handle("cue_played", {"request_id": "cue-" + TURN, "played_ms": 50.0}, b"")
        async with turn_trace.turn("t-two", text="what time is it"):
            await loop.handle("cue_dropped", {"request_id": "cue-t-two", "reason": "user_holds_floor"}, b"")
            lines = turn_trace.lines_sent()
        for _ in range(100):
            if _clean.exists() and len(_clean.read_text().splitlines()) == 2:
                return lines
            await asyncio.sleep(0.02)
    lines = asyncio.run(go())
    first, second = (json.loads(line) for line in _clean.read_text().splitlines())
    assert [(c["stage"], c["said"], c.get("why")) for c in first["feedback"]] == [("heard", True, None)]
    assert [(c["stage"], c["said"], c.get("why")) for c in second["feedback"]] == [("heard", False, "user_holds_floor")]
    assert lines == 0 and "first_sound" not in first["milestones"]            # a pulse is not a line


def test_the_link_asks_the_daemon_for_a_cue():
    from backend.audio.mac_audio_link import AudioDaemonLink

    sent = []

    async def _send(payload, binary=b""):
        sent.append(payload)
        return True
    link = AudioDaemonLink.__new__(AudioDaemonLink)
    link._send = _send
    assert asyncio.run(link.cue("cue-audiod-1")) is True
    assert sent == [{"type": "cue", "request_id": "cue-audiod-1", "kind": "heard"}]


def test_installing_the_voice_loop_gives_the_ladder_its_player(monkeypatch):
    from backend.audio import mac_voice_loop as mvl

    asked = []

    class Link:
        _config = None

        def on(self, kind, handler):
            pass

        async def speak(self, key, text):
            return True

        async def _send(self, payload, binary=b""):
            return True

        async def cue(self, request_id, kind="heard"):
            asked.append((request_id, kind))
            return True
    monkeypatch.setattr(mvl, "_warm_first_turn", lambda: asyncio.sleep(0))

    async def go():
        try:
            mvl.install(Link(), processor=SimpleNamespace())
        except Exception:  # noqa: BLE001 -- the parts of install after the player need a real daemon
            pass
        return await pf._PLAYER(pf.HEARD, "cue-t1") if pf._PLAYER is not None else None
    assert asyncio.run(go()) is True and asked == [("cue-t1", "heard")]


# ------------------------------------------------------------------ where the ladder begins
def _heard_by_the_loop(text):
    """Say *text* to a voice loop; what its command saw, and the pulses asked for."""
    from backend.audio import mac_voice_loop as mvl
    from backend.core import command_cancel as cc

    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    asked, seen = [], []

    async def player(kind, request_id):
        asked.append((kind, request_id))
        return True
    pf.cue_player(player)

    class Proc:
        async def process_command(self, text, request_id=""):
            seen.append((request_id, pf.current(), turn_trace._current() is not None))
            return {"response": "Done."}

    async def speak(key, text):
        return True

    async def go():
        loop = mvl.VoiceLoop(speak=speak, processor=Proc())
        await loop.handle("turn_end", {"utterance_id": "u1", "text": text})
        for _ in range(40):                                   # a command runs as its own task
            await asyncio.sleep(0.01)
        return pf.current()
    return asyncio.run(go()), seen, asked


def test_an_accepted_turn_binds_its_ladder_and_asks_for_its_pulse(monkeypatch):
    """In the voice loop, the moment a command is accepted: everything the
    command runs finds the one ladder, and the pulse is asked for under an
    id that names the turn."""
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")
    after, seen, asked = _heard_by_the_loop("open the report")
    [(command_id, ladder, traced)] = seen
    assert isinstance(ladder, Feedback) and traced is True and after is None
    assert asked == [(pf.HEARD, "cue-" + command_id)]


def test_words_that_were_not_for_jarvis_get_no_pulse(monkeypatch):
    """A pulse says "I heard you, and I am on it": speech in the room that
    was not addressed to JARVIS is neither."""
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "true")
    _after, seen, asked = _heard_by_the_loop("let me move the car so your mom can park")
    assert seen == [] and asked == []


def test_a_turn_started_with_no_voice_loop_around_it_binds_its_own_ladder(monkeypatch):
    from backend.core import voice_two_brain as vtb

    turn = vtb.VoiceTurn("open the report")

    async def run():
        return pf.current()
    monkeypatch.setattr(turn, "run", run)
    monkeypatch.setattr(turn, "ack", SimpleNamespace(arm=lambda: None, cancel=lambda: None))
    assert asyncio.run(turn.heard()) is turn.feedback
