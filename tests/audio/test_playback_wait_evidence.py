"""The evidence that separates a playback gap the QUEUE caused from one the
SYNTHESIZER caused (live fix #7b): the daemon splits each gap, the link reads
the split under the trace's names, and the turn trace keeps it -- one set of
names from the Swift emit to the trace, checked here so they cannot drift."""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.audio import mac_audio_link as mal
from backend.audio import mac_voice_loop as mvl
from backend.core import turn_trace

ROOT = Path(__file__).resolve().parents[2]
DAEMON = ROOT / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemon.swift"


def _emitted_speech_finished_keys() -> set:
    """The keys AudioDaemon.swift puts in its speech_finished event."""
    src = DAEMON.read_text()
    start = src.index('"type": "speech_finished"')
    block = src[start:src.index("precious: true", start)]
    return set(re.findall(r'"([a-z_]+)":', block)) - {"type", "request_id"}


def test_every_measurement_the_daemon_sends_is_read_and_nothing_else() -> None:
    emitted = _emitted_speech_finished_keys()
    assert set(mal.PLAYBACK_WIRE) == emitted - {"cushion_ms"}   # the cushion is the daemon's, not a line's
    assert {"playback_gap_queued_ms", "playback_gap_render_ms", "playback_queue_wait_max_ms"} <= emitted


def test_the_names_read_are_the_ones_the_trace_takes_and_keeps() -> None:
    params = {n for n, p in inspect.signature(turn_trace.line_finished).parameters.items()
              if p.kind is inspect.Parameter.KEYWORD_ONLY}
    assert params == set(mal.PLAYBACK_WIRE.values())
    kept = next(f for f in dataclasses.fields(turn_trace._Turn) if f.name == "playback").default_factory()
    assert set(kept) == params


def test_only_finite_non_negative_numbers_are_read() -> None:
    got = mal.playback_quality({"playback_gaps": 3.0, "playback_gap_ms": 120.5, "played_ms": float("nan"),
                                "playback_gap_queued_ms": -1, "playback_gap_render_ms": True,
                                "playback_queue_wait_max_ms": "90", "cushion_ms": 40})
    assert got == {"gaps": 3, "gap_ms": 120.5}
    assert isinstance(got["gaps"], int)
    assert mal.playback_quality(None) == {} and mal.playback_quality(["playback_gaps"]) == {}
    assert mal.playback_quality({"playback_gap_ms": float("inf")}) == {}


def test_the_voice_loop_gives_the_trace_the_whole_split(monkeypatch: pytest.MonkeyPatch,
                                                         caplog: pytest.LogCaptureFixture) -> None:
    from tests.audio.test_mac_voice_loop import Proc, loop_with
    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(turn_trace, "line_finished", lambda rid, **kw: seen.append({"rid": rid, **kw}))
    payload = {"request_id": "cmd-1#1", "playback_gaps": 2, "playback_gap_ms": 300.0, "played_ms": 2000.0,
               "cushion_ms": 50.0, "playback_gap_queued_ms": 260.0, "playback_gap_render_ms": 40.0,
               "playback_queue_wait_max_ms": 180.0}

    async def go() -> None:
        vl, _ = loop_with(Proc(sentences=("ok",)))
        with caplog.at_level("WARNING", logger=mvl.logger.name):
            await vl.handle("speech_finished", payload)
    asyncio.run(go())
    assert seen == [{"rid": "cmd-1#1", "gaps": 2, "gap_ms": 300.0, "played_ms": 2000.0, "gap_queued_ms": 260.0,
                     "gap_render_ms": 40.0, "queue_wait_max_ms": 180.0}]
    warning = next(r.getMessage() for r in caplog.records if "playback gap" in r.getMessage())
    assert "260 ms the renders waited to be scheduled" in warning and "40 ms they were rendered late" in warning
    assert "longest wait 180 ms" in warning


def test_a_line_without_gaps_is_not_reported_as_one(monkeypatch: pytest.MonkeyPatch,
                                                    caplog: pytest.LogCaptureFixture) -> None:
    from tests.audio.test_mac_voice_loop import Proc, loop_with
    monkeypatch.setattr(turn_trace, "line_finished", lambda rid, **kw: None)

    async def go() -> None:
        vl, _ = loop_with(Proc(sentences=("ok",)))
        with caplog.at_level("WARNING", logger=mvl.logger.name):
            await vl.handle("speech_finished", {"request_id": "cmd-2#1", "playback_gaps": 0,
                                                "playback_queue_wait_max_ms": 30.0})
    asyncio.run(go())
    assert not [r for r in caplog.records if "playback gap" in r.getMessage()]
