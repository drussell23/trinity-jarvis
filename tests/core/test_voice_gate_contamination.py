"""The voice gate: an echo-contaminated sample is UNCERTAIN, never a pass at a
lower bar; the barge-in fast match decides only whether speech is a turn."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from backend.core import voice_gate as vg
from backend.core.command_identity import Utterance


@dataclass
class Ident:
    verdict: str
    confidence: float
    speaker: str = "speaker_primary"
    detail: str = ""
    spoken_reason: str = ""


class Voice:
    def __init__(self, ident: Ident) -> None:
        self.ident, self.calls = ident, 0

    def enrolled_speaker(self) -> str:
        return "speaker_primary"

    async def identify(self, audio: Any, sample: str = "") -> Ident:
        self.calls += 1
        return self.ident

    async def liveness(self, audio: Any, **_: Any) -> Any:
        from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_AUTHENTIC
        return PHYSICS_AUTHENTIC, ""


@pytest.fixture(autouse=True)
def _pinned_marks(monkeypatch):
    """These tests are about the gate's FLOW. Its marks are derived per channel
    from measured scores (tests/voice/test_voiceprint_calibration.py); here they
    are pinned through the explicit operator overrides at the values the flow
    was written for (once the static VBI defaults)."""
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.85")
    monkeypatch.setenv("VBI_BORDERLINE_THRESHOLD", "0.75")
    monkeypatch.setenv("VBI_REJECTION_THRESHOLD", "0.60")
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(_tmp_vp(monkeypatch)))


def _tmp_vp(monkeypatch):
    import tempfile
    from backend.voice_unlock import voiceprint_ledger as _vl
    _vl.reset_voiceprint_ledger()
    return tempfile.mkdtemp(prefix="vp-")


@pytest.fixture(autouse=True)
def _enforce(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")


@pytest.fixture(autouse=True)
def _rejections_shown_reliable(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are about the gate's FLOW once an onset rejection counts.
    Whether one counts is its channel's record (tests/core/test_onset_record.py);
    here the record is taken to show it."""
    from backend.core import onset_record
    monkeypatch.setattr(onset_record, "rejection_standing",
                        lambda channel, level: onset_record.Standing(True, "PASS: shown (test)"))


def utt(contamination: Any, cutoff: float = 0.1) -> Utterance:
    return Utterance(client="jarvis-audiod", audio=b"RIFF....", spoken=True, contamination=contamination,
                     contamination_cutoff=cutoff, contamination_basis="calibrated")


def test_contaminated_is_uncertain_and_the_verifier_is_not_asked() -> None:
    voice = Voice(Ident("verified", 0.99))
    gate = vg.VoiceGate(identity=voice)
    d = asyncio.run(gate.admit(vg.Requirement(vg.Assurance.LIVE_SPEAKER, "acts"), utterance=utt(0.4)))
    assert d.outcome == vg.OUTCOME_CONFIRM and d.verdict == "contaminated"
    assert "say that again" in d.spoken.lower() and not d.proceed
    assert voice.calls == 0                                     # no lower bar, no score at all


def test_a_clean_sample_is_judged_at_the_full_bar() -> None:
    voice = Voice(Ident("verified", 0.99))
    d = asyncio.run(vg.VoiceGate(identity=voice).admit(vg.Requirement(vg.Assurance.SPEAKER, "reads"),
                                                       utterance=utt(0.02)))
    assert voice.calls == 1 and d.outcome == vg.OUTCOME_PASS


def test_conversation_needs_no_check_even_when_contaminated() -> None:
    d = asyncio.run(vg.VoiceGate(identity=Voice(Ident("verified", 0.9))).admit(
        vg.Requirement(vg.Assurance.NONE, "query"), utterance=utt(0.9)))
    assert d.outcome == vg.OUTCOME_PASS


def test_an_unmeasured_utterance_is_not_contaminated() -> None:
    assert not Utterance(client="web", spoken=True).contaminated
    assert not utt(None).contaminated and utt(0.1).contaminated     # at the cut-off counts


@pytest.mark.parametrize("ident,owner", [
    (Ident("verified", 0.95), True),
    (Ident("rejected", 0.05), False),     # clearly someone else (TV, another person)
    (Ident("rejected", 0.6), None),       # not decisive: the full gate decides the turn
    (Ident("not_ready", 0.0), None),
])
def test_barge_in_match(ident: Ident, owner: Any) -> None:
    v = asyncio.run(vg.barge_in_match(b"RIFF", identity=Voice(ident)))
    assert v.owner is owner
    assert v.drop_turn is (owner is False)


def test_barge_in_match_runs_as_its_utterance() -> None:
    """The verifier reads the capture channel (which voiceprint, which marks)
    from the utterance in context. An onset has no command around it, so the
    match must put its own utterance there -- and take it away again."""
    from backend.core.command_identity import command_utterance

    seen = []

    class Contextual(Voice):
        async def identify(self, audio: Any, sample: str = "") -> Ident:
            seen.append(command_utterance.get())
            return await super().identify(audio, sample)

    onset = Utterance(client="jarvis-audiod", audio=b"RIFF", spoken=True)
    v = asyncio.run(vg.barge_in_match(b"RIFF", identity=Contextual(Ident("verified", 0.95)), utterance=onset))
    assert v.owner is True and seen == [onset]
    assert command_utterance.get() is None
    # Without one (another caller) it runs as before: in whatever context it is called.
    asyncio.run(vg.barge_in_match(b"RIFF", identity=Contextual(Ident("verified", 0.95))))
    assert seen[-1] is None


def test_barge_in_level_is_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    assert vg.barge_in_level() is vg.Assurance.SPEAKER
    monkeypatch.setenv("JARVIS_VOICE_GATE_BARGE_IN_LEVEL", "live_speaker")
    assert vg.barge_in_level() is vg.Assurance.LIVE_SPEAKER
    monkeypatch.setenv("JARVIS_VOICE_GATE_BARGE_IN_LEVEL", "nonsense")
    assert vg.barge_in_level() is vg.Assurance.LIVE_SPEAKER     # a typo is the stricter level


def test_observe_mode_never_drops_a_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "observe")
    v = asyncio.run(vg.barge_in_match(b"RIFF", identity=Voice(Ident("rejected", 0.0))))
    assert v.owner is False and not v.drop_turn
