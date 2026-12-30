"""The daemon's speech bounds come from the one policy file, and a voice in trouble is said apart from the microphone.

macOS 27.3.1 (2026-12-27) stopped sending the buffer that closed a rendered line; jarvis-audiod waited for it, warming
its voice, before it opened the microphone. When a line is over is now bounded by ``audio_speech``
(``mac_audio_daemon.speech_env``), and the daemon's status says how the voice is (``voice.health``). The Swift side is
tested in JARVIS-Apple/.../RenderCompletionTests.swift, VoiceIsolationTests.swift and ParentTetherTests.swift.
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.audio import mac_audio_daemon as mad
from backend.audio import mac_voice_loop as mvl
from backend.core import policy_file
from tests.audio.test_every_turn_judged import Proc, Voice, _clean, world  # noqa: F401

SWIFT = Path(__file__).resolve().parents[2] / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemonConfig.swift"


def test_every_speech_bound_the_policy_holds_reaches_the_daemon():
    policy_file.reset_for_tests()
    section = policy_file.section("audio_speech")
    assert set(section) == set(mad.SPEECH_ENV)
    env = mad.speech_env()
    assert {k: float(env[name]) for k, name in mad.SPEECH_ENV.items()} == {k: float(v) for k, v in section.items()}
    assert all(float(v) > 0 for v in env.values())
    assert set(env.items()) <= set(mad.daemon_env({}).items())


def test_each_name_sent_is_one_the_daemon_reads_and_the_other_way_round():
    read = set(re.findall(r'reader\.\w+\("(JARVIS_AUDIOD_[A-Z_]+)"', SWIFT.read_text(encoding="utf-8")))
    assert {n for n in read if re.search(r"_TTS_|_PARENT_EXIT_", n)} == set(mad.SPEECH_ENV.values())
    assert not set(mad.SPEECH_ENV.values()) & set(mad.FRONTEND_ENV.values())


@pytest.mark.parametrize("found, sent", [
    ({"tts_watchdog_min_s": 8, "tts_post_finish_quiesce_ms": "soon"}, {"JARVIS_AUDIOD_TTS_WATCHDOG_MIN_S": "8"}),
    (OSError("gone"), {}),
])
def test_what_the_policy_lacks_is_not_sent_and_is_said(monkeypatch, caplog, found, sent):
    def section(name):
        assert name == "audio_speech"
        if isinstance(found, Exception):
            raise found
        return found
    monkeypatch.setattr(policy_file, "section", section)
    with caplog.at_level(logging.WARNING, logger=mad.logger.name):
        assert mad.speech_env() == sent
    assert "audio_speech" in caplog.text


def _heard(caplog, *healths):
    loop = SimpleNamespace(voice_health={})
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=mvl.logger.name):
        for voice in healths:
            mvl.VoiceLoop._on_voice_health(loop, voice)
    return loop, [(r.levelname, r.getMessage()) for r in caplog.records]


def test_a_change_of_the_voices_health_is_said_once_and_kept(caplog):
    ready = {"health": {"state": "ready", "ended_by": "quiet", "warm_ms": 600.0}}
    silent = {"health": {"state": "degraded", "reason": "synthesizer_silent", "ended_by": "watchdog"}}
    loop, said = _heard(caplog, ready, ready, silent, silent, ready)
    assert [level for level, _ in said] == ["INFO", "WARNING", "INFO"]
    assert "ready" in said[0][1] and "lines end by: quiet" in said[0][1]
    assert "degraded: synthesizer_silent" in said[1][1] and "was ready" in said[1][1]
    assert loop.voice_health == ready["health"] and mvl.VoiceLoop.voice_health == {}


def test_the_same_state_with_other_figures_is_kept_and_not_said_again(caplog):
    later = {"health": {"state": "ready", "ended_by": "closed", "warm_ms": 600.0}}
    loop, said = _heard(caplog, {"health": {"state": "ready", "ended_by": "quiet"}}, later)
    assert len(said) == 1 and loop.voice_health == later["health"]


def test_the_daemons_status_brings_it_to_the_loop_and_into_the_loops_own(monkeypatch: Any, _clean: Any):  # noqa: F811
    health = {"state": "degraded", "reason": "no_end_signal", "ended_by": "watchdog"}

    async def go():
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        assert vl.status()["voice_health"] == {}
        await vl.handle("status", {"graph": {"input_device": "Desk Microphone"}, "voice": {"health": health}})
        assert vl.status()["voice_health"] == health and vl.device == "Desk Microphone"
    asyncio.run(go())


@pytest.mark.parametrize("voice", [None, "x", {}, {"health": None}, {"health": "ready"}])
def test_a_daemon_that_says_nothing_of_it_changes_nothing(caplog, voice):
    loop, said = _heard(caplog, voice)
    assert said == [] and loop.voice_health == {}


def test_a_missing_voice_is_a_warning(caplog):
    assert _heard(caplog, {"health": {"state": "missing"}})[1][0][0] == "WARNING"
