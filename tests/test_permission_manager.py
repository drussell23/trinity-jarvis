# [Ouroboros] Modified by Ouroboros (op=op-01a1277c-) at 2026-10-10 20:26 UTC
# Reason: `backend/autonomy/permission_manager.py` has no corresponding test module. CREATE `tests/test_permission_manager.py` con

from __future__ import annotations
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional
import pytest
from unittest.mock import patch, MagicMock

# Import the module under test
from backend.autonomy.permission_manager import (
    PermissionRecord,
    PermissionManager,
    ActionCategory,
    ActionPriority,
    AutonomousAction,
)

class _FakeAutonomousAction:
    def __init__(self, action_type: str = "test_action", target: str = "test_target"):
        self.action_type = action_type
        self.target = target
        self.reasoning = "Test reasoning"
        self.category = ActionCategory.COMMUNICATION
        self.priority = ActionPriority.NORMAL
        self.confidence = 0.8


def test_import_smoke_test():
    # This test ensures that the module can be imported without errors
    from backend.autonomy.permission_manager import PermissionManager, PermissionRecord
    assert PermissionManager is not None
    assert PermissionRecord is not None


def test_permission_record_initialization():
    record = PermissionRecord()
    assert record.approved_count == 0
    assert record.denied_count == 0
    assert record.last_decision is None
    assert record.last_decision_time is None
    assert record.context_history == []


def test_permission_record_total_decisions():
    record = PermissionRecord()
    assert record.total_decisions == 0
    
    record.record_decision(True)
    assert record.total_decisions == 1
    
    record.record_decision(False)
    assert record.total_decisions == 2


def test_permission_record_approval_rate():
    record = PermissionRecord()
    assert record.approval_rate == 0.5  # Default for no decisions
    
    record.record_decision(True)
    assert record.approval_rate == 1.0
    
    record.record_decision(False)
    assert record.approval_rate == 0.5


def test_permission_record_record_decision():
    record = PermissionRecord()
    context = {'test': 'data', 'timestamp': time.time()}
    
    record.record_decision(True, context)
    assert record.approved_count == 1
    assert record.last_decision is True
    assert record.last_decision_time is not None
    assert len(record.context_history) == 1
    
    # Test that context history is limited to 50 entries
    for i in range(55):
        record.record_decision(False, {'entry': i})
    assert len(record.context_history) == 50


def test_permission_record_to_dict_from_dict():
    record = PermissionRecord()
    record.record_decision(True)
    record.record_decision(False)
    
    data = record.to_dict()
    assert 'approved_count' in data
    assert 'denied_count' in data
    assert 'last_decision' in data
    assert 'context_history' in data
    
    # Test reconstruction
    new_record = PermissionRecord.from_dict(data)
    assert new_record.approved_count == 1
    assert new_record.denied_count == 1
    assert new_record.total_decisions == 2


def test_permission_manager_initialization():
    manager = PermissionManager()
    assert manager.permissions_file == Path("backend/data/autonomous_permissions.json")
    assert manager.auto_approve_threshold == 0.90
    assert manager.auto_deny_threshold == 0.10
    assert manager.learning_threshold == 5
    assert manager.category_rules is not None
    assert manager.quiet_hours is not None
    assert manager.pattern_permissions is not None




















def test_permission_manager_suggest_automation_rules():
    manager = PermissionManager()
    
    # Should return a list of suggestions
    suggestions = manager.suggest_automation_rules()
    assert isinstance(suggestions, list)


def test_permission_manager_load_save_permissions(tmp_path: Path):
    # Test that permissions can be loaded and saved correctly
    with patch('backend.autonomy.permission_manager.Path') as mock_path:
        mock_path.return_value.exists.return_value = True
        
        manager = PermissionManager()
        
        # Mock file operations
        with patch('builtins.open', new_callable=MagicMock) as mock_open:
            mock_file = MagicMock()
            mock_file.read.return_value = json.dumps({
                'test_key': {
                    'approved_count': 1,
                    'denied_count': 0,
                    'last_decision': True,
                    'last_decision_time': '2023-01-01T00:00:00',
                    'context_history': []
                }
            })
            mock_open.return_value.__enter__.return_value = mock_file
            
            # This should not raise an exception
            permissions = manager._load_permissions()
            assert len(permissions) == 1




def test_permission_manager_is_quiet_hours():
    manager = PermissionManager()
    
    # Test normal quiet hours (22-8)
    with patch('backend.autonomy.permission_manager.datetime') as mock_datetime:
        mock_datetime.now.return_value.hour = 23  # Should be in quiet hours
        assert manager._is_quiet_hours() is True
        
        mock_datetime.now.return_value.hour = 7   # Should be in quiet hours
        assert manager._is_quiet_hours() is True
        
        mock_datetime.now.return_value.hour = 12  # Should not be in quiet hours
        assert manager._is_quiet_hours() is False


