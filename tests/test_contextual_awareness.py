# [Ouroboros] Modified by Ouroboros (op=op-01a16a9e-) at 2026-10-23 21:17 UTC
# Reason: `backend/core/ouroboros/consciousness/contextual_awareness.py` has no corresponding test module. CREATE `tests/test_cont

from __future__ import annotations
import asyncio
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from unittest.mock import MagicMock, patch

from backend.core.ouroboros.consciousness.contextual_awareness import (
    ContextualAwarenessEngine,
    ContextualInsight,
    ContextAssessment,
    ContextualAwarenessState,
)


@pytest.fixture
def mock_engines():
    memory = MagicMock()
    prophecy = MagicMock()
    cortex = MagicMock()
    config = MagicMock()
    return memory, prophecy, cortex, config


@pytest.fixture
def cai_engine(mock_engines):
    memory, prophecy, cortex, config = mock_engines
    return ContextualAwarenessEngine(
        memory_engine=memory,
        prophecy_engine=prophecy,
        health_cortex=cortex,
        config=config,
    )


class TestContextualAwareness:
    def test_import_smoke(self):
        # Verify the module imports without error
        assert ContextualAwarenessEngine is not None
        assert ContextualInsight is not None
        assert ContextAssessment is not None
        assert ContextualAwarenessState is not None

    @pytest.mark.asyncio
    async def test_start_stop_idempotent(self, cai_engine):
        # Test that start() and stop() are idempotent
        await cai_engine.start()
        await cai_engine.start()  # Second call should be no-op
        assert cai_engine._running is True
        
        await cai_engine.stop()
        await cai_engine.stop()  # Second call should be no-op
        assert cai_engine._running is False

    @pytest.mark.asyncio
    async def test_start_loads_from_disk_if_persists(self, mock_engines):
        memory, prophecy, cortex, config = mock_engines
        with patch("backend.core.ouroboros.consciousness.contextual_awareness.Path") as mock_path:
            mock_file = MagicMock()
            mock_file.exists.return_value = True
            mock_path.return_value = mock_file
            
            # Mock _load_from_disk to track if it was called
            with patch.object(ContextualAwarenessEngine, '_load_from_disk') as mock_load:
                engine = ContextualAwarenessEngine(
                    memory_engine=memory,
                    prophecy_engine=prophecy,
                    health_cortex=cortex,
                    config=config,
                )
                await engine.start()
                
                # Verify that _load_from_disk was called
                mock_load.assert_called_once()
                
    def test_get_state(self, cai_engine):
        # Test basic state snapshot functionality
        state = cai_engine.get_state()
        assert isinstance(state, ContextualAwarenessState)
        assert hasattr(state, 'active_operations')
        assert hasattr(state, 'codebase_hotspots')
        assert hasattr(state, 'dependency_clusters')
        assert hasattr(state, 'recent_patterns')
        assert hasattr(state, 'drift_warnings')
        assert hasattr(state, 'overall_context_health')
        assert hasattr(state, 'timestamp')

    @pytest.mark.asyncio
    async def test_assess_context_empty(self, cai_engine):
        # Test assessment with no target files or insights
        assessment = await cai_engine.assess_context((), "test goal")
        assert isinstance(assessment, ContextAssessment)
        assert assessment.target_files == ()
        assert assessment.relevant_insights == []
        assert assessment.risk_factors == []
        assert assessment.suggested_context_files == []
        assert assessment.confidence == 0.5  # Default

    def test_record_insight(self, cai_engine):
        # Test insight creation with valid parameters
        insight = cai_engine.record_insight(
            category="codebase_pattern",
            subject="test subject",
            content="test content",
            evidence_files=("/path/to/file.py",),
            confidence=0.8
        )
        
        assert isinstance(insight, ContextualInsight)
        assert insight.category == "codebase_pattern"
        assert insight.subject == "test subject"
        assert insight.content == "test content"
        assert insight.evidence_files == ("/path/to/file.py",)
        assert insight.confidence == 0.8
        
        # If not raising, make sure it's clamped to default

    def test_validate_insight(self, cai_engine):
        # Test validating a non-existent insight
        result = cai_engine.validate_insight("nonexistent_id")
        assert result is False

    @pytest.mark.asyncio
    async def test_assess_context_with_files(self, cai_engine):
        # Test assessment with target files and mock data
        # Setup mock engine responses
        cai_engine._memory.get_file_reputation.return_value = None
        cai_engine._prophecy.get_risk_scores.return_value = {}
        
        # This should not raise any exceptions
        assessment = await cai_engine.assess_context(("/test/file.py",), "test goal")
        assert isinstance(assessment, ContextAssessment)

    def test_query_insights_empty(self, cai_engine):
        # Test querying when no insights exist
        results = cai_engine.query_insights("test")
        assert isinstance(results, list)
        assert len(results) == 0

    def test_classify_complexity_edge_cases(self, cai_engine):
        # Test the _classify_complexity function with various inputs
        # These tests are based on the thresholds defined in the module
        
        # Test "CLEAR" threshold
        result = cai_engine._classify_complexity(0)
        assert result == "CLEAR"
        
        result = cai_engine._classify_complexity(4)
        assert result == "CLEAR"
        
        # Test "COMPLEX" threshold
        result = cai_engine._classify_complexity(5)
        assert result == "COMPLEX"
        
        result = cai_engine._classify_complexity(9)
        assert result == "COMPLEX"
        
        # Test "TANGLED" threshold
        result = cai_engine._classify_complexity(10)
        assert result == "TANGLED"
        
        result = cai_engine._classify_complexity(19)
        assert result == "TANGLED"
        
        # Test "CRITICAL" threshold
        result = cai_engine._classify_complexity(20)
        assert result == "CRITICAL"
        
        result = cai_engine._classify_complexity(100)
        assert result == "CRITICAL"
