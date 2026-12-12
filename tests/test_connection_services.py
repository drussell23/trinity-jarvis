# [Ouroboros] Modified by Ouroboros (op=op-01a16acc-) at 2026-10-23 22:07 UTC
# Reason: `backend/core/di/connection_services.py` has no corresponding test module. CREATE `tests/test_connection_services.py` co

from __future__ import annotations
from typing import Any, Dict, Optional
import pytest
from unittest.mock import MagicMock, patch

# Import the module under test
from backend.core.di.connection_services import (
    register_connection_services,
    get_connection_health,
    get_connection_services_status,
)


@pytest.fixture(autouse=True)
async def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Clean up environment variables before each test
    monkeypatch.delenv("JARVIS_PROACTIVE_PROXY_ENABLED", raising=False)
    monkeypatch.delenv("JARVIS_CIRCUIT_BREAKER_ENABLED", raising=False)
    monkeypatch.delenv("CLOUD_SQL_PROXY_HOST", raising=False)
    monkeypatch.delenv("CLOUD_SQL_PROXY_PORT", raising=False)
    monkeypatch.delenv("CIRCUIT_FAILURE_THRESHOLD", raising=False)
    monkeypatch.delenv("CIRCUIT_RECOVERY_TIMEOUT", raising=False)
    monkeypatch.delenv("CIRCUIT_HALF_OPEN_MAX_REQUESTS", raising=False)




def test_get_connection_services_status_empty() -> None:
    # Test empty registration
    result = get_connection_services_status({})
    assert "Connection Services:" in result
    assert "\n" not in result  # No additional lines


@pytest.mark.asyncio
async def test_get_connection_health_no_services() -> None:
    # Test when no services are registered
    container = MagicMock()
    container.resolve = MagicMock(return_value=None)
    
    result = await get_connection_health(container)
    assert "proxy_detector" in result
    assert "circuit_breaker" in result
    assert result["proxy_detector"]["available"] is False
    assert result["circuit_breaker"]["available"] is False




@pytest.mark.asyncio
async def test_get_connection_health_with_errors() -> None:
    # Test when services fail to resolve or detect
    container = MagicMock()
    container.resolve = MagicMock(side_effect=[Exception("Proxy error"), Exception("Circuit error")])
    
    result = await get_connection_health(container)
    assert "proxy_detector" in result
    assert "circuit_breaker" in result
    assert result["proxy_detector"]["available"] is False
    assert result["circuit_breaker"]["available"] is False


class _FakeContainer:
    def __init__(self):
        self._services = {}
        
    def register(self, service_type, scope, criticality, factory):
        # Simulate registration success
        self._services[service_type.__name__] = True
        return True
        
    async def resolve(self, service_type):
        if service_type.__name__ in ["ProactiveProxyDetector", "AtomicCircuitBreaker"]:
            return None  # Simulate not found
        return service_type()  # Return instance for config types








