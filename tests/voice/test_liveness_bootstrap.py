"""The learning bootstrap: synthetic replays of the owner's own live captures
(``replay_synthesis``), a liveness model fitted to them that ACE alone may
consult, and the measure-set choice that keeps a model off one device's EQ.

No microphone, no audio kept: clips are simulated (``tests/voice/pad_sim.py``)."""
from __future__ import annotations

import asyncio
import json
import types
from functools import lru_cache

import numpy as np
import pytest

from backend.core import command_identity as ci
from backend.core import voice_gate as vg
from backend.hud import voice_identity as vi
from backend.voice_unlock import adaptive_enrollment as ace
from backend.voice_unlock import liveness_evaluator as le
from backend.voice_unlock import pad_features as pf
from backend.voice_unlock import replay_synthesis as rs
from tests.voice import pad_sim as ps

TARGETS = ps.TARGETS
KEY = le.model_key("mic", "raw_tap")


# ------------------------------------------------------------- the synthesis

def test_a_synthetic_replay_is_the_live_clip_played_back_through_a_profile():
    x = ps.clip(True, 1, 28.0)
    live = pf.measure(x, ps.RATE, basis="raw_tap")
    out = rs.replays_of(x, ps.RATE)
    assert [p.name for p, _ in out] == [p["name"] for p in rs.DEFAULT_PROFILES]
    for prof, y in out:
        assert y.dtype == np.float32 and y.size == x.size and np.all(np.isfinite(y))
        assert float(np.max(np.abs(y))) < 1.0                       # never clipped by the synthesis
        m = pf.measure(y, ps.RATE, basis="raw_tap")
        # the second room: the cepstral peak degrades
        assert m["cpp_mean_db"] < live["cpp_mean_db"]
        # the recording's own noise is played back too, under the room's: never cleaner than the live clip
        assert m["snr_db"] <= live["snr_db"] + 1.0
    call = dict(out)[next(p for p, _ in out if p.name == "phone-call")]
    spec = np.abs(np.fft.rfft(call)) ** 2
    f = np.fft.rfftfreq(call.size, 1 / ps.RATE)
    assert spec[f > 4000].sum() < 0.01 * spec.sum()                 # narrowband: nothing above 8 kHz / 2


def test_the_synthesis_is_deterministic_per_clip():
    x = ps.clip(True, 2, 25.0)
    a = rs.replays_of(x, ps.RATE)
    b = rs.replays_of(x, ps.RATE)
    assert all(np.array_equal(ya, yb) for (_, ya), (_, yb) in zip(a, b))
    y = ps.clip(True, 3, 25.0)
    assert not np.array_equal(rs.replays_of(y, ps.RATE)[0][1][: x.size], a[0][1][: y.size])


def test_the_profiles_are_a_declared_prior_that_can_be_replaced(monkeypatch):
    monkeypatch.setenv("JARVIS_PAD_SYNTHETIC_PROFILES", json.dumps(
        [{"name": "tv", "band_hz": [80, 8000], "codec": "mulaw", "rt60_s": [0.4, 0.8]}]))
    assert [p.name for p in rs.profiles()] == ["tv"]
    for bad in ("not json", "[]", json.dumps([{"name": "x", "band_hz": [500, 100], "codec": "none",
                                                "rt60_s": [0.2, 0.3]}]),
                json.dumps([{"name": "x", "band_hz": [100, 500], "codec": "mp3", "rt60_s": [0.2, 0.3]}])):
        monkeypatch.setenv("JARVIS_PAD_SYNTHETIC_PROFILES", bad)
        assert [p.name for p in rs.profiles()] == [p["name"] for p in rs.DEFAULT_PROFILES]


# ------------------------------------------------------------- the bootstrap model

@lru_cache(maxsize=None)
def _bootstrap_rows():
    rng = np.random.default_rng(11)
    out = []
    for i in range(10):
        x = ps.clip(True, 40 + i, float(rng.uniform(20, 34)))
        f = pf.measure(x, ps.RATE, basis="raw_tap")
        out.append({"kind": "genuine_live", "origin": "live", "device_key": "mic", "device": "mic",
                    "snr_db": f["snr_db"], "features": f})
        for prof, y in rs.replays_of(x, ps.RATE):
            g = pf.measure(y, ps.RATE, basis="raw_tap")
            out.append({"kind": "replay", "origin": "synthetic", "device_key": "mic", "device": "mic",
                        "snr_db": g["snr_db"], "features": g, "source": f"synthetic:{prof.name}"})
    return tuple(out)


@pytest.fixture(scope="module")
def record():
    rows = [dict(r) for r in _bootstrap_rows()]
    sets = [ps.EvidenceSet(rows)]
    return le.report(le.evaluate(sets, TARGETS), TARGETS,
                     bootstrap=le.evaluate(sets, TARGETS, replay_origins=("synthetic",)))


def test_synthetic_replays_build_only_the_bootstrap(record):
    phys = record["models"][KEY]
    assert not phys["derivable"] and phys["replay"] == 0          # synthetic rows are not physical evidence
    boot = record["bootstrap"]["models"][KEY]
    assert boot["derivable"] and boot["replay"] == 10 * len(rs.DEFAULT_PROFILES)
    assert all(s.startswith("synthetic:") for s in boot["sources"])
    assert "learning only" in record["bootstrap"]["scope"] or "ACE" in record["bootstrap"]["scope"]


def test_a_command_is_never_judged_with_the_bootstrap(record):
    lo, hi = record["bootstrap"]["models"][KEY]["discriminant"]["snr_range_db"]
    judged = []
    for seed in range(60, 66):
        m = pf.measure(ps.clip(True, seed, (lo + hi) / 2), ps.RATE, basis="raw_tap")
        v, why, d = le.judge(record, device_key="mic", measures=m, level="act")
        assert v == le.UNCONFIRMED and d["basis"] == le.BASIS_PHYSICAL
        lv, _, ld = le.judge(record, device_key="mic", measures=m, level="act", purpose=le.FOR_LEARNING)
        assert ld["basis"] == le.BASIS_BOOTSTRAP
        judged.append(lv)
    assert set(judged) & {le.LIVE, le.NOT_LIVE}                     # the bootstrap does answer for learning


def test_the_bootstrap_rejects_physical_replays_it_never_saw(record):
    lo, hi = record["bootstrap"]["models"][KEY]["discriminant"]["snr_range_db"]
    for src in ("phone", "tablet"):
        for seed in range(70, 73):
            m = pf.measure(ps.clip(False, seed, (lo + hi) / 2, src), ps.RATE, basis="raw_tap")
            assert le.judge(record, device_key="mic", measures=m, level="act",
                            purpose=le.FOR_LEARNING)[0] != le.LIVE


def test_a_physical_model_takes_over_from_the_bootstrap_for_learning(record):
    phys = le.report(le.evaluate([ps.EvidenceSet(ps.rows(sources=("phone",)))], TARGETS), TARGETS)
    merged = {**record, "models": phys["models"]}
    lo, hi = phys["models"][KEY]["discriminant"]["snr_range_db"]
    m = pf.measure(ps.clip(True, 80, (lo + hi) / 2), ps.RATE, basis="raw_tap")
    assert le.judge(merged, device_key="mic", measures=m, level="act",
                    purpose=le.FOR_LEARNING)[2]["basis"] == le.BASIS_PHYSICAL


# ------------------------------------------------------------- measures: replay, not one device

def test_one_replay_source_reads_only_the_universal_artifacts():
    rep = le.report(le.evaluate([ps.EvidenceSet(ps.rows(sources=("phone",)))], TARGETS), TARGETS)
    m = rep["models"][KEY]
    assert m["measure_set"] == "universal"
    assert set(m["discriminant"]["features"]) <= set(pf.MEASURE_SETS["universal"])
    assert "one replay source" in m["selection"]["why"]


def test_with_several_sources_the_hold_out_picks_the_measure_set(record):
    boot = record["bootstrap"]["models"][KEY]
    cands = boot["selection"]["candidates"]
    assert set(cands) == set(pf.MEASURE_SETS) and boot["measure_set"] in cands
    best = boot["measure_set"]
    key = lambda c: (np.inf if c["breaches"] is None else c["breaches"],  # noqa: E731
                     np.inf if c["frr"] is None else c["frr"])
    assert all(key(cands[best]) <= key(c) for c in cands.values())
    assert boot["source_holdout"]["checked"]


def test_the_universal_set_holds_no_band_or_spectral_shape():
    assert not set(pf.MEASURE_SETS["universal"]) & {"band_low_hz", "band_high_hz", "centroid_hz", "spread_hz",
                                                     "slope_db_per_octave"}
    assert set(pf.MEASURE_SETS["universal"]) <= set(pf.CHANNEL_MEASURES)
    assert pf.MEASURE_SETS["channel"] == pf.CHANNEL_MEASURES


# ------------------------------------------------------------- ACE and the gate

def _decision(*, liveness, learning="", score=0.97, verdict="verified", pass_at=0.85,
              outcome=vg.OUTCOME_REFUSE, level=vg.Assurance.LIVE_SPEAKER):
    ident = vi.Identification(verdict=verdict, confidence=score, speaker="speaker_primary")
    return vg.GateDecision(level, outcome, "t", verdict=verdict, confidence=score, pass_at=pass_at,
                           liveness=liveness, learning_liveness=learning, sample="s1", identification=ident)


@pytest.mark.parametrize("kw, passes", [
    (dict(liveness="unavailable", learning="authentic"), True),
    (dict(liveness="spoofed", learning="authentic"), False),           # "not live" is never overruled
    (dict(liveness="unavailable", learning=""), False),
    (dict(liveness="unavailable", learning="spoofed"), False),
    (dict(liveness="unavailable", learning="authentic", score=0.80), False),   # under the acting mark
    (dict(liveness="unavailable", learning="authentic", verdict="rejected"), False),
    (dict(liveness="unavailable", learning="authentic", level=vg.Assurance.SPEAKER), False),
])
def test_ace_learns_on_the_bootstrap_only_with_identity_through_the_acting_mark(kw, passes, tmp_path, monkeypatch):
    from backend.voice_unlock import voiceprint_ledger as vl

    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path))
    vl.reset_voiceprint_ledger()
    a = ace.AdaptiveEnrollment(ledger=vl.VoiceprintLedger(), identity=types.SimpleNamespace())
    utt = ci.Utterance(client="raw", audio=b"x" * 10, spoken=True, contamination=0.0, contamination_cutoff=0.1)
    ev = ace.evidence_of(utt, _decision(**kw))
    out = a._screen(ev)
    refused_for_liveness = isinstance(out, ace.Outcome) and ("liveness" in out.reason or "acting" in out.reason)
    assert refused_for_liveness is (not passes), getattr(out, "reason", out)
    if passes:      # past every evidence guard: refused only for the channel having no anchor here
        assert isinstance(out, ace.Outcome) and not out.accepted


def test_the_gate_asks_the_bootstrap_in_the_background_and_hands_only_authentic(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "observe")
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.85")
    monkeypatch.setenv("VBI_BORDERLINE_THRESHOLD", "0.75")
    monkeypatch.setenv("VBI_REJECTION_THRESHOLD", "0.60")
    seen = []
    monkeypatch.setattr(ace, "get_adaptive_enrollment",
                        lambda: types.SimpleNamespace(consider=lambda u, d: seen.append(d)))

    class Voice:
        def __init__(self, learning):
            self.learning = learning

        def enrolled_speaker(self):
            return "speaker_primary"

        async def identify(self, audio, *, sample=""):
            return vi.Identification(verdict="verified", confidence=0.97, speaker="speaker_primary")

        async def liveness(self, audio, *, speaker, confidence):
            return "unavailable", "no liveness model yet"

        async def learning_liveness(self, audio, *, speaker):
            return self.learning, "bootstrap"

    for learning, taught in (("authentic", True), ("spoofed", False), ("unavailable", False)):
        seen.clear()
        utt = ci.Utterance(client="raw", audio=b"RIFF" + b"\x02" * 400, spoken=True)

        async def go():
            d = await vg.VoiceGate(Voice(learning)).admit(vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"),
                                                         utterance=utt)
            for _ in range(20):
                await asyncio.sleep(0.01)
            return d
        d = asyncio.run(go())
        assert d.outcome == vg.OUTCOME_REFUSE and d.liveness == "unavailable"     # the command's answer stands
        assert bool(seen) is taught
        if taught:
            assert seen[0].learning_liveness == "authentic" and seen[0].outcome == vg.OUTCOME_REFUSE


def test_whether_the_print_can_learn_is_said_when_it_changes_not_at_every_command(monkeypatch, caplog):
    """2026-11-15: ACE learned nothing in two boots, and the only sign was a
    per-command INFO line. The state is said once per change -- and per
    microphone -- in the log and the terminal's narrative, naming what would
    let it learn."""
    import logging

    from backend.core import console_view as cv

    monkeypatch.setattr(vg, "_LEARNING_SAID", {})
    why = "no liveness evidence through this microphone (raw_tap): capture ... (python -m x adversarial capture)"
    with caplog.at_level(logging.DEBUG):
        for verdict in ("unavailable", "unavailable", "unavailable", "authentic", "authentic", "unavailable"):
            vg.say_learning_state("speaker_primary", "jarvis-audiod", "mic-1", verdict, why)
        vg.say_learning_state("speaker_primary", "jarvis-audiod", "mic-2", "unavailable", why)   # a new microphone
    said = [r.getMessage() for r in caplog.records
            if r.name == cv.NARRATIVE_LOGGER and getattr(r, "console_tone", "") == "note"]
    assert len(said) == 4                                     # waiting, on, waiting again, waiting on the new mic
    assert said[0].startswith("voice learning is waiting through jarvis-audiod: no liveness evidence")
    assert said[1].startswith("voice learning is on through jarvis-audiod")


def test_the_missing_evidence_names_the_command_that_records_it():
    from backend.voice_unlock import liveness_evaluator as le

    verdict, why, _ = le.judge(None, device_key="name:raw", measures={"basis": "raw_tap"}, level="act",
                               purpose=le.FOR_LEARNING)
    assert verdict == le.UNCONFIRMED
    assert "python -m backend.voice_unlock.enroll_voiceprint adversarial capture --kind genuine" in why


def test_no_second_learning_path_remains_beside_ace():
    """The learning database's and the memory agent's "incremental learning"
    could only be refused by ACE (a stored sample carries no gate pass,
    liveness or channel) and failed first on a method that never existed."""
    import inspect

    from backend.agents import voice_memory_agent as vma
    from backend.intelligence import learning_database as ldb
    for name in ("perform_incremental_learning", "_check_and_trigger_learning", "_mark_samples_as_used"):
        assert not hasattr(ldb.JARVISLearningDatabase, name)
    for name in ("_trigger_profile_update", "_auto_optimize_profile"):
        assert not hasattr(vma.VoiceMemoryAgent, name)
    assert "perform_incremental_learning" not in inspect.getsource(vma)


def test_the_memory_agents_learning_figures_are_the_ledgers(monkeypatch):
    import time as _time

    from backend.agents import voice_memory_agent as vma
    from backend.voice_unlock import voiceprint_ledger as vl

    states = [types.SimpleNamespace(channel="jarvis-audiod", updates_since_anchor=3,
                                    last_update_at=_time.time(), drift=0.01),
              types.SimpleNamespace(channel="browser", updates_since_anchor=0, last_update_at=None, drift=0.0)]
    monkeypatch.setattr(vl, "get_voiceprint_projection",
                        lambda: types.SimpleNamespace(channels=lambda speaker: states))
    agent = vma.VoiceMemoryAgent.__new__(vma.VoiceMemoryAgent)
    agent.voice_memory = {"speaker_primary": {}}
    agent.interaction_count, agent.last_interaction = {}, {}
    summary = asyncio.run(agent.get_memory_summary("speaker_primary"))
    assert summary["auto_updates_count"] == 3
    assert summary["last_profile_update"] == summary["voiceprint_learning"]["channels"]["jarvis-audiod"]["last_update_at"]
    monkeypatch.setattr(vl, "get_voiceprint_projection", lambda: (_ for _ in ()).throw(OSError("gone")))
    assert "unreadable" in asyncio.run(agent.get_memory_summary("speaker_primary"))["voiceprint_learning"]["error"]


# -- said at boot, before the first command (2026-11-15, limit 2) ------------------------------------

def test_learning_readiness_is_judged_per_microphone_before_any_clip():
    rec = {"models": {"mic-1|raw_tap": {"derivable": False, "why": "two replays at least"}},
           "bootstrap": {"models": {"mic-2|raw_tap": {"derivable": True}}}}
    assert le.learning_readiness(rec, "mic-2") == (True, "liveness model for mic-2|raw_tap (synthetic-replay bootstrap)")
    ready, why = le.learning_readiness(rec, "mic-1")
    assert not ready and why == "no liveness model yet: two replays at least"
    ready, why = le.learning_readiness(None, "mic-3", "MacBook Pro Microphone")
    assert not ready and why.startswith("no liveness evidence through this microphone (MacBook Pro Microphone)")
    assert "adversarial capture --kind genuine" in why


def test_the_boot_says_whether_the_print_can_learn_and_the_first_command_does_not_repeat_it(monkeypatch):
    from backend.core.command_identity import CaptureDevice
    from backend.voice_unlock import adversarial_capture as acap
    from backend.voice_unlock import voiceprint_calibration as vc

    said = []
    monkeypatch.setattr(vg, "_LEARNING_SAID", {})
    monkeypatch.setattr("backend.core.console_view.narrate", lambda text, tone="note", **k: said.append(text))
    monkeypatch.setattr(acap, "capture_target", lambda channel, speaker="": ("speaker_primary", channel))
    monkeypatch.setattr(vc, "liveness_in_context", lambda speaker, channel=None: None)
    mic = CaptureDevice(name="MacBook Pro Microphone", uid="mic-1")
    vg.remind_learning_state("jarvis-audiod", mic)
    assert len(said) == 1 and said[0].startswith("voice learning is waiting through jarvis-audiod: no liveness")
    vg.say_learning_state("speaker_primary", "jarvis-audiod", "mic-1", "unavailable", "SNR outside the captured range")
    assert len(said) == 1                                            # the first command: already said
    monkeypatch.setattr(vc, "liveness_in_context",
                        lambda speaker, channel=None: {"bootstrap": {"models": {"mic-1|raw_tap": {"derivable": True}}}})
    monkeypatch.setattr(vg, "_LEARNING_SAID", {})
    vg.remind_learning_state("jarvis-audiod", mic)
    assert said[-1].startswith("voice learning is on through jarvis-audiod")


def test_nobody_to_learn_for_is_said_too(monkeypatch):
    from backend.core.command_identity import CaptureDevice
    from backend.voice_unlock import adversarial_capture as acap

    said = []
    monkeypatch.setattr(vg, "_LEARNING_SAID", {})
    monkeypatch.setattr("backend.core.console_view.narrate", lambda text, tone="note", **k: said.append(text))

    def refuse(channel, speaker=""):
        raise acap.CaptureRefused("no operator-enrolled voiceprint on jarvis-audiod: enroll first")
    monkeypatch.setattr(acap, "capture_target", refuse)
    vg.remind_learning_state("jarvis-audiod", CaptureDevice(name="mic", uid="mic-1"))
    assert said == ["voice learning is waiting through jarvis-audiod: no operator-enrolled voiceprint on "
                    "jarvis-audiod: enroll first"]


def test_the_voice_loop_asks_once_per_microphone_it_reports(monkeypatch):
    from backend.audio import mac_voice_loop as mvl
    from backend.audio.echo_calibration import Cutoff

    asked = []
    monkeypatch.setattr(vg, "remind_learning_state", lambda channel, device: asked.append((channel, device.key)))

    async def speak(key, text):
        return True

    async def go():
        loop = mvl.VoiceLoop(speak=speak, processor=None, cutoff=lambda: Cutoff(0.1, "default"))
        for uid in ("mic-1", "mic-1", "mic-2"):
            await loop.handle("status", {"graph": {"input_device": "Mic", "input_device_uid": uid}})
        while loop._tasks:
            await asyncio.gather(*list(loop._tasks))
    asyncio.run(go())
    assert asked == [("jarvis-audiod", "mic-1"), ("jarvis-audiod", "mic-2")]
