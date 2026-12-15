"""L15 (2026-11-27): the start of every turn had a name.

23 of 29 live turns had 1.2-5 s "of turn has no name -- after its start,
before spatial_route". The turn is measured from when its words arrived,
but its trace opened only after what decides whether there is a turn at all
(the session check, the barge-in verdict, a second hearing, the turn rule,
the contextual reading), so none of that could be a stage. And on every
command, typed or spoken, the processor asked the legacy voice communicator
whether it was speaking (up to 0.5 s), although only unidentified microphone
audio can be echo, and appended a breadcrumb to a world-readable /tmp file on
the event loop.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

from backend.core import turn_trace as tt


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_TURN_TRACE", "JARVIS_TURN_WATCHDOG"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.05")
    monkeypatch.setenv("JARVIS_TURN_TRACE_GAP_S", "0.2")
    tt.reset_for_tests()
    yield
    tt.reset_for_tests()


async def _record(tmp_path) -> dict:
    path = tmp_path / "turn-traces.jsonl"
    for _ in range(300):
        if path.exists() and path.read_text().strip():
            return json.loads(path.read_text().splitlines()[-1])
        await asyncio.sleep(0.02)
    raise AssertionError("no trace written")


# -- the prelude --------------------------------------------------------------------------------

async def test_stages_before_the_trace_opened_are_the_turns_own(tmp_path):
    words_at = time.monotonic()
    prelude = tt.Prelude()
    with prelude.stage("second_hearing", tier="local"):
        await asyncio.sleep(0.3)
    async with tt.turn("audiod-lead-1", text="what time is it", words_at=words_at, prelude=prelude):
        async with tt.span("spatial_route"):
            await asyncio.sleep(0.01)
    record = await _record(tmp_path)
    [heard] = [s for s in record["spans"] if s["name"] == "second_hearing"]
    assert heard["start_ms"] < 50 and heard["ms"] >= 290 and heard["status"] == "ok"
    assert heard["attrs"] == {"tier": "local"} and heard["id"] and heard["parent"] == ""
    assert [g for g in record.get("unattributed", ()) if g["in"] == "turn"] == []


async def test_time_the_prelude_does_not_cover_is_still_called_unnamed(tmp_path):

    words_at = time.monotonic()
    prelude = tt.Prelude()
    with prelude.stage("barge_in_verdict"):
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)                                   # nothing names this
    async with tt.turn("audiod-lead-2", words_at=words_at, prelude=prelude):
        async with tt.span("spatial_route"):
            await asyncio.sleep(0.01)
    record = await _record(tmp_path)
    [gap] = [g for g in record["unattributed"] if g["in"] == "turn"]
    assert gap["after"] == "barge_in_verdict" and gap["before"] == "spatial_route" and gap["ms"] >= 290


async def test_a_stage_that_failed_or_timed_out_says_so_and_still_raises():
    prelude = tt.Prelude()
    with pytest.raises(asyncio.TimeoutError):
        with prelude.stage("barge_in_verdict"):
            await asyncio.wait_for(asyncio.sleep(1), timeout=0.01)
    with pytest.raises(ValueError):
        with prelude.stage("turn_rule"):
            raise ValueError("x")
    assert [(s["name"], s["status"]) for s in prelude.stages] == [("barge_in_verdict", "timeout"),
                                                                   ("turn_rule", "error")]


async def test_without_a_prelude_a_turn_is_traced_as_before(tmp_path):
    async with tt.turn("audiod-lead-3"):
        async with tt.span("brain.fast"):
            await asyncio.sleep(0.01)
    assert [s["name"] for s in (await _record(tmp_path))["spans"]] == ["brain.fast"]


# -- the voice loop times what runs before its trace opens ----------------------------------------

def test_the_voice_loop_names_a_slow_second_hearing(monkeypatch, tmp_path):
    from backend.audio import mac_voice_loop as mvl
    from backend.audio.echo_calibration import Cutoff
    from backend.voice import second_hearing

    real_hear = second_hearing.hear

    async def slow_hear(*args, **kwargs):
        await asyncio.sleep(0.3)
        return await real_hear(*args, **kwargs)
    monkeypatch.setattr(second_hearing, "hear", slow_hear)
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")

    class Proc:
        async def process_command(self, text, request_id=""):
            async with tt.span("spatial_route"):
                await asyncio.sleep(0.01)
            return {"response": ""}

    async def speak(key, text):
        return True

    async def go():
        vl = mvl.VoiceLoop(speak=speak, processor=Proc(), cutoff=lambda: Cutoff(0.1, "default"))
        await vl._on_turn({"utterance_id": "u1", "text": "what time is it"},
                          words_at=time.monotonic())
        return await _record(tmp_path)
    record = asyncio.run(go())
    names = [s["name"] for s in record["spans"]]
    assert "second_hearing" in names and "session_turn" in names
    [heard] = [s for s in record["spans"] if s["name"] == "second_hearing"]
    assert heard["ms"] >= 290
    assert not [g for g in record.get("unattributed", ()) if g["in"] == "turn" and g["ms"] >= 250]


# -- the command processor asks the communicator only when the answer matters -----------------------

class _Communicator:
    def __init__(self, speaking: bool) -> None:
        self.is_speaking, self.asked = speaking, 0


@pytest.fixture
def communicator(monkeypatch):
    held = _Communicator(speaking=True)

    async def get_voice_communicator():
        held.asked += 1
        return held
    fake = types.ModuleType("agi_os.realtime_voice_communicator")
    fake.get_voice_communicator = get_voice_communicator
    monkeypatch.setitem(sys.modules, "agi_os.realtime_voice_communicator", fake)
    return held


def _processor():
    from backend.api.unified_command_processor import UnifiedCommandProcessor
    proc = UnifiedCommandProcessor.__new__(UnifiedCommandProcessor)
    proc._v242_metrics = {"self_voice_suppressions": 0}
    return proc


@pytest.mark.parametrize("audio, speaker, barge_in", [(None, None, False), (b"pcm", "speaker_primary", False),
                                                      (b"pcm", None, True), (None, "speaker_primary", True)])
async def test_words_that_cannot_be_echo_never_ask_the_communicator(communicator, audio, speaker, barge_in):
    assert await _processor()._echo_of_jarvis("open notes", audio, speaker, barge_in) is None
    assert communicator.asked == 0


async def test_unidentified_audio_while_jarvis_speaks_is_still_rejected(communicator):
    proc = _processor()
    rejected = await proc._echo_of_jarvis("open notes", b"pcm", None, False)
    assert rejected["type"] == "self_voice_suppressed" and rejected["suppressed"] is True
    assert communicator.asked == 1 and proc._v242_metrics["self_voice_suppressions"] == 1
    communicator.is_speaking = False
    assert await proc._echo_of_jarvis("open notes", b"pcm", None, False) is None


async def test_a_communicator_that_cannot_answer_rejects_nothing(monkeypatch):
    fake = types.ModuleType("agi_os.realtime_voice_communicator")

    async def broken():
        raise RuntimeError("no audio device")
    fake.get_voice_communicator = broken
    monkeypatch.setitem(sys.modules, "agi_os.realtime_voice_communicator", fake)
    assert await _processor()._echo_of_jarvis("open notes", b"pcm", None, False) is None


def test_the_processor_writes_no_breadcrumb_file():
    src = Path("backend/api/unified_command_processor.py").read_text(encoding="utf-8")
    assert "jarvis_pillar5_trace" not in src and 'open("/tmp' not in src
