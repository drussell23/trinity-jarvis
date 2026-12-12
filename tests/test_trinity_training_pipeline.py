# [Ouroboros] Modified by Ouroboros (op=op-01a16925-) at 2026-10-23 14:25 UTC
# Reason: `backend/core/trinity_training_pipeline.py` has no corresponding test module. CREATE `tests/test_trinity_training_pipeli

"""
Trinity Training Pipeline Test Suite
===================================

Tests for the TrinityTrainingPipeline class and its public API.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.trinity_training_pipeline import (
    Experience,
    ExperienceType,
    FeedbackType,
    ModelStatus,
    PipelineConfig,
    PipelineStats,
    TrainingJob,
    TrainingJobStatus,
    TrinityTrainingPipeline,
)


class TestTrinityTrainingPipeline:
    """Tests for TrinityTrainingPipeline public API."""

    @pytest.mark.asyncio
    async def test_pipeline_creation_and_initialization(self):
        """Test that pipeline can be created and initialized."""
        # Mock the client initialization to avoid network calls
        with patch.object(
            TrinityTrainingPipeline, "_init_reactor_client"
        ), patch.object(
            TrinityTrainingPipeline, "_init_prime_client"
        ), patch.object(
            TrinityTrainingPipeline, "_connect_event_bus"
        ):
            pipeline = await TrinityTrainingPipeline.create()
            assert pipeline is not None
            assert pipeline._running is True

    @pytest.mark.asyncio
    async def test_capture_experience(self):
        """Test experience capture functionality."""
        with patch.object(
            TrinityTrainingPipeline, "_init_reactor_client"
        ), patch.object(
            TrinityTrainingPipeline, "_init_prime_client"
        ), patch.object(
            TrinityTrainingPipeline, "_connect_event_bus"
        ):
            pipeline = await TrinityTrainingPipeline.create()

            # Test basic experience capture
            exp_id = await pipeline.capture_experience(
                experience_type=ExperienceType.INFERENCE,
                input_data={"query": "hello"},
                output_data={"response": "hi"}
            )
            assert isinstance(exp_id, str)
            assert len(exp_id) > 0

            # Test with metadata and quality score
            exp_id2 = await pipeline.capture_experience(
                experience_type=ExperienceType.COMMAND,
                input_data={"command": "list files"},
                output_data={"files": ["a.txt", "b.txt"]},
                metadata={"user_id": "user123"},
                quality_score=0.8
            )
            assert isinstance(exp_id2, str)
            assert len(exp_id2) > 0

    @pytest.mark.asyncio
    async def test_add_feedback(self):
        """Test adding feedback to experiences."""
        with patch.object(
            TrinityTrainingPipeline, "_init_reactor_client"
        ), patch.object(
            TrinityTrainingPipeline, "_init_prime_client"
        ), patch.object(
            TrinityTrainingPipeline, "_connect_event_bus"
        ):
            pipeline = await TrinityTrainingPipeline.create()

            # Capture experience first
            exp_id = await pipeline.capture_experience(
                experience_type=ExperienceType.INFERENCE,
                input_data={"query": "hello"},
                output_data={"response": "hi"}
            )

            # Add feedback
            result = await pipeline.add_feedback(
                experience_id=exp_id,
                feedback=FeedbackType.POSITIVE
            )
            assert result is True


    @pytest.mark.asyncio
    async def test_deploy_model(self):
        """Test model deployment."""
        with patch.object(
            TrinityTrainingPipeline, "_init_reactor_client"
        ), patch.object(
            TrinityTrainingPipeline, "_init_prime_client"
        ), patch.object(
            TrinityTrainingPipeline, "_connect_event_bus"
        ):
            pipeline = await TrinityTrainingPipeline.create()

            # Mock prime client response
            mock_prime = MagicMock()
            mock_prime.deploy_model = AsyncMock(return_value={"success": True})
            pipeline._prime_client = mock_prime

            # Create a model version first
            version = MagicMock()
            version.version_id = "v123"
            version.model_path = "/tmp/model.pth"
            pipeline._model_versions["v123"] = version

            # Deploy model
            result = await pipeline.deploy_model("v123")
            assert result is True

    @pytest.mark.asyncio
    async def test_rollback_model(self):
        """Test model rollback functionality."""
        with patch.object(
            TrinityTrainingPipeline, "_init_reactor_client"
        ), patch.object(
            TrinityTrainingPipeline, "_init_prime_client"
        ), patch.object(
            TrinityTrainingPipeline, "_connect_event_bus"
        ):
            pipeline = await TrinityTrainingPipeline.create()

            # Mock clients
            mock_prime = MagicMock()
            mock_prime.deploy_model = AsyncMock(return_value={"success": True})
            pipeline._prime_client = mock_prime

            # Set up model versions with rollback info
            version1 = MagicMock()
            version1.version_id = "v1"
            version1.model_path = "/tmp/model1.pth"
            version1.rollback_version_id = None
            
            version2 = MagicMock()
            version2.version_id = "v2"
            version2.model_path = "/tmp/model2.pth"
            version2.rollback_version_id = "v1"
            
            pipeline._model_versions["v1"] = version1
            pipeline._model_versions["v2"] = version2
            pipeline._active_model = "v2"

            # Test rollback to previous version
            result = await pipeline.rollback_model()
            assert result is True

    @pytest.mark.asyncio
    async def test_get_stats(self):
        """Test getting pipeline statistics."""
        with patch.object(
            TrinityTrainingPipeline, "_init_reactor_client"
        ), patch.object(
            TrinityTrainingPipeline, "_init_prime_client"
        ), patch.object(
            TrinityTrainingPipeline, "_connect_event_bus"
        ):
            pipeline = await TrinityTrainingPipeline.create()

            stats = pipeline.get_stats()
            assert isinstance(stats, PipelineStats)
            assert hasattr(stats, 'experiences_captured')
            assert hasattr(stats, 'training_jobs_total')

    @pytest.mark.asyncio
    async def test_experience_id_generation(self):
        """Test that experience IDs are generated correctly."""
        with patch.object(
            TrinityTrainingPipeline, "_init_reactor_client"
        ), patch.object(
            TrinityTrainingPipeline, "_init_prime_client"
        ), patch.object(
            TrinityTrainingPipeline, "_connect_event_bus"
        ):
            pipeline = await TrinityTrainingPipeline.create()

            # Capture two experiences with same data should produce different IDs
            exp1_id = await pipeline.capture_experience(
                experience_type=ExperienceType.INFERENCE,
                input_data={"query": "hello"},
                output_data={"response": "hi"}
            )

            exp2_id = await pipeline.capture_experience(
                experience_type=ExperienceType.INFERENCE,
                input_data={"query": "hello"},
                output_data={"response": "hi"}
            )

            assert exp1_id != exp2_id

    @pytest.mark.asyncio
    async def test_experience_from_dict(self):
        """Test Experience.from_dict method."""
        # Test data
        exp_data = {
            "experience_id": "test123",
            "experience_type": "inference",
            "input_data": {"query": "hello"},
            "output_data": {"response": "hi"},
            "metadata": {"user_id": "user123"},
            "feedback": "positive",
            "feedback_data": {"correct_response": "hello there"},
            "quality_score": 0.8,
            "timestamp": datetime.now().isoformat()
        }

        # Test from_dict method
        exp = Experience.from_dict(exp_data)
        assert exp.experience_id == "test123"
        assert exp.experience_type == ExperienceType.INFERENCE
        assert exp.input_data["query"] == "hello"
        assert exp.output_data["response"] == "hi"
        assert exp.feedback == FeedbackType.POSITIVE
        assert exp.quality_score == 0.8

