"""The tap shadow: the root voiceprint as the echo-cancelled tap hears the
owner, learned in memory from turns the ROOT verified on the raw tap."""
from __future__ import annotations

import asyncio
import types
from typing import Any, Dict, List, Optional

import numpy as np
import pytest

from backend.core.command_identity import CaptureDevice, Utterance, command_utterance, utterance_scope
from backend.hud.voice_identity import Identification, Readiness, Verdict, template_of
from backend.voice_unlock import tap_shadow as ts
from backend.voice_unlock.voiceprint_ledger import cosine

DIM = 32
MIC = CaptureDevice(name="MacBook Pro Microphone", uid="BuiltIn", transport="built_in")


def unit(v: Any) -> np.ndarray:
    v = np.asarray(v, dtype=np.float64)
    return v / np.linalg.norm(v)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch):
    ts.reset_tap_shadow()
    monkeypatch.delenv("JARVIS_VOICE_TAP_SHADOW_ENABLED", raising=False)
    monkeypatch.delenv("JARVIS_VOICE_TAP_SHADOW_MIN_TURNS", raising=False)
    yield
    ts.reset_tap_shadow()


def world(seed: int = 1):
    """A root template, and what the processed tap does to this speaker: a
    fixed shift plus a little per-utterance variation."""
    rng = np.random.default_rng(seed)
    root = unit(rng.normal(size=DIM))
    shift = 0.9 * unit(rng.normal(size=DIM))

    def processed() -> np.ndarray:
        return unit(root + shift + 0.15 * rng.normal(size=DIM) / np.sqrt(DIM))

    return root, shift, processed, rng


KEY = ts.ShadowKey("Owner", "jarvis-audiod", 4, MIC.key)


def test_the_shadow_restores_the_owners_score_on_the_processed_tap() -> None:
    root, _, processed, rng = world()
    book = ts.TapShadow()
    assert book.shadow(KEY, root) is None                          # nothing learned: no shadow
    for i in range(ts.min_turns()):
        assert book.shadow(KEY, root) is None                      # not before it holds enough turns
        book.observe(KEY, processed())
    shadow = book.shadow(KEY, root)
    assert shadow is not None and abs(np.linalg.norm(shadow) - 1) < 1e-9
    live = [processed() for _ in range(20)]
    against_root = np.mean([cosine(e, root) for e in live])
    against_shadow = np.mean([cosine(e, shadow) for e in live])
    assert against_root < 0.8 and against_shadow > 0.95, (against_root, against_shadow)
    # Someone else through the same tap is NOT brought closer than the owner is.
    other = [unit(unit(rng.normal(size=DIM)) + 0.0 * root) for _ in range(20)]
    assert np.mean([cosine(e, shadow) for e in other]) < 0.5
    assert book.status()["ready"] and book.status()["turns"] == ts.min_turns()


def test_a_shadow_belongs_to_one_template_channel_and_microphone() -> None:
    root, _, processed, _ = world()
    book = ts.TapShadow()
    for _ in range(5):
        book.observe(KEY, processed())
    assert book.shadow(KEY, root) is not None
    for other in (ts.ShadowKey("Owner", "jarvis-audiod", 5, MIC.key),        # the template moved (ACE)
                  ts.ShadowKey("Owner", "jarvis-audiod", 4, "AirPods"),       # another microphone
                  ts.ShadowKey("Owner", "web", 4, MIC.key),
                  ts.ShadowKey("Guest", "jarvis-audiod", 4, MIC.key)):
        assert book.shadow(other, root) is None
    # Learning for a new key starts over: the old turns do not carry.
    book.observe(ts.ShadowKey("Owner", "jarvis-audiod", 5, MIC.key), processed())
    assert book.shadow(KEY, root) is None and book.status()["turns"] == 1


def test_memory_is_bounded_and_it_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    root, _, processed, _ = world()
    monkeypatch.setenv("JARVIS_VOICE_ACE_MEMORY", "4")
    book = ts.TapShadow()
    for _ in range(9):
        book.observe(KEY, processed())
    assert book.status()["turns"] == 4 and book.taught == 9
    monkeypatch.setenv("JARVIS_VOICE_TAP_SHADOW_ENABLED", "false")
    assert book.shadow(KEY, root) is None


def template(root: np.ndarray, seq: int = 4) -> Any:
    return types.SimpleNamespace(speaker="Owner", channel="jarvis-audiod", seq=seq, embedding=root)


def test_only_an_utterance_from_the_processed_tap_is_compared_with_the_shadow() -> None:
    root, _, processed, _ = world()
    for _ in range(3):
        ts.get_tap_shadow().observe(KEY, processed())
    assert ts.for_context(template(root)) is None                               # no utterance in context
    with utterance_scope(Utterance(client="jarvis-audiod", audio=b"x", spoken=True, device=MIC)):
        assert ts.for_context(template(root)) is None                           # a turn: the raw tap, the root
    with utterance_scope(Utterance(client="jarvis-audiod", audio=b"x", spoken=True, device=MIC,
                                   tap=ts.TAP_PROCESSED)):
        assert ts.for_context(template(root)) is not None                       # a barge-in's onset
        assert ts.for_context(template(root, seq=9)) is None                    # another version of the template
    with utterance_scope(Utterance(client="jarvis-audiod", audio=b"x", spoken=True, tap=ts.TAP_PROCESSED,
                                   device=CaptureDevice(name="AirPods", uid="AP"))):
        assert ts.for_context(template(root)) is None                           # another microphone
    assert ts.get_tap_shadow().compared == 1 and command_utterance.get() is None


class Service:
    """Stands in for SpeakerVerificationService: verifies the raw audio as
    told, embeds the processed audio, records the context it was asked in."""

    def __init__(self, result: Dict[str, Any], emb: Optional[np.ndarray]) -> None:
        self.result, self.emb = result, emb
        self.verified_as: List[Any] = []
        self.embedded: List[bytes] = []

    async def verify_speaker(self, audio: bytes, speaker: str) -> Dict[str, Any]:
        self.verified_as.append((audio, speaker, command_utterance.get()))
        return self.result

    async def _extract_speaker_embedding(self, audio: bytes) -> Any:
        self.embedded.append(audio)
        return self.emb


def voice(svc: Any, readiness: Readiness = Readiness.READY, owner: Any = "Owner") -> Any:
    """The identity: its one answer is the service's verification of the audio
    (as ``VoiceIdentity.identify`` gives it: verdict, marks, template)."""
    async def identify(audio: bytes, sample: str = "") -> Identification:
        r = await svc.verify_speaker(audio, owner)
        return Identification(verdict=(Verdict.VERIFIED if r.get("verified") else Verdict.REJECTED).value,
                              confidence=float(r.get("confidence") or 0.0), speaker=str(owner),
                              marks=dict(r.get("marks") or {}), template=template_of(r), sample=sample)
    return types.SimpleNamespace(readiness=readiness, _service=svc, enrolled_speaker=lambda: owner,
                                 identify=identify)


def verified(conf: float, act: Any = 0.27, ok: bool = True, version: int = 4) -> Dict[str, Any]:
    return {"verified": ok, "confidence": conf, "marks": {"read": 0.2, "act": act},
            "voiceprint_channel": "jarvis-audiod", "voiceprint_version": version}


RAW = Utterance(client="jarvis-audiod", audio=b"RAW-WAV", spoken=True, device=MIC)


def test_a_turn_the_root_verified_at_the_act_mark_teaches_its_processed_audio() -> None:
    _, _, processed, _ = world()
    svc = Service(verified(0.55), processed())
    assert asyncio.run(ts.teach(RAW, b"PROCESSED-WAV", identity=voice(svc))) == "taught"
    (audio, speaker, ctx), = svc.verified_as
    assert audio == b"RAW-WAV" and speaker == "Owner" and ctx is RAW            # verified AS the raw utterance
    assert svc.embedded == [b"PROCESSED-WAV"]
    st = ts.get_tap_shadow().status()
    assert st["turns"] == 1 and st["of"] == {"speaker": "Owner", "channel": "jarvis-audiod", "version": 4,
                                             "device": MIC.key}


@pytest.mark.parametrize("result,why", [
    (verified(0.22), "not_the_owner_at_act"),               # passes "read", not "act": not enough to teach
    (verified(0.9, ok=False), "not_the_owner_at_act"),
    (verified(0.9, act=None), "uncalibrated"),
    ({"verified": False, "confidence": 0.0}, "uncalibrated"),
])
def test_nothing_short_of_the_act_mark_teaches(result: Dict[str, Any], why: str) -> None:
    svc = Service(result, np.ones(DIM))
    assert asyncio.run(ts.teach(RAW, b"P", identity=voice(svc))) == why
    assert svc.embedded == [] and ts.get_tap_shadow().status()["turns"] == 0
    assert ts.get_tap_shadow().refused == {why: 1}


def test_what_cannot_teach_says_why_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = Service(verified(0.9), np.ones(DIM))
    go = lambda *a, **k: asyncio.run(ts.teach(*a, **k))
    assert go(RAW, None, identity=voice(svc)) == "no_audio"
    assert go(Utterance(client="jarvis-audiod", spoken=True), b"P", identity=voice(svc)) == "no_audio"
    echoey = Utterance(client="jarvis-audiod", audio=b"R", spoken=True, contamination=0.5, contamination_cutoff=0.1)
    assert go(echoey, b"P", identity=voice(svc)) == "raw_contaminated"          # Daniel is in the raw audio
    assert go(RAW, b"P", identity=voice(svc, Readiness.WARMING)) == "verifier_not_ready"
    assert go(RAW, b"P", identity=voice(svc, owner="")) == "nobody_enrolled"
    assert go(RAW, b"P", identity=voice(Service(verified(0.9), None))) == "no_embedding"

    class Broken(Service):
        async def verify_speaker(self, audio: bytes, speaker: str) -> Dict[str, Any]:
            raise RuntimeError("boom")
    assert go(RAW, b"P", identity=voice(Broken({}, None))) == "fault:RuntimeError"
    assert svc.verified_as == [] and ts.get_tap_shadow().status()["turns"] == 0
    monkeypatch.setenv("JARVIS_VOICE_TAP_SHADOW_ENABLED", "false")
    assert go(RAW, b"P", identity=voice(svc)) == "disabled"
    # A failure does not leave the single-flight flag set.
    monkeypatch.delenv("JARVIS_VOICE_TAP_SHADOW_ENABLED")
    assert go(RAW, b"P", identity=voice(svc)) == "taught"


def test_what_is_learned_is_bound_to_the_template_version_compared_with() -> None:
    _, _, processed, _ = world()
    svc = Service(verified(0.55, version=7), processed())
    assert asyncio.run(ts.teach(RAW, b"PROCESSED-WAV", identity=voice(svc))) == "taught"
    assert ts.get_tap_shadow().status()["of"]["version"] == 7


def test_one_turn_at_a_time() -> None:
    async def go() -> None:
        gate = asyncio.Event()

        class Slow(Service):
            async def verify_speaker(self, audio: bytes, speaker: str) -> Dict[str, Any]:
                await gate.wait()
                return self.result
        svc = Slow(verified(0.9), np.ones(DIM))
        first = asyncio.ensure_future(ts.teach(RAW, b"P", identity=voice(svc)))
        await asyncio.sleep(0)
        assert await ts.teach(RAW, b"P", identity=voice(svc)) == "busy"         # passed over, not queued
        gate.set()
        assert await first == "taught"
    asyncio.run(go())


# -- one preparation (item 4b) ----------------------------------------------------------------------------

def test_the_processed_audio_is_prepared_as_the_template_it_shadows(monkeypatch) -> None:
    from backend.voice_unlock import voice_preparation as vp
    _, _, processed, _ = world()
    result = dict(verified(0.55), voiceprint_preprocessing=vp.VOICED_SPANS.hash)
    svc = Service(result, processed())
    seen: List[Any] = []

    def prepare(prep: Any, wav: Any, spans: Any = None) -> bytes:
        seen.append((prep, wav, spans))
        return b"PREPARED"

    async def convert(audio: bytes) -> bytes:
        return b"PCM:" + audio
    svc._convert_audio_for_verification = convert
    monkeypatch.setattr(vp, "prepare", prepare)
    assert asyncio.run(ts.teach(RAW, b"PROCESSED-WAV", identity=voice(svc))) == "taught"
    assert seen == [(vp.VOICED_SPANS, b"PROCESSED-WAV", None)]        # no spans: the onset it meets has none
    assert svc.embedded == [b"PCM:PREPARED"]


@pytest.mark.parametrize("stamp", ["f" * 16, "voiced"])
def test_processed_audio_that_cannot_be_prepared_teaches_nothing(monkeypatch, stamp) -> None:
    from backend.voice_unlock import voice_preparation as vp
    _, _, processed, _ = world()
    svc = Service(dict(verified(0.55), voiceprint_preprocessing=vp.VOICED_SPANS.hash if stamp == "voiced"
                       else stamp), processed())
    monkeypatch.setattr(vp, "prepare", lambda prep, wav, spans=None: None if prep is None or stamp == "voiced"
                        else b"x")
    assert asyncio.run(ts.teach(RAW, b"PROCESSED-WAV", identity=voice(svc))) == "not_prepared"
    assert svc.embedded == [] and ts.get_tap_shadow().status()["turns"] == 0
