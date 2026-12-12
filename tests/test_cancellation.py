# [Ouroboros] Modified by Ouroboros (op=op-01a169a1-) at 2026-10-23 16:41 UTC
# Reason: `backend/core/cancellation.py` has no corresponding test module. CREATE `tests/test_cancellation.py` containing focused 

import asyncio
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from backend.core.cancellation import (
    CancellationToken,
    CancelledError,
    CancellationRecord,
    get_root_token,
    reset_root_token,
)


class TestCancellationToken:
    def test_initial_state(self):
        token = CancellationToken("test")
        assert not token.is_cancelled
        assert token.reason == ""

    def test_cancel(self):
        token = CancellationToken("test")
        token.cancel("test reason")
        assert token.is_cancelled
        assert token.reason == "test reason"

    def test_cancel_is_idempotent(self):
        token = CancellationToken("test")
        token.cancel("first")
        assert token.is_cancelled
        assert token.reason == "first"
        
        # Second cancel should be no-op
        token.cancel("second")
        assert token.is_cancelled
        assert token.reason == "first"

    def test_throw_if_cancelled(self):
        token = CancellationToken("test")
        token.throw_if_cancelled()  # Should not raise
        
        token.cancel("test reason")
        with pytest.raises(CancelledError, match="test reason"):
            token.throw_if_cancelled()

    def test_wait_async(self):
        token = CancellationToken("test")
        
        async def check_wait():
            assert not await token.wait(timeout=0.01)
            token.cancel("test")
            assert await token.wait()
        
        asyncio.run(check_wait())

    def test_wait_sync(self):
        token = CancellationToken("test")
        
        # Should return False immediately if not cancelled
        assert not token.wait_sync(timeout=0.01)
        
        # Cancel and check sync wait
        token.cancel("test")
        assert token.wait_sync()

    def test_create_child(self):
        parent = CancellationToken("parent")
        child = parent.create_child("child")
        
        assert child.name == "child"
        assert child._parent is parent
        assert child in parent._children


    def test_on_cancel_callback(self):
        token = CancellationToken("test")
        callback_called = threading.Event()
        
        def callback(t):
            callback_called.set()
            
        token.on_cancel(callback)
        token.cancel("test")
        
        assert callback_called.wait(timeout=1.0)

    def test_on_cancel_callback_already_cancelled(self):
        token = CancellationToken("test")
        token.cancel("test")
        
        callback_called = threading.Event()
        
        def callback(t):
            callback_called.set()
            
        token.on_cancel(callback)
        assert callback_called.wait(timeout=1.0)

    def test_scope_context_manager(self):
        async def check_scope():
            token = CancellationToken("test")
            
            async with token.scope():
                pass
            
            # Should not raise if not cancelled
            assert not token.is_cancelled
            
            # Cancel and check that scope raises
            token.cancel("test reason")
            
            try:
                async with token.scope():
                    pass
                assert False, "Should have raised CancelledError"
            except CancelledError as e:
                assert str(e) == "test reason"
        
        asyncio.run(check_scope())

    def test_get_stats(self):
        parent = CancellationToken("parent")
        child = parent.create_child("child")
        stats = parent.get_stats()
        
        assert stats["name"] == "parent"
        assert not stats["cancelled"]
        assert stats["children"] == 1
        assert stats["callbacks"] == 0

    def test_repr(self):
        token = CancellationToken("test")
        assert "ACTIVE" in repr(token)
        
        token.cancel("test")
        assert "CANCELLED" in repr(token)


class TestCancellationRecord:
    def test_to_dict_from_dict(self):
        record = CancellationRecord(
            cancelled=True,
            reason="test",
            cancelled_at=123.456,
            token_name="token1"
        )
        
        data = record.to_dict()
        assert data["cancelled"] is True
        assert data["reason"] == "test"
        assert data["cancelled_at"] == 123.456
        assert data["token_name"] == "token1"
        
        restored = CancellationRecord.from_dict(data)
        assert restored.cancelled is True
        assert restored.reason == "test"
        assert restored.cancelled_at == 123.456
        assert restored.token_name == "token1"


class TestRootToken:
    def test_get_root_token(self):
        token1 = get_root_token()
        token2 = get_root_token()
        
        assert token1 is token2
        assert token1.name == "root"
        assert token1._propagate_ipc is True

    def test_reset_root_token(self):
        old_token = get_root_token()
        new_token = reset_root_token()
        
        assert old_token is not new_token
        assert new_token.name == "root"
        assert new_token._propagate_ipc is True


class TestIPC:
    def test_write_ipc_and_check_ipc(self):
        # Setup
        token = CancellationToken("test", propagate_ipc=True)
        
        # Mock the IPC directory
        with patch("backend.core.cancellation._IPC_DIR") as mock_dir:
            mock_dir.mkdir.return_value = None
            mock_dir.__truediv__ = lambda x, y: Path(f"{x}/{y}")
            mock_file = Path("/tmp/cancellation.json")
            mock_dir.__str__ = lambda: "/tmp"
            
            with patch("backend.core.cancellation._CANCEL_FILE", mock_file):
                # Cancel token
                token.cancel("test reason")
                
                # Check that IPC file was written
                assert mock_file.exists()
                
                # Read and check content
                content = json.loads(mock_file.read_text())
                assert content["cancelled"] is True
                assert content["reason"] == "test reason"
                assert content["token_name"] == "test"
                
                # Check IPC via the static method
                result = CancellationToken.check_ipc()
                assert result is not None
                assert result.cancelled is True
                assert result.reason == "test reason"
                assert result.token_name == "test"
                
                # Cleanup
                mock_file.unlink(missing_ok=True)

    def test_check_ipc_no_file(self):
        with patch("backend.core.cancellation._CANCEL_FILE") as mock_file:
            mock_file.exists.return_value = False
            
            result = CancellationToken.check_ipc()
            assert result is None

    def test_clear_ipc(self):
        with patch("backend.core.cancellation._CANCEL_FILE") as mock_file:
            mock_file.exists.return_value = True
            
            CancellationToken.clear_ipc()
            
            # Should have attempted to unlink the file
            assert mock_file.unlink.called


class TestCancelledError:
    def test_cancelled_error_creation(self):
        error = CancelledError("test reason")
        assert str(error) == "test reason"
        assert error.reason == "test reason"

        error2 = CancelledError()
        assert str(error2) == "Operation cancelled"
        assert error2.reason == ""
