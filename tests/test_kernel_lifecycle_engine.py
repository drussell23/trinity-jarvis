# [Ouroboros] Modified by Ouroboros (op=op-01a16a6e-) at 2026-10-23 20:25 UTC
# Reason: `backend/core/kernel_lifecycle_engine.py` has no corresponding test module. CREATE `tests/test_kernel_lifecycle_engine.p

import asyncio
import threading
from collections import deque
from unittest.mock import patch, MagicMock

from backend.core.kernel_lifecycle_engine import (
    KernelState,
    LifecycleEvent,
    TransitionRecord,
    LifecycleEngine,
    VALID_TRANSITIONS,
)

def test_import_smoke_test():
    """Verify all public symbols can be imported."""
    assert KernelState
    assert LifecycleEvent
    assert TransitionRecord
    assert LifecycleEngine
    assert VALID_TRANSITIONS


















def test_transition_terminal_state_rejected():
    """Test transitions from terminal states are rejected."""
    engine = LifecycleEngine()
    
    # Move to a terminal state
    engine.transition(LifecycleEvent.PREFLIGHT_START)
    engine.transition(LifecycleEvent.BRINGUP_START)
    engine.transition(LifecycleEvent.BACKEND_START)
    engine.transition(LifecycleEvent.INTEL_START)
    engine.transition(LifecycleEvent.TRINITY_START)
    engine.transition(LifecycleEvent.READY)
    engine.transition(LifecycleEvent.SHUTDOWN)
    engine.transition(LifecycleEvent.STOPPED)
    
    # Try to transition from STOPPED (should fail)
    try:
        engine.transition(LifecycleEvent.PREFLIGHT_START)
        assert False, "Should have raised TransitionRejected"
    except Exception as e:
        assert type(e).__name__ == 'TransitionRejected'






def test_subscribe_and_notify():
    """Test subscription mechanism."""
    engine = LifecycleEngine()
    
    # Mock listener function
    mock_listener = MagicMock()
    engine.subscribe(mock_listener)
    
    # Make a transition
    engine.transition(LifecycleEvent.PREFLIGHT_START)
    
    # Check that the listener was called
    mock_listener.assert_called_once()
    args, kwargs = mock_listener.call_args
    assert args[0] == KernelState.INITIALIZING  # old state
    assert args[1] == LifecycleEvent.PREFLIGHT_START  # event
    assert args[2] == KernelState.PREFLIGHT  # new state


def test_subscribe_failure_isolated():
    """Test that listener failures are isolated."""
    engine = LifecycleEngine()
    
    # Add a failing listener
    def failing_listener(old, event, new):
        raise ValueError('test error')
    
    engine.subscribe(failing_listener)
    
    # Add a working listener
    mock_listener = MagicMock()
    engine.subscribe(mock_listener)
    
    # Make a transition - should not raise despite failing listener
    engine.transition(LifecycleEvent.PREFLIGHT_START)
    
    # Check that the working listener was still called
    mock_listener.assert_called_once()
