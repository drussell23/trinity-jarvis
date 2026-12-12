# [Ouroboros] Modified by Ouroboros (op=op-01a16a72-) at 2026-10-23 20:30 UTC
# Reason: `backend/core/ouroboros/consciousness/unified_awareness.py` has no corresponding test module. CREATE `tests/test_unified

from __future__ import annotations
import asyncio
import time
import pytest
from unittest.mock import MagicMock, patch
from backend.core.ouroboros.consciousness.unified_awareness import (
    AwarenessLevel,
    UnifiedAwarenessState,
    AwarenessJournalEntry,
    OperationAwareness,
    UnifiedAwarenessEngine,
)


async def test_start_stop_idempotent():
    """Test that start() and stop() are idempotent."""
    mock_cai = MagicMock()
    mock_sai = MagicMock()
    mock_health_cortex = MagicMock()
    mock_memory_engine = MagicMock()
    mock_dream_engine = MagicMock()
    mock_prophecy_engine = MagicMock()
    mock_config = MagicMock()
    mock_comm = MagicMock()
    
    uae = UnifiedAwarenessEngine(
        cai=mock_cai,
        sai=mock_sai,
        health_cortex=mock_health_cortex,
        memory_engine=mock_memory_engine,
        dream_engine=mock_dream_engine,
        prophecy_engine=mock_prophecy_engine,
        config=mock_config,
        comm=mock_comm
    )
    
    # Start twice
    await uae.start()
    await uae.start()  # Should be no-op
    assert uae._running is True
    
    # Stop twice
    await uae.stop()
    await uae.stop()  # Should be no-op
    assert uae._running is False


async def test_get_unified_state_basic():
    """Test basic get_unified_state functionality."""
    mock_cai = MagicMock()
    mock_sai = MagicMock()
    mock_health_cortex = MagicMock()
    mock_memory_engine = MagicMock()
    mock_dream_engine = MagicMock()
    mock_prophecy_engine = MagicMock()
    mock_config = MagicMock()
    mock_comm = MagicMock()
    
    uae = UnifiedAwarenessEngine(
        cai=mock_cai,
        sai=mock_sai,
        health_cortex=mock_health_cortex,
        memory_engine=mock_memory_engine,
        dream_engine=mock_dream_engine,
        prophecy_engine=mock_prophecy_engine,
        config=mock_config,
        comm=mock_comm
    )
    
    # Mock the internal methods that get_unified_state depends on
    with patch.object(uae, 'compute_unified_state', return_value=UnifiedAwarenessState(
        awareness_level=AwarenessLevel.DORMANT,
        contextual=None,
        situational=None,
        health_verdict='HEALTHY',
        active_predictions=0,
        memory_insights_available=0,
        dream_blueprints_available=0,
        composite_confidence=0.0,
        risk_posture='NORMAL',
        awareness_summary='Test summary',
        timestamp=time.time()
    )):
        state = uae.get_unified_state()
        assert isinstance(state, UnifiedAwarenessState)
        assert state.awareness_level == AwarenessLevel.DORMANT
        assert state.health_verdict == 'HEALTHY'
        assert state.composite_confidence == 0.0












async def test_format_for_voice():
    """Test format_for_voice functionality."""
    mock_cai = MagicMock()
    mock_sai = MagicMock()
    mock_health_cortex = MagicMock()
    mock_memory_engine = MagicMock()
    mock_dream_engine = MagicMock()
    mock_prophecy_engine = MagicMock()
    mock_config = MagicMock()
    mock_comm = MagicMock()
    
    uae = UnifiedAwarenessEngine(
        cai=mock_cai,
        sai=mock_sai,
        health_cortex=mock_health_cortex,
        memory_engine=mock_memory_engine,
        dream_engine=mock_dream_engine,
        prophecy_engine=mock_prophecy_engine,
        config=mock_config,
        comm=mock_comm
    )
    
    mock_awareness = OperationAwareness(
        target_files=('mod.py',),
        goal='Test operation',
        context_assessment=None,
        situation_assessment=None,
        unified_risk_level='LOW',
        unified_confidence=0.8,
        suggested_provider_tier='tier1',
        suggested_thinking_budget='standard',
        awareness_prompt_injection='Test prompt injection',
        timestamp=time.time()
    )
    
    formatted = uae.format_for_voice(mock_awareness)
    assert isinstance(formatted, str)


def test_import_smoke_test():
    """Verify that the module can be imported without errors."""
    assert UnifiedAwarenessEngine is not None
    assert AwarenessLevel is not None
    assert UnifiedAwarenessState is not None
    assert AwarenessJournalEntry is not None
    assert OperationAwareness is not None