# [Ouroboros] Modified by Ouroboros (op=op-01a1683f-) at 2026-10-23 10:14 UTC
# Reason: `backend/core/autonomous_orchestrator.py` has no corresponding test module. CREATE `tests/test_autonomous_orchestrator.p

"""
Test module for AutonomousOrchestrator
"""
from __future__ import annotations
import asyncio
import logging
from unittest.mock import AsyncMock, patch, MagicMock
import pytest
from backend.core.autonomous_orchestrator import (
    ServiceInfo,
    AutonomousOrchestrator,
    get_orchestrator
)


@pytest.mark.asyncio
class TestAutonomousOrchestrator:
    async def test_import_smoke(self):
        """Test that the module imports correctly and has expected classes"""
        assert ServiceInfo is not None
        assert AutonomousOrchestrator is not None
        assert get_orchestrator is not None

    async def test_start_stop(self):
        """Test start and stop functionality"""
        orchestrator = AutonomousOrchestrator()
        await orchestrator.start()
        assert orchestrator._running is True
        await orchestrator.stop()
        assert orchestrator._running is False

    async def test_register_service(self):
        """Test service registration"""
        orchestrator = AutonomousOrchestrator()
        result = await orchestrator.register_service("test_service", 8000)
        assert result is True
        service = orchestrator.get_service("test_service")
        assert service is not None
        assert service.name == "test_service"
        assert service.port == 8000
        assert service.protocol == "http"

    async def test_register_service_with_protocol(self):
        """Test service registration with custom protocol"""
        orchestrator = AutonomousOrchestrator()
        result = await orchestrator.register_service("test_service", 8000, "https")
        assert result is True
        service = orchestrator.get_service("test_service")
        assert service is not None
        assert service.protocol == "https"

    async def test_get_service_nonexistent(self):
        """Test getting non-existent service returns None"""
        orchestrator = AutonomousOrchestrator()
        service = orchestrator.get_service("nonexistent")
        assert service is None

    async def test_discover_service_healthy(self):
        """Test discovering a healthy service"""
        orchestrator = AutonomousOrchestrator()
        
        # Mock successful health check
        with patch.object(orchestrator, '_check_service_health', return_value=True):
            result = await orchestrator.discover_service("test_service", 8000)
            assert result is not None
            assert result["name"] == "test_service"
            assert result["port"] == 8000
            assert result["url"] == "http://localhost:8000"

    async def test_discover_service_unhealthy(self):
        """Test discovering an unhealthy service"""
        orchestrator = AutonomousOrchestrator()
        
        # Mock failed health check
        with patch.object(orchestrator, '_check_service_health', return_value=False):
            result = await orchestrator.discover_service("test_service", 8000)
            assert result is None

    async def test_discover_service_no_health_check(self):
        """Test discovering service without health check"""
        orchestrator = AutonomousOrchestrator()
        
        # Mock any health check to avoid actual aiohttp call
        with patch.object(orchestrator, '_check_service_health') as mock_check:
            mock_check.return_value = False  # This should be ignored
            result = await orchestrator.discover_service("test_service", 8000, check_health=False)
            assert result is not None
            assert result["name"] == "test_service"
            assert result["port"] == 8000

    async def test_get_frontend_config(self):
        """Test frontend configuration generation"""
        orchestrator = AutonomousOrchestrator()
        
        # Register a service first
        await orchestrator.register_service("test_service", 8000)
        
        config = orchestrator.get_frontend_config()
        assert "backend" in config
        assert "services" in config
        assert "test_service" in config["services"]

    async def test_get_status(self):
        """Test status reporting"""
        orchestrator = AutonomousOrchestrator()
        
        # Register a service first
        await orchestrator.register_service("test_service", 8000)
        
        status = orchestrator.get_status()
        assert "running" in status
        assert "services" in status
        assert "test_service" in status["services"]

    async def test_get_orchestrator_singleton(self):
        """Test that get_orchestrator returns the same instance"""
        orchestrator1 = get_orchestrator()
        orchestrator2 = get_orchestrator()
        assert orchestrator1 is orchestrator2

    async def test_health_check_task_cancellation(self):
        """Test that health check task gets cancelled on stop"""
        orchestrator = AutonomousOrchestrator()
        await orchestrator.start()
        
        # Ensure task was created
        assert orchestrator._health_check_task is not None
        
        # Stop the orchestrator
        await orchestrator.stop()
        
        # Task should be cancelled
        assert orchestrator._health_check_task.cancelled()
