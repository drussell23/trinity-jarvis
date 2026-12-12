"""Thresholds derived from measured scores, per capture channel: the
derivation (synthetic score distributions -> a threshold that meets the target
FAR, with FRR and EER reported), the honest uncalibrated state, re-derivation
when the data changes, operator overrides, and impostor ingestion through the
same path as a raw-tap sample."""
from __future__ import annotations

import asyncio
import json
import math
import types
import wave

import numpy as np
import pytest

from backend.audio import mac_voice_loop as mvl
from backend.core import command_identity as ci
from backend.core import voice_gate as vg
from backend.hud import voice_identity as vi
from backend.voice_unlock import adaptive_enrollment as ace
from backend.voice_unlock import voiceprint_calibration as cal
from backend.voice_unlock import voiceprint_ledger as vl

RAW = mvl.CLIENT
SPEAKER = "Derek J. Russell"
DIM = 192
_OVERRIDES = ("VBI_CONFIDENT_THRESHOLD", "VBI_BORDERLINE_THRESHOLD", "VBI_REJECTION_THRESHOLD",
              "VOICE_VERIFICATION_THRESHOLD", "JARVIS_VOICE_MIN_CONFIDENCE",
              "JARVIS_VOICE_TARGET_FAR_READ", "JARVIS_VOICE_TARGET_FAR_ACT", "JARVIS_VBIA_MIN_IMPOSTORS",
              "JARVIS_VOICE_ENROLL_MIN_SAMPLES")


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    for n in _OVERRIDES:
        monkeypatch.delenv(n, raising=False)
    vl.reset_voiceprint_ledger()
    ace.reset_adaptive_enrollment()
    yield
    vl.reset_voiceprint_ledger()
    ace.reset_adaptive_enrollment()


def rng_scores(seed, n, mu, sd):
    return list(np.clip(np.random.default_rng(seed).normal(mu, sd, n), -1, 1))


# ---------------------------------------------------------------- the derivation

@pytest.mark.parametrize("target", [0.1, 0.01, 0.002])
def test_the_threshold_meets_the_target_far_on_the_impostor_scores(target, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_TARGET_FAR_ACT", str(target))
    genuine = rng_scores(1, 40, 0.70, 0.08)
    impostor = rng_scores(2, 2000, 0.15, 0.10)
    d = cal.derive(genuine, impostor)
    act = d["levels"]["act"]
    assert act["far"] <= target
    t = act["threshold"]
    assert sum(1 for x in impostor if x >= t) / len(impostor) == pytest.approx(act["far"])
    # The lowest such threshold: one score lower and the target is exceeded.
    below = max(x for x in impostor if x < t)
    assert sum(1 for x in impostor if x >= below) / len(impostor) > target
    assert act["frr"] == pytest.approx(sum(1 for x in genuine if x < t) / len(genuine))
    assert 0.0 <= act["far_upper95"] <= 1.0 and act["far_upper95"] >= act["far"]
    assert d["state"] == "calibrated" and 0 <= d["eer"] <= 0.5


def test_the_eer_is_where_the_two_rates_cross():
    genuine = rng_scores(3, 500, 0.6, 0.1)
    impostor = rng_scores(4, 500, 0.3, 0.1)
    eer, t = cal.equal_error(genuine, impostor)
    far, frr = cal.rates(genuine, impostor, t)
    assert abs(far - frr) < 0.02 and eer == pytest.approx((far + frr) / 2)
    d = cal.derive(genuine, impostor)
    assert d["ask_from"] <= d["levels"]["read"]["threshold"]


def test_a_stricter_target_never_gives_a_lower_threshold(monkeypatch):
    genuine, impostor = rng_scores(5, 30, 0.7, 0.1), rng_scores(6, 3000, 0.2, 0.1)
    ts = []
    for target in (0.1, 0.05, 0.01, 0.002, 0.001):
        monkeypatch.setenv("JARVIS_VOICE_TARGET_FAR_ACT", str(target))
        ts.append(cal.derive(genuine, impostor)["levels"]["act"]["threshold"])
    assert ts == sorted(ts)


def test_too_few_impostors_cannot_resolve_the_target(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_TARGET_FAR_ACT", "0.002")
    d = cal.derive(rng_scores(7, 20, 0.7, 0.05), rng_scores(8, 300, 0.1, 0.1))
    assert d["levels"]["act"]["threshold"] is None and "cannot resolve" in d["levels"]["act"]["reason"]
    assert d["levels"]["read"]["threshold"] is not None                  # 300 >= 1/0.01
    assert d["state"] == "partial"
    assert cal.threshold_for_far(rng_scores(9, 499, 0, 1), 0.002) is None
    assert cal.threshold_for_far(rng_scores(9, 500, 0, 1), 0.002) is not None


def test_too_few_genuine_or_impostor_scores_is_uncalibrated(monkeypatch):
    monkeypatch.setenv("JARVIS_VBIA_MIN_IMPOSTORS", "50")
    d = cal.derive(rng_scores(10, 2, 0.7, 0.05), rng_scores(11, 1000, 0.1, 0.1))
    assert d["state"] == "uncalibrated" and "genuine" in d["levels"]["read"]["reason"]
    d = cal.derive(rng_scores(12, 20, 0.7, 0.05), rng_scores(13, 40, 0.1, 0.1))
    assert d["state"] == "uncalibrated" and "at least 50" in d["levels"]["read"]["reason"]
    d = cal.derive([], [])
    assert d["state"] == "uncalibrated" and "eer" not in d


# ---------------------------------------------------------------- from the ledger

def unit(seed, base=None, spread=0.0):
    v = np.random.default_rng(seed).standard_normal(DIM).astype(np.float32)
    if base is not None:
        v = base + spread * v / np.linalg.norm(v) * np.linalg.norm(base)
    return (v / np.linalg.norm(v) * 300).astype(np.float32)


OWNER = unit(1)


def enrolled_book():
    from backend.voice.voiceprint_enrollment import summarize_voiceprint

    book = vl.VoiceprintLedger()
    s = summarize_voiceprint([unit(100 + i, OWNER, 0.3) for i in range(6)], [0.9] * 6)
    a = book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=s.embedding, stats=s.stats())
    return book, a, s


def add_impostors(book, n=600, seed=5000, basis="synthetic: test voices"):
    return book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=RAW,
                                embeddings=[unit(seed + i) for i in range(n)], provenance={"basis": basis})


def view_of(book):
    v = vl.VoiceprintProjection(book)
    v.refresh()
    return v


def test_enrollment_alone_is_uncalibrated_and_says_what_to_do():
    book, _a, s = enrolled_book()
    assert len(s.genuine_scores) == 6 and all(0 < g <= 1 for g in s.genuine_scores)
    rec = cal.recalibrate(SPEAKER, RAW, ledger=book)
    assert rec["stats"]["state"] == "uncalibrated"
    m = cal.marks_for(SPEAKER, RAW, view=view_of(book))
    assert m.read is None and m.act is None and "impostor" in m.reason("read")
    assert cal.marks_for(SPEAKER, "another-mic", view=view_of(book)).reason("read").startswith(
        "the voice check on another-mic is not calibrated")


def test_impostors_calibrate_it_and_the_record_is_projected():
    book, a, _s = enrolled_book()
    add_impostors(book)
    rec = cal.recalibrate(SPEAKER, RAW, ledger=book)
    st = rec["stats"]
    assert st["state"] == "calibrated" and st["template_seq"] == a.seq
    assert st["n_impostor"] == 600 and st["n_genuine"] == 6 and st["impostor_basis"] == ["synthetic: test voices"]
    assert "weak impostor model" in st["limitation"]
    m = cal.marks_for(SPEAKER, RAW, view=view_of(book))
    assert m.state == "calibrated" and m.act >= m.read >= m.ask_from
    assert m.calibration["seq"] == rec["seq"]
    # Same data: not re-recorded.
    assert cal.recalibrate(SPEAKER, RAW, ledger=book)["seq"] == rec["seq"]


def test_it_is_re_derived_when_the_template_or_the_impostors_change(monkeypatch):
    book, _a, _s = enrolled_book()
    add_impostors(book)
    first = cal.recalibrate(SPEAKER, RAW, ledger=book)
    st = book.channel(SPEAKER, RAW)
    book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=unit(900, OWNER, 0.1),
                stats={"score": 0.9, "sample_cos_template": 0.88}, expect_parent=st.active.seq)
    second = cal.recalibrate(SPEAKER, RAW, ledger=book)
    assert second["seq"] > first["seq"] and second["stats"]["n_genuine"] == 7
    assert 0.88 in second["stats"]["genuine"]
    add_impostors(book, n=100, seed=9000)
    third = cal.recalibrate(SPEAKER, RAW, ledger=book)
    assert third["stats"]["n_impostor"] == 700
    ace.rollback(SPEAKER, RAW, reason="t", by="test", ledger=book)       # rollback re-derives too
    assert view_of(book).calibration(SPEAKER, RAW)["stats"]["template_seq"] == book.active(SPEAKER, RAW).seq


def test_acceptance_re_derives_through_the_pipeline():
    book, _a, _s = enrolled_book()
    add_impostors(book)
    cal.recalibrate(SPEAKER, RAW, ledger=book)
    before = view_of(book).calibration(SPEAKER, RAW)["seq"]
    a = ace.AdaptiveEnrollment(ledger=book, clock=lambda: 1e12)
    m = cal.marks_for(SPEAKER, RAW, view=view_of(book))
    ev = ace.Evidence(source="voice_gate", speaker=SPEAKER, channel=RAW, score=0.99, sample="s1",
                      level="live_speaker", outcome="pass", liveness="authentic", contaminated=False)
    out = a.submit_sync(unit(901, OWNER, 0.1), ev)
    assert out.accepted, out.reason
    assert out.stats["bounds"]["pass_at"] == pytest.approx(m.act, abs=1e-6)         # ACE's bar IS the act mark
    after = view_of(book).calibration(SPEAKER, RAW)
    assert after["seq"] > before and after["stats"]["n_genuine"] == 7


def test_ace_does_not_run_uncalibrated():
    book, _a, _s = enrolled_book()
    a = ace.AdaptiveEnrollment(ledger=book, clock=lambda: 1e12)
    ev = ace.Evidence(source="voice_gate", speaker=SPEAKER, channel=RAW, score=0.99, sample="s2",
                      level="live_speaker", outcome="pass", liveness="authentic", contaminated=False)
    out = a.submit_sync(unit(902, OWNER, 0.1), ev)
    assert not out.accepted and "uncalibrated for acting" in out.reason


# ---------------------------------------------------------------- overrides

def test_an_operator_override_replaces_the_derived_mark_and_is_logged(monkeypatch, caplog):
    book, _a, _s = enrolled_book()
    add_impostors(book)
    cal.recalibrate(SPEAKER, RAW, ledger=book)
    derived = cal.marks_for(SPEAKER, RAW, view=view_of(book))
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.777")
    caplog.set_level("WARNING")
    m = cal.marks_for(SPEAKER, RAW, view=view_of(book))
    assert m.act == 0.777 and m.read == derived.read and m.state == "override"
    assert m.overrides == {"act": "VBI_CONFIDENT_THRESHOLD=0.777"}
    assert "OPERATOR OVERRIDE VBI_CONFIDENT_THRESHOLD" in caplog.text
    monkeypatch.setenv("VOICE_VERIFICATION_THRESHOLD", "not-a-number")
    assert cal.marks_for(SPEAKER, RAW, view=view_of(book)).read == derived.read


def test_the_static_floor_is_gone_unless_the_operator_sets_it(monkeypatch):
    assert vi.min_confidence() is None
    monkeypatch.setenv("JARVIS_VOICE_MIN_CONFIDENCE", "0.5")
    assert vi.min_confidence() == 0.5


# ---------------------------------------------------------------- the verifier and the gate

class Svc:
    def __init__(self, result):
        self.result = result
        self.speaker_profiles = {SPEAKER: {"embedding": [1.0]}}

    async def verify_speaker(self, audio, name):
        return dict(self.result)

    def verification_capability(self, s):
        return True, "ready"


def test_an_uncalibrated_verification_is_its_own_verdict():
    ident = vi.VoiceIdentity(service=Svc({"verified": False, "confidence": 0.93, "speaker_name": SPEAKER,
                                          "uncalibrated": True,
                                          "marks": {"state": "uncalibrated",
                                                    "reasons": {"all": "enroll and calibrate"}}}))
    out = asyncio.run(ident.identify(b"x" * 400))
    assert out.verdict == vi.Verdict.UNCALIBRATED.value and not out.approves
    assert "calibrated" in out.spoken_reason and out.marks["state"] == "uncalibrated"


def test_in_enforce_mode_uncalibrated_refuses_acting_aloud_and_lets_conversation_through(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    ident = vi.VoiceIdentity(service=Svc({"verified": False, "confidence": 0.93, "speaker_name": SPEAKER,
                                          "uncalibrated": True, "marks": {"state": "uncalibrated",
                                                                          "reasons": {"all": "x"}}}))
    gate = vg.VoiceGate(ident)
    utt = ci.Utterance(client=RAW, audio=b"RIFF" + b"\x01" * 400, spoken=True)

    def admit(level):
        return asyncio.run(gate.admit(vg.Requirement(level, "t"), utterance=utt))
    act = admit(vg.Assurance.LIVE_SPEAKER)
    assert act.outcome == vg.OUTCOME_REFUSE and not act.proceed
    assert "enroll voiceprint" in act.spoken and "uncalibrated" in act.reason
    assert admit(vg.Assurance.NONE).proceed


def test_the_gate_decides_with_the_verifiers_marks(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    marks = {"state": "calibrated", "read": 0.30, "act": 0.45, "ask_from": 0.25, "reasons": {}}

    class Live(Svc):
        pass
    ident = vi.VoiceIdentity(service=Live({"verified": True, "confidence": 0.40, "speaker_name": SPEAKER,
                                           "marks": marks}))

    async def live(*a, **k):
        return "authentic", ""
    ident.liveness = live
    gate = vg.VoiceGate(ident)
    utt = ci.Utterance(client=RAW, audio=b"RIFF" + b"\x02" * 400, spoken=True)
    read = asyncio.run(gate.admit(vg.Requirement(vg.Assurance.SPEAKER, "t"), utterance=utt))
    act = asyncio.run(gate.admit(vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"), utterance=utt))
    assert read.outcome == vg.OUTCOME_PASS and read.pass_at == 0.30
    assert act.outcome == vg.OUTCOME_CONFIRM and act.pass_at == 0.45       # 0.40: between EER and act


# ---------------------------------------------------------------- impostors through the same path

def test_impostor_clips_go_through_the_raw_tap_normalisation_and_the_verifiers_extractor(monkeypatch, tmp_path):
    seen = {"converted": [], "normalised": 0}
    real = mvl.pcm_f32le_to_wav16

    def counting(*a, **k):
        assert k.get("normalise") is True
        seen["normalised"] += 1
        return real(*a, **k)
    monkeypatch.setattr(mvl, "pcm_f32le_to_wav16", counting)

    class Extract:
        async def _convert_audio_for_verification(self, wav):
            seen["converted"].append(wav[:4])
            return wav

        async def _extract_speaker_embedding(self, pcm):
            return unit(len(pcm))
    book, _a, _s = enrolled_book()
    work = tmp_path / "w"
    work.mkdir()
    files, items = {}, []
    for i in range(3):
        p = work / f"c{i}.wav"
        with wave.open(str(p), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            t = np.arange(16000 + 800 * i) / 16000
            w.writeframes((np.sin(2 * np.pi * 150 * t) * 8000).astype("<i2").tobytes())
        files[p.name], items = p, items + [{"file": p.name, "voice": f"V{i}", "phrase": 0}]
    batch = cal.queue_batch(channel=RAW, basis="recorded: test", items=items, files=files)
    n = asyncio.run(cal.ingest_impostor_inbox(svc=Extract(), ledger=book))
    # Prepared by the policy's preparation (voiced spans): P.56 over the clip as
    # the gate makes it, then again over the voice alone -- and recorded with it.
    from backend.voice_unlock import voice_preparation as vp
    assert n == 3 and seen["normalised"] == 6 and all(h == b"RIFF" for h in seen["converted"])
    assert not batch.exists()
    sets = book.impostors(RAW)
    assert len(sets) == 1 and sets[0][0].shape == (3, DIM)
    assert sets[0][1]["items"][0]["voice"] == "V0" and "P.56" in sets[0][1]["processing"]
    assert sets[0][1]["preprocessing"] == vp.VOICED_SPANS.stamp()


def _wire(clips, errors=()):
    """What `jarvis-audiod render-voices` writes on stdout."""
    import struct
    out = b""
    for e in errors:
        out += (json.dumps({"voice": e, "error": "voice not installed"}) + "\n").encode()
    for i, (voice, samples) in enumerate(clips):
        out += (json.dumps({"voice": voice, "name": voice, "language": "en-GB", "phrase": i % 2,
                            "rate": 16000, "samples": len(samples)}) + "\n").encode()
        out += struct.pack(f"<{len(samples)}f", *samples)
    return out + (json.dumps({"done": True, "clips": len(clips)}) + "\n").encode()


def test_the_daemon_stream_is_parsed_clip_by_clip():
    async def go():
        r = asyncio.StreamReader()
        r.feed_data(_wire([("A", [0.1] * 5), ("B", [0.2] * 3)], errors=["Z"]))
        r.feed_eof()
        return [(h.get("voice"), len(b)) async for h, b in cal.read_voice_stream(r)]
    assert asyncio.run(go()) == [("Z", 0), ("A", 20), ("B", 12)]


def test_system_voices_are_rendered_in_memory_and_only_embeddings_kept(monkeypatch, tmp_path):
    from backend.audio import mac_audio_daemon

    t = np.arange(16000) / 16000
    tone = list((0.3 * np.sin(2 * np.pi * 150 * t)).astype(np.float32))
    stream = _wire([("com.apple.voice.A", tone), ("com.apple.voice.B", tone[:12000])],
                   errors=["com.apple.voice.gone"])
    sent = {}

    class Proc:
        returncode = None

        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(stream)
            self.stdout.feed_eof()
            self.stdin = types.SimpleNamespace(write=lambda b: sent.setdefault("req", json.loads(b)),
                                               drain=_noop, close=lambda: None)

        async def wait(self):
            self.returncode = 0
            return 0

        def kill(self):
            pass

    async def spawn(*argv, **k):
        sent["argv"] = argv
        return Proc()
    exe = tmp_path / "jarvis-audiod"
    monkeypatch.setattr(mac_audio_daemon, "daemon_binary", lambda: exe)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    class Extract:
        async def _convert_audio_for_verification(self, wav):
            return wav

        async def _extract_speaker_embedding(self, pcm):
            return unit(len(pcm))
    book, _a, _s = enrolled_book()
    batch = cal.queue_request(channel=RAW, voices=["com.apple.voice.A", "com.apple.voice.B",
                                                   "com.apple.voice.gone"], phrases=["open safari"])
    assert sorted(p.name for p in batch.iterdir()) == ["manifest.json"]       # a request, no audio
    n = asyncio.run(cal.ingest_impostor_inbox(svc=Extract(), ledger=book))
    assert n == 2 and sent["argv"][1:] == ("render-voices",)
    assert sent["req"] == {"voices": ["com.apple.voice.A", "com.apple.voice.B", "com.apple.voice.gone"],
                           "phrases": ["open safari"]}
    (matrix, prov), = book.impostors(RAW)
    assert matrix.shape == (2, DIM) and "no audio stored" in prov["basis"]
    assert [i["voice"] for i in prov["items"]] == ["com.apple.voice.A", "com.apple.voice.B"]
    # Nothing but the ledger was left behind: no clip, no batch.
    assert not batch.exists()
    leftover = [p for p in cal.voiceprint_dir().rglob("*") if p.is_file() and p.suffix in (".wav", ".aiff", ".caf")]
    assert leftover == []


async def _noop():
    return None


def test_installed_voices_come_from_the_daemons_list(monkeypatch, tmp_path):
    from backend.audio import mac_audio_daemon

    monkeypatch.setattr(mac_audio_daemon, "daemon_binary", lambda: tmp_path / "jarvis-audiod")
    out = json.dumps({"voice": "Daniel", "all": [
        {"identifier": "com.apple.voice.compact.en-GB.Daniel", "name": "Daniel", "language": "en-GB"},
        {"identifier": "com.apple.eloquence.en-US.Eddy", "name": "Eddy", "language": "en-US"},
        {"name": "broken"}]})
    calls = []

    def run(cmd, **k):
        calls.append(cmd)
        return types.SimpleNamespace(stdout=out)
    voices = cal.installed_voices(run=run)
    assert [v["name"] for v in voices] == ["Daniel", "Eddy"]
    assert calls[0][1:] == ["voices", "--json", "--all"]


def test_a_malformed_batch_is_refused_and_removed(tmp_path):
    book, _a, _s = enrolled_book()
    inbox = cal.inbox_dir()
    inbox.mkdir(parents=True, mode=0o700)
    bad = inbox / "batch-bad"
    bad.mkdir()
    (bad / "manifest.json").write_text(json.dumps({"schema": "nope"}))
    assert asyncio.run(cal.ingest_impostor_inbox(svc=object(), ledger=book)) == 0
    assert not bad.exists() and book.impostors(RAW) == []
