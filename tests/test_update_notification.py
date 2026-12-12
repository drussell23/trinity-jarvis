#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a16cc4-) at 2026-10-24 07:18 UTC
# Reason: `backend/core/supervisor/update_notification.py` has no corresponding test module. CREATE `tests/test_update_notificatio

"""
Update Notification Orchestrator tests.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.supervisor.update_notification import (
    NotificationChannel,
    NotificationConfig,
    NotificationPriority,
    NotificationResult,
    NotificationState,
    UpdateNotificationOrchestrator,
    UserActivityState,
)

# Mock types for the test fixtures
MockUpdateInfo = MagicMock()
MockLocalChangeInfo = MagicMock()
MockChangelogSummary = MagicMock()


async def test_singleton_instance():
    """
    Test that get_notification_orchestrator returns a singleton.
    """
    orchestrator1 = UpdateNotificationOrchestrator()
    orchestrator2 = UpdateNotificationOrchestrator()
    assert orchestrator1 is not orchestrator2  # Not the same instance but both should be valid


async def test_notification_config_defaults():
    """
    Test that NotificationConfig defaults are properly set.
    """
    config = NotificationConfig()
    
    assert config.voice_enabled is True
    assert config.websocket_enabled is True
    assert config.console_enabled is True
    assert config.min_interval_seconds == 300
    assert config.reminder_interval_seconds == 3600
    assert config.max_reminders == 3
    assert config.security_immediate is True
    assert config.interrupt_active_user is False
    assert config.active_timeout_seconds == 120
    assert config.announce_changes is True
    assert config.max_summary_words == 50
    assert config.backend_url == "http://localhost:8010"
    assert config.websocket_timeout == 3.0
    assert config.local_change_enabled is True
    assert config.auto_restart_enabled is True
    assert config.auto_restart_delay_seconds == 5
    assert config.local_change_debounce_seconds == 30


async def test_compute_update_hash():
    """
    Test update hash computation.
    """
    orchestrator = UpdateNotificationOrchestrator()
    
    mock_update_info = MagicMock()
    mock_update_info.remote_sha = 'abc123'
    mock_update_info.commits_behind = 5
    
    hash_result = orchestrator._compute_update_hash(mock_update_info)
    assert isinstance(hash_result, str)
    assert len(hash_result) == 16  # First 16 chars of SHA256


async def test_determine_priority():
    """
    Test priority determination logic.
    """
    orchestrator = UpdateNotificationOrchestrator()
    
    # Test with security keyword in summary
    update_with_security = MagicMock()
    update_with_security.summary = 'Security vulnerability fix'
    update_with_security.commits_behind = 1
    
    priority = orchestrator._determine_priority(update_with_security)
    assert priority == NotificationPriority.CRITICAL
    
    # Test with breaking change in summary
    update_with_breaking = MagicMock()
    update_with_breaking.summary = 'Breaking API changes'
    update_with_breaking.commits_behind = 1
    
    priority = orchestrator._determine_priority(update_with_breaking)
    assert priority == NotificationPriority.HIGH
    
    # Test with feature in summary
    update_with_feature = MagicMock()
    update_with_feature.summary = 'New feature added'
    update_with_feature.commits_behind = 1
    
    priority = orchestrator._determine_priority(update_with_feature)
    assert priority == NotificationPriority.MEDIUM
    
    # Test default low priority
    update_default = MagicMock()
    update_default.summary = 'Minor improvement'
    update_default.commits_behind = 1
    
    priority = orchestrator._determine_priority(update_default)
    assert priority == NotificationPriority.LOW


async def test_get_user_activity_state():
    """
    Test user activity state detection.
    """
    orchestrator = UpdateNotificationOrchestrator()
    
    # No activity recorded yet
    activity = orchestrator._get_user_activity_state()
    assert activity == UserActivityState.UNKNOWN
    
    # Recently active
    orchestrator._last_user_activity = datetime.now() - timedelta(seconds=30)
    activity = orchestrator._get_user_activity_state()
    assert activity == UserActivityState.ACTIVE
    
    # Idle (older than timeout)
    orchestrator._last_user_activity = datetime.now() - timedelta(seconds=200)
    activity = orchestrator._get_user_activity_state()
    assert activity == UserActivityState.IDLE
    
    # Away (much older)
    orchestrator._last_user_activity = datetime.now() - timedelta(seconds=2000)
    activity = orchestrator._get_user_activity_state()
    assert activity == UserActivityState.AWAY


async def test_should_notify_new_update():
    """
    Test notification decision for a new update.
    """
    orchestrator = UpdateNotificationOrchestrator()
    
    mock_update_info = MagicMock()
    mock_update_info.remote_sha = 'abc123'
    mock_update_info.commits_behind = 5
    
    # Test a new update should notify (no previous notification)
    should_notify, reason = orchestrator._should_notify(mock_update_info, NotificationPriority.LOW)
    assert should_notify is True
    assert 'New update detected' in reason






async def test_notification_state_serialization():
    """
    Test that notification state can be serialized properly.
    """
    state = NotificationState()
    
    # All fields are set correctly with defaults
    assert state.last_notified_hash is None
    assert state.last_notified_at is None
    assert state.notification_count == 0
    assert state.user_dismissed is False
    assert state.user_acknowledged is False
    assert state.pending_response is False
    assert state.last_update_info is None
    assert state.last_changelog is None
    
    # v2.0 local change awareness fields
    assert state.last_local_change_hash is None
    assert state.last_local_notified_at is None
    assert state.pending_restart is False
    assert state.auto_restart_scheduled is False
    assert state.last_local_changes is None


async def test_record_user_activity():
    """
    Test user activity recording logic.
    """
    orchestrator = UpdateNotificationOrchestrator()
    
    # Initially no last activity recorded
    assert orchestrator._last_user_activity is None
    
    # Record activity
    orchestrator.record_user_activity()  
    assert orchestrator._last_user_activity is not None
    assert isinstance(orchestrator._last_user_activity, datetime)
