# [Ouroboros] Modified by Ouroboros (op=op-01a16a6a-) at 2026-10-23 20:21 UTC
# Reason: `backend/core/ouroboros/consciousness/situational_awareness.py` has no corresponding test module. CREATE `tests/test_sit

from __future__ import annotations
import asyncio
import time
import pytest
from unittest.mock import MagicMock, patch
from backend.core.ouroboros.consciousness.situational_awareness import (
    SituationalAwarenessEngine,
    TemporalPattern,
    CausalChain,
    SituationalState,
    SituationAssessment,
)


def test_import_smoke_test():
    """Verify that the module can be imported without errors."""
    assert SituationalAwarenessEngine is not None
    assert TemporalPattern is not None
    assert CausalChain is not None
    assert SituationalState is not None
    assert SituationAssessment is not None


async def test_start_stop_idempotent():
    """Test that start() and stop() are idempotent."""
    mock_cortex = MagicMock()
    mock_memory = MagicMock()
    mock_prophecy = MagicMock()
    mock_config = MagicMock()
    
    sae = SituationalAwarenessEngine(
        health_cortex=mock_cortex,
        memory_engine=mock_memory,
        prophecy_engine=mock_prophecy,
        config=mock_config
    )
    
    # Start twice
    await sae.start()
    await sae.start()  # Should be no-op
    assert sae._running is True
    
    # Stop twice
    await sae.stop()
    await sae.stop()  # Should be no-op
    assert sae._running is False


async def test_get_state_basic():
    """Test basic get_state functionality."""
    mock_cortex = MagicMock()
    mock_memory = MagicMock()
    mock_prophecy = MagicMock()
    mock_config = MagicMock()
    
    sae = SituationalAwarenessEngine(
        health_cortex=mock_cortex,
        memory_engine=mock_memory,
        prophecy_engine=mock_prophecy,
        config=mock_config
    )
    
    # Mock the internal methods that get_state depends on
    with patch.object(sae, '_derive_system_load', return_value='normal'), \
         patch.object(sae, '_derive_activity_level', return_value='quiet'), \
         patch.object(sae, '_derive_temporal_risks', return_value=[]), \
         patch.object(sae, '_derive_environmental_flags', return_value=[]), \
         patch.object(sae, '_compute_posture', return_value=('NORMAL', 'Test reason')):
        
        state = sae.get_state()
        assert isinstance(state, SituationalState)
        assert state.time_of_day in ['morning', 'afternoon', 'evening', 'night', 'late_night']
        assert state.day_type in ['weekday', 'weekend']
        assert state.system_load == 'normal'
        assert state.recent_activity_level == 'quiet'
        assert isinstance(state.active_causal_chains, tuple)
        assert isinstance(state.temporal_risk_factors, tuple)
        assert isinstance(state.environmental_flags, tuple)
        assert state.recommended_posture in ['AGGRESSIVE', 'NORMAL', 'CAUTIOUS', 'DEFENSIVE']


async def test_assess_situation_basic():
    """Test basic assess_situation functionality."""
    mock_cortex = MagicMock()
    mock_memory = MagicMock()
    mock_prophecy = MagicMock()
    mock_config = MagicMock()
    
    sae = SituationalAwarenessEngine(
        health_cortex=mock_cortex,
        memory_engine=mock_memory,
        prophecy_engine=mock_prophecy,
        config=mock_config
    )
    
    # Mock the internal methods that assess_situation depends on
    with patch.object(sae, 'get_state', return_value=MagicMock(
        temporal_risk_factors=[],
        recommended_posture='NORMAL'
    )), patch.object(sae, '_build_timing_advice', return_value='Good timing'), \
         patch.object(sae, '_compute_assessment_confidence', return_value=0.8):
        
        assessment = sae.assess_situation(
            target_files=('file1.py', 'file2.py'),
            goal='Update dependencies'
        )
        
        assert isinstance(assessment, SituationAssessment)
        assert assessment.target_files == ('file1.py', 'file2.py')
        assert 'Good timing' in assessment.timing_advice
        assert assessment.posture == 'NORMAL'
        assert assessment.confidence == 0.8


async def test_record_operation_start_end():
    """Test recording operation start and end."""
    mock_cortex = MagicMock()
    mock_memory = MagicMock()
    mock_prophecy = MagicMock()
    mock_config = MagicMock()
    
    sae = SituationalAwarenessEngine(
        health_cortex=mock_cortex,
        memory_engine=mock_memory,
        prophecy_engine=mock_prophecy,
        config=mock_config
    )
    
    op_id = 'test-op-123'
    target_files = ('mod.py',)
    
    # Record start
    sae.record_operation_start(op_id, target_files)
    assert op_id in sae._operations
    assert sae._operations[op_id].target_files == target_files
    assert sae._operations[op_id].started_at is not None
    assert sae._operations[op_id].ended_at is None
    
    # Record end
    sae.record_operation_end(op_id, success=True, duration_s=10.0)
    assert sae._operations[op_id].ended_at is not None
    assert sae._operations[op_id].success is True
    assert sae._operations[op_id].duration_s == 10.0


async def test_record_causal_observation():
    """Test recording causal observations."""
    mock_cortex = MagicMock()
    mock_memory = MagicMock()
    mock_prophecy = MagicMock()
    mock_config = MagicMock()
    
    sae = SituationalAwarenessEngine(
        health_cortex=mock_cortex,
        memory_engine=mock_memory,
        prophecy_engine=mock_prophecy,
        config=mock_config
    )
    
    # Record first causal observation
    sae.record_causal_observation('trigger1', 'effect1')
    
    # Check that a chain was created
    assert len(sae._causal_chains) == 1
    chain = sae._causal_chains[0]
    assert chain.trigger == 'trigger1'
    assert chain.effects == ['effect1']
    assert chain.observed_count == 1
    
    # Record the same causal observation again
    sae.record_causal_observation('trigger1', 'effect2')
    
    # Check that the effect was added to existing chain
    assert len(sae._causal_chains) == 1  # Still one chain
    assert chain.effects == ['effect1', 'effect2']  # New effect added
    assert chain.observed_count == 2  # Count incremented


async def test_query_temporal_patterns():
    """Test querying temporal patterns."""
    mock_cortex = MagicMock()
    mock_memory = MagicMock()
    mock_prophecy = MagicMock()
    mock_config = MagicMock()
    
    sae = SituationalAwarenessEngine(
        health_cortex=mock_cortex,
        memory_engine=mock_memory,
        prophecy_engine=mock_prophecy,
        config=mock_config
    )
    
    # Add a pattern
    pattern = TemporalPattern(
        pattern_id='test-pattern-123',
        pattern_type='time_of_day',
        description='Test pattern',
        evidence=['event1'],
        confidence=0.9,
        first_seen=time.time() - 3600,  # 1 hour ago
        last_seen=time.time(),
        occurrence_count=5
    )
    
    sae._temporal_patterns.append(pattern)
    
    # Query patterns
    patterns = sae.query_temporal_patterns(time_range_hours=2)
    assert len(patterns) == 1
    assert patterns[0] is pattern


async def test_format_for_prompt():
    """Test formatting assessment for prompt."""
    mock_cortex = MagicMock()
    mock_memory = MagicMock()
    mock_prophecy = MagicMock()
    mock_config = MagicMock()
    
    sae = SituationalAwarenessEngine(
        health_cortex=mock_cortex,
        memory_engine=mock_memory,
        prophecy_engine=mock_prophecy,
        config=mock_config
    )
    
    assessment = SituationAssessment(
        target_files=('file1.py',),
        timing_advice='Good time',
        risk_modifiers=('risk1', 'risk2'),
        posture='NORMAL',
        active_chains=(),
        confidence=0.75
    )
    
    formatted = sae.format_for_prompt(assessment)
    assert isinstance(formatted, str)
    assert len(formatted) > 0
