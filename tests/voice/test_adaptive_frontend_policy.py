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
        assert float(env[name]) == float(section[key])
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
    sent = set(mad.FRONTEND_ENV.values())
    assert sent <= read
    frontend_read = {n for n in read if re.search(r"VAD_(MIN|MAX)_START|VAD_MARGIN|VAD_HYSTERESIS_GAP|VAD_RELEASE_MIN|"
                                                  r"FLOOR_(RISE|FALL|HANGOVER_MS)|NEARFIELD_DB|BOUNDARY_MS|CLIP_SNR_DB|"
                                                  r"VOICE_SAMPLE_WINDOW_MS|TAP_ALIGNMENT_(MIN_PSR|AGREEING)", n)}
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
