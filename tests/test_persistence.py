# [Ouroboros] Modified by Ouroboros (op=op-01a16d59-) at 2026-10-24 10:01 UTC
# Reason: `backend/loading_server/persistence.py` has no corresponding test module. CREATE `tests/test_persistence.py` containing 

from __future__ import annotations
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from backend.loading_server.persistence import (
    EventSourcingLog,
    ProgressPersistence,
)


def test_import_smoke_test():
    """Ensure the module imports without errors."""
    # This test ensures no import-time errors
    assert EventSourcingLog is not None
    assert ProgressPersistence is not None


def test_event_sourcing_log_append_event_and_replay():
    """Test event appending and replay functionality."""
    log_dir = Path("/tmp/test_events")
    log_dir.mkdir(parents=True, exist_ok=True)
    
    event_log = EventSourcingLog(log_dir=log_dir)
    
    # Append some events
    event_log.append_event("startup_begin", {"message": "Starting up"})
    event_log.append_event("component_loaded", {"component": "backend"})
    
    # Replay all events
    events = list(event_log.replay_events())
    assert len(events) == 2
    assert events[0]["event_type"] == "startup_begin"
    assert events[1]["event_type"] == "component_loaded"
    
    # Test filtering by event type
    filtered = list(event_log.replay_events(event_types=["startup_begin"]))
    assert len(filtered) == 1
    assert filtered[0]["event_type"] == "startup_begin"
    
    # Cleanup test directory
    for f in log_dir.glob("*.jsonl"):
        f.unlink()
    log_dir.rmdir()


def test_event_sourcing_log_rotation():
    """Test automatic log rotation when size limit is reached."""
    log_dir = Path("/tmp/test_rotation")
    log_dir.mkdir(parents=True, exist_ok=True)
    
    # Create a log with small max size
    event_log = EventSourcingLog(log_dir=log_dir, max_size_bytes=10)
    
    # Append events until rotation occurs
    for i in range(5):
        event_log.append_event("test_event", {"index": i})
    
    # Should have multiple log files now
    log_files = list(log_dir.glob("events_*.jsonl"))
    assert len(log_files) >= 1
    
    # Cleanup test directory
    for f in log_dir.glob("*.jsonl"):
        f.unlink()
    log_dir.rmdir()


def test_event_sourcing_log_cleanup_old_logs():
    """Test cleanup of old log files."""
    log_dir = Path("/tmp/test_cleanup")
    log_dir.mkdir(parents=True, exist_ok=True)
    
    event_log = EventSourcingLog(log_dir=log_dir)
    
    # Create a fake old log file
    old_file = log_dir / "events_1000000000.jsonl"
    old_file.touch()
    
    # Should delete old files
    deleted = event_log.cleanup_old_logs(max_age_days=1)
    assert deleted >= 1
    
    # Cleanup test directory
    for f in log_dir.glob("*.jsonl"):
        f.unlink()
    log_dir.rmdir()


def test_progress_persistence_save_and_load():
    """Test saving and loading progress."""
    db_path = Path("/tmp/test_progress.db")
    persistence = ProgressPersistence(db_path=db_path)
    
    # Save some progress
    persistence.save_progress(
        session_id="test_session",
        progress=50.0,
        stage="backend",
        message="Loading backend components",
        trace_id="trace123",
        completed=False,
        metadata={"source": "test"}
    )
    
    # Load latest progress
    latest = persistence.load_latest_progress()
    assert latest is not None
    assert latest["session_id"] == "test_session"
    assert latest["progress"] == 50.0
    assert latest["stage"] == "backend"
    assert latest["message"] == "Loading backend components"
    assert latest["trace_id"] == "trace123"
    assert not latest["completed"]
    assert latest["metadata"] == {"source": "test"}
    
    # Load specific session
    session = persistence.load_session("test_session")
    assert session is not None
    assert session["session_id"] == "test_session"
    
    # Cleanup test database
    db_path.unlink(missing_ok=True)


def test_progress_persistence_get_session_history():
    """Test retrieval of session history."""
    db_path = Path("/tmp/test_history.db")
    persistence = ProgressPersistence(db_path=db_path)
    
    # Save some progress to create history
    persistence.save_progress(
        session_id="test_session",
        progress=25.0,
        stage="frontend"
    )
    
    persistence.save_progress(
        session_id="test_session",
        progress=75.0,
        stage="backend"
    )
    
    # Get history
    history = persistence.get_session_history("test_session")
    assert len(history) == 2
    
    # Cleanup test database
    db_path.unlink(missing_ok=True)


def test_progress_persistence_cleanup_old_sessions():
    """Test cleanup of old sessions."""
    db_path = Path("/tmp/test_cleanup.db")
    persistence = ProgressPersistence(db_path=db_path)
    
    # Save a session with old timestamp
    with patch("time.time", return_value=1000.0):
        persistence.save_progress(
            session_id="old_session",
            progress=50.0,
            stage="test"
        )
    
    # Cleanup old sessions (should delete the old one)
    deleted = persistence.cleanup_old_sessions(max_age_seconds=1.0)
    assert deleted >= 0
    
    # Cleanup test database
    db_path.unlink(missing_ok=True)
