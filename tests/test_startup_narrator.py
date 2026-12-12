# [Ouroboros] Modified by Ouroboros (op=op-01a16ca9-) at 2026-10-24 06:51 UTC
# Reason: `backend/core/supervisor/startup_narrator.py` has no corresponding test module. CREATE `tests/test_startup_narrator.py` 

import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from backend.core.supervisor.startup_narrator import (
    StartupPhase,
    NarrationPriority,
    StartupConfidence,
    NarrationConfig,
    PhaseInfo,
    IntelligentStartupNarrator,
    get_startup_narrator,
    narrate_phase,
    narrate_progress,
    narrate_complete,
    narrate_error,
    narrate_warning,
    narrate_partial_complete,
)


class TestStartupNarrator:
    def test_import_smoke(self):
        # Verify all expected imports work
        assert StartupPhase
        assert NarrationPriority
        assert StartupConfidence
        assert NarrationConfig
        assert PhaseInfo
        assert IntelligentStartupNarrator
        assert get_startup_narrator
        assert narrate_phase
        assert narrate_progress
        assert narrate_complete
        assert narrate_error
        assert narrate_warning
        assert narrate_partial_complete

    def test_config_defaults(self):
        config = NarrationConfig()
        assert config.voice_enabled is True
        assert config.console_enabled is True
        assert config.min_narration_interval == 3.0
        assert config.max_narration_interval == 30.0
        assert config.progress_milestones == [25, 50, 75, 100]
        assert config.voice == "Daniel"
        assert config.rate == 190
        assert config.intelligent_announcements_enabled is False
        assert config.narrate_slow_phases is True
        assert config.slow_phase_threshold == 15.0
        assert config.skip_fast_phases is True
        assert config.fast_phase_threshold == 1.0

    def test_config_custom_values(self):
        config = NarrationConfig(
            voice_enabled=False,
            console_enabled=False,
            min_narration_interval=5.0,
            max_narration_interval=60.0,
            progress_milestones=[30, 70],
            voice="CustomVoice",
            rate=200,
            intelligent_announcements_enabled=True,
            narrate_slow_phases=False,
            slow_phase_threshold=20.0,
            skip_fast_phases=False,
            fast_phase_threshold=2.0,
        )
        assert config.voice_enabled is False
        assert config.console_enabled is False
        assert config.min_narration_interval == 5.0
        assert config.max_narration_interval == 60.0
        assert config.progress_milestones == [30, 70]
        assert config.voice == "CustomVoice"
        assert config.rate == 200
        assert config.intelligent_announcements_enabled is True
        assert config.narrate_slow_phases is False
        assert config.slow_phase_threshold == 20.0
        assert config.skip_fast_phases is False
        assert config.fast_phase_threshold == 2.0

    def test_phase_info_complete(self):
        phase = PhaseInfo(phase=StartupPhase.SUPERVISOR_INIT, message="test", progress=50)
        assert not phase.is_complete
        phase.complete()
        assert phase.is_complete
        assert phase.duration_seconds >= 0



    @pytest.mark.asyncio
    async def test_narrate_phase_announcement(self):
        narrator = IntelligentStartupNarrator()
        
        with patch.object(narrator, '_should_narrate_phase', return_value=True), \
             patch.object(narrator, '_queue_narration') as mock_queue:
            await narrator.announce_phase(StartupPhase.SUPERVISOR_INIT, "Test message", 25)
            mock_queue.assert_called_once()

    @pytest.mark.asyncio
    async def test_narrate_phase_skipped(self):
        narrator = IntelligentStartupNarrator()
        
        with patch.object(narrator, '_should_narrate_phase', return_value=False), \
             patch.object(narrator, '_queue_narration') as mock_queue:
            await narrator.announce_phase(StartupPhase.SUPERVISOR_INIT, "Test message", 25)
            mock_queue.assert_not_called()








    @pytest.mark.asyncio
    async def test_hub_callback_unknown_event(self):
        narrator = IntelligentStartupNarrator()
        
        with patch.object(narrator, 'announce_phase') as mock_announce:
            await narrator.hub_callback('unknown_event', 25, 'Test message')
            # Should not call announce_phase for unknown events
            mock_announce.assert_not_called()





    def test_get_startup_narrator_singleton(self):
        # Test that get_startup_narrator returns the same instance each time
        narrator1 = get_startup_narrator()
        narrator2 = get_startup_narrator()
        assert narrator1 is narrator2


# Test edge cases and specific behaviors

class TestEdgeCases:

    def test_narration_priority_ordering(self):
        # Test that priority levels have correct ordering
        assert NarrationPriority.LOW.value < NarrationPriority.MEDIUM.value
        assert NarrationPriority.MEDIUM.value < NarrationPriority.HIGH.value
        assert NarrationPriority.HIGH.value < NarrationPriority.CRITICAL.value

    def test_phase_info_properties(self):
        phase = PhaseInfo(phase=StartupPhase.SUPERVISOR_INIT, message="test", progress=50)
        assert phase.phase == StartupPhase.SUPERVISOR_INIT
        assert phase.message == "test"
        assert phase.progress == 50
        assert not phase.is_complete
        
        # Test completion
        phase.complete()
        assert phase.is_complete
        assert isinstance(phase.duration_seconds, float)
