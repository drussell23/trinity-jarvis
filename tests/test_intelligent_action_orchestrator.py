# [Ouroboros] Modified by Ouroboros (op=op-01a168cd-) at 2026-10-23 12:49 UTC
# Reason: `backend/agi_os/intelligent_action_orchestrator.py` has no corresponding test module. CREATE `tests/test_intelligent_act

import asyncio
import time
from unittest.mock import AsyncMock, patch, MagicMock
from backend.agi_os.intelligent_action_orchestrator import (
    OrchestratorState,
    DetectedIssue,
    ProposedAction,
    IntelligentActionOrchestrator,
    get_action_orchestrator,
    start_action_orchestrator,
    stop_action_orchestrator,
)

class TestIntelligentActionOrchestrator:


    def test_init_defaults(self):
        """Test that orchestrator initializes with default values."""
        orchestrator = IntelligentActionOrchestrator()
        assert orchestrator._state == OrchestratorState.STOPPED
        assert not orchestrator._paused
        assert orchestrator._pending_issues == {}
        assert orchestrator._pending_actions == {}
        assert orchestrator._executing_actions == set()
        assert orchestrator._subscription_ids == set()
        assert orchestrator._proactive_situation_cooldowns == {}
        assert orchestrator._proactive_goal_fingerprints == {}


    async def test_start_stop(self):
        """Test starting and stopping the orchestrator."""
        orchestrator = IntelligentActionOrchestrator()
        
        with patch('backend.agi_os.intelligent_action_orchestrator.IntelligentActionOrchestrator._init_components') as mock_init:
            mock_init.return_value = asyncio.sleep(0.01)  # Mock async init
            with patch('backend.agi_os.intelligent_action_orchestrator.IntelligentActionOrchestrator._setup_event_handlers'):
                with patch('backend.agi_os.intelligent_action_orchestrator.IntelligentActionOrchestrator._teardown_event_handlers'):
                    # Start orchestrator
                    await orchestrator.start()
                    assert orchestrator._state == OrchestratorState.RUNNING
                    
                    # Stop orchestrator
                    await orchestrator.stop()
                    assert orchestrator._state == OrchestratorState.STOPPED

    async def test_pause_resume(self):
        """Test pausing and resuming the orchestrator."""
        orchestrator = IntelligentActionOrchestrator()
        
        # Test pause
        orchestrator.pause()
        assert orchestrator._paused is True
        
        # Test resume
        orchestrator.resume()
        assert orchestrator._paused is False



    def test_get_stats(self):
        """Test getting statistics."""
        orchestrator = IntelligentActionOrchestrator()
        stats = orchestrator.get_stats()
        expected_keys = [
            'issues_detected', 'actions_proposed', 'actions_auto_executed',
            'actions_approved', 'actions_denied', 'actions_executed',
            'actions_failed', 'actions_rolled_back', 'proactive_cycles',
            'proactive_goals_generated', 'proactive_goals_suppressed',
            'proactive_errors', 'proactive_last_cycle_at', 'proactive_last_goal_at'
        ]
        for key in expected_keys:
            assert key in stats

