# [Ouroboros] Modified by Ouroboros (op=op-01a16e46-) at 2026-10-24 14:20 UTC
# Reason: `backend/vision/minimal_space_switcher.py` has no corresponding test module. CREATE `tests/test_minimal_space_switcher.p

from __future__ import annotations
import asyncio
import logging
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.vision.minimal_space_switcher import (
    SwitchMethod,
    SwitchRequest,
    SwitchResult,
    SpaceSwitchPermission,
    MinimalSpaceSwitcher,
    SpaceCaptureIntegration
)

class TestSpaceSwitchPermission:
    @pytest.mark.asyncio
    async def test_request_permission_cache_hit(self):
        """Test that cached permissions are returned correctly."""
        permission = SpaceSwitchPermission()
        
        # Set up cache entry
        permission.permission_cache['test_reason'] = (True, datetime.now())
        
        request = SwitchRequest(
            target_space=2,
            reason='test_reason',
            requester='test'
        )
        
        result = await permission.request_permission(request)
        assert result is True
        
    @pytest.mark.asyncio
    async def test_request_permission_always_allow(self):
        """Test that always allow reasons are granted."""
        permission = SpaceSwitchPermission()
        
        request = SwitchRequest(
            target_space=2,
            reason='user_explicit',
            requester='test'
        )
        
        result = await permission.request_permission(request)
        assert result is True
        
    @pytest.mark.asyncio
    async def test_request_permission_always_deny(self):
        """Test that always deny reasons are denied."""
        permission = SpaceSwitchPermission()
        
        request = SwitchRequest(
            target_space=2,
            reason='background_scan',
            requester='test'
        )
        
        result = await permission.request_permission(request)
        assert result is False
        
    @pytest.mark.asyncio
    async def test_request_permission_urgent(self):
        """Test urgent permission requests."""
        permission = SpaceSwitchPermission()
        
        request = SwitchRequest(
            target_space=2,
            reason='emergency',
            requester='test',
            priority=9
        )
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value.stdout = 'gave up'
            result = await permission.request_permission(request)
            assert result is True
            
    @pytest.mark.asyncio
    async def test_request_permission_normal_auto_approve(self):
        """Test normal requests with auto-approve environment variable."""
        # Set the environment variable to simulate auto-approval
        os.environ['JARVIS_AUTO_APPROVE_SPACE_SWITCH'] = 'true'
        
        permission = SpaceSwitchPermission()
        request = SwitchRequest(
            target_space=2,
            reason='test_reason',
            requester='test'
        )
        
        result = await permission.request_permission(request)
        assert result is True
        
        # Clean up
        del os.environ['JARVIS_AUTO_APPROVE_SPACE_SWITCH']
        
    @pytest.mark.asyncio
    async def test_request_permission_normal_no_auto_approve(self):
        """Test normal requests without auto-approval."""
        permission = SpaceSwitchPermission()
        request = SwitchRequest(
            target_space=2,
            reason='test_reason',
            requester='test'
        )
        
        result = await permission.request_permission(request)
        assert result is False


class FakeNavigator:
    """Stands in for yabai_space_detector's navigator: where it is, and
    whether a walk arrives (and why not)."""

    def __init__(self, current, arrives=True, why="step_had_no_effect"):
        self.current, self.arrives, self.why, self.asked = current, arrives, why, []

    async def _get_active_space_index_async(self):
        return self.current

    async def _switch_to_space_sip_compliant_async(self, target):
        self.asked.append(target)
        if self.arrives:
            self.current = target
            return True, "relative_traversal"
        return False, self.why


def _allowing(switcher):
    switcher.permission_manager.request_permission = AsyncMock(return_value=True)
    return switcher


class TestMinimalSpaceSwitcher:
    """2026-11-15: the switcher no longer tracks a Space of its own (it began
    at "Space 1"), presses Ctrl+Number (switched off on most Macs: the
    keystroke "succeeded", nothing moved) or clicks Mission Control at a
    guessed point. It reads the Space in view and goes through the one
    navigator, which confirms every step."""

    def test_init_tracks_no_space(self):
        switcher = MinimalSpaceSwitcher(navigator=FakeNavigator(3))
        assert not hasattr(switcher, "current_space") or callable(switcher.current_space)
        assert switcher.switching is False and switcher.switch_history == []
        assert isinstance(switcher.permission_manager, SpaceSwitchPermission)

    @pytest.mark.asyncio
    async def test_switch_to_space_already_on_target(self):
        nav = FakeNavigator(2)
        result = await MinimalSpaceSwitcher(navigator=nav).switch_to_space(
            SwitchRequest(target_space=2, reason="test", requester="test"))
        assert result.success and result.error == "Already on target space" and nav.asked == []

    @pytest.mark.asyncio
    async def test_switch_to_space_already_switching(self):
        switcher = MinimalSpaceSwitcher(navigator=FakeNavigator(1))
        switcher.switching = True
        result = await switcher.switch_to_space(SwitchRequest(target_space=2, reason="test", requester="test"))
        assert not result.success and result.error == "Another switch in progress"

    @pytest.mark.asyncio
    async def test_switch_to_space_permission_denied(self):
        nav = FakeNavigator(1)
        switcher = MinimalSpaceSwitcher(navigator=nav)
        switcher.permission_manager.request_permission = AsyncMock(return_value=False)
        result = await switcher.switch_to_space(SwitchRequest(target_space=2, reason="test", requester="test"))
        assert not result.success and not result.permission_granted and nav.asked == []

    @pytest.mark.asyncio
    async def test_switch_to_space_goes_through_the_navigator(self):
        nav = FakeNavigator(1)
        switcher = _allowing(MinimalSpaceSwitcher(navigator=nav))
        result = await switcher.switch_to_space(SwitchRequest(target_space=3, reason="test", requester="test"))
        assert result.success and result.method_used == SwitchMethod.NAVIGATOR and nav.asked == [3]
        assert switcher.switch_history[-1]["to"] == 3

    @pytest.mark.asyncio
    async def test_a_walk_that_did_not_arrive_says_why(self):
        nav = FakeNavigator(1, arrives=False, why="space_on_another_display")
        result = await _allowing(MinimalSpaceSwitcher(navigator=nav)).switch_to_space(
            SwitchRequest(target_space=6, reason="test", requester="test"))
        assert not result.success and result.error == "space_on_another_display"

    @pytest.mark.asyncio
    async def test_quick_capture_goes_captures_and_comes_back(self):
        nav = FakeNavigator(4)
        switcher = _allowing(MinimalSpaceSwitcher(navigator=nav))
        capture = AsyncMock(return_value="image")
        assert await switcher.quick_capture_and_return(2, capture) == "image"
        assert nav.asked == [2, 4] and capture.await_count == 1

    @pytest.mark.asyncio
    async def test_quick_capture_never_captures_where_it_did_not_arrive(self):
        nav = FakeNavigator(4, arrives=False)
        capture = AsyncMock(return_value="image")
        assert await _allowing(MinimalSpaceSwitcher(navigator=nav)).quick_capture_and_return(2, capture) is None
        assert capture.await_count == 0

    @pytest.mark.asyncio
    async def test_quick_capture_never_leaves_when_back_is_unknown(self):
        nav = FakeNavigator(None)
        capture = AsyncMock(return_value="image")
        assert await _allowing(MinimalSpaceSwitcher(navigator=nav)).quick_capture_and_return(2, capture) is None
        assert nav.asked == [] and capture.await_count == 0

    def test_the_guessing_methods_are_gone(self):
        for gone in ("_choose_switch_method", "_execute_switch", "_switch_with_arrows", "_switch_with_number",
                     "_switch_with_mission_control", "_prepare_for_switch", "restore_animation_settings"):
            assert not hasattr(MinimalSpaceSwitcher, gone)


class TestSpaceCaptureIntegration:
    def test_init(self):
        """Test SpaceCaptureIntegration initialization."""
        switcher = MinimalSpaceSwitcher()
        
        def dummy_capture():
            return "test"
        
        integration = SpaceCaptureIntegration(switcher, dummy_capture)
        assert integration.switcher is switcher
        assert integration.capture_func is dummy_capture
        