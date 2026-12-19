"""
Tests for startup resilience utilities.

Tests cover:
- Health check factory functions
- Health probe factory functions
- Background recovery factory functions
- StartupResilience coordinator
- Integration scenarios
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.resilience.startup import (
    StartupResilienceConfig,
    StartupResilience,
    create_docker_health_check,
    create_docker_health_probe,
    create_docker_recovery,
)
from backend.core.resilience.types import RecoveryState


# =============================================================================
# FIXTURES
# =============================================================================

def _docker_daemon(*, answering: bool):
    """The Docker daemon as the ONE probe reports it
    (``container_runtime.daemon_responsive``): no test here runs ``docker``."""
    return patch("backend.core.container_runtime.daemon_responsive", AsyncMock(return_value=answering))


@pytest.fixture(autouse=True)
def _boot_may_not_start_docker(monkeypatch):
    """The default: boot does not start Docker (JARVIS_DOCKER_AUTO_START unset)."""
    monkeypatch.delenv("JARVIS_DOCKER_AUTO_START", raising=False)
    monkeypatch.delenv("DOCKER_AUTO_START", raising=False)


@pytest.fixture
def mock_logger():
    """Create a mock logger."""
    logger = MagicMock()
    logger.info = MagicMock()
    logger.warning = MagicMock()
    logger.debug = MagicMock()
    return logger


@pytest.fixture
def config():
    """Create test configuration with shorter timeouts."""
    return StartupResilienceConfig(
        docker_check_timeout=1.0,
        docker_cache_ttl=5.0,
        docker_unhealthy_threshold=2,
        docker_recovery_base_delay=0.1,
        docker_recovery_max_delay=1.0,
        docker_recovery_max_attempts=3,
    )


# =============================================================================
# HEALTH CHECK FACTORY TESTS
# =============================================================================

class TestDockerHealthCheck:
    """Tests for Docker health check factory."""

    @pytest.mark.asyncio
    async def test_healthy_docker(self):
        """A daemon that answers the one probe is healthy."""
        check = create_docker_health_check(timeout=5.0)
        with _docker_daemon(answering=True) as probe:
            assert await check() is True
        probe.assert_awaited_once_with(5.0)          # the caller's timeout, to container_runtime's probe

    @pytest.mark.asyncio
    async def test_unhealthy_docker(self):
        """A daemon that does not answer (absent, hung, not installed) is not."""
        check = create_docker_health_check(timeout=5.0)
        with _docker_daemon(answering=False):
            assert await check() is False

    @pytest.mark.asyncio
    async def test_a_probe_that_fails_is_unhealthy_never_an_exception(self):
        check = create_docker_health_check(timeout=5.0)
        with patch("backend.core.container_runtime.daemon_responsive", AsyncMock(side_effect=OSError("no docker"))):
            assert await check() is False

    @pytest.mark.asyncio
    async def test_the_check_creates_no_process_of_its_own(self):
        """It had its own ``docker info``, created on the event loop (0.89 s
        of the loop held in one boot); there is one probe, in container_runtime."""
        check = create_docker_health_check(timeout=5.0)
        with _docker_daemon(answering=True), \
                patch("asyncio.create_subprocess_exec", side_effect=AssertionError("spawned on the loop")):
            assert await check() is True


# =============================================================================
# HEALTH PROBE FACTORY TESTS
# =============================================================================

class TestDockerHealthProbe:
    """Tests for Docker health probe factory."""

    @pytest.mark.asyncio
    async def test_probe_creation(self, config):
        """Test that probe is created with correct configuration."""
        probe = create_docker_health_probe(config=config)

        assert probe.cache_ttl == config.docker_cache_ttl
        assert probe.unhealthy_threshold == config.docker_unhealthy_threshold

    @pytest.mark.asyncio
    async def test_probe_with_callbacks(self, config):
        """Test probe with callbacks."""
        unhealthy_called = False
        healthy_called = False

        async def on_unhealthy():
            nonlocal unhealthy_called
            unhealthy_called = True

        async def on_healthy():
            nonlocal healthy_called
            healthy_called = True

        probe = create_docker_health_probe(
            config=config,
            on_unhealthy=on_unhealthy,
            on_healthy=on_healthy,
        )

        assert probe.on_unhealthy is not None
        assert probe.on_healthy is not None


# =============================================================================
# BACKGROUND RECOVERY FACTORY TESTS
# =============================================================================

class TestDockerRecovery:
    """Tests for Docker recovery factory."""

    @pytest.mark.asyncio
    async def test_recovery_creation(self, config):
        """Test that recovery is created with correct configuration."""
        recovery = create_docker_recovery(config=config)

        assert recovery.config.base_delay == config.docker_recovery_base_delay
        assert recovery.config.max_delay == config.docker_recovery_max_delay
        assert recovery.config.max_attempts == config.docker_recovery_max_attempts

    @pytest.mark.asyncio
    async def test_recovery_with_callbacks(self, config):
        """Test recovery with callbacks."""
        success_called = False
        paused_called = False

        async def on_success():
            nonlocal success_called
            success_called = True

        async def on_paused():
            nonlocal paused_called
            paused_called = True

        recovery = create_docker_recovery(
            config=config,
            on_success=on_success,
            on_paused=on_paused,
        )

        assert recovery.on_success is not None
        assert recovery.on_paused is not None


# =============================================================================
# STARTUP RESILIENCE COORDINATOR TESTS
# =============================================================================

class TestStartupResilience:
    """Tests for StartupResilience coordinator."""

    @pytest.mark.asyncio
    async def test_start_and_stop(self, mock_logger, config):
        """Test starting and stopping the coordinator."""
        resilience = StartupResilience(logger=mock_logger, config=config)

        await resilience.start()
        assert resilience._started is True
        assert resilience._docker_probe is not None

        await resilience.stop()
        assert resilience._started is False

    @pytest.mark.asyncio
    async def test_check_docker_healthy(self, mock_logger, config):
        """Test checking Docker when healthy."""
        resilience = StartupResilience(logger=mock_logger, config=config)
        await resilience.start()

        with _docker_daemon(answering=True):
            result = await resilience.check_docker(force=True)
            assert result is True

        await resilience.stop()

    @pytest.mark.asyncio
    async def test_check_docker_unhealthy_starts_recovery_where_boot_may_start_it(
            self, mock_logger, config, monkeypatch):
        """Configured to start Docker at boot: an absent daemon is recovered."""
        monkeypatch.setenv("JARVIS_DOCKER_AUTO_START", "true")
        resilience = StartupResilience(logger=mock_logger, config=config)
        await resilience.start()

        with _docker_daemon(answering=False):
            # First check - should trigger recovery
            result = await resilience.check_docker(force=True)
            assert result is False

            # Give a moment for recovery to start
            await asyncio.sleep(0.1)

            # Recovery should be started
            assert resilience._docker_recovery is not None
            assert resilience._docker_recovery.state in (RecoveryState.RECOVERING, RecoveryState.IDLE)

        await resilience.stop()

    @pytest.mark.asyncio
    async def test_check_docker_unhealthy_starts_nothing_by_default(self, mock_logger, config):
        """An absent daemon is an answer, not a job: nothing exists that could
        launch Docker Desktop (it was launched at every boot, 2026-11-16)."""
        resilience = StartupResilience(logger=mock_logger, config=config)
        await resilience.start()

        with _docker_daemon(answering=False):
            assert await resilience.check_docker(force=True) is False
            await asyncio.sleep(0.05)
            assert resilience._docker_recovery is None

        await resilience.stop()

    @pytest.mark.asyncio
    async def test_get_status(self, mock_logger, config):
        """Test getting status of all components."""
        resilience = StartupResilience(logger=mock_logger, config=config)
        await resilience.start()

        status = resilience.get_status()

        assert status["started"] is True
        assert set(status) == {"started", "docker"}

        await resilience.stop()

    @pytest.mark.asyncio
    async def test_notify_conditions_changed(self, mock_logger, config):
        """Test notifying conditions changed."""
        resilience = StartupResilience(logger=mock_logger, config=config)
        await resilience.start()

        resilience._recovery_pause_deadlines["docker"] = time.monotonic() + 30.0

        # This should not raise
        resilience.notify_conditions_changed()
        assert resilience._recovery_pause_deadlines == {}

        await resilience.stop()

    @pytest.mark.asyncio
    async def test_idempotent_start_stop(self, mock_logger, config):
        """Test that start/stop are idempotent."""
        resilience = StartupResilience(logger=mock_logger, config=config)

        # Multiple starts should be safe
        await resilience.start()
        await resilience.start()
        assert resilience._started is True

        # Multiple stops should be safe
        await resilience.stop()
        await resilience.stop()
        assert resilience._started is False


# =============================================================================
# INTEGRATION TESTS
# =============================================================================

class TestIntegration:
    """Integration tests for startup resilience."""

    @pytest.mark.asyncio
    async def test_graceful_degradation(self, mock_logger, config):
        """Test graceful degradation when services are unavailable."""
        resilience = StartupResilience(logger=mock_logger, config=config)
        await resilience.start()

        # Mock all services as unavailable
        with _docker_daemon(answering=False):
            # Check Docker - should be False but not raise
            docker_ok = await resilience.check_docker(force=True)
            assert docker_ok is False

        # The system should continue functioning
        status = resilience.get_status()
        assert status["started"] is True

        await resilience.stop()


# =============================================================================
# CONFIG TESTS
# =============================================================================

class TestStartupResilienceConfig:
    """Tests for StartupResilienceConfig."""

    def test_default_values(self):
        """Test default configuration values."""
        config = StartupResilienceConfig()

        assert config.docker_check_timeout == 5.0
        assert config.docker_cache_ttl == 30.0
        assert config.docker_unhealthy_threshold == 3
        assert config.docker_recovery_enabled is True
        assert not hasattr(config, "ollama_check_timeout")
        assert not hasattr(config, "invincible_node_check_timeout")
        assert not hasattr(config, "local_llm_upgrade_interval")

    def test_custom_values(self):
        """Test custom configuration values."""
        config = StartupResilienceConfig(
            docker_check_timeout=10.0,
            docker_recovery_enabled=False,
        )

        assert config.docker_check_timeout == 10.0
        assert config.docker_recovery_enabled is False
