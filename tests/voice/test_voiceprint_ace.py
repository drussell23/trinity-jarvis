"""Voiceprint ledger (versions per channel, append-only, hash-chained) and
Adaptive Continuous Enrollment: every guard, with a test double for the
speaker-embedding model."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import os
import stat
import types

import numpy as np
import pytest

from backend.core import command_identity as ci
from backend.core import voice_gate as vg
from backend.hud import voice_identity as vi
from backend.voice_unlock import adaptive_enrollment as ace
from backend.voice_unlock import voiceprint_ledger as vl

RAW = "jarvis-audiod"
DIM = 192
SPEAKER = "Derek J. Russell"


@pytest.fixture(autouse=True)
def private_dir(tmp_path, monkeypatch):
    d = tmp_path / "voiceprint"
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(d))
    for name in ("JARVIS_VOICE_ACE_MAX_DRIFT", "JARVIS_VOICE_ACE_ENABLED", "JARVIS_VOICE_ACE_MEMORY",
                 "JARVIS_VOICE_ACE_SIGMA", "JARVIS_VOICE_ACE_MIN_INTERVAL_S",
                 "VBI_CONFIDENT_THRESHOLD"):
        monkeypatch.delenv(name, raising=False)
    vl.reset_voiceprint_ledger()
    ace.reset_adaptive_enrollment()
    yield d
    vl.reset_voiceprint_ledger()
    ace.reset_adaptive_enrollment()


def unit(seed: int, base: np.ndarray = None, spread: float = 0.0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(DIM).astype(np.float32)
    if base is not None:
        v = base + spread * v / np.linalg.norm(v) * np.linalg.norm(base)
    return (v / np.linalg.norm(v) * 300.0).astype(np.float32)


OWNER = unit(1)


def owner_sample(seed: int, spread: float = 0.35) -> np.ndarray:
    return unit(1000 + seed, OWNER, spread)


ENROLL_STATS = None


def calibrate(book: vl.VoiceprintLedger, n: int = 600) -> None:
    """Impostor voices (unrelated directions) through the channel, then the
    derivation: the act mark ACE's bar comes from."""
    from backend.voice_unlock import voiceprint_calibration as cal

    book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=RAW,
                         embeddings=[unit(5000 + i) for i in range(n)],
                         provenance={"basis": "synthetic: test"})
    cal.recalibrate(SPEAKER, RAW, ledger=book)


def act_mark(book: vl.VoiceprintLedger) -> float:
    from backend.voice_unlock import voiceprint_calibration as cal

    view = vl.VoiceprintProjection(book)
    view.refresh()
    return cal.marks_for(SPEAKER, RAW, view=view).act


def enroll(book: vl.VoiceprintLedger, channel: str = RAW, n: int = 6) -> vl.Version:
    from backend.voice.voiceprint_enrollment import summarize_voiceprint

    s = summarize_voiceprint([owner_sample(i) for i in range(n)], [0.9] * n)
    return book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=channel, embedding=s.embedding,
                       provenance={"channel": channel, "tap": "raw", "grant": "g" * 32},
                       stats=s.stats())


# ---------------------------------------------------------------- the ledger

def test_versions_replay_per_channel_and_roll_back_to_the_anchor(private_dir):
    book = vl.VoiceprintLedger()
    a = enroll(book)
    st = book.channel(SPEAKER, RAW)
    assert st.anchor.seq == st.active.seq == a.seq and st.drift == pytest.approx(0.0, abs=1e-6)
    moved = book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=owner_sample(99),
                        stats={"score": 0.93}, expect_parent=a.seq)
    st = book.channel(SPEAKER, RAW)
    assert st.active.seq == moved.seq and st.updates_since_anchor == 1
    assert st.accepted_scores == [0.93] and st.drift > 0
    back = book.rollback(SPEAKER, RAW, reason="test", by="operator")
    st = book.channel(SPEAKER, RAW)
    assert st.active.seq == back.seq and back.digest == a.digest and st.drift == pytest.approx(0, abs=1e-6)
    assert [r["event"] for r in book.records()] == ["enroll", "ace", "rollback"]
    assert book.channel(SPEAKER, "browser-page") is None


def test_the_files_are_private_and_another_process_sees_appends(private_dir):
    book = vl.VoiceprintLedger()
    enroll(book)
    assert stat.S_IMODE(os.stat(book.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(private_dir).st_mode) == 0o700
    other = vl.VoiceprintLedger()                      # the CLI, say
    other.rollback(SPEAKER, RAW, reason="r", by="cli")
    assert book.active(SPEAKER, RAW).event == vl.EVENT_ROLLBACK


def test_an_edited_record_breaks_the_chain_and_nothing_is_appended_after_it(private_dir):
    book = vl.VoiceprintLedger()
    enroll(book)
    book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=owner_sample(5), stats={"score": 0.9})
    lines = book.path.read_text().splitlines()
    rec = json.loads(lines[0])
    rec["stats"]["samples"] = 999                       # tamper with the anchor's record
    lines[0] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    book.path.write_text("\n".join(lines) + "\n")
    fresh = vl.VoiceprintLedger()
    # Record 2 no longer chains to record 1, and the chain cannot say which of
    # the two was edited: neither is used (the tampered anchor used to be
    # served as "the verified prefix").
    assert fresh.broken_at() == 1
    assert fresh.active(SPEAKER, RAW) is None and fresh.channels() == []
    view = vl.VoiceprintProjection(fresh)
    view.refresh()
    assert view.broken_at == 1 and view.template(SPEAKER, RAW) is None
    with pytest.raises(vl.LedgerIntegrityError):
        fresh.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=owner_sample(6))


def test_a_corrupt_embedding_is_refused_as_unreadable(private_dir):
    book = vl.VoiceprintLedger()
    enroll(book)
    rec = json.loads(book.path.read_text())
    rec["digest"] = "0" * 16
    book.path.write_text(json.dumps(rec) + "\n")
    assert vl.VoiceprintLedger().broken_at() == 1 and vl.VoiceprintLedger().channels() == []


def test_updates_need_an_anchor_a_fresh_parent_and_a_finite_vector(private_dir):
    book = vl.VoiceprintLedger()
    with pytest.raises(ValueError):
        book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=OWNER)
    with pytest.raises(ValueError):
        book.rollback(SPEAKER, RAW, reason="r", by="b")
    a = enroll(book)
    with pytest.raises(vl.StaleParentError):
        book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=OWNER, expect_parent=a.seq + 7)
    bad = OWNER.copy()
    bad[3] = np.nan
    with pytest.raises(ValueError):
        book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=bad)
    with pytest.raises(ValueError):
        book.append("overwrite", speaker=SPEAKER, channel=RAW, embedding=OWNER)


def test_a_legacy_snapshot_is_restorable_but_is_not_a_channel(private_dir):
    book = vl.VoiceprintLedger()
    v = book.append(vl.EVENT_LEGACY_SNAPSHOT, speaker=SPEAKER, channel=vl.LEGACY_CHANNEL, embedding=OWNER)
    assert book.legacy_snapshot(SPEAKER).digest == v.digest
    assert np.allclose(book.version(v.seq).embedding, OWNER)
    assert book.channels() == []
    assert book.nonce_used("g" * 32) is False
    enroll(book)
    assert book.nonce_used("g" * 32) is True


# ---------------------------------------------------------------- ACE: doubles

class Svc:
    """The verifier's decoder and ECAPA extractor, as a table."""

    def __init__(self):
        self.embeddings = {}

    async def _convert_audio_for_verification(self, audio):
        return audio

    async def _extract_speaker_embedding(self, pcm):
        return self.embeddings.get(pcm)


class Voice:
    def __init__(self, svc):
        self.svc = svc

    async def service(self):
        return self.svc


def passed(audio: bytes, score: float = 0.97, *, level=vg.Assurance.LIVE_SPEAKER,
           outcome=vg.OUTCOME_PASS, live="authentic"):
    ident = vi.Identification(verdict="verified", confidence=score, speaker=SPEAKER)
    return vg.GateDecision(level, outcome, "test", confidence=score, liveness=live,
                           sample=vi.sample_digest(audio), identification=ident)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


@pytest.fixture
def learner(private_dir):
    clock = Clock()
    clock.t = 1.8e9
    book = vl.VoiceprintLedger(clock=clock)
    anchor = enroll(book)
    calibrate(book)
    svc = Svc()
    clock.t = anchor.at + 10 * 3600
    a = ace.AdaptiveEnrollment(ledger=book, identity=Voice(svc), clock=clock)

    def sample(seed, emb=None, client=RAW, contaminated=False):
        audio = f"audio-{seed}".encode() * 40
        svc.embeddings[audio] = owner_sample(seed, 0.2) if emb is None else emb
        utt = ci.Utterance(client=client, audio=audio, spoken=True,
                           contamination=0.5 if contaminated else 0.0, contamination_cutoff=0.1)
        return utt, audio

    return types.SimpleNamespace(book=book, anchor=anchor, svc=svc, clock=clock, ace=a, sample=sample)


def learn(L, utt, decision):
    return asyncio.run(L.ace.learn(utt, decision))


# ---------------------------------------------------------------- ACE: guards

def test_an_authenticated_live_clean_sample_moves_the_template_by_the_running_mean(learner):
    L = learner
    utt, audio = L.sample(1)
    out = learn(L, utt, passed(audio))
    assert out.accepted, out.reason
    st = L.book.channel(SPEAKER, RAW)
    assert st.active.seq == out.version and st.active.event == vl.EVENT_ACE
    n = L.anchor.stats["samples"]
    assert out.stats["bounds"]["alpha"] == pytest.approx(1.0 / (n + 1), rel=1e-5)
    assert 0 < st.drift <= out.stats["bounds"]["max_drift"]
    assert st.active.provenance["liveness"] == "authentic"
    assert out.stats["sample_digest"] == vi.sample_digest(audio)


@pytest.mark.parametrize("decision_kw,why", [
    ({"level": vg.Assurance.SPEAKER}, "acting level"),
    ({"outcome": vg.OUTCOME_CONFIRM}, "acting level"),
    ({"outcome": vg.OUTCOME_REFUSE}, "acting level"),
    ({"live": "spoofed"}, "liveness"),
    ({"live": "timeout"}, "liveness"),
    ({"live": ""}, "liveness"),
])
def test_only_an_acting_level_live_pass_teaches(learner, decision_kw, why):
    utt, audio = learner.sample(2)
    out = learn(learner, utt, passed(audio, **decision_kw))
    assert not out.accepted and why in out.reason
    assert learner.book.channel(SPEAKER, RAW).updates_since_anchor == 0


def test_an_echo_contaminated_sample_never_teaches(learner):
    utt, audio = learner.sample(3, contaminated=True)
    out = learn(learner, utt, passed(audio))
    assert not out.accepted and "contaminated" in out.reason


def test_a_browser_sample_never_drifts_the_raw_tap_print(learner):
    before = learner.book.active(SPEAKER, RAW).digest
    utt, audio = learner.sample(4, client="browser-page")
    out = learn(learner, utt, passed(audio))
    assert not out.accepted and "no operator-enrolled anchor" in out.reason
    assert learner.book.active(SPEAKER, RAW).digest == before
    assert [r["event"] for r in learner.book.records() if r["event"] in ("enroll", "ace")] == ["enroll"]


def test_a_borderline_score_never_teaches_and_the_band_is_measured(learner, monkeypatch):
    pass_at = act_mark(learner.book)
    assert pass_at is not None
    band = learner.anchor.stats["pairwise_std"]
    utt, audio = learner.sample(5)
    out = learn(learner, utt, passed(audio, score=pass_at + band / 2))
    assert not out.accepted and "borderline" in out.reason
    assert out.stats["bounds"]["band_basis"] == "enrollment_spread"
    # With enough authenticated scores observed, the band is their spread.
    from backend.voice.voiceprint_enrollment import min_samples
    observed = [pass_at + 0.02 + 0.01 * (i % 3) for i in range(min_samples())]
    for i, sc in enumerate(observed):
        u, a = learner.sample(100 + i)
        learn(learner, u, passed(a, score=sc))
    u, a = learner.sample(200)
    out = learn(learner, u, passed(a, score=pass_at + 0.001))
    assert out.stats["bounds"]["band_basis"].startswith("observed")


def test_a_sample_further_from_the_anchor_than_the_owners_own_spread_never_teaches(learner):
    utt, audio = learner.sample(6, emb=unit(777))      # another voice
    out = learn(learner, utt, passed(audio))
    assert not out.accepted and "below the enrollment floor" in out.reason
    assert out.stats["sample_cos_anchor"] < out.stats["bounds"]["floor_cos"]


def test_cumulative_drift_is_bounded_by_configuration(learner, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ACE_MAX_DRIFT", "1e-7")
    utt, audio = learner.sample(7)
    out = learn(learner, utt, passed(audio))
    assert not out.accepted and "drift bound" in out.reason
    assert out.stats["bounds"]["drift_basis"] == "configured"


def test_the_drift_bound_defaults_to_the_enrollment_samples_own_distance(learner):
    utt, audio = learner.sample(8)
    out = learn(learner, utt, passed(audio))
    assert out.stats["bounds"]["max_drift"] == pytest.approx(
        1.0 - learner.anchor.stats["sample_to_anchor_mean"], rel=1e-5)


def test_one_update_cannot_turn_the_template_more_than_one_edge_sample_would(learner):
    st = learner.book.channel(SPEAKER, RAW)
    b = ace.derive_bounds(st, [], 0.85, 3)
    tight = ace.Bounds(**{**b.__dict__, "max_step_angle": 1e-6})
    new, why, stats = ace.plan_update(st, owner_sample(9, 0.2), 0.97, tight)
    assert new is None and "per-update bound" in why
    new, why, stats = ace.plan_update(st, owner_sample(9, 0.2), 0.97, b)
    assert new is not None and stats["step_angle"] <= b.max_step_angle
    # The bound is the EMA weight times the furthest angle enrollment accepts.
    assert b.max_step_angle == pytest.approx(b.alpha * math.acos(b.floor_cos))


def test_updates_are_rate_limited(learner, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ACE_MIN_INTERVAL_S", "600")
    u1, a1 = learner.sample(10)
    assert learn(learner, u1, passed(a1)).accepted
    u2, a2 = learner.sample(11)
    out = learn(learner, u2, passed(a2))
    assert not out.accepted and "rate-limited" in out.reason
    learner.clock.t += 601
    u3, a3 = learner.sample(12)
    assert learn(learner, u3, passed(a3)).accepted


def test_a_sample_is_considered_once_however_many_steps_pass_it(learner):
    utt, audio = learner.sample(13)
    assert learn(learner, utt, passed(audio)).accepted
    learner.clock.t += 10 ** 6
    out = learn(learner, utt, passed(audio))
    assert not out.accepted and "already considered" in out.reason


def test_an_embedding_from_another_model_never_teaches(learner):
    utt, audio = learner.sample(14, emb=np.ones(256, dtype=np.float32))
    out = learn(learner, utt, passed(audio))
    assert not out.accepted and "dimension" in out.reason


def test_no_embedding_and_no_verifier_are_refusals(learner):
    utt, audio = learner.sample(15)
    learner.svc.embeddings.clear()
    assert "no embedding" in learn(learner, utt, passed(audio)).reason
    learner.ace._identity = types.SimpleNamespace(service=lambda: _none())
    utt, audio = learner.sample(16)
    assert "not loaded" in learn(learner, utt, passed(audio)).reason


async def _none():
    return None


def test_an_anchor_without_enrollment_statistics_fails_closed(private_dir):
    book = vl.VoiceprintLedger()
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=OWNER, stats={})
    from backend.voice_unlock import voiceprint_calibration as cal
    book.append_evidence(vl.EVENT_CALIBRATION, speaker=SPEAKER, channel=RAW,
                         stats={"state": "calibrated", "levels": {"act": {"threshold": 0.3},
                                                                  "read": {"threshold": 0.2}}})
    svc = Svc()
    a = ace.AdaptiveEnrollment(ledger=book, identity=Voice(svc), clock=lambda: 1e12)
    audio = b"x" * 400
    svc.embeddings[audio] = owner_sample(1)
    out = asyncio.run(a.learn(ci.Utterance(client=RAW, audio=audio, spoken=True), passed(audio)))
    assert not out.accepted and "no enrollment statistics" in out.reason


def test_a_template_moved_meanwhile_is_not_overwritten(learner, monkeypatch):
    real = learner.book.append

    def racing(*a, **k):
        vl.VoiceprintLedger().rollback(SPEAKER, RAW, reason="operator, concurrently", by="cli")
        return real(*a, **k)

    monkeypatch.setattr(learner.book, "append", racing)
    utt, audio = learner.sample(17)
    out = learn(learner, utt, passed(audio))
    assert not out.accepted and "moved meanwhile" in out.reason
    assert learner.book.active(SPEAKER, RAW).event == vl.EVENT_ROLLBACK


def test_consider_only_schedules_and_can_be_switched_off(learner, monkeypatch):
    async def go():
        utt, audio = learner.sample(18)
        learner.ace.consider(utt, passed(audio))
        assert learner.book.channel(SPEAKER, RAW).updates_since_anchor == 0   # not yet: off-path
        await learner.ace.drain()
        assert learner.book.channel(SPEAKER, RAW).updates_since_anchor == 1
        monkeypatch.setenv("JARVIS_VOICE_ACE_ENABLED", "false")
        learner.clock.t += 10 ** 6
        utt, audio = learner.sample(19)
        learner.ace.consider(utt, passed(audio))
        await learner.ace.drain()
        assert learner.book.channel(SPEAKER, RAW).updates_since_anchor == 1
    asyncio.run(go())


def test_a_fault_inside_learning_is_an_outcome_not_an_exception(learner):
    class Boom(Svc):
        async def _convert_audio_for_verification(self, audio):
            raise RuntimeError("decoder died")
    learner.ace._identity = Voice(Boom())
    utt, audio = learner.sample(20)
    out = learn(learner, utt, passed(audio))
    assert not out.accepted and out.reason.startswith("fault: RuntimeError")


def test_the_ema_weight_never_falls_below_the_configured_memory(learner, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ACE_MEMORY", "4")
    st = learner.book.channel(SPEAKER, RAW)
    assert ace.derive_bounds(st, [], 0.85, 3).alpha == pytest.approx(0.25)


# ---------------------------------------------------------------- the gate hands it over

def pin_marks(monkeypatch):
    """Gate-flow tests: marks pinned through the explicit operator overrides."""
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.85")
    monkeypatch.setenv("VBI_BORDERLINE_THRESHOLD", "0.75")
    monkeypatch.setenv("VBI_REJECTION_THRESHOLD", "0.60")


class GateVoice:
    def __init__(self, live="authentic", conf=0.97, verdict="verified"):
        self.live, self.conf, self.verdict = live, conf, verdict
        self.channels = []

    def enrolled_speaker(self):
        return SPEAKER

    async def identify(self, audio, *, sample=""):
        utt = ci.command_utterance.get()
        self.channels.append(getattr(utt, "client", None))
        return vi.Identification(verdict=self.verdict, confidence=self.conf, speaker=SPEAKER,
                                 spoken_reason="no")

    async def liveness(self, audio, *, speaker, confidence):
        return self.live, ""


@pytest.mark.parametrize("live,conf,verdict,level,taught", [
    ("authentic", 0.97, "verified", vg.Assurance.LIVE_SPEAKER, True),
    ("spoofed", 0.97, "verified", vg.Assurance.LIVE_SPEAKER, False),
    ("timeout", 0.97, "verified", vg.Assurance.LIVE_SPEAKER, False),
    ("authentic", 0.70, "verified", vg.Assurance.LIVE_SPEAKER, False),     # uncertain: asked again
    ("authentic", 0.97, "rejected", vg.Assurance.LIVE_SPEAKER, False),
    ("authentic", 0.97, "verified", vg.Assurance.SPEAKER, False),          # reading, not acting
])
def test_the_gate_hands_over_only_an_acting_live_pass(monkeypatch, live, conf, verdict, level, taught):
    seen = []
    monkeypatch.setattr(ace, "get_adaptive_enrollment",
                        lambda: types.SimpleNamespace(consider=lambda u, d: seen.append((u, d))))
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "observe")
    pin_marks(monkeypatch)
    voice = GateVoice(live, conf, verdict)
    utt = ci.Utterance(client=RAW, audio=b"RIFF" + b"\x02" * 400, spoken=True)
    d = asyncio.run(vg.VoiceGate(voice).admit(vg.Requirement(level, "test"), utterance=utt))
    assert bool(seen) is taught
    if taught:
        assert seen[0][0] is utt and seen[0][1] is d and d.outcome == vg.OUTCOME_PASS
    # The verifier sees the judged utterance in context: its channel picks the template.
    assert voice.channels == [RAW]


def test_learning_failing_to_load_never_touches_the_command(monkeypatch):
    def broken():
        raise ImportError("no ACE")
    monkeypatch.setattr(ace, "get_adaptive_enrollment", broken)
    pin_marks(monkeypatch)
    utt = ci.Utterance(client=RAW, audio=b"RIFF" + b"\x03" * 400, spoken=True)
    d = asyncio.run(vg.VoiceGate(GateVoice()).admit(
        vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"), utterance=utt))
    assert d.outcome == vg.OUTCOME_PASS


# ---------------------------------------------------------------- the projection (what verification reads)

def test_a_missing_or_empty_ledger_projects_to_nothing_enrolled(private_dir):
    view = vl.VoiceprintProjection(vl.VoiceprintLedger())
    assert view.ready is False and view.template(SPEAKER, RAW) is None
    view.refresh()
    assert view.ready and view.channels() == [] and view.broken_at is None
    private_dir.mkdir(mode=0o700)
    (private_dir / vl.LEDGER_NAME).write_text("")
    view.refresh()
    assert view.ready and view.template(SPEAKER, RAW) is None


def test_reading_the_projection_never_touches_the_file(private_dir, monkeypatch):
    book = vl.VoiceprintLedger()
    a = enroll(book)
    view = vl.VoiceprintProjection(book)
    view.refresh()
    import builtins
    import pathlib

    def no_io(*a, **k):
        raise AssertionError("file I/O on the verification path")
    monkeypatch.setattr(builtins, "open", no_io)
    monkeypatch.setattr(os, "stat", no_io)
    monkeypatch.setattr(pathlib.Path, "stat", no_io)
    assert view.template(SPEAKER, RAW).seq == a.seq
    assert view.channel(SPEAKER, RAW).anchor.seq == a.seq
    assert view.nonce_used("g" * 32) and view.speakers() == [SPEAKER]


def test_appends_are_projected_incrementally_and_from_another_process(private_dir):
    book = vl.VoiceprintLedger()
    a = enroll(book)
    view = vl.VoiceprintProjection(book)
    view.refresh()
    offset = view._offset
    other = vl.VoiceprintLedger()                                   # the operator's CLI
    moved = other.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=owner_sample(40),
                         stats={"score": 0.9})
    assert view.template(SPEAKER, RAW).seq == a.seq                 # not yet looked
    assert view.refresh() is True and view._offset > offset         # only the new bytes read
    assert view.template(SPEAKER, RAW).seq == moved.seq
    assert view.refresh() is False                                  # nothing new


def test_a_tampered_tail_is_served_up_to_the_last_valid_event_and_writes_are_refused(private_dir):
    book = vl.VoiceprintLedger()
    a = enroll(book)
    view = vl.VoiceprintProjection(book)
    view.refresh()
    with open(book.path, "a", encoding="utf-8") as fh:
        fh.write('{"schema": "voiceprint_ledger.1", "seq": 2, "prev": "forged"}\n')
    view.refresh()
    assert view.broken_at == 2 and view.template(SPEAKER, RAW).seq == a.seq
    with pytest.raises(vl.LedgerIntegrityError):
        book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=owner_sample(41))
    again = vl.VoiceprintProjection(vl.VoiceprintLedger())          # a restart sees the same
    again.refresh()
    assert again.broken_at == 2 and again.template(SPEAKER, RAW).seq == a.seq


def test_a_ledger_replaced_by_a_shorter_one_is_truncation_and_nothing_is_served(private_dir):
    book = vl.VoiceprintLedger()
    enroll(book)
    book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=owner_sample(42), stats={"score": .9})
    view = vl.VoiceprintProjection(book)
    view.refresh()
    restarted = vl.VoiceprintProjection(vl.VoiceprintLedger())
    restarted.refresh()
    assert restarted.template(SPEAKER, RAW).digest == view.template(SPEAKER, RAW).digest
    lines = book.path.read_text().splitlines()[:1]                  # replaced by a shorter file
    tmp = book.path.with_suffix(".new")
    tmp.write_text("\n".join(lines) + "\n")
    os.replace(tmp, book.path)
    view.refresh()
    # A shorter, perfectly chained file is what deleting the newest record
    # looks like. It used to be served (the ACE update silently undone); the
    # anchored head names record 2, so the ledger is TRUNCATED: nothing used,
    # nothing appended.
    from backend.voice_unlock import voiceprint_anchor as va

    assert view.template(SPEAKER, RAW) is None and view.broken_at == 1
    assert view.anchor_verdict.kind == va.TRUNCATED
    with pytest.raises(vl.LedgerIntegrityError, match="truncated"):
        vl.VoiceprintLedger().append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=owner_sample(43))


def test_concurrent_appends_keep_one_valid_chain(private_dir):
    import threading

    book = vl.VoiceprintLedger()
    enroll(book)
    errors = []

    def writer(i):
        try:
            vl.VoiceprintLedger().append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW,
                                         embedding=owner_sample(500 + i), stats={"score": 0.9})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    fresh = vl.VoiceprintLedger()
    assert fresh.broken_at() is None and len(fresh.records()) == 9
    assert fresh.channel(SPEAKER, RAW).updates_since_anchor == 8


def test_start_builds_and_follows(private_dir, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_PROJECTION_REFRESH_S", "0.01")
    book = vl.VoiceprintLedger()
    a = enroll(book)

    async def go():
        view = vl.VoiceprintProjection(book)
        await view.start()
        assert view.template(SPEAKER, RAW).seq == a.seq
        b = vl.VoiceprintLedger().rollback(SPEAKER, RAW, reason="r", by="cli")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if view.template(SPEAKER, RAW).seq == b.seq:
                break
        view.stop()
        return view.template(SPEAKER, RAW).seq == b.seq
    assert asyncio.run(go())


def test_every_other_source_is_refused_by_the_same_pipeline(learner):
    out = learner.ace.submit_sync(owner_sample(60), ace.Evidence(source="passive_sentry", speaker=SPEAKER,
                                                                 score=0.99))
    assert not out.accepted and "acting level" in out.reason
    ev = ace.Evidence(source="x", speaker=SPEAKER, channel=RAW, score=0.99, level="live_speaker",
                      outcome="pass", liveness="authentic", contaminated=None)
    out = learner.ace.submit_sync(owner_sample(61), ev)
    assert not out.accepted and "not measured" in out.reason
    assert learner.book.channel(SPEAKER, RAW).updates_since_anchor == 0


# ---------------------------------------------------------------- one preparation (item 4b)

def test_a_sample_is_prepared_as_the_print_it_would_update(learner, monkeypatch):
    from backend.voice_unlock import voice_preparation as vp
    L = learner
    utt, audio = L.sample(1)
    utt = dataclasses.replace(utt, voiced_spans=((0, 80),))
    seen = []

    def prepare(prep, wav, spans=None):
        seen.append((prep, wav, spans))
        return b"prepared:" + wav
    monkeypatch.setattr(vp, "of_template", lambda t: vp.VOICED_SPANS if t.seq == L.anchor.seq else None)
    monkeypatch.setattr(vp, "prepare", prepare)
    L.svc.embeddings[b"prepared:" + audio] = L.svc.embeddings.pop(audio)       # only the prepared clip embeds
    out = learn(L, utt, passed(audio))
    assert out.accepted, out.reason
    assert seen == [(vp.VOICED_SPANS, audio, ((0, 80),))]                      # its print's way, its own spans


@pytest.mark.parametrize("known", [False, True])
def test_a_sample_that_cannot_be_prepared_as_its_print_teaches_nothing(learner, monkeypatch, known):
    from backend.voice_unlock import voice_preparation as vp
    L = learner
    utt, audio = L.sample(1)
    monkeypatch.setattr(vp, "of_template", lambda t: vp.VOICED_SPANS if known else None)
    monkeypatch.setattr(vp, "prepare", lambda prep, wav, spans=None: None)
    out = learn(L, utt, passed(audio))
    assert not out.accepted
    assert out.reason == ("no voice to learn" if known else "not prepared as its print")
    assert L.book.channel(SPEAKER, RAW).active.seq == L.anchor.seq
