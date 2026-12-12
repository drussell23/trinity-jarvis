# [Ouroboros] Modified by Ouroboros (op=op-01a16d1e-) at 2026-10-24 08:56 UTC
# Reason: `backend/core/structured_logging/structured_logger.py` has no corresponding test module. CREATE `tests/test_structured_l

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock
import pytest

from backend.core.structured_logging.structured_logger import (
    LoggingConfig,
    StructuredJSONFormatter,
    AsyncRotatingFileHandler,
    ErrorPattern,
    ErrorAggregator,
    PerformanceTracker,
    StructuredLogger,
    configure_structured_logging,
    get_structured_logger,
)


class TestStructuredLogger:
    def test_import_smoke(self):
        # Ensure all public functions/classes can be imported
        assert callable(LoggingConfig)
        assert callable(StructuredJSONFormatter)
        assert callable(AsyncRotatingFileHandler)
        assert callable(ErrorPattern)
        assert callable(ErrorAggregator)
        assert callable(PerformanceTracker)
        assert callable(StructuredLogger)
        assert callable(configure_structured_logging)
        assert callable(get_structured_logger)

    def test_logging_config_from_env(self):
        # Test environment variable loading
        with patch.dict(os.environ, {
            'JARVIS_LOG_DIR': '/tmp/test_logs',
            'JARVIS_LOG_MAX_BYTES': '2097152',  # 2MB
            'JARVIS_LOG_BACKUP_COUNT': '5',
            'JARVIS_LOG_LEVEL': 'DEBUG',
            'JARVIS_LOG_CONSOLE_LEVEL': 'WARNING',
            'JARVIS_LOG_FILE_LEVEL': 'INFO',
            'JARVIS_LOG_ERROR_AGGREGATION': 'false',
            'JARVIS_LOG_PERFORMANCE_TRACKING': 'false',
        }):
            config = LoggingConfig.from_env()
            assert config.log_dir == Path('/tmp/test_logs')
            assert config.max_bytes == 2097152
            assert config.backup_count == 5
            assert config.default_level == 'DEBUG'
            assert config.console_level == 'WARNING'
            assert config.file_level == 'INFO'
            assert config.enable_error_aggregation is False
            assert config.enable_performance_tracking is False

        
    def test_error_aggregator_record_error_and_get_stats(self):
        # Test error aggregation functionality
        aggregator = ErrorAggregator(window_seconds=10, alert_threshold=3)
        
        # Record some errors
        should_alert_1 = aggregator.record_error('ValueError', 'invalid value', 'module1')
        assert should_alert_1 is False  # Not yet at threshold
        
        should_alert_2 = aggregator.record_error('ValueError', 'invalid value', 'module2')
        assert should_alert_2 is False  # Still not at threshold
        
        should_alert_3 = aggregator.record_error('ValueError', 'invalid value', 'module3')
        assert should_alert_3 is True  # Now crossed alert threshold
        
        # Get statistics
        stats = aggregator.get_stats()
        assert stats['total_errors_all_time'] == 3
        assert stats['errors_in_window'] == 3
        assert stats['unique_error_types'] == 1
        assert len(stats['top_errors']) == 1
        
    def test_performance_tracker_record_and_get_stats(self):
        # Test performance tracking functionality
        tracker = PerformanceTracker(slow_threshold_ms=50.0)
        
        # Record some operations
        slow1 = tracker.record('fast_op', 40.0)  # Fast operation
        assert slow1 is False
        
        slow2 = tracker.record('slow_op', 60.0)  # Slow operation
        assert slow2 is True
        
        # Get statistics
        stats = tracker.get_stats()
        # Currently returns empty dict but should be extendable
        assert isinstance(stats, dict)



    def test_structured_logger_get_error_stats(self):
        # Test getting error statistics from logger
        with patch('backend.core.structured_logging.structured_logger.AsyncRotatingFileHandler') as mock_handler:
            mock_instance = MagicMock()
            mock_handler.return_value = mock_instance
            
            config = LoggingConfig()
            logger = StructuredLogger('test.stats', config)
            
            # Test error stats when not initialized
            stats = logger.get_error_stats()
            assert stats is None  # Should return None when no aggregator set

    def test_structured_logger_get_performance_stats(self):
        # Test getting performance statistics from logger
        with patch('backend.core.structured_logging.structured_logger.AsyncRotatingFileHandler') as mock_handler:
            mock_instance = MagicMock()
            mock_handler.return_value = mock_instance
            
            config = LoggingConfig()
            logger = StructuredLogger('test.perf', config)
            
            # Test performance stats when not initialized
            stats = logger.get_performance_stats()
            assert stats is None  # Should return None when no tracker set