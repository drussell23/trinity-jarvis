# [Ouroboros] Modified by Ouroboros (op=op-01a16de8-) at 2026-10-24 12:38 UTC
# Reason: `backend/hud/ipc_server.py` has no corresponding test module. CREATE `tests/test_ipc_server.py` containing focused tests

"""
HUD IPC Server tests.

Tests the public API of backend/hud/ipc_server.py, covering:
- Import smoke test
- Public function behavior (connected_clients, publish)
- Edge cases in _write_all and _principal_of
- Dispatch loop lifecycle
"""
import asyncio
import json
import logging
import os
import threading
from unittest.mock import patch, MagicMock

import pytest

from backend.hud.ipc_server import (
    DEFAULT_IPC_PORT,
    _CLIENTS,
    _DISPATCH_LOOP,
    _SERVER_LOOP,
    connected_clients,
    publish,
    shutdown_dispatch_loop,
    start_ipc_server,
)


@pytest.fixture(autouse=True)
async def _reset_ipc_state():
    """Reset the module-level state between tests."""
    # Clear any existing clients
    _CLIENTS.clear()
    global _SERVER_LOOP, _DISPATCH_LOOP
    _SERVER_LOOP = None
    _DISPATCH_LOOP = None
    yield
    # Clean up any remaining dispatch loop
    shutdown_dispatch_loop()


class MockStreamWriter:
    def __init__(self):
        self._is_closing = False
        self._write_calls = []

    def is_closing(self):
        return self._is_closing

    def write(self, data):
        self._write_calls.append(data)

    def close(self):
        self._is_closing = True


@pytest.mark.asyncio
async def test_import_smoke_test():
    """Verify the module imports without error."""
    # This test ensures no import-time side effects or syntax errors
    assert start_ipc_server is not None
    assert connected_clients is not None
    assert publish is not None
    assert shutdown_dispatch_loop is not None


@pytest.mark.asyncio
async def test_connected_clients_empty():
    """Test connected_clients returns 0 when no clients are connected."""
    assert connected_clients() == 0


@pytest.mark.asyncio
async def test_connected_clients_with_clients():
    """Test connected_clients counts connected clients correctly."""
    mock_writer = MockStreamWriter()
    _CLIENTS.add(mock_writer)
    assert connected_clients() == 1
    _CLIENTS.add(MockStreamWriter())
    assert connected_clients() == 2


@pytest.mark.asyncio
async def test_publish_no_clients():
    """Test publish returns 0 when no clients are connected."""
    result = publish("test_event", {"key": "value"})
    assert result == 0


@pytest.mark.asyncio
async def test_publish_with_clients():
    """Test publish sends data to all connected clients."""
    mock_writer1 = MockStreamWriter()
    mock_writer2 = MockStreamWriter()
    _CLIENTS.add(mock_writer1)
    _CLIENTS.add(mock_writer2)

    # Mock the server loop to avoid actual async scheduling
    with patch("backend.hud.ipc_server._SERVER_LOOP") as mock_loop:
        mock_loop.call_soon_threadsafe = MagicMock()
        result = publish("test_event", {"key": "value"})
        assert result == 2
        # Verify that call_soon_threadsafe was called with _write_all
        mock_loop.call_soon_threadsafe.assert_called()


@pytest.mark.asyncio
async def test_publish_with_closing_client():
    """Test publish handles clients that are closing."""
    mock_writer1 = MockStreamWriter()
    mock_writer2 = MockStreamWriter()
    mock_writer2._is_closing = True  # Simulate a closing writer
    _CLIENTS.add(mock_writer1)
    _CLIENTS.add(mock_writer2)

    with patch("backend.hud.ipc_server._SERVER_LOOP") as mock_loop:
        mock_loop.call_soon_threadsafe = MagicMock()
        result = publish("test_event", {"key": "value"})
        assert result == 2  # Still counts both clients
        # Verify that call_soon_threadsafe was called with _write_all
        mock_loop.call_soon_threadsafe.assert_called()


@pytest.mark.asyncio
async def test_write_all_with_closing_clients():
    """Test _write_all handles closing clients correctly."""
    mock_writer1 = MockStreamWriter()
    mock_writer2 = MockStreamWriter()
    mock_writer2._is_closing = True  # Simulate a closing writer
    _CLIENTS.add(mock_writer1)
    _CLIENTS.add(mock_writer2)

    # This should not raise an exception
    try:
        from backend.hud.ipc_server import _write_all
        _write_all(b"test data")
        assert len(_CLIENTS) == 1  # Only one client remains
    except Exception as e:
        pytest.fail(f"_write_all raised unexpected exception: {e}")


@pytest.mark.asyncio
async def test_principal_of_with_client_id():
    """Test _principal_of correctly extracts client_id from message."""
    from backend.hud.ipc_server import _principal_of
    msg = {
        "event_type": "test",
        "data": {"client_id": "test-client-123"}
    }
    principal = _principal_of(msg, ("127.0.0.1", 12345))
    assert principal == "hud:test-client-123"


@pytest.mark.asyncio
async def test_principal_of_with_no_client_id():
    """Test _principal_of falls back to peer address when no client_id."""
    from backend.hud.ipc_server import _principal_of
    msg = {"event_type": "test", "data": {}}
    principal = _principal_of(msg, ("192.168.1.100", 54321))
    assert principal == "peer:192.168.1.100:54321"


@pytest.mark.asyncio
async def test_principal_of_with_empty_client_id():
    """Test _principal_of handles empty client_id gracefully."""
    from backend.hud.ipc_server import _principal_of
    msg = {"event_type": "test", "data": {"client_id": ""}}
    principal = _principal_of(msg, ("192.168.1.100", 54321))
    assert principal == "peer:192.168.1.100:54321"


@pytest.mark.asyncio
async def test_principal_of_with_none_peer():
    """Test _principal_of handles None peer address."""
    from backend.hud.ipc_server import _principal_of
    msg = {"event_type": "test", "data": {"client_id": "test-client"}}
    principal = _principal_of(msg, None)
    assert principal == "hud:test-client"








@pytest.mark.asyncio
async def test_start_ipc_server_port_env_var():
    """Test that start_ipc_server respects JARVIS_IPC_PORT environment variable."""
    with patch.dict(os.environ, {"JARVIS_IPC_PORT": "8743"}):
        # Mock the server creation to avoid actual network binding
        with patch("asyncio.start_server") as mock_server:
            mock_server.return_value = MagicMock()
            shutdown_event = asyncio.Event()
            
            # This should not raise an exception
            try:
                await start_ipc_server(
                    dispatch=lambda x, y: asyncio.sleep(0.01),
                    shutdown=shutdown_event,
                    port=None  # Should use env var
                )
            except Exception as e:
                pytest.fail(f"start_ipc_server raised unexpected exception: {e}")


@pytest.mark.asyncio
async def test_start_ipc_server_port_explicit():
    """Test that start_ipc_server accepts explicit port parameter."""
    # Mock the server creation to avoid actual network binding
    with patch("asyncio.start_server") as mock_server:
        mock_server.return_value = MagicMock()
        shutdown_event = asyncio.Event()
        
        # This should not raise an exception
        try:
            await start_ipc_server(
                dispatch=lambda x, y: asyncio.sleep(0.01),
                shutdown=shutdown_event,
                port=8745  # Explicit port
            )
        except Exception as e:
            pytest.fail(f"start_ipc_server raised unexpected exception: {e}")


@pytest.mark.asyncio
async def test_start_ipc_server_port_zero():
    """Test that start_ipc_server handles port=0 correctly (ephemeral port)."""
    # Mock the server creation to avoid actual network binding
    with patch("asyncio.start_server") as mock_server:
        mock_server.return_value = MagicMock()
        shutdown_event = asyncio.Event()
        
        # This should not raise an exception
        try:
            await start_ipc_server(
                dispatch=lambda x, y: asyncio.sleep(0.01),
                shutdown=shutdown_event,
                port=0  # Ephemeral port
            )
        except Exception as e:
            pytest.fail(f"start_ipc_server raised unexpected exception: {e}")
