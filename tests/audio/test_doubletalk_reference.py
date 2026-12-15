"""An onset's double-talk decision says what the mouth was doing behind its
reference (the daemon's ``Mouth.referenceTrace``).

2026-11-30 09:08:04 (supervisor-20261130-082521.log): an onset was decided
``user -> stop (no_reference) ... fill=0.000`` while "You're welcome, the operator --"
was audibly being said. Nothing in the log told a reference lost mid-line
from JARVIS having already stopped; now every decision says which.
"""
from __future__ import annotations

import logging
from typing import Any, Dict

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff

MID_LINE = {"audible_now": True, "playing": True, "paused": False, "playback_rate": 22050.0, "tracks": 1,
            "retired": 0, "render_done": True, "played_ms": 950.0, "left_ms": 420.0, "since_audible_ms": 0.0,
            "anchors": 12, "anchor_playing": False, "anchor_lead_ms": 31.0, "output_latency_ms": 9.0}
AFTER_LINE = {"audible_now": False, "playing": True, "paused": False, "playback_rate": 0.0, "tracks": 0,
              "retired": 0, "render_done": None, "played_ms": None, "left_ms": None, "since_audible_ms": 820.0,
              "anchors": 30, "anchor_playing": True, "anchor_lead_ms": 1500.0, "output_latency_ms": 9.0}


def decision(**extra: Any) -> Dict[str, Any]:
    return {"verdict": "user", "action": "stop", "reason": "no_reference", "fraction": None, "fill": 0.0,
            "basis": "learned", **extra}


def test_mid_line_the_reference_is_said_to_have_been_lost_while_he_spoke() -> None:
    said = mvl.reference_said(MID_LINE)
    assert "audible=y" in said and "played=950ms" in said and "left=420ms" in said
    assert "anchor=n@31ms of 12" in said and "rate=22050.0" in said and "tracks=1/0" in said


def test_after_the_line_it_says_how_long_he_had_been_silent_and_that_no_track_gave_a_rate() -> None:
    said = mvl.reference_said(AFTER_LINE)
    assert "audible=n" in said and "rate=0.0" in said and "tracks=0/0" in said
    assert "silent_for=820ms" in said
    assert "rendered=-" in said and "played=-" in said and "left=-" in said     # unknown is not "no", nor 0


def test_nothing_reported_adds_nothing() -> None:
    assert mvl.reference_said(None) == "" and mvl.reference_said({}) == ""


def test_the_decision_line_and_the_status_carry_it(caplog: pytest.LogCaptureFixture) -> None:
    async def speak(key: str, text: str) -> bool:
        return True
    vl = mvl.VoiceLoop(speak=speak, cutoff=lambda: Cutoff(0.1, "default"))
    with caplog.at_level(logging.INFO, logger="JARVIS.MacVoiceLoop"):
        vl._on_doubletalk(decision(reference=MID_LINE))
        vl._on_doubletalk(decision())                     # a daemon that does not report it
    lines = [r.getMessage() for r in caplog.records if "double-talk:" in r.getMessage()]
    assert "| ref: audible=y" in lines[0] and "| ref:" not in lines[1]
    recent = vl.status()["doubletalk"]["recent"]
    assert recent[0]["reference"] == MID_LINE and recent[1]["reference"] is None
