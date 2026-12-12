# [Ouroboros] Modified by Ouroboros (op=op-01a16d67-) at 2026-10-24 10:15 UTC
# Reason: `backend/loading_server/cross_repo_health.py` has no corresponding test module. CREATE `tests/test_cross_repo_health.py`

"""
Test module for CrossRepoHealthAggregator.

Tests public behaviour and edge cases of the health aggregator.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.loading_server.cross_repo_health import (
    CircuitBreaker,
    CircuitState,
    ComponentHealth,
    CrossRepoHealthAggregator,
    HealthState,
)


def test_import_smoke() -> None:
    """Verify the module imports without errors."""
    assert CrossRepoHealthAggregator
    assert CircuitBreaker
    assert HealthState
    assert ComponentHealth








@pytest.mark.asyncio
async def test_get_unified_health() -> None:
    """Test the unified health aggregation."""
    # Set up a mock aggregator with known components
    aggregator = CrossRepoHealthAggregator(
        components={
            "jarvis_body": {
                "port": 8010,
                "health_endpoint": "/health",
                "heartbeat_file": "jarvis_body.json",
                "critical": True,
            },
            "jarvis_prime": {
                "port": 8000,
                "health_endpoint": "/health",
                "heartbeat_file": "jarvis_prime.json",
                "critical": False,
            }
        }
    )

    await aggregator.initialize()

    # Mock HTTP checks to return healthy results
    with patch.object(
        aggregator, "_check_http_health", new_callable=AsyncMock
    ) as mock_check:
        mock_check.return_value = ComponentHealth(
            name="jarvis_body",
            health_score=100.0,
            state=HealthState.HEALTHY,
        )

        result = await aggregator.get_unified_health()

        assert "overall_health" in result
        assert "state" in result
        assert "components" in result
        assert "circuit_breakers" in result
        assert "trends" in result
        assert len(result["components"]) == 2


@pytest.mark.asyncio
async def test_component_health_fallback_to_heartbeat() -> None:
    """Test that HTTP checks fall back to heartbeat when they fail."""
    aggregator = CrossRepoHealthAggregator(
        components={
            "test_component": {
                "port": 8080,
                "health_endpoint": "/health",
                "heartbeat_file": "test.json",
            }
        }
    )

    await aggregator.initialize()

    with patch.object(aggregator, "_check_http_health", new_callable=AsyncMock) as mock_http:
        mock_http.return_value = ComponentHealth(
            name="test_component",
            health_score=0.0,
            state=HealthState.UNKNOWN,
            error="HTTP timeout"
        )

        with patch.object(aggregator, "_check_heartbeat_health", new_callable=AsyncMock) as mock_heartbeat:
            mock_heartbeat.return_value = ComponentHealth(
                name="test_component",
                health_score=70.0,
                state=HealthState.DEGRADED,
                metadata={"heartbeat_age": 15}
            )

            result = await aggregator.check_component("test_component")

            assert result.state == HealthState.DEGRADED
            assert result.health_score == 70.0


@pytest.mark.asyncio
async def test_update_component_endpoint() -> None:
    """Test updating component endpoint configuration."""
    aggregator = CrossRepoHealthAggregator(
        components={
            "test_component": {
                "port": 8080,
                "health_endpoint": "/health",
                "host": "localhost"
            }
        }
    )

    await aggregator.initialize()

    # Update the endpoint
    success = aggregator.update_component_endpoint(
        name="test_component", host="192.168.1.100", port=9090
    )

    assert success is True
    assert aggregator.components["test_component"] == {
        "port": 9090,
        "health_endpoint": "/health",
        "host": "192.168.1.100"
    }


