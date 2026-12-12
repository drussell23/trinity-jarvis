# [Ouroboros] Modified by Ouroboros (op=op-01a1686d-) at 2026-10-23 11:06 UTC
# Reason: `backend/core/capability_readiness.py` has no corresponding test module. CREATE `tests/test_capability_readiness.py` con

import asyncio
import logging
from unittest.mock import MagicMock, patch
from backend.core.capability_readiness import (
    CapabilityDomain,
    DomainStatus,
    CapabilityRegistry,
    get_capability_registry,
    reset_capability_registry,
)


def test_import_smoke():
    """Test that the module can be imported without errors."""
    assert CapabilityDomain is not None
    assert DomainStatus is not None
    assert CapabilityRegistry is not None
    assert get_capability_registry is not None
    assert reset_capability_registry is not None


async def test_await_minimal_operational_no_event_loop():
    """Test await_minimal_operational raises RuntimeError if bind_event_loop not called."""
    registry = CapabilityRegistry()
    try:
        await registry.await_minimal_operational()
        assert False, "Expected RuntimeError"
    except RuntimeError as e:
        assert "bind_event_loop() must be called" in str(e)


async def test_await_minimal_operational_timeout():
    """Test await_minimal_operational times out correctly."""
    registry = CapabilityRegistry()
    registry.bind_event_loop()
    # Ensure it's not satisfied
    assert not registry.is_minimally_operational()
    result = await registry.await_minimal_operational(timeout=0.01)
    assert result is False


async def test_await_minimal_operational_success():
    """Test await_minimal_operational succeeds when minimal operational."""
    registry = CapabilityRegistry()
    registry.bind_event_loop()
    # Mark minimum domains as satisfied
    registry.mark_satisfied(CapabilityDomain.BACKEND_HTTP)
    registry.mark_satisfied(CapabilityDomain.WEBSOCKET)
    registry.mark_satisfied(CapabilityDomain.MODEL_ROUTER)
    assert registry.is_minimally_operational()
    result = await registry.await_minimal_operational(timeout=0.1)
    assert result is True


def test_is_domain_up():
    """Test is_domain_up correctly identifies domain status."""
    registry = CapabilityRegistry()
    # Initially PENDING
    assert not registry.is_domain_up(CapabilityDomain.BACKEND_HTTP)
    # Mark as SATISFIED
    registry.mark_satisfied(CapabilityDomain.BACKEND_HTTP)
    assert registry.is_domain_up(CapabilityDomain.BACKEND_HTTP)
    # Mark as DEGRADED
    registry.mark_degraded(CapabilityDomain.BACKEND_HTTP)
    assert registry.is_domain_up(CapabilityDomain.BACKEND_HTTP)
    # Mark as UNAVAILABLE
    registry.mark_unavailable(CapabilityDomain.BACKEND_HTTP)
    assert not registry.is_domain_up(CapabilityDomain.BACKEND_HTTP)


def test_is_minimally_operational():
    """Test is_minimally_operational correctly identifies minimal status."""
    registry = CapabilityRegistry()
    # Initially not minimally operational
    assert not registry.is_minimally_operational()
    # Mark minimum domains as satisfied
    registry.mark_satisfied(CapabilityDomain.BACKEND_HTTP)
    registry.mark_satisfied(CapabilityDomain.WEBSOCKET)
    registry.mark_satisfied(CapabilityDomain.MODEL_ROUTER)
    assert registry.is_minimally_operational()
    # Mark one as unavailable
    registry.mark_unavailable(CapabilityDomain.BACKEND_HTTP)
    assert not registry.is_minimally_operational()


def test_is_fully_operational():
    """Test is_fully_operational correctly identifies full status."""
    registry = CapabilityRegistry()
    # Initially not fully operational
    assert not registry.is_fully_operational()
    # Mark all domains as satisfied
    for domain in CapabilityDomain:
        registry.mark_satisfied(domain)
    assert registry.is_fully_operational()
    # Mark one as degraded
    registry.mark_degraded(CapabilityDomain.BACKEND_HTTP)
    assert not registry.is_fully_operational()




def test_subscribe():
    """Test subscribe and notification mechanism."""
    registry = CapabilityRegistry()
    mock_listener = MagicMock()
    registry.subscribe(mock_listener)
    # Change a domain status
    registry.mark_satisfied(CapabilityDomain.BACKEND_HTTP, detail="test")
    # Listener should be called
    mock_listener.assert_called_once_with(
        CapabilityDomain.BACKEND_HTTP,
        DomainStatus.PENDING,
        DomainStatus.SATISFIED
    )


def test_to_health_dict():
    """Test to_health_dict returns correct structure."""
    registry = CapabilityRegistry()
    # Initially not minimally operational
    health_dict = registry.to_health_dict()
    assert health_dict["minimally_operational"] is False
    assert health_dict["fully_operational"] is False
    assert "domains" in health_dict
    assert "blocked_domains" in health_dict
    # Mark one domain as satisfied
    registry.mark_satisfied(CapabilityDomain.BACKEND_HTTP)
    health_dict = registry.to_health_dict()
    assert health_dict["minimally_operational"] is False  # Not enough domains


def test_mark_methods():
    """Test all mark_* methods work correctly."""
    registry = CapabilityRegistry()
    # Test all mark methods
    registry.mark_satisfied(CapabilityDomain.BACKEND_HTTP, detail="satisfied")
    assert registry.status_of(CapabilityDomain.BACKEND_HTTP) == DomainStatus.SATISFIED
    
    registry.mark_degraded(CapabilityDomain.WEBSOCKET, detail="degraded")
    assert registry.status_of(CapabilityDomain.WEBSOCKET) == DomainStatus.DEGRADED
    
    registry.mark_unavailable(CapabilityDomain.MODEL_ROUTER, detail="unavailable")
    assert registry.status_of(CapabilityDomain.MODEL_ROUTER) == DomainStatus.UNAVAILABLE
    
    registry.mark_pending(CapabilityDomain.VOICE, detail="pending")
    assert registry.status_of(CapabilityDomain.VOICE) == DomainStatus.PENDING
