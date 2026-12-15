"""Operator-run enrollment through the audio daemon's raw tap: the grant, the
samples (the gate's own audio), provenance, the backup of the stored print,
the voice loop's hand-off, the channel template the verifier then uses, the
retired unguarded update rules, and the operator's command."""
from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import os
import struct
import sys
import types
import wave

import numpy as np
import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_identity as ci
from backend.voice import voiceprint_enrollment as ve
from backend.voice_unlock import enroll_voiceprint as cli
from backend.voice_unlock import raw_tap_enrollment as rte
from backend.voice_unlock import voiceprint_ledger as vl

RAW = mvl.CLIENT
SPEAKER = "speaker_primary"
DIM = 192
RATE = 16000


def vec(seed: int, base=None, spread: float = 0.15) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal(DIM).astype(np.float32)
    if base is not None:
        v = base + spread * v / np.linalg.norm(v) * np.linalg.norm(base)
    return (v / np.linalg.norm(v) * 300).astype(np.float32)


OWNER = vec(1)
LEGACY = vec(2)


def speech(seed: int, seconds: float = 2.5, level: float = 0.2) -> bytes:
    """Float32 PCM that sounds like speech to the quality analyser: voiced
    bursts (harmonics of 140 Hz, syllable-rate envelope) over a quiet floor."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * RATE)) / RATE
    voiced = sum(np.sin(2 * np.pi * 140 * k * t + rng.uniform(0, 6)) / k for k in range(1, 6))
    env = np.clip(np.sin(2 * np.pi * 3.0 * t), 0, None) ** 0.5
    x = level * voiced * env / 2.3 + 0.0005 * rng.standard_normal(t.size)
    return struct.pack(f"<{t.size}f", *x.astype(np.float32))


def gate_wav(f32: bytes) -> bytes:
    """Exactly what the voice gate receives for a raw-tap turn."""
    return mvl.biometric_audio({"sample_rate": RATE, "contamination": {"coherent_fraction": 0.0}},
                               f32, 0.1)[0]


def pcm_of(wav: bytes) -> bytes:
    with wave.open(io.BytesIO(wav), "rb") as w:
        return w.readframes(w.getnframes())


class DB:
    def __init__(self, stored=None):
        self.stored = stored
        self.updates, self.samples = [], []

    async def get_or_create_speaker_profile(self, name):
        return 1

    async def get_all_speaker_profiles(self):
        return [{"speaker_name": SPEAKER, "speaker_id": 1,
                 "voiceprint_embedding": self.stored.tobytes() if self.stored is not None else None}]

    async def update_speaker_embedding(self, **k):
        self.updates.append(k)
        return True

    async def record_voice_sample(self, **k):
        self.samples.append(k)
        return 1


class Svc:
    def __init__(self):
        self.table = {}
        self.refreshed = 0
        self.speaker_profiles = {}

    async def _convert_audio_for_verification(self, audio):
        return pcm_of(audio)

    async def _extract_speaker_embedding(self, pcm):
        return self.table.get(pcm)

    async def refresh_profiles(self):
        self.refreshed += 1

    def get_ecapa_status(self):
        return {"available": True, "source": "local"}


class Identity:
    def __init__(self, svc, enrolled=SPEAKER):
        self.svc, self.enrolled, self.noted = svc, enrolled, []

    def start_warming(self):
        pass

    async def refresh_enrollment(self):
        return self.enrolled

    async def service(self):
        return self.svc

    def note_enrolled(self, speaker):
        self.noted.append(speaker)

    async def identify(self, audio, *, sample=""):
        raise AssertionError("an operator-authorised enrollment never asks the voice to authorise it")


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "4")
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "3")
    monkeypatch.setenv("JARVIS_AUDIOD_RAW_CHANNEL", "1")
    monkeypatch.delenv("JARVIS_VOICE_VERIFY_MIN_S", raising=False)
    vl.reset_voiceprint_ledger()
    rte.reset_raw_tap_enrollment()
    ve._DESK = None
    svc, db = Svc(), DB(stored=LEGACY)
    ident = Identity(svc)
    from backend.hud import voice_identity as vi
    monkeypatch.setattr(vi, "get_voice_identity", lambda: ident)
    fake = types.ModuleType("intelligence.learning_database")

    async def get_db():
        return db
    fake.get_learning_database = get_db
    monkeypatch.setitem(sys.modules, "intelligence.learning_database", fake)
    monkeypatch.setattr(ve, "_model_identity", lambda s, d: {"dimension": d, "model_source": "test-ecapa"})

    async def acoustics(samples):
        return {"pitch_mean_hz": 120.0}
    monkeypatch.setattr(ve, "_channel_acoustics", acoustics)

    def turn(seed, *, emb=None, seconds=2.5, contaminated=False, client=RAW):
        wav = gate_wav(speech(seed, seconds))
        e = vec(100 + seed, OWNER) if emb is None else emb
        svc.table[pcm_of(wav)] = e
        # The clip as an operator enrollment prepares it (voice_preparation), too.
        from backend.voice_unlock import voice_preparation as vp
        svc.table[pcm_of(vp.prepare(vp.current(), wav))] = e
        return ci.Utterance(client=client, audio=wav, spoken=True, mime_type="audio/wav",
                            contamination=0.6 if contaminated else 0.0, contamination_cutoff=0.1)

    for name in ("VOICE_VERIFICATION_THRESHOLD", "VBI_CONFIDENT_THRESHOLD", "VBI_BORDERLINE_THRESHOLD",
                 "VBI_REJECTION_THRESHOLD"):
        monkeypatch.delenv(name, raising=False)
    yield types.SimpleNamespace(svc=svc, db=db, ident=ident, turn=turn, dir=tmp_path / "vp",
                                monkeypatch=monkeypatch)
    vl.reset_voiceprint_ledger()
    rte.reset_raw_tap_enrollment()
    ve._DESK = None


def offer(utt, text="hello there jarvis"):
    return asyncio.run(rte.get_raw_tap_enrollment().handle_turn(utt, text, device="MacBook Pro Microphone"))


def progress(nonce):
    return rte.read_progress(nonce)[0]


# ---------------------------------------------------------------- the grant

def test_a_grant_is_private_one_time_and_expires(world):
    assert rte.read_grant() == (None, "no grant")
    g = rte.issue_grant(channel=RAW, tty="/dev/ttys001")
    assert oct(os.stat(rte.grant_path()).st_mode & 0o777) == "0o600"
    got, why = rte.read_grant()
    assert got == g and why == ""
    os.chmod(rte.grant_path(), 0o644)
    assert "readable by others" in rte.read_grant()[1]
    os.chmod(rte.grant_path(), 0o600)
    os.chmod(world.dir, 0o755)
    assert "not private" in rte.read_grant()[1]
    os.chmod(world.dir, 0o700)
    rte.issue_grant(channel=RAW, ttl_s=-1)
    assert rte.read_grant() == (None, "grant expired")
    raw = json.loads(rte.grant_path().read_text())
    raw["schema"] = "something.else"
    rte.grant_path().write_text(json.dumps(raw))
    assert "unknown grant schema" in rte.read_grant()[1]
    rte.grant_path().write_text("{not json")
    assert "unreadable" in rte.read_grant()[1]
    assert rte.revoke_grant() and not rte.revoke_grant()


# ---------------------------------------------------------------- the session

def test_the_operator_enrolls_the_raw_tap_and_the_stored_print_is_kept(world):
    g = rte.issue_grant(channel=RAW)
    assert offer(world.turn(1))                                    # begins, first sample
    assert offer(world.turn(2, contaminated=True))                 # refused: echo
    assert offer(world.turn(3, seconds=0.3))                       # refused: too short (or too little speech)
    assert offer(world.turn(4))
    assert offer(world.turn(5))                                    # third accepted: enough
    events = progress(g.nonce)
    assert [e["event"] for e in events][0] == "begin" and events[-1]["event"] == "enrolled"
    assert any("My own voice" in e["text"] for e in events)
    assert len([e for e in events if e["event"] == "sample"]) == 4
    # The ledger: the stored print backed up, then the raw tap's anchor.
    book = vl.get_voiceprint_ledger()
    recs = [r for r in book.records() if r["event"] != vl.EVENT_CALIBRATION]
    assert [r["event"] for r in recs] == ["legacy_snapshot", "enroll"]
    # The enrollment's leave-one-out scores are the genuine side of calibration,
    # and a calibration was derived (uncalibrated: no impostors yet).
    st0 = book.channel(SPEAKER, RAW)
    assert len(st0.anchor.stats["genuine_scores"]) == 3
    assert book.calibration(SPEAKER, RAW)["stats"]["state"] == "uncalibrated"
    assert st0.anchor.provenance["phrases"] == ["hello there jarvis"] * 3
    assert np.allclose(book.legacy_snapshot(SPEAKER).embedding, LEGACY)
    st = book.channel(SPEAKER, RAW)
    p = st.anchor.provenance
    assert p["tap"] == "raw" and p["raw_channel"] == "1" and p["device"] == "MacBook Pro Microphone"
    assert p["sample_rate"] == RATE and p["normalisation"]["target_dbov"] == mvl.target_level_dbov()
    assert p["grant"] == g.nonce and p["model"]["model_source"] == "test-ecapa"
    assert p["acoustic_features"] == {"pitch_mean_hz": 120.0} and p["created_at"] > 0
    assert st.anchor.stats["samples"] == 3 and 0 < st.anchor.stats["sample_to_anchor_mean"] <= 1
    # The stored print is untouched (other channels still score against it).
    assert world.db.updates == [] and len(world.db.samples) == 3
    assert world.svc.refreshed == 1 and world.ident.noted == [SPEAKER]
    # The grant is spent.
    assert not rte.grant_path().exists()
    rte.grant_path().write_text(json.dumps({"schema": rte.GRANT_SCHEMA, **g.__dict__}))
    os.chmod(rte.grant_path(), 0o600)
    assert rte.read_grant() == (None, "grant already used")


def test_with_no_stored_print_the_profile_print_is_written_too(world):
    world.db.stored = None
    rte.issue_grant(channel=RAW)
    for i in range(3):
        assert offer(world.turn(10 + i))
    assert len(world.db.updates) == 1 and world.db.updates[0]["is_primary_user"] is True
    assert [r["event"] for r in vl.get_voiceprint_ledger().records()
            if r["event"] != vl.EVENT_CALIBRATION] == ["enroll"]


def test_another_voice_mid_enrollment_is_refused(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "6")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "60")
    g = rte.issue_grant(channel=RAW)
    for seed in (20, 22, 23):                          # a reference of three samples
        offer(world.turn(seed))
    offer(world.turn(21, emb=vec(999)))
    assert "same voice" in progress(g.nonce)[-1]["text"]


def test_withdrawing_the_grant_ends_the_session_and_keeps_nothing(world):
    g = rte.issue_grant(channel=RAW)
    assert offer(world.turn(30))
    rte.revoke_grant(g.nonce)
    assert offer(world.turn(31)) is False                         # a command again
    assert rte.get_raw_tap_enrollment().desk().active(RAW) is None
    assert vl.get_voiceprint_ledger().records() == [] and world.db.samples == []


def test_a_turn_from_another_channel_is_not_a_sample(world):
    rte.issue_grant(channel=RAW)
    assert offer(world.turn(40, client="browser-page")) is False


def test_a_ledger_that_cannot_be_trusted_stores_nothing(world):
    world.dir.mkdir(mode=0o700, exist_ok=True)
    (world.dir / vl.LEDGER_NAME).write_text('{"schema": "tampered"}\n')
    g = rte.issue_grant(channel=RAW)
    for i in range(3):
        offer(world.turn(50 + i))
    assert progress(g.nonce)[-1]["event"] == "stopped"
    assert "couldn't save" in progress(g.nonce)[-1]["text"]
    assert world.db.updates == [] and world.db.samples == []


def test_the_web_app_enrollment_backs_up_before_it_replaces(world):
    summary = ve.summarize_voiceprint([vec(60 + i, OWNER) for i in range(3)], [0.9] * 3)
    asyncio.run(ve.persist_voiceprint(SPEAKER, summary, authorization="verified_owner"))
    book = vl.get_voiceprint_ledger()
    assert [r["event"] for r in book.records() if r["event"] != vl.EVENT_CALIBRATION] == [
        "legacy_snapshot", "enroll"]
    assert book.channel(SPEAKER, vl.LEGACY_CHANNEL).anchor.provenance["authorization"] == "verified_owner"
    assert len(world.db.updates) == 1                             # the row, after its backup


def test_an_enrollment_nobody_authorised_stores_nothing(world):
    summary = ve.summarize_voiceprint([vec(70 + i, OWNER) for i in range(3)], [0.9] * 3)
    with pytest.raises(PermissionError):
        asyncio.run(ve.persist_voiceprint(SPEAKER, summary))
    assert world.db.updates == [] and world.db.samples == []
    assert [r["event"] for r in vl.get_voiceprint_ledger().records()] in ([], ["legacy_snapshot"])


# ---------------------------------------------------------------- the voice loop hands the turn over

def test_while_enrolling_a_turn_is_a_sample_not_a_command(monkeypatch):
    seen = []
    links = []

    class Stub:
        def pending(self):
            return True

        async def handle_turn(self, utt, text, *, device="", utterance_id="", continues=""):
            seen.append((utt, text, device))
            links.append((utterance_id, continues))
            return True

    monkeypatch.setattr(rte, "get_raw_tap_enrollment", lambda: Stub())
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "true")

    class Proc:
        calls = 0

        async def process_command(self, text, request_id=""):
            Proc.calls += 1
            return {"response": "no"}

    async def speak(k, t):
        return True

    async def go():
        loop = mvl.VoiceLoop(speak=speak, processor=Proc(), cutoff=lambda: Cutoff(0.1, "default"))
        loop.device = "MacBook Pro Microphone"
        f32 = speech(7)
        await loop.handle("voice_sample", {"utterance_id": "u1", "sample_rate": RATE,
                                           "contamination": {"coherent_fraction": 0.02, "basis": "x"}}, f32)
        await loop.handle("turn_end", {"utterance_id": "u1", "text": "the quick brown fox"})
        await loop.handle("turn_end", {"utterance_id": "u2", "text": "the quick brown fox jumps",
                                       "continues": "u1"})
        for _ in range(20):
            await asyncio.sleep(0.01)
        return loop
    loop = asyncio.run(go())
    assert Proc.calls == 0 and loop.turns[-1]["outcome"] == "enrollment_sample"
    utt, text, device = seen[0]
    assert utt.client == RAW and utt.audio == gate_wav(speech(7)) and utt.contamination == 0.02
    assert text == "the quick brown fox" and device == "MacBook Pro Microphone"
    # The continuation reaches enrollment linked to the turn it resumed, and
    # the fragment's record says it was superseded (as a command's would).
    assert links == [("u1", ""), ("u2", "u1")]
    assert loop.continuations == 1
    assert [t.get("superseded_by") for t in loop.turns] == ["the quick brown fox jumps", None]


def _session():
    return ve.get_enrollment_desk().active(RAW)


def _offer_turn(utt, uid, continues="", text="hello there jarvis"):
    return asyncio.run(rte.get_raw_tap_enrollment().handle_turn(
        utt, text, device="MacBook Pro Microphone", utterance_id=uid, continues=continues))


def test_a_continued_turn_keeps_the_sample_of_the_turn_it_continues(world):
    """The daemon's continuation carries the fragment's WORDS but only the
    resumption's own audio (Ears.swift cuts the sample from where the speaker
    went on), so the two samples are different speech and both stand.
    Replacing the fragment threw speech away: on 2026-11-29 a 1.3 s
    resumption replaced a 3 s sample and progress went from 86% to 79%."""
    rte.issue_grant(channel=RAW)
    assert _offer_turn(world.turn(1), "a")
    assert _offer_turn(world.turn(2), "b")
    before = _session().voiced_s
    assert _offer_turn(world.turn(3, seconds=1.0), "c", continues="b")
    kept = _session().samples
    assert [s.utterance_id for s in kept] == ["a", "b", "c"]
    assert _session().voiced_s == pytest.approx(before + kept[2].voiced_s) and _session().voiced_s > before


def test_a_refused_continuation_leaves_the_fragment_standing(world):
    rte.issue_grant(channel=RAW)
    assert _offer_turn(world.turn(1), "a")
    assert _offer_turn(world.turn(2), "b")
    assert _offer_turn(world.turn(3, contaminated=True), "c", continues="b")     # refused: echo
    assert [s.utterance_id for s in _session().samples] == ["a", "b"]


def test_a_continuation_is_judged_against_everything_collected(world):
    """Nothing is replaced, so nothing is set aside when judging: another
    voice continuing the owner's turn is refused like any other turn."""
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "6")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "60")
    rte.issue_grant(channel=RAW)
    for i, seed in enumerate((1, 4, 5)):
        assert _offer_turn(world.turn(seed), f"a{i}")
    assert _offer_turn(world.turn(9, emb=vec(999)), "c", continues="a2")
    assert [s.utterance_id for s in _session().samples] == ["a0", "a1", "a2"]


# ---------------------------------------------------------------- sample quality

def padded_speech(speech_s: float, pad_s: float, snr_db: float, seed: int = 3) -> np.ndarray:
    """A daemon turn: steady voiced speech of *speech_s* between pre-roll and
    trailing silence totalling *pad_s*, over a white noise floor *snr_db*
    below the speech power."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(speech_s * RATE)) / RATE
    voiced = sum(np.sin(2 * np.pi * 140 * k * t + rng.uniform(0, 6)) / k for k in range(1, 6))
    voiced = 0.2 * voiced / np.sqrt(np.mean(voiced ** 2))
    noise_rms = 0.2 / (10 ** (snr_db / 20))
    head = int(pad_s / 2 * RATE)
    x = np.zeros(head + t.size + head)
    x[head:head + t.size] = voiced
    return (x + noise_rms * rng.standard_normal(x.size)).astype(np.float32)


@pytest.mark.parametrize("speech_s", [0.4, 0.8, 1.5, 3.0, 6.0])
def test_snr_does_not_depend_on_how_much_of_the_clip_is_padding(speech_s):
    """The operator's AirPods session refused 7 of 25 turns as 'Low SNR'
    (5.8-9.2 dB): short sentences, whose fixed padding dragged the old
    whole-clip mean down. The same 20 dB speech reads ~20 dB at any length."""
    qa = ve.AudioQualityAnalyzer(RATE)
    x = padded_speech(speech_s, pad_s=1.1, snr_db=20.0)
    m = asyncio.run(qa.analyze_quality(x, verbose=False))
    assert m.snr_db == pytest.approx(20.0, abs=1.5)
    assert m.vad_ratio == pytest.approx(speech_s / (speech_s + 1.1), abs=0.08)


def test_a_noisy_turn_is_still_refused_and_a_noise_only_clip_has_no_speech():
    qa = ve.AudioQualityAnalyzer(RATE)
    noisy = asyncio.run(qa.analyze_quality(padded_speech(2.0, 1.1, snr_db=4.0), verbose=False))
    assert noisy.snr_db < qa.min_snr_db and not noisy.is_acceptable
    noise = (0.01 * np.random.default_rng(5).standard_normal(3 * RATE)).astype(np.float32)
    only = asyncio.run(qa.analyze_quality(noise, verbose=False))
    assert only.snr_db < qa.min_snr_db and only.vad_ratio == 0.0 and not only.is_acceptable


def test_degenerate_clips_never_raise():
    qa = ve.AudioQualityAnalyzer(RATE)
    for x in (np.zeros(0, np.float32), np.zeros(10, np.float32), np.zeros(RATE, np.float32),
              np.full(RATE, 0.1, np.float32)):
        m = asyncio.run(qa.analyze_quality(x, verbose=False))
        assert not m.is_acceptable
    energies, loud = ve.frame_classes(np.zeros(0, np.float32), 800)
    assert energies.size == 0 and loud.size == 0


def test_the_snr_floor_is_configured_not_fixed(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SNR_DB", "25")
    qa = ve.AudioQualityAnalyzer(RATE)
    assert qa.min_snr_db == 25.0
    assert not asyncio.run(qa.analyze_quality(padded_speech(2.0, 1.1, snr_db=20.0), verbose=False)).is_acceptable


def test_without_a_grant_the_loop_does_not_consult_enrollment_further(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "none"))
    rte.reset_raw_tap_enrollment()
    assert rte.get_raw_tap_enrollment().pending() is False


# ---------------------------------------------------------------- the verifier uses the channel's template

def _svs():
    from backend.voice.speaker_verification_service import SpeakerVerificationService as S

    s = S.__new__(S)
    s.current_model_dimension = DIM
    return s


def _projected():
    view = vl.get_voiceprint_projection()
    view.refresh()
    return view


def test_the_verifier_picks_the_template_of_the_utterance_channel(world):
    book = vl.get_voiceprint_ledger()
    legacy = book.append(vl.EVENT_LEGACY_SNAPSHOT, speaker=SPEAKER, channel=vl.LEGACY_CHANNEL,
                         embedding=LEGACY)
    a = book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=OWNER)
    _projected()
    s = _svs()
    assert s.voiceprint_template(SPEAKER, RAW).seq == a.seq
    assert s.voiceprint_template(SPEAKER, "browser-page").seq == legacy.seq   # the stored print
    assert s.voiceprint_template(SPEAKER).seq == legacy.seq                   # no command in context
    with ci.utterance_scope(ci.Utterance(client=RAW, spoken=True)):
        assert s.voiceprint_template(SPEAKER).seq == a.seq
    s.current_model_dimension = 256                                  # another model now
    assert s.voiceprint_template(SPEAKER, RAW) is None
    assert s.voiceprint_template("Somebody Else", RAW) is None


def _scoring_svs(test_embedding):
    s = _svs()

    async def same(audio):
        return audio

    async def emb(audio):
        return test_embedding

    s.__dict__.update(
        initialized=True, debug_mode=False, current_environment="default",
        speaker_profiles={SPEAKER: {"speaker_id": 1, "embedding": LEGACY, "is_primary_user": True,
                                    "security_level": "admin"}},
        continuous_learning_enabled=False, store_all_audio=False, learning_enabled=False,
        verification_threshold=0.8)
    s._convert_audio_for_verification = same
    s._extract_speaker_embedding = emb
    return s


def _verify(s, channel):
    async def go():
        r = await s.verify_speaker(b"\x01\x00" * 4000, SPEAKER, channel=channel)
        await asyncio.sleep(0)
        return r
    return asyncio.run(go())


def test_the_score_is_the_raw_cosine_against_the_channel_template(world):
    book = vl.get_voiceprint_ledger()
    book.append(vl.EVENT_LEGACY_SNAPSHOT, speaker=SPEAKER, channel=vl.LEGACY_CHANNEL, embedding=LEGACY)
    a = book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=OWNER)
    _projected()
    probe = vec(5, OWNER, 0.6)
    s = _scoring_svs(probe)
    r = _verify(s, RAW)
    assert r["confidence"] == pytest.approx(vl.cosine(probe, OWNER), abs=1e-6)   # nothing added
    assert r["verified"] is False and r["uncalibrated"] is True and r["threshold"] is None
    world.monkeypatch.setenv("VOICE_VERIFICATION_THRESHOLD", "0.8")              # operator override
    r = _verify(s, RAW)
    assert r["verified"] is (r["confidence"] >= 0.8) and r["threshold"] == 0.8
    assert r["marks"]["state"] == "override"
    assert r["voiceprint_channel"] == RAW and r["voiceprint_version"] == a.seq
    r = _verify(s, "browser-page")                                   # the stored print
    assert r["confidence"] == pytest.approx(vl.cosine(probe, LEGACY), abs=1e-6)
    assert r["verified"] is False
    assert np.allclose(s.speaker_profiles[SPEAKER]["embedding"], LEGACY)   # nothing overwritten


def test_a_voice_below_the_configured_threshold_fails_however_often_it_is_tried(world):
    book = vl.get_voiceprint_ledger()
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=OWNER)
    _projected()
    probe = vec(6, OWNER, 1.2)
    world.monkeypatch.setenv("VOICE_VERIFICATION_THRESHOLD", "0.8")
    s = _scoring_svs(probe)
    scores = [_verify(s, RAW)["confidence"] for _ in range(6)]
    assert len(set(round(x, 9) for x in scores)) == 1                # no history, no adaptation
    assert scores[0] < 0.8 and not _verify(s, RAW)["verified"]


def test_no_template_in_the_ledger_is_enrollment_required(world):
    _projected()
    r = _verify(_scoring_svs(OWNER), RAW)
    assert r["verified"] is False and r["requires_enrollment"] is True


def test_the_score_inflators_are_gone():
    from backend.voice.speaker_verification_service import SpeakerVerificationService as S

    for name in ("_apply_confidence_boost", "_apply_multi_stage_verification", "_get_adaptive_threshold",
                 "_should_enter_calibration", "_handle_calibration_sample", "enable_calibration_mode",
                 "_trigger_retraining", "_update_profile_in_database"):
        assert not hasattr(S, name), name


def test_vbia_scores_the_voice_and_grades_it_at_the_derived_marks(world):
    from backend.voice_unlock import voice_biometric_intelligence as vbia

    for k, v in (("VBI_CONFIDENT_THRESHOLD", "0.85"), ("VBI_BORDERLINE_THRESHOLD", "0.75"),
                 ("VBI_REJECTION_THRESHOLD", "0.60")):
        world.monkeypatch.setenv(k, v)

    cfg = types.SimpleNamespace(instant_recognition_threshold=0.92, confident_threshold=0.85,
                                borderline_threshold=0.75, rejection_threshold=0.60,
                                use_behavioral_fusion=True)
    me = types.SimpleNamespace(_config=cfg, _owner_profile_samples=500, _owner_name=SPEAKER)
    beh = types.SimpleNamespace(behavioral_confidence=0.99, is_typical_time=True, device_trusted=True,
                                consecutive_failures=0)
    r = types.SimpleNamespace(voice_confidence=0.30, behavioral=beh, fused_confidence=0.0,
                              speaker_name=SPEAKER)
    assert vbia.VoiceBiometricIntelligence._fuse_confidences(me, r) == 0.30   # no recovery boost
    r.fused_confidence = 0.84                                         # was CONFIDENT after -0.09
    assert vbia.VoiceBiometricIntelligence._determine_level(me, r) is vbia.RecognitionLevel.GOOD
    for k in ("VBI_CONFIDENT_THRESHOLD", "VBI_BORDERLINE_THRESHOLD", "VBI_REJECTION_THRESHOLD"):
        world.monkeypatch.delenv(k)
    r.fused_confidence = 0.99                                          # uncalibrated: no level to clear
    assert vbia.VoiceBiometricIntelligence._determine_level(me, r) is vbia.RecognitionLevel.UNKNOWN


def test_the_recognition_engine_invents_no_score():
    from backend.voice.speaker_recognition import SpeakerRecognitionEngine as E

    e = E.__new__(E)
    e.profiles = {"speaker_primary": object()}
    e.owner_profile = types.SimpleNamespace(speaker_name="speaker_primary")
    assert asyncio.run(e._identify_speaker_heuristic(b"x")) == (None, 0.0)


# ---------------------------------------------------------------- no unguarded update rule is left

def test_a_voice_check_keeps_no_rolling_embeddings_and_never_replaces_the_print(world):
    """The rolling embeddings were written and never read; they are gone, and
    the print is ACE's alone."""
    s = _svs()
    assert not hasattr(s, "rolling_embeddings") and not hasattr(type(s), "_update_rolling_embeddings")


async def _boom(**k):
    raise AssertionError("no template is persisted outside ACE")


# ---------------------------------------------------------------- the operator's command

def test_status_history_and_rollback(world, capsys, monkeypatch):
    book = vl.get_voiceprint_ledger()
    a = book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=OWNER,
                    provenance={"device": "Mic", "model": {"model_source": "m"}}, stats={"samples": 4})
    book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=vec(5, OWNER), stats={"score": 0.95})
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert f"anchor   v{a.seq}" in out and "1 update(s)" in out
    assert cli.main(["history"]) == 0 and "score=0.95" in capsys.readouterr().out
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert cli.main(["rollback"]) == 2                               # not at a terminal
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert cli.main(["rollback", "--reason", "drifted"]) == 0
    assert book.active(SPEAKER, RAW).digest == a.digest
    assert cli.main(["rollback"]) == 0 and "already at its anchor" in capsys.readouterr().out
    assert cli.main(["rollback", "--channel", "browser-page"]) == 1


def test_enroll_waits_for_the_backend_and_ends_with_it(world, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    def finish(_s):
        g, _ = rte.read_grant()
        rte.append_progress(g.nonce, "enrolled", "That's enough, thank you.", progress=1.0)
    monkeypatch.setattr(cli.time, "sleep", finish)
    assert cli.main(["enroll"]) == 0 and "That's enough" in capsys.readouterr().out

    def interrupt(_s):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli.time, "sleep", interrupt)
    assert cli.main(["enroll"]) == 1 and not rte.grant_path().exists()

    monkeypatch.setenv("JARVIS_VOICE_ENROLL_IDLE_S", "15")
    clock = {"t": 0.0}
    real = rte.time.time
    monkeypatch.setattr(cli.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + 20))
    monkeypatch.setattr(rte.time, "time", lambda: real() + clock["t"])
    assert cli.main(["enroll"]) == 3 and not rte.grant_path().exists()
    assert "is JARVIS running" in capsys.readouterr().out


# ---------------------------------------------------------------- per microphone (Step 1, item 4a)
MAC_MIC = ci.CaptureDevice(name="MacBook Pro Microphone", uid="BuiltInMicrophoneDevice", transport="built_in", rate=48_000)
POD_MIC = ci.CaptureDevice(name="The operator's Airpods", uid="AA-BB:input", transport="bluetooth", rate=24_000)


def through(utt, device):
    import dataclasses
    return dataclasses.replace(utt, device=device)


def test_enrolling_through_a_microphone_makes_that_microphones_print(world):
    g = rte.issue_grant(channel=RAW)                                # the grant names the capture client
    for seed in (1, 4, 5):
        assert offer(through(world.turn(seed), MAC_MIC))
    book = vl.get_voiceprint_ledger()
    mic = ci.voiceprint_channel(through(world.turn(9), MAC_MIC))
    st = book.channel(SPEAKER, mic)
    assert st is not None and book.channel(SPEAKER, RAW) is None    # the microphone's, not the client's
    assert st.anchor.provenance["device_profile"] == MAC_MIC.profile and st.anchor.provenance["grant"] == g.nonce
    from backend.voice_unlock import voice_preparation as vp
    assert st.anchor.provenance["preprocessing"] == vp.current().stamp()   # how its samples were prepared


def test_each_enrollment_sample_is_prepared_with_its_own_turns_spans(world, monkeypatch):
    from backend.voice_unlock import voice_preparation as vp
    rte.issue_grant(channel=RAW)
    turns = {seed: through(world.turn(seed), MAC_MIC) for seed in (1, 4)}     # before prepare is watched
    seen = []
    real = vp.prepare

    def prepare(prep, wav, spans=None):
        seen.append((prep, spans))
        return real(prep, wav, None)                     # the fixture's table knows the split crop
    monkeypatch.setattr(vp, "prepare", prepare)
    embedded = []
    lookup = world.svc._extract_speaker_embedding

    async def extract(pcm):
        embedded.append(pcm)
        return await lookup(pcm)
    world.svc._extract_speaker_embedding = extract
    for seed, spans in ((1, ((0, 32000),)), (4, None)):
        utt = dataclasses.replace(turns[seed], voiced_spans=spans)
        assert offer(utt)
    assert seen == [(vp.current(), ((0, 32000),)), (vp.current(), None)]
    # What is embedded is the prepared clip, never the turn as it arrived.
    assert embedded == [pcm_of(real(vp.current(), turns[s].audio, None)) for s in (1, 4)]


def test_a_microphone_changed_mid_enrollment_begins_it_again_and_never_mixes_two(world):
    rte.issue_grant(channel=RAW)
    assert offer(through(world.turn(1), MAC_MIC))                   # one sample through the MacBook...
    for seed in (4, 5, 6):                                          # ...then the AirPods
        assert offer(through(world.turn(seed), POD_MIC))
    book = vl.get_voiceprint_ledger()
    pods = book.channel(SPEAKER, ci.voiceprint_channel(through(world.turn(9), POD_MIC)))
    assert pods is not None and pods.anchor.stats["samples"] == 3   # the AirPods' three, the MacBook's dropped
    assert book.channel(SPEAKER, ci.voiceprint_channel(through(world.turn(9), MAC_MIC))) is None
