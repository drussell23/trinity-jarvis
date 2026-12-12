# [Ouroboros] Modified by Ouroboros (op=op-01a16e11-) at 2026-10-24 13:22 UTC
# Reason: `backend/vision/adaptive_learning_system.py` has no corresponding test module. CREATE `tests/test_adaptive_learning_syst

from __future__ import annotations
import asyncio
import json
import logging
import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from backend.vision.adaptive_learning_system import (
    AdaptiveLearningSystem,
    FeedbackRecord,
    get_learning_system,
)
from backend.vision.intelligent_query_classifier import QueryIntent, ClassificationResult

class TestFeedbackRecord:
    def test_to_dict(self):
        record = FeedbackRecord(
            query="test query",
            classified_intent="METADATA_ONLY",
            actual_intent="VISUAL_ANALYSIS",
            confidence=0.8,
            reasoning="test reason",
            user_satisfied=True,
            response_latency_ms=100.0,
            timestamp=datetime.now(),
            context={"key": "value"}
        )
        data = record.to_dict()
        assert data["query"] == "test query"
        assert data["classified_intent"] == "METADATA_ONLY"
        assert data["actual_intent"] == "VISUAL_ANALYSIS"
        assert data["confidence"] == 0.8
        assert data["reasoning"] == "test reason"
        assert data["user_satisfied"] is True
        assert data["response_latency_ms"] == 100.0
        assert isinstance(data["timestamp"], str)
        assert data["context"] == '{"key": "value"}'

    def test_from_dict(self):
        timestamp = datetime.now()
        data = {
            "query": "test query",
            "classified_intent": "METADATA_ONLY",
            "actual_intent": "VISUAL_ANALYSIS",
            "confidence": 0.8,
            "reasoning": "test reason",
            "user_satisfied": True,
            "response_latency_ms": 100.0,
            "timestamp": timestamp.isoformat(),
            "context": '{"key": "value"}'
        }
        record = FeedbackRecord.from_dict(data)
        assert record.query == "test query"
        assert record.classified_intent == "METADATA_ONLY"
        assert record.actual_intent == "VISUAL_ANALYSIS"
        assert record.confidence == 0.8
        assert record.reasoning == "test reason"
        assert record.user_satisfied is True
        assert record.response_latency_ms == 100.0
        assert record.timestamp == timestamp
        assert record.context == {"key": "value"}

class TestAdaptiveLearningSystem:
    def test_import_smoke(self):
        """Ensure the module imports without errors."""
        assert AdaptiveLearningSystem is not None
        assert FeedbackRecord is not None
        assert get_learning_system is not None

    @pytest.mark.asyncio
    async def test_initialization_with_custom_db_path(self):
        """Test initialization with a custom database path."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test.db")
            manager = AdaptiveLearningSystem(db_path=db_path)
            assert manager is not None
            assert manager.db_path == db_path

    @pytest.mark.asyncio
    async def test_initialization_with_default_db_path(self):
        """Test initialization with default database path."""
        # The default is under the data folder StateDirs resolves -- which
        # tests/conftest.py points at a per-test folder, so nothing real is made.
        from backend.core.state_dirs import get as state_dirs

        manager = AdaptiveLearningSystem()
        assert manager is not None
        assert manager.db_path == str(state_dirs().data_dir / "vision" / "classification_feedback.db")

    @pytest.mark.asyncio
    async def test_record_classification(self):
        """Test recording a classification."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test.db")
            manager = AdaptiveLearningSystem(db_path=db_path)
            
            result = ClassificationResult(
                intent=QueryIntent.METADATA_ONLY,
                confidence=0.9,
                reasoning="test reason",
                features={}
            )
            await manager.record_classification("test query", result)
            assert len(manager._recent_classifications) == 1
            assert len(manager._query_history) == 1


    @pytest.mark.asyncio
    async def test_detect_implicit_feedback_accepted(self):
        """Test detecting implicit feedback for accepted query."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test.db")
            manager = AdaptiveLearningSystem(db_path=db_path)
            
            actual_intent = await manager.detect_implicit_feedback(
                query="test query",
                classified_intent=QueryIntent.METADATA_ONLY,
                user_action="accepted",
                response_latency_ms=100.0
            )
            assert actual_intent is None  # No intent inferred for accepted feedback

    @pytest.mark.asyncio
    async def test_detect_implicit_feedback_retry(self):
        """Test detecting implicit feedback for retry action."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test.db")
            manager = AdaptiveLearningSystem(db_path=db_path)
            
            actual_intent = await manager.detect_implicit_feedback(
                query="test query",
                classified_intent=QueryIntent.METADATA_ONLY,
                user_action="retry",
                response_latency_ms=100.0
            )
            # Should infer that user wanted visual analysis after retrying METADATA_ONLY
            assert actual_intent == QueryIntent.VISUAL_ANALYSIS


    @pytest.mark.asyncio
    async def test_get_learned_patterns(self):
        """Test getting learned patterns."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test.db")
            manager = AdaptiveLearningSystem(db_path=db_path)
            
            # Initially should return empty list
            patterns = await manager.get_learned_patterns()
            assert isinstance(patterns, list)
            assert len(patterns) == 0

    @pytest.mark.asyncio
    async def test_get_accuracy_report(self):
        """Test getting accuracy report."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test.db")
            manager = AdaptiveLearningSystem(db_path=db_path)
            
            report = manager.get_accuracy_report()
            assert isinstance(report, dict)
            assert "overall_accuracy" in report
            assert "recent_accuracy" in report
            assert "total_queries" in report

    @pytest.mark.asyncio
    async def test_get_learning_system_singleton(self):
        """Test that get_learning_system returns the same instance."""
        system1 = get_learning_system()
        system2 = get_learning_system()
        assert system1 is system2
