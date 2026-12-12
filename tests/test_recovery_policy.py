# [Ouroboros] Modified by Ouroboros (op=op-01a162c0-) at 2026-10-22 08:37 UTC
# Reason: `backend/core/recovery_policy.py` has no corresponding test module. CREATE `tests/test_recovery_policy.py` containing fo

from __future__ import annotations
import asyncio
import pytest
from backend.core.recovery_policy import RecoveryParams, get_recovery_params


def test_import_smoke_test():
    """Verify the module can be imported without errors."""
    assert RecoveryParams is not None
    assert get_recovery_params is not None


def test_get_recovery_params_returns_none_for_unknown_resource():
    """Verify that get_recovery_params returns None for unknown resource names."""
    result = get_recovery_params("non_existent_resource")
    assert result is None


def test_get_recovery_params_returns_correct_params_for_prime_router():
    """Verify that get_recovery_params returns correct params for prime_router."""
    params = get_recovery_params("prime_router")
    assert params is not None
    assert params.resource_name == "prime_router"
    assert params.description == "PrimeRouter inference endpoint circuit breaker"
    assert params.circuit_failure_threshold == 3
    assert params.circuit_recovery_seconds == 30.0
    assert params.cooldown_seconds == 60.0


def test_get_recovery_params_returns_correct_params_for_prime_client():
    """Verify that get_recovery_params returns correct params for prime_client."""
    params = get_recovery_params("prime_client")
    assert params is not None
    assert params.resource_name == "prime_client"
    assert params.description == "PrimeClient remote API circuit breaker"
    assert params.circuit_failure_threshold == 5
    assert params.circuit_recovery_seconds == 30.0
    assert params.circuit_half_open_max_calls == 3
    assert params.max_retries == 3
    assert params.retry_base_delay == 0.5
    assert params.retry_max_delay == 10.0


def test_get_recovery_params_returns_correct_params_for_model_serving():
    """Verify that get_recovery_params returns correct params for model_serving."""
    params = get_recovery_params("model_serving")
    assert params is not None
    assert params.resource_name == "model_serving"
    assert params.description == "UnifiedModelServing per-provider circuit breaker"
    assert params.circuit_failure_threshold == 3
    assert params.circuit_recovery_seconds == 30.0
    assert params.cooldown_seconds == 30.0


def test_get_recovery_params_returns_correct_params_for_gcp_vm_ops():
    """Verify that get_recovery_params returns correct params for gcp_vm_ops."""
    params = get_recovery_params("gcp_vm_ops")
    assert params is not None
    assert params.resource_name == "gcp_vm_ops"
    assert params.description == "GCP Compute Engine VM operations circuit breaker"
    assert params.circuit_failure_threshold == 3
    assert params.circuit_recovery_seconds == 60.0
    assert params.cooldown_seconds == 300.0
    assert params.max_retries == 3
    assert params.retry_base_delay == 2.0
    assert params.retry_max_delay == 30.0


def test_get_recovery_params_returns_correct_params_for_gcp_cost_tracker():
    """Verify that get_recovery_params returns correct params for gcp_cost_tracker."""
    params = get_recovery_params("gcp_cost_tracker")
    assert params is not None
    assert params.resource_name == "gcp_cost_tracker"
    assert params.description == "GCP cost tracking circuit breaker (non-critical)"
    assert params.circuit_failure_threshold == 5
    assert params.circuit_recovery_seconds == 30.0
    assert params.cooldown_seconds == 30.0


def test_get_recovery_params_returns_correct_params_for_gcp_quota_check():
    """Verify that get_recovery_params returns correct params for gcp_quota_check."""
    params = get_recovery_params("gcp_quota_check")
    assert params is not None
    assert params.resource_name == "gcp_quota_check"
    assert params.description == "GCP quota check circuit breaker"
    assert params.circuit_failure_threshold == 3
    assert params.circuit_recovery_seconds == 60.0
    assert params.cooldown_seconds == 60.0


def test_get_recovery_params_returns_correct_params_for_cloud_sql():
    """Verify that get_recovery_params returns correct params for cloud_sql."""
    params = get_recovery_params("cloud_sql")
    assert params is not None
    assert params.resource_name == "cloud_sql"
    assert params.description == "Cloud SQL proxy connection circuit breaker"
    assert params.circuit_failure_threshold == 3
    assert params.circuit_recovery_seconds == 60.0
    assert params.cooldown_seconds == 120.0
    assert params.max_retries == 3
    assert params.retry_base_delay == 1.0
    assert params.retry_max_delay == 15.0


def test_get_recovery_params_returns_correct_params_for_redis():
    """Verify that get_recovery_params returns correct params for redis."""
    params = get_recovery_params("redis")
    assert params is not None
    assert params.resource_name == "redis"
    assert params.description == "Redis connection circuit breaker"
    assert params.circuit_failure_threshold == 3
    assert params.circuit_recovery_seconds == 30.0
    assert params.cooldown_seconds == 300.0
    assert params.max_retries == 2
    assert params.retry_base_delay == 0.1
    assert params.retry_max_delay == 5.0


def test_effective_recovery_method_returns_correct_value():
    """Verify that effective_recovery method returns the correct value."""
    # Test case where recovery_seconds > cooldown_seconds
    params1 = RecoveryParams(
        resource_name="test",
        description="Test resource",
        circuit_recovery_seconds=60.0,
        cooldown_seconds=30.0
    )
    assert params1.effective_recovery() == 60.0

    # Test case where recovery_seconds < cooldown_seconds
    params2 = RecoveryParams(
        resource_name="test",
        description="Test resource",
        circuit_recovery_seconds=30.0,
        cooldown_seconds=60.0
    )
    assert params2.effective_recovery() == 60.0

    # Test case where recovery_seconds == cooldown_seconds
    params3 = RecoveryParams(
        resource_name="test",
        description="Test resource",
        circuit_recovery_seconds=45.0,
        cooldown_seconds=45.0
    )
    assert params3.effective_recovery() == 45.0