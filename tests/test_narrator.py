# [Ouroboros] Modified by Ouroboros (op=op-01a16e19-) at 2026-10-24 13:30 UTC
# Reason: `backend/core/supervisor/narrator.py` has no corresponding test module. CREATE `tests/test_narrator.py` containing focus

from __future__ import annotations
import asyncio
import logging
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from backend.core.supervisor.narrator import (
    NarratorVoice,
    NarratorEvent,
    NarratorConfig,
    NarrationContext,
    SupervisorNarrator,
    get_narrator,
    narrate,
)

class MockSupervisorNarrator(SupervisorNarrator):
    """Mock implementation to avoid actual voice orchestrator calls."""
    def __init__(self, config=None):
        super().__init__(config=config)
        # Override the speak method with a mock
        self.speak = AsyncMock()


def test_import_smoke_test():
    """Test that the module can be imported and basic classes are accessible."""
    from backend.core.supervisor.narrator import (
        NarratorVoice,
        NarratorEvent,
        NarratorConfig,
        NarrationContext,
        SupervisorNarrator,
        get_narrator,
        narrate,
    )

    # Test that we can create instances of the dataclasses
    config = NarratorConfig()
    assert config is not None

    context = NarrationContext()
    assert context is not None

    # Test that we can instantiate the narrator
    narrator = SupervisorNarrator(config=config)
    assert narrator is not None








@pytest.mark.asyncio
async def test_narrate_zero_touch_update_disabled_config():
    """Test narrate_zero_touch_update when config is disabled."""
    config = NarratorConfig()
    config.zero_touch_verbose = False
    narrator = MockSupervisorNarrator(config=config)
    
    # Should not call speak
    await narrator.narrate_zero_touch_update("security")
    narrator.speak.assert_not_awaited()


@pytest.mark.asyncio
async def test_narrate_zero_touch_validation_disabled_config():
    """Test narrate_zero_touch_validation when config is disabled."""
    config = NarratorConfig()
    config.zero_touch_verbose = False
    narrator = MockSupervisorNarrator(config=config)
    
    # Should not call speak
    await narrator.narrate_zero_touch_validation(10)
    narrator.speak.assert_not_awaited()


@pytest.mark.asyncio
async def test_narrate_zero_touch_blocked_disabled_config():
    """Test narrate_zero_touch_blocked when config is disabled."""
    config = NarratorConfig()
    config.zero_touch_verbose = False
    narrator = MockSupervisorNarrator(config=config)
    
    # Should not call speak
    await narrator.narrate_zero_touch_blocked("reason")
    narrator.speak.assert_not_awaited()


@pytest.mark.asyncio
async def test_narrate_zero_touch_complete_disabled_config():
    """Test narrate_zero_touch_complete when config is disabled."""
    config = NarratorConfig()
    config.zero_touch_verbose = False
    narrator = MockSupervisorNarrator(config=config)
    
    # Should not call speak
    await narrator.narrate_zero_touch_complete(True)
    narrator.speak.assert_not_awaited()


@pytest.mark.asyncio
async def test_narrate_dms_status_disabled_config():
    """Test narrate_dms_status when config is disabled."""
    config = NarratorConfig()
    config.dms_verbose = False
    narrator = MockSupervisorNarrator(config=config)
    
    # Should not call speak
    await narrator.narrate_dms_status("monitoring")
    narrator.speak.assert_not_awaited()


@pytest.mark.asyncio
async def test_narrate_dms_status_skip_heartbeat_ok():
    """Test narrate_dms_status when skipping heartbeat_ok with skip_heartbeat_ok enabled."""
    config = NarratorConfig()
    config.skip_heartbeat_ok = True
    narrator = MockSupervisorNarrator(config=config)
    
    # Set up context to simulate consecutive successes
    narrator._context.consecutive_successes = 2
    
    # Should not call speak
    await narrator.narrate_dms_status("heartbeat_ok")
    narrator.speak.assert_not_awaited()


@pytest.mark.asyncio
async def test_narrate_prime_directive_violation_disabled_config():
    """Test narrate_prime_directive_violation when config is disabled."""
    config = NarratorConfig()
    config.prime_directives_verbose = False
    narrator = MockSupervisorNarrator(config=config)
    
    # Should not call speak
    await narrator.narrate_prime_directive_violation("protected_file")
    narrator.speak.assert_not_awaited()




@pytest.mark.asyncio
async def test_narrate_busy_state_skip_event():
    """Test narrate_busy_state when skipping event due to context."""
    config = NarratorConfig()
    narrator = MockSupervisorNarrator(config=config)
    
    # Add busy_detected to recent events
    narrator._context.recent_events.append("busy_detected")
    
    # Should not call speak
    await narrator.narrate_busy_state(True)
    narrator.speak.assert_not_awaited()




@pytest.mark.asyncio
async def test_get_narrator_singleton():
    """Test that get_narrator returns the same instance."""
    config = NarratorConfig()
    narrator1 = get_narrator(config)
    narrator2 = get_narrator(config)
    
    assert narrator1 is narrator2


