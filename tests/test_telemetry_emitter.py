# [Ouroboros] Modified by Ouroboros (op=op-01a16953-) at 2026-10-23 15:16 UTC
# Reason: `backend/core/telemetry_emitter.py` has no corresponding test module. CREATE `tests/test_telemetry_emitter.py` containin

from __future__ import annotations
import asyncio
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.telemetry_emitter import (
    TelemetryConfig,
    TelemetryType,
    CircuitState,
    TelemetryEvent,
    EmissionResult,
    TelemetryMetrics,
    TelemetryCircuitBreaker,
    DiskBackedQueue,
    TelemetryEmitter,
    get_telemetry_emitter,
    close_telemetry_emitter,
)


def _make_config(tmp_path: Path) -> TelemetryConfig:
    """Build a minimal TelemetryConfig for testing."""
    return TelemetryConfig(
        reactor_host="localhost",
        reactor_port=8090,
        reactor_api_version="v1",
        batch_size=5,
        batch_timeout=1.0,
        max_retries=2,
        retry_base_delay=0.1,
        retry_max_delay=1.0,
        circuit_failure_threshold=3,
        circuit_reset_timeout=5.0,
        enable_disk_queue=True,
        disk_queue_max_size=1000,
        queue_dir=str(tmp_path / "queue"),
        telemetry_dir=str(tmp_path / "telemetry"),
        max_queue_size=1000,
        enable_compression=True,
        compression_threshold=1024,
    )


class TestTelemetryEmitter:
    """Test TelemetryEmitter public API and behavior."""

    async def test_import_smoke(self):
        """Verify that all expected symbols are importable."""
        # This is a basic smoke test to make sure imports work
        assert TelemetryConfig
        assert TelemetryType
        assert CircuitState
        assert TelemetryEvent
        assert EmissionResult
        assert TelemetryMetrics
        assert TelemetryCircuitBreaker
        assert DiskBackedQueue
        assert TelemetryEmitter
        assert get_telemetry_emitter
        assert close_telemetry_emitter

    async def test_get_telemetry_emitter_singleton(self):
        """get_telemetry_emitter returns the same instance on subsequent calls."""
        emitter1 = await get_telemetry_emitter()
        emitter2 = await get_telemetry_emitter()
        assert emitter1 is emitter2

    async def test_emit_interaction_basic(self, tmp_path):
        """Test basic interaction emission."""
        config = _make_config(tmp_path)
        emitter = TelemetryEmitter(config=config)
        await emitter.initialize()

        # Mock aiohttp client session to avoid network calls
        with patch("aiohttp.ClientSession") as mock_session:
            mock_resp = AsyncMock()
            mock_resp.status = 200
            mock_resp.text = AsyncMock(return_value="OK")
            mock_session.post.return_value.__aenter__.return_value = mock_resp

            # Emit an interaction
            await emitter.emit_interaction(
                user_input="Hello",
                response="Hi there!",
                success=True,
                confidence=0.95,
                latency_ms=150.0,
                source="local_prime",
                metadata={"foo": "bar"},
                model_id="model_123",
                task_type="greeting",
            )

        # Check that the event was queued or sent
        assert emitter.get_metrics()["total_events"] == 1

        await emitter.close()

    async def test_emit_correction_basic(self, tmp_path):
        """Test basic correction emission."""
        config = _make_config(tmp_path)
        emitter = TelemetryEmitter(config=config)
        await emitter.initialize()

        # Mock aiohttp client session to avoid network calls
        with patch("aiohttp.ClientSession") as mock_session:
            mock_resp = AsyncMock()
            mock_resp.status = 200
            mock_resp.text = AsyncMock(return_value="OK")
            mock_session.post.return_value.__aenter__.return_value = mock_resp

            # Emit a correction
            await emitter.emit_correction(
                original_response="Wrong",
                corrected_response="Correct",
                user_input="User input",
                correction_type="user_feedback",
                metadata={"source": "manual"},
            )

        assert emitter.get_metrics()["total_events"] == 1

        await emitter.close()

    async def test_emit_feedback(self, tmp_path):
        """Test feedback emission."""
        config = _make_config(tmp_path)
        emitter = TelemetryEmitter(config=config)
        await emitter.initialize()

        # Mock aiohttp client session to avoid network calls
        with patch("aiohttp.ClientSession") as mock_session:
            mock_resp = AsyncMock()
            mock_resp.status = 200
            mock_resp.text = AsyncMock(return_value="OK")
            mock_session.post.return_value.__aenter__.return_value = mock_resp

            # Emit feedback
            await emitter.emit_feedback(
                event_id="test_event_123",
                rating=5,
                feedback_text="Great response!"
            )

        assert emitter.get_metrics()["total_events"] == 1

        await emitter.close()

    async def test_emit_error(self, tmp_path):
        """Test error emission."""
        config = _make_config(tmp_path)
        emitter = TelemetryEmitter(config=config)
        await emitter.initialize()

        # Mock aiohttp client session to avoid network calls
        with patch("aiohttp.ClientSession") as mock_session:
            mock_resp = AsyncMock()
            mock_resp.status = 200
            mock_resp.text = AsyncMock(return_value="OK")
            mock_session.post.return_value.__aenter__.return_value = mock_resp

            # Emit an error
            await emitter.emit_error(
                error_type="test_error",
                error_message="This is a test error",
                context={"test": "data"}
            )

        assert emitter.get_metrics()["total_events"] == 1

        await emitter.close()

    async def test_circuit_breaker_states(self, tmp_path):
        """Test circuit breaker state transitions."""
        config = _make_config(tmp_path)
        breaker = TelemetryCircuitBreaker(config=config)

        # Should be closed initially
        assert breaker.state == CircuitState.CLOSED

        # Record several failures to open the circuit
        for _ in range(config.circuit_failure_threshold):
            await breaker.record_failure()

        assert breaker.state == CircuitState.OPEN

        # Test can_emit when circuit is open
        assert not await breaker.can_emit()

        # Simulate time passing to allow half-open
        with patch("time.time", return_value=time.time() + config.circuit_reset_timeout + 1):
            assert await breaker.can_emit()  # Should be allowed in half-open
            await breaker.record_success()  # This should close the circuit

        assert breaker.state == CircuitState.CLOSED

    async def test_disk_queue_limiting(self, tmp_path):
        """Test disk queue size limiting."""
        config = _make_config(tmp_path)
        queue = DiskBackedQueue(queue_dir=config.queue_dir, max_size=2)

        # Create and push 3 events to exceed limit
        for i in range(3):
            event = TelemetryEvent(
                event_id=f"event_{i}",
                event_type=TelemetryType.INTERACTION,
                timestamp=time.time(),
                data={"test": f"data_{i}"},
            )
            await queue.push(event)

        # Check that dropped count increased
        assert queue.dropped_count == 1

    async def test_telemetry_metrics(self, tmp_path):
        """Test metrics collection."""
        config = _make_config(tmp_path)
        emitter = TelemetryEmitter(config=config)
        await emitter.initialize()

        # Check initial metrics
        metrics = emitter.get_metrics()
        assert isinstance(metrics, dict)
        assert "total_events" in metrics
        assert "successful_emissions" in metrics
        assert "failed_emissions" in metrics
        assert "circuit_state" in metrics

        await emitter.close()
