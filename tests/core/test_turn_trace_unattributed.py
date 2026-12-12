"""A stretch of a turn that no stage accounts for is flagged, not left for someone to notice.

2026-11-23: ten seconds inside ``step.operate_app`` had no name. The trace's
summary said "operate_app 12.9s", which was true and told nobody anything.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

from backend.core import turn_trace as tt


def span(name: str, start_ms: float, ms: float) -> dict:
    return {"name": name, "start_ms": start_ms, "ms": ms, "status": "ok"}


LIVE = [span("two_brain_turn", 50, 16000), span("brain.fast", 100, 1300), span("step.operate_app", 1700, 12900),
        span("hands.turn", 11800, 2700), span("step.switch_to_app", 14700, 160)]


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_TURN_TRACE", "JARVIS_TURN_WATCHDOG"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.05")
    tt.reset_for_tests()
    yield
    tt.reset_for_tests()


def test_the_live_turns_ten_seconds_are_found_inside_the_stage_that_hid_them():
    gaps = tt.unattributed(LIVE, 16100, at_least_ms=1000)
    assert gaps[0] == {"in": "step.operate_app", "from_ms": 1700.0, "ms": 10100.0, "after": "its start",
                       "before": "hands.turn"}
    assert gaps[1]["in"] == "two_brain_turn" and gaps[1]["after"] == "step.switch_to_app" and gaps[1]["before"] == "its end"
    assert len(gaps) == 2                                         # brain.fast holds nothing: taken at its word


def test_a_stage_with_nothing_inside_it_is_taken_at_its_word():
    waiting = [span("two_brain_turn", 0, 30000), span("approval.ask", 1500, 27500)]
    assert tt.unattributed(waiting, 30000, at_least_ms=1000) == [
        {"in": "two_brain_turn", "from_ms": 0.0, "ms": 1500.0, "after": "its start", "before": "approval.ask"},
        {"in": "two_brain_turn", "from_ms": 29000.0, "ms": 1000.0, "after": "approval.ask", "before": "its end"}]
    assert tt.unattributed([span("brain.fast", 0, 9000)], 9000, at_least_ms=1000) == []


def test_stages_that_overlap_cover_together_and_short_stretches_are_not_flagged():
    together = [span("step", 0, 4000), span("a", 0, 2500), span("b", 2000, 2000)]       # in parallel
    assert tt.unattributed(together, 4000, at_least_ms=1000) == []
    close = [span("step", 0, 4000), span("a", 0, 1500), span("b", 2400, 1600)]         # 0.9 s between them
    assert tt.unattributed(close, 4000, at_least_ms=1000) == []
    assert tt.unattributed(close, 4000, at_least_ms=500)[0]["ms"] == 900.0


def test_the_turn_itself_is_a_stage_and_the_threshold_is_a_setting(monkeypatch):
    late = [span("brain.fast", 3000, 500)]
    assert tt.unattributed(late, 6000, at_least_ms=1000) == [
        {"in": "turn", "from_ms": 0.0, "ms": 3000.0, "after": "its start", "before": "brain.fast"},
        {"in": "turn", "from_ms": 3500.0, "ms": 2500.0, "after": "brain.fast", "before": "its end"}]
    monkeypatch.setenv("JARVIS_TURN_TRACE_GAP_S", "2.8")
    assert [g["ms"] for g in tt.unattributed(late, 6000)] == [3000.0]
    monkeypatch.setenv("JARVIS_TURN_TRACE_GAP_S", "0")
    assert tt.unattributed(late, 6000) == []                      # switched off
    assert tt.unattributed([{"name": "broken"}], 100, at_least_ms=10) == []   # an unreadable stage is no stage: nothing to hold


async def test_a_finished_turn_with_unnamed_time_is_recorded_and_said(tmp_path, caplog, monkeypatch):
    monkeypatch.setenv("JARVIS_TURN_TRACE_GAP_S", "0.2")
    caplog.set_level("INFO", logger=tt.__name__)
    async with tt.turn("audiod-gap-1", text="open text edit"):
        async with tt.span("step.operate_app"):
            await asyncio.sleep(0.35)                             # nothing names this
            async with tt.span("hands.turn"):
                await asyncio.sleep(0.05)
    path = tmp_path / "turn-traces.jsonl"
    for _ in range(200):
        if path.exists() and path.read_text().strip():
            break
        await asyncio.sleep(0.02)
    record = json.loads(path.read_text().splitlines()[-1])
    [gap] = [g for g in record["unattributed"] if g["in"] == "step.operate_app"]
    assert gap["after"] == "its start" and gap["before"] == "hands.turn" and gap["ms"] >= 300
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and "has no name" in r.getMessage()]
    assert warned and "step.operate_app" in warned[0] and "before hands.turn" in warned[0]
    assert "with no name" in next(r.getMessage() for r in caplog.records if r.getMessage().startswith("[TurnTrace] audiod-gap-1:"))


async def test_a_turn_whose_time_is_all_named_says_nothing(tmp_path, caplog):
    caplog.set_level("INFO", logger=tt.__name__)
    async with tt.turn("audiod-gap-2"):
        async with tt.span("brain.fast"):
            await asyncio.sleep(0.05)
    path = tmp_path / "turn-traces.jsonl"
    for _ in range(200):
        if path.exists() and path.read_text().strip():
            break
        await asyncio.sleep(0.02)
    assert "unattributed" not in json.loads(path.read_text().splitlines()[-1])
    assert not [r for r in caplog.records if "has no name" in r.getMessage()]
