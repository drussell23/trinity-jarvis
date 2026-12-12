# [Ouroboros] Modified by Ouroboros (op=op-01a1692c-) at 2026-10-23 14:34 UTC
# Reason: `backend/core/bulk_operation_guardian.py` has no corresponding test module. CREATE `tests/test_bulk_operation_guardian.p

from __future__ import annotations
import asyncio
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from backend.core.bulk_operation_guardian import (
    BulkOperationGuardian,
    FileSnapshot,
    IntegrityValidator,
    OperationSnapshot,
    OperationStatus,
    OperationType,
    SnapshotManager,
    get_snapshot_manager,
    list_snapshots,
    restore_snapshot,
)


def test_import_smoke_test():
    """Ensure all public symbols can be imported."""
    assert BulkOperationGuardian
    assert FileSnapshot
    assert IntegrityValidator
    assert OperationSnapshot
    assert OperationStatus
    assert OperationType
    assert SnapshotManager
    assert get_snapshot_manager
    assert list_snapshots
    assert restore_snapshot


def test_operation_type_enum_values():
    """Test that all OperationType enum values are as expected."""
    assert OperationType.AI_MODIFICATION.value == "ai_modification"
    assert OperationType.REFACTORING.value == "refactoring"
    assert OperationType.MIGRATION.value == "migration"
    assert OperationType.BULK_UPDATE.value == "bulk_update"
    assert OperationType.IMPORT_OPTIMIZATION.value == "import_optimization"
    assert OperationType.FORMAT_UPDATE.value == "format_update"
    assert OperationType.DEPENDENCY_UPDATE.value == "dependency_update"
    assert OperationType.CUSTOM.value == "custom"




def test_snapshot_manager_create_snapshot_nonexistent_file(tmp_path):
    """Test SnapshotManager.create_snapshot with non-existent file."""
    manager = SnapshotManager(base_dir=str(tmp_path))
    nonexistent = tmp_path / "nonexistent.py"
    
    snapshot = manager.create_snapshot(str(nonexistent), "test_op")
    assert snapshot is None


def test_snapshot_manager_create_operation_snapshot(tmp_path):
    """Test SnapshotManager.create_operation_snapshot with multiple files."""
    manager = SnapshotManager(base_dir=str(tmp_path))
    file1 = tmp_path / "file1.py"
    file2 = tmp_path / "file2.py"
    file1.write_text("print('hello')")
    file2.write_text("print('world')")
    
    operation = manager.create_operation_snapshot(
        [str(file1), str(file2)],
        OperationType.REFACTORING,
        "Test refactoring"
    )
    
    assert operation is not None
    assert operation.operation_id is not None
    assert len(operation.file_snapshots) == 2
    assert operation.operation_type == OperationType.REFACTORING
    assert operation.description == "Test refactoring"
    
    # Check metadata file was created
    metadata_path = tmp_path / operation.operation_id / "operation.json"
    assert metadata_path.exists()
    
    with open(metadata_path, 'r') as f:
        data = json.load(f)
    assert data["operation_type"] == "refactoring"
    assert data["description"] == "Test refactoring"






def test_integrity_validator_validate_files_with_guardian(tmp_path):
    """Test IntegrityValidator.validate_files with FileIntegrityGuardian available."""
    file1 = tmp_path / "file1.py"
    file1.write_text("print('hello')")
    
    # Mock the guardian to return healthy status
    with patch("backend.core.file_integrity_guardian.get_file_integrity_guardian") as mock_get_guardian:
        mock_guardian = MagicMock()
        mock_report = MagicMock()
        mock_report.status.value = "healthy"
        mock_guardian.check_file.return_value = mock_report
        mock_get_guardian.return_value = mock_guardian
        
        validator = IntegrityValidator()
        is_valid, errors = validator.validate_files([str(file1)])
        assert is_valid is True
        assert len(errors) == 0


def test_integrity_validator_validate_files_without_guardian(tmp_path):
    """Test IntegrityValidator.validate_files without FileIntegrityGuardian available."""
    file1 = tmp_path / "file1.py"
    file1.write_text("print('hello')")
    
    # Mock the guardian to raise ImportError
    with patch("backend.core.file_integrity_guardian.get_file_integrity_guardian") as mock_get_guardian:
        mock_get_guardian.side_effect = ImportError()
        
        validator = IntegrityValidator()
        is_valid, errors = validator.validate_files([str(file1)])
        assert is_valid is True
        assert len(errors) == 0


def test_integrity_validator_validate_files_syntax_error(tmp_path):
    """Test IntegrityValidator.validate_files with syntax error in file."""
    file1 = tmp_path / "file1.py"
    file1.write_text("print('hello'")  # Missing closing parenthesis
    
    # Mock the guardian to raise ImportError
    with patch("backend.core.file_integrity_guardian.get_file_integrity_guardian") as mock_get_guardian:
        mock_get_guardian.side_effect = ImportError()
        
        validator = IntegrityValidator()
        is_valid, errors = validator.validate_files([str(file1)])
        assert is_valid is False
        assert len(errors) > 0
        assert "Syntax error" in errors[0]


def test_get_snapshot_manager_singleton(tmp_path):
    """Test that get_snapshot_manager returns the same instance."""
    manager1 = get_snapshot_manager()
    manager2 = get_snapshot_manager()
    assert manager1 is manager2


def test_list_snapshots_empty(tmp_path):
    """Test list_snapshots when no snapshots exist."""
    # Clear any existing snapshots
    with patch("backend.core.bulk_operation_guardian.get_snapshot_manager") as mock_manager:
        mock_instance = MagicMock()
        mock_instance.get_operation_snapshots.return_value = []
        mock_manager.return_value = mock_instance
        
        snapshots = list_snapshots()
        assert snapshots == []


def test_restore_snapshot_nonexistent(tmp_path):
    """Test restore_snapshot with non-existent operation ID."""
    result = restore_snapshot("nonexistent_op")
    assert result is False
