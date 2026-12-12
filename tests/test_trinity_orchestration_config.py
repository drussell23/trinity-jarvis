# [Ouroboros] Modified by Ouroboros (op=op-01a16873-) at 2026-10-23 11:12 UTC
# Reason: `backend/core/trinity_orchestration_config.py` has no corresponding test module. CREATE `tests/test_trinity_orchestratio

from __future__ import annotations
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict
from unittest import mock
import pytest
from backend.core.trinity_orchestration_config import (
    ComponentType,
    ComponentTimeoutProfile,
    TrinityOrchestrationConfig,
    get_orchestration_config,
    reset_orchestration_config,
    get_adaptive_timeout,
    is_global_startup_phase,
    should_trigger_emergency_degradation,
)


class TestTrinityOrchestrationConfig:
    def test_import_smoke(self):
        # Ensure the module can be imported without errors
        assert ComponentType is not None
        assert ComponentTimeoutProfile is not None
        assert TrinityOrchestrationConfig is not None
        assert get_orchestration_config is not None
        assert reset_orchestration_config is not None
        assert get_adaptive_timeout is not None
        assert is_global_startup_phase is not None
        assert should_trigger_emergency_degradation is not None

    def test_get_profile(self):
        config = TrinityOrchestrationConfig()
        profile = config.get_profile(ComponentType.JARVIS_BODY)
        assert isinstance(profile, ComponentTimeoutProfile)
        assert profile.startup_timeout == 60.0

    def test_get_profile_by_name(self):
        config = TrinityOrchestrationConfig()
        profile = config.get_profile_by_name("jarvis-body")
        assert isinstance(profile, ComponentTimeoutProfile)
        assert profile.startup_timeout == 60.0

    def test_is_in_startup_grace_period(self):
        config = TrinityOrchestrationConfig()
        # Test within grace period
        assert config.is_in_startup_grace_period(ComponentType.JARVIS_BODY, startup_time=100.0, current_time=200.0) is True
        # Test outside grace period
        assert config.is_in_startup_grace_period(ComponentType.JARVIS_BODY, startup_time=100.0, current_time=300.0) is False


    def test_get_adaptive_timeout(self):
        # Test with default parameters
        timeout = get_adaptive_timeout("jarvis-body")
        assert isinstance(timeout, float)
        assert timeout > 0.0

        # Test with startup=True
        timeout = get_adaptive_timeout("jarvis-prime", is_startup=True)
        assert isinstance(timeout, float)
        assert timeout > 0.0

    def test_is_global_startup_phase(self):
        # Test when not in startup phase
        result = is_global_startup_phase(100.0)
        assert isinstance(result, bool)


    def test_reset_orchestration_config(self):
        # Test reset function
        config1 = get_orchestration_config()
        reset_orchestration_config()
        config2 = get_orchestration_config()
        assert config1 is not config2  # Should be different instances


    def test_component_profile_defaults(self):
        # Test that all component profiles have proper defaults
        config = TrinityOrchestrationConfig()
        
        for comp_type in ComponentType:
            profile = config.get_profile(comp_type)
            assert isinstance(profile, ComponentTimeoutProfile)
            assert profile.startup_timeout > 0
            assert profile.health_check_timeout > 0
            assert profile.heartbeat_stale >= profile.health_check_timeout * 2
            assert profile.heartbeat_dead >= profile.heartbeat_stale
            assert profile.startup_grace_period >= profile.startup_timeout
            assert profile.retry_attempts >= 0
            assert profile.retry_delay >= 0
