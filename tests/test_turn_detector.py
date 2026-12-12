# [Ouroboros] Modified by Ouroboros (op=op-01a15656-) at 2026-10-19 22:47 UTC
# Reason: `backend/audio/turn_detector.py` has no corresponding test module. CREATE `tests/test_turn_detector.py` containing focus

from __future__ import annotations
import time
from unittest import mock
import pytest
from backend.audio.turn_detector import (
    QuestionType,
    TurnDetector,
)

class TestImportSmoke:
    def test_imports(self):
        # This test ensures the module can be imported without errors
        assert QuestionType is not None
        assert TurnDetector is not None


class TestTurnDetector:
    @pytest.fixture
    def detector(self):
        return TurnDetector()

    def test_initial_state(self, detector):
        assert detector.is_speech_active is False
        assert detector.current_speech_duration_ms == 0.0
        assert detector.silence_threshold_ms == 600  # Default threshold

    def test_set_question_context_valid(self, detector):
        detector.set_question_context("yes_no")
        assert detector.silence_threshold_ms == 300

        detector.set_question_context("open_ended")
        assert detector.silence_threshold_ms == 900

        detector.set_question_context("command")
        assert detector.silence_threshold_ms == 500

        detector.set_question_context("follow_up")
        assert detector.silence_threshold_ms == 700


    def test_on_vad_result_speech_starts(self, detector):
        result = detector.on_vad_result(is_speech=True)
        assert result is None
        assert detector.is_speech_active is True
        assert detector.current_speech_duration_ms == 0.0

    def test_on_vad_result_silence_starts_after_speech(self, detector):
        # First, simulate speech
        detector.on_vad_result(is_speech=True)
        
        # Now simulate silence
        result = detector.on_vad_result(is_speech=False)
        assert result is None  # No turn end yet
        assert detector.is_speech_active is True  # Still active
        assert detector._silence_start_ms is not None



    def test_on_vad_result_speech_continues_after_silence(self, detector):
        # Simulate speech
        detector.on_vad_result(is_speech=True)
        
        # Simulate silence
        detector.on_vad_result(is_speech=False)
        
        # Now simulate speech again (canceling the silence timer)
        result = detector.on_vad_result(is_speech=True)
        assert result is None
        assert detector._silence_start_ms is None  # Timer canceled

    def test_reset(self, detector):
        # Set up some state
        detector.set_question_context("yes_no")
        detector.on_vad_result(is_speech=True)
        
        detector.reset()
        
        assert detector.is_speech_active is False
        assert detector.silence_threshold_ms == 600  # Back to default
        assert detector._total_speech_ms == 0.0

    def test_get_status(self, detector):
        status = detector.get_status()
        expected_keys = {
            "speech_active", "question_type", "silence_threshold_ms",
            "total_speech_ms", "turns_detected", "false_starts"
        }
        assert set(status.keys()) == expected_keys
        assert status["question_type"] == "default"
        assert status["silence_threshold_ms"] == 600
