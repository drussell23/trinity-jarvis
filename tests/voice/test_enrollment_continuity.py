"""An operator enrollment that is not lost: each turn's verdict (accepted /
non-fatal / fault), the window that slides while the operator talks, the
accepted samples kept privately for the next run to carry on from, the
consistency check before the print is stored, the policy that bounds it all,
and the one measure line per turn.

Measured 2026-11-29: an AirPods enrollment lost 71% to a fixed three-minute
grant, and a second lost 59% to five "too short" turns in a row."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import stat

import numpy as np
import pytest

from backend.voice import voiceprint_enrollment as ve
from backend.voice_unlock import enroll_voiceprint as cli
from backend.voice_unlock import enrollment_staging as es
from backend.voice_unlock import raw_tap_enrollment as rte
from backend.voice_unlock import voiceprint_ledger as vl

from tests.voice.test_raw_tap_enrollment import (  # noqa: F401 -- the shared world
    OWNER, RAW, SPEAKER, offer, progress, vec, world)


def _session():
    return ve.get_enrollment_desk().active(RAW)


def _turn(world, seed, uid, **kw):
    utt = world.turn(seed, **kw)
    return asyncio.run(rte.get_raw_tap_enrollment().handle_turn(
        utt, "hello there jarvis", device="MacBook Pro Microphone", utterance_id=uid))


def _stage_files(world):
    d = world.dir / es.DIR_NAME
    return sorted(d.glob("*.json")) if d.exists() else []


def _end_session(nonce):
    """The grant gone (the command stopped, or its window closed): the next
    turn ends the session without a print."""
    rte.revoke_grant(nonce)


# ---------------------------------------------------------------- verdicts

def test_a_turn_with_too_little_speech_never_stops_the_session_and_loses_nothing(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MAX_REFUSALS", "2")
    g = rte.issue_grant(channel=RAW)
    assert _turn(world, 1, "a")
    before = _session().progress
    for i in range(6):                                            # three times the fault limit
        assert _turn(world, 10 + i, f"s{i}", seconds=0.3)
    s = _session()
    assert s is not None and s.progress == before and len(s.samples) == 1 and s.refusals_in_row == 0
    recs = [r for r in progress(g.nonce) if r["event"] == "sample"]
    assert [r["verdict"] for r in recs] == ["accepted"] + ["non_fatal"] * 6
    assert {r["code"] for r in recs[1:]} == {"too_little_speech"}
    assert all(r["event"] != "stopped" for r in progress(g.nonce))


def test_my_own_voice_in_a_turn_is_non_fatal(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MAX_REFUSALS", "1")
    g = rte.issue_grant(channel=RAW)
    assert _turn(world, 1, "a")
    assert _turn(world, 2, "b", contaminated=True)
    last = progress(g.nonce)[-1]
    assert (last["event"], last["verdict"], last["code"]) == ("sample", "non_fatal", "own_voice")
    assert _session() is not None


def test_faults_in_a_row_stop_it_and_non_fatal_turns_neither_add_nor_reset(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MAX_REFUSALS", "3")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "6")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "60")
    g = rte.issue_grant(channel=RAW)
    for i, seed in enumerate((1, 6, 7)):                          # a reference of three
        assert _turn(world, seed, f"r{i}")
    other = vec(999)
    _turn(world, 2, "b", emb=other)                               # fault 1
    _turn(world, 3, "c", emb=other)                               # fault 2
    _turn(world, 4, "d", seconds=0.3)                             # non-fatal: the run stands at 2
    assert _session().refusals_in_row == 2
    _turn(world, 5, "e", emb=other)                               # fault 3: stopped
    last = progress(g.nonce)[-1]
    assert (last["event"], last["verdict"], last["code"]) == ("stopped", "fault", "inconsistent_voice")
    assert "carries on from" in last["text"]                      # and what it had is kept
    assert _stage_files(world)


def test_an_accepted_turn_resets_the_run_of_faults(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MAX_REFUSALS", "2")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "8")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "60")
    rte.issue_grant(channel=RAW)
    for i, seed in enumerate((1, 6, 7)):
        assert _turn(world, seed, f"r{i}")
    _turn(world, 2, "b", emb=vec(999))
    assert _session().refusals_in_row == 1
    assert _turn(world, 3, "c")
    assert _session().refusals_in_row == 0
    _turn(world, 4, "d", emb=vec(998))
    assert _session() is not None                                 # one fault since the last accepted


@pytest.mark.parametrize("make, kind, code", [
    (lambda w: None, ve.FAULT, "no_audio"),
    (lambda w: b"not a wav", ve.FAULT, "undecodable"),
])
def test_each_refusal_has_its_class_and_code(world, make, kind, code):
    async def convert(audio):
        return b"" if audio == b"not a wav" else (b"\x00\x00" * 100)
    if code == "undecodable":
        world.svc._convert_audio_for_verification = convert
    rte.issue_grant(channel=RAW)
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin_authorized(RAW, grant="g" * 32, channel=RAW, provenance={}))
    reply = asyncio.run(desk.offer(RAW, make(world), "hello"))
    assert (reply.verdict, reply.code) == (kind, code)


def test_no_voice_model_is_a_fault(world, monkeypatch):
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin_authorized(RAW, grant="g" * 32, channel=RAW, provenance={}))
    session, w = _session(), world.turn(1).audio

    async def no_svc():
        return None
    monkeypatch.setattr(ve, "_verification_service", no_svc)
    r = asyncio.run(desk._judge(session, w, "x"))[1]
    assert (r.kind, r.code) == (ve.FAULT, "model_unavailable")


def test_unreadable_and_no_voice_once_prepared(world, monkeypatch):
    from backend.voice_unlock import voice_preparation as vp
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin_authorized(RAW, grant="g" * 32, channel=RAW, provenance={}))
    session = _session()
    w = world.turn(2).audio
    with monkeypatch.context() as m:               # only this patch is undone, not the world's
        m.setattr(vp, "prepare", lambda prep, wav, spans=None: None)
        r = asyncio.run(desk._judge(session, w, "x"))[1]
    assert (r.kind, r.code) == (ve.NON_FATAL, "no_voice_prepared")

    async def nothing(pcm):
        return None
    world.svc._extract_speaker_embedding = nothing
    r = asyncio.run(desk._judge(session, world.turn(3).audio, "x"))[1]
    assert (r.kind, r.code) == (ve.FAULT, "unreadable")


def test_a_noisy_turn_is_a_fault(world, monkeypatch):
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin_authorized(RAW, grant="g" * 32, channel=RAW, provenance={}))
    m = ve.AudioQualityMetrics(snr_db=2.0, clipping_ratio=0, background_noise_level=0, rms_level=0,
                               vad_ratio=0.5, peak_amplitude=0, dynamic_range_db=0, silence_ratio=0,
                               is_acceptable=False, quality_score=0.1, feedback=["Low SNR (2.0 dB)"])

    async def analyze(samples, verbose=False):
        return m
    monkeypatch.setattr(desk._quality, "analyze_quality", analyze)
    r = asyncio.run(desk._judge(_session(), world.turn(4).audio, "x"))[1]
    assert (r.kind, r.code) == (ve.FAULT, "quality") and "Low SNR" in r.text


# ---------------------------------------------------------------- the window slides

def test_the_command_renews_its_grant_on_every_turn_and_closes_after_silence(world, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_IDLE_S", "15")
    clock = {"t": 0.0, "polls": 0}
    real = rte.time.time
    monkeypatch.setattr(rte.time, "time", lambda: real() + clock["t"])
    expiries = []

    def poll(_s):
        clock["polls"] += 1
        clock["t"] += 10                                          # 10 s between polls, window 15 s
        g, _ = rte.read_grant()
        if clock["polls"] <= 5 and g is not None:                 # a turn heard on each of five polls...
            expiries.append(g.expires_at)
            rte.append_progress(g.nonce, "sample", "Got it.", progress=0.1)
    monkeypatch.setattr(cli.time, "sleep", poll)
    assert cli.main(["enroll"]) == 3                              # ...then silence closes it
    assert clock["t"] >= 50                                       # it outlived 15 s by far
    assert expiries == sorted(expiries) and expiries[-1] > expiries[0]
    out = capsys.readouterr().out
    assert "carries on" in out and not rte.grant_path().exists()


def test_a_grant_withdrawn_under_the_command_ends_it(world, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)

    def poll(_s):
        g, _ = rte.read_grant()
        rte.append_progress(g.nonce, "sample", "Got it.", progress=0.1)
        rte.revoke_grant(g.nonce)
    monkeypatch.setattr(cli.time, "sleep", poll)
    assert cli.main(["enroll"]) == 1
    assert "withdrawn" in capsys.readouterr().out


def test_the_session_itself_slides_on_every_turn(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_IDLE_S", "15")
    rte.issue_grant(channel=RAW, ttl_s=3600)
    clock = {"t": 1000.0}
    monkeypatch.setattr(ve.time, "monotonic", lambda: clock["t"])
    assert _turn(world, 1, "a")
    for i in range(5):
        clock["t"] += 10
        assert _turn(world, 10 + i, f"s{i}", seconds=0.3)        # even a non-fatal turn is activity
    assert _session() is not None
    clock["t"] += 16
    assert _session() is None


# ---------------------------------------------------------------- kept, and carried on from

def test_accepted_samples_are_kept_privately_without_audio(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "4")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "30")
    rte.issue_grant(channel=RAW)
    assert _turn(world, 1, "a") and _turn(world, 2, "b")
    [f] = _stage_files(world)
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600 and stat.S_IMODE(os.stat(f.parent).st_mode) == 0o700
    raw = json.loads(f.read_text())
    assert raw["schema"] == es.SCHEMA and len(raw["samples"]) == 2
    assert set(raw["samples"][0]) == {"embedding", "quality", "voiced_s", "transcript", "utterance_id"}
    assert SPEAKER not in f.name and RAW not in f.name
    assert not list(f.parent.glob(".*.tmp"))                       # written whole, then renamed


def test_the_next_run_carries_on_and_the_print_holds_both_runs(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "3")
    g1 = rte.issue_grant(channel=RAW)
    assert _turn(world, 1, "a") and _turn(world, 2, "b")
    _end_session(g1.nonce)
    assert _turn(world, 3, "c") is False                          # the grant is gone: a command again
    assert _session() is None and _stage_files(world)

    g2 = rte.issue_grant(channel=RAW)
    assert _turn(world, 4, "d")                                   # carries on: 2 kept + this one
    begin = progress(g2.nonce)[0]
    assert begin["event"] == "begin" and "Carrying on from" in begin["text"] and begin["progress"] > 0
    assert progress(g2.nonce)[-1]["event"] == "enrolled"
    st = vl.get_voiceprint_ledger().channel(SPEAKER, RAW)
    assert st.anchor.stats["samples"] == 3
    # Only the turn heard in this run has audio to keep; the kept ones carried none.
    assert len(world.db.samples) == 1
    assert _stage_files(world) == []                              # stored: the stage is gone


def test_fresh_starts_over(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "4")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "30")
    g1 = rte.issue_grant(channel=RAW)
    assert _turn(world, 1, "a") and _turn(world, 2, "b")
    _end_session(g1.nonce)
    _turn(world, 3, "c")
    rte.issue_grant(channel=RAW, labels={rte.LABEL_FRESH: "1"})
    assert _turn(world, 4, "d")
    assert [s.utterance_id for s in _session().samples] == ["d"]


def test_the_command_asks_for_a_fresh_grant(world, monkeypatch):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    seen = []

    def poll(_s):
        g, _ = rte.read_grant()
        seen.append(dict(g.labels))
        rte.append_progress(g.nonce, "enrolled", "done", progress=1.0)
    monkeypatch.setattr(cli.time, "sleep", poll)
    assert cli.main(["enroll", "--fresh"]) == 0 and seen == [{"fresh": "1"}]
    seen.clear()
    assert cli.main(["enroll"]) == 0 and seen == [{}]


def _seed_stage(world, **over):
    """An earlier run's stage, as the desk would name it."""
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin_authorized(RAW, grant="g" * 32, channel=RAW, provenance=over.pop("prov", {})))
    s = _session()
    desk.cancel(RAW)
    st = es.Stage(key=s.stage_key, speaker=s.speaker, channel=s.channel,
                  preparation=str(s.provenance["preprocessing"]["hash"]), model=dict(s.model),
                  samples=[es.StagedSample(embedding=[float(x) for x in vec(7, OWNER)], quality=0.8,
                                           voiced_s=1.5, utterance_id="old")])
    for k, v in over.items():
        setattr(st, k, v)
    assert es.save(st)
    return st


def _begin():
    desk = ve.get_enrollment_desk()
    return asyncio.run(desk.begin_authorized(RAW, grant="h" * 32, channel=RAW, provenance={}))


def test_a_stage_is_carried_on_from_only_while_fresh(world, monkeypatch):
    st = _seed_stage(world)
    assert "Carrying on" in _begin().text
    ve.get_enrollment_desk().cancel(RAW)
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_STAGING_TTL_S", "60")
    raw = json.loads(es.stage_path(st.key).read_text())
    raw["updated_at"] -= 61
    es.stage_path(st.key).write_text(json.dumps(raw))
    os.chmod(es.stage_path(st.key), 0o600)
    assert "Carrying on" not in _begin().text and not es.stage_path(st.key).exists()


def test_a_stage_made_by_another_speaker_model_is_never_mixed_in(world, monkeypatch):
    st = _seed_stage(world, model={"model_source": "an-older-ecapa"})
    assert "Carrying on" not in _begin().text
    assert _session().samples == [] and not es.stage_path(st.key).exists()


@pytest.mark.parametrize("damage", [
    lambda r: r["samples"][0].__setitem__("embedding", r["samples"][0]["embedding"][:5]) or
    r["samples"].append(dict(r["samples"][0], embedding=[1.0] * 192)),
    lambda r: r["samples"][0].__setitem__("embedding", [float("nan")] * 192),
    lambda r: r["samples"][0].__setitem__("voiced_s", -1.0),
    lambda r: r["samples"][0].__setitem__("embedding", []),
    lambda r: r.__setitem__("schema", "enrollment_staging.0"),
    lambda r: r.__setitem__("channel", "another-mic"),
    lambda r: r.pop("updated_at"),
])
def test_a_malformed_or_foreign_stage_is_discarded(world, damage):
    st = _seed_stage(world)
    raw = json.loads(es.stage_path(st.key).read_text())
    damage(raw)
    es.stage_path(st.key).write_text(json.dumps(raw))
    os.chmod(es.stage_path(st.key), 0o600)
    assert "Carrying on" not in _begin().text and _session().samples == []
    assert not es.stage_path(st.key).exists()


def test_a_stage_others_can_read_is_not_trusted_and_left_alone(world):
    st = _seed_stage(world)
    os.chmod(es.stage_path(st.key), 0o644)
    assert "Carrying on" not in _begin().text
    assert es.stage_path(st.key).exists()
    os.chmod(es.stage_path(st.key), 0o600)
    os.chmod(es.staging_dir(), 0o755)
    ve.get_enrollment_desk().cancel(RAW)
    assert "Carrying on" not in _begin().text
    os.chmod(es.staging_dir(), 0o700)


def test_another_microphone_has_its_own_stage(world):
    st = _seed_stage(world)
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin_authorized(RAW, grant="h" * 32, channel="jarvis-audiod@bluetooth:x", provenance={}))
    assert _session().samples == [] and es.stage_path(st.key).exists()


def test_a_failed_write_leaves_the_last_stage_whole(world, monkeypatch):
    st = _seed_stage(world)
    before = es.stage_path(st.key).read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(es.os, "replace", boom)
    st.samples.append(st.samples[0])
    assert es.save(st) is False
    assert es.stage_path(st.key).read_bytes() == before
    assert not list(es.staging_dir().glob(".*.tmp"))              # its temporary file is removed


def test_a_voiceprint_that_could_not_be_stored_keeps_its_stage(world):
    world.dir.mkdir(mode=0o700, exist_ok=True)
    (world.dir / vl.LEDGER_NAME).write_text('{"schema": "tampered"}\n')
    g = rte.issue_grant(channel=RAW)
    for i in range(3):
        _turn(world, 50 + i, f"t{i}")
    last = progress(g.nonce)[-1]
    assert last["event"] == "stopped" and last["code"] == "not_stored" and "carries on" in last["text"]
    assert _stage_files(world)


def test_the_voice_asked_enrollment_keeps_no_stage(world):
    import types

    async def approve(audio, *, sample=""):
        return types.SimpleNamespace(approves=True, spoken_reason="")
    world.ident.identify = approve
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin("browser-page"))
    assert desk.active("browser-page").stage_key == ""
    asyncio.run(desk.offer("browser-page", world.turn(1, client="browser-page").audio, "hello"))
    assert _stage_files(world) == []


def test_stage_keys_name_the_print_not_its_words():
    a = es.stage_key(SPEAKER, RAW, "h1")
    assert a == es.stage_key(SPEAKER, RAW, "h1") and len(a) == 24
    assert len({a, es.stage_key("someone", RAW, "h1"), es.stage_key(SPEAKER, "mic2", "h1"),
                es.stage_key(SPEAKER, RAW, "h2")}) == 4


# ---------------------------------------------------------------- checked before it is stored

class S:
    def __init__(self, e):
        self.embedding = e


def _cluster(n, seed=0, spread=0.15):
    return [S(vec(seed + i, OWNER, spread)) for i in range(n)]


def test_closely_agreeing_samples_are_all_kept():
    kept, dropped = ve.consistent_samples(_cluster(6, spread=0.02), 3.0, 0.15)
    assert len(kept) == 6 and dropped == []


def test_a_sample_unlike_the_rest_is_left_out_and_one_better_than_them_never():
    good = _cluster(6, spread=0.4)
    stray = S(vec(77, OWNER, spread=2.5))
    kept, dropped = ve.consistent_samples(good + [stray], 3.0, 0.15)
    assert [d[0] for d in dropped] == [stray] and len(kept) == 6
    assert dropped[0][1] < dropped[0][2]
    tight = S(OWNER.copy())                                       # the best match of all
    kept, dropped = ve.consistent_samples(good + [tight], 3.0, 0.15)
    assert tight in kept and dropped == []


def test_the_gap_and_the_sigma_both_have_to_be_crossed():
    good = _cluster(6, spread=0.4)
    stray = S(vec(77, OWNER, spread=2.5))
    assert ve.consistent_samples(good + [stray], 3.0, 0.99)[1] == []       # a gap no sample reaches
    assert ve.consistent_samples(good + [stray], 1000.0, 0.15)[1] == []    # a spread no sample reaches


def test_fewer_than_three_samples_or_no_spread_are_never_judged():
    assert ve.consistent_samples(_cluster(2), 3.0, 0.0)[1] == []
    same = [S(OWNER.copy()) for _ in range(4)]
    assert ve.consistent_samples(same, 3.0, 0.0)[1] == []


def test_a_stray_left_out_at_the_end_asks_for_a_little_more(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "6")
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "4")
    g = rte.issue_grant(channel=RAW)
    embs = [vec(200 + i, OWNER, 0.4) for i in range(5)]
    stray = vec(77, OWNER, spread=2.5)
    order = [embs[0], stray, *embs[1:]]
    assert ve._cosine(stray, embs[0]) >= ve.consistency_floor()   # it passes the per-sample check
    for i, e in enumerate(order):
        assert _turn(world, 300 + i, f"u{i}", emb=e)
    s = _session()
    assert s is not None and len(s.samples) == 5                   # built without it: not enough yet
    assert "left it out" in progress(g.nonce)[-1]["text"]
    assert _turn(world, 400, "more", emb=vec(260, OWNER, 0.4))
    assert progress(g.nonce)[-1]["event"] == "enrolled"
    assert vl.get_voiceprint_ledger().channel(SPEAKER, RAW).anchor.stats["samples"] == 6


# ---------------------------------------------------------------- the policy

def test_the_bounds_come_from_the_policy_and_the_environment_overrides(monkeypatch):
    from backend.core import policy_file
    for e in ("JARVIS_VOICE_ENROLL_IDLE_S", "JARVIS_VOICE_ENROLL_MAX_REFUSALS",
              "JARVIS_VOICE_ENROLL_STAGING_TTL_S", "JARVIS_VOICE_ENROLL_OUTLIER_SIGMA",
              "JARVIS_VOICE_ENROLL_OUTLIER_MIN_GAP"):
        monkeypatch.delenv(e, raising=False)
    declared = {"sliding_idle_s": 240, "max_faults_in_row": 7, "staging_ttl_s": 900,
                "outlier_consistency_sigma": 2.5, "outlier_min_gap": 0.2}
    monkeypatch.setattr(policy_file, "section", lambda name: declared if name == "voice_enrollment" else {})
    assert (ve.idle_seconds(), ve.max_refusals(), ve.staging_ttl_s(), ve.outlier_sigma(),
            ve.outlier_min_gap()) == (240.0, 7, 900.0, 2.5, 0.2)
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_IDLE_S", "60")
    assert ve.idle_seconds() == 60.0
    declared.update(sliding_idle_s=1, max_faults_in_row=True, staging_ttl_s="soon")
    monkeypatch.delenv("JARVIS_VOICE_ENROLL_IDLE_S")
    assert ve.idle_seconds() == 15.0                              # clamped
    assert ve.max_refusals() == 5 and ve.staging_ttl_s() == 3600.0  # not numbers: the defaults

    def broken(name):
        raise RuntimeError("unreadable")
    monkeypatch.setattr(policy_file, "section", broken)
    assert ve.idle_seconds() == 180.0


def test_the_shipped_policy_declares_the_section():
    import yaml
    from pathlib import Path
    doc = yaml.safe_load((Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/"
                          "brain_selection_policy.yaml").read_text())
    sec = doc["voice_enrollment"]
    assert set(sec) == {"sliding_idle_s", "max_faults_in_row", "staging_ttl_s",
                        "outlier_consistency_sigma", "outlier_min_gap", "consistency_reference_min"}


# ---------------------------------------------------------------- one measure line per turn

def test_each_turn_logs_what_the_capture_and_the_analyser_each_heard(world, caplog):
    import dataclasses
    caplog.set_level(logging.INFO, logger="backend.voice.voiceprint_enrollment")
    rte.issue_grant(channel=RAW)
    from backend.voice_unlock import voice_preparation as vp
    from tests.voice.test_raw_tap_enrollment import pcm_of
    spans = ((0, 16000), (20000, 36000))
    utt = dataclasses.replace(world.turn(1), voiced_spans=spans)
    world.svc.table[pcm_of(vp.prepare(vp.current(), utt.audio, spans))] = vec(101, OWNER)
    assert asyncio.run(rte.get_raw_tap_enrollment().handle_turn(utt, "hi", utterance_id="abcdef123"))
    line = next(r.getMessage() for r in caplog.records if "] turn " in r.getMessage())
    assert "turn abcdef12:" in line and "window 2.50 s" in line and "capture voiced 2.00 s" in line
    assert "kept 2.50 s" in line and "-> accepted" in line
    caplog.clear()
    assert _turn(world, 2, "short", seconds=0.3)
    line = next(r.getMessage() for r in caplog.records if "] turn " in r.getMessage())
    assert "capture voiced - s" in line and "-> non_fatal:too_little_speech" in line
    assert "hello" not in line                                    # numbers, never the words


def test_the_measure_line_never_fails_a_turn(world, monkeypatch):
    monkeypatch.setattr(ve, "_wav_seconds", lambda a: (_ for _ in ()).throw(RuntimeError("x")))
    rte.issue_grant(channel=RAW)
    assert _turn(world, 1, "a")
    assert len(_session().samples) == 1


# ---------------------------------------------------------------- the gaps the mutants found

def test_a_voice_that_is_not_the_owners_is_a_fault_on_the_voice_asked_path(world, monkeypatch):
    """Replacing the stored print by voice needs the first sample to verify
    as it; a voice that does not is a fault, and enough of them stop it."""
    import types
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_MAX_REFUSALS", "2")

    async def reject(audio, *, sample=""):
        return types.SimpleNamespace(approves=False, spoken_reason="")
    world.ident.identify = reject
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin("browser-page"))
    r1 = asyncio.run(desk.offer("browser-page", world.turn(1, client="browser-page").audio, "hello"))
    assert (r1.verdict, r1.code, r1.done) == (ve.FAULT, "not_the_owner", False)
    r2 = asyncio.run(desk.offer("browser-page", world.turn(2, client="browser-page").audio, "hello"))
    assert r2.done and not r2.enrolled and desk.active("browser-page") is None


def test_fresh_discards_the_old_stage_even_if_nothing_new_is_heard(world):
    st = _seed_stage(world)
    desk = ve.get_enrollment_desk()
    asyncio.run(desk.begin_authorized(RAW, grant="h" * 32, channel=RAW, provenance={}, fresh=True))
    desk.cancel(RAW)                                              # ended before any sample
    assert not es.stage_path(st.key).exists()
    assert "Carrying on" not in _begin().text


def test_a_sample_far_better_than_the_rest_is_never_left_out():
    loose = [S(vec(500 + i, OWNER, 1.2)) for i in range(7)]
    best = S(OWNER.copy())
    kept, dropped = ve.consistent_samples(loose + [best], 3.0, 0.0)
    stack = np.stack([s.embedding for s in loose + [best]]).astype(np.float64)
    total = stack.sum(axis=0)
    scores = [ve._cosine(stack[i], (total - stack[i]) / 7) for i in range(8)]
    med = float(np.median(scores))
    mad = float(np.median(np.abs(np.array(scores) - med))) * 1.4826
    assert scores[-1] - med > 3.0 * mad                           # as far above as a stray is below
    assert best in kept and best not in [d[0] for d in dropped]


def test_the_score_judged_is_the_similarity_to_the_others_alone():
    good = _cluster(6, spread=0.4)
    stray = S(vec(77, OWNER, spread=2.5))
    samples = good + [stray]
    [(who, score, _thr)] = ve.consistent_samples(samples, 3.0, 0.15)[1]
    others = np.mean([s.embedding for s in good], axis=0)
    assert who is stray and score == pytest.approx(ve._cosine(stray.embedding, others), abs=1e-6)
