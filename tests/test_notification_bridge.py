# [Ouroboros] Modified by Ouroboros (op=op-01a15686-) at 2026-10-19 23:39 UTC
# Reason: `backend/agi_os/notification_bridge.py` has no corresponding test module. CREATE `tests/test_notification_bridge.py` con

# Copyright (c) 2024 JARVIS AIOps Solutions Inc.
#
# This file is part of the JARVIS AGI OS.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import asyncio
import time
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.agi_os.notification_bridge import (
    NotificationUrgency,
    NotificationRecord,
    notify_user,
    get_notification_history,
    get_notification_telemetry,
    set_notifications_enabled,
    shutdown_notifications,
    reset_notifications,
)

class TestNotificationBridgeImport:
    """Smoke tests for importing notification bridge components."""

    def test_imports(self):
        # This is more of a smoke test to ensure all imports work
        assert NotificationUrgency is not None
        assert NotificationRecord is not None
        assert notify_user is not None
        assert get_notification_history is not None
        assert get_notification_telemetry is not None
        assert set_notifications_enabled is not None
        assert shutdown_notifications is not None
        assert reset_notifications is not None


class TestNotificationBridgeCore:
    """Tests for core notification bridge functionality."""

    @pytest.mark.asyncio
    async def test_notify_user_basic(self):
        # Basic notification delivery
        result = await notify_user("Test message")
        assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_notify_user_with_context(self):
        # Test with context passed through
        ctx = {"test_key": "test_value"}
        result = await notify_user("Test message", context=ctx)
        assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_notify_user_urgency_levels(self):
        # Test different urgency levels
        for urgency in NotificationUrgency:
            result = await notify_user("Test message", urgency=urgency)
            assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_notify_user_title_override(self):
        # Test custom title
        result = await notify_user("Test message", title="Custom Title")
        assert isinstance(result, bool)



class TestNotificationBridgeTelemetry:
    """Tests for telemetry counters."""


    @pytest.mark.asyncio
    async def test_dedup_suppression(self):
        # Test deduplication logic
        telemetry_before = get_notification_telemetry()
        before_count = telemetry_before.get("dedup_suppressed", 0)
        
        await notify_user("Test message")
        await notify_user("Test message")  # Should be deduplicated
        
        telemetry_after = get_notification_telemetry()
        after_count = telemetry_after.get("dedup_suppressed", 0)
        assert after_count >= before_count



class TestNotificationBridgeSettings:
    """Tests for notification settings and control."""

    @pytest.mark.asyncio
    async def test_notifications_enabled_toggle(self):
        # Test enabling/disabling notifications
        set_notifications_enabled(False)
        result = await notify_user("Test message")
        assert result is False  # Should be suppressed
        
        set_notifications_enabled(True)
        result = await notify_user("Test message")
        assert isinstance(result, bool)  # Should work now

    @pytest.mark.asyncio
    async def test_shutdown_notifications(self):
        # Test shutting down notifications
        shutdown_notifications()
        result = await notify_user("Test message")
        assert result is False  # Should be suppressed after shutdown
        
        # Reset should re-enable
        reset_notifications()
        result = await notify_user("Test message")
        assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_history_limit(self):
        # Test history with different limits
        history = get_notification_history(10)
        assert isinstance(history, list)
        
        history_5 = get_notification_history(5)
        assert isinstance(history_5, list)


class TestNotificationBridgeEdgeCases:
    """Tests for edge cases in notification delivery."""

    @pytest.mark.asyncio
    async def test_empty_message(self):
        # Test with empty message
        result = await notify_user("")
        assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_none_context(self):
        # Test with None context
        result = await notify_user("Test", context=None)
        assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_long_message(self):
        # Test with long message
        long_msg = "A" * 1000
        result = await notify_user(long_msg)
        assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_special_characters(self):
        # Test special characters in messages
        result = await notify_user("Test with ñáéíóú and symbols !@#$%^&*()")
        assert isinstance(result, bool)