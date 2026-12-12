"""The daemon's live tap alignment, as the backend hears of it (Senses->O+V
Step 1, item 3; the learning itself is JARVIS-Apple ``TapAlignment.swift``).

* The policy's two bars reach the daemon (``mac_audio_daemon.FRONTEND_ENV``)
  as the names its config reads.
* ``tap_alignment`` is an event the voice loop handles (so the relay forwards
  it: numbers only); it is said once when the alignment moves, at debug
  otherwise, and a malformed report never faults the loop.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from backend.audio import mac_audio_daemon as mad
from backend.audio import mac_voice_loop as mvl

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemonConfig.swift"


def test_the_policy_bars_reach_the_daemon_by_the_names_it_reads() -> None:
    env = mad.frontend_env()
    assert env["JARVIS_AUDIOD_TAP_ALIGNMENT_MIN_PSR"] == "20" and env["JARVIS_AUDIOD_TAP_ALIGNMENT_AGREEING"] == "3"
    source = CONFIG.read_text(encoding="utf-8")
    for name in ("JARVIS_AUDIOD_TAP_ALIGNMENT_MIN_PSR", "JARVIS_AUDIOD_TAP_ALIGNMENT_AGREEING"):
        assert mad.FRONTEND_ENV[name.replace("JARVIS_AUDIOD_", "").lower()] == name and f'"{name}"' in source


def test_the_report_is_an_event_the_loop_handles() -> None:
    assert "tap_alignment" in mvl.EVENTS


FRAME = {"type": "tap_alignment", "route": "uid-in|bluetooth|uid-out|bluetooth|24000|24000", "alignment_ms": -314.0,
         "basis": "learned", "residual_ms": -314.0, "psr": 377.2, "at_edge": False, "moved": True, "agreeing": 0,
         "refused": 1, "prior_ms": 4.5}


def test_a_moved_alignment_is_said_once_and_a_steady_one_quietly(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=mvl.logger.name):
        mvl._log_tap_alignment(FRAME)
        mvl._log_tap_alignment(dict(FRAME, moved=False, at_edge=True, residual_ms=None, psr=None))
    moved = [r for r in caplog.records if "tap alignment moved to -314.000 ms (learned)" in r.getMessage()]
    steady = [r for r in caplog.records if "tap alignment stays" in r.getMessage()]
    assert len(moved) == 1 and moved[0].levelno == logging.INFO and "PSR 377.200" in moved[0].getMessage()
    assert len(steady) == 1 and steady[0].levelno == logging.DEBUG and "at the sample's edge" in steady[0].getMessage()


def test_a_malformed_report_never_faults_the_loop(caplog: pytest.LogCaptureFixture) -> None:
    class Bad(dict):
        def get(self, *_a, **_k):
            raise RuntimeError("bad")
    mvl._log_tap_alignment(Bad())                                                   # no raise
    mvl._log_tap_alignment({})


def test_a_whole_number_reaches_the_daemon_as_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """The daemon parses a count with Int("..."): "3.0" was rejected for its default."""
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"tap_alignment_agreeing": 4, "vad_margin": 0.25,
                                                              "boundary_ms": 30.0, "near_field_db": True})
    env = mad.frontend_env()
    assert env["JARVIS_AUDIOD_TAP_ALIGNMENT_AGREEING"] == "4" and env["JARVIS_AUDIOD_VAD_MARGIN"] == "0.25"
    assert env["JARVIS_AUDIOD_BOUNDARY_MS"] == "30.0" and "JARVIS_AUDIOD_NEARFIELD_DB" not in env


def test_the_voice_loop_says_the_frame_it_is_sent(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    import asyncio
    from tests.audio.test_every_turn_judged import Proc, Voice, world

    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        with caplog.at_level(logging.INFO, logger=mvl.logger.name):
            await vl.handle("tap_alignment", dict(FRAME))
    asyncio.run(go())
    assert any("tap alignment moved to -314.000 ms" in r.getMessage() for r in caplog.records)
