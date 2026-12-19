"""
Startup Resilience Utilities - JARVIS-Specific Startup Integration
===================================================================

This module provides pre-configured resilience primitives for JARVIS startup,
making it easy to integrate graceful degradation, background recovery, and
health probes into the startup sequence.

Features:
- Pre-configured health probes for Docker
- Factory functions for creating JARVIS-specific resilience components
- StartupResilience coordinator for managing all startup-related resilience
- Integration helpers for broadcasting progress and handling failures

Design Principles:
- NEVER block startup on recoverable failures
- Graceful degradation with background recovery
- Minimal changes to unified_supervisor.py - use these utilities

Example usage:
    from backend.core.resilience.startup import (
        StartupResilience,
        create_docker_health_probe,
        create_docker_recovery,
    )

    # In JarvisSystemKernel
    resilience = StartupResilience(logger=self.logger)
    await resilience.start()

    # Check Docker health (non-blocking)
    docker_healthy = await resilience.check_docker()
    if not docker_healthy:
        # Background recovery already started
        pass

    # On shutdown
    await resilience.stop()
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Optional,
    Protocol,
)

from backend.core.resilience.health import HealthProbe
from backend.core.resilience.recovery import BackgroundRecovery, RecoveryConfig
from backend.core.resilience.types import RecoveryState


# =============================================================================
# CONFIGURATION
# =============================================================================

@dataclass
class StartupResilienceConfig:
    """
    Configuration for startup resilience behavior.

    Attributes:
        docker_check_timeout: Timeout for Docker health checks in seconds.
        docker_cache_ttl: How long to cache Docker health status.
        docker_unhealthy_threshold: Consecutive failures before unhealthy.
        docker_recovery_enabled: Whether to auto-recover Docker.
    """
    # Docker settings
    docker_check_timeout: float = 5.0
    docker_cache_ttl: float = 30.0
    docker_unhealthy_threshold: int = 3
    docker_recovery_enabled: bool = True
    docker_recovery_base_delay: float = 10.0
    docker_recovery_max_delay: float = 120.0
    docker_recovery_max_attempts: int = 10


# =============================================================================
# LOGGER PROTOCOL
# =============================================================================

class StartupLogger(Protocol):
    """Protocol for loggers used by startup resilience."""

    def info(self, msg: str) -> None:
        """Log info message."""
        ...

    def warning(self, msg: str) -> None:
        """Log warning message."""
        ...

    def debug(self, msg: str) -> None:
        """Log debug message."""
        ...


# =============================================================================
# FACTORY FUNCTIONS
# =============================================================================

def _boot_may_start_docker() -> bool:
    """``container_runtime.boot_auto_start`` (off unless configured). NEVER raises."""
    try:
        from backend.core.container_runtime import boot_auto_start
        return bool(boot_auto_start())
    except Exception:
        return False


def create_docker_health_check(
    timeout: float = 5.0,
) -> Callable[[], Awaitable[bool]]:
    """
    Create an async health check function for Docker daemon.

    Uses 'docker info' command which is lightweight and verifies
    the daemon is fully responsive, not just running.

    Args:
        timeout: Subprocess timeout in seconds.

    Returns:
        Async function that returns True if Docker is healthy.
    """
    async def check_docker() -> bool:
        # The one probe (container_runtime): off the event loop, bounded.
        try:
            from backend.core.container_runtime import daemon_responsive
            return await daemon_responsive(timeout)
        except Exception:
            return False

    return check_docker


def create_docker_health_probe(
    config: Optional[StartupResilienceConfig] = None,
    on_unhealthy: Optional[Callable[[], Awaitable[None]]] = None,
    on_healthy: Optional[Callable[[], Awaitable[None]]] = None,
) -> HealthProbe:
    """
    Create a pre-configured health probe for Docker daemon.

    Args:
        config: Startup resilience configuration.
        on_unhealthy: Callback when Docker becomes unhealthy.
        on_healthy: Callback when Docker recovers.

    Returns:
        Configured HealthProbe instance.
    """
    config = config or StartupResilienceConfig()

    return HealthProbe(
        check_fn=create_docker_health_check(timeout=config.docker_check_timeout),
        cache_ttl=config.docker_cache_ttl,
        timeout=config.docker_check_timeout + 1.0,  # Slightly longer than subprocess timeout
        unhealthy_threshold=config.docker_unhealthy_threshold,
        on_unhealthy=on_unhealthy,
        on_healthy=on_healthy,
    )


def create_docker_recovery(
    config: Optional[StartupResilienceConfig] = None,
    on_success: Optional[Callable[[], Awaitable[None]]] = None,
    on_paused: Optional[Callable[[], Awaitable[None]]] = None,
) -> BackgroundRecovery:
    """
    Create a background recovery for Docker daemon.

    Attempts to start the Docker daemon (on macOS) or wait for it
    to become available (on other platforms).

    Args:
        config: Startup resilience configuration.
        on_success: Callback when Docker is recovered.
        on_paused: Callback when recovery is paused due to max attempts.

    Returns:
        Configured BackgroundRecovery instance.
    """
    config = config or StartupResilienceConfig()

    async def recover_docker() -> bool:
        """Have the daemon started -- through the one place that may
        (``container_runtime.require``: the kernel's registered provider), and
        only where boot is allowed to start it at all (``boot_auto_start``,
        off unless configured).

        This used to run ``open -a Docker`` itself, up to ten times, whenever
        the health check found no daemon: Docker Desktop -- a virtual machine
        of several gigabytes -- was launched at EVERY boot on a host where
        nothing runs a container, into memory already at 79% (2026-11-16
        20:01, Docker's own logs), while the kernel was loading."""
        try:
            from backend.core import container_runtime
            if not container_runtime.boot_auto_start():
                return False
            return await container_runtime.require("the startup resilience check")
        except Exception:
            return False

    return BackgroundRecovery(
        recover_fn=recover_docker,
        config=RecoveryConfig(
            base_delay=config.docker_recovery_base_delay,
            max_delay=config.docker_recovery_max_delay,
            max_attempts=config.docker_recovery_max_attempts,
            timeout=config.docker_check_timeout + 10.0,
        ),
        on_success=on_success,
        on_paused=on_paused,
    )


# =============================================================================
# STARTUP RESILIENCE COORDINATOR
# =============================================================================

@dataclass
class StartupResilience:
    """
    Coordinator for all startup-related resilience components.

    Manages health probes, background recovery, and capability upgrades
    for Docker.

    This class provides a single interface for:
    - Starting/stopping all resilience components
    - Checking service health (non-blocking)
    - Getting status of all services
    - Notifying when conditions change (e.g., network restored)

    Example:
        # Initialize
        resilience = StartupResilience(logger=self.logger)
        await resilience.start()

        # Check services (non-blocking)
        docker_ok = await resilience.check_docker()

        # Get overall status
        status = resilience.get_status()

        # When network comes back
        resilience.notify_conditions_changed()

        # Cleanup
        await resilience.stop()
    """

    logger: Any  # StartupLogger or compatible
    config: StartupResilienceConfig = field(default_factory=StartupResilienceConfig)

    # Health probes (lazy initialized)
    _docker_probe: Optional[HealthProbe] = field(default=None, init=False, repr=False)

    # Background recovery (lazy initialized)
    _docker_recovery: Optional[BackgroundRecovery] = field(default=None, init=False, repr=False)

    # Capability upgrade (lazy initialized)

    # State
    _started: bool = field(default=False, init=False, repr=False)
    _recovery_pause_deadlines: Dict[str, float] = field(default_factory=dict, init=False, repr=False)

    async def start(self) -> None:
        """
        Start all resilience components.

        Initializes health probes and starts background monitoring.
        Does NOT block on service availability.
        """
        if self._started:
            return

        self._started = True
        self.logger.info("[Resilience] Starting startup resilience components...")

        # Initialize Docker probe and recovery
        self._docker_probe = create_docker_health_probe(
            config=self.config,
            on_unhealthy=self._on_docker_unhealthy,
            on_healthy=self._on_docker_healthy,
        )

        # Docker is recovered (started) only where boot may start it at all:
        # the container runtime's decision, not this module's default.
        if self.config.docker_recovery_enabled and _boot_may_start_docker():
            self._docker_recovery = create_docker_recovery(
                config=self.config,
                on_success=self._on_docker_recovered,
                on_paused=self._on_docker_recovery_paused,
            )

        self.logger.info("[Resilience] Startup resilience components ready")

    async def stop(self) -> None:
        """
        Stop all resilience components cleanly.
        """
        if not self._started:
            return

        self.logger.info("[Resilience] Stopping startup resilience components...")

        # Stop background recoveries
        if self._docker_recovery:
            await self._docker_recovery.stop()

        self._recovery_pause_deadlines.clear()
        self._started = False
        self.logger.info("[Resilience] Startup resilience components stopped")

    def _set_recovery_pause_deadline(
        self,
        service: str,
        recovery: Optional[BackgroundRecovery],
    ) -> None:
        """
        Set the minimum delay before attempting resume() after PAUSED.

        Uses the recovery's own backoff configuration instead of hardcoded
        values so cooldown behavior stays aligned with service policy.
        """
        if recovery is None:
            return
        cooldown = max(recovery.config.base_delay, recovery.config.max_delay)
        self._recovery_pause_deadlines[service] = time.monotonic() + cooldown

    def _clear_recovery_pause_deadline(self, service: str) -> None:
        """Clear paused-recovery cooldown gate for a service."""
        self._recovery_pause_deadlines.pop(service, None)

    async def _activate_recovery_if_needed(
        self,
        service: str,
        is_healthy: bool,
        recovery: Optional[BackgroundRecovery],
    ) -> None:
        """
        Keep recovery state machine aligned with current health.

        Handles all non-running states explicitly:
        - IDLE: start recovery
        - SUCCEEDED: restart recovery loop if service regressed
        - PAUSED: resume after cooldown window
        """
        if recovery is None:
            return

        if is_healthy:
            self._clear_recovery_pause_deadline(service)
            return

        if recovery.state in (RecoveryState.IDLE, RecoveryState.SUCCEEDED):
            action = "starting" if recovery.state == RecoveryState.IDLE else "restarting"
            self.logger.info(
                f"[Resilience] {service.title()} unhealthy, {action} background recovery..."
            )
            self._clear_recovery_pause_deadline(service)
            await recovery.start()
            return

        if recovery.state == RecoveryState.PAUSED:
            now = time.monotonic()
            resume_at = self._recovery_pause_deadlines.get(service, 0.0)
            if now < resume_at:
                return
            self.logger.warning(
                f"[Resilience] {service.title()} still unhealthy after pause cooldown, resuming recovery..."
            )
            self._clear_recovery_pause_deadline(service)
            await recovery.resume()

    async def check_docker(self, force: bool = False) -> bool:
        """
        Check Docker health (non-blocking).

        If Docker is unhealthy and recovery is enabled, starts background
        recovery automatically.

        Args:
            force: Bypass cache and force fresh check.

        Returns:
            True if Docker is healthy, False otherwise.
        """
        if self._docker_probe is None:
            return False

        is_healthy = await self._docker_probe.check(force=force)
        await self._activate_recovery_if_needed(
            service="docker",
            is_healthy=is_healthy,
            recovery=self._docker_recovery,
        )

        return is_healthy

    def notify_conditions_changed(self) -> None:
        """
        Notify that conditions have changed (e.g., network restored).

        Speeds up all background recoveries by waking them early
        and reducing their next delay.
        """
        # Allow immediate resume attempts on next health check cycle.
        self._recovery_pause_deadlines.clear()
        if self._docker_recovery:
            self._docker_recovery.notify_conditions_changed()

    def get_status(self) -> Dict[str, Any]:
        """
        Get the status of all resilience components.

        Returns:
            Dict with status of each service and overall health.
        """
        docker_status = {
            "healthy": self._docker_probe.is_unhealthy if self._docker_probe else None,
            "consecutive_failures": self._docker_probe.consecutive_failures if self._docker_probe else 0,
            "recovery_state": self._docker_recovery.state.name if self._docker_recovery else "N/A",
            "recovery_attempts": self._docker_recovery.attempt_count if self._docker_recovery else 0,
        }
        if self._docker_probe:
            docker_status["healthy"] = not self._docker_probe.is_unhealthy

        return {
            "started": self._started,
            "docker": docker_status,
        }

    # =========================================================================
    # CALLBACKS
    # =========================================================================

    async def _on_docker_unhealthy(self) -> None:
        """Called when Docker becomes unhealthy."""
        self.logger.warning("[Resilience] Docker daemon is unhealthy")

    async def _on_docker_healthy(self) -> None:
        """Called when Docker recovers to healthy."""
        self.logger.info("[Resilience] Docker daemon is now healthy")

    async def _on_docker_recovered(self) -> None:
        """Called when Docker is recovered via background recovery."""
        self.logger.info("[Resilience] Docker daemon recovered successfully")
        self._clear_recovery_pause_deadline("docker")
        # Reset the health probe so next check uses fresh state
        if self._docker_probe:
            self._docker_probe.reset()

    async def _on_docker_recovery_paused(self) -> None:
        """Called when Docker recovery is paused due to max attempts."""
        self.logger.warning("[Resilience] Docker recovery paused after max attempts")
        self._set_recovery_pause_deadline("docker", self._docker_recovery)

__all__ = [
    # Configuration
    "StartupResilienceConfig",
    # Factory functions
    "create_docker_health_check",
    "create_docker_health_probe",
    "create_docker_recovery",
    # Main coordinator
    "StartupResilience",
]
