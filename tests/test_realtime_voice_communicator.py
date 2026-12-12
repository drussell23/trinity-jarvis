# [Ouroboros] Modified by Ouroboros (op=op-01a1569b-) at 2026-10-20 00:03 UTC
# Reason: `backend/agi_os/realtime_voice_communicator.py` has no corresponding test module. CREATE `tests/test_realtime_voice_comm

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.agi_os.realtime_voice_communicator import (
    RealTimeVoiceCommunicator,
    VoiceMode,
    VoicePriority,
    SpeechMessage,
    UserUtterance,
    get_voice_communicator,
    stop_voice_communicator,
)


@pytest.mark.asyncio
class TestRealTimeVoiceCommunicator:
    """Test suite for RealTimeVoiceCommunicator."""

    async def test_import_smoke_test(self):
        """Ensure all imports work correctly."""
        # This test verifies that the module can be imported without errors
        assert RealTimeVoiceCommunicator is not None
        assert VoiceMode is not None
        assert VoicePriority is not None
        assert SpeechMessage is not None
        assert UserUtterance is not None
        assert get_voice_communicator is not None
        assert stop_voice_communicator is not None

    async def test_get_instance_singleton(self):
        """Test that get_instance returns the same instance."""
        manager1 = await get_voice_communicator()
        manager2 = await get_voice_communicator()
        assert manager1 is manager2



    @patch('asyncio.create_task')
    async def test_start_creates_speech_task(self, mock_create_task):
        """Test that start creates speech processing task."""
        mock_task = MagicMock()
        mock_create_task.return_value = mock_task
        
        communicator = RealTimeVoiceCommunicator()
        await communicator.start()
        
        assert mock_create_task.called
        assert communicator._running is True

    async def test_start_already_running(self):
        """Test that start does nothing if already running."""
        communicator = RealTimeVoiceCommunicator()
        communicator._running = True
        
        await communicator.start()
        
        # Should not change state
        assert communicator._running is True

    async def test_stop_speaking_not_speaking(self):
        """Test that stop_speaking does nothing if not currently speaking."""
        communicator = RealTimeVoiceCommunicator()
        
        await communicator.stop_speaking()
        
        # Should not raise any exception
        assert True

    async def test_pause_and_resume(self):
        """Test that pause and resume work correctly."""
        communicator = RealTimeVoiceCommunicator()
        
        communicator.pause()
        assert communicator._paused is True
        
        communicator.resume()
        assert communicator._paused is False

    async def test_mute_and_unmute(self):
        """Test that mute and unmute work correctly."""
        communicator = RealTimeVoiceCommunicator()
        
        communicator.mute()
        assert communicator._muted is True
        
        communicator.unmute()
        assert communicator._muted is False

    async def test_speak_with_repetition_prevention(self):
        """Test that speak prevents repetition within cooldown period."""
        communicator = RealTimeVoiceCommunicator()
        
        # Speak first time
        msg_id1 = await communicator.speak("Hello world")
        assert msg_id1 != ""
        
        # Speak again - should be blocked due to repetition
        msg_id2 = await communicator.speak("Hello world")
        assert msg_id2 == ""

    async def test_speak_with_allow_repetition(self):
        """Test that speak allows repetition when flag is set."""
        communicator = RealTimeVoiceCommunicator()
        
        # Speak first time
        msg_id1 = await communicator.speak("Hello world")
        assert msg_id1 != ""
        
        # Speak again with allow_repetition=True - should be allowed
        msg_id2 = await communicator.speak("Hello world", allow_repetition=True)
        assert msg_id2 != ""

    @patch('backend.agi_os.realtime_voice_communicator._voice_args')
    async def test_speak_with_mode_and_priority(self, mock_voice_args):
        """Test that speak correctly handles mode and priority."""
        mock_voice_args.return_value = ['-v', 'Daniel']
        
        communicator = RealTimeVoiceCommunicator()
        
        # Test with specific mode and priority
        msg_id = await communicator.speak(
            "Test message",
            mode=VoiceMode.URGENT,
            priority=VoicePriority.HIGH
        )
        assert msg_id != ""

    async def test_speak_priority(self):
        """Test that speak_priority works correctly."""
        communicator = RealTimeVoiceCommunicator()
        
        # This should return a message ID
        msg_id = await communicator.speak_priority("Critical message", VoicePriority.CRITICAL)
        assert msg_id != ""

    async def test_speak_and_wait_timeout(self):
        """Test that speak_and_wait times out correctly."""
        communicator = RealTimeVoiceCommunicator()
        
        # This should timeout
        result = await communicator.speak_and_wait("Test message", timeout=0.01)
        assert result is False


    async def test_register_transcript_hook(self):
        """Test that transcript hooks can be registered."""
        communicator = RealTimeVoiceCommunicator()
        
        def mock_hook(text):
            return text
        
        communicator.register_transcript_hook(mock_hook)
        assert len(communicator._transcript_hooks) == 1
