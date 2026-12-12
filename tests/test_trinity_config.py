# [Ouroboros] Modified by Ouroboros (op=op-01a16929-) at 2026-10-23 14:30 UTC
# Reason: `backend/core/trinity_config.py` has no corresponding test module. CREATE `tests/test_trinity_config.py` containing focu

import os
from pathlib import Path
from unittest.mock import patch, MagicMock

from backend.core.trinity_config import (
    get_config,
    TrinityConfig,
    ComponentType,
    ServiceEndpoint,
    TimeoutConfig,
    RetryConfig,
    CircuitBreakerConfig,
    DeadLetterQueueConfig,
    HealthMonitorConfig,
)


def test_import_smoke_test():
    """Test that all imports work correctly."""
    assert get_config is not None
    assert TrinityConfig is not None
    assert ComponentType is not None
    assert ServiceEndpoint is not None
    assert TimeoutConfig is not None
    assert RetryConfig is not None
    assert CircuitBreakerConfig is not None
    assert DeadLetterQueueConfig is not None
    assert HealthMonitorConfig is not None


def test_get_config_returns_singleton():
    """Test that get_config returns the same instance on subsequent calls."""
    config1 = get_config()
    config2 = get_config()
    assert config1 is config2


def test_trinity_config_defaults():
    """Test TrinityConfig default values."""
    config = TrinityConfig()
    
    # Test base directory defaults
    from backend.core.state_dirs import get as _state_dirs
    assert config.trinity_dir == _state_dirs().data_dir / "trinity"      # under the data folder
    
    # Test feature flags
    assert config.enabled is True
    assert config.debug_mode is False
    
    # Test service endpoints default values
    assert config.jarvis_endpoint.host == "localhost"
    assert config.jarvis_endpoint.port == 8010
    assert config.jarvis_endpoint.health_path == "/health/ping"
    
    assert config.jarvis_prime_endpoint.host == "localhost"
    assert config.jarvis_prime_endpoint.port == 8000
    assert config.jarvis_prime_endpoint.health_path == "/health"
    
    assert config.reactor_core_endpoint.host == "localhost"
    assert config.reactor_core_endpoint.port == 8090
    assert config.reactor_core_endpoint.health_path == "/health"
    
    # Test sub-configurations
    assert isinstance(config.timeouts, TimeoutConfig)
    assert isinstance(config.retry, RetryConfig)
    assert isinstance(config.circuit_breaker, CircuitBreakerConfig)
    assert isinstance(config.dlq, DeadLetterQueueConfig)
    assert isinstance(config.health, HealthMonitorConfig)




def test_trinity_config_properties():
    """Test TrinityConfig convenience properties."""
    config = TrinityConfig()
    
    # Test directory properties
    assert isinstance(config.commands_dir, Path)
    assert str(config.commands_dir).endswith("commands")
    assert isinstance(config.heartbeats_dir, Path)
    assert str(config.heartbeats_dir).endswith("heartbeats")
    assert isinstance(config.components_dir, Path)
    assert str(config.components_dir).endswith("components")
    assert isinstance(config.responses_dir, Path)
    assert str(config.responses_dir).endswith("responses")
    assert isinstance(config.dlq_dir, Path)
    assert str(config.dlq_dir).endswith("dlq")
    assert isinstance(config.state_file, Path)
    assert str(config.state_file).endswith("orchestrator_state.json")


def test_get_endpoint_function():
    """Test get_endpoint function."""
    config = TrinityConfig()
    
    # Test getting each endpoint
    jarvis_endpoint = config.get_endpoint(ComponentType.JARVIS_BODY)
    assert jarvis_endpoint is config.jarvis_endpoint
    
    prime_endpoint = config.get_endpoint(ComponentType.JARVIS_PRIME)
    assert prime_endpoint is config.jarvis_prime_endpoint
    
    reactor_endpoint = config.get_endpoint(ComponentType.REACTOR_CORE)
    assert reactor_endpoint is config.reactor_core_endpoint


def test_to_dict_function():
    """Test to_dict function."""
    config = TrinityConfig()
    
    dict_config = config.to_dict()
    
    # Test basic structure
    assert 'trinity_dir' in dict_config
    assert 'enabled' in dict_config
    assert 'debug_mode' in dict_config
    assert 'jarvis' in dict_config
    assert 'jarvis_prime' in dict_config
    assert 'reactor_core' in dict_config
    assert 'timeouts' in dict_config
    assert 'retry' in dict_config
    
    # Test nested structures
    assert 'file_operation' in dict_config['timeouts']
    assert 'max_retries' in dict_config['retry']
    assert 'initial_delay' in dict_config['retry']


def test_retry_config_get_delay():
    """Test RetryConfig.get_delay method with edge cases."""
    config = RetryConfig(
        initial_delay=0.1,
        max_delay=1.0,
        jitter_factor=0.0  # No jitter for predictable tests
    )
    
    # Test first few attempts
    assert config.get_delay(0) == 0.1  # First attempt
    assert config.get_delay(1) == 0.2  # Second attempt (0.1 * 2)
    assert config.get_delay(2) == 0.4  # Third attempt (0.2 * 2)
    assert config.get_delay(3) == 0.8  # Fourth attempt (0.4 * 2)
    assert config.get_delay(4) == 1.0  # Fifth attempt (capped at max_delay)


def test_circuit_breaker_config_defaults():
    """Test CircuitBreakerConfig default values."""
    config = CircuitBreakerConfig()
    
    assert config.failure_threshold == 5
    assert config.success_threshold == 3
    assert config.timeout_seconds == 30.0
    assert config.half_open_max_requests == 3


def test_circuit_breaker_config_env_override():
    """Test CircuitBreakerConfig environment variable overrides."""
    with patch.dict(os.environ, {
        'TRINITY_CIRCUIT_BREAKER_THRESHOLD': '10',
        'TRINITY_CIRCUIT_BREAKER_RESET': '60.0',
        'TRINITY_CIRCUIT_BREAKER_SUCCESS_THRESHOLD': '5',
        'TRINITY_CIRCUIT_BREAKER_HALF_OPEN_MAX': '7',
    }):
        config = CircuitBreakerConfig()
        
        assert config.failure_threshold == 10
        assert config.timeout_seconds == 60.0
        assert config.success_threshold == 5
        assert config.half_open_max_requests == 7