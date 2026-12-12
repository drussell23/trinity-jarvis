# [Ouroboros] Modified by Ouroboros (op=op-01a16d38-) at 2026-10-24 09:26 UTC
# Reason: `backend/examples/demo_feedback_and_safety.py` has no corresponding test module. CREATE `tests/test_demo_feedback_and_sa

import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from backend.examples.demo_feedback_and_safety import (
    demo_feedback_learning,
    demo_command_safety,
    demo_terminal_intelligence,
    demo_integrated_workflow,
    main,
)


@pytest.mark.asyncio
class TestDemoFeedbackAndSafety:
    async def test_import_smoke(self):
        """Test that demo module imports without errors."""
        # This test ensures all imports work correctly
        assert demo_feedback_learning is not None
        assert demo_command_safety is not None
        assert demo_terminal_intelligence is not None
        assert demo_integrated_workflow is not None
        assert main is not None



    async def test_demo_terminal_intelligence(self):
        """Test demo_terminal_intelligence function behavior."""
        # Mock the get_terminal_intelligence function
        with patch("backend.vision.handlers.terminal_command_intelligence.get_terminal_intelligence") as mock_intel_func:
            mock_intel = AsyncMock()
            mock_intel_func.return_value = mock_intel
            
            # Mock analyze_terminal_context method
            mock_intel.analyze_terminal_context = AsyncMock(return_value=type('MockContext', (), {
                'last_command': 'python app.py',
                'errors': ['ModuleNotFoundError: No module named requests'],
                'shell_type': 'bash'
            })())
            
            # Mock suggest_fix_commands method
            mock_intel.suggest_fix_commands = AsyncMock(return_value=[
                type('MockSuggestion', (), {
                    'command': 'pip install requests',
                    'purpose': 'Install missing dependency',
                    'estimated_impact': 'Low',
                    'safety_tier': 'GREEN'
                })()
            ])
            
            # Mock format_suggestion_for_user method
            mock_intel.format_suggestion_for_user = AsyncMock(return_value="pip install requests\nEstimated impact: Low\nSafety tier: GREEN")
            
            # Mock classify_command method
            mock_intel.classify_command = AsyncMock(return_value={
                'tier_color': '✅',
                'tier': 'GREEN',
                'requires_confirmation': False
            })

            # Mock the asyncio.sleep to speed up the test
            with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
                await demo_terminal_intelligence()

            # Verify that methods were called correctly
            mock_intel.analyze_terminal_context.assert_called_once()
            mock_intel.suggest_fix_commands.assert_called_once()
            mock_intel.format_suggestion_for_user.assert_called()
            mock_intel.classify_command.assert_called()

