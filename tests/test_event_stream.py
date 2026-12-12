# [Ouroboros] Modified by Ouroboros (op=op-01a1693a-) at 2026-10-23 14:48 UTC
# Reason: `backend/core/event_stream.py` has no corresponding test module. CREATE `tests/test_event_stream.py` containing focused 

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import WebSocket, WebSocketDisconnect
from starlette.requests import Request
from starlette.responses import StreamingResponse

from backend.core.event_stream import (
    BufferEntry,
    ChannelConfig,
    ClientSession,
    DropPolicy,
    EventStreamProtocol,
    ReplayBuffer,
    resolve_channel,
)

class _FakeWebSocket:
    def __init__(self):
        self.accepted = False
        self.receive_text_calls = 0
        self.send_text_calls = []
        self.disconnect_code = None
        self.disconnect_reason = None

    async def accept(self):
        self.accepted = True

    async def receive_text(self):
        self.receive_text_calls += 1
        if self.receive_text_calls == 1:
            return json.dumps({
                "v": 1,
                "type": "handshake",
                "last_ack": 0,
                "channels": ["command", "voice"]
            })
        else:
            # Simulate client sending a command
            return json.dumps({
                "type": "jarvis_command",
                "payload": {"text": "hello"}
            })

    async def send_text(self, message):
        self.send_text_calls.append(message)

    async def disconnect(self, code=1000, reason=None):
        self.disconnect_code = code
        self.disconnect_reason = reason


class TestEventStream:
    def test_resolve_channel(self):
        # Test default channel resolution
        assert resolve_channel("jarvis_command") == "command"
        assert resolve_channel("voice_command") == "command"
        assert resolve_channel("ml_audio_stream") == "voice"
        assert resolve_channel("notification") == "governance"
        assert resolve_channel("system_metrics") == "telemetry"
        assert resolve_channel("vision_analyze") == "vision"

        # Test unknown message type defaults to command channel
        assert resolve_channel("unknown_type") == "command"

    def test_buffer_entry_dataclass(self):
        entry = BufferEntry(seq=1, channel="test", ts=123.456, payload={"key": "value"})
        assert entry.seq == 1
        assert entry.channel == "test"
        assert entry.ts == 123.456
        assert entry.payload == {"key": "value"}

    def test_channel_config_dataclass(self):
        config = ChannelConfig(
            name="test",
            priority=0,
            drop_policy=DropPolicy.NEVER,
            buffer_size=100
        )
        assert config.name == "test"
        assert config.priority == 0
        assert config.drop_policy == DropPolicy.NEVER
        assert config.buffer_size == 100

    def test_replay_buffer_initialization(self):
        buffer = ReplayBuffer(maxlen=10)
        assert len(buffer._buffer) == 0
        assert buffer.head_seq == 0

    async def test_replay_buffer_append_and_head_seq(self):
        buffer = ReplayBuffer()
        seq1 = await buffer.append("test", {"key": "value1"})
        seq2 = await buffer.append("test", {"key": "value2"})
        assert seq1 == 1
        assert seq2 == 2
        assert buffer.head_seq == 2

    async def test_replay_buffer_replay_from(self):
        buffer = ReplayBuffer()
        seq1 = await buffer.append("test", {"key": "value1"})
        seq2 = await buffer.append("test", {"key": "value2"})
        entries = await buffer.replay_from(0)
        assert len(entries) == 2
        assert entries[0].seq == 1
        assert entries[1].seq == 2

    async def test_replay_buffer_replay_from_filtered(self):
        buffer = ReplayBuffer()
        seq1 = await buffer.append("test", {"key": "value1"})
        seq2 = await buffer.append("vision", {"key": "value2"})
        entries = await buffer.replay_from(0, channels={"vision"})
        assert len(entries) == 1
        assert entries[0].channel == "vision"

    def test_client_session_dataclass(self):
        session = ClientSession(client_id="test_id", websocket=MagicMock())
        assert session.client_id == "test_id"
        assert not session.legacy_mode
        assert session.last_client_ack == 0
        assert session.subscribed_channels == set(["command", "voice", "governance", "telemetry", "vision"])

    async def test_event_stream_protocol_initialization(self):
        protocol = EventStreamProtocol()
        assert protocol._replay_buffer is not None
        assert len(protocol._sessions) == 0
        assert len(protocol._channels) == 5
        assert protocol._sync_task is None
        assert not protocol._shutdown

    async def test_event_stream_protocol_start_stop(self):
        protocol = EventStreamProtocol()
        protocol.start()
        assert protocol._sync_task is not None
        await protocol.stop()
        assert protocol._shutdown


    @patch('asyncio.create_task')
    async def test_event_stream_protocol_start_with_existing_task(self, mock_create_task):
        protocol = EventStreamProtocol()
        # Set up a fake done task
        mock_task = MagicMock()
        mock_task.done.return_value = True
        protocol._sync_task = mock_task
        
        protocol.start()  # Should create new task since old one is done
        assert mock_create_task.call_count == 1

    async def test_handshake_normal(self):
        fake_ws = _FakeWebSocket()
        protocol = EventStreamProtocol()
        session = ClientSession(client_id="test", websocket=fake_ws)
        
        # Call _handshake method directly
        result_session = await protocol._handshake(session)
        assert not result_session.legacy_mode
        assert len(fake_ws.send_text_calls) == 1
        sent_message = json.loads(fake_ws.send_text_calls[0])
        assert sent_message['d']['type'] == 'handshake_ack'

    async def test_handshake_timeout(self):
        fake_ws = _FakeWebSocket()
        # Override receive_text to simulate timeout (no response)
        original_recv = fake_ws.receive_text
        
        async def slow_receive():
            await asyncio.sleep(3.0)  # Longer than HANDSHAKE_TIMEOUT_S
            return original_recv()
        
        fake_ws.receive_text = slow_receive
        protocol = EventStreamProtocol()
        session = ClientSession(client_id="test", websocket=fake_ws)
        
        result_session = await protocol._handshake(session)
        assert result_session.legacy_mode  # Should fall back to legacy mode

    async def test_handshake_invalid_first_message(self):
        fake_ws = _FakeWebSocket()
        # Modify first received message to be non-handshake
        original_recv = fake_ws.receive_text
        
        async def fake_recv():
            return json.dumps({"type": "not_handshake", "v": 1})
        
        fake_ws.receive_text = fake_recv
        protocol = EventStreamProtocol()
        session = ClientSession(client_id="test", websocket=fake_ws)
        
        result_session = await protocol._handshake(session)
        assert result_session.legacy_mode

    async def test_replay_no_missed_events(self):
        fake_ws = _FakeWebSocket()
        protocol = EventStreamProtocol()
        session = ClientSession(client_id="test", websocket=fake_ws)
        
        # Set up replay buffer with some entries
        await protocol._replay_buffer.append("test", {"key": "value1"})
        await protocol._replay_buffer.append("test", {"key": "value2"})
        
        session.last_client_ack = 2  # Client has seen all events
        
        with patch.object(protocol, '_send_event') as mock_send:
            await protocol._replay(session)
            mock_send.assert_not_called()  # No replay should be sent since client is up-to-date


    async def test_send_raw(self):
        fake_ws = _FakeWebSocket()
        protocol = EventStreamProtocol()
        session = ClientSession(client_id="test", websocket=fake_ws)
        
        await protocol._send_raw(session, json.dumps({"test": "data"}))
        assert len(fake_ws.send_text_calls) == 1
        assert fake_ws.send_text_calls[0] == '{"test": "data"}'

    async def test_send_event(self):
        fake_ws = _FakeWebSocket()
        protocol = EventStreamProtocol()
        session = ClientSession(client_id="test", websocket=fake_ws)
        
        # Ensure the session subscribes to 'command' channel
        session.subscribed_channels.add('command')
        
        with patch.object(protocol, '_send_raw') as mock_send:
            await protocol._send_event(session, "command", {"type": "test_message", "data": "test"})
            assert mock_send.called



    async def test_unwrap_inbound(self):
        protocol = EventStreamProtocol()
        frame = {
            "v": 1,
            "ack": 5,
            "ch": "command",
            "d": {"type": "test_command", "data": "test"}
        }
        
        session = ClientSession(client_id="test", websocket=MagicMock())
        session.last_client_ack = 0
        
        inner = protocol._unwrap_inbound(frame, session)
        assert inner is not None
        assert inner["type"] == "test_command"
        assert session.last_client_ack == 5


