"""Too little clear speech is not "not you" (Senses->O+V Step 1, item 2c).

Live 2026-11-28 the owner was refused on samples that held almost no voice
(one was 84% silence). Measured offline on the owner's own enrollment clips:
with 0.3 s of voice a tenth of them score below the "ask again" mark --
the owner would be told it was not them; from 0.5 s (the verifier's own
minimum, ``verifier_min_s``) none do.

* ``voice_gate.speech_quality``: the sample's voice from the capture's own
  spans (``Utterance.voiced_spans``); too short / no voice is a closed
  ``Shortfall``. The SNR is reported, never gated (operator 2026-11-28).
* ``_ask`` answers ``INSUFFICIENT_SPEECH`` WITHOUT running the verifier; the
  speech is on every answer (``Identification.speech``).
* Its standing is ``INSUFFICIENT_SPEECH``: never CONFIRMED_REJECTED; it binds
  as uncertainty does; the gate refuses (fails closed) at every level above
  NONE and asks again; nothing is taught.
* The turn rule: an everyday command goes on when addressed, is dropped when not.
* Voice approval holds the action and does not count the answer as an attempt.
"""
from __future__ import annotations

import asyncio
import io
import struct
import types
import wave
from typing import Any, List

import pytest

from backend.core import voice_gate as vg
from backend.core.command_identity import Utterance
from backend.hud.voice_identity import Identification, Verdict

RATE = 16000


def wav(seconds: float) -> bytes:
    n = int(seconds * RATE)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(struct.pack(f"<{n}h", *([1000] * n)))
    return buf.getvalue()


def said(seconds: float = 2.0, spans: Any = ((0, 16000),), snr: Any = 21.5, **kw: Any) -> Utterance:
    return Utterance(client="jarvis-audiod", audio=wav(seconds), mime_type="audio/wav", spoken=True,
                     addressed=True, voiced_spans=spans,
                     sample_acoustics={} if snr is None else {"snr_db": snr}, **kw)


class Voice:
    def __init__(self, verdict: str = "verified", confidence: float = 0.9) -> None:
        self.verdict, self.confidence, self.calls = verdict, confidence, 0

    async def identify(self, audio: Any, sample: str = "") -> Identification:
        self.calls += 1
        return Identification(verdict=self.verdict, confidence=self.confidence, speaker="Owner", sample=sample,
                              marks={"read": 0.5, "act": 0.6, "ask_from": 0.2})

    def enrolled_speaker(self) -> str:
        return "Owner"

    async def liveness(self, audio: Any, *, speaker: str, confidence: float):
        return "authentic", ""


# -- how much clear speech --------------------------------------------------------------------------------

@pytest.mark.parametrize("spans,shortfall", [
    (((0, 4800),), vg.Shortfall.TOO_SHORT),                       # 0.3 s of voice
    (((0, 3000), (6000, 7000)), vg.Shortfall.TOO_SHORT),          # 0.25 s in two pieces
    ((), vg.Shortfall.MOSTLY_SILENCE),                            # the capture heard no voice
    (((5000, 5000),), vg.Shortfall.MOSTLY_SILENCE),
    (((0, 8000),), None),                                         # 0.5 s: the verifier's own minimum
    (((0, 6000), (8000, 10000)), None),                           # 0.5 s in two pieces
])
def test_too_little_voice_is_a_named_shortfall(spans: Any, shortfall: Any) -> None:
    q = vg.speech_quality(said(spans=spans))
    assert q is not None and q.shortfall is shortfall and q.sample_ms == 2000.0


def test_what_is_reported_of_a_sample() -> None:
    q = vg.speech_quality(said(spans=((0, 8000), (16000, 24000)), snr=17.25))
    assert q.as_dict() == {"voiced_ms": 1000.0, "sample_ms": 2000.0, "voiced_fraction": 0.5, "snr_db": 17.25,
                           "shortfall": None}
    assert vg.speech_quality(said(snr=None)).snr_db is None
    assert vg.speech_quality(said(snr="loud")).snr_db is None
    assert vg.SpeechQuality(0.0, 0.0).voiced_fraction == 0.0


def test_the_bar_is_the_verifiers_own_minimum(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_VERIFY_MIN_S", "1.0")
    assert vg.speech_quality(said(spans=((0, 8000),))).shortfall is vg.Shortfall.TOO_SHORT
    monkeypatch.setenv("JARVIS_VOICE_VERIFY_MIN_S", "0.4")
    assert vg.speech_quality(said(spans=((0, 6400),))).shortfall is None


@pytest.mark.parametrize("utterance", [
    said(spans=None),                                             # the capture did not say
    Utterance(client="x", audio=b"not a wav", spoken=True, voiced_spans=((0, 10),)),
    Utterance(client="x", audio=None, spoken=True, voiced_spans=((0, 10),)),
    None,
])
def test_a_sample_whose_voice_is_not_known_is_judged_as_before(utterance: Any) -> None:
    assert vg.speech_quality(utterance) is None


# -- not run, not "not you" -------------------------------------------------------------------------------

def test_too_little_speech_is_answered_without_the_verifier() -> None:
    async def go() -> Any:
        voice = Voice()
        utt = said(spans=((0, 4800),))
        ident = await vg.identified(utt.audio, utterance=utt, identity=voice)
        return voice, ident
    voice, ident = asyncio.run(go())
    assert voice.calls == 0 and ident.verdict == Verdict.INSUFFICIENT_SPEECH.value and not ident.approves
    assert ident.speech["shortfall"] == "too_short" and ident.speech["voiced_ms"] == 300.0
    assert "300 ms voiced of 2000 ms" in ident.detail and ident.sample == vg.audio_digest(said().audio)[:8]
    assert ident.spoken_reason.startswith("I didn't catch enough clear speech")


def test_enough_speech_is_verified_with_its_speech_on_the_answer() -> None:
    async def go() -> Any:
        voice = Voice()
        utt = said(spans=((0, 16000),))
        return voice, await vg.identified(utt.audio, utterance=utt, identity=voice)
    voice, ident = asyncio.run(go())
    assert voice.calls == 1 and ident.verdict == "verified" and ident.speech["voiced_ms"] == 1000.0
    assert ident.speech["snr_db"] == 21.5 and ident.speech["shortfall"] is None


def test_a_sample_of_unknown_voice_is_verified_and_says_nothing_of_its_speech() -> None:
    async def go() -> Any:
        voice = Voice()
        utt = said(spans=None)
        return voice, await vg.identified(utt.audio, utterance=utt, identity=voice)
    voice, ident = asyncio.run(go())
    assert voice.calls == 1 and ident.speech == {}


def test_an_answer_that_is_not_a_dataclass_is_handed_on_as_it_is() -> None:
    class Bare:
        verdict, confidence = "verified", 0.9

    class Odd(Voice):
        async def identify(self, audio: Any, sample: str = "") -> Any:
            return Bare()

    async def go() -> Any:
        utt = said()
        return await vg.identified(utt.audio, utterance=utt, identity=Odd())
    assert isinstance(asyncio.run(go()), Bare)


def test_its_standing_is_its_own_and_never_a_rejection() -> None:
    ident = Identification(verdict=Verdict.INSUFFICIENT_SPEECH.value, confidence=0.0)
    marks = {"read": 0.5, "ask_from": 0.2}
    assert vg.standing_of(ident, marks) is vg.Standing.INSUFFICIENT_SPEECH
    assert vg.standing_of(ident, {}) is vg.Standing.INSUFFICIENT_SPEECH              # whatever the marks
    S, A = vg.Standing.INSUFFICIENT_SPEECH, vg.Assurance
    assert vg._binding(S, A.LIVE_SPEAKER, True) and vg._binding(S, A.SPEAKER, False)
    assert not vg._binding(S, A.SPEAKER, True) and not vg._binding(S, A.NONE, False)


@pytest.mark.parametrize("level", [vg.Assurance.SPEAKER, vg.Assurance.LIVE_SPEAKER])
def test_the_gate_fails_closed_and_asks_again(monkeypatch: pytest.MonkeyPatch, level: Any) -> None:
    monkeypatch.setattr(vg, "gate_mode", lambda: vg.MODE_ENFORCE)
    taught: List[Any] = []
    monkeypatch.setattr(vg, "_teach", lambda u, d: taught.append(d))

    async def go() -> Any:
        voice = Voice()
        utt = said(spans=((0, 3200),))
        return voice, await vg.VoiceGate(voice).admit(vg.Requirement(level, "send a message"), utterance=utt)
    voice, d = asyncio.run(go())
    assert d.outcome == vg.OUTCOME_REFUSE and not d.proceed and d.spoken == vg.NOT_ENOUGH_SPEECH
    assert d.standing == vg.Standing.INSUFFICIENT_SPEECH.value and "not enough clear speech" in d.reason
    assert d.verdict == Verdict.INSUFFICIENT_SPEECH.value and voice.calls == 0 and taught == []
    assert "not you" not in d.spoken.lower() and "didn't sound like you" not in d.spoken.lower()


def test_a_conversation_level_turn_is_not_held_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vg, "gate_mode", lambda: vg.MODE_ENFORCE)

    async def go() -> Any:
        return await vg.VoiceGate(Voice()).admit(vg.Requirement(vg.Assurance.NONE, "chat"),
                                                 utterance=said(spans=((0, 3200),)))
    assert asyncio.run(go()).outcome == vg.OUTCOME_PASS


def test_the_turn_check_says_so_and_the_turn_goes_on_only_when_addressed() -> None:
    async def go() -> Any:
        return await vg.SpeakerCheck.begin(said(spans=()), identity=Voice()).result()
    result = asyncio.run(go())
    assert result.standing is vg.Standing.INSUFFICIENT_SPEECH and "mostly_silence" in result.reason
    assert vg.turn_rule(vg.Standing.INSUFFICIENT_SPEECH, addressed=True)[0] == vg.TURN_PROCEED
    assert vg.turn_rule(vg.Standing.INSUFFICIENT_SPEECH, addressed=False)[0] == vg.TURN_DROP


def test_without_a_policy_row_it_is_closed_like_any_unknown_voice(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"turns": {"addressed": {}, "unaddressed": {}}})
    assert vg.turn_rule(vg.Standing.INSUFFICIENT_SPEECH, addressed=True)[0] == vg.TURN_ASK_AGAIN
    assert vg.turn_rule(vg.Standing.INSUFFICIENT_SPEECH, addressed=False)[0] == vg.TURN_DROP


# -- a voice approval holds --------------------------------------------------------------------------------

def test_a_voice_approval_holds_and_does_not_count_an_answer_with_too_little_speech(monkeypatch):
    from backend.core import voice_approval as va
    from backend.core.ouroboros.governance.approval_provider import ApprovalStatus
    from tests.core.test_part5_pr4 import HOLD, _approval, _utterance

    provider, surface = _approval(monkeypatch, HOLD)
    answers = iter([vg.NOT_ENOUGH_SPEECH, None])

    async def owner(_utterance, level=None):
        return next(answers)
    monkeypatch.setattr(va.VoiceApprovalProvider, "_owner_spoke", staticmethod(owner))
    context = types.SimpleNamespace(op_id="op-1", description="send the message", intake_evidence_json="")

    async def go():
        rid = await provider.request(context)
        waiting = asyncio.ensure_future(provider.await_decision(rid, 5.0))
        await asyncio.sleep(0.05)
        code = provider._requests[rid].code
        await provider.handle_turn(_utterance(), " ".join(code))
        entry = provider._requests[rid]
        held = (entry.attempts, entry.result, waiting.done())
        await provider.handle_turn(_utterance(), " ".join(code))
        return held, await waiting, code
    (attempts, result, done), outcome, code = asyncio.run(go())
    assert attempts == 0 and result is None and not done                         # held, not counted
    assert any(line.startswith(vg.NOT_ENOUGH_SPEECH) and "cancel" in line for line in surface.said)
    assert outcome.status == ApprovalStatus.APPROVED


def test_a_decision_with_no_pass_mark_is_logged_never_raised(caplog: pytest.LogCaptureFixture) -> None:
    import logging
    d = vg.GateDecision(vg.Assurance.SPEAKER, vg.OUTCOME_REFUSE, "why", mode=vg.MODE_ENFORCE, pass_at=None)
    with caplog.at_level(logging.INFO, logger="backend.core.voice_gate"):
        vg.VoiceGate._log(d, vg.Requirement(vg.Assurance.SPEAKER, "x"))
        vg.VoiceGate._log(vg.GateDecision(vg.Assurance.SPEAKER, vg.OUTCOME_PASS, "ok", pass_at=0.5),
                          vg.Requirement(vg.Assurance.SPEAKER, "x"))
    assert "need=- " in caplog.text and "need=0.50 " in caplog.text
