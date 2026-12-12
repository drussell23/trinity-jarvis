# [Ouroboros] Modified by Ouroboros (op=op-01a16ccf-) at 2026-10-24 07:31 UTC
# Reason: `backend/core/supervisor/orchestrator_narrator_bridge.py` has no corresponding test module. CREATE `tests/test_orchestra

import asyncio
import logging
import os
import time
from unittest.mock import AsyncMock, MagicMock, patch

from backend.core.supervisor.orchestrator_narrator_bridge import (
    AnnouncementPriority,
    BridgeConfig,
    EventBus,
    OrchestratorEvent,
    OrchestratorEventData,
    OrchestratorNarratorBridge,
    get_orchestrator_narrator_bridge,
    emit_orchestrator_event,
)


class TestOrchestratorNarratorBridge:
    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert OrchestratorNarratorBridge is not None
        assert EventBus is not None
        assert BridgeConfig is not None
        assert OrchestratorEvent is not None
        assert OrchestratorEventData is not None
        assert AnnouncementPriority is not None

    def test_bridge_config_defaults(self):
        """Test default values in BridgeConfig."""
        config = BridgeConfig()
        assert config.enabled is True
        assert config.voice_announcements is True
        assert config.console_logging is True
        assert config.min_announcement_interval == 2.0
        assert config.debounce_window == 0.5
        assert config.min_voice_priority == AnnouncementPriority.MEDIUM
        assert config.max_event_history == 100
        assert config.deduplication_window == 30.0

    def test_bridge_config_from_env(self):
        """Test BridgeConfig creation from environment variables."""
        with patch.dict('os.environ', {
            'ORCHESTRATOR_NARRATOR_BRIDGE_ENABLED': 'false',
            'BRIDGE_VOICE_ANNOUNCEMENTS': 'false',
            'BRIDGE_CONSOLE_LOGGING': 'false',
            'BRIDGE_MIN_ANNOUNCEMENT_INTERVAL': '5.0',
            'BRIDGE_DEBOUNCE_WINDOW': '1.0',
        }):
            config = BridgeConfig()
            assert config.enabled is False
            assert config.voice_announcements is False
            assert config.console_logging is False
            assert config.min_announcement_interval == 5.0
            assert config.debounce_window == 1.0







    def test_event_bus_subscribe_specific(self):
        """Test EventBus subscribe to specific event."""
        event_bus = EventBus()
        
        # Mock handler
        mock_handler = AsyncMock()
        
        # Subscribe to specific event
        unsubscribe = asyncio.run(event_bus.subscribe(OrchestratorEvent.STARTUP_BEGIN, mock_handler))
        
        # Publish matching event
        event_data = OrchestratorEventData(
            event=OrchestratorEvent.STARTUP_BEGIN,
            service_name="test_service",
        )
        asyncio.run(event_bus.publish(event_data))
        
        # Handler should have been called
        mock_handler.assert_called_once_with(event_data)
        
        # Publish non-matching event - handler should not be called
        event_data2 = OrchestratorEventData(
            event=OrchestratorEvent.STARTUP_COMPLETE,
            service_name="test_service",
        )
        asyncio.run(event_bus.publish(event_data2))
        assert mock_handler.call_count == 1  # Should still be 1

    def test_emit_orchestrator_event_convenience(self):
        """Test convenience function emit_orchestrator_event."""
        with patch('backend.core.supervisor.orchestrator_narrator_bridge.get_orchestrator_narrator_bridge', new_callable=AsyncMock) as mock_get_bridge:
            mock_bridge = AsyncMock()
            mock_get_bridge.return_value = mock_bridge
            
            # Call convenience function
            asyncio.run(emit_orchestrator_event(
                OrchestratorEvent.SERVICE_SPAWNING,
                service_name="test_service",
                priority=AnnouncementPriority.HIGH
            ))
            
            # Should have called emit on the bridge
            mock_bridge.emit.assert_called_once()

    def test_bridge_with_custom_config(self):
        """Test bridge with custom configuration."""
        config = BridgeConfig(
            enabled=True,
            voice_announcements=False,
            console_logging=True,
            min_announcement_interval=1.0,
            debounce_window=0.2,
            min_voice_priority=AnnouncementPriority.HIGH
        )
        bridge = OrchestratorNarratorBridge(config=config)
        assert bridge.config.enabled is True
        assert bridge.config.voice_announcements is False
        assert bridge.config.console_logging is True
        assert bridge.config.min_announcement_interval == 1.0
        assert bridge.config.debounce_window == 0.2
        assert bridge.config.min_voice_priority == AnnouncementPriority.HIGH
