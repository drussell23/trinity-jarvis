# [Ouroboros] Modified by Ouroboros (op=op-01a169ea-) at 2026-10-23 18:01 UTC
# Reason: `backend/core/ouroboros/cross_repo.py` has no corresponding test module. CREATE `tests/test_cross_repo.py` containing fo

"""
Test suite for cross-repository integration module.

This file contains focused tests for the public behaviour and edge cases
of backend/core/ouroboros/cross_repo.py. Tests cover import smoke test,
key functions, and their branching logic.
"""
from __future__ import annotations
import asyncio
import json
import logging
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Import the module under test
test_module_path = "backend.core.ouroboros.cross_repo"

# Test fixtures and helpers
@pytest.fixture(autouse=True)
def _setup_test_env(tmp_path):
    # Setup temporary directories for testing
    event_bus_dir = tmp_path / "events"
    os.environ["OUROBOROS_EVENT_BUS"] = str(event_bus_dir)
    yield event_bus_dir
    # Cleanup env var after test
    if "OUROBOROS_EVENT_BUS" in os.environ:
        del os.environ["OUROBOROS_EVENT_BUS"]


# Test the import smoke test first
async def test_import_smoke_test():
    """
    Verify that the module can be imported without errors.
    """
    from backend.core.ouroboros.cross_repo import (
        CrossRepoConfig,
        RepoType,
        EventType,
        CrossRepoEvent,
        RepoState,
        CrossRepoEventBus,
        RepoConnector,
        CrossRepoOrchestrator,
        get_cross_repo_orchestrator,
        shutdown_cross_repo,
        LamportClock,
        DeadLetterEvent,
        DeadLetterQueue,
        CrashResilientLockManager,
        HealthConsensusManager,
        EnhancedCrossRepoOrchestrator,
        get_enhanced_cross_repo_orchestrator,
        initialize_enhanced_cross_repo,
        shutdown_enhanced_cross_repo
    )
    # If we reached here, imports succeeded
    assert True


async def test_cross_repo_config_defaults():
    """
    Test that CrossRepoConfig has correct default values.
    """
    from backend.core.ouroboros.cross_repo import CrossRepoConfig
    
    # These should be valid paths with defaults
    assert isinstance(CrossRepoConfig.JARVIS_REPO, Path)
    assert isinstance(CrossRepoConfig.PRIME_REPO, Path)
    assert isinstance(CrossRepoConfig.REACTOR_REPO, Path)
    assert isinstance(CrossRepoConfig.EVENT_BUS_DIR, Path)
    
    # Check default values
    assert CrossRepoConfig.SYNC_INTERVAL == 5.0
    assert CrossRepoConfig.SYNC_TIMEOUT == 30.0
    assert CrossRepoConfig.EVENT_RETENTION_HOURS == 24


async def test_repo_type_enum():
    """
    Test that RepoType enum values are correctly defined.
    """
    from backend.core.ouroboros.cross_repo import RepoType
    
    assert RepoType.JARVIS.value == "jarvis"
    assert RepoType.PRIME.value == "prime"
    assert RepoType.REACTOR.value == "reactor"


async def test_event_type_enum():
    """
    Test that EventType enum has expected values.
    """
    from backend.core.ouroboros.cross_repo import EventType
    
    # Test some core event types
    assert EventType.IMPROVEMENT_REQUEST.value == "improvement_request"
    assert EventType.TRAINING_COMPLETE.value == "training_complete"
    assert EventType.HEALTH_CHECK.value == "health_check"
    
    # Test collaboration events
    assert EventType.COLLAB_SESSION_STARTED.value == "collab_session_started"
    assert EventType.PR_CREATED.value == "pr_created"
    
    # Test refactoring events
    assert EventType.REFACTORING_STARTED.value == "refactoring_started"
    assert EventType.REFERENCE_SEARCH_REQUEST.value == "reference_search_request"


async def test_cross_repo_event_serialization():
    """
    Test CrossRepoEvent serialization and deserialization.
    """
    from backend.core.ouroboros.cross_repo import (
        CrossRepoEvent,
        EventType,
        RepoType
    )
    
    # Create an event
    event = CrossRepoEvent(
        id="test-event-id",
        type=EventType.IMPROVEMENT_REQUEST,
        source_repo=RepoType.JARVIS,
        target_repo=RepoType.PRIME,
        payload={"goal": "improve performance"}
    )
    
    # Test serialization
    event_dict = event.to_dict()
    assert event_dict["id"] == "test-event-id"
    assert event_dict["type"] == "improvement_request"
    assert event_dict["source_repo"] == "jarvis"
    assert event_dict["target_repo"] == "prime"
    assert event_dict["payload"] == {"goal": "improve performance"}
    
    # Test deserialization
    reconstructed = CrossRepoEvent.from_dict(event_dict)
    assert reconstructed.id == "test-event-id"
    assert reconstructed.type == EventType.IMPROVEMENT_REQUEST
    assert reconstructed.source_repo == RepoType.JARVIS
    assert reconstructed.target_repo == RepoType.PRIME
    assert reconstructed.payload == {"goal": "improve performance"}


async def test_repo_state_dataclass():
    """
    Test RepoState dataclass functionality.
    """
    from backend.core.ouroboros.cross_repo import RepoState, RepoType
    
    state = RepoState(
        repo_type=RepoType.JARVIS,
        path=Path("/tmp/test")
    )
    
    assert state.repo_type == RepoType.JARVIS
    assert state.path == Path("/tmp/test")
    assert not state.healthy
    assert state.last_commit is None
    assert state.last_sync == 0.0
    assert state.pending_events == 0
    assert isinstance(state.metadata, dict)


async def test_cross_repo_event_bus_initialization(_setup_test_env):
    """
    Test CrossRepoEventBus initialization and directory creation.
    """
    from backend.core.ouroboros.cross_repo import CrossRepoEventBus
    
    event_bus = CrossRepoEventBus()
    assert hasattr(event_bus, 'event_dir')
    assert isinstance(event_bus._handlers, dict)
    assert not event_bus._running
    assert event_bus._process_task is None


async def test_cross_repo_event_bus_start_stop(_setup_test_env):
    """
    Test CrossRepoEventBus start and stop functionality.
    """
    from backend.core.ouroboros.cross_repo import CrossRepoEventBus
    
    event_bus = CrossRepoEventBus()
    await event_bus.start()
    assert event_bus._running is True
    await event_bus.stop()
    assert event_bus._running is False


async def test_cross_repo_event_bus_register_handler(_setup_test_env):
    """
    Test registering event handlers.
    """
    from backend.core.ouroboros.cross_repo import CrossRepoEventBus, EventType
    
    event_bus = CrossRepoEventBus()
    handler_func = AsyncMock()
    
    # Register a handler
    event_bus.register_handler(EventType.IMPROVEMENT_REQUEST, handler_func)
    assert len(event_bus._handlers[EventType.IMPROVEMENT_REQUEST]) == 1
    assert event_bus._handlers[EventType.IMPROVEMENT_REQUEST][0] is handler_func


async def test_repo_connector_initialization():
    """
    Test RepoConnector initialization.
    """
    from backend.core.ouroboros.cross_repo import RepoConnector, RepoType
    
    connector = RepoConnector(RepoType.JARVIS, Path("/tmp/test"))
    assert connector.repo_type == RepoType.JARVIS
    assert connector.path == Path("/tmp/test")


async def test_cross_repo_orchestrator_initialization():
    """
    Test CrossRepoOrchestrator initialization.
    """
    from backend.core.ouroboros.cross_repo import CrossRepoOrchestrator
    
    orchestrator = CrossRepoOrchestrator()
    assert isinstance(orchestrator, CrossRepoOrchestrator)




async def test_dead_letter_event_functionality():
    """
    Test DeadLetterEvent basic functionality.
    """
    from backend.core.ouroboros.cross_repo import (
        DeadLetterEvent,
        CrossRepoEvent,
        EventType,
        RepoType
    )
    
    # Create a base event
    original_event = CrossRepoEvent(
        id="test-id",
        type=EventType.IMPROVEMENT_REQUEST,
        source_repo=RepoType.JARVIS,
        target_repo=None,
        payload={}
    )
    
    dle = DeadLetterEvent(original_event)
    assert dle.original_event == original_event
    assert dle.failure_count == 0
    assert dle.last_failure == 0.0
    assert dle.next_retry == 0.0


async def test_get_cross_repo_orchestrator_singleton():
    """
    Test that get_cross_repo_orchestrator returns the same instance.
    """
    from backend.core.ouroboros.cross_repo import (
        CrossRepoOrchestrator,
        get_cross_repo_orchestrator
    )
    
    orchestrator1 = get_cross_repo_orchestrator()
    orchestrator2 = get_cross_repo_orchestrator()
    assert orchestrator1 is orchestrator2
    assert isinstance(orchestrator1, CrossRepoOrchestrator)
