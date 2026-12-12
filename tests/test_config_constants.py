# [Ouroboros] Modified by Ouroboros (op=op-01a16964-) at 2026-10-23 15:34 UTC
# Reason: `backend/core/config_constants.py` has no corresponding test module. CREATE `tests/test_config_constants.py` containing 

from __future__ import annotations
import os
import pytest
from backend.core.config_constants import (
    BACKEND_PORT,
    FRONTEND_PORT,
    LOADING_SERVER_PORT,
    LOADING_SERVER_HTTP_PORT,
    WEBSOCKET_PORT,
    JARVIS_PRIME_PORT,
    INVINCIBLE_NODE_PORT,
    SHUTDOWN_TIMEOUT,
    SERVICE_SHUTDOWN_TIMEOUT,
    BACKGROUND_TASK_CLEANUP_TIMEOUT,
    CLEAN_SLATE_TIMEOUT,
    LOADING_EXPERIENCE_TIMEOUT,
    RESOURCE_CHECK_TIMEOUT,
    BACKEND_STARTUP_TIMEOUT,
    TRINITY_TIMEOUT,
    ENTERPRISE_SERVICE_TIMEOUT,
    HEALTH_CHECK_TIMEOUT,
    HEALTH_CHECK_INTERVAL,
    GCP_PROBE_TIMEOUT,
    GCP_RECOVERY_TIMEOUT,
    PROGRESS_POLL_INTERVAL,
    PROGRESS_HEARTBEAT_INTERVAL,
    PHASE_HOLD_HARD_CAP,
    SPAWN_ADMISSION_MIN_GB,
    PLANNED_ML_GB,
    MEMORY_PRESSURE_THRESHOLD,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RETRY_DELAY,
    BACKEND_URL,
    FRONTEND_URL,
)


def test_import_smoke_test():
    """Ensure all constants can be imported without error."""
    assert BACKEND_PORT is not None
    assert FRONTEND_PORT is not None
    assert LOADING_SERVER_PORT is not None
    assert LOADING_SERVER_HTTP_PORT is not None
    assert WEBSOCKET_PORT is not None
    assert JARVIS_PRIME_PORT is not None
    assert INVINCIBLE_NODE_PORT is not None
    assert SHUTDOWN_TIMEOUT is not None
    assert SERVICE_SHUTDOWN_TIMEOUT is not None
    assert BACKGROUND_TASK_CLEANUP_TIMEOUT is not None
    assert CLEAN_SLATE_TIMEOUT is not None
    assert LOADING_EXPERIENCE_TIMEOUT is not None
    assert RESOURCE_CHECK_TIMEOUT is not None
    assert BACKEND_STARTUP_TIMEOUT is not None
    assert TRINITY_TIMEOUT is not None
    assert ENTERPRISE_SERVICE_TIMEOUT is not None
    assert HEALTH_CHECK_TIMEOUT is not None
    assert HEALTH_CHECK_INTERVAL is not None
    assert GCP_PROBE_TIMEOUT is not None
    assert GCP_RECOVERY_TIMEOUT is not None
    assert PROGRESS_POLL_INTERVAL is not None
    assert PROGRESS_HEARTBEAT_INTERVAL is not None
    assert PHASE_HOLD_HARD_CAP is not None
    assert SPAWN_ADMISSION_MIN_GB is not None
    assert PLANNED_ML_GB is not None
    assert MEMORY_PRESSURE_THRESHOLD is not None
    assert DEFAULT_MAX_RETRIES is not None
    assert DEFAULT_RETRY_DELAY is not None
    assert BACKEND_URL is not None
    assert FRONTEND_URL is not None


def test_env_int_fallbacks():
    """Test _env_int fallback behavior."""
    with pytest.MonkeyPatch().context() as mp:
        # Set only the fallback key
        mp.setenv("BACKEND_PORT", "8080")
        # Clear primary key
        mp.delenv("JARVIS_BACKEND_PORT", raising=False)
        
        # Re-import to trigger re-evaluation
        import importlib
        import backend.core.config_constants
        importlib.reload(backend.core.config_constants)
        
        # Should use fallback
        assert backend.core.config_constants.BACKEND_PORT == 8080


def test_env_int_default_used_when_unset():
    """Test that _env_int returns default when no keys are set."""
    with pytest.MonkeyPatch().context() as mp:
        # Clear all relevant env vars
        mp.delenv("JARVIS_BACKEND_PORT", raising=False)
        mp.delenv("BACKEND_PORT", raising=False)
        mp.delenv("JARVIS_API_PORT", raising=False)
        mp.delenv("JARVIS_PORT", raising=False)
        
        # Re-import to trigger re-evaluation
        import importlib
        import backend.core.config_constants
        importlib.reload(backend.core.config_constants)
        
        # Should use default
        assert backend.core.config_constants.BACKEND_PORT == 8010


def test_env_int_non_numeric_fallback():
    """Test that _env_int falls back when primary key is non-numeric."""
    with pytest.MonkeyPatch().context() as mp:
        # Set primary key to non-numeric value
        mp.setenv("JARVIS_BACKEND_PORT", "not_a_number")
        # Set fallback to numeric
        mp.setenv("BACKEND_PORT", "8080")
        
        # Re-import to trigger re-evaluation
        import importlib
        import backend.core.config_constants
        importlib.reload(backend.core.config_constants)
        
        # Should use fallback
        assert backend.core.config_constants.BACKEND_PORT == 8080


def test_env_float_default_used_when_unset():
    """Test that _env_float returns default when env var is unset."""
    with pytest.MonkeyPatch().context() as mp:
        # Clear the env var
        mp.delenv("JARVIS_SHUTDOWN_TIMEOUT", raising=False)
        
        # Re-import to trigger re-evaluation
        import importlib
        import backend.core.config_constants
        importlib.reload(backend.core.config_constants)
        
        # Should use default
        assert backend.core.config_constants.SHUTDOWN_TIMEOUT == 30.0


def test_env_float_non_numeric_fallback():
    """Test that _env_float falls back when env var is non-numeric."""
    with pytest.MonkeyPatch().context() as mp:
        # Set to non-numeric value
        mp.setenv("JARVIS_SHUTDOWN_TIMEOUT", "not_a_number")
        
        # Re-import to trigger re-evaluation
        import importlib
        import backend.core.config_constants
        importlib.reload(backend.core.config_constants)
        
        # Should use default
        assert backend.core.config_constants.SHUTDOWN_TIMEOUT == 30.0
