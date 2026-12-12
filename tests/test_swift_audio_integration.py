#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a135a8-) at 2026-10-13 14:34 UTC
# Reason: [auto] uncovered_module: test_swift_audio_integration.py  `backend/voice/swift_audio_integration.py` has no correspondin

"""
Tests for Swift Audio Integration module.
"""

import asyncio
import time
from unittest.mock import MagicMock, patch, AsyncMock
import numpy as np
import pytest

from backend.voice.swift_audio_integration import (
    SwiftAudioIntegration,
    get_swift_audio_integration,
    process_audio_swift,
    detect_voice_swift,
    get_audio_performance_stats,
    AudioProcessingResult,
)


def test_import_smoke_test():
    """Verify module imports correctly and exposes expected classes/functions."""
    # This should not raise any ImportError
    assert SwiftAudioIntegration is not None
    assert get_swift_audio_integration is not None
    assert process_audio_swift is not None
    assert detect_voice_swift is not None
    assert get_audio_performance_stats is not None
    assert AudioProcessingResult is not None


class TestSwiftAudioIntegration:
    def test_init_with_swift_available(self):
        """Test initialization when Swift is available."""
        with patch('backend.voice.swift_audio_integration.SWIFT_PERFORMANCE_AVAILABLE', True), \
             patch('backend.voice.swift_audio_integration.get_audio_processor') as mock_get_processor:
            
            mock_processor = MagicMock()
            mock_get_processor.return_value = mock_processor
            
            integration = SwiftAudioIntegration()
            
            assert integration.enabled is True
            assert integration.swift_processor is mock_processor

    def test_init_with_swift_unavailable(self):
        """Test initialization when Swift is not available."""
        with patch('backend.voice.swift_audio_integration.SWIFT_PERFORMANCE_AVAILABLE', False):
            
            integration = SwiftAudioIntegration()
            
            assert integration.enabled is False
            assert integration.swift_processor is None

    def test_init_with_processor_creation_failure(self):
        """Test initialization when processor creation fails."""
        with patch('backend.voice.swift_audio_integration.SWIFT_PERFORMANCE_AVAILABLE', True), \
             patch('backend.voice.swift_audio_integration.get_audio_processor') as mock_get_processor:
            
            mock_get_processor.return_value = None
            
            integration = SwiftAudioIntegration()
            
            assert integration.enabled is False
            assert integration.swift_processor is None

    @patch('backend.voice.swift_audio_integration.SWIFT_PERFORMANCE_AVAILABLE', True)
    @patch('backend.voice.swift_audio_integration.get_audio_processor')
    async def test_process_audio_with_swift_success(self, mock_get_processor):
        """Test audio processing with successful Swift execution."""
        # Setup mocks
        mock_processor = MagicMock()
        mock_get_processor.return_value = mock_processor
        
        mock_features = MagicMock()
        mock_features.is_speech = True
        mock_features.energy = 0.5
        mock_features.timestamp = time.time()
        
        mock_processor.process_audio_async = AsyncMock(return_value=mock_features)
        
        integration = SwiftAudioIntegration()
        audio_data = np.random.randn(16000).astype(np.float32)
        
        result = await integration.process_audio(audio_data)
        
        assert result.is_speech is True
        assert result.energy == 0.5
        assert result.method == 'swift'
        assert result.processing_time > 0

    @patch('backend.voice.swift_audio_integration.SWIFT_PERFORMANCE_AVAILABLE', True)
    @patch('backend.voice.swift_audio_integration.get_audio_processor')
    async def test_process_audio_with_swift_failure_fallback(self, mock_get_processor):
        """Test audio processing falls back to Python when Swift fails."""
        # Setup mocks
        mock_processor = MagicMock()
        mock_get_processor.return_value = mock_processor
        
        mock_processor.process_audio_async = AsyncMock(side_effect=Exception("Swift failed"))
        
        integration = SwiftAudioIntegration()
        audio_data = np.random.randn(16000).astype(np.float32)
        
        result = await integration.process_audio(audio_data)
        
        # Should fall back to Python implementation
        assert result.method == 'python'
        assert result.processing_time > 0

    @patch('backend.voice.swift_audio_integration.SWIFT_PERFORMANCE_AVAILABLE', False)
    async def test_process_audio_python_fallback_only(self):
        """Test audio processing with only Python fallback (Swift disabled)."""
        integration = SwiftAudioIntegration()
        audio_data = np.random.randn(16000).astype(np.float32)
        
        result = await integration.process_audio(audio_data)
        
        assert result.method == 'python'
        assert result.processing_time > 0

    @patch('backend.voice.swift_audio_integration.SWIFT_PERFORMANCE_AVAILABLE', True)
    @patch('backend.voice.swift_audio_integration.get_audio_processor')
    def test_detect_voice_activity_with_swift_success(self, mock_get_processor):
        """Test voice activity detection with successful Swift execution."""
        # Setup mocks
        mock_processor = MagicMock()
        mock_get_processor.return_value = mock_processor
        
        mock_processor.detect_voice_activity.return_value = True
        
        integration = SwiftAudioIntegration()
        audio_data = np.random.randn(16000).astype(np.float32)
        
        result = integration.detect_voice_activity(audio_data)
        
        assert result is True




    def test_get_performance_stats_with_data(self):
        """Test performance stats with processing data."""
        integration = SwiftAudioIntegration()
        
        # Simulate some processing times
        integration.processing_times = [0.001, 0.002, 0.0015]
        
        stats = integration.get_performance_stats()
        
        assert stats['samples'] == 3
        assert stats['average_time_ms'] > 0
        assert stats['min_time_ms'] > 0
        assert stats['max_time_ms'] > 0


class TestGlobalFunctions:
    @patch('backend.voice.swift_audio_integration.get_swift_audio_integration')
    async def test_process_audio_swift_function(self, mock_get_integration):
        """Test the global process_audio_swift function."""
        mock_integration = MagicMock()
        mock_get_integration.return_value = mock_integration
        
        mock_result = MagicMock()
        mock_integration.process_audio = AsyncMock(return_value=mock_result)
        
        audio_data = np.random.randn(16000).astype(np.float32)
        result = await process_audio_swift(audio_data)
        
        mock_integration.process_audio.assert_called_once_with(audio_data)

    @patch('backend.voice.swift_audio_integration.get_swift_audio_integration')
    def test_detect_voice_swift_function(self, mock_get_integration):
        """Test the global detect_voice_swift function."""
        mock_integration = MagicMock()
        mock_get_integration.return_value = mock_integration
        
        mock_integration.detect_voice_activity.return_value = True
        
        audio_data = np.random.randn(16000).astype(np.float32)
        result = detect_voice_swift(audio_data)
        
        mock_integration.detect_voice_activity.assert_called_once_with(audio_data)
        assert result is True

    @patch('backend.voice.swift_audio_integration.get_swift_audio_integration')
    def test_get_audio_performance_stats_function(self, mock_get_integration):
        """Test the global get_audio_performance_stats function."""
        mock_integration = MagicMock()
        mock_get_integration.return_value = mock_integration
        
        mock_integration.get_performance_stats.return_value = {'test': 'data'}
        
        result = get_audio_performance_stats()
        
        mock_integration.get_performance_stats.assert_called_once()
        assert result == {'test': 'data'}
