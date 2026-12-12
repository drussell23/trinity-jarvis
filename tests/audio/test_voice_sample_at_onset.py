"""Who is speaking, asked while they still speak (live fix #7c).

The daemon now sends an utterance's voice sample as soon as its first window
is captured (``voice_sample_window_ms``), not once the turn is decided -- a
20 s turn read 6-12 s late had overwritten its own audio in the raw ring
(2026-11-25). The voice loop begins the ONE speaker check of the utterance
when that sample arrives -- only when the turn is likely JARVIS's -- and the
turn takes it over: identified once, before the words are final. The real
voice loop runs against the stand-in verifier of ``test_every_turn_judged``.
"""
from __future__ import annotations

import asyncio

from backend.audio import mac_audio_daemon
from backend.audio import mac_voice_loop as mvl
from backend.core import policy_file
from backend.core import voice_gate as vg
from tests.audio.test_every_turn_judged import Proc, Voice, _clean, in_conversation, pcm, settle, world  # noqa: F401

SAMPLE = {"sample_rate": 16000, "contamination": {"coherent_fraction": 0.0, "basis": "no_reference"}}


async def sample(vl: mvl.VoiceLoop, uid: str, v: float = 0.1, n: int = 1600) -> None:
    await vl.handle("voice_sample", {"utterance_id": uid, **SAMPLE}, pcm(n=n, v=v))


def test_in_a_conversation_the_speaker_is_checked_when_the_sample_arrives_and_the_turn_takes_it(monkeypatch, _clean):
    async def go() -> None:
        voice, proc = Voice("verified", 0.95), Proc(acts=True)
        vl, said = world(monkeypatch, voice, proc)
        in_conversation(vl)
        await vl.handle("speech_start", {"utterance_id": "u1"})
        await sample(vl, "u1")
        await settle()
        assert voice.calls == 1                           # identified while the user still speaks
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "open my notes"})
        await settle()
        assert voice.calls == 1                           # the turn and the act's own gate reuse it
        assert proc.acted == ["open my notes"] and said
    asyncio.run(go())


def test_without_a_conversation_the_check_waits_for_words_that_name_jarvis(monkeypatch, _clean):
    async def go() -> None:
        voice, proc = Voice("verified", 0.95), Proc()
        vl, _ = world(monkeypatch, voice, proc)
        await vl.handle("speech_start", {"utterance_id": "u2"})
        await sample(vl, "u2")
        await settle()
        assert voice.calls == 0                           # nothing yet says it is for JARVIS
        await vl.handle("transcript_partial", {"utterance_id": "u2", "text": "jarvis what is"})
        await settle()
        assert voice.calls == 1                           # now it does: asked at once
        await vl.handle("turn_end", {"utterance_id": "u2", "text": "jarvis what is on tomorrow"})
        await settle()
        assert voice.calls == 1 and proc.seen
    asyncio.run(go())


def test_room_speech_nobody_addressed_is_never_identified(monkeypatch, _clean):
    async def go() -> None:
        voice, proc = Voice("rejected", -0.01), Proc()
        vl, _ = world(monkeypatch, voice, proc)
        await vl.handle("speech_start", {"utterance_id": "tv"})
        await sample(vl, "tv")
        await vl.handle("transcript_partial", {"utterance_id": "tv", "text": "and in other news"})
        await vl.handle("turn_end", {"utterance_id": "tv", "text": "and in other news tonight"})
        await settle()
        assert voice.calls == 0 and proc.seen == [] and vl._early_checks == {}
    asyncio.run(go())


def test_a_turn_that_will_not_run_stops_the_check_begun_for_it(monkeypatch, _clean):
    async def go() -> None:
        voice, proc = Voice("verified", 0.95, delay=5.0), Proc()
        vl, _ = world(monkeypatch, voice, proc)
        in_conversation(vl)
        await vl.handle("speech_start", {"utterance_id": "u3"})
        await sample(vl, "u3")
        await settle(3)
        early = vl._early_checks["u3"]
        vl._drop_sample("u3")
        await settle(3)
        assert "u3" not in vl._early_checks and "u3" not in vl._samples
        assert early._task is not None and early._task.cancelled()
    asyncio.run(go())


def test_a_check_begun_on_other_audio_is_not_the_turns(monkeypatch, _clean):
    """The sample was replaced before the turn: the check begun on the old
    audio is stopped, and the turn's own audio is identified."""
    async def go() -> None:
        voice, proc = Voice("verified", 0.95, delay=5.0), Proc()
        vl, _ = world(monkeypatch, voice, proc)
        in_conversation(vl)
        await vl.handle("speech_start", {"utterance_id": "u4"})
        await sample(vl, "u4", v=0.1)
        await settle(3)
        early = vl._early_checks.pop("u4")
        vl._early_checks["u4"] = early                    # kept as begun...
        # ...but the sample is now other audio (a level alone is not: the sample is normalised).
        await sample(vl, "u4", v=0.2, n=3200)
        voice.delay = 0.0
        await vl.handle("turn_end", {"utterance_id": "u4", "text": "open my notes"})
        await settle()
        assert early._task is not None and early._task.cancelled()
        assert voice.calls == 2 and proc.seen
    asyncio.run(go())


def test_a_sample_waits_for_its_turn_while_the_user_is_still_heard(monkeypatch, _clean):
    async def go() -> None:
        monkeypatch.setenv("JARVIS_AUDIOD_SAMPLE_TTL_S", "0.1")
        voice, proc = Voice("verified", 0.95), Proc()
        vl, _ = world(monkeypatch, voice, proc)
        await vl.handle("speech_start", {"utterance_id": "long"})
        await sample(vl, "long")
        await sample(vl, "stale")                         # an utterance no longer heard
        vl._hearing.pop("stale", None)
        await asyncio.sleep(0.2)                          # past the TTL
        await sample(vl, "other")                         # any new sample prunes
        assert "long" in vl._samples                      # still being said: kept
        assert "stale" not in vl._samples                 # over, and past its TTL: gone
    asyncio.run(go())


def test_the_gate_takes_a_check_over_for_the_turns_own_utterance():
    """``for_utterance``: the same identification (one task), matched by the
    gate to the turn's own object."""
    async def go() -> None:
        settled = vg.SpeakerResult(vg.Standing.VERIFIED_OWNER, reason="test")
        first, turn_utt = object(), object()
        check = vg.SpeakerCheck(first, None, settled)
        taken = check.for_utterance(turn_utt)
        assert taken.utterance is turn_utt and await taken.result() is settled
        loop_task = asyncio.ensure_future(asyncio.sleep(0, result=settled))
        live = vg.SpeakerCheck(first, loop_task).for_utterance(turn_utt)
        assert live._task is loop_task and await live.result() is settled
    asyncio.run(go())


def test_the_window_is_set_in_the_policy_and_reaches_the_daemon():
    window = policy_file.section("audio_frontend")["voice_sample_window_ms"]
    assert window / 1000 >= mvl.verifier_min_s()               # never shorter than what the verifier can score
    assert float(mac_audio_daemon.frontend_env()["JARVIS_AUDIOD_VOICE_SAMPLE_WINDOW_MS"]) == float(window)
