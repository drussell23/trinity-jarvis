# [Ouroboros] Modified by Ouroboros (op=op-01a16c75-) at 2026-10-24 05:52 UTC
# Reason: `backend/core/startup/component_contract.py` has no corresponding test module. CREATE `tests/test_component_contract.py`

from __future__ import annotations
import os
from pathlib import Path
import sys
import pytest

current_dir = Path(__file__).resolve().parent
repo_root = current_dir.parent
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

from backend.core.startup.component_contract import (
    ComponentType,
    ComponentState,
    get_failure_level,
    get_success_level,
    get_component_type,
    is_failure_acceptable,
    should_retry_on_failure,
    ComponentStatus,
)


class TestImportSmoke:
    def test_import_succeeds(self):
        """Ensure the module can be imported without errors."""
        assert True


class TestComponentTypeClassification:
    def test_get_component_type_default_optional(self):
        """Test that unknown components default to OPTIONAL."""
        result = get_component_type("unknown_component")
        assert result is ComponentType.OPTIONAL

    def test_get_component_type_default_required(self):
        """Test that database defaults to REQUIRED."""
        result = get_component_type("database")
        assert result is ComponentType.REQUIRED

    def test_get_component_type_default_degradable(self):
        """Test that jarvis_prime defaults to DEGRADABLE."""
        result = get_component_type("jarvis_prime")
        assert result is ComponentType.DEGRADABLE

    def test_get_component_type_env_override_required(self):
        """Test environment override to REQUIRED."""
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_COMPONENT_REDIS_TYPE", "required")
            result = get_component_type("redis")
            assert result is ComponentType.REQUIRED

    def test_get_component_type_env_override_optional(self):
        """Test environment override to OPTIONAL."""
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_COMPONENT_REDIS_TYPE", "optional")
            result = get_component_type("redis")
            assert result is ComponentType.OPTIONAL

    def test_get_component_type_env_override_degradable(self):
        """Test environment override to DEGRADABLE."""
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_COMPONENT_REDIS_TYPE", "degradable")
            result = get_component_type("redis")
            assert result is ComponentType.DEGRADABLE

    def test_get_component_type_env_override_invalid_falls_back(self):
        """Test invalid environment override falls back to default."""
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_COMPONENT_REDIS_TYPE", "invalid")
            result = get_component_type("redis")
            assert result is ComponentType.OPTIONAL

    def test_get_component_type_production_required(self):
        """Test that production escalates PRODUCTION_REQUIRED components to REQUIRED."""
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_ENV", "production")
            result = get_component_type("jarvis_prime")
            assert result is ComponentType.REQUIRED

    def test_get_component_type_production_not_required(self):
        """Test that non-PRODUCTION_REQUIRED components are not affected by production env."""
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_ENV", "production")
            result = get_component_type("redis")
            assert result is ComponentType.OPTIONAL

    def test_get_component_type_with_hyphens(self):
        """Test component names with hyphens are normalized."""
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_COMPONENT_TEST_COMPONENT_TYPE", "required")
            result = get_component_type("test-component")
            assert result is ComponentType.REQUIRED


class TestLogLevels:
    def test_get_failure_level_required(self):
        """Test that REQUIRED components use ERROR level."""
        result = get_failure_level(ComponentType.REQUIRED)
        assert result == 40  # logging.ERROR

    def test_get_failure_level_optional(self):
        """Test that OPTIONAL components use INFO level."""
        result = get_failure_level(ComponentType.OPTIONAL)
        assert result == 20  # logging.INFO

    def test_get_failure_level_degradable(self):
        """Test that DEGRADABLE components use WARNING level."""
        result = get_failure_level(ComponentType.DEGRADABLE)
        assert result == 30  # logging.WARNING

    def test_get_success_level_required(self):
        """Test that REQUIRED components use INFO level on success."""
        result = get_success_level(ComponentType.REQUIRED)
        assert result == 20  # logging.INFO

    def test_get_success_level_optional(self):
        """Test that OPTIONAL components use DEBUG level on success."""
        result = get_success_level(ComponentType.OPTIONAL)
        assert result == 10  # logging.DEBUG

    def test_get_success_level_degradable(self):
        """Test that DEGRADABLE components use INFO level on success."""
        result = get_success_level(ComponentType.DEGRADABLE)
        assert result == 20  # logging.INFO


class TestFailureAcceptable:
    def test_is_failure_acceptable_required(self):
        """Test that REQUIRED component failures are NOT acceptable."""
        result = is_failure_acceptable("database")
        assert result is False

    def test_is_failure_acceptable_optional(self):
        """Test that OPTIONAL component failures ARE acceptable."""
        result = is_failure_acceptable("redis")
        assert result is True

    def test_is_failure_acceptable_degradable(self):
        """Test that DEGRADABLE component failures ARE acceptable."""
        result = is_failure_acceptable("jarvis_prime")
        assert result is True


class TestShouldRetry:
    def test_should_retry_required(self):
        """Test that REQUIRED component failures SHOULD be retried."""
        result = should_retry_on_failure("database")
        assert result is True

    def test_should_retry_optional(self):
        """Test that OPTIONAL component failures should NOT be retried."""
        result = should_retry_on_failure("redis")
        assert result is False

    def test_should_retry_degradable(self):
        """Test that DEGRADABLE component failures SHOULD be retried."""
        result = should_retry_on_failure("jarvis_prime")
        assert result is True


class TestComponentStatus:
    def test_component_status_is_available_ready(self):
        """Test that READY state makes component available."""
        status = ComponentStatus(
            name="test",
            component_type=ComponentType.OPTIONAL,
            state=ComponentState.READY
        )
        assert status.is_available is True

    def test_component_status_is_available_degraded(self):
        """Test that DEGRADED state makes component available."""
        status = ComponentStatus(
            name="test",
            component_type=ComponentType.OPTIONAL,
            state=ComponentState.DEGRADED
        )
        assert status.is_available is True

    def test_component_status_is_available_failed(self):
        """Test that FAILED state does not make component available."""
        status = ComponentStatus(
            name="test",
            component_type=ComponentType.OPTIONAL,
            state=ComponentState.FAILED
        )
        assert status.is_available is False

    def test_component_status_is_healthy_ready(self):
        """Test that READY state makes component healthy."""
        status = ComponentStatus(
            name="test",
            component_type=ComponentType.OPTIONAL,
            state=ComponentState.READY
        )
        assert status.is_healthy is True

    def test_component_status_is_healthy_degraded(self):
        """Test that DEGRADED state does not make component healthy."""
        status = ComponentStatus(
            name="test",
            component_type=ComponentType.OPTIONAL,
            state=ComponentState.DEGRADED
        )
        assert status.is_healthy is False

    def test_component_status_is_failed_failed(self):
        """Test that FAILED state makes component failed."""
        status = ComponentStatus(
            name="test",
            component_type=ComponentType.OPTIONAL,
            state=ComponentState.FAILED
        )
        assert status.is_failed is True

    def test_component_status_is_failed_skipped(self):
        """Test that SKIPPED state makes component failed."""
        status = ComponentStatus(
            name="test",
            component_type=ComponentType.OPTIONAL,
            state=ComponentState.SKIPPED
        )
        assert status.is_failed is True

    def test_component_status_to_dict(self):
        """Test serialization to dictionary."""
        status = ComponentStatus(
            name="test",
            component_type=ComponentType.REQUIRED,
            state=ComponentState.READY,
            error="test error",
            duration_seconds=1.5
        )
        result = status.to_dict()
        expected = {
            "name": "test",
            "type": "required",
            "state": "ready",
            "available": True,
            "healthy": True,
            "error": "test error",
            "duration_seconds": 1.5,
        }
        assert result == expected
