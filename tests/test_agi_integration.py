# [Ouroboros] Modified by Ouroboros (op=op-01a15767-) at 2026-10-20 03:45 UTC
# Reason: `backend/macos_helper/agi_integration.py` has no corresponding test module. CREATE `tests/test_agi_integration.py` conta

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.macos_helper.agi_integration import (
    AGIEventMapping,
    AGIBridgeConfig,
    BridgeStats,
    AGIBridge,
    get_agi_bridge,
    start_agi_bridge,
    stop_agi_bridge,
)


@pytest.mark.asyncio
class TestAGIIntegration:
    """Test suite for AGI integration components."""

    async def test_import_smoke_test(self):
        """Ensure all imports work correctly."""
        # This test verifies that the module can be imported without errors
        assert AGIEventMapping is not None
        assert AGIBridgeConfig is not None
        assert BridgeStats is not None
        assert AGIBridge is not None
        assert get_agi_bridge is not None
        assert start_agi_bridge is not None
        assert stop_agi_bridge is not None

    async def test_get_agi_bridge_singleton(self):
        """Test that get_agi_bridge returns the same instance."""
        bridge1 = await get_agi_bridge()
        bridge2 = await get_agi_bridge()
        assert bridge1 is bridge2

    async def test_agi_event_mapping_get_agi_event_type(self):
        """Test AGI event type mapping."""
        # Context events
        assert AGIEventMapping.get_agi_event_type("app_launched") == "CONTEXT_CHANGED"
        assert AGIEventMapping.get_agi_event_type("idle_start") == "CONTEXT_CHANGED"
        
        # Opportunity events
        assert AGIEventMapping.get_agi_event_type("notification_received") == "OPPORTUNITY_DETECTED"
        assert AGIEventMapping.get_agi_event_type("file_created") == "OPPORTUNITY_DETECTED"
        
        # Issue events
        assert AGIEventMapping.get_agi_event_type("permission_denied") == "ISSUE_DETECTED"
        assert AGIEventMapping.get_agi_event_type("app_crashed") == "ISSUE_DETECTED"
        
        # User action events
        assert AGIEventMapping.get_agi_event_type("notification_clicked") == "USER_ACTION"
        assert AGIEventMapping.get_agi_event_type("notification_dismissed") == "USER_ACTION"
        
        # Default case
        assert AGIEventMapping.get_agi_event_type("unknown_event") == "SYSTEM_STATUS"

    async def test_agi_event_mapping_get_agi_priority(self):
        """Test AGI event priority mapping."""
        # Priority mappings
        assert AGIEventMapping.get_agi_priority("debug") == "LOW"
        assert AGIEventMapping.get_agi_priority("low") == "LOW"
        assert AGIEventMapping.get_agi_priority("normal") == "MEDIUM"
        assert AGIEventMapping.get_agi_priority("high") == "HIGH"
        assert AGIEventMapping.get_agi_priority("critical") == "CRITICAL"
        
        # Default case
        assert AGIEventMapping.get_agi_priority("unknown") == "MEDIUM"

    async def test_agi_bridge_config_defaults(self):
        """Test AGIBridgeConfig default values."""
        config = AGIBridgeConfig()
        assert config.bridge_all_events is True
        assert config.min_priority_to_bridge == "low"
        assert config.enable_voice_feedback is True
        assert config.voice_for_important_events is True
        assert config.enable_action_requests is True
        assert config.auto_approve_safe_actions is True
        assert config.send_context_to_uae is True
        assert config.send_events_to_cai is True
        assert config.event_debounce_seconds == 0.5

    async def test_bridge_stats_defaults(self):
        """Test BridgeStats default values."""
        stats = BridgeStats()
        assert stats.started_at is None
        assert stats.events_sent_to_agi == 0
        assert stats.events_received_from_agi == 0
        assert stats.actions_requested == 0
        assert stats.actions_completed == 0
        assert stats.voice_announcements == 0

    async def test_agi_bridge_init(self):
        """Test AGIBridge initialization."""
        config = AGIBridgeConfig()
        bridge = AGIBridge(config)
        
        assert bridge.config is config
        assert bridge._agi_coordinator is None
        assert bridge._event_stream is None
        assert bridge._voice is None
        assert bridge._macos_helper is None
        assert bridge._running is False
        assert bridge._stats is not None
        assert bridge._last_events == {}
        assert bridge._subscriptions == []

    async def test_agi_bridge_get_stats(self):
        """Test AGIBridge get_stats method."""
        bridge = AGIBridge()
        stats = bridge.get_stats()
        
        assert isinstance(stats, dict)
        assert 'started_at' in stats
        assert 'events_sent_to_agi' in stats
        assert 'events_received_from_agi' in stats
        assert 'actions_requested' in stats
        assert 'actions_completed' in stats
        assert 'voice_announcements' in stats
