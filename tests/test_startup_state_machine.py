# [Ouroboros] Modified by Ouroboros (op=op-01a168eb-) at 2026-10-23 13:27 UTC
# Reason: `backend/core/startup_state_machine.py` has no corresponding test module. CREATE `tests/test_startup_state_machine.py` c

import asyncio
import time
from unittest.mock import AsyncMock, patch, MagicMock
from backend.core.startup_state_machine import (
    StartupPhase,
    ComponentStatus,
    ComponentInfo,
    StartupProgress,
    CyclicDependencyError,
    DependencyNotReadyError,
    StartupStateMachine,
    get_startup_state_machine,
    get_startup_state_machine_sync,
    reset_startup_state_machine,
)




def test_import_smoke():
    """Verify all public symbols can be imported."""
    assert StartupPhase is not None
    assert ComponentStatus is not None
    assert ComponentInfo is not None
    assert StartupProgress is not None
    assert CyclicDependencyError is not None
    assert DependencyNotReadyError is not None
    assert StartupStateMachine is not None
    assert get_startup_state_machine is not None
    assert get_startup_state_machine_sync is not None
    assert reset_startup_state_machine is not None