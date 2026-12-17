#!/usr/bin/env python3
"""
JARVIS Lifecycle Manager
========================

Centralized lifecycle management for JARVIS initialization and shutdown.
Handles:
- Signal handlers for graceful shutdown
- Resource cleanup on exit
- Connection leak prevention
- Process cleanup coordination

Author: JARVIS System
Version: 1.0.0
"""

import asyncio
import atexit
import logging
import signal
import sys
from typing import Optional

logger = logging.getLogger(__name__)


class LifecycleManager:
    """
    Centralized lifecycle management for JARVIS.

    Features:
    - Register comprehensive shutdown handlers
    - Clean up resources on exit (connections, processes, VMs)
    - Handle SIGINT, SIGTERM, KeyboardInterrupt gracefully
    """

    _instance: Optional['LifecycleManager'] = None
    _initialized = False

    def __new__(cls):
        """Singleton pattern"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """Initialize lifecycle manager (runs once)"""
        if self._initialized:
            return

        self.shutdown_initiated = False

        LifecycleManager._initialized = True
        logger.info("🔧 Lifecycle Manager initialized")

    def register_shutdown_handlers(self):
        """
        Register comprehensive shutdown handlers for graceful cleanup.
        Ensures connections are released even on crashes.
        """
        logger.info("🛡️  Registering shutdown handlers...")

        # Register atexit handler
        # Guarded: KeyboardInterrupt/SystemExit are BaseExceptions, so the
        # `except Exception` inside these handlers never caught them and a
        # Ctrl+C landing here printed a traceback over the goodbye. Imported
        # locally so this can never introduce an import cycle.
        from backend.core.ouroboros.governance.exit_guard import (
            guarded_atexit_register,
        )
        guarded_atexit_register(self._sync_shutdown)
        # Register signal handlers
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, self._signal_handler)

        logger.info("✅ Shutdown handlers registered (SIGINT, SIGTERM, atexit)")

    def _signal_handler(self, signum, frame):
        """Handle shutdown signals"""
        if self.shutdown_initiated:
            logger.warning("⚠️  Shutdown already in progress")
            return

        sig_name = signal.Signals(signum).name
        logger.info(f"📡 Received {sig_name} - initiating graceful shutdown...")
        self.shutdown_initiated = True

        # Run async shutdown
        try:
            loop = asyncio.get_running_loop()
            if loop.is_running():
                asyncio.create_task(self.shutdown())
            else:
                asyncio.run(self.shutdown())
        except RuntimeError:
            # No running loop — use asyncio.run() as fallback
            try:
                asyncio.run(self.shutdown())
            except Exception:
                pass
        except Exception as e:
            logger.error(f"❌ Error during signal shutdown: {e}")

        # Re-raise KeyboardInterrupt for SIGINT
        if signum == signal.SIGINT:
            raise KeyboardInterrupt

    def _sync_shutdown(self):
        """Synchronous shutdown for atexit"""
        if not self.shutdown_initiated:
            logger.info("🛑 atexit: Running shutdown...")
            self.shutdown_initiated = True

            try:
                asyncio.run(self.shutdown())
            except Exception as e:
                logger.error(f"❌ Error during atexit shutdown: {e}")

    async def shutdown(self):
        """
        Comprehensive graceful shutdown.
        Cleans up all resources in the correct order.
        """
        if not self.shutdown_initiated:
            self.shutdown_initiated = True

        logger.info("🛑 Starting JARVIS graceful shutdown...")

        try:
            # Clean up process resources
            try:
                from process_cleanup_manager import ProcessCleanupManager

                cleanup_manager = ProcessCleanupManager()

                # Clean up IPC resources
                ipc_cleanup = cleanup_manager._cleanup_ipc_resources()
                if sum(ipc_cleanup.values()) > 0:
                    logger.info(f"🧹 Cleaned up {sum(ipc_cleanup.values())} IPC resources")

            except Exception as e:
                logger.warning(f"⚠️  Process cleanup failed: {e}")

            logger.info("✅ JARVIS graceful shutdown complete")

        except Exception as e:
            logger.error(f"❌ Error during shutdown: {e}")
            import traceback
            traceback.print_exc()


# Global singleton instance
_lifecycle_manager: Optional[LifecycleManager] = None


def get_lifecycle_manager() -> LifecycleManager:
    """Get singleton lifecycle manager instance"""
    global _lifecycle_manager
    if _lifecycle_manager is None:
        _lifecycle_manager = LifecycleManager()
    return _lifecycle_manager


async def initialize_jarvis_lifecycle():
    """
    Initialize JARVIS lifecycle management.
    Call this at the start of main() before any other initialization.
    """
    manager = get_lifecycle_manager()

    # Register shutdown handlers FIRST
    manager.register_shutdown_handlers()

    return manager


async def shutdown_jarvis_lifecycle():
    """
    Shutdown JARVIS lifecycle management.
    Call this at the end of main() or in exception handlers.
    """
    manager = get_lifecycle_manager()
    await manager.shutdown()
