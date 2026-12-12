# [Ouroboros] Modified by Ouroboros (op=op-01a16c45-) at 2026-10-24 04:59 UTC
# Reason: `backend/core/ouroboros/protector.py` has no corresponding test module. CREATE `tests/test_protector.py` containing focu

from __future__ import annotations
import asyncio
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.core.ouroboros.protector import (
    RollbackProtector,
    Snapshot,
    RestorePoint,
)


async def test_create_snapshot_basic():
    """Test basic snapshot creation functionality."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Create a test file
        test_file = Path(tmp_dir) / "test.py"
        test_file.write_text("print('hello')")
        
        # Create snapshot
        snapshot = await protector.create_snapshot(test_file, metadata={"test": "data"})
        
        assert isinstance(snapshot, Snapshot)
        assert snapshot.id.startswith("snap_")
        assert snapshot.file_path == test_file
        assert snapshot.content == "print('hello')"
        assert snapshot.metadata["test"] == "data"
        assert snapshot.timestamp > 0


async def test_create_snapshot_file_not_exists():
    """Test snapshot creation with non-existent file."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Try to create snapshot for non-existent file
        test_file = Path(tmp_dir) / "nonexistent.py"
        
        with pytest.raises(Exception):  # Should raise an exception
            await protector.create_snapshot(test_file)


async def test_create_restore_point_basic():
    """Test basic restore point creation."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Create test files
        file1 = Path(tmp_dir) / "file1.py"
        file1.write_text("content1")
        file2 = Path(tmp_dir) / "file2.py"
        file2.write_text("content2")
        
        # Create restore point
        rp = await protector.create_restore_point(
            name="test_rp",
            files=[file1, file2],
            metadata={"description": "test restore point"}
        )
        
        assert isinstance(rp, RestorePoint)
        assert rp.id.startswith("rp_")
        assert rp.name == "test_rp"
        assert len(rp.snapshots) == 2
        assert rp.metadata["description"] == "test restore point"
        assert rp.timestamp > 0


async def test_restore_snapshot_success():
    """Test successful snapshot restoration."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Create a test file
        test_file = Path(tmp_dir) / "test.py"
        test_file.write_text("original content")
        
        # Create snapshot
        snapshot = await protector.create_snapshot(test_file)
        
        # Modify the file
        test_file.write_text("modified content")
        
        # Restore from snapshot
        success = await protector.restore_snapshot(snapshot.id)
        
        assert success is True
        assert test_file.read_text() == "original content"


async def test_restore_snapshot_not_found():
    """Test restoration of non-existent snapshot."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Try to restore from non-existent snapshot
        success = await protector.restore_snapshot("nonexistent_id")
        
        assert success is False


async def test_restore_point_success():
    """Test successful restore point restoration."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Create test files
        file1 = Path(tmp_dir) / "file1.py"
        file1.write_text("content1")
        file2 = Path(tmp_dir) / "file2.py"
        file2.write_text("content2")
        
        # Create restore point
        rp = await protector.create_restore_point(
            name="test_rp",
            files=[file1, file2]
        )
        
        # Modify the files
        file1.write_text("modified1")
        file2.write_text("modified2")
        
        # Restore from restore point
        success = await protector.restore_point(rp.id)
        
        assert success is True
        assert file1.read_text() == "content1"
        assert file2.read_text() == "content2"


async def test_restore_point_not_found():
    """Test restoration of non-existent restore point."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Try to restore from non-existent restore point
        success = await protector.restore_point("nonexistent_id")
        
        assert success is False


async def test_git_checkpoint_disabled():
    """Test git checkpoint when git is disabled."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10, use_git=False)
        
        # Should return None when git is disabled
        result = await protector.git_checkpoint(Path(tmp_dir), "test message")
        
        assert result is None


async def test_git_restore_disabled():
    """Test git restore when git is disabled."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10, use_git=False)
        
        # Should return False when git is disabled
        result = await protector.git_restore(Path(tmp_dir), "test_checkpoint")
        
        assert result is False


async def test_get_snapshot_history():
    """Test getting snapshot history for a file."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Create a test file
        test_file = Path(tmp_dir) / "test.py"
        test_file.write_text("content1")
        
        # Create multiple snapshots
        snapshot1 = await protector.create_snapshot(test_file)
        test_file.write_text("content2")
        snapshot2 = await protector.create_snapshot(test_file)
        
        # Get history
        history = protector.get_snapshot_history(test_file, limit=5)
        
        assert len(history) == 2
        assert history[0].id == snapshot2.id  # Most recent first
        assert history[1].id == snapshot1.id


async def test_list_restore_points():
    """Test listing restore points."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=10)
        
        # Create a test file
        test_file = Path(tmp_dir) / "test.py"
        test_file.write_text("content")
        
        # Create restore point
        rp = await protector.create_restore_point(name="test_rp", files=[test_file])
        
        # List restore points
        points = protector.list_restore_points()
        
        assert len(points) == 1
        assert points[0]["name"] == "test_rp"
        assert points[0]["id"] == rp.id


async def test_cleanup_old_snapshots():
    """Test cleanup of old snapshots."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        protector = RollbackProtector(snapshot_dir=Path(tmp_dir), max_snapshots=2)
        
        # Create a test file
        test_file = Path(tmp_dir) / "test.py"
        test_file.write_text("content")
        
        # Create more snapshots than limit
        snapshot1 = await protector.create_snapshot(test_file)
        snapshot2 = await protector.create_snapshot(test_file)
        snapshot3 = await protector.create_snapshot(test_file)
        
        # Should have cleaned up oldest snapshot
        assert len(protector._snapshots) == 2
        assert snapshot1.id not in protector._snapshots


def test_import_smoke_test():
    """Verify that the module can be imported without errors."""
    assert RollbackProtector is not None
    assert Snapshot is not None
    assert RestorePoint is not None