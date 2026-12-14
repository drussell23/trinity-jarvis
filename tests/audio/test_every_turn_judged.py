"""backend.audio.mac_voice_loop -- every turn is judged by who spoke it.

2026-11-25 22:29: in the follow-up window (JARVIS had just answered, so no
wake word was needed) television speech -- "she messages she must", the
speaker check REJECTED it at -0.00 -- was answered "Done." and opened
Messages. The window skipped the addressee check, and observe mode let the
rejected speaker act. Here the real voice loop runs each turn against a
stand-in verifier:

* the speaker is checked once, as the turn is accepted, while the command
  thinks; the turn's voice waits on the rule (``voice_gate.turns``);
* a turn nobody addressed, from a voice that is not the verified owner, is
  dropped: nothing is said, no cue sounds, nothing acts, the follow-up
  window is not held open by it;
* a rejected voice that named JARVIS hears only "say that again";
* the owner, verified, goes on as before -- in or out of the window.
"""
from __future__ import annotations

import asyncio
import struct
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_cancel as cc
from backend.core import progress_feedback
from backend.core import voice_gate as vg
from backend.core.command_identity import command_utterance, command_voice
from backend.hud import voice_identity as vi

MARKS = {"read": 0.75, "act": 0.85, "ask_from": 0.60}


def pcm(n: int = 1600, v: float = 0.1) -> bytes:
    return struct.pack(f"<{n}f", *([v] * n))


class Voice:
    """The verifier: one answer per utterance, counted; optionally slow."""

    def __init__(self, verdict: str, confidence: float, delay: float = 0.0) -> None:
        self.verdict, self.confidence, self.delay = verdict, confidence, delay
        self.calls = 0

    async def identify(self, audio: Optional[bytes], *, sample: str = "") -> vi.Identification:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if audio is None:
            return vi.Identification(verdict="no_audio", marks=dict(MARKS))
        return vi.Identification(verdict=self.verdict, confidence=self.confidence, speaker="speaker_primary",
                                 spoken_reason="That didn't sound like you.", marks=dict(MARKS))

    async def liveness(self, audio: Any, *, speaker: str, confidence: float) -> Tuple[str, str]:
        from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_AUTHENTIC
        return PHYSICS_AUTHENTIC, "live"

    def enrolled_speaker(self) -> str:
        return "speaker_primary"


class Proc:
    """The command processor: answers, and -- when *acts* -- first asks the
    gate to act, as every capability that changes the desktop does."""

    def __init__(self, reply: str = "Done.", *, acts: bool = False, think_s: float = 0.0) -> None:
        self.reply, self.acts, self.think_s = reply, acts, think_s
        self.seen: List[Dict[str, Any]] = []
        self.acted: List[str] = []
        self.stopped: List[str] = []

    async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
        self.seen.append({"text": text, "id": request_id, "utt": command_utterance.get(),
                          "voice": command_voice.get()})
        with cc.cancel_scope(request_id) as stop:
            try:
                if self.think_s:
                    await cc.race(asyncio.sleep(self.think_s))
                if self.acts:
                    decision = await vg.get_voice_gate().admit(
                        vg.Requirement(vg.Assurance.LIVE_SPEAKER, "capability open_for_user: acts"))
                    if decision.proceed:
                        self.acted.append(text)
                    else:
                        return {"response": decision.spoken}
                stop.checkpoint()
            except cc.CommandInterrupted:
                self.stopped.append(request_id)
                return {"interrupted": True, "response": ""}
        return {"response": self.reply}


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    vg.reset_voice_gate()
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "true")
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "observe")      # the default on the Mac
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.85")
    monkeypatch.setenv("VBI_BORDERLINE_THRESHOLD", "0.75")
    monkeypatch.setenv("VBI_REJECTION_THRESHOLD", "0.60")
    cues: List[Tuple[str, str]] = []

    async def player(stage: str, request_id: str) -> bool:
        cues.append((stage, request_id))
        return True
    monkeypatch.setattr(progress_feedback, "_PLAYER", player)
    yield cues
    vg.reset_voice_gate()
    cc.reset_cancellation_registry()


def world(monkeypatch: pytest.MonkeyPatch, voice: Voice, proc: Proc) -> Tuple[mvl.VoiceLoop, List[Tuple[str, str]]]:
    monkeypatch.setattr(vi, "get_voice_identity", lambda: voice)
    vg.reset_voice_gate()
    monkeypatch.setattr(vg, "get_voice_gate", lambda: vg.VoiceGate(voice))
    said: List[Tuple[str, str]] = []

    async def speak(key: str, text: str) -> bool:
        said.append((key, text))
        return True
    return mvl.VoiceLoop(speak=speak, processor=proc, cutoff=lambda: Cutoff(0.1, "default")), said


async def turn(vl: mvl.VoiceLoop, uid: str, text: str, *, audio: bool = True) -> None:
    if audio:
        await vl.handle("voice_sample", {"utterance_id": uid, "sample_rate": 16000,
                                         "contamination": {"coherent_fraction": 0.0, "basis": "no_reference"}},
                        pcm())
    await vl.handle("turn_end", {"utterance_id": uid, "text": text})


async def settle(rounds: int = 30) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0.01)


def in_conversation(vl: mvl.VoiceLoop) -> float:
    """JARVIS has just answered: the follow-up window is open. Its end."""
    vl._open_followup()
    return vl._followup_until


# ------------------------------------------------ the television, unaddressed
def test_room_speech_in_the_window_from_a_rejected_voice_says_and_does_nothing(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("rejected", -0.003), Proc(acts=True)
        vl, said = world(monkeypatch, voice, proc)
        until = in_conversation(vl)
        await turn(vl, "tv1", "she messages she must")
        await settle()
        assert said == [] and proc.acted == [] and _clean == []
        assert vl.turns[-1]["outcome"] == "speaker_drop"
        assert vl._followup_until == until                # it did not hold the window open
        assert voice.calls == 1                           # one check, reused by the act's own gate
    asyncio.run(go())


def test_a_dropped_turn_stops_its_command_without_waiting_for_it(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("rejected", -0.10), Proc(think_s=5.0)
        vl, said = world(monkeypatch, voice, proc)
        in_conversation(vl)
        t0 = time.monotonic()
        await turn(vl, "tv2", "the new york times started this")
        assert time.monotonic() - t0 < 1.0                # the turn ended on its rule, not on the command
        await settle()
        assert proc.stopped == [proc.seen[0]["id"]] and said == []
    asyncio.run(go())


def test_an_unaddressed_turn_without_its_audio_is_dropped(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("verified", 0.9), Proc(acts=True)
        vl, said = world(monkeypatch, voice, proc)
        in_conversation(vl)
        await turn(vl, "tv3", "yeah she is open it", audio=False)
        await settle()
        assert said == [] and proc.acted == [] and vl.turns[-1]["outcome"] == "speaker_drop"
    asyncio.run(go())


def test_an_unaddressed_uncertain_voice_is_dropped(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("verified", 0.70), Proc()           # below the read mark
        vl, said = world(monkeypatch, voice, proc)
        in_conversation(vl)
        await turn(vl, "tv4", "and like python like together")
        await settle()
        assert said == [] and vl.turns[-1]["outcome"] == "speaker_drop"
    asyncio.run(go())


def test_the_owner_verified_still_answers_in_the_window_without_the_name(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("verified", 0.90), Proc(reply="Moved it.", acts=True)
        vl, said = world(monkeypatch, voice, proc)
        until = in_conversation(vl)
        await turn(vl, "me1", "yes move it to your display")
        await settle()
        [seen] = proc.seen
        assert said == [(f"{seen['id']}#1", "Moved it.")] and proc.acted == ["yes move it to your display"]
        assert seen["utt"].addressed is False and vl.turns[-1]["outcome"] == "answered"
        assert vl._followup_until >= until                # an answered turn opens the window again
        assert [stage for stage, _ in _clean] == [progress_feedback.HEARD]
        assert voice.calls == 1
    asyncio.run(go())


def test_an_unaddressed_turn_gets_its_cue_only_once_its_speaker_is_let_through(monkeypatch, _clean) -> None:
    async def go() -> None:
        # The verdict (0.1 s) comes while the command still thinks (0.3 s):
        # the cue sounds then, before the reply -- never before the verdict.
        # (A verdict after the reply began earns no cue at all: a pulse after
        # a reply's first word is noise -- progress_feedback's own rule.)
        voice, proc = Voice("verified", 0.90, delay=0.1), Proc(think_s=0.3)
        vl, said = world(monkeypatch, voice, proc)
        in_conversation(vl)
        task = asyncio.ensure_future(turn(vl, "me2", "and the other one"))
        await asyncio.sleep(0.05)
        assert _clean == []                               # not before the verdict
        await asyncio.sleep(0.15)
        assert [stage for stage, _ in _clean] == [progress_feedback.HEARD] and said == []
        await task
        await settle()
        assert [text for _, text in said] == ["Done."]
    asyncio.run(go())


# ----------------------------------------------------- said TO JARVIS
def test_a_rejected_voice_that_named_jarvis_is_only_asked_again(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("rejected", 0.13), Proc(reply="Opened Messages.", acts=True)
        vl, said = world(monkeypatch, voice, proc)
        await turn(vl, "u1", "hey jarvis open messages")
        await settle()
        assert [text for _, text in said] == [vg.ASK_AGAIN] and proc.acted == []
        assert vl.turns[-1]["outcome"] == "speaker_ask_again"
    asyncio.run(go())


def test_the_reply_waits_for_the_verdict_and_never_comes_for_a_rejected_voice(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("rejected", 0.10, delay=0.15), Proc(reply="It is nine o'clock.")
        vl, said = world(monkeypatch, voice, proc)
        task = asyncio.ensure_future(turn(vl, "u2", "jarvis what time is it"))
        await asyncio.sleep(0.05)
        assert proc.seen and said == []                   # it thought meanwhile; nothing said yet
        await task
        await settle()
        assert [text for _, text in said] == [vg.ASK_AGAIN]
    asyncio.run(go())


def test_the_owner_named_jarvis_and_is_answered(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("verified", 0.90), Proc(reply="It is nine o'clock.")
        vl, said = world(monkeypatch, voice, proc)
        await turn(vl, "u3", "jarvis what time is it")
        await settle()
        assert [text for _, text in said] == ["It is nine o'clock."]
        assert proc.seen[0]["utt"].addressed is True and vl.turns[-1]["outcome"] == "answered"
    asyncio.run(go())


def test_a_named_turn_without_audio_is_answered_but_never_acts(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice = Voice("verified", 0.90)
        asking = Proc(reply="It is nine o'clock.")
        vl, said = world(monkeypatch, voice, asking)
        await turn(vl, "u4", "jarvis what time is it", audio=False)
        await settle()
        assert [text for _, text in said] == ["It is nine o'clock."]

        acting = Proc(acts=True)
        vl2, said2 = world(monkeypatch, voice, acting)
        await turn(vl2, "u5", "jarvis open messages", audio=False)
        await settle()
        assert acting.acted == [] and len(said2) == 1 and said2[0][1] != "Done."
    asyncio.run(go())


def test_a_turn_outside_any_conversation_still_needs_the_name(monkeypatch, _clean) -> None:
    async def go() -> None:
        voice, proc = Voice("verified", 0.99), Proc()
        vl, said = world(monkeypatch, voice, proc)
        await turn(vl, "x1", "open messages")
        await settle()
        assert proc.seen == [] and said == [] and voice.calls == 0
        assert vl.turns[-1]["outcome"] == "not_addressed"
    asyncio.run(go())


def test_the_gate_off_drops_unnamed_follow_ups(monkeypatch, _clean) -> None:
    # The operator turned the voice check off: there is no speaker to verify,
    # so a turn without the name is not taken on the window's word alone.
    async def go() -> None:
        monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "off")
        voice, proc = Voice("verified", 0.99), Proc()
        vl, said = world(monkeypatch, voice, proc)
        in_conversation(vl)
        await turn(vl, "o1", "and the other one")
        await turn(vl, "o2", "jarvis what time is it")
        await settle()
        assert [r["outcome"] for r in vl.turns] == ["speaker_drop", "answered"] and voice.calls == 0
    asyncio.run(go())


def test_a_dropped_turn_leaves_no_unsent_cue_and_no_unretrieved_fault(monkeypatch, _clean) -> None:
    # The cue of a dropped turn is never sent -- and its coroutine is closed,
    # not left to warn "never awaited"; a stopped command that then fails is
    # collected, not left to warn "exception was never retrieved".
    import gc
    import warnings

    class Faulty(Proc):
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            self.seen.append({"text": text, "id": request_id})
            await asyncio.sleep(0.05)
            raise RuntimeError("late fault after the stop")

    async def go() -> List[Dict[str, Any]]:
        unhandled: List[Dict[str, Any]] = []
        asyncio.get_running_loop().set_exception_handler(lambda _loop, ctx: unhandled.append(ctx))
        voice, proc = Voice("rejected", -0.2), Faulty()
        vl, said = world(monkeypatch, voice, proc)
        in_conversation(vl)
        await turn(vl, "tv9", "the new york times")
        await settle(20)
        assert said == [] and _clean == [] and vl.turns[-1]["outcome"] == "speaker_drop"
        return unhandled

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        unhandled = asyncio.run(go())
        gc.collect()
    assert unhandled == []
    assert not [w for w in caught if "never awaited" in str(w.message)]


def test_a_turn_cancelled_before_its_verdict_closes_its_unsent_cue(monkeypatch, _clean) -> None:
    # The turn itself is cancelled (shutdown) while its unaddressed cue still
    # waits for the verdict: the cancellation passes through and the cue is
    # closed, never sent and never left to warn "never awaited".
    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.9), Proc())
        judged: "asyncio.Future[Tuple[str, str]]" = asyncio.get_running_loop().create_future()
        closed: List[bool] = []

        class Cue:
            def __await__(self):
                raise AssertionError("an unsent cue was awaited")
                yield  # pragma: no cover

            def close(self) -> None:
                closed.append(True)
        shown: List[bool] = []
        waiter = asyncio.ensure_future(vl._once_admitted(judged, Cue(), lambda: shown.append(True)))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert closed == [True] and shown == [] and _clean == []
    asyncio.run(go())


# ----------------------------------------------- what a dropped turn leaves behind
def shown_world(monkeypatch):
    from backend.core import console_view, turn_trace, voice_activity, voice_surface
    seen: Dict[str, List[Any]] = {"published": [], "activity": [], "narrated": [], "outcome": []}
    real_publish = voice_surface.publish_turn
    monkeypatch.setattr(voice_surface, "publish_turn",
                        lambda role, text, **kw: (seen["published"].append((role, text)), real_publish(role, text, **kw)))
    monkeypatch.setattr(voice_activity, "note", lambda state, text="": seen["activity"].append((state, text)))
    monkeypatch.setattr(console_view, "narrate", lambda text, kind="": seen["narrated"].append(text))
    real_outcome = turn_trace.set_outcome
    monkeypatch.setattr(turn_trace, "set_outcome", lambda o: (seen["outcome"].append(o), real_outcome(o)))
    return seen


def test_a_dropped_turn_is_shown_nowhere_and_traced_as_dropped(monkeypatch, _clean) -> None:
    from backend.core import voice_activity, voice_surface
    seen = shown_world(monkeypatch)

    async def go() -> None:
        vl, said = world(monkeypatch, Voice("rejected", -0.3), Proc())
        in_conversation(vl)
        await turn(vl, "tv10", "the docking hundred")
        await settle()
    asyncio.run(go())
    assert not [p for p in seen["published"] if p[0] == voice_surface.USER]
    assert (voice_activity.THINKING, "the docking hundred") not in seen["activity"]
    assert seen["narrated"] == ["heard, not for JARVIS (3 words)"]          # a speaker not let through: no words
    assert seen["outcome"] == ["speaker_drop"]


def test_an_admitted_unaddressed_turn_is_shown_once_its_speaker_is_known(monkeypatch, _clean) -> None:
    from backend.core import voice_activity, voice_surface
    seen = shown_world(monkeypatch)

    async def go() -> None:
        vl, said = world(monkeypatch, Voice("verified", 0.9, delay=0.1), Proc(think_s=0.3))
        in_conversation(vl)
        task = asyncio.ensure_future(turn(vl, "me5", "and the other one"))
        await asyncio.sleep(0.05)
        assert (voice_surface.USER, "and the other one") not in seen["published"]
        await asyncio.sleep(0.15)
        assert (voice_surface.USER, "and the other one") in seen["published"]
        assert (voice_activity.THINKING, "and the other one") in seen["activity"]
        await task
    asyncio.run(go())


def test_a_named_turn_is_shown_at_once_and_a_rejected_one_is_asked_again_in_the_terminal(monkeypatch, _clean) -> None:
    from backend.core import voice_activity, voice_surface
    seen = shown_world(monkeypatch)

    async def go() -> None:
        vl, said = world(monkeypatch, Voice("rejected", 0.1, delay=0.1), Proc())
        task = asyncio.ensure_future(turn(vl, "u9", "jarvis open messages"))
        await asyncio.sleep(0.03)
        assert (voice_surface.USER, "jarvis open messages") in seen["published"]
        assert (voice_activity.THINKING, "jarvis open messages") in seen["activity"]
        await task
        await settle()
    asyncio.run(go())
    assert seen["narrated"] == ["heard, not sure it was you (3 words)"]
    assert seen["outcome"] == ["speaker_ask_again"]


# ------------------------------------------------- a turn that ends early
class Watched(Voice):
    """A verifier that notes when its one identification is cancelled."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.cancelled = 0

    async def identify(self, audio, *, sample: str = ""):
        try:
            return await super().identify(audio, sample=sample)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


def test_a_turn_whose_command_failed_first_stops_its_speaker_check(monkeypatch, _clean, caplog) -> None:
    import logging

    class Failing(Proc):
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            raise RuntimeError("the pipeline broke")

    async def go() -> None:
        voice = Watched("verified", 0.9, delay=1.0)
        vl, said = world(monkeypatch, voice, Failing())
        until = in_conversation(vl)
        with caplog.at_level(logging.INFO, logger="JARVIS.MacVoiceLoop"):
            await turn(vl, "f1", "jarvis do it")
            await settle()
        assert vl.turns[-1]["outcome"].startswith("failed") and said == []
        assert vl._followup_until == until                # a failed turn never reached its rule
        # Stopped while the loop runs -- not merely swept up when it closes --
        # and its rule, nobody's to wait on, never decided anything.
        assert voice.cancelled == 1
        assert not [r for r in caplog.records if r.getMessage().startswith("[VoiceLoop] turn addressed:")]
    asyncio.run(go())


def test_a_cancelled_turn_cancels_its_command(monkeypatch, _clean) -> None:
    stopped: List[str] = []

    class Long(Proc):
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                stopped.append(request_id)
                raise
            return {"response": "late"}

    async def go() -> None:
        vl, said = world(monkeypatch, Voice("verified", 0.9, delay=5.0), Long())
        await vl.handle("voice_sample", {"utterance_id": "c1", "sample_rate": 16000,
                                         "contamination": {"coherent_fraction": 0.0, "basis": "no_reference"}}, pcm())
        task = asyncio.ensure_future(vl._on_turn({"utterance_id": "c1", "text": "jarvis think hard"}))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await settle(5)
        assert len(stopped) == 1 and said == []
    asyncio.run(go())


# ------------------------------------------------------ the gated voice itself
def test_the_gated_voice_reports_each_line_as_played_or_not(monkeypatch, _clean) -> None:
    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.9), Proc())
        played: List[str] = []

        async def sink(text: str, source: str = "") -> bool:
            played.append(text)
            return True
        loop = asyncio.get_running_loop()
        drop = loop.create_future()
        drop.set_result((vg.TURN_DROP, "test"))
        assert await vl._behind(drop, sink)("not for you") is False
        go_on = loop.create_future()
        go_on.set_result((vg.TURN_PROCEED, "test"))
        assert await vl._behind(go_on, sink)("for you") is True
        assert played == ["for you"]
        pending = loop.create_future()
        waiter = asyncio.ensure_future(vl._behind(pending, sink)("waits"))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert not pending.cancelled() and played == ["for you"]   # the rule itself goes on
        stopped_rule = loop.create_future()
        stopped_rule.cancel()
        assert await vl._behind(stopped_rule, sink)("after a stopped rule") is False
    asyncio.run(go())
