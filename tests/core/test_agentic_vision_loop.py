import asyncio

import pytest
from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock
import numpy as np

from backend.core.runtime_task_orchestrator import (
    ActionOutcome, VerifyTier, StopReason, RuntimeTaskOrchestrator,
)


def test_action_outcome_values():
    assert ActionOutcome.SUCCESS == "success"
    assert ActionOutcome.FAILURE == "failure"
    assert ActionOutcome.UNKNOWN == "unknown"


def test_verify_tier_values():
    assert VerifyTier.EXECUTOR == "executor"
    assert VerifyTier.FRAME_DELTA == "frame_delta"
    assert VerifyTier.MODEL_VERIFY == "model_verify"


def test_stop_reason_values():
    assert StopReason.GOAL_SATISFIED == "goal_satisfied"
    assert StopReason.STAGNATION == "stagnation"
    assert StopReason.MAX_TURNS == "max_turns"
    assert StopReason.MODEL_REFUSAL == "model_refusal"
    assert StopReason.ERROR == "error"


class _FakeAction:
    def __init__(self, action_type, target, text=None):
        self.action_type = action_type
        self.target = target
        self.text = text


def test_stagnation_detects_repeated_successful_action():
    log = [
        {"action_type": "click", "target": "search bar", "text": None, "result": "success", "frame_hash": "a1"},
        {"action_type": "click", "target": "search bar", "text": None, "result": "success", "frame_hash": "a2"},
        {"action_type": "click", "target": "search bar", "text": None, "result": "success", "frame_hash": "a3"},
    ]
    proposed = _FakeAction("click", "search bar")
    assert RuntimeTaskOrchestrator._is_stagnant_static(log, proposed, stagnation_window=3, frame_stagnation=3)


def test_stagnation_ignores_failed_repeats():
    log = [
        {"action_type": "click", "target": "button", "text": None, "result": "failure", "frame_hash": "a1"},
        {"action_type": "click", "target": "button", "text": None, "result": "failure", "frame_hash": "a2"},
        {"action_type": "click", "target": "button", "text": None, "result": "failure", "frame_hash": "a3"},
    ]
    proposed = _FakeAction("click", "button")
    assert not RuntimeTaskOrchestrator._is_stagnant_static(log, proposed, stagnation_window=3, frame_stagnation=3)


def test_stagnation_detects_frozen_frames():
    log = [
        {"action_type": "click", "target": "a", "text": None, "result": "success", "frame_hash": "same"},
        {"action_type": "type", "target": "b", "text": "x", "result": "success", "frame_hash": "same"},
        {"action_type": "scroll", "target": "c", "text": None, "result": "success", "frame_hash": "same"},
    ]
    proposed = _FakeAction("click", "d")
    assert RuntimeTaskOrchestrator._is_stagnant_static(log, proposed, stagnation_window=3, frame_stagnation=3)


def test_stagnation_no_false_positive_on_short_log():
    log = [
        {"action_type": "click", "target": "search bar", "text": None, "result": "success", "frame_hash": "a1"},
    ]
    proposed = _FakeAction("click", "search bar")
    assert not RuntimeTaskOrchestrator._is_stagnant_static(log, proposed, stagnation_window=3, frame_stagnation=3)


# ---------------------------------------------------------------------------
# Task 3: Agentic vision loop integration tests
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_vision_loop(monkeypatch):
    """The vision loop is switched off by its own flag (it would run REAL
    screen capture, and its capture pipeline is started only for it); what is
    left is what is reported."""
    monkeypatch.setenv("VISION_LEAN_ENABLED", "false")


@pytest.fixture(autouse=True)
def _opened_in_the_browser(monkeypatch):
    """A step that carries a url is opened before the loop starts (Phase 0,
    ``desktop_open.open_url``). Here a stand-in opens it: the real one opened
    the operator's Chrome on linkedin.com (tests/desktop_guard.py)."""
    from backend.core import desktop_open

    async def open_url(url, browser=None):
        return desktop_open.OpenOutcome(True, "url", url, url, "stand-in", window=url, in_front=True,
                                        app=browser or "")
    monkeypatch.setattr(desktop_open, "open_url", open_url)


def _make_mock_rto():
    """A RuntimeTaskOrchestrator with nothing behind it."""
    rto = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)
    rto._prime = MagicMock()
    # Phase 0 (open what the goal starts with) is not under test here: nothing to open.
    rto._resolve_open_target = AsyncMock(return_value={})
    rto.logger = MagicMock()
    return rto


@pytest.mark.asyncio
async def test_a_goal_opened_before_vision_says_what_was_opened_and_that_the_rest_was_not_done():
    """The lean loop is off here and there is no other loop. (This expected
    success -- it failed on main too: opening is not the whole goal.)"""
    rto = _make_mock_rto()
    result = await rto._dispatch_to_vision("open something", {"url": "https://example.com"})
    assert result["success"] is False
    assert result["opened"] and "couldn't finish the rest on screen" in result["result"]


