"""One preparation for a voiceprint and everything compared with it
(Senses->O+V Step 1, item 4b).

Measured 2026-11-28: cropping a clip to its voice before the embedding lowered
its score against a print enrolled from whole clips in 32 of 32. So a print
records how its audio was prepared, and a turn, an ACE sample, the impostor
and adversarial sets are prepared that same way -- or not compared at all.

* ``voice_preparation``: the registry, the hash, ``prepare`` (the capture's
  Silero spans, else frame_classes' loud class -- operator decision 2026-11-29).
* the ledger: a learned update or a rollback keeps its anchor's preparation;
  evidence is used only for the prints prepared as it was.
* the verifier: each template is compared with this audio prepared as it was.
"""
from __future__ import annotations

import asyncio
import io
import sys
import types
import wave
from typing import Any, Dict, List

import numpy as np
import pytest

from backend.core import command_identity as ci
from backend.voice_unlock import voice_preparation as vp
from backend.voice_unlock import voiceprint_ledger as vl

SPEAKER = "Derek J. Russell"
CHANNEL = "jarvis-audiod@built_in:0123456789ab"
DIM = 192
RATE = 16000


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    vl.reset_voiceprint_ledger()
    yield
    vl.reset_voiceprint_ledger()


def unit(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal(DIM).astype(np.float32)
    return v / np.linalg.norm(v)


def wav_of(x: np.ndarray, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def samples_of(wav: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0


def pcm_of(wav: bytes) -> bytes:
    with wave.open(io.BytesIO(wav)) as w:
        return w.readframes(w.getnframes())


def turn(seed: int = 0, quiet_s: float = 0.4, voice_s: float = 1.0) -> bytes:
    """A quiet floor, a voiced stretch, a quiet floor (the shape of a turn)."""
    rng = np.random.default_rng(seed)
    q, v = int(quiet_s * RATE), int(voice_s * RATE)
    t = np.arange(v) / RATE
    voice = 0.3 * np.sin(2 * np.pi * 180 * t) * (1 + 0.3 * np.sin(2 * np.pi * 3 * t))
    x = np.concatenate([rng.normal(0, 0.002, q), voice + rng.normal(0, 0.002, v), rng.normal(0, 0.002, q)])
    return wav_of(x)


# -- the registry ----------------------------------------------------------------------------------------

def test_each_preparation_has_its_own_stable_hash_and_a_change_of_rule_is_a_new_one() -> None:
    assert vp.WHOLE_CLIP.hash != vp.VOICED_SPANS.hash and len(vp.VOICED_SPANS.hash) == 16
    assert vp.Preparation("voiced_spans", 1, vp.VOICED_SPANS.rule).hash == vp.VOICED_SPANS.hash   # stable
    assert vp.Preparation("voiced_spans", 1, vp.VOICED_SPANS.rule + " ").hash != vp.VOICED_SPANS.hash
    assert vp.Preparation("voiced_spans", 2, vp.VOICED_SPANS.rule).hash != vp.VOICED_SPANS.hash
    assert vp.VOICED_SPANS.stamp() == {"name": "voiced_spans", "version": 1, "hash": vp.VOICED_SPANS.hash}
    assert vp.VOICED_SPANS.key == "voiced_spans.v1" and set(vp.PREPARATIONS) == {vp.WHOLE_CLIP.hash,
                                                                                 vp.VOICED_SPANS.hash}


def test_a_print_that_records_nothing_is_the_whole_clip_and_an_unknown_hash_is_nothing() -> None:
    assert vp.of_provenance({}) == vp.WHOLE_CLIP and vp.of_provenance(None) == vp.WHOLE_CLIP
    assert vp.of_provenance({"preprocessing": "voiced_spans"}) == vp.WHOLE_CLIP     # not a record
    assert vp.of_provenance({"preprocessing": vp.VOICED_SPANS.stamp()}) == vp.VOICED_SPANS
    assert vp.of_provenance({"preprocessing": {"name": "voiced_spans", "hash": "f" * 16}}) is None
    assert vp.of_provenance({"preprocessing": {}}) is None                           # never a guess
    assert vp.of_template(types.SimpleNamespace(provenance={"preprocessing": vp.WHOLE_CLIP.stamp()})) == vp.WHOLE_CLIP


def test_evidence_is_prepared_like_a_print_only_with_the_same_preparation() -> None:
    whole, spans = {}, {"preprocessing": vp.VOICED_SPANS.stamp()}
    assert vp.prepared_like(whole, vp.WHOLE_CLIP) and not vp.prepared_like(whole, vp.VOICED_SPANS)
    assert vp.prepared_like(spans, vp.VOICED_SPANS) and not vp.prepared_like(spans, vp.WHOLE_CLIP)
    assert vp.prepared_like(spans, None) and vp.prepared_like(whole, None)           # nothing compared


@pytest.mark.parametrize("key,expected", [("whole_clip.v1", "whole_clip"), ("voiced_spans.v1", "voiced_spans"),
                                          ("voiced_spans.v9", "voiced_spans"), ("", "voiced_spans")])
def test_new_prints_are_enrolled_with_the_policys_preparation(monkeypatch, key, expected) -> None:
    from backend.core import policy_file

    monkeypatch.setattr(policy_file, "section", lambda name: {"current": key} if name == "voice_preparation" else {})
    assert vp.current().name == expected


def test_the_shipped_policy_enrolls_by_voiced_spans() -> None:
    assert vp.current() == vp.VOICED_SPANS


# -- preparing a clip ------------------------------------------------------------------------------------

def test_the_whole_clip_is_the_clip_as_the_gate_made_it() -> None:
    wav = turn()
    assert vp.prepare(vp.WHOLE_CLIP, wav) == wav and vp.prepare(vp.WHOLE_CLIP, wav, [(0, 10)]) == wav


def test_voiced_spans_keeps_exactly_the_captures_spans_and_normalises_over_the_voice() -> None:
    wav = turn()
    spans = [(6400, 12800), (14400, 20800)]
    out = vp.prepare(vp.VOICED_SPANS, wav, spans)
    x = samples_of(out)
    assert len(x) == (12800 - 6400) + (20800 - 14400)                             # only the voice, joined
    raw = samples_of(wav)
    assert np.corrcoef(x, np.concatenate([raw[6400:12800], raw[14400:20800]]))[0, 1] > 0.999
    from backend.audio.mac_voice_loop import pcm_f32le_to_wav16
    joined = np.concatenate([raw[6400:12800], raw[14400:20800]]).astype("<f4").tobytes()
    assert out == pcm_f32le_to_wav16(joined, RATE, normalise=True)                 # P.56 over the voice alone


def test_spans_past_the_clip_are_clamped_and_empty_ones_dropped() -> None:
    wav = turn()
    n = len(samples_of(wav))
    x = samples_of(vp.prepare(vp.VOICED_SPANS, wav, [(-50, 100), (500, 500), (n - 100, n + 900)]))
    assert len(x) == 200


def test_without_spans_the_loud_class_is_the_voice() -> None:
    wav = turn(quiet_s=0.4, voice_s=1.0)
    spans = vp.split_spans(samples_of(wav), RATE)
    assert len(spans) == 1
    a, b = spans[0]
    assert abs(a - 0.4 * RATE) <= 0.03 * RATE and abs(b - 1.4 * RATE) <= 0.03 * RATE
    assert len(samples_of(vp.prepare(vp.VOICED_SPANS, wav))) == b - a


def test_a_clip_of_one_level_is_kept_whole_and_digital_silence_has_no_voice() -> None:
    t = np.arange(RATE) / RATE
    steady = wav_of(0.3 * np.sin(2 * np.pi * 180 * t))
    assert vp.split_spans(samples_of(steady), RATE) == [(0, RATE)]
    assert len(samples_of(vp.prepare(vp.VOICED_SPANS, steady))) == RATE
    silent = wav_of(np.zeros(RATE))
    assert vp.split_spans(samples_of(silent), RATE) == [] and vp.prepare(vp.VOICED_SPANS, silent) is None


def test_what_cannot_be_prepared_is_none_never_half_prepared() -> None:
    wav = turn()
    assert vp.prepare(None, wav) is None                                            # unknown preparation
    assert vp.prepare(vp.VOICED_SPANS, None) is None and vp.prepare(vp.VOICED_SPANS, b"") is None
    assert vp.prepare(vp.VOICED_SPANS, b"OggS" + b"\x00" * 400) is None             # not the gate's WAV
    assert vp.prepare(vp.VOICED_SPANS, wav, []) is None                             # the capture heard no voice
    assert vp.prepare(vp.VOICED_SPANS, wav, [(99_999, 100_500)]) is None            # spans outside the clip
    assert vp.prepare(vp.VOICED_SPANS, wav, [("a", "b")]) is None                   # never raises


def test_bare_pcm_becomes_a_wav_prepare_reads() -> None:
    wav = turn()
    again = vp.wav_of_pcm16(pcm_of(wav), RATE)
    assert vp.is_wav(again) and samples_of(again).tolist() == samples_of(wav).tolist()
    assert not vp.is_wav(b"OggS" + b"\x00" * 100) and not vp.is_wav(None) and not vp.is_wav("RIFF")


def test_the_two_croppers_agreement_is_measured_on_live_audio() -> None:
    wav = turn(quiet_s=0.4, voice_s=1.0)
    mine = vp.split_spans(samples_of(wav), RATE)
    assert vp.span_agreement(wav, mine) == 1.0
    half = [(mine[0][0], (mine[0][0] + mine[0][1]) // 2)]
    assert vp.span_agreement(wav, half) == pytest.approx(0.5, abs=0.01)
    assert vp.span_agreement(wav, None) is None and vp.span_agreement(None, mine) is None
    assert vp.span_agreement(wav_of(np.zeros(RATE)), []) is None                     # nothing on either side


# -- the ledger ------------------------------------------------------------------------------------------

def test_a_learned_update_and_a_rollback_keep_the_anchors_preparation() -> None:
    book = vl.VoiceprintLedger()
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=CHANNEL, embedding=unit(1),
                provenance={"preprocessing": vp.VOICED_SPANS.stamp()})
    ace = book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=CHANNEL, embedding=unit(2), provenance={"source": "x"})
    assert ace.provenance["preprocessing"] == vp.VOICED_SPANS.stamp() and ace.provenance["source"] == "x"
    back = book.rollback(SPEAKER, CHANNEL, reason="test", by="operator")
    assert back.provenance["preprocessing"] == vp.VOICED_SPANS.stamp()
    own = book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=CHANNEL, embedding=unit(3),
                      provenance={"preprocessing": vp.WHOLE_CLIP.stamp()})
    assert own.provenance["preprocessing"] == vp.WHOLE_CLIP.stamp()                 # says its own: kept


def test_a_legacy_print_stays_the_whole_clip_through_its_updates() -> None:
    book = vl.VoiceprintLedger()
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=CHANNEL, embedding=unit(1))
    ace = book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=CHANNEL, embedding=unit(2))
    assert "preprocessing" not in ace.provenance and vp.of_template(ace) == vp.WHOLE_CLIP
    other = book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=CHANNEL + "x", embedding=unit(3),
                        provenance={"preprocessing": vp.VOICED_SPANS.stamp()})
    assert vp.of_template(other) == vp.VOICED_SPANS                                 # an enroll records what it was given


def _evidence_book() -> Any:
    book = vl.VoiceprintLedger()
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=CHANNEL, embedding=unit(1),
                provenance={"preprocessing": vp.VOICED_SPANS.stamp()})
    book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=CHANNEL,
                         embeddings=np.stack([unit(10), unit(11)]), provenance={"basis": "synthetic"})   # legacy
    book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=CHANNEL,
                         embeddings=np.stack([unit(12)]),
                         provenance={"basis": "synthetic", "preprocessing": vp.VOICED_SPANS.stamp()})
    return book


def test_impostors_are_used_only_for_prints_prepared_as_they_were() -> None:
    book = _evidence_book()
    view = vl.VoiceprintProjection(book)
    view.refresh()
    for source in (book, view):
        assert [m.shape[0] for m, _ in source.impostors(CHANNEL)] == [2, 1]             # no preparation: all
        assert [m.shape[0] for m, _ in source.impostors(CHANNEL, vp.VOICED_SPANS)] == [1]
        assert [m.shape[0] for m, _ in source.impostors(CHANNEL, vp.WHOLE_CLIP)] == [2]


def test_adversarial_evidence_is_used_only_for_prints_prepared_as_it_was() -> None:
    sets = {(SPEAKER, CHANNEL): [types.SimpleNamespace(provenance={}),
                                 types.SimpleNamespace(provenance={"preprocessing": vp.VOICED_SPANS.stamp()})]}
    assert len(vl.adversarial_of(sets, SPEAKER, CHANNEL)) == 2
    assert [s.provenance for s in vl.adversarial_of(sets, SPEAKER, CHANNEL, vp.VOICED_SPANS)] == [
        {"preprocessing": vp.VOICED_SPANS.stamp()}]
    assert [s.provenance for s in vl.adversarial_of(sets, SPEAKER, CHANNEL, vp.WHOLE_CLIP)] == [{}]


def test_a_prints_thresholds_come_only_from_impostors_prepared_as_it() -> None:
    from backend.voice_unlock import voiceprint_calibration as cal

    book = _evidence_book()
    template = book.channel(SPEAKER, CHANNEL).active
    scores, _ = cal.impostor_scores(book, CHANNEL, template)
    assert scores == pytest.approx([vl.cosine(unit(12), unit(1))], abs=1e-6)
    stranger = types.SimpleNamespace(embedding=unit(1), provenance={"preprocessing": {"hash": "0" * 16}})
    assert cal.impostor_scores(book, CHANNEL, stranger) == ([], [])                  # unknown: no thresholds


# -- the verifier ----------------------------------------------------------------------------------------

class Marks:
    state = "calibrated"

    def pass_at(self, level):
        return 0.5

    def as_dict(self):
        return {"state": "calibrated"}


@pytest.fixture
def verifier(monkeypatch):
    """The verifier with its decoder and ECAPA replaced: the embedding is a
    function of the exact PCM it is given, so a test sees which audio was compared."""
    from backend.voice.speaker_verification_service import SpeakerVerificationService as S
    from backend.voice_unlock import voiceprint_calibration as cal

    monkeypatch.setattr(cal, "marks_for", lambda speaker, channel: Marks())
    agent = types.ModuleType("agents.voice_memory_agent")

    async def no_agent():
        raise RuntimeError("no agent in tests")
    agent.get_voice_memory_agent = no_agent
    monkeypatch.setitem(sys.modules, "agents.voice_memory_agent", agent)

    s = S.__new__(S)
    seen: Dict[str, List[bytes]] = {"embedded": [], "converted": []}
    templates: Dict[str, Any] = {}

    async def convert(audio):
        seen["converted"].append(bytes(audio[:4]))
        return pcm_of(audio) if vp.is_wav(audio) else b"\x10\x00" * 8000           # "decoded" browser audio

    async def extract(pcm):
        seen["embedded"].append(bytes(pcm))
        return np.frombuffer(pcm[: DIM * 2].ljust(DIM * 2, b"\x01"), dtype="<i2").astype(np.float32) + 1.0

    async def nothing(*a, **k):
        return None

    s.__dict__.update(initialized=True, debug_mode=False, current_environment="default",
                      current_model_dimension=DIM, speaker_profiles={}, continuous_learning_enabled=False,
                      store_all_audio=False, learning_enabled=False, verification_threshold=0.8)
    s._convert_audio_for_verification = convert
    s._extract_speaker_embedding = extract
    s._record_sample_metrics = nothing
    s._record_verification_attempt = nothing
    s.voiceprint_template = lambda name, channel=None: templates.get(name)
    return types.SimpleNamespace(s=s, seen=seen, templates=templates)


def enrolled(v, name: str, prep: Any, seed: int = 1, embedding: Any = None) -> Any:
    book = vl.VoiceprintLedger()
    provenance = {"preprocessing": prep.stamp()} if prep is not None else {}
    t = book.append(vl.EVENT_ENROLL, speaker=name, channel=f"{CHANNEL}-{seed}",
                    embedding=unit(seed) if embedding is None else embedding, provenance=provenance)
    v.templates[name] = t
    v.s.speaker_profiles[name] = {"speaker_id": seed, "is_primary_user": seed == 1, "security_level": "admin"}
    return t


def verify(v, audio: bytes, name: Any = SPEAKER, utterance: Any = None) -> Dict[str, Any]:
    async def go():
        if utterance is None:
            return await v.s.verify_speaker(audio, name)
        with ci.utterance_scope(utterance):
            return await v.s.verify_speaker(audio, name)
    return asyncio.run(go())


def test_a_legacy_print_is_compared_with_the_whole_clip(verifier) -> None:
    enrolled(verifier, SPEAKER, None)
    wav = turn()
    r = verify(verifier, wav)
    assert verifier.seen["embedded"] == [pcm_of(wav)] and r["voiceprint_preprocessing"] == vp.WHOLE_CLIP.hash


def test_a_voiced_spans_print_is_compared_with_the_turn_cropped_by_its_own_spans(verifier) -> None:
    enrolled(verifier, SPEAKER, vp.VOICED_SPANS)
    wav = turn()
    spans = ((6400, 22400),)
    r = verify(verifier, wav, utterance=ci.Utterance(client="jarvis-audiod", audio=wav, spoken=True,
                                                     voiced_spans=spans))
    assert verifier.seen["embedded"] == [pcm_of(vp.prepare(vp.VOICED_SPANS, wav, spans))]
    assert r["voiceprint_preprocessing"] == vp.VOICED_SPANS.hash


def test_another_utterances_spans_are_never_used_for_this_audio(verifier) -> None:
    enrolled(verifier, SPEAKER, vp.VOICED_SPANS)
    wav, other = turn(0), turn(1)
    verify(verifier, wav, utterance=ci.Utterance(client="jarvis-audiod", audio=other, spoken=True,
                                                 voiced_spans=((0, 100),)))
    assert verifier.seen["embedded"] == [pcm_of(vp.prepare(vp.VOICED_SPANS, wav))]    # split, not the other's spans


def test_compressed_audio_is_decoded_then_prepared_without_spans(verifier) -> None:
    enrolled(verifier, SPEAKER, vp.VOICED_SPANS)
    ogg = b"OggS" + b"\x00" * 4000
    verify(verifier, ogg, utterance=ci.Utterance(client="web", audio=ogg, spoken=True, voiced_spans=((0, 9),)))
    decoded = vp.wav_of_pcm16(b"\x10\x00" * 8000, vp.PCM_RATE)
    assert verifier.seen["embedded"] == [pcm_of(vp.prepare(vp.VOICED_SPANS, decoded))]


def test_a_legacy_print_decodes_compressed_audio_once(verifier) -> None:
    enrolled(verifier, SPEAKER, None)
    ogg = b"OggS" + b"\x00" * 4000
    verify(verifier, ogg)
    assert verifier.seen["converted"] == [b"OggS"] and verifier.seen["embedded"] == [b"\x10\x00" * 8000]


def test_a_print_of_an_unknown_preparation_is_uncalibrated_and_nothing_is_embedded(verifier) -> None:
    t = enrolled(verifier, SPEAKER, vp.VOICED_SPANS)
    t.provenance["preprocessing"] = {"name": "future", "hash": "e" * 16}
    r = verify(verifier, turn())
    assert r["verified"] is False and r["uncalibrated"] is True and r["error"] == "unknown_preparation"
    assert r["is_owner"] is True and verifier.seen["embedded"] == []


def test_no_voice_left_once_prepared_is_insufficient_speech_never_not_you(verifier) -> None:
    enrolled(verifier, SPEAKER, vp.VOICED_SPANS)
    wav = turn()
    r = verify(verifier, wav, utterance=ci.Utterance(client="jarvis-audiod", audio=wav, spoken=True,
                                                     voiced_spans=()))
    assert r["verified"] is False and r["insufficient_speech"] is True and r["error"] == "no_voice"
    assert "uncalibrated" not in r and verifier.seen["embedded"] == []


def test_identifying_among_everyone_embeds_once_per_preparation_and_each_print_its_own_way(verifier) -> None:
    enrolled(verifier, SPEAKER, vp.VOICED_SPANS, seed=1)
    enrolled(verifier, "Another", vp.WHOLE_CLIP, seed=2)
    enrolled(verifier, "Third", vp.VOICED_SPANS, seed=3)
    wav = turn()
    # A print of an unknown preparation that the whole clip would match exactly: skipped, not guessed.
    exact = np.frombuffer(pcm_of(wav)[: DIM * 2], dtype="<i2").astype(np.float32) + 1.0
    stranger = enrolled(verifier, "Fourth", vp.WHOLE_CLIP, seed=4, embedding=exact)
    stranger.provenance["preprocessing"] = {"hash": "d" * 16}
    r = verify(verifier, wav, name=None)
    assert r["speaker_name"] != "Fourth"
    assert sorted(verifier.seen["embedded"]) == sorted([pcm_of(wav), pcm_of(vp.prepare(vp.VOICED_SPANS, wav))])
    assert r["voiceprint_preprocessing"] in (vp.WHOLE_CLIP.hash, vp.VOICED_SPANS.hash)


def test_the_identity_says_insufficient_speech_and_names_the_preparation() -> None:
    from backend.hud import voice_identity as vi

    class Svc:
        speaker_profiles = {SPEAKER: {"embedding": [1.0]}}

        async def verify_speaker(self, audio, name):
            return {"verified": False, "confidence": 0.0, "speaker_name": SPEAKER, "insufficient_speech": True,
                    "uncalibrated": True, "error_detail": "no voice left"}

        def verification_capability(self, s):
            return True, "ready"

    out = asyncio.run(vi.VoiceIdentity(service=Svc()).identify(b"x" * 400))
    assert out.verdict == vi.Verdict.INSUFFICIENT_SPEECH.value and not out.approves
    assert vi.template_of({"voiceprint_version": 3, "voiceprint_channel": "c",
                           "voiceprint_preprocessing": vp.VOICED_SPANS.hash}) == {
        "channel": "c", "version": 3, "preprocessing": vp.VOICED_SPANS.hash}
    assert vi.template_of({"voiceprint_version": 3, "voiceprint_channel": "c"}) == {"channel": "c", "version": 3}


def test_the_split_floor_is_the_preparations_own_never_the_operators_setting(monkeypatch) -> None:
    wav = turn()
    before = vp.prepare(vp.VOICED_SPANS, wav)
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SNR_DB", "59")            # the enrollment quality setting moves
    assert vp.prepare(vp.VOICED_SPANS, wav) == before                    # the same preparation crops the same
    assert vp.Preparation("voiced_spans", 1, vp.VOICED_SPANS.rule, 20.0).hash != vp.VOICED_SPANS.hash
    assert vp.split_spans(samples_of(wav), RATE, snr_floor_db=59.0) == [(0, len(samples_of(wav)))]


def test_a_live_turn_reports_how_the_split_agrees_with_its_spans(verifier, caplog) -> None:
    import logging
    enrolled(verifier, SPEAKER, vp.VOICED_SPANS)
    wav = turn()
    spans = tuple(vp.split_spans(samples_of(wav), RATE))
    with caplog.at_level(logging.INFO, logger="backend.voice.speaker_verification_service"):
        verify(verifier, wav, utterance=ci.Utterance(client="jarvis-audiod", audio=wav, spoken=True,
                                                     voiced_spans=spans))
    assert "split vs capture spans agree 1.00" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="backend.voice.speaker_verification_service"):
        verify(verifier, wav)                                                  # no spans: nothing to compare
    assert "agree" not in caplog.text


# -- the edges the first mutant run found ----------------------------------------------------------------

def test_a_preparation_splits_with_its_own_floor() -> None:
    wav = turn()
    strict = vp.Preparation("voiced_spans", 1, vp.VOICED_SPANS.rule, 59.0)       # no class separates at 59 dB
    assert len(samples_of(vp.prepare(strict, wav))) == len(samples_of(wav))      # one level: the whole clip
    assert len(samples_of(vp.prepare(vp.VOICED_SPANS, wav))) < len(samples_of(wav))


def test_speech_that_runs_to_the_clips_end_is_kept_to_its_end() -> None:
    rng = np.random.default_rng(3)
    t = np.arange(RATE) / RATE
    x = np.concatenate([rng.normal(0, 0.002, int(0.5 * RATE)), 0.3 * np.sin(2 * np.pi * 180 * t)])
    spans = vp.split_spans(x.astype(np.float32), RATE)
    assert len(spans) == 1 and spans[0][1] == len(x) // 480 * 480                # to the last whole frame
    assert abs(spans[0][0] - 0.5 * RATE) <= 480


@pytest.mark.parametrize("width,channels", [(1, 1), (2, 2), (4, 1)])
def test_a_wav_that_is_not_16_bit_mono_is_not_the_gates_and_is_not_prepared(width, channels) -> None:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(RATE)
        w.writeframes(b"\x40\x10" * (RATE * channels * width // 2))
    assert not vp.is_wav(buf.getvalue()) and vp.prepare(vp.VOICED_SPANS, buf.getvalue()) is None


def test_the_ledger_and_its_projection_give_only_adversarial_sets_prepared_as_asked() -> None:
    book = vl.VoiceprintLedger()
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=CHANNEL, embedding=unit(1))
    row = {"kind": vl.ADV_GENUINE_LIVE, "origin": "live", "device_key": "k", "snr_db": 8.0}
    for stamp in ({}, {"preprocessing": vp.VOICED_SPANS.stamp()}):
        book.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=CHANNEL,
                             embeddings=[unit(20)], provenance={"rows": [row], **stamp})
    view = vl.VoiceprintProjection(book)
    view.refresh()
    for source in (book, view):
        assert len(source.adversarial(SPEAKER, CHANNEL)) == 2
        assert [vp.of_provenance(s.provenance) for s in source.adversarial(SPEAKER, CHANNEL, vp.VOICED_SPANS)] == [
            vp.VOICED_SPANS]
        assert [vp.of_provenance(s.provenance) for s in source.adversarial(SPEAKER, CHANNEL, vp.WHOLE_CLIP)] == [
            vp.WHOLE_CLIP]


class Embeds:
    """The verifier's decoder + ECAPA: records the PCM it embeds."""

    def __init__(self) -> None:
        self.embedded: List[bytes] = []

    async def _convert_audio_for_verification(self, wav):
        return pcm_of(wav)

    async def _extract_speaker_embedding(self, pcm):
        self.embedded.append(bytes(pcm))
        return unit(len(pcm))


@pytest.mark.parametrize("prep", [vp.WHOLE_CLIP, vp.VOICED_SPANS])
def test_an_evidence_clip_is_embedded_as_the_preparation_it_names(prep) -> None:
    from backend.voice_unlock import voiceprint_calibration as cal
    wav = turn()
    svc = Embeds()
    assert asyncio.run(cal.embed_gate_wav(wav, svc, preparation=prep)) is not None
    assert svc.embedded == [pcm_of(vp.prepare(prep, wav))]
    with pytest.raises(TypeError):
        asyncio.run(cal.embed_gate_wav(wav, svc))                                 # never a default


def _fake_daemon(tmp_path, x: np.ndarray) -> str:
    """Streams one clip as jarvis-audiod render-voices does (a header line,
    float32 samples, a done line) -- a tone, not a voice."""
    body = tmp_path / "clip.f32"
    body.write_bytes(x.astype("<f4").tobytes())
    script = tmp_path / "jarvis-audiod"
    script.write_text(
        "#!/usr/bin/env python3\nimport json, sys\nsys.stdin.read()\n"
        f"b = open({str(body)!r}, 'rb').read()\n"
        "sys.stdout.buffer.write((json.dumps({'voice': 'v1', 'name': 'Tone', 'samples': len(b) // 4,"
        " 'rate': 16000}) + '\\n').encode() + b)\n"
        "sys.stdout.buffer.write(b'{\"done\": true}\\n')\n")
    script.chmod(0o755)
    return str(script)


@pytest.mark.parametrize("prep", [vp.WHOLE_CLIP, vp.VOICED_SPANS])
def test_rendered_impostors_are_embedded_as_the_ingest_names(tmp_path, monkeypatch, prep) -> None:
    from backend.audio.mac_voice_loop import pcm_f32le_to_wav16
    from backend.voice_unlock import voiceprint_calibration as cal
    x = samples_of(turn())
    monkeypatch.setenv("JARVIS_AUDIOD_BINARY", _fake_daemon(tmp_path, x))
    svc = Embeds()
    embs, items = asyncio.run(cal._stream_synthetic({"voices": ["v1"], "phrases": ["p"]}, svc, prep))
    assert len(embs) == 1 and items[0]["voice"] == "v1"
    gate = pcm_f32le_to_wav16(x.astype("<f4").tobytes(), RATE, normalise=True)
    assert svc.embedded == [pcm_of(vp.prepare(prep, gate))]


def test_a_system_voice_batch_is_embedded_and_recorded_with_one_preparation(tmp_path, monkeypatch) -> None:
    from backend.audio.mac_voice_loop import pcm_f32le_to_wav16
    from backend.voice_unlock import voiceprint_calibration as cal
    x = samples_of(turn())
    monkeypatch.setenv("JARVIS_AUDIOD_BINARY", _fake_daemon(tmp_path, x))
    book = vl.VoiceprintLedger()
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=CHANNEL, embedding=unit(1),
                provenance={"preprocessing": vp.current().stamp()})
    cal.queue_request(channel=CHANNEL, voices=["v1"], phrases=["p"])
    svc = Embeds()
    assert asyncio.run(cal.ingest_impostor_inbox(svc=svc, ledger=book)) == 1
    gate = pcm_f32le_to_wav16(x.astype("<f4").tobytes(), RATE, normalise=True)
    assert svc.embedded == [pcm_of(vp.prepare(vp.current(), gate))]
    (matrix, prov), = book.impostors(CHANNEL, vp.current())
    assert matrix.shape[0] == 1 and prov["preprocessing"] == vp.current().stamp()
