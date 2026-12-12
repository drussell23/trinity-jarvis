# [Ouroboros] Modified by Ouroboros (op=op-01a16996-) at 2026-10-23 16:29 UTC
# Reason: `backend/core/gcp_hybrid_prime_router.py` has no corresponding test module. CREATE `tests/test_gcp_hybrid_prime_router.p

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.gcp_hybrid_prime_router import (
    GCPHybridPrimeRouter,
    RoutingTier,
    RoutingReason,
    VMLifecycleState,
    RoutingDecision,
    RouterMetrics,
    ExecutionResult,
    GCPFailureType,
    RecoveryState,
    RecoveryCascadeManager,
)


class TestGCPHybridPrimeRouter:
    async def test_import_smoke(self):
        # Smoke test that the module can be imported without errors
        assert GCPHybridPrimeRouter is not None
        assert RoutingTier is not None
        assert RoutingReason is not None
        assert VMLifecycleState is not None
        assert RoutingDecision is not None
        assert RouterMetrics is not None
        assert ExecutionResult is not None
        assert GCPFailureType is not None
        assert RecoveryState is not None
        assert RecoveryCascadeManager is not None









    async def test_recovery_cascade_manager_classify_failure(self):
        # Test that RecoveryCascadeManager can classify different failure types
        manager = RecoveryCascadeManager(logging.getLogger("test"))
        
        # Test QUOTA failure classification
        quota_error = Exception("Quota limit exceeded")
        failure_type = manager.classify_failure(quota_error, "quota exceeded")
        assert failure_type == GCPFailureType.QUOTA
        
        # Test NETWORK failure classification
        network_error = Exception("Connection timeout")
        failure_type = manager.classify_failure(network_error, "network error")
        assert failure_type == GCPFailureType.NETWORK
        
        # Test UNKNOWN failure classification
        unknown_error = Exception("Unknown error")
        failure_type = manager.classify_failure(unknown_error, "unknown")
        assert failure_type == GCPFailureType.UNKNOWN

    async def test_recovery_state_calculate_backoff(self):
        # Test that RecoveryState.calculate_backoff works correctly
        state = RecoveryState(failure_type=GCPFailureType.QUOTA)
        
        # Test backoff calculation with different failure counts
        backoff_0 = state.calculate_backoff()
        assert isinstance(backoff_0, float)
        assert backoff_0 >= 30.0
        
        # Set failure count to 1 and test again
        state.failure_count = 1
        backoff_1 = state.calculate_backoff()
        assert isinstance(backoff_1, float)
        assert backoff_1 >= 30.0


