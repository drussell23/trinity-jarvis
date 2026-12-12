# [Ouroboros] Modified by Ouroboros (op=op-01a168e8-) at 2026-10-23 13:19 UTC
# Reason: `backend/core/infrastructure_orchestrator.py` has no corresponding test module. CREATE `tests/test_infrastructure_orches

from __future__ import annotations
import asyncio
import json
import logging
import os
import tempfile
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.infrastructure_orchestrator import (
    CircuitBreaker,
    CircuitState,
    DestroyReason,
    InfrastructureConfig,
    InfrastructureOrchestrator,
    ManagedResource,
    ProvisioningReason,
    ResourceState,
)


def test_import_smoke_test():
    # Verify the module imports without errors
    assert InfrastructureOrchestrator is not None
    assert InfrastructureConfig is not None
    assert ResourceState is not None
    assert ProvisioningReason is not None
    assert DestroyReason is not None
    assert CircuitBreaker is not None
    assert CircuitState is not None


class TestCircuitBreaker:
    def test_circuit_breaker_initial_state(self):
        cb = CircuitBreaker()
        assert cb.state == CircuitState.CLOSED
        assert cb.failure_count == 0

    def test_record_success_resets_state(self):
        cb = CircuitBreaker(max_failures=2)
        cb.record_failure()
        cb.record_failure()  # Should open circuit
        assert cb.state == CircuitState.OPEN
        
        cb.record_success()  # Should reset to CLOSED
        assert cb.state == CircuitState.CLOSED
        assert cb.failure_count == 0

    def test_record_failure_increases_count(self):
        cb = CircuitBreaker()
        cb.record_failure()
        assert cb.failure_count == 1
        assert cb.state == CircuitState.CLOSED

    def test_can_proceed_when_closed(self):
        cb = CircuitBreaker()
        assert cb.can_proceed() is True



    def test_can_proceed_when_half_open(self):
        cb = CircuitBreaker()
        cb.record_failure()
        cb.record_failure()  # Open circuit
        # Mock time to be after timeout
        with patch('time.time', return_value=2):
            cb.can_proceed()  # This should switch to HALF_OPEN
            assert cb.can_proceed() is True  # Should still allow one request


class TestInfrastructureOrchestrator:
    @pytest.fixture
    def config(self):
        return InfrastructureConfig(
            on_demand_enabled=True,
            auto_destroy_on_shutdown=True,
            terraform_dir=tempfile.mkdtemp(),
        )

    @pytest.fixture
    def orchestrator(self, config):
        return InfrastructureOrchestrator(config)

    async def test_initialize_success(self, orchestrator):
        with patch.object(orchestrator, '_verify_terraform', return_value=True), \
             patch.object(orchestrator, '_load_state', return_value=None), \
             patch.object(orchestrator, '_init_resource_tracking'), \
             patch.object(orchestrator, '_sync_terraform_state', return_value=None):
            result = await orchestrator.initialize()
            assert result is True
            assert orchestrator._initialized is True

    async def test_initialize_failure_on_terraform_check(self, orchestrator):
        with patch.object(orchestrator, '_verify_terraform', return_value=False):
            result = await orchestrator.initialize()
            assert result is False
            assert orchestrator._initialized is False

    async def test_initialize_failure_on_exception(self, orchestrator):
        with patch.object(orchestrator, '_verify_terraform', return_value=True), \
             patch.object(orchestrator, '_load_state', side_effect=Exception("Test error")):
            result = await orchestrator.initialize()
            assert result is False
            assert orchestrator._initialized is False

    async def test_ensure_infrastructure_disabled(self, orchestrator):
        # Test when on_demand_enabled is False
        orchestrator.config.on_demand_enabled = False
        with patch.object(orchestrator, '_needs_cloud_infrastructure', return_value=False):
            result = await orchestrator.ensure_infrastructure()
            assert result is True




    async def test_cleanup_infrastructure_disabled(self, orchestrator):
        # Test when auto_destroy_on_shutdown is False
        orchestrator.config.auto_destroy_on_shutdown = False
        with patch.object(orchestrator, '_get_resources_to_destroy', return_value=[]):
            result = await orchestrator.cleanup_infrastructure()
            assert result is True

    async def test_cleanup_infrastructure_no_resources(self, orchestrator):
        # Test when no resources to destroy
        with patch.object(orchestrator, '_get_resources_to_destroy', return_value=[]):
            result = await orchestrator.cleanup_infrastructure()
            assert result is True

    async def test_cleanup_infrastructure_success(self, orchestrator):
        # Test successful cleanup
        with patch.object(orchestrator, '_get_resources_to_destroy', return_value=['module.jarvis_prime']), \
             patch.object(orchestrator, '_terraform_destroy', return_value=True):
            result = await orchestrator.cleanup_infrastructure()
            assert result is True


    async def test_force_cleanup_all(self, orchestrator):
        # Test force cleanup all
        with patch.object(orchestrator, '_terraform_destroy', return_value=True) as mock_destroy:
            result = await orchestrator.force_cleanup_all()
            assert result is True
            mock_destroy.assert_called_once_with(['module.jarvis_prime', 'module.jarvis_backend', 'module.storage'])

    async def test_track_cost(self, orchestrator):
        # Test cost tracking
        orchestrator.track_cost(0.1)
        assert orchestrator.state.total_cost_this_session_usd == 0.1

    async def test_get_estimated_hourly_cost(self, orchestrator):
        # Test hourly cost estimation
        cost = orchestrator.get_estimated_hourly_cost()
        assert cost == 0.0

    def test_on_resource_provisioned_callback_registration(self, orchestrator):
        # Test callback registration for provisioned resources
        mock_callback = MagicMock()
        orchestrator.on_resource_provisioned(mock_callback)
        assert len(orchestrator._on_resource_provisioned) == 1

    def test_on_resource_destroyed_callback_registration(self, orchestrator):
        # Test callback registration for destroyed resources
        mock_callback = MagicMock()
        orchestrator.on_resource_destroyed(mock_callback)
        assert len(orchestrator._on_resource_destroyed) == 1

    def test_on_cost_threshold_callback_registration(self, orchestrator):
        # Test callback registration for cost threshold reached
        mock_callback = MagicMock()
        orchestrator.on_cost_threshold(mock_callback)
        assert len(orchestrator._on_cost_threshold) == 1

