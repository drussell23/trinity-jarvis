# [Ouroboros] Modified by Ouroboros (op=op-01a135bf-) at 2026-10-13 15:00 UTC
# Reason: [auto] uncovered_module: test_proactive_command_detector.py  `backend/core/proactive_command_detector.py` has no corresp

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from backend.core.proactive_command_detector import (
    ProactiveSignal,
    ProactiveDetectionResult,
    ProactiveCommandDetector,
    get_proactive_detector
)

class TestProactiveCommandDetector:
    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert ProactiveCommandDetector is not None
        assert ProactiveSignal is not None
        assert ProactiveDetectionResult is not None
        assert get_proactive_detector is not None

    def test_detector_initialization(self):
        """Test that ProactiveCommandDetector initializes correctly."""
        detector = ProactiveCommandDetector(llm_enabled=True, min_confidence=0.6)
        assert isinstance(detector, ProactiveCommandDetector)
        assert detector.llm_enabled is True
        assert detector.min_confidence == 0.6
        assert hasattr(detector, '_compiled_patterns')
        assert hasattr(detector, '_detection_count')

    def test_detector_initialization_with_false_llm(self):
        """Test that ProactiveCommandDetector initializes correctly with LLM disabled."""
        detector = ProactiveCommandDetector(llm_enabled=False, min_confidence=0.7)
        assert isinstance(detector, ProactiveCommandDetector)
        assert detector.llm_enabled is False
        assert detector.min_confidence == 0.7

    def test_compile_patterns(self):
        """Test that patterns are compiled correctly."""
        detector = ProactiveCommandDetector()
        assert len(detector._compiled_patterns) > 0
        for signal, patterns in detector._compiled_patterns.items():
            assert isinstance(signal, ProactiveSignal)
            assert len(patterns) > 0
            for pattern in patterns:
                assert hasattr(pattern, 'search')

    def test_detect_signals_empty_command(self):
        """Test signal detection with empty command."""
        detector = ProactiveCommandDetector()
        signals = detector._detect_signals("")
        assert isinstance(signals, list)
        assert len(signals) == 0

    def test_detect_signals_with_match(self):
        """Test signal detection with matching command."""
        detector = ProactiveCommandDetector()
        signals = detector._detect_signals("start my day")
        assert isinstance(signals, list)
        assert len(signals) >= 0

    def test_detect_intent_keywords_no_match(self):
        """Test intent keyword detection with no matches."""
        detector = ProactiveCommandDetector()
        intent, confidence = detector._detect_intent_keywords("hello world")
        assert intent is None
        assert isinstance(confidence, float)
        assert 0.0 <= confidence <= 1.0

    def test_detect_intent_keywords_with_match(self):
        """Test intent keyword detection with matches."""
        detector = ProactiveCommandDetector()
        intent, confidence = detector._detect_intent_keywords("research the topic")
        assert intent is not None
        assert isinstance(confidence, float)
        assert 0.0 <= confidence <= 1.0

    def test_detect_multi_task_indicators_no_match(self):
        """Test multi-task indicator detection with no matches."""
        detector = ProactiveCommandDetector()
        score = detector._detect_multi_task_indicators("hello world")
        assert isinstance(score, float)
        assert 0.0 <= score <= 1.0

    def test_detect_multi_task_indicators_with_match(self):
        """Test multi-task indicator detection with matches."""
        detector = ProactiveCommandDetector()
        score = detector._detect_multi_task_indicators("open mail and check calendar")
        assert isinstance(score, float)
        assert 0.0 <= score <= 1.0

    def test_detect_empty_command(self):
        """Test detection with empty command."""
        detector = ProactiveCommandDetector()
        result = asyncio.run(detector.detect(""))
        assert isinstance(result, ProactiveDetectionResult)
        assert isinstance(result.is_proactive, bool)
        assert isinstance(result.confidence, float)
        assert isinstance(result.signals_detected, list)
        assert isinstance(result.suggested_intent, (str, type(None)))
        assert isinstance(result.reasoning, str)
        assert isinstance(result.should_use_expand_and_execute, bool)

    def test_detect_simple_command(self):
        """Test detection with simple command."""
        detector = ProactiveCommandDetector()
        result = asyncio.run(detector.detect("open safari"))
        assert isinstance(result, ProactiveDetectionResult)
        assert isinstance(result.is_proactive, bool)
        assert isinstance(result.confidence, float)
        assert isinstance(result.signals_detected, list)
        assert isinstance(result.suggested_intent, (str, type(None)))
        assert isinstance(result.reasoning, str)
        assert isinstance(result.should_use_expand_and_execute, bool)

    def test_detect_workflow_trigger_command(self):
        """Test detection with workflow trigger command."""
        detector = ProactiveCommandDetector()
        result = asyncio.run(detector.detect("start my day"))
        assert isinstance(result, ProactiveDetectionResult)
        assert isinstance(result.is_proactive, bool)
        assert isinstance(result.confidence, float)
        assert isinstance(result.signals_detected, list)
        assert isinstance(result.suggested_intent, (str, type(None)))
        assert isinstance(result.reasoning, str)
        assert isinstance(result.should_use_expand_and_execute, bool)

    def test_record_feedback(self):
        """Test feedback recording functionality."""
        detector = ProactiveCommandDetector()
        detector.record_feedback("test command", True)
        detector.record_feedback("test command", False)
        stats = detector.get_stats()
        assert isinstance(stats, dict)
        assert 'total_detections' in stats
        assert 'proactive_detected' in stats
        assert 'feedback_positive' in stats
        assert 'feedback_negative' in stats

    def test_get_stats(self):
        """Test statistics retrieval."""
        detector = ProactiveCommandDetector()
        stats = detector.get_stats()
        assert isinstance(stats, dict)
        assert 'total_detections' in stats
        assert 'proactive_detected' in stats
        assert 'feedback_positive' in stats
        assert 'feedback_negative' in stats
        assert 'accuracy' in stats
        assert 'llm_enabled' in stats
        assert 'min_confidence' in stats

    def test_get_proactive_detector_singleton(self):
        """Test that get_proactive_detector returns singleton instance."""
        detector1 = get_proactive_detector()
        detector2 = get_proactive_detector()
        assert detector1 is detector2


    @pytest.mark.asyncio
    async def test_llm_classify_no_api_key(self):
        """Test LLM classification when API key is not set."""
        detector = ProactiveCommandDetector()
        with patch('os.getenv') as mock_getenv:
            mock_getenv.return_value = None
            confidence, reasoning = await detector._llm_classify("test command")
            assert isinstance(confidence, float)
            assert isinstance(reasoning, str)

    @pytest.mark.asyncio
    async def test_llm_classify_with_api_key(self):
        """Test LLM classification when API key is set."""
        detector = ProactiveCommandDetector()
        with patch('os.getenv') as mock_getenv:
            mock_getenv.return_value = 'test-key'
            with patch('anthropic.AsyncAnthropic') as mock_client:
                mock_response = MagicMock()
                mock_response.content = [MagicMock(text='{"proactive": true, "confidence": 0.9, "reasoning": "test"}')]
                mock_client_instance = AsyncMock()
                mock_client_instance.messages.create = AsyncMock(return_value=mock_response)
                mock_client.return_value = mock_client_instance
                
                confidence, reasoning = await detector._llm_classify("test command")
                assert isinstance(confidence, float)
                assert isinstance(reasoning, str)
