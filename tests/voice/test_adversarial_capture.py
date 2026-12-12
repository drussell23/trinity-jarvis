"""AdversarialEvaluator, step 2: gathering the evidence.

The signal measures a replay is told apart by (``pad_features``: CPP across
double reverberation, the effective band, flat-topped clipping), utterance
splitting of long recordings, live capture sessions through the voice loop
(grant purpose, labels, continuations, refusals, keep / discard, the nonce
spent), and file intake (layout, copies not moves, noise mixed at the owner's
measured SNRs). No microphone, no model: the verifier is a stub that maps
audio to a deterministic embedding."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import wave

import numpy as np
import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_identity as ci
from backend.voice_unlock import adversarial_capture as ac
from backend.voice_unlock import pad_features as pf
from backend.voice_unlock import raw_tap_enrollment as rte
from backend.voice_unlock import voiceprint_calibration as cal
from backend.voice_unlock import voiceprint_ledger as vl

RAW = mvl.CLIENT
SPEAKER = "Derek J. Russell"
RATE = 16000
DIM = 192
MIC = ci.CaptureDevice(name="MacBook Pro Microphone", uid="BuiltInMicrophoneDevice", transport="built_in")
#: The microphone's voiceprint channel (command_identity.voiceprint_channel): what the turns through MIC test.
MIC_CHANNEL = ci.voiceprint_channel(ci.Utterance(client=RAW, device=MIC))


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    vl.reset_voiceprint_ledger()
    rte.reset_raw_tap_enrollment()
    ac.reset_adversarial_capture()
    yield
    vl.reset_voiceprint_ledger()
    rte.reset_raw_tap_enrollment()
    ac.reset_adversarial_capture()


# ---------------------------------------------------------------- signals

def voice(seconds=1.5, f0=140.0, seed=0, level=0.2):
    """Harmonics of f0 under a syllable envelope: what the measures see as speech."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * RATE)) / RATE
    # Harmonics to the Nyquist frequency, falling like a glottal source.
    x = sum(np.sin(2 * np.pi * f0 * k * t + rng.uniform(0, 6)) / k for k in range(1, int(RATE / 2 / f0)))
    env = np.clip(np.sin(2 * np.pi * 2.5 * t), 0, None) ** 0.5
    return (level * x * env / np.max(np.abs(x))).astype(np.float32)


def padded(x, pad_s=0.6, noise_db=-60.0, seed=1):
    rng = np.random.default_rng(seed)
    pad = np.zeros(int(pad_s * RATE), np.float32)
    y = np.concatenate([pad, x, pad])
    return (y + 10 ** (noise_db / 20) * rng.standard_normal(y.size)).astype(np.float32)


def rir(rt60_s, seed):
    """An exponentially decaying noise impulse response (a room)."""
    rng = np.random.default_rng(seed)
    n = int(rt60_s * RATE)
    h = rng.standard_normal(n) * np.exp(-6.9 * np.arange(n) / n)
    h[0] = 1.0
    return h / np.sqrt(np.sum(h ** 2))


def conv(x, h):
    y = np.convolve(x, h)[: x.size]
    return (y / np.max(np.abs(y)) * np.max(np.abs(x))).astype(np.float32)


def bandlimit(x, lo, hi):
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(x.size, 1 / RATE)
    X[(f < lo) | (f > hi)] = 0
    return np.fft.irfft(X, x.size).astype(np.float32)


def test_double_reverberation_lowers_the_cepstral_peak_prominence():
    """A replay is the voice through the recording room AND the playback room."""
    x = voice(2.0)
    clean = pf.measure(padded(x), RATE)["cpp_mean_db"]
    once = pf.measure(padded(conv(x, rir(0.35, 1))), RATE)["cpp_mean_db"]
    twice = pf.measure(padded(conv(conv(x, rir(0.35, 1)), rir(0.45, 2))), RATE)["cpp_mean_db"]
    assert clean > once > twice


def test_a_phone_speakers_band_shows_in_the_effective_band():
    x = voice(2.0)
    full = pf.measure(padded(x), RATE)
    phone = pf.measure(padded(bandlimit(x, 400, 3400)), RATE)
    assert phone["band_low_hz"] > full["band_low_hz"]
    assert phone["band_high_hz"] < full["band_high_hz"]
    res = phone["band_resolution_hz"]                     # the envelope resolves edges to the f0 prior
    assert phone["band_high_hz"] <= 3400 + res and phone["band_low_hz"] <= 400 + res
    assert full["band_high_hz"] >= RATE / 2 - res


def test_flat_tops_are_clipping_and_a_natural_peak_is_not():
    x = voice(1.5)
    assert pf.measure(padded(x), RATE)["flat_top_share"] < 1e-3
    clipped = np.clip(x, -0.3 * np.max(np.abs(x)), 0.3 * np.max(np.abs(x)))
    assert pf.measure(padded(clipped), RATE)["flat_top_share"] > 0.01


def test_the_measures_are_finite_or_none_and_never_raise_on_degenerate_clips():
    for clip in (np.zeros(0, np.float32), np.zeros(5, np.float32), np.zeros(RATE, np.float32),
                 np.full(RATE, 0.25, np.float32), np.random.default_rng(3).standard_normal(RATE).astype(np.float32)):
        m = pf.measure(clip, RATE)
        assert m["schema"] == pf.SCHEMA
        for k, v in m.items():
            assert v is None or not isinstance(v, float) or np.isfinite(v), k
    assert pf.measure(np.zeros(RATE, np.float32), RATE)["cpp_mean_db"] is None


def test_the_f0_prior_is_configured_and_always_ordered(monkeypatch):
    monkeypatch.setenv("JARVIS_PAD_F0_MIN_HZ", "80")
    monkeypatch.setenv("JARVIS_PAD_F0_MAX_HZ", "300")
    assert pf.f0_range_hz() == (80.0, 300.0)
    monkeypatch.setenv("JARVIS_PAD_F0_MIN_HZ", "300")
    monkeypatch.setenv("JARVIS_PAD_F0_MAX_HZ", "80")
    lo, hi = pf.f0_range_hz()
    assert lo < hi


def test_a_long_recording_splits_into_its_utterances():
    a, b, c = voice(1.2, seed=1), voice(1.0, seed=2), voice(1.4, seed=3)
    short = np.zeros(int(0.15 * RATE), np.float32)        # pauses inside an utterance
    long_ = np.zeros(int(1.5 * RATE), np.float32)         # gaps between utterances
    x = padded(np.concatenate([a, short, a[:4000], long_, b, short, b[:3000], long_, c]))
    spans = pf.utterances(x, RATE, min_s=0.5)
    assert len(spans) == 3
    assert all((e - s) / RATE >= 0.5 for s, e in spans)
    assert pf.utterances(padded(voice(2.0)), RATE, min_s=0.5)[0][1] > 0
    assert pf.utterances(padded(voice(0.2)), RATE, min_s=0.5) == []       # too short for the verifier
    assert pf.utterances(np.zeros(RATE, np.float32), RATE) == []


# ---------------------------------------------------------------- live capture

class StubVerifier:
    """The verifier's decoder + ECAPA, replaced by a deterministic map."""

    async def _convert_audio_for_verification(self, wav):
        return wav

    async def _extract_speaker_embedding(self, pcm):
        seed = int(hashlib.sha256(pcm).hexdigest()[:8], 16)
        v = np.random.default_rng(seed).standard_normal(DIM).astype(np.float32)
        return v / np.linalg.norm(v)


@pytest.fixture
def world(monkeypatch):
    book = vl.VoiceprintLedger()
    for channel in (RAW, MIC_CHANNEL):                               # the client's print and the microphone's
        book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=channel,
                    embedding=np.ones(DIM, np.float32) / np.sqrt(DIM))
    vl.get_voiceprint_projection().refresh()
    svc = StubVerifier()

    async def service():
        return svc

    monkeypatch.setattr(ac, "_service", service)
    return book


def f32(x):
    return x.astype("<f4").tobytes()


def loop():
    async def speak(k, t):
        return True

    class Proc:
        calls = 0

        async def process_command(self, text, request_id=""):
            Proc.calls += 1
            return {"response": ""}

    vl_ = mvl.VoiceLoop(speak=speak, processor=Proc(), cutoff=lambda: Cutoff(0.1, "default"))
    vl_.input_device = MIC
    return vl_, Proc


async def turn(vloop, uid, x, text="hello", continues="", contamination=0.0):
    await vloop.handle("voice_sample", {"utterance_id": uid, "sample_rate": RATE,
                                        "contamination": {"coherent_fraction": contamination, "basis": "x"}}, f32(x))
    await vloop.handle("turn_end", {"utterance_id": uid, "text": text, "continues": continues})
    for _ in range(3000):           # until the loop has taken the turn (a genuine one also synthesises)
        await asyncio.sleep(0.01)
        if not vloop._tasks:
            break


def progress(nonce):
    return [r for r in rte.read_progress(nonce)[0]]


def test_labels_are_checked_before_a_session_opens():
    assert ac.labels_for("genuine") == {"kind": vl.ADV_GENUINE_LIVE}
    assert ac.labels_for("replay", source="iPhone speaker", note="1 m, quiet")["source"] == "iPhone speaker"
    with pytest.raises(ValueError, match="source"):
        ac.labels_for("replay")
    with pytest.raises(ValueError, match="label"):
        ac.labels_for("human")
    with pytest.raises(ValueError, match="kind"):
        ac.labels_for("other")


def test_a_capture_session_takes_turns_as_labelled_samples_and_keeps_them_as_one_record(world):
    g = rte.issue_grant(channel=RAW, speaker=SPEAKER, purpose=rte.PURPOSE_ADVERSARIAL,
                        labels=ac.labels_for("replay", source="iPhone speaker"))
    vloop, Proc = loop()

    async def go():
        await turn(vloop, "u1", padded(voice(1.5, seed=1)), "jarvis what time is it")
        await turn(vloop, "u2", padded(voice(1.2, seed=2)), "jarvis open mail")
        await turn(vloop, "u3", padded(voice(1.8, seed=3)), "jarvis open mail now", continues="u2")
        await turn(vloop, "u4", padded(voice(1.5, seed=4)), "echo", contamination=0.9)
    asyncio.run(go())
    assert Proc.calls == 0                                          # none of them was a command
    assert [t["outcome"] for t in vloop.turns] == ["adversarial_sample"] * 4
    assert vloop.turns[1].get("superseded_by") == "jarvis open mail now"
    header, rows = ac.read_session(g.nonce)
    assert header["speaker"] == SPEAKER and header["labels"]["kind"] == vl.ADV_REPLAY
    # u3 continues u2: its words include u2's, but its audio is only the
    # resumption (the daemon cuts the sample where the speaker went on), so
    # both rows stand; u4 is refused (echo).
    assert [r["utterance_id"] for r in rows] == ["u1", "u2", "u3"]
    assert rows[2]["continues"] == "u2"
    row = rows[0]["row"]
    assert row["kind"] == vl.ADV_REPLAY and row["origin"] == "live" and row["source"] == "iPhone speaker"
    assert row["device_key"] == MIC.key and row["transport"] == "built_in"
    assert row["features"]["basis"] == "raw_tap" and row["features"]["schema"] == pf.SCHEMA
    assert row["snr_db"] == row["features"]["snr_db"]
    texts = [p["text"] for p in progress(g.nonce)]
    assert any("own voice" in t for t in texts) and not any("replaces the turn" in t for t in texts)
    # Nothing reaches the ledger until the operator keeps it.
    assert world.adversarial(SPEAKER, RAW) == []
    rec = ac.keep(g.nonce)
    sets = vl.VoiceprintLedger().adversarial(SPEAKER, MIC_CHANNEL)       # captured through MIC
    assert len(sets) == 1 and sets[0].seq == rec["seq"] and len(sets[0].rows) == 3
    assert sets[0].provenance["grant"] == g.nonce and sets[0].provenance["origin"] == "live"
    from backend.voice_unlock import voice_preparation as vp
    # One preparation for the session, fixed when it opened, recorded with the set.
    assert header["preprocessing"] == sets[0].provenance["preprocessing"] == vp.current().stamp()
    assert not ac.session_path(g.nonce).exists()
    # The grant's nonce is spent: a stale copy of it is not honoured again.
    rte._write_grant(g)
    vl.get_voiceprint_projection().refresh()
    assert rte.read_grant() == (None, "grant already used")


def test_a_genuine_session_also_records_synthetic_replays_of_each_sample(world):
    """The learning bootstrap's evidence: made in memory from each live
    capture, kept with it, and marked synthetic."""
    from backend.voice_unlock import replay_synthesis as rs

    g = rte.issue_grant(channel=RAW, speaker=SPEAKER, purpose=rte.PURPOSE_ADVERSARIAL,
                        labels=ac.labels_for("genuine"))
    vloop, _ = loop()

    async def go():
        await turn(vloop, "u1", padded(voice(1.5, seed=11)), "one")
        await turn(vloop, "u2", padded(voice(1.2, seed=12)), "two")
        await turn(vloop, "u3", padded(voice(1.6, seed=13)), "two more", continues="u2")
    asyncio.run(go())
    _, rows = ac.read_session(g.nonce)
    n = len(rs.profiles())
    assert [r["utterance_id"] for r in rows] == ["u1", "u2", "u3"] and all(len(r["synthetic"]) == n for r in rows)
    syn = rows[0]["synthetic"][0]["row"]
    assert syn["kind"] == vl.ADV_REPLAY and syn["origin"] == rs.ORIGIN and syn["source"].startswith("synthetic:")
    assert syn["device_key"] == MIC.key and syn["features"]["basis"] == "raw_tap"
    assert syn["synthesis"]["schema"] == rs.SCHEMA
    assert any("synthetic replay" in p["text"] for p in progress(g.nonce))
    ac.keep(g.nonce)
    s_ = vl.VoiceprintLedger().adversarial(SPEAKER, MIC_CHANNEL)[0]
    origins = [r["origin"] for r in s_.rows]
    assert origins.count("live") == 3 and origins.count(rs.ORIGIN) == 3 * n and len(s_.rows) == s_.embeddings.shape[0]


def test_a_replay_session_makes_no_synthetic_rows(world):
    g = rte.issue_grant(channel=RAW, speaker=SPEAKER, purpose=rte.PURPOSE_ADVERSARIAL,
                        labels=ac.labels_for("replay", source="iPhone speaker"))
    vloop, _ = loop()
    asyncio.run(turn(vloop, "u1", padded(voice(1.5, seed=14)), "one"))
    _, rows = ac.read_session(g.nonce)
    assert rows and rows[0]["synthetic"] == []


def test_discarding_keeps_nothing_and_a_session_without_samples_cannot_be_kept(world):
    g = rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ADVERSARIAL, labels=ac.labels_for("genuine"))
    vloop, _ = loop()
    asyncio.run(turn(vloop, "u1", padded(voice(1.5))))
    assert ac.discard(g.nonce) and not ac.session_path(g.nonce).exists()
    with pytest.raises(ValueError, match="no such capture session"):
        ac.keep(g.nonce)
    assert vl.VoiceprintLedger().adversarial(SPEAKER, RAW) == []


def test_enrollment_and_capture_never_take_each_others_turns(world, monkeypatch):
    rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ADVERSARIAL, labels=ac.labels_for("genuine"))
    taken = []

    async def offer(*a, **k):
        taken.append("enrollment")
        raise AssertionError("enrollment must not see an adversarial turn")

    monkeypatch.setattr(rte.get_raw_tap_enrollment().desk(), "offer", offer)
    vloop, _ = loop()
    asyncio.run(turn(vloop, "u1", padded(voice(1.5))))
    assert taken == [] and vloop.turns[-1]["outcome"] == "adversarial_sample"
    # An enrollment grant is not a capture session's.
    rte.revoke_grant()
    ac.reset_adversarial_capture()
    rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ENROLL)
    cap = ac.get_adversarial_capture()
    utt = ci.Utterance(client=RAW, audio=b"RIFF", spoken=True)
    assert asyncio.run(cap.handle_turn(utt, "x")) is False


def test_without_an_enrolled_voiceprint_the_session_says_so_and_ends(monkeypatch):
    async def service():
        return StubVerifier()

    monkeypatch.setattr(ac, "_service", service)
    g = rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ADVERSARIAL, labels=ac.labels_for("genuine"))
    vloop, _ = loop()
    asyncio.run(turn(vloop, "u1", padded(voice(1.5))))
    assert progress(g.nonce)[-1]["event"] == "failed" and "enroll first" in progress(g.nonce)[-1]["text"]
    assert rte.read_grant()[0] is None


def test_a_turn_without_speech_or_audio_is_refused_not_recorded(world):
    g = rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ADVERSARIAL, labels=ac.labels_for("genuine"))
    cap = ac.get_adversarial_capture()
    no_audio = ci.Utterance(client=RAW, audio=None, spoken=True, device=MIC)
    assert asyncio.run(cap.handle_turn(no_audio, "x")) is True
    silence = mvl.pcm_f32le_to_wav16(f32(np.zeros(RATE, np.float32)), RATE)
    assert asyncio.run(cap.handle_turn(ci.Utterance(client=RAW, audio=silence, spoken=True, device=MIC), "y")) is True
    assert ac.read_session(g.nonce)[1] == []
    texts = [p["text"] for p in progress(g.nonce)]
    assert any("without its audio" in t for t in texts) and any("no speech" in t for t in texts)


def test_a_relayed_turn_without_raw_samples_is_measured_from_the_gate_audio(world):
    g = rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ADVERSARIAL, labels=ac.labels_for("genuine"))
    wav = mvl.pcm_f32le_to_wav16(f32(padded(voice(1.5))), RATE, normalise=True)
    cap = ac.get_adversarial_capture()
    assert asyncio.run(cap.handle_turn(ci.Utterance(client=RAW, audio=wav, spoken=True, device=MIC), "z"))
    assert ac.read_session(g.nonce)[1][0]["row"]["features"]["basis"] == "gate_wav"


def test_a_stale_session_file_is_swept_and_a_torn_last_line_is_skipped(world):
    g = rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ADVERSARIAL, labels=ac.labels_for("genuine"))
    vloop, _ = loop()
    asyncio.run(turn(vloop, "u1", padded(voice(1.5))))
    with open(ac.session_path(g.nonce), "a", encoding="utf-8") as fh:
        fh.write('{"type": "row", "utterance_id": "u2", "embe')           # a crash mid-write
    assert [r["utterance_id"] for r in ac.read_session(g.nonce)[1]] == ["u1"]
    assert ac.sweep(live_nonce=g.nonce) == []
    assert ac.sweep() == [g.nonce] and not ac.session_path(g.nonce).exists()


def test_renewing_extends_only_the_live_grant():
    g = rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ADVERSARIAL, labels={"kind": vl.ADV_GENUINE_LIVE},
                        ttl_s=5)
    r = rte.renew_grant(g, ttl_s=500)
    assert r is not None and r.nonce == g.nonce and r.expires_at > g.expires_at and r.labels == g.labels
    rte.revoke_grant()
    assert rte.renew_grant(g) is None
    with pytest.raises(ValueError, match="purpose"):
        rte.issue_grant(channel=RAW, purpose="something")


def test_a_grant_from_before_purposes_is_an_enrollment(tmp_path):
    g = rte.issue_grant(channel=RAW)
    raw = json.loads(rte.grant_path().read_text())
    raw.pop("purpose")
    raw.pop("labels")
    rte.grant_path().write_text(json.dumps(raw))
    os.chmod(rte.grant_path(), 0o600)
    got, _ = rte.read_grant()
    assert got.purpose == rte.PURPOSE_ENROLL and got.labels == {} and got.nonce == g.nonce


# ---------------------------------------------------------------- files

def wav_file(path, x, rate=RATE):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def test_the_file_layout_is_checked(tmp_path):
    with pytest.raises(ValueError, match="not a directory"):
        ac.collect_files(tmp_path / "none")
    (tmp_path / "d" / "other").mkdir(parents=True)
    with pytest.raises(ValueError, match="expected only"):
        ac.collect_files(tmp_path / "d")
    wav_file(tmp_path / "e" / "noise" / "kitchen" / "a.wav", np.zeros(RATE))
    with pytest.raises(ValueError, match="no recordings of other people"):
        ac.collect_files(tmp_path / "e")
    wav_file(tmp_path / "f" / "human" / "loose.wav", np.zeros(RATE))
    with pytest.raises(ValueError, match="one folder per person"):
        ac.collect_files(tmp_path / "f")


def test_ingest_copies_the_files_and_leaves_the_originals(world, tmp_path):
    src = tmp_path / "rec"
    wav_file(src / "human" / "relative-1" / "a.wav", padded(voice(2.0)))
    wav_file(src / "noise" / "fan" / "n.wav", 0.01 * np.random.default_rng(1).standard_normal(3 * RATE))
    batch, n = ac.queue_files(src, channel=RAW, speaker=SPEAKER)
    assert n == 2 and (src / "human" / "relative-1" / "a.wav").exists()
    spec = json.loads((batch / "manifest.json").read_text())
    assert spec["kind"] == ac.KIND_ADVERSARIAL_FILES and spec["speaker"] == SPEAKER
    assert sorted(i["kind"] for i in spec["items"]) == ["human", "noise"]


def test_file_batches_are_split_measured_and_mixed_at_the_owners_snrs(world, tmp_path):
    # The owner's live captures were measured at 8 and 14 dB.
    owner_rows = [{"kind": vl.ADV_GENUINE_LIVE, "origin": "live", "device_key": MIC.key, "snr_db": s}
                  for s in (8.0, 14.0)]
    world.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=RAW,
                          embeddings=[np.ones(DIM, np.float32)] * 2, provenance={"rows": owner_rows})
    gap = np.zeros(int(1.5 * RATE), np.float32)
    src = tmp_path / "rec"
    wav_file(src / "human" / "relative-1" / "a.wav",
             padded(np.concatenate([voice(1.2, seed=5), gap, voice(1.3, seed=6)]), noise_db=-70))
    wav_file(src / "noise" / "fan" / "n.wav", 0.02 * np.random.default_rng(2).standard_normal(4 * RATE))
    ac.queue_files(src, channel=RAW, speaker=SPEAKER)
    n = asyncio.run(cal.ingest_impostor_inbox(svc=StubVerifier(), ledger=world))
    assert n == 4                                                   # 2 utterances x (clean + 1 noise bed)
    human = [r for s in world.adversarial(SPEAKER, RAW) for r in s.rows if r["kind"] == vl.ADV_HUMAN]
    assert len(human) == 4 and all(r["origin"] == "file" and r["device_key"] == "file" for r in human)
    from backend.voice_unlock import voice_preparation as vp
    files = [s for s in world.adversarial(SPEAKER, RAW) if s.provenance.get("origin") == "file"]
    assert [s.provenance["preprocessing"] for s in files] == [vp.current().stamp()]
    assert all(r["person"] == "relative-1" for r in human)
    mixed = [r for r in human if r.get("augmented")]
    assert sorted(r["augmented"]["target_snr_db"] for r in mixed) == [8.0, 14.0]
    for r in mixed:                                                 # the mix lands where it was aimed
        assert r["snr_db"] == pytest.approx(r["augmented"]["target_snr_db"], abs=2.5)
    assert not any(cal.inbox_dir().iterdir())                       # the batch (and its audio) is gone


def test_without_live_owner_captures_noise_is_not_mixed(world, tmp_path):
    src = tmp_path / "rec"
    wav_file(src / "human" / "p" / "a.wav", padded(voice(1.5)))
    wav_file(src / "noise" / "fan" / "n.wav", 0.02 * np.random.default_rng(2).standard_normal(2 * RATE))
    ac.queue_files(src, channel=RAW, speaker=SPEAKER)
    assert asyncio.run(cal.ingest_impostor_inbox(svc=StubVerifier(), ledger=world)) == 1
    rows = world.adversarial(SPEAKER, RAW)[0].rows
    assert len(rows) == 1 and not rows[0].get("augmented")


def test_mixing_hits_the_target_snr_and_never_clips():
    x = padded(voice(2.0, level=0.9), noise_db=-80)
    n = np.random.default_rng(4).standard_normal(RATE).astype(np.float32)
    for target in (0.0, 6.0, 20.0):
        y = ac.mix_at_snr(x, n, target, RATE)
        assert np.max(np.abs(y)) < 1.0
        assert pf.measure(y, RATE)["snr_db"] == pytest.approx(target, abs=2.5)


# ---------------------------------------------------------------- the operator's command

def test_capture_needs_a_terminal_a_trusted_ledger_and_an_enrolled_voice(world, monkeypatch, capsys):
    from backend.voice_unlock import enroll_voiceprint as cli
    from backend.voice_unlock import voiceprint_anchor as va

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cli.main(["adversarial", "capture", "--kind", "genuine"]) == 2
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert cli.main(["adversarial", "capture", "--kind", "replay"]) == 2          # no --source
    va.reset_memory_anchor()                                                      # ledger not trusted
    assert cli.main(["adversarial", "capture", "--kind", "genuine"]) == 1
    assert "not trusted" in capsys.readouterr().err
    assert rte.read_grant()[0] is None                                            # no session opened


def test_a_fresh_process_and_the_keeping_command_see_what_was_kept(world, capsys):
    """The operator's report: `Kept: 30 sample(s)` followed by `none yet` --
    the command's projection predated its own append, and a fresh `status`
    read a projection never built. Both read the ledger as it is now."""
    from backend.voice_unlock import enroll_voiceprint as cli

    view = vl.get_voiceprint_projection()
    view.refresh()                                                  # built before the session, as the command does
    g = rte.issue_grant(channel=RAW, purpose=rte.PURPOSE_ADVERSARIAL, labels=ac.labels_for("genuine"))
    vloop, _ = loop()
    asyncio.run(turn(vloop, "u1", padded(voice(1.5))))
    ac.keep(g.nonce)
    assert ac.summary(SPEAKER, MIC_CHANNEL)[vl.ADV_GENUINE_LIVE]["rows"] == 1
    vl.reset_voiceprint_ledger()                                    # a new process: nothing built yet
    assert cli.main(["adversarial", "status"]) == 0
    assert "genuine_live" in capsys.readouterr().out
    assert ac.genuine_snrs(SPEAKER, MIC_CHANNEL)


def test_status_summarises_the_evidence(world, capsys):
    from backend.voice_unlock import enroll_voiceprint as cli

    rows = [{"kind": vl.ADV_REPLAY, "origin": "live", "device_key": MIC.key, "device": MIC.name, "snr_db": 12.0,
             "source": "iPhone speaker"},
            {"kind": vl.ADV_HUMAN, "origin": "file", "device_key": "file", "snr_db": 20.0, "person": "p1"}]
    world.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=RAW,
                          embeddings=[np.ones(DIM, np.float32)] * 2, provenance={"rows": rows})
    vl.get_voiceprint_projection().refresh()
    assert cli.main(["adversarial", "status"]) == 0
    out = capsys.readouterr().out
    assert "replay" in out and "via iPhone speaker" in out and "human_impostor" in out and "1 people" in out
    s = ac.summary(SPEAKER, RAW)
    assert s[vl.ADV_REPLAY]["snr_db"] == [12.0, 12.0] and s[vl.ADV_HUMAN]["origins"] == ["file"]


def test_a_live_sample_is_embedded_with_its_own_spans_and_the_sessions_preparation(world, monkeypatch):
    from backend.voice_unlock import voice_preparation as vp
    rte.issue_grant(channel=RAW, speaker=SPEAKER, purpose=rte.PURPOSE_ADVERSARIAL,
                    labels=ac.labels_for("replay", source="iPhone speaker"))
    seen = []
    real = cal.embed_gate_wav

    async def embed(wav, svc, *, preparation, spans=None):
        seen.append((preparation, spans))
        return await real(wav, svc, preparation=preparation, spans=spans)
    monkeypatch.setattr(cal, "embed_gate_wav", embed)
    vloop, _ = loop()
    x = padded(voice(1.5, seed=1))

    async def go():
        await vloop.handle("voice_sample", {"utterance_id": "u1", "sample_rate": RATE, "voiced_spans": [[4000, 28000]],
                                            "contamination": {"coherent_fraction": 0.0, "basis": "x"}}, f32(x))
        await vloop.handle("turn_end", {"utterance_id": "u1", "text": "jarvis what time is it", "continues": ""})
        for _ in range(3000):
            await asyncio.sleep(0.01)
            if not vloop._tasks:
                break
    asyncio.run(go())
    assert len(seen) == 1 and seen[0][0] == vp.current()
    assert seen[0][1] is not None and len(seen[0][1]) == 1                    # the daemon's span, as the WAV's range


def test_a_genuine_samples_synthetic_replays_are_embedded_with_the_sessions_preparation(world, monkeypatch):
    from backend.voice_unlock import replay_synthesis as rs
    from backend.voice_unlock import voice_preparation as vp
    rte.issue_grant(channel=RAW, speaker=SPEAKER, purpose=rte.PURPOSE_ADVERSARIAL, labels=ac.labels_for("genuine"))
    seen = []
    real = cal.embed_through_the_gate_path

    async def embed(f32_, rate, svc, *, preparation):
        seen.append(preparation)
        return await real(f32_, rate, svc, preparation=preparation)
    monkeypatch.setattr(cal, "embed_through_the_gate_path", embed)
    vloop, _ = loop()
    asyncio.run(turn(vloop, "u1", padded(voice(1.5, seed=11)), "one"))
    assert len(seen) == len(rs.profiles()) and set(seen) == {vp.current()}     # the session's one preparation
