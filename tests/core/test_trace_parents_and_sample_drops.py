"""A turn's stages are held by the stage they were opened under; the vision call
and the screen capture are stages; a voice sample's absence is said as its cause.

2026-11-25 13:18, the turn traces said "2.5s of brain.fast has no name -- after
its start, before brain.fast" (audiod-39e26272130a) and "7.9s of
step.look_at_screen has no name" (audiod-2435ea49e4bb). The first was the trace's
own guess: it read nesting from the times, so the hedge's request -- which
started inside the first request's interval -- became its child, and the first
request's wait for its first token became "no name". The second was real: the
vision model's call and the capture were no stage at all.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Dict, List

import pytest

from tests.support.vision_brain_policy import vision_on_the_mind  # noqa: F401 -- the fixture

from backend.core import turn_trace as tt


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_TURN_TRACE", "JARVIS_TURN_WATCHDOG"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.5")
    tt.reset_for_tests()
    yield tmp_path / "turn-traces.jsonl"
    tt.reset_for_tests()


def _records(path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


async def _written(path, limit: float = 5.0) -> Dict[str, Any]:
    end = time.monotonic() + limit
    while not _records(path):
        assert time.monotonic() < end, "trace not written"
        await asyncio.sleep(0.02)
    return _records(path)[-1]


def _span(name, start, ms, sid=None, parent=None):
    out = {"name": name, "start_ms": float(start), "ms": float(ms)}
    if sid is not None:
        out.update(id=sid, parent=parent or "")
    return out


# -- the stage each was opened under -----------------------------------------------------------------

def test_the_live_hedged_turn_has_no_unnamed_time_once_its_parents_are_recorded():
    """audiod-39e26272130a as it was recorded (its times), with the parents the
    tracer had: both requests were opened under the turn, siblings."""
    spans = [_span("two_brain_turn", 1194.7, 3332.8, "t", ""),
             _span("brain.fast", 1819.7, 2704.3, "a", "t"),
             _span("brain.fast", 4350.3, 97.4, "b", "t")]
    gaps = tt.unattributed(spans, 4527.5, at_least_ms=1000)
    assert not [g for g in gaps if g["in"] == "brain.fast"]
    # Read from the times, as before, the hedge became the first request's child.
    guessed = tt.unattributed([{k: v for k, v in s.items() if k not in ("id", "parent")} for s in spans],
                              4527.5, at_least_ms=1000)
    assert any(g["in"] == "brain.fast" and g["before"] == "brain.fast" for g in guessed)


def test_overlapping_siblings_are_explained_by_their_union_and_a_real_gap_still_named():
    spans = [_span("step", 0, 10000, "s", ""),
             _span("leg", 0, 6000, "a", "s"),
             _span("leg", 2000, 3000, "b", "s"),            # inside a's interval, its sibling
             _span("leg", 8000, 2000, "c", "s")]
    gaps = tt.unattributed(spans, 10000, at_least_ms=1000)
    assert gaps == [{"in": "step", "from_ms": 6000.0, "ms": 2000.0, "after": "leg", "before": "leg"}]


def test_a_stage_whose_parent_is_not_recorded_is_the_turns():
    spans = [_span("brain.fast", 1000, 2000, "a", "gone"), _span("other", 3000, 500, "b", "")]
    gaps = tt.unattributed(spans, 5000, at_least_ms=1000)
    assert gaps == [{"in": "turn", "from_ms": 3500.0, "ms": 1500.0, "after": "other", "before": "its end"},
                    {"in": "turn", "from_ms": 0.0, "ms": 1000.0, "after": "its start", "before": "brain.fast"}]


def test_a_record_kept_before_parents_were_recorded_is_read_from_the_times_as_before():
    spans = [_span("outer", 0, 5000), _span("inner", 3000, 1000)]
    assert tt.unattributed(spans, 5000, at_least_ms=1000) == [
        {"in": "outer", "from_ms": 0.0, "ms": 3000.0, "after": "its start", "before": "inner"},
        {"in": "outer", "from_ms": 4000.0, "ms": 1000.0, "after": "inner", "before": "its end"}]


async def test_two_requests_raced_in_one_turn_are_recorded_as_siblings_with_no_unnamed_time(_clean, monkeypatch):
    """The real path: two requests begun with ``start`` (never the current
    stage), the second while the first waits -- as the hedge does."""
    async def leg(delay: float, wait: float, **attrs):
        await asyncio.sleep(delay)
        stage = tt.start("brain.fast", **attrs)
        await asyncio.sleep(wait)
        tt.finish(stage)

    monkeypatch.setenv("JARVIS_TURN_TRACE_GAP_S", "0.1")               # flag any stretch of 0.1 s or more
    async with tt.turn("hedged", text="what time is it"):
        async with tt.span("two_brain_turn"):
            await asyncio.gather(leg(0.0, 0.4), leg(0.25, 0.05, leg="hedge"))
    record = await _written(_clean)
    by_name = {}
    for s in record["spans"]:
        by_name.setdefault(s["name"], []).append(s)
    turn_stage = by_name["two_brain_turn"][0]
    legs = by_name["brain.fast"]
    assert len(legs) == 2 and all(s["parent"] == turn_stage["id"] for s in legs)     # siblings, under the turn's stage
    assert not [g for g in record.get("unattributed") or () if g["in"] == "brain.fast"]


# -- the vision call and the capture are stages ------------------------------------------------------

@pytest.mark.usefixtures("vision_on_the_mind")   # J-Prime's path
async def test_the_vision_models_call_is_a_stage_of_the_turn(_clean, monkeypatch):
    from backend.vision import local_vision_client as lvc

    class Response:
        status = 200

        async def json(self):
            return {"choices": [{"message": {"content": "A terminal."}}], "model": "look-model"}

        async def __aenter__(self):
            await asyncio.sleep(0.05)
            return self

        async def __aexit__(self, *a):
            return False

    class Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def post(self, *a, **k):
            return Response()
    import aiohttp
    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    monkeypatch.setattr("backend.core.secret_vault.frames_leave_unmasked", lambda images: "")
    client = lvc.LocalVisionClient(base_url="http://127.0.0.1:9", model="look-model", timeout_s=5.0)
    monkeypatch.setenv("JARVIS_LOCAL_VISION_ENABLED", "true")
    async with tt.turn("looked", text="can you see my screen"):
        answer = await client.chat([{"role": "user", "content": "hi"}], role="look", priority="foreground")
    record = await _written(_clean)
    assert answer.ok and answer.text == "A terminal."
    stage = next(s for s in record["spans"] if s["name"] == "vision.chat")
    assert stage["ms"] >= 40 and stage["attrs"]["model"] == "look-model" and stage["attrs"]["role"] == "look"


async def test_the_screen_capture_is_a_stage_of_the_turn(_clean, monkeypatch):
    from backend.vision import lean_loop

    loop_runner = lean_loop.LeanVisionLoop.__new__(lean_loop.LeanVisionLoop)

    async def capture():
        await asyncio.sleep(0.03)
        return "cG5n"
    monkeypatch.setattr(loop_runner, "_capture_cu_screenshot", capture)
    async with tt.turn("captured", text="look"):
        assert await loop_runner.capture_screen() == "cG5n"
    record = await _written(_clean)
    assert any(s["name"] == "screen.capture" and s["ms"] >= 20 for s in record["spans"])


def test_outside_a_turn_the_stages_cost_nothing_and_change_nothing(monkeypatch):
    from backend.vision import lean_loop

    loop_runner = lean_loop.LeanVisionLoop.__new__(lean_loop.LeanVisionLoop)

    async def capture():
        return "cG5n"
    monkeypatch.setattr(loop_runner, "_capture_cu_screenshot", capture)
    assert asyncio.run(loop_runner.capture_screen()) == "cG5n"


# -- a voice sample's absence, said as its cause --------------------------------------------------------

@pytest.mark.parametrize("reason, payload, said, unsaid", [
    ("raw_before_tap_start", {"lost_frames": 49152, "raw_behind_ms": None},
     ["began before the raw tap's first frame", "49152 frames lost"], ["None", "short"]),
    ("raw_overwritten", {"lost_frames": 970752, "read_lag_ms": 5321.4, "ring_s": 25.0},
     ["overwrote the turn", "read 5321 ms after the turn ended", "the ring holds 25.0 s"], ["None"]),
    ("raw_tap_behind", {"raw_behind_ms": 120.0, "lost_frames": 0},
     ["stopped delivering", "120 ms short"], ["frames lost", "None"]),
    ("something_new", {}, ["something_new"], ["(", "None"]),
])
def test_a_missing_sample_is_said_as_its_cause_with_only_the_evidence_sent(reason, payload, said, unsaid):
    from backend.audio.mac_voice_loop import _missing_said

    text = _missing_said(reason, payload)
    assert all(part in text for part in said), text
    assert not any(part in text for part in unsaid), text


def test_a_stage_recorded_as_its_own_parent_is_the_turns_never_its_own_child():
    spans = [_span("brain.fast", 0, 3000, "a", "a")]
    assert tt.unattributed(spans, 5000, at_least_ms=1000) == [
        {"in": "turn", "from_ms": 3000.0, "ms": 2000.0, "after": "brain.fast", "before": "its end"}]
