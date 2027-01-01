"""Tests for remaining gaps: Voice→FSM wiring."""
from unittest.mock import MagicMock


# ---------------------------------------------------------------------------
# GAP 6: Voice → FSM wiring verification
# ---------------------------------------------------------------------------

class TestVoiceFsmWiring:
    def test_voice_sensor_accepts_signal_bus(self):
        """VoiceCommandSensor constructor accepts signal_bus parameter."""
        from backend.core.ouroboros.governance.intake.sensors.voice_command_sensor import (
            VoiceCommandSensor,
        )
        bus = MagicMock()
        sensor = VoiceCommandSensor(
            router=MagicMock(),
            repo="jarvis",
            signal_bus=bus,
        )
        assert sensor._signal_bus is bus

    def test_voice_sensor_without_bus_is_safe(self):
        from backend.core.ouroboros.governance.intake.sensors.voice_command_sensor import (
            VoiceCommandSensor,
        )
        sensor = VoiceCommandSensor(
            router=MagicMock(),
            repo="jarvis",
        )
        assert sensor._signal_bus is None

    def test_user_signal_bus_lifecycle(self):
        from backend.core.ouroboros.governance.user_signal_bus import UserSignalBus
        bus = UserSignalBus()
        assert not bus.is_stop_requested()
        bus.request_stop()
        assert bus.is_stop_requested()
        bus.reset()
        assert not bus.is_stop_requested()
