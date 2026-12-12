# [Ouroboros] Modified by Ouroboros (op=op-01a169b8-) at 2026-10-23 17:11 UTC
# Reason: `backend/core/safe_fd.py` has no corresponding test module. CREATE `tests/test_safe_fd.py` containing focused tests for 

import asyncio
import errno
import logging
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest

from backend.core.safe_fd import (
    SafeFDConfig,
    FDStatus,
    FDInfo,
    get_fd_status,
    safe_close,
    safe_open,
    safe_dup,
    safe_dup2,
    safe_fd_context,
    async_safe_fd_context,
    SafeFDManager,
    SafeFDHandle,
    migrate_fd_close,
    wrap_fd,
    is_safe_to_close,
    get_fd_statistics,
)


class TestSafeFD:
    def test_import_smoke(self):
        # Ensure all public functions can be imported
        assert callable(get_fd_status)
        assert callable(safe_close)
        assert callable(safe_open)
        assert callable(safe_dup)
        assert callable(safe_dup2)
        assert callable(safe_fd_context)
        assert callable(async_safe_fd_context)
        assert callable(SafeFDManager)
        assert callable(SafeFDHandle)
        assert callable(migrate_fd_close)
        assert callable(wrap_fd)
        assert callable(is_safe_to_close)
        assert callable(get_fd_statistics)

    def test_get_fd_status_negative_fd(self):
        # Test status of negative FD
        info = get_fd_status(-1)
        assert info.fd == -1
        assert info.status == FDStatus.INVALID
        assert "Negative file descriptor" in info.error_msg



    def test_safe_open_and_close(self):
        # Test basic open/close functionality
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            fd = safe_open(path, os.O_RDONLY)
            assert isinstance(fd, int)
            assert fd >= 0
            
            # Close it
            result = safe_close(fd)
            assert result is True

    def test_safe_dup(self):
        # Test duplication of FD
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            fd1 = safe_open(path, os.O_RDONLY)
            fd2 = safe_dup(fd1)
            
            assert isinstance(fd2, int)
            assert fd2 != fd1
            
            # Both should be valid
            assert get_fd_status(fd1).status == FDStatus.OWNED
            assert get_fd_status(fd2).status == FDStatus.OWNED
            
            safe_close(fd1)
            safe_close(fd2)

    def test_safe_dup2(self):
        # Test duplication to specific number
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            fd1 = safe_open(path, os.O_RDONLY)
            fd2 = safe_dup2(fd1, 100)  # Duplicate to fd 100
            
            assert fd2 == 100
            safe_close(fd1)
            safe_close(fd2)

    def test_safe_fd_context(self):
        # Test context manager
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            with safe_fd_context(path, os.O_RDONLY) as fd:
                assert isinstance(fd, int)
                assert get_fd_status(fd).status == FDStatus.OWNED
            
            # Should be closed now
            assert get_fd_status(fd).status == FDStatus.INVALID

    @pytest.mark.asyncio
    async def test_async_safe_fd_context(self):
        # Test async context manager
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            async with async_safe_fd_context(path, os.O_RDONLY) as fd:
                assert isinstance(fd, int)
                assert get_fd_status(fd).status == FDStatus.OWNED
            
            # Should be closed now
            assert get_fd_status(fd).status == FDStatus.INVALID

    def test_wrap_fd(self):
        # Test wrapping an externally opened FD
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            fd = os.open(path, os.O_RDONLY)
            
            # Wrap it
            wrapped_fd = wrap_fd(fd, path)
            assert wrapped_fd == fd
            
            # Should now be tracked
            assert get_fd_status(fd).status == FDStatus.OWNED
            
            safe_close(fd)


    def test_manager_basic(self):
        # Test basic manager functionality
        manager = SafeFDManager()
        assert isinstance(manager, SafeFDManager)

    def test_manager_open_close(self):
        # Test manager open/close
        manager = SafeFDManager()
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            fd = manager.open(path, os.O_RDONLY)
            assert isinstance(fd, int)
            
            result = manager.close(fd)
            assert result is True

    def test_manager_context(self):
        # Test manager context
        manager = SafeFDManager()
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            with manager.open_context(path, os.O_RDONLY) as fd:
                assert isinstance(fd, int)
                
            # Should be closed now
            assert get_fd_status(fd).status == FDStatus.INVALID

    @pytest.mark.asyncio
    async def test_manager_async_context(self):
        # Test manager async context
        manager = SafeFDManager()
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            async with manager.async_open_context(path, os.O_RDONLY) as fd:
                assert isinstance(fd, int)
                
            # Should be closed now
            assert get_fd_status(fd).status == FDStatus.INVALID

    def test_migrate_fd_close(self):
        # Test migration helper function
        with tempfile.NamedTemporaryFile() as tmp:
            path = tmp.name
            fd = safe_open(path, os.O_RDONLY)
            
            # Should work like safe_close
            result = migrate_fd_close(fd)
            assert result is True



