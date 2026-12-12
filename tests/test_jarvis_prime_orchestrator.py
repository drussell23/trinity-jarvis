# [Ouroboros] Modified by Ouroboros (op=op-01a16cb3-) at 2026-10-24 06:59 UTC
# Reason: `backend/core/supervisor/jarvis_prime_orchestrator.py` has no corresponding test module. CREATE `tests/test_jarvis_prime

from __future__ import annotations
import asyncio
import logging
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from backend.core.supervisor.jarvis_prime_orchestrator import (
    JarvisPrimeConfig,
    PrimeStatus,
    PrimeHealth,
    JarvisPrimeOrchestrator,
    get_jarvis_prime_orchestrator,
)


def test_import_smoke_test():
    """Verify the module can be imported without errors."""
    # This is a basic smoke test to ensure no syntax or import issues.
    assert True


@pytest.mark.asyncio
async def test_jarvis_prime_config_properties():
    """Test JarvisPrimeConfig properties."""
    config = JarvisPrimeConfig()
    
    assert config.server_url == "http://127.0.0.1:8000"
    assert config.health_url == "http://127.0.0.1:8000/health"
    assert config.completions_url == "http://127.0.0.1:8000/v1/chat/completions"


@pytest.mark.asyncio
async def test_prime_health_is_healthy():
    """Test PrimeHealth.is_healthy method."""
    # Healthy status with no failures
    health = PrimeHealth(status=PrimeStatus.RUNNING, consecutive_failures=0)
    assert health.is_healthy() is True

    # Unhealthy due to failures
    health = PrimeHealth(status=PrimeStatus.RUNNING, consecutive_failures=1)
    assert health.is_healthy() is False

    # Unhealthy due to non-running status
    health = PrimeHealth(status=PrimeStatus.STOPPED, consecutive_failures=0)
    assert health.is_healthy() is False


@pytest.mark.asyncio
async def test_prime_health_to_dict():
    """Test PrimeHealth.to_dict method."""
    health = PrimeHealth(
        status=PrimeStatus.RUNNING,
        pid=12345,
        uptime_seconds=300.0,
        consecutive_failures=2,
        total_requests=100,
        average_latency_ms=50.0,
        model_loaded=True,
        model_name="test_model",
        error_message="test_error"
    )
    
    result = health.to_dict()
    expected = {
        "status": "running",
        "pid": 12345,
        "uptime_seconds": 300.0,
        "last_health_check": None,
        "consecutive_failures": 2,
        "total_requests": 100,
        "average_latency_ms": 50.0,
        "model_loaded": True,
        "model_name": "test_model",
        "error_message": "test_error"
    }
    
    assert result == expected








@pytest.mark.asyncio
async def test_jarvis_prime_orchestrator_is_available():
    """Test JarvisPrimeOrchestrator.is_available method."""
    orchestrator = JarvisPrimeOrchestrator()
    
    # Initially not available (disabled)
    assert orchestrator.is_available() is False

    # Mock healthy status
    with patch.object(orchestrator, '_health', PrimeHealth(status=PrimeStatus.RUNNING)):
        assert orchestrator.is_available() is True


@pytest.mark.asyncio
async def test_jarvis_prime_orchestrator_get_config():
    """Test JarvisPrimeOrchestrator.get_config method."""
    config = JarvisPrimeConfig(host="test-host", port=9000)
    orchestrator = JarvisPrimeOrchestrator(config=config)
    
    retrieved_config = orchestrator.get_config()
    assert retrieved_config.host == "test-host"
    assert retrieved_config.port == 9000


@pytest.mark.asyncio
async def test_jarvis_prime_orchestrator_on_status_change():
    """Test JarvisPrimeOrchestrator.on_status_change method."""
    orchestrator = JarvisPrimeOrchestrator()
    
    callback = MagicMock()
    orchestrator.on_status_change(callback)
    
    # Check if callback was registered
    assert len(orchestrator._on_status_change) == 1
    assert orchestrator._on_status_change[0] is callback


@pytest.mark.asyncio
async def test_jarvis_prime_orchestrator_on_health_update():
    """Test JarvisPrimeOrchestrator.on_health_update method."""
    orchestrator = JarvisPrimeOrchestrator()
    
    callback = MagicMock()
    orchestrator.on_health_update(callback)
    
    # Check if callback was registered
    assert len(orchestrator._on_health_update) == 1
    assert orchestrator._on_health_update[0] is callback
