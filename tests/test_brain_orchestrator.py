# [Ouroboros] Modified by Ouroboros (op=op-01a169e6-) at 2026-10-23 17:56 UTC
# Reason: `backend/core/ouroboros/brain_orchestrator.py` has no corresponding test module. CREATE `tests/test_brain_orchestrator.p

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.ouroboros.brain_orchestrator import (
    BrainConfig,
    ProviderType,
    ProviderState,
    LoadBalancerStrategy,
    ProviderInfo,
    HealthCheckResult,
    ProviderManager,
    LoadBalancer,
    BrainOrchestrator,
    get_brain_orchestrator,
    ignite_brains,
    shutdown_brains,
    is_brain_orchestrator_running,
    get_brain_orchestrator_if_exists,
)


class TestBrainOrchestrator:
    async def test_import_smoke(self):
        # Smoke test that the module can be imported without errors
        assert BrainConfig is not None
        assert ProviderType is not None
        assert ProviderState is not None
        assert LoadBalancerStrategy is not None
        assert ProviderInfo is not None
        assert HealthCheckResult is not None
        assert ProviderManager is not None
        assert LoadBalancer is not None
        assert BrainOrchestrator is not None
        assert get_brain_orchestrator is not None
        assert ignite_brains is not None
        assert shutdown_brains is not None
        assert is_brain_orchestrator_running is not None
        assert get_brain_orchestrator_if_exists is not None


    async def test_get_best_provider_when_no_providers(self):
        # Test that get_best_provider returns None when no providers are registered
        orchestrator = BrainOrchestrator()
        provider_info = orchestrator.get_best_provider()
        assert provider_info is None




    async def test_initialize_with_healthy_provider(self):
        # Test that initialize returns True when at least one provider is healthy
        orchestrator = BrainOrchestrator()
        
        # Create a mock healthy provider
        provider_info = ProviderInfo(
            type=ProviderType.JARVIS_PRIME,
            name="test_prime",
            host="localhost",
            port=8000,
        )
        manager = ProviderManager(provider_info)
        
        # Mock the check_health method to return healthy
        manager.check_health = AsyncMock(return_value=HealthCheckResult(
            provider=ProviderType.JARVIS_PRIME,
            healthy=True,
            models=["test_model"]
        ))
        
        orchestrator._load_balancer.register_provider(manager)
        
        result = await orchestrator.initialize()
        assert result is True


    async def test_get_brain_orchestrator(self):
        # Test that get_brain_orchestrator returns a BrainOrchestrator instance
        orchestrator = get_brain_orchestrator()
        assert isinstance(orchestrator, BrainOrchestrator)


    async def test_shutdown_brains(self):
        # Test that shutdown_brains works correctly
        # Mock the shutdown method to avoid actual shutdown
        with patch.object(BrainOrchestrator, 'shutdown', return_value=AsyncMock()) as mock_shutdown:
            await shutdown_brains()
            mock_shutdown.assert_called_once()

    async def test_is_brain_orchestrator_running(self):
        # Test that is_brain_orchestrator_running works correctly
        result = is_brain_orchestrator_running()
        assert isinstance(result, bool)

    async def test_get_brain_orchestrator_if_exists(self):
        # Test that get_brain_orchestrator_if_exists works correctly
        result = get_brain_orchestrator_if_exists()
        assert result is None  # Should be None since no instance exists yet

    async def test_provider_manager_initialization(self):
        # Test that ProviderManager initializes correctly
        provider_info = ProviderInfo(
            type=ProviderType.JARVIS_PRIME,
            name="test_prime",
            host="localhost",
            port=8000,
        )
        manager = ProviderManager(provider_info)
        assert manager.info is provider_info
        assert manager._session is None
        assert manager._health_task is None
        assert manager._callbacks == []

    async def test_provider_manager_check_health_with_aiohttp_missing(self):
        # Test that check_health handles missing aiohttp gracefully
        provider_info = ProviderInfo(
            type=ProviderType.JARVIS_PRIME,
            name="test_prime",
            host="localhost",
            port=8000,
        )
        manager = ProviderManager(provider_info)
        
        # Mock aiohttp to be None
        with patch("backend.core.ouroboros.brain_orchestrator.aiohttp", None):
            result = await manager.check_health()
            assert not result.healthy
            assert "aiohttp not available" in result.error

    async def test_load_balancer_initialization(self):
        # Test that LoadBalancer initializes correctly
        balancer = LoadBalancer()
        assert balancer.strategy == LoadBalancerStrategy.PRIMARY_FAILOVER
        assert balancer._providers == {}

    async def test_load_balancer_strategy_change(self):
        # Test that LoadBalancer can be initialized with different strategies
        balancer = LoadBalancer(strategy=LoadBalancerStrategy.ROUND_ROBIN)
        assert balancer.strategy == LoadBalancerStrategy.ROUND_ROBIN


    async def test_load_balancer_get_best_provider_no_healthy(self):
        # Test that get_best_provider returns None when no providers are healthy
        balancer = LoadBalancer()
        provider = balancer.get_best_provider()
        assert provider is None

    async def test_load_balancer_get_all_healthy(self):
        # Test that get_all_healthy works correctly
        balancer = LoadBalancer()
        healthy_providers = balancer.get_all_healthy()
        assert isinstance(healthy_providers, list)
        assert len(healthy_providers) == 0
