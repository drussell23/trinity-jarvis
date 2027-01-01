"""The daemon's adaptive front end is set from the one policy file, and a turn's acoustics reach the trace as numbers.

jarvis-audiod's start/continue bars, floor tracker, hangover, near-field and
clipped-onset bounds live in ``brain_selection_policy.yaml`` (``audio_frontend``);
``mac_audio_daemon.daemon_env`` passes them to the daemon, which reads each by the
name ``AudioDaemonConfig`` gives it. Its Swift side is tested in
JARVIS-Apple/.../AdaptiveFrontEndTests.swift and PipelineTests.swift.
"""
from __future__ import annotations

import ast
import logging
import re
from pathlib import Path

import pytest

from backend.audio import mac_audio_daemon as mad
from backend.core import policy_file
from backend.voice import recognition as rec

REPO = Path(__file__).resolve().parents[2]
SWIFT_CONFIG = REPO / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemonConfig.swift"


def test_every_bound_the_policy_holds_reaches_the_daemon():
    policy_file.reset_for_tests()
    section = policy_file.section("audio_frontend")
    env = mad.frontend_env()
    assert set(env) == set(mad.FRONTEND_ENV.values())
    for key, name in mad.FRONTEND_ENV.items():
        assert float(env[name]) == float(mad.policy_value(section, key))
    assert section["vad_min_start"] < section["vad_max_start"] < 1.0          # a ceiling: never deaf
    assert section["vad_release_min"] < section["vad_min_start"]


def test_daemon_env_carries_them_beside_its_folders(monkeypatch):
    monkeypatch.setattr(mad, "frontend_env", lambda: {"JARVIS_AUDIOD_VAD_MIN_START": "0.5"})
    out = mad.daemon_env({})
    assert out["JARVIS_AUDIOD_VAD_MIN_START"] == "0.5" and "JARVIS_AUDIOD_RUNTIME_DIR" in out


def test_each_name_sent_is_one_the_daemon_reads():
    """The two sides cannot drift: every variable the backend sends is read by
    the Swift config, and every front-end variable the config reads is sent."""
    swift = SWIFT_CONFIG.read_text(encoding="utf-8")
    read = set(re.findall(r'reader\.\w+\("(JARVIS_AUDIOD_[A-Z_]+)"', swift))
    # (Two groups are built from tables: tests/audio/test_tap_alignment_frame.py and test_audio_sync_policy.py.)
    sent = {n for n in mad.FRONTEND_ENV.values() if not re.search("_RAW_FEED_|_SYNC_", n)}
    assert sent <= read
    frontend_read = {n for n in read if re.search(r"VAD_(MIN|MAX)_START|VAD_MARGIN|VAD_HYSTERESIS_GAP|VAD_RELEASE_MIN|"
                                                  r"FLOOR_(RISE|FALL|HANGOVER_MS)|NEARFIELD_DB|BOUNDARY_MS|CLIP_SNR_DB|"
                                                  r"VOICE_SAMPLE_WINDOW_MS|TAP_ALIGNMENT_MIN_PSR|"
                                                  r"NOISE_FLOOR_", n)}
    assert frontend_read == sent
    assert "JARVIS_AUDIOD_VAD_THRESHOLD" not in read and "JARVIS_AUDIOD_VAD_NEG_OFFSET" not in read   # retired


def test_a_bound_the_policy_lacks_is_not_sent_and_is_said(monkeypatch, caplog):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {"vad_min_start": 0.5, "vad_margin": "x"} if name == "audio_frontend" else real(name))
    with caplog.at_level(logging.WARNING, logger=mad.logger.name):
        env = mad.frontend_env()
    assert env == {"JARVIS_AUDIOD_VAD_MIN_START": "0.5"}
    assert any("lacks" in r.getMessage() and "vad_margin" in r.getMessage() for r in caplog.records)


def test_an_unreadable_policy_sends_nothing_and_is_said(monkeypatch, caplog):
    monkeypatch.setattr(policy_file, "section", lambda name: (_ for _ in ()).throw(OSError("gone")))
    with caplog.at_level(logging.WARNING, logger=mad.logger.name):
        assert mad.frontend_env() == {}
    assert any("not read from the policy" in r.getMessage() for r in caplog.records)


# -- the room's energy floor: bounded, from the policy ------------------------------------------------
# Live 2026-12-27: a turn's SNR read 219 dB. Digital silence had dragged one microphone's saved floor to
# -240 dBFS. The four bounds are the policy's (audio_frontend.noise_floor); what they do is tested in
# JARVIS-Apple/.../NoiseFloorBoundsTests.swift.

NOISE_FLOOR = {"min_dbfs": "JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS", "max_dbfs": "JARVIS_AUDIOD_NOISE_FLOOR_MAX_DBFS",
               "digital_silence_dbfs": "JARVIS_AUDIOD_NOISE_FLOOR_DIGITAL_SILENCE_DBFS",
               "max_step_db_per_turn": "JARVIS_AUDIOD_NOISE_FLOOR_MAX_STEP_DB"}


def test_the_noise_floors_bounds_are_the_policys_and_reach_the_daemon():
    policy_file.reset_for_tests()
    bounds = policy_file.section("audio_frontend")["noise_floor"]
    env = mad.frontend_env()
    assert set(bounds) == set(NOISE_FLOOR)
    for key, name in NOISE_FLOOR.items():
        assert mad.FRONTEND_ENV[f"noise_floor.{key}"] == name and float(env[name]) == float(bounds[key])


def test_the_bounds_are_a_range_a_room_can_be_in():
    """Measured over 383 turns (2026-12-27): rooms read -125 to -54 dBFS; every reading under -150 was the
    dragged floor. Speech reads -37 dBFS at its 5th percentile."""
    policy_file.reset_for_tests()
    b = policy_file.section("audio_frontend")["noise_floor"]
    assert b["digital_silence_dbfs"] < b["min_dbfs"] < -125 and -54 < b["max_dbfs"] <= -37
    assert -150 < b["digital_silence_dbfs"]                       # the dragged floors were all under it
    assert 0 < b["max_step_db_per_turn"] <= section_near_field() / 2   # two outlier turns cannot make a room near-field


def section_near_field() -> float:
    return float(policy_file.section("audio_frontend")["near_field_db"])


def test_the_daemons_own_fallbacks_are_the_policys_numbers():
    """A daemon run on its own (tests, benches) reads the same bounds."""
    policy_file.reset_for_tests()
    bounds = policy_file.section("audio_frontend")["noise_floor"]
    swift = SWIFT_CONFIG.read_text(encoding="utf-8")
    for key, name in NOISE_FLOOR.items():
        fallback = re.search(rf'reader\.double\("{name}", (-?[0-9.]+),', swift)
        assert fallback and float(fallback.group(1)) == float(bounds[key]), name


def test_a_nested_bound_the_policy_lacks_is_said_by_its_whole_name(monkeypatch, caplog):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: (
        {"vad_min_start": 0.5, "noise_floor": {"min_dbfs": -130, "max_dbfs": True}} if name == "audio_frontend"
        else real(name)))
    with caplog.at_level(logging.WARNING, logger=mad.logger.name):
        env = mad.frontend_env()
    assert env == {"JARVIS_AUDIOD_VAD_MIN_START": "0.5", "JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS": "-130"}
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "noise_floor.max_dbfs" in said and "noise_floor.digital_silence_dbfs" in said


def test_a_section_that_is_no_mapping_where_one_is_meant_sends_nothing_for_it(monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: (
        {"vad_min_start": 0.5, "noise_floor": -130} if name == "audio_frontend" else real(name)))
    assert mad.frontend_env() == {"JARVIS_AUDIOD_VAD_MIN_START": "0.5"}


# -- a turn's acoustics, as the trace keeps them --------------------------------------------------------

ACOUSTICS = {"acoustics": {"speech_rms_db": -21.5, "ambient_db": -62.04, "snr_db": 40.54, "boundary_snr_db": 1.2,
                           "clipped_onset": False, "start_threshold": 0.6, "continue_threshold": 0.45,
                           "speech_floor": 0.4}}


def test_the_trace_keeps_the_turns_acoustics_as_numbers():
    m = rec.acoustic_metrics(ACOUSTICS)
    assert m == {"speech_rms_db": -21.5, "ambient_db": -62.04, "snr_db": 40.54, "boundary_snr_db": 1.2,
                 "clipped_onset": False, "start_threshold": 0.6, "continue_threshold": 0.45, "speech_floor": 0.4}


@pytest.mark.parametrize("payload, expected", [
    ({}, {}), ({"acoustics": None}, {}), ("x", {}),
    ({"acoustics": {"snr_db": float("inf"), "clipped_onset": "yes", "start_threshold": 1.4,
                    "ambient_db": True, "speech_floor": None}}, {}),          # nothing that does not hold
    ({"acoustics": {"snr_db": None, "clipped_onset": True}}, {"clipped_onset": True}),
])
def test_acoustics_that_do_not_hold_are_left_out(payload, expected):
    assert rec.acoustic_metrics(payload) == expected


def test_the_voice_loop_traces_the_turns_acoustics():
    tree = ast.parse((REPO / "backend/audio/mac_voice_loop.py").read_text(encoding="utf-8"))
    on_turn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_on_turn")
    trace = next(c for c in ast.walk(on_turn) if isinstance(c, ast.Call) and ast.unparse(c.func) == "turn_trace.turn")
    assert any(k.arg is None and ast.unparse(k.value) == "_recognition.acoustic_metrics(payload)" for k in trace.keywords)


def test_the_daemon_sends_the_turns_acoustics_on_turn_end():
    swift = (REPO / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemon.swift").read_text(encoding="utf-8")
    start = swift.index('emit(["type": "turn_end"')
    assert '"acoustics": Self.json(t.acoustics)' in swift[start:swift.index("precious: true)", start)]
    assert "frontEndKey: frontEndKey" in swift                                   # per microphone
