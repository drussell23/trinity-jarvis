"""What the voice loop does with an interruption's exact delta (what was heard,
what was left unsaid) and with words that only acknowledge ("uh-huh")."""
from __future__ import annotations

import asyncio
import types
from typing import Any, List, Tuple

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.core import command_cancel as cc
from backend.core import voice_two_brain as tb
from backend.voice import backchannel as bc
from tests.audio.test_mac_voice_loop import Proc, loop_with, settle


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    tb.reset_turn_memory()
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")
    for name in (bc.ENABLED_ENV, bc.PHRASES_ENV, bc.MAX_WORDS_ENV, bc.MAX_MS_ENV):
        monkeypatch.delenv(name, raising=False)


# -- the words ------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["yeah", "Uh-huh.", "mm-hmm", "Right.", "okay, okay", "Yeah, right.", "I see",
                                  "oh wow", "All right.", "got it", "Mhm."])
def test_words_that_only_show_listening_are_an_acknowledgement(text: str) -> None:
    assert bc.read(text).acknowledges, text


@pytest.mark.parametrize("text", ["stop", "no", "wait", "yeah stop", "okay but make it four", "hold on",
                                  "Jarvis", "yeah jarvis", "what", "right click the file", "okay send it",
                                  "no no no", "", "   ", "yes please do that now thanks a lot"])
def test_anything_that_asks_objects_or_names_is_a_request(text: str) -> None:
    assert not bc.read(text).acknowledges, text


def test_after_a_question_even_yeah_is_an_answer() -> None:
    assert bc.read("yeah").acknowledges
    reading = bc.read("yeah", asked=True)
    assert not reading.acknowledges and "answers" in reading.reason
    assert bc.asks("Should I send it?") and bc.asks('Did you mean "Sam"?') and not bc.asks("I sent it.")


def test_long_speech_is_never_only_an_acknowledgement(monkeypatch: pytest.MonkeyPatch) -> None:
    assert bc.read("yeah", speech_ms=400).acknowledges
    assert not bc.read("yeah", speech_ms=4000).acknowledges
    monkeypatch.setenv(bc.MAX_MS_ENV, "5000")
    assert bc.read("yeah", speech_ms=4000).acknowledges
    monkeypatch.setenv(bc.MAX_WORDS_ENV, "1")
    assert not bc.read("yeah yeah").acknowledges


def test_the_phrases_and_the_switch_are_the_operators(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(bc.PHRASES_ENV, "ja, genau , na klar")
    assert bc.read("Genau.").acknowledges and bc.read("na klar ja").acknowledges
    assert not bc.read("yeah").acknowledges                 # the list was replaced, not added to
    monkeypatch.delenv(bc.PHRASES_ENV)
    assert bc.read("yeah").acknowledges
    monkeypatch.setenv(bc.ENABLED_ENV, "false")
    assert not bc.read("yeah").acknowledges
    assert bc.status()["enabled"] is False


# -- the delta of an interruption -----------------------------------------------------------------

def test_what_was_left_unsaid_is_the_rest_of_the_cut_line_and_every_line_behind_it() -> None:
    tracker = mvl.HeardTracker()
    tracker.sent("c1", "c1#1", "You have three meetings tomorrow.")
    tracker.sent("c1", "c1#2", "The first is at nine with Sam.")
    tracker.sent("c1", "c1#3", "Shall I move it?")
    tracker.finished("c1#1")
    unsaid, resay = tracker.unheard("c1#2", "The first is")
    assert unsaid == "at nine with Sam. Shall I move it?"
    assert resay == "The first is at nine with Sam. Shall I move it?"      # from the start of the cut line
    assert tracker.heard("c1#2", "The first is") == ("c1", "You have three meetings tomorrow. The first is")
    # Cut before a word of it was heard; cut at its very end with nothing behind it.
    assert tracker.unheard("c1#2", "") == (resay, resay)
    assert tracker.unheard("c1#3", "Shall I move it?") == ("", "")
    # Heard words that are not the line's own beginning: nothing is guessed, the whole line is unsaid.
    assert tracker.unheard("c1#3", "Should we")[0] == "Shall I move it?"
    assert tracker.unheard("nobody#1", "x") == ("", "")


def _barge(vl: mvl.VoiceLoop, key: str, heard: str, uid: str = "u-over") -> None:
    vl._on_barge_in({"request_id": key, "heard_text": heard, "word_index": len(heard.split()) - 1,
                     "utterance_id": uid})


def test_a_barge_in_records_what_was_heard_and_what_was_not() -> None:
    async def go() -> None:
        proc = Proc(sentences=("You have three meetings.", "The first is at nine."), hold=0.2)
        vl, said = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what is on tomorrow"})
        while len(said) < 2:
            await asyncio.sleep(0.01)
        cmd = proc.seen[0]["id"]
        await vl.handle("speech_finished", {"request_id": f"{cmd}#1"})
        _barge(vl, f"{cmd}#2", "The first")
        record = cc.heard_record(cmd)
        assert record.text == "You have three meetings. The first"
        assert record.unsaid == "is at nine." and record.resay == "The first is at nine."
        await settle()
    asyncio.run(go())


def test_a_reply_cut_after_its_command_returned_is_still_noted_for_the_next_turn() -> None:
    """A command returns when its lines are queued: a barge-in on a line still
    playing finds nothing running to say what was cut. The turn memory is told."""
    async def go() -> None:
        proc = Proc(reply="Your first meeting is at nine with Sam.")
        vl, said = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what is first tomorrow"})
        await settle()
        cmd = proc.seen[0]["id"]
        assert not vl._running and tb.turn_memory().interrupted_note() is None
        _barge(vl, f"{cmd}#1", "Your first meeting")
        note = tb.turn_memory().interrupted_note()
        assert note is not None and note.turn_id == cmd and note.deep is None
        assert (note.voiced, note.unsaid) == ("Your first meeting", "is at nine with Sam.")
        assert note.resay == "Your first meeting is at nine with Sam."
        notes = tb.turn_memory().context_notes()
        assert 'after hearing: "Your first meeting"' in notes and 'not yet said when they spoke: "is at nine with Sam."' in notes
    asyncio.run(go())


# -- acknowledgements at a turn -------------------------------------------------------------------

def test_an_acknowledgement_that_interrupted_nothing_is_not_a_command() -> None:
    async def go() -> None:
        proc = Proc()
        vl, said = loop_with(proc)
        await vl.handle("voice_sample", {"utterance_id": "u1", "sample_rate": 16000}, b"\x00" * 6400)
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "Uh-huh.", "speech_ms": 350})
        await settle()
        assert proc.seen == [] and said == []
        assert vl.turns[-1]["outcome"] == "acknowledged" and vl.acknowledgements == {"no_turn": 1}
        assert "u1" not in vl._samples                                   # its audio is not kept waiting
        await vl.handle("turn_end", {"utterance_id": "u2", "text": "okay open Notes"})
        await settle()
        assert [s["text"] for s in proc.seen] == ["okay open Notes"]      # more than an acknowledgement: a turn
    asyncio.run(go())


def test_after_jarvis_asks_yeah_is_the_answer_and_runs() -> None:
    async def go() -> None:
        proc = Proc(reply="Shall I send it?")
        vl, _ = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "email Sam I am late"})
        await settle()
        # The user heard the question before answering it (a reply nobody
        # has heard yet would be taken over by the next turn instead).
        asked = f"{proc.seen[0]['id']}#1"
        await vl.handle("speech_started", {"request_id": asked})
        await vl.handle("speech_finished", {"request_id": asked})
        await vl.handle("turn_end", {"utterance_id": "u2", "text": "Yeah."})
        await settle()
        assert [s["text"] for s in proc.seen] == ["email Sam I am late", "Yeah."]
        assert vl.acknowledgements == {}
    asyncio.run(go())


def test_an_acknowledgement_that_stopped_jarvis_becomes_the_turn_that_goes_on() -> None:
    async def go() -> None:
        proc = Proc(reply="Your first meeting is at nine with Sam.")
        vl, _ = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what is first tomorrow"})
        await settle()
        cmd = proc.seen[0]["id"]
        _barge(vl, f"{cmd}#1", "Your first meeting", uid="u2")
        await vl.handle("turn_end", {"utterance_id": "u2", "text": "Yeah.", "speech_ms": 300})
        await settle()
        assert [s["text"] for s in proc.seen] == ["what is first tomorrow", "Yeah."]
        assert proc.seen[1]["utt"].acknowledges == cmd                    # the turn knows what it only acknowledged
        assert proc.seen[0]["utt"].acknowledges == ""
        assert vl.acknowledgements == {"went_on": 1}
        # A request that stopped him is a turn like any other.
        cmd2 = proc.seen[1]["id"]
        _barge(vl, f"{cmd2}#1", "Your", uid="u3")
        await vl.handle("turn_end", {"utterance_id": "u3", "text": "no stop"})
        await settle()
        assert proc.seen[2]["utt"].acknowledges == ""
    asyncio.run(go())


def test_a_question_that_was_never_heard_asked_nothing() -> None:
    """The reply's second line asks -- but it was cut in the first. What the
    user heard asked them nothing, so their "yeah" only acknowledges; cut IN
    the question, it is an answer."""
    async def go(heard_key: int, heard: str) -> str:
        proc = Proc(sentences=("It is at nine.", "Shall I move it?"))
        vl, said = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "when is the review"})
        await settle()
        cmd = proc.seen[0]["id"]
        if heard_key == 2:
            await vl.handle("speech_finished", {"request_id": f"{cmd}#1"})
        _barge(vl, f"{cmd}#{heard_key}", heard, uid="u2")
        await vl.handle("turn_end", {"utterance_id": "u2", "text": "yeah", "speech_ms": 300})
        await settle()
        return proc.seen[1]["utt"].acknowledges
    cmd_first = asyncio.run(go(1, "It is"))
    assert cmd_first != ""                                   # only an acknowledgement: JARVIS goes on
    assert asyncio.run(go(2, "Shall I move it?")) == ""      # they heard the question: this answers it


def test_with_the_filter_off_every_utterance_is_a_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(bc.ENABLED_ENV, "false")

    async def go() -> None:
        proc = Proc()
        vl, _ = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "uh-huh"})
        await settle()
        assert [s["text"] for s in proc.seen] == ["uh-huh"]
    asyncio.run(go())


# -- acknowledgements at a held onset: JARVIS never stops ------------------------------------------

def _held(owner: Any, partial: str, *, paused: bool = False, asked: str = "") -> Tuple[List[Tuple[str, str, str]], mvl.VoiceLoop]:
    sent: List[Tuple[str, str, str]] = []

    async def go() -> mvl.VoiceLoop:
        async def matcher(_audio: Any) -> Any:
            return types.SimpleNamespace(owner=owner, reason="test", drop_turn=False)

        vl, _ = loop_with(Proc(), matcher=matcher)

        async def verdict(barge_id: str, decision: str, speaker: str) -> bool:
            sent.append((barge_id, decision, speaker))
            return True
        vl.barge_verdict = verdict
        vl._last_line = asked
        if partial:
            await vl.handle("transcript_partial", {"utterance_id": "b1", "text": partial})
        await vl._on_candidate({"utterance_id": "b1", "barge_id": "b1", "stop": "pending", "paused": paused}, b"")
        return vl
    return sent, asyncio.run(go())


def test_a_held_onset_whose_words_only_acknowledge_is_answered_resume() -> None:
    sent, vl = _held(True, "Uh-huh")
    assert sent == [("b1", "resume", "owner")]            # he keeps speaking; the owner's voice is not taught as echo
    assert vl.acknowledgements == {"jarvis_kept_speaking": 1} and vl.pending_verdicts["resume"] == 1
    sent, _ = _held(None, "yeah", paused=True)            # paused for it, could not tell who: still only "yeah"
    assert sent == [("b1", "resume", "unknown")]


def test_a_held_onset_that_asks_for_something_still_stops_him() -> None:
    assert _held(True, "yeah stop")[0] == [("b1", "stop", "owner")]
    assert _held(True, "wait")[0] == [("b1", "stop", "owner")]
    assert _held(True, "")[0] == [("b1", "stop", "owner")]                    # no word yet: the voice decides, as before
    assert _held(True, "yeah", asked="Shall I send it?")[0] == [("b1", "stop", "owner")]   # an answer
    assert _held(False, "wait")[0] == [("b1", "resume", "other")]             # someone else: as before
