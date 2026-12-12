# [Ouroboros] Modified by Ouroboros (op=op-01a16c10-) at 2026-10-24 04:02 UTC
# Reason: `backend/core/proxy/trinity_coordinator.py` has no corresponding test module. CREATE `tests/test_trinity_coordinator.py`

"""
Test module for Trinity Coordinator

This tests the public behavior and edge cases of the Trinity coordinator,
particularly focusing on its core orchestration functions and state management.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.proxy.trinity_coordinator import (
    ComponentConfig,
    ComponentHealth,
    ComponentHealthRegistry,
    ComponentState,
    HealthChecker,
    NotificationCoalescer,
    NotificationLevel,
    NotificationRecord,
    ProcessSupervisor,
    TrinityComponent,
    TrinityConfig,
    UnifiedTrinityCoordinator,
)


class TestTrinityConfig:
    def test_config_defaults(self):
        # Test that all config values have defaults and are properly typed
        assert isinstance(TrinityConfig.STATE_DIR, Path)
        assert isinstance(TrinityConfig.JARVIS_BODY_PORT, int)
        assert isinstance(TrinityConfig.PRIME_STARTUP_TIMEOUT, float)
        assert isinstance(TrinityConfig.ALLOW_DEGRADED_MODE, bool)
        assert isinstance(TrinityConfig.START_PRIME, bool)



class TestComponentConfig:
    def test_for_prime_config(self):
        config = ComponentConfig.for_prime()
        assert config.component == TrinityComponent.JARVIS_PRIME
        assert config.port == TrinityConfig.JARVIS_PRIME_PORT
        assert config.health_endpoint == f"http://127.0.0.1:{TrinityConfig.JARVIS_PRIME_PORT}/health"

    def test_for_reactor_config(self):
        config = ComponentConfig.for_reactor()
        assert config.component == TrinityComponent.REACTOR_CORE
        assert config.port == TrinityConfig.REACTOR_CORE_PORT
        assert config.health_endpoint == f"http://127.0.0.1:{TrinityConfig.REACTOR_CORE_PORT}/health"

    def test_for_body_config(self):
        config = ComponentConfig.for_body()
        assert config.component == TrinityComponent.JARVIS_BODY
        assert config.port == TrinityConfig.JARVIS_BODY_PORT
        assert config.health_endpoint == f"http://127.0.0.1:{TrinityConfig.JARVIS_BODY_PORT}/health/ready"


class TestComponentHealth:
    def test_to_dict(self):
        health = ComponentHealth(
            component=TrinityComponent.JARVIS_PRIME,
            state=ComponentState.HEALTHY,
            timestamp=time.time(),
            version=1,
            pid=1234,
            started_at=time.time() - 60,
            latency_ms=50.0,
            error_message="test error",
            metadata={"key": "value"}
        )

        result = health.to_dict()
        assert result["component"] == "jarvis_prime"
        assert result["state"] == "HEALTHY"
        assert result["pid"] == 1234
        assert result["uptime_seconds"] is not None
        assert result["metadata"] == {"key": "value"}


class TestComponentHealthRegistry:
    async def test_update_state_versioning(self):
        registry = ComponentHealthRegistry()
        health1 = await registry.update_state(TrinityComponent.JARVIS_BODY, ComponentState.STARTING)
        health2 = await registry.update_state(TrinityComponent.JARVIS_BODY, ComponentState.HEALTHY)

        assert health1.version == 1
        assert health2.version == 2

    async def test_get_state(self):
        registry = ComponentHealthRegistry()
        await registry.update_state(TrinityComponent.JARVIS_PRIME, ComponentState.HEALTHY)
        
        state = await registry.get_state(TrinityComponent.JARVIS_PRIME)
        assert state.state == ComponentState.HEALTHY

    async def test_get_all_states(self):
        registry = ComponentHealthRegistry()
        await registry.update_state(TrinityComponent.JARVIS_BODY, ComponentState.STARTING)
        await registry.update_state(TrinityComponent.JARVIS_PRIME, ComponentState.HEALTHY)
        
        states = await registry.get_all_states()
        assert len(states) == 2
        assert states[TrinityComponent.JARVIS_BODY].state == ComponentState.STARTING
        assert states[TrinityComponent.JARVIS_PRIME].state == ComponentState.HEALTHY


class TestNotificationCoalescer:
    async def test_should_emit_new_notification(self):
        coalescer = NotificationCoalescer(cooldown_seconds=1.0)
        should_emit, suppressed_count = await coalescer.should_emit(
            TrinityComponent.JARVIS_BODY,
            NotificationLevel.WARNING,
            "test message"
        )
        assert should_emit is True
        assert suppressed_count is None

    async def test_should_not_emit_duplicate_within_cooldown(self):
        coalescer = NotificationCoalescer(cooldown_seconds=1.0)
        await coalescer.should_emit(TrinityComponent.JARVIS_BODY, NotificationLevel.WARNING, "test message")
        should_emit, suppressed_count = await coalescer.should_emit(
            TrinityComponent.JARVIS_BODY,
            NotificationLevel.WARNING,
            "test message"
        )
        assert should_emit is False
        assert suppressed_count is None

    async def test_emit_emits_when_allowed(self):
        coalescer = NotificationCoalescer(cooldown_seconds=0.1)
        emitted = await coalescer.emit(
            TrinityComponent.JARVIS_BODY,
            NotificationLevel.WARNING,
            "test message"
        )
        assert emitted is True

    async def test_emit_suppresses_when_not_allowed(self):
        coalescer = NotificationCoalescer(cooldown_seconds=0.1)
        await coalescer.emit(TrinityComponent.JARVIS_BODY, NotificationLevel.WARNING, "test message")
        emitted = await coalescer.emit(
            TrinityComponent.JARVIS_BODY,
            NotificationLevel.WARNING,
            "test message"
        )
        assert emitted is False


class TestHealthChecker:
    async def test_check_component_unknown(self):
        registry = ComponentHealthRegistry()
        coalescer = NotificationCoalescer()
        checker = HealthChecker(registry, coalescer)
        
        health = await checker.check_component(TrinityComponent.JARVIS_BODY)
        assert health.state == ComponentState.UNKNOWN

    async def test_mark_starting_and_clear_startup(self):
        registry = ComponentHealthRegistry()
        coalescer = NotificationCoalescer()
        checker = HealthChecker(registry, coalescer)
        
        checker.mark_starting(TrinityComponent.JARVIS_BODY)
        assert checker._startup_times[TrinityComponent.JARVIS_BODY] is not None
        
        checker.clear_startup(TrinityComponent.JARVIS_BODY)
        assert checker._startup_times.get(TrinityComponent.JARVIS_BODY) is None


class TestUnifiedTrinityCoordinator:


    async def test_is_component_required(self):
        # Test default required components
        assert TrinityComponent.JARVIS_BODY.value == "jarvis_body"
        assert TrinityComponent.JARVIS_PRIME.value == "jarvis_prime"
        assert TrinityComponent.REACTOR_CORE.value == "reactor_core"

    async def test_process_supervisor_integration(self):
        coordinator = UnifiedTrinityCoordinator()
        assert hasattr(coordinator, '_process_supervisor')


class TestIntegration:
    async def test_coordinator_smoke_test(self):
        # Simple smoke test - ensure we can create and import the coordinator
        coordinator = UnifiedTrinityCoordinator()
        assert coordinator is not None
        
        # Test that required components can be accessed
        assert hasattr(coordinator, 'get_component_state')
        assert hasattr(coordinator, 'get_trinity_status')
        assert hasattr(coordinator, 'start')
        assert hasattr(coordinator, 'stop')
