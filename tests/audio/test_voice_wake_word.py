"""A turn the daemon hears counts only when it is addressed to an assistant.

2026-11-08, first live session: every sentence the microphone caught became a
command, including speech from a video ("find yourself operating or storing it
at night you use level two"). A turn now counts when it names an assistant by
the agent registry's wake words (JARVIS; Karen for O+V), or while a
conversation is under way: a command running or speaking, or within the
follow-up window after an assistant spoke.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_cancel as cc


class Proc:
    def __init__(self, hold: float = 0.0) -> None:
        self.hold = hold
        self.seen: List[str] = []

    async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
        self.seen.append(text)
        await asyncio.sleep(self.hold)
        return {"response": "Certainly."}


def loop_with(proc: Proc) -> mvl.VoiceLoop:
    async def speak(key: str, text: str) -> bool:
        return True

    return mvl.VoiceLoop(speak=speak, processor=proc, cutoff=lambda: Cutoff(0.1, "default"))


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    monkeypatch.delenv("JARVIS_VOICE_WAKE_REQUIRED", raising=False)
    monkeypatch.delenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", raising=False)


async def turn(vl: mvl.VoiceLoop, uid: str, text: str, *, wait: bool = True) -> None:
    """Deliver a turn_end; with *wait*, until every task it started is done
    (the loop runs each turn as its own task)."""
    await vl.handle("turn_end", {"utterance_id": uid, "text": text})
    while wait and vl._tasks:
        await asyncio.gather(*list(vl._tasks))


def outcome(vl: mvl.VoiceLoop, uid: str) -> str:
    return next(t["outcome"] for t in vl.turns if t.get("utterance_id") == uid)


def test_speech_nobody_addressed_is_not_a_command() -> None:
    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        await turn(vl, "u1", "find yourself operating or storing it at night you use level two")
        assert proc.seen == []
        assert outcome(vl, "u1") == "not_addressed"
    asyncio.run(go())


@pytest.mark.parametrize("text", [
    "hey jarvis how many minutes are there in four hours",
    "Jarvis, what time is it",
    "Karen, how is the soak going",     # O+V's voice
])
def test_naming_an_assistant_makes_it_a_command(text: str) -> None:
    async def go() -> None:
        proc = Proc()
        await turn(loop_with(proc), "u1", text)
        assert proc.seen == [text]
    asyncio.run(go())


@pytest.mark.parametrize("text", ["hey javis open safari", "jervis what time is it"])
def test_a_misspelling_of_the_name_does_not_count(text: str) -> None:
    """The registry lists the name, not its mishearings: a misspelling listed
    there is also one the recogniser is biased toward, and on 2026-11-19 it put
    "javis" and "jervis" into sentences that named nobody ("Travis has the keys")."""
    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        await turn(vl, "u1", text)
        assert proc.seen == [] and outcome(vl, "u1") == "not_addressed"
    asyncio.run(go())


def test_the_recogniser_is_biased_toward_the_name_and_no_misspelling_of_it() -> None:
    from backend.voice.asr_context import agent_phrases, normalize_phrase
    biased = {normalize_phrase(p) for p in agent_phrases()}
    assert "jarvis" in biased and not biased & {"javis", "jervis"}


def test_a_name_inside_another_word_does_not_count() -> None:
    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        await turn(vl, "u1", "the jarvisian approach to karenina")
        assert proc.seen == [] and outcome(vl, "u1") == "not_addressed"
    asyncio.run(go())


def test_a_follow_up_needs_no_name_inside_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", "5")

    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        await turn(vl, "u1", "jarvis what's the weather")
        await turn(vl, "u2", "and tomorrow?")
        assert proc.seen == ["jarvis what's the weather", "and tomorrow?"]
    asyncio.run(go())


def test_after_the_window_a_turn_must_name_an_assistant_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", "0.05")

    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        await turn(vl, "u1", "jarvis what's the weather")
        await asyncio.sleep(0.1)
        await turn(vl, "u2", "and tomorrow?")
        assert proc.seen == ["jarvis what's the weather"]
        assert outcome(vl, "u2") == "not_addressed"
    asyncio.run(go())


def test_a_zero_window_makes_every_turn_name_an_assistant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", "0")

    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        await turn(vl, "u1", "jarvis what's the weather")
        await turn(vl, "u2", "and tomorrow?")
        assert proc.seen == ["jarvis what's the weather"]
    asyncio.run(go())


def test_speech_while_a_command_runs_counts_without_a_name() -> None:
    """An interruption ("no, wait, do X") arrives while JARVIS is still at work."""
    async def go() -> None:
        proc = Proc(hold=0.2)
        vl = loop_with(proc)
        await turn(vl, "u1", "jarvis read me my messages", wait=False)
        await asyncio.sleep(0.05)
        assert vl.engaged()
        await turn(vl, "u2", "no wait, just the first one")
        assert proc.seen == ["jarvis read me my messages", "no wait, just the first one"]
    asyncio.run(go())


def test_an_assistant_finishing_speaking_opens_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", "5")

    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        assert not vl.engaged()
        await vl.handle("speech_finished", {"request_id": "boot-greeting#1"})
        assert vl.engaged()
        await turn(vl, "u1", "thanks")
        assert proc.seen == ["thanks"]
    asyncio.run(go())


def test_a_conversation_is_under_way_while_jarvis_is_still_speaking(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-11-15 08:29-08:31: a command returns when its lines are QUEUED;
    the window opened then ran out while a long reply was still being heard,
    and the user's answers without the wake word were ignored."""
    monkeypatch.setenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", "0.05")

    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        await turn(vl, "u1", "jarvis tell me about my day")              # returns at once: its line is queued
        await vl.handle("speech_started", {"request_id": "audiod-x#1"})
        await asyncio.sleep(0.1)                                         # past the window, JARVIS still speaking
        assert vl.engaged() and vl.session_active() == "JARVIS is speaking"
        await turn(vl, "u2", "yes sorry i did, can you open whatsapp")
        assert proc.seen[-1] == "yes sorry i did, can you open whatsapp"
    asyncio.run(go())


@pytest.mark.parametrize("end", ["speech_finished", "speech_stopped", "speech_dropped"])
def test_the_window_opens_when_jarvis_s_voice_ends_however_it_ends(end: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A barge-in STOPS the voice (speech_stopped): the words that stopped it,
    or the reply after it, need no name either."""
    monkeypatch.setenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", "5")

    async def go() -> None:
        proc = Proc()
        vl = loop_with(proc)
        await vl.handle("speech_started", {"request_id": "audiod-y#1"})
        await vl.handle(end, {"request_id": "audiod-y#1"})
        assert not vl._speaking and vl.engaged()
        await turn(vl, "u1", "okay can you open a whatsapp chat")
        assert proc.seen == ["okay can you open a whatsapp chat"]
    asyncio.run(go())


def test_a_lost_daemon_ends_what_it_was_playing() -> None:
    async def go() -> None:
        vl = loop_with(Proc())
        await vl.handle("speech_started", {"request_id": "audiod-z#1"})
        await vl.handle("link_down", {})
        assert not vl._speaking
    asyncio.run(go())


def test_the_requirement_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")

    async def go() -> None:
        proc = Proc()
        await turn(loop_with(proc), "u1", "what time is it")
        assert proc.seen == ["what time is it"]
    asyncio.run(go())


def test_status_reports_whether_a_conversation_is_under_way() -> None:
    vl = loop_with(Proc())
    s = vl.status()
    assert s["engaged"] is False and s["wake_required"] is True


def test_the_flags_are_registered_with_their_runtime_defaults() -> None:
    from backend.core.ouroboros.governance.flag_registry_seed import SEED_SPECS
    specs = {s.name: s for s in SEED_SPECS}
    assert specs["JARVIS_VOICE_WAKE_REQUIRED"].default is True and mvl.wake_required() is True
    assert specs["JARVIS_VOICE_FOLLOWUP_WINDOW_S"].default == mvl.followup_window_s()
