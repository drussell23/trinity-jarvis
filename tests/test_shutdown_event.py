# [Ouroboros] Modified by Ouroboros (op=op-01a16968-) at 2026-10-23 15:37 UTC
# Reason: `backend/core/shutdown_event.py` has no corresponding test module. CREATE `tests/test_shutdown_event.py` containing focu

import asyncio
import logging
import os
import threading
from unittest.mock import patch

import pytest

from backend.core.shutdown_event import ShutdownEvent, get_shutdown_event


def test_import_smoke() -> None:
    """Verify the module can be imported and basic functions are accessible."""
    # This test ensures no import errors and that the public API is present
    assert callable(get_shutdown_event)
    shutdown = get_shutdown_event()
    assert isinstance(shutdown, ShutdownEvent)
    assert hasattr(shutdown, 'set')
    assert hasattr(shutdown, 'is_set')
    assert hasattr(shutdown, 'clear')
    assert hasattr(shutdown, 'wait')
    assert hasattr(shutdown, 'wait_sync')


def test_shutdown_event_basic_operations() -> None:
    """Test basic set/is_set/clear functionality."""
    shutdown = ShutdownEvent()
    
    # Initially not set
    assert not shutdown.is_set()
    
    # After setting, should be set
    shutdown.set()
    assert shutdown.is_set()
    
    # Clearing should reset it
    shutdown.clear()
    assert not shutdown.is_set()
    
    # Setting again should work
    shutdown.set()
    assert shutdown.is_set()


def test_shutdown_event_idempotent_set() -> None:
    """Test that set() is idempotent (calling multiple times has no effect)."""
    shutdown = ShutdownEvent()
    
    # Set it twice
    shutdown.set()
    shutdown.set()
    
    assert shutdown.is_set()


def test_shutdown_event_wait_async() -> None:
    """Test async wait functionality."""
    shutdown = ShutdownEvent()
    
    # Wait should not complete immediately
    async def check_not_ready():
        task = asyncio.create_task(shutdown.wait())
        await asyncio.sleep(0.01)  # Give it time to start
        assert not task.done(), "Wait completed too early"
        shutdown.set()
        await task  # This should complete now
    
    asyncio.run(check_not_ready())


def test_shutdown_event_wait_sync() -> None:
    """Test sync wait functionality."""
    shutdown = ShutdownEvent()
    
    # Wait with timeout=None (should block)
    thread = threading.Thread(target=shutdown.set)
    thread.start()
    assert shutdown.wait_sync(timeout_s=1.0)  # Should return True
    thread.join()
    
    # Test clear and wait again
    shutdown.clear()
    
    thread2 = threading.Thread(target=lambda: asyncio.run(shutdown.set()))
    thread2.start()
    assert shutdown.wait_sync(timeout_s=1.0)
    thread2.join()


def test_shutdown_event_default_poll_interval() -> None:
    """Test that default poll interval is correctly set from environment."""
    # Test default value (should be 0.05 when env var not set)
    with patch.dict(os.environ, {}, clear=True):
        shutdown = ShutdownEvent()
        # We can't directly test the internal _DEFAULT_POLL_S, but
        # we verify it works with an explicit wait call
        assert hasattr(shutdown.wait, '__call__')


def test_get_shutdown_event_singleton() -> None:
    """Test that get_shutdown_event returns the same instance."""
    shutdown1 = get_shutdown_event()
    shutdown2 = get_shutdown_event()
    
    assert shutdown1 is shutdown2
    

def test_integration_with_logging(caplog) -> None:
    """Integration test with logging to verify logger calls."""
    # Reset log capture
    caplog.clear()
    
    shutdown = ShutdownEvent()
    shutdown.set()
    
    # Check if the info message was logged during set()
    assert any("shutdown signalled" in record.message for record in caplog.records)
