# [Ouroboros] Modified by Ouroboros (op=op-01a16aea-) at 2026-10-23 22:43 UTC
# Reason: `backend/core/trinity_integrator.py` has no corresponding test module. CREATE `tests/test_trinity_integrator.py` contain

from __future__ import annotations
import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.core.trinity_integrator import (
    ConfigRegistry,
    get_config,
    DiscoveryStrategy,
    DiscoveryResult,
    IntelligentRepoDiscovery,
    get_repo_discovery,
    ResourceRequirements,
    LaunchConfig,
    ResourceAwareLauncher,
    get_resource_aware_launcher,
)

class TestTrinityIntegrator:
    def test_import_smoke(self):
        """Verify the module can be imported without errors."""
        assert True  # If we reach here, import succeeded

    def test_config_registry_defaults(self):
        """Test ConfigRegistry default values."""
        config = ConfigRegistry()
        assert config.get("TRINITY_STARTUP_TIMEOUT") == 120.0
        assert config.get("TRINITY_HEALTH_INTERVAL") == 30.0
        assert config.get("TRINITY_CRASH_MAX_RESTARTS") == 5
        assert config.get("TRINITY_SUPERVISOR_CHECK_INTERVAL") == 5.0
        assert config.get("TRINITY_RESOURCE_PORT_POOL_START") == 8000
        assert config.get("TRINITY_TRACING_ENABLED") is True
        assert config.get("TRINITY_HEALTH_ANOMALY_THRESHOLD") == 0.8
        assert config.get("TRINITY_CIRCUIT_FAILURE_THRESHOLD") == 5
        assert config.get("TRINITY_THROTTLE_MAX_CONCURRENT") == 100




    def test_discovery_result_structure(self):
        """Test DiscoveryResult dataclass structure."""
        result = DiscoveryResult(
            path=Path("/test/path"),
            strategy_used=DiscoveryStrategy.ENVIRONMENT,
            confidence=0.95,
            discovery_time_ms=123.4,
            error="test error",
            alternatives=[Path("/alt/path1"), Path("/alt/path2")]
        )
        
        assert result.path == Path("/test/path")
        assert result.strategy_used == DiscoveryStrategy.ENVIRONMENT
        assert result.confidence == 0.95
        assert result.discovery_time_ms == 123.4
        assert result.error == "test error"
        assert len(result.alternatives) == 2

    def test_resource_requirements_defaults(self):
        """Test ResourceRequirements default values."""
        reqs = ResourceRequirements()
        assert reqs.min_memory_mb == 512
        assert reqs.recommended_memory_mb == 2048
        assert reqs.min_cpu_percent == 10.0
        assert reqs.recommended_cpu_percent == 25.0
        assert reqs.required_ports == []

    def test_resource_requirements_custom(self):
        """Test ResourceRequirements with custom values."""
        reqs = ResourceRequirements(
            min_memory_mb=1024,
            recommended_memory_mb=4096,
            min_cpu_percent=20.0,
            required_ports=[8080, 8081]
        )
        
        assert reqs.min_memory_mb == 1024
        assert reqs.recommended_memory_mb == 4096
        assert reqs.min_cpu_percent == 20.0
        assert reqs.required_ports == [8080, 8081]

    def test_launch_config_defaults(self):
        """Test LaunchConfig default values."""
        config = LaunchConfig(
            repo_id="jarvis_prime",
            component_name="jprime",
            entry_point="main.py"
        )
        
        assert config.repo_id == "jarvis_prime"
        assert config.component_name == "jprime"
        assert config.entry_point == "main.py"
        assert config.port is None
        assert config.extra_args == []
        assert config.env_vars == {}
        assert config.resources.min_memory_mb == 512
        assert config.max_retries == 3
        assert config.retry_backoff_base == 2.0
        assert config.health_check_url is None
        assert config.health_check_timeout == 30.0
        assert config.startup_timeout == 60.0

    def test_get_config_singleton(self):
        """Test that get_config returns the same instance."""
        config1 = get_config()
        config2 = get_config()
        assert config1 is config2

    @pytest.mark.asyncio
    async def test_intelligent_repo_discovery_smoke(self):
        """Test IntelligentRepoDiscovery instantiation and basic methods."""
        discovery = IntelligentRepoDiscovery()
        assert discovery is not None
        
        # Test that discover_all returns a dict (it should be callable)
        result = await discovery.discover_all()
        assert isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_get_repo_discovery_singleton(self):
        """Test get_repo_discovery returns the same instance."""
        discovery1 = await get_repo_discovery()
        discovery2 = await get_repo_discovery()
        assert discovery1 is discovery2