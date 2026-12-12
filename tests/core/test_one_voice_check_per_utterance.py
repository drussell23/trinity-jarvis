"""One voice check per utterance (live 2026-11-28: every turn was verified
twice -- the turn's own check, then ``tap_shadow.teach`` verifying the same
raw audio again; the consent bridge and a gate decision on another object of
the same audio could each ask once more).

* ``voice_gate.identified`` is the one place a voice is identified on a live
  path: every ask of the same audio and verifier shares ONE identification --
  while it is under way, and while the utterance's ``SpeakerCheck`` holds it.
* The last waiter to stop before it is answered stops it (a stopped turn stops
  its check); one caller giving up never stops it for another.
* The tap shadow and the consent bridge take the turn's identification.
* An AST guard: nothing else on a live path asks the verifier itself.
"""
from __future__ import annotations

import ast
import asyncio
import gc
import subprocess
import types
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pytest

from backend.core import voice_gate as vg
from backend.core.command_identity import Utterance, command_utterance
from backend.hud.voice_identity import Identification, Readiness, Verdict, template_of

REPO = Path(__file__).resolve().parents[2]
AUDIO = b"RIFF" + b"\x01\x02" * 800


class Voice:
    """The identity: counts each identification, optionally held until released."""

    def __init__(self, verdict: str = "verified", confidence: float = 0.9) -> None:
        self.verdict, self.confidence = verdict, confidence
        self.calls = 0
        self.cancelled = 0
        self.release = asyncio.Event()
        self.hold = False
        self.seen_as: List[Any] = []

    async def identify(self, audio: Any, sample: str = "") -> Identification:
        self.calls += 1
        self.seen_as.append((sample, command_utterance.get()))
        try:
            if self.hold:
                await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return Identification(verdict=self.verdict, confidence=self.confidence, speaker="Owner", sample=sample)

    def enrolled_speaker(self) -> str:
        return "Owner"


def said(audio: Any = AUDIO) -> Utterance:
    return Utterance(client="jarvis-audiod", audio=audio, mime_type="audio/wav", spoken=True)


# -- one identification of one audio ---------------------------------------------------------------------

def test_every_ask_of_the_same_audio_at_once_shares_one_identification() -> None:
    async def go() -> None:
        voice = Voice()
        voice.hold = True
        asks = [asyncio.ensure_future(vg.identified(AUDIO, utterance=said(), identity=voice)) for _ in range(5)]
        await asyncio.sleep(0)
        voice.release.set()
        answers = await asyncio.gather(*asks)
        assert voice.calls == 1 and all(a is answers[0] for a in answers)
    asyncio.run(go())


def test_a_held_check_answers_a_later_ask_of_its_audio_without_asking_again() -> None:
    async def go() -> None:
        voice = Voice()
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        first = await check.result()
        later = await vg.identified(AUDIO, utterance=said(), identity=voice)        # the tap shadow, consent
        assert voice.calls == 1 and later is first.identification
    asyncio.run(go())


def test_once_nothing_holds_it_another_ask_identifies_again() -> None:
    async def go() -> None:
        voice = Voice()
        await vg.identified(AUDIO, identity=voice)
        gc.collect()
        await vg.identified(AUDIO, identity=voice)
        assert voice.calls == 2
    asyncio.run(go())


@pytest.mark.parametrize("other", ["audio", "verifier"])
def test_other_audio_or_another_verifier_is_its_own_identification(other: str) -> None:
    async def go() -> None:
        voice, second = Voice(), Voice()
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        await check.result()
        if other == "audio":
            await vg.identified(b"OTHER" + AUDIO, identity=voice)
            assert voice.calls == 2
        else:
            await vg.identified(AUDIO, identity=second)
            assert voice.calls == 1 and second.calls == 1
    asyncio.run(go())


@pytest.mark.parametrize("audio", [None, b"", "not-bytes"])
def test_a_sample_that_is_not_audio_is_never_shared(audio: Any) -> None:
    async def go() -> None:
        voice = Voice()
        await asyncio.gather(vg.identified(audio, identity=voice), vg.identified(audio, identity=voice))
        assert voice.calls == 2 and vg.audio_digest(audio) == ""
    asyncio.run(go())


def test_the_digest_is_the_whole_samples_and_the_log_tag_its_first_eight() -> None:
    import hashlib
    assert vg.audio_digest(AUDIO) == hashlib.sha256(AUDIO).hexdigest()

    async def go() -> None:
        voice = Voice()
        utt = said()
        await vg.identified(AUDIO, utterance=utt, identity=voice)
        (sample, ctx), = voice.seen_as
        assert sample == hashlib.sha256(AUDIO).hexdigest()[:8] and ctx is utt     # judged AS the utterance
    asyncio.run(go())


def test_a_check_from_an_earlier_loop_is_not_answered_from() -> None:
    voice = Voice()
    held: Dict[str, Any] = {}

    async def first() -> None:
        held["check"] = vg.SpeakerCheck.begin(said(), identity=voice)
        await held["check"].result()

    async def second() -> None:
        await vg.identified(AUDIO, identity=voice)
    asyncio.run(first())
    asyncio.run(second())
    assert voice.calls == 2 and held["check"] is not None


# -- stopping ------------------------------------------------------------------------------------------------

def test_the_last_waiter_stopping_stops_the_identification() -> None:
    async def go() -> None:
        voice = Voice()
        voice.hold = True
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        await asyncio.sleep(0.01)
        check.cancel()
        await asyncio.sleep(0.01)
        assert voice.cancelled == 1
    asyncio.run(go())


def test_one_caller_giving_up_never_stops_it_for_another() -> None:
    async def go() -> None:
        voice = Voice()
        voice.hold = True
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        impatient = asyncio.ensure_future(asyncio.wait_for(vg.identified(AUDIO, identity=voice), timeout=0.01))
        with pytest.raises(asyncio.TimeoutError):
            await impatient
        assert voice.cancelled == 0
        voice.release.set()
        result = await check.result()
        assert result.identification is not None and voice.calls == 1
    asyncio.run(go())


def test_a_stopped_identification_is_asked_afresh() -> None:
    async def go() -> None:
        voice = Voice()
        voice.hold = True
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        await asyncio.sleep(0.01)
        check.cancel()
        await asyncio.sleep(0.01)
        voice.hold = False
        await vg.identified(AUDIO, identity=voice)
        assert voice.calls == 2
    asyncio.run(go())


# -- the callers that asked again --------------------------------------------------------------------------

def test_a_gate_decision_on_another_object_of_the_turns_audio_is_not_asked_again() -> None:
    async def go() -> None:
        voice = Voice()
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        with vg.speaker_scope(check):
            decision = await vg.VoiceGate(voice).admit(vg.Requirement(vg.Assurance.SPEAKER, "read"),
                                                       utterance=said())
        assert voice.calls == 1 and decision.verdict == "verified"
    asyncio.run(go())


def test_a_barge_in_of_audio_already_identified_shares_it() -> None:
    async def go() -> None:
        voice = Voice()
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        await vg.barge_in_match(AUDIO, identity=voice, utterance=said())
        await check.result()
        assert voice.calls == 1
    asyncio.run(go())


class Service:
    def __init__(self) -> None:
        self.verified: List[bytes] = []
        self.embedded: List[bytes] = []

    async def verify_speaker(self, audio: bytes, speaker: str) -> Dict[str, Any]:
        self.verified.append(audio)
        return {"verified": True, "confidence": 0.9, "marks": {"read": 0.2, "act": 0.27},
                "voiceprint_channel": "jarvis-audiod", "voiceprint_version": 4}

    async def _extract_speaker_embedding(self, audio: bytes) -> Any:
        self.embedded.append(audio)
        return np.ones(192, dtype=np.float32)


def identity_over(svc: Service) -> Any:
    async def identify(audio: bytes, sample: str = "") -> Identification:
        r = await svc.verify_speaker(audio, "Owner")
        return Identification(verdict=Verdict.VERIFIED.value, confidence=r["confidence"], speaker="Owner",
                              marks=r["marks"], template=template_of(r), sample=sample)
    return types.SimpleNamespace(readiness=Readiness.READY, _service=svc, enrolled_speaker=lambda: "Owner",
                                 identify=identify)


def test_the_tap_shadow_learns_from_the_turns_own_identification() -> None:
    from backend.voice_unlock import tap_shadow as ts
    ts.reset_tap_shadow()

    async def go() -> str:
        svc = Service()
        voice = identity_over(svc)
        utt = said()
        check = vg.SpeakerCheck.begin(utt, identity=voice)
        taught = await ts.teach(utt, b"PROCESSED", identity=voice)
        await check.result()
        assert svc.verified == [AUDIO] and svc.embedded == [b"PROCESSED"]       # verified ONCE
        return taught
    assert asyncio.run(go()) == "taught"
    assert ts.get_tap_shadow().status()["of"]["channel"] == "jarvis-audiod"
    ts.reset_tap_shadow()


def test_an_identification_carries_the_template_it_compared_with() -> None:
    assert template_of({"voiceprint_channel": "jarvis-audiod", "voiceprint_version": 4}) \
        == {"channel": "jarvis-audiod", "version": 4}
    assert template_of({"verified": True}) == {} and template_of(None) == {}


@pytest.mark.parametrize("verified", [True, False])
def test_the_identity_hands_on_the_template_it_compared_with(monkeypatch: pytest.MonkeyPatch, verified: bool) -> None:
    from backend.hud import voice_identity as vi

    class Svc:
        async def verify_speaker(self, audio: bytes, owner: str) -> Dict[str, Any]:
            return {"verified": verified, "confidence": 0.9 if verified else 0.1, "speaker_name": owner,
                    "marks": {"read": 0.2}, "voiceprint_channel": "jarvis-audiod", "voiceprint_version": 7}
    ident = vi.VoiceIdentity(service=Svc())
    ident._readiness = Readiness.READY
    monkeypatch.setattr(ident, "enrolled_speaker", lambda: "Owner")
    monkeypatch.setattr(vi, "voice_authority_enabled", lambda: True)
    monkeypatch.setattr(vi, "min_confidence", lambda: None)
    r = asyncio.run(ident.identify(AUDIO, sample="s"))
    assert r.verdict == (Verdict.VERIFIED if verified else Verdict.REJECTED).value
    assert r.template == {"channel": "jarvis-audiod", "version": 7}


def test_a_turns_check_taken_over_by_its_utterance_keeps_the_audios_answer() -> None:
    """The early check is dropped once the turn takes it: the turn's keeps the answer for the tap shadow."""
    async def go() -> None:
        voice = Voice()
        early = vg.SpeakerCheck.begin(said(), identity=voice)
        turn = early.for_utterance(said())
        del early
        await turn.result()
        gc.collect()
        await vg.identified(AUDIO, identity=voice)
        assert voice.calls == 1 and turn is not None
    asyncio.run(go())


def test_a_check_with_no_marks_of_its_own_reads_its_verifiers_owners(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.voice_unlock import voiceprint_calibration as vc
    asked: List[Any] = []
    real = vc.marks_in_context
    monkeypatch.setattr(vc, "marks_in_context", lambda speaker, channel: asked.append(speaker) or real(speaker, channel))

    class Nameless(Voice):
        async def identify(self, audio: Any, sample: str = "") -> Identification:
            self.calls += 1
            return Identification(verdict="verified", confidence=0.9, speaker="", sample=sample)

    async def go() -> None:
        await vg.SpeakerCheck.begin(said(), identity=Nameless()).result()
    asyncio.run(go())
    assert asked == ["Owner"]


def test_the_consent_bridge_takes_the_turns_identification(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.hud import consent_bridge, utterance_audio, voice_identity
    voice = Voice()
    voice.readiness = Readiness.READY
    held = types.SimpleNamespace(audio=AUDIO, digest="x")
    monkeypatch.setattr(voice_identity, "get_voice_identity", lambda: voice)
    monkeypatch.setattr(utterance_audio, "get_utterance_holder",
                        lambda: types.SimpleNamespace(claim=lambda: held, peek=lambda: held))

    async def go() -> Any:
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        ident = await consent_bridge.VoiceConsentProvider().decide(types.SimpleNamespace(capability="x"))
        assert ident is (await check.result()).identification
        return ident
    asyncio.run(go())
    assert voice.calls == 1


# -- nothing else asks the verifier itself ----------------------------------------------------------------

#: The one place a live voice is identified, and the enrollment's own check of
#: the sample it is enrolling (not a turn's).
IDENTIFIES = {("backend/core/voice_gate.py", "_ask"), ("backend/voice/voiceprint_enrollment.py", None)}
#: The packages a turn's voice passes through; in them only the identity
#: itself calls the verification service.
LIVE = ("backend/core/", "backend/audio/", "backend/hud/", "backend/voice_unlock/tap_shadow.py")
VERIFIES = {"backend/hud/voice_identity.py",
            # Other verifiers' own methods of the same name, not the identity's service:
            # the parked unlock mode's VBIA adapter (it reads the cached verdict) and the
            # PAVA physics check O+V's duplex hand-off runs on a window VBIA already gated.
            "backend/audio/mode_dispatcher.py", "backend/core/ouroboros/governance/comms/duplex/pava_handoff.py"}


def _tracked() -> List[str]:
    out = subprocess.run(["git", "ls-files", "-z", "backend"], cwd=REPO, capture_output=True, check=True)
    return [p for p in out.stdout.decode().split("\0") if p.endswith(".py")]


def _calls(tree: ast.AST, name: str):
    """(enclosing function, call) for each ``<x>.<name>(...)`` call."""
    def walk(node: ast.AST, fn: Any):
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr == name:
                yield fn
            yield from walk(child, inner)
    yield from walk(tree, None)


def test_only_the_shared_flight_identifies_a_voice_and_only_the_identity_verifies_one():
    identifies, verifies = set(), set()
    for rel in _tracked():
        try:
            tree = ast.parse((REPO / rel).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for fn in _calls(tree, "identify"):
            identifies.add((rel, fn if rel == "backend/core/voice_gate.py" else None))
        if rel.startswith(LIVE) and any(True for _ in _calls(tree, "verify_speaker")):
            verifies.add(rel)
    assert identifies == IDENTIFIES, sorted(identifies)
    assert verifies == VERIFIES, sorted(verifies)
