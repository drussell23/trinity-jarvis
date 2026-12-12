# [Ouroboros] Modified by Ouroboros (op=op-01a16c58-) at 2026-10-24 05:21 UTC
# Reason: `backend/core/resilience/atomic_file_ops.py` has no corresponding test module. CREATE `tests/test_atomic_file_ops.py` co

from __future__ import annotations
import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.resilience.atomic_file_ops import (
    AtomicFileConfig,
    AtomicFileOps,
    AtomicReadError,
    AtomicWriteError,
    FileErrorType,
    get_atomic_file_ops,
)


class TestAtomicFileOps:
    @pytest.mark.asyncio
    async def test_import_smoke_test(self):
        # Verify the module can be imported and basic classes are accessible
        assert AtomicFileConfig is not None
        assert AtomicFileOps is not None
        assert AtomicReadError is not None
        assert AtomicWriteError is not None
        assert FileErrorType is not None
        assert get_atomic_file_ops is not None

    @pytest.mark.asyncio
    async def test_write_json_success(self, tmp_path):
        # Test successful JSON write
        ops = AtomicFileOps()
        test_file = tmp_path / "test.json"
        data = {"key": "value", "number": 42}
        
        checksum = await ops.write_json(test_file, data)
        
        assert isinstance(checksum, str)
        assert len(checksum) == 64  # SHA256 hex string
        
        # Verify file content
        content = await ops.read_json(test_file)
        assert content == data

    @pytest.mark.asyncio
    async def test_write_text_success(self, tmp_path):
        # Test successful text write
        ops = AtomicFileOps()
        test_file = tmp_path / "test.txt"
        content = "Hello, world!"
        
        checksum = await ops.write_text(test_file, content)
        
        assert isinstance(checksum, str)
        assert len(checksum) == 64  # SHA256 hex string
        
        # Verify file content
        read_content = await ops.read_text(test_file)
        assert read_content == content

    @pytest.mark.asyncio
    async def test_write_bytes_success(self, tmp_path):
        # Test successful bytes write
        ops = AtomicFileOps()
        test_file = tmp_path / "test.bin"
        content = b"Hello, binary world!"
        
        checksum = await ops.write_bytes(test_file, content)
        
        assert isinstance(checksum, str)
        assert len(checksum) == 64  # SHA256 hex string
        
        # Verify file content
        read_content = await ops.read_bytes(test_file)
        assert read_content == content

    @pytest.mark.asyncio
    async def test_write_json_with_config(self, tmp_path):
        # Test write with custom config
        config = AtomicFileConfig(
            max_retries=1,
            initial_delay_ms=10,
            verify_checksum=False,
        )
        ops = AtomicFileOps(config=config)
        test_file = tmp_path / "test.json"
        data = {"key": "value"}
        
        checksum = await ops.write_json(test_file, data)
        
        assert isinstance(checksum, str)
        assert len(checksum) == 64
        
        # Verify file content
        content = await ops.read_json(test_file)
        assert content == data

    @pytest.mark.asyncio
    async def test_write_with_retry_failure(self, tmp_path):
        # Test write failure after retries
        ops = AtomicFileOps()
        test_file = tmp_path / "test.json"
        
        with patch.object(ops, '_atomic_write', side_effect=Exception("Write failed")):
            with pytest.raises(AtomicWriteError) as exc_info:
                await ops.write_json(test_file, {"key": "value"})
        
        assert "Failed after 4 attempts" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_read_json_success(self, tmp_path):
        # Test successful JSON read
        ops = AtomicFileOps()
        test_file = tmp_path / "test.json"
        data = {"key": "value", "number": 42}
        
        # Write first
        await ops.write_json(test_file, data)
        
        # Read back
        read_data = await ops.read_json(test_file)
        assert read_data == data

    @pytest.mark.asyncio
    async def test_read_json_with_default(self, tmp_path):
        # Test read with default value for missing file
        ops = AtomicFileOps()
        test_file = tmp_path / "nonexistent.json"
        
        default_value = {"default": "value"}
        data = await ops.read_json(test_file, default=default_value)
        assert data == default_value

    @pytest.mark.asyncio
    async def test_read_json_invalid_json(self, tmp_path):
        # Test read with invalid JSON
        ops = AtomicFileOps()
        test_file = tmp_path / "invalid.json"
        
        # Write invalid JSON content
        await ops.write_text(test_file, "{invalid json}")
        
        with pytest.raises(AtomicReadError) as exc_info:
            await ops.read_json(test_file)
        
        assert "Invalid JSON" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_read_text_success(self, tmp_path):
        # Test successful text read
        ops = AtomicFileOps()
        test_file = tmp_path / "test.txt"
        content = "Hello, world!"
        
        # Write first
        await ops.write_text(test_file, content)
        
        # Read back
        read_content = await ops.read_text(test_file)
        assert read_content == content

    @pytest.mark.asyncio
    async def test_read_bytes_success(self, tmp_path):
        # Test successful bytes read
        ops = AtomicFileOps()
        test_file = tmp_path / "test.bin"
        content = b"Hello, binary world!"
        
        # Write first
        await ops.write_bytes(test_file, content)
        
        # Read back
        read_content = await ops.read_bytes(test_file)
        assert read_content == content


    @pytest.mark.asyncio
    async def test_delete_success(self, tmp_path):
        # Test successful file deletion
        ops = AtomicFileOps()
        test_file = tmp_path / "test.txt"
        
        # Create file
        await ops.write_text(test_file, "content")
        assert test_file.exists()
        
        # Delete it
        result = await ops.delete(test_file)
        assert result is True
        assert not test_file.exists()


    @pytest.mark.asyncio
    async def test_delete_dir_success(self, tmp_path):
        # Test successful directory deletion
        ops = AtomicFileOps()
        test_dir = tmp_path / "test_dir"
        test_dir.mkdir()
        
        # Create a file inside
        (test_dir / "file.txt").write_text("content")
        
        # Delete it
        result = await ops.delete_dir(test_dir)
        assert result is True
        assert not test_dir.exists()


    @pytest.mark.asyncio
    async def test_get_metrics(self, tmp_path):
        # Test metrics collection
        ops = AtomicFileOps()
        test_file = tmp_path / "test.json"
        
        # Perform some operations
        await ops.write_json(test_file, {"key": "value"})
        await ops.read_json(test_file)
        
        metrics = ops.get_metrics()
        assert isinstance(metrics, dict)
        assert metrics["writes"] >= 1
        assert metrics["reads"] >= 1

    @pytest.mark.asyncio
    async def test_get_atomic_file_ops_singleton(self):
        # Test singleton pattern
        ops1 = get_atomic_file_ops()
        ops2 = get_atomic_file_ops()
        
        assert ops1 is ops2


    @pytest.mark.asyncio
    async def test_write_with_backup(self, tmp_path):
        # Test write with backup enabled
        config = AtomicFileConfig(backup_on_write=True)
        ops = AtomicFileOps(config=config)
        test_file = tmp_path / "test.json"
        
        # Create original file
        await ops.write_json(test_file, {"original": "data"})
        
        # Write new content
        await ops.write_json(test_file, {"new": "data"})
        
        # Check that backup exists
        backup_file = test_file.with_suffix(test_file.suffix + ".bak")
        assert backup_file.exists()
        
        # Verify original content is in backup
        backup_content = await ops.read_json(backup_file)
        assert backup_content == {"original": "data"}
