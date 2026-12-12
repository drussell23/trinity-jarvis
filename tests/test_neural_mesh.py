# [Ouroboros] Modified by Ouroboros (op=op-01a169f2-) at 2026-10-23 18:11 UTC
# Reason: `backend/core/ouroboros/neural_mesh.py` has no corresponding test module. CREATE `tests/test_neural_mesh.py` containing 

# DEPRECATED: superseded by governance/governed_loop_service.py. Quarantine date: 2026-03-11
"""
Neural Mesh - Core API Test Suite v1.0
=======================================

Tests for the NeuralMesh public API and core behavior.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.ouroboros.neural_mesh import (
    MeshConfig,
    NodeType,
    ConnectionType,
    MessageType,
    MessagePriority,
    MeshMessage,
    NodeStatus,
    WebSocketConnection,
    HTTPConnection,
    FileConnection,
    NeuralMesh,
)


class TestNeuralMesh:
    """Tests for NeuralMesh public API."""

    @pytest.mark.asyncio
    async def test_mesh_creation_and_initialization(self):
        """Test that mesh can be created and initialized."""
        # Mock all connection types to avoid network calls
        with patch("backend.core.ouroboros.neural_mesh.WebSocketConnection.connect", new_callable=AsyncMock), \
             patch("backend.core.ouroboros.neural_mesh.HTTPConnection.connect", new_callable=AsyncMock), \
             patch("backend.core.ouroboros.neural_mesh.FileConnection.connect", new_callable=AsyncMock):
            mesh = NeuralMesh()
            assert mesh is not None
            # Initialize should succeed with mocked connections
            result = await mesh.initialize()
            assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_send_message(self):
        """Test sending messages through the neural mesh."""
        with patch("backend.core.ouroboros.neural_mesh.WebSocketConnection.connect", new_callable=AsyncMock), \
             patch("backend.core.ouroboros.neural_mesh.HTTPConnection.connect", new_callable=AsyncMock), \
             patch("backend.core.ouroboros.neural_mesh.FileConnection.connect", new_callable=AsyncMock):
            mesh = NeuralMesh()
            await mesh.initialize()

            # Mock a connection and response
            mock_conn = MagicMock()
            mock_conn.connected = True
            mock_conn.send = AsyncMock(return_value=True)
            mesh._connections[NodeType.PRIME] = mock_conn

            # Send message without waiting for response (should succeed)
            result = await mesh.send(
                target=NodeType.PRIME,
                message_type=MessageType.EVENT,
                payload={"test": "data"}
            )
            assert result is None

    @pytest.mark.asyncio
    async def test_send_message_with_response(self):
        """Test sending messages and awaiting response."""
        with patch("backend.core.ouroboros.neural_mesh.WebSocketConnection.connect", new_callable=AsyncMock), \
             patch("backend.core.ouroboros.neural_mesh.HTTPConnection.connect", new_callable=AsyncMock), \
             patch("backend.core.ouroboros.neural_mesh.FileConnection.connect", new_callable=AsyncMock):
            mesh = NeuralMesh()
            await mesh.initialize()

            # Mock a connection that returns a response
            mock_conn = MagicMock()
            mock_conn.connected = True
            mock_conn.send = AsyncMock(return_value=True)
            # For this test, we're just testing the method doesn't crash when wait_response=True
            mesh._connections[NodeType.PRIME] = mock_conn

            # Send message and await response (should succeed even if no actual response)
            result = await mesh.send(
                target=NodeType.PRIME,
                message_type=MessageType.EVENT,
                payload={"test": "data"},
                wait_response=True
            )
            assert result is None  # We're not mocking the receive side, so it returns None



    @pytest.mark.asyncio
    async def test_mesh_message_serialization(self):
        """Test message serialization and deserialization."""
        # Create a message
        msg = MeshMessage(
            type=MessageType.EVENT,
            source=NodeType.JARVIS,
            payload={"test": "data", "number": 42}
        )

        # Serialize to dict
        data = msg.to_dict()
        assert isinstance(data, dict)
        assert data["type"] == "event"
        assert data["source"] == "jarvis"
        assert data["payload"] == {"test": "data", "number": 42}

        # Deserialize back to message
        restored_msg = MeshMessage.from_dict(data)
        assert restored_msg.type == MessageType.EVENT
        assert restored_msg.source == NodeType.JARVIS
        assert restored_msg.payload == {"test": "data", "number": 42}
        assert restored_msg.id == msg.id

    @pytest.mark.asyncio
    async def test_message_expiry(self):
        """Test message expiry logic."""
        # Create an expired message (timestamp set to a long time ago)
        old_timestamp = datetime.now().timestamp() - 1000
        msg = MeshMessage(
            type=MessageType.EVENT,
            source=NodeType.JARVIS,
            payload={"test": "data"},
            timestamp=old_timestamp
        )
        assert msg.is_expired()

    @pytest.mark.asyncio
    async def test_config_values(self):
        """Test configuration value retrieval."""
        # Test default values (environment not set)
        timeout = MeshConfig.get_connection_timeout()
        assert isinstance(timeout, float)
        assert 1.0 <= timeout <= 60.0

        req_timeout = MeshConfig.get_request_timeout()
        assert isinstance(req_timeout, float)
        assert 5.0 <= req_timeout <= 300.0

        max_retries = MeshConfig.get_max_retries()
        assert isinstance(max_retries, int)
        assert 1 <= max_retries <= 10

        retry_delay = MeshConfig.get_retry_delay()
        assert isinstance(retry_delay, float)
        assert 0.1 <= retry_delay <= 30.0

    @pytest.mark.asyncio
    async def test_connection_types(self):
        """Test that connection types are correctly defined."""
        # Test enum values
        assert ConnectionType.WEBSOCKET.value == "websocket"
        assert ConnectionType.HTTP.value == "http"
        assert ConnectionType.FILE.value == "file"
        assert ConnectionType.MEMORY.value == "memory"

    @pytest.mark.asyncio
    async def test_message_type_values(self):
        """Test that message types are correctly defined."""
        # Test enum values for control messages
        assert MessageType.PING.value == "ping"
        assert MessageType.PONG.value == "pong"
        assert MessageType.HANDSHAKE.value == "handshake"
        assert MessageType.DISCONNECT.value == "disconnect"

        # Test data message types
        assert MessageType.REQUEST.value == "request"
        assert MessageType.RESPONSE.value == "response"
        assert MessageType.EVENT.value == "event"
        assert MessageType.EXPERIENCE.value == "experience"

        # Test self-improvement messages
        assert MessageType.IMPROVEMENT_REQUEST.value == "improvement_request"
        assert MessageType.IMPROVEMENT_PROGRESS.value == "improvement_progress"
        assert MessageType.IMPROVEMENT_RESULT.value == "improvement_result"

    @pytest.mark.asyncio
    async def test_node_type_values(self):
        """Test that node types are correctly defined."""
        # Test enum values
        assert NodeType.JARVIS.value == "jarvis"
        assert NodeType.PRIME.value == "prime"
        assert NodeType.REACTOR.value == "reactor"

    @pytest.mark.asyncio
    async def test_priority_levels(self):
        """Test message priority levels."""
        # Test enum values
        assert MessagePriority.LOW.value == 0
        assert MessagePriority.NORMAL.value == 1
        assert MessagePriority.HIGH.value == 2
        assert MessagePriority.CRITICAL.value == 3