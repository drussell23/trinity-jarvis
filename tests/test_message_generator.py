# [Ouroboros] Modified by Ouroboros (op=op-01a16d5d-) at 2026-10-24 10:05 UTC
# Reason: `backend/loading_server/message_generator.py` has no corresponding test module. CREATE `tests/test_message_generator.py`

import time
import pytest
from unittest.mock import patch, MagicMock
from backend.loading_server.message_generator import IntelligentMessageGenerator, StageHistory

class TestStageHistory:
    def test_average_duration_empty(self):
        history = StageHistory()
        assert history.average_duration is None

    def test_average_duration_with_data(self):
        history = StageHistory()
        history.durations.extend([1.0, 2.0, 3.0])
        assert history.average_duration == 2.0

    def test_max_duration_empty(self):
        history = StageHistory()
        assert history.max_duration is None

    def test_max_duration_with_data(self):
        history = StageHistory()
        history.durations.extend([1.0, 2.0, 3.0])
        assert history.max_duration == 3.0

class TestIntelligentMessageGenerator:
    @pytest.fixture
    def generator(self):
        return IntelligentMessageGenerator()

    def test_import_smoke_test(self):
        """Ensure the module can be imported without errors."""
        from backend.loading_server.message_generator import IntelligentMessageGenerator
        assert IntelligentMessageGenerator is not None

    def test_track_stage_start_sets_current_stage_and_time(self, generator):
        generator.track_stage_start("backend")
        assert generator._current_stage == "backend"
        assert generator._current_stage_start is not None

    def test_track_stage_end_records_duration(self, generator):
        generator.track_stage_start("backend")
        time.sleep(0.01)  # Small delay to ensure duration > 0
        generator.track_stage_end("backend")
        
        assert "backend" in generator._historical_durations
        assert len(generator._historical_durations["backend"].durations) == 1

    def test_generate_message_with_no_history(self, generator):
        message = generator.generate_message("backend")
        assert "Starting JARVIS backend services" in message or "Initializing core systems" in message



    def test_generate_message_rotating_messages(self, generator):
        # Test that rotating messages work
        generator._last_message_time = 0  # Force rotation
        message = generator.generate_message("backend")
        assert "Starting JARVIS backend services" in message or "Initializing core systems" in message



    def test_get_error_message(self, generator):
        error_msg = generator.get_error_message("timeout", "backend")
        assert "timed out" in error_msg.lower()

    def test_get_recovery_message(self, generator):
        # Test first few attempts
        msg1 = generator.get_recovery_message("backend", 1)
        assert "retrying" in msg1.lower()
        
        # Test later attempts
        msg3 = generator.get_recovery_message("backend", 3)
        assert "still working" in msg3.lower()
        
        # Test late attempts
        msg5 = generator.get_recovery_message("backend", 5)
        assert "taking longer than expected" in msg5.lower()
