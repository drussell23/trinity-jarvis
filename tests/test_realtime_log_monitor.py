# [Ouroboros] Modified by Ouroboros (op=op-01a16abc-) at 2026-10-23 21:50 UTC
# Reason: `backend/core/structured_logging/realtime_log_monitor.py` has no corresponding test module. CREATE `tests/test_realtime_

from __future__ import annotations
import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.structured_logging.realtime_log_monitor import (
    LogMonitorConfig,
    Severity,
    LogIssue,
    PatternDetector,
    RealTimeLogMonitor,
    get_log_monitor,
    stop_global_monitor,
)

class TestRealTimeLogMonitor:
    def test_import_smoke(self):
        """Test that the module can be imported without errors"""
        assert LogMonitorConfig is not None
        assert Severity is not None
        assert LogIssue is not None
        assert PatternDetector is not None
        assert RealTimeLogMonitor is not None
        assert get_log_monitor is not None
        assert stop_global_monitor is not None

    def test_log_monitor_config_from_env(self):
        """Test configuration loading from environment variables"""
        with patch.dict('os.environ', {
            'JARVIS_LOG_DIR': '/custom/log/dir',
            'JARVIS_LOG_MONITOR_POLL_INTERVAL': '5.0',
            'JARVIS_LOG_MONITOR_CRITICAL_THRESHOLD': '10',
            'JARVIS_LOG_MONITOR_HEALTH': 'false',
        }):
            config = LogMonitorConfig.from_env()
            assert config.log_dir == Path('/custom/log/dir')
            assert config.poll_interval == 5.0
            assert config.critical_error_threshold == 10
            assert config.enable_health_monitoring is False

    def test_log_issue_dataclass(self):
        """Test LogIssue dataclass initialization and fields"""
        issue = LogIssue(
            severity=Severity.CRITICAL,
            category="test_category",
            message="test message",
            count=5,
            first_seen=datetime.now(),
            last_seen=datetime.now(),
            affected_modules={"module1", "module2"},
            sample_log={"level": "ERROR", "message": "test"},
            should_announce=True,
        )
        assert issue.severity == Severity.CRITICAL
        assert issue.category == "test_category"
        assert issue.message == "test message"
        assert issue.count == 5
        assert isinstance(issue.affected_modules, set)
        assert issue.sample_log["level"] == "ERROR"
        assert issue.should_announce is True



    @pytest.mark.asyncio
    async def test_pattern_detector_analyze_log_entry_performance(self):
        """Test performance degradation detection"""
        config = LogMonitorConfig()
        detector = PatternDetector(config)
        
        # Simulate a slow operation that degrades over time
        entry = {
            'level': 'INFO',
            'module': 'test_module',
            'context': {'operation': 'slow_operation', 'duration_ms': 1500.0},
            'timestamp': datetime.now().isoformat(),
        }
        
        # Add enough entries to trigger degradation detection
        for i in range(25):
            entry['context']['duration_ms'] = 1000.0 + (i * 100)  # Gradually slow down
            result = detector.analyze_log_entry(entry)
            if i >= 20:  # Should detect after enough samples
                assert result is not None
                assert result.category == 'performance_degradation'
                break


    @pytest.mark.asyncio
    async def test_pattern_detector_get_component_health(self):
        """Test component health status calculation"""
        config = LogMonitorConfig()
        detector = PatternDetector(config)
        
        # Add some errors to trigger health issues
        now = datetime.now()
        for i in range(15):
            entry = {
                'level': 'ERROR',
                'module': 'test_module',
                'exception': {'type': 'TestError', 'message': f'test error {i}'},
                'timestamp': now.isoformat(),
            }
            detector.analyze_log_entry(entry)
        
        health = detector.get_component_health()
        assert isinstance(health, dict)

    @pytest.mark.asyncio
    async def test_real_time_log_monitor_init(self):
        """Test RealTimeLogMonitor initialization"""
        config = LogMonitorConfig()
        narrator = AsyncMock()
        logger = MagicMock()
        
        monitor = RealTimeLogMonitor(config, narrator, logger)
        assert monitor.config == config
        assert monitor.narrator == narrator
        assert monitor.logger == logger
        assert monitor.detector is not None
        assert monitor.running is False
        assert monitor.file_positions == {}
        assert monitor.stats['total_logs_analyzed'] == 0

    @pytest.mark.asyncio
    async def test_real_time_log_monitor_start_stop(self):
        """Test start and stop functionality"""
        config = LogMonitorConfig()
        narrator = AsyncMock()
        logger = MagicMock()
        
        monitor = RealTimeLogMonitor(config, narrator, logger)
        
        # Test start
        await monitor.start()
        assert monitor.running is True
        assert monitor.stats['start_time'] is not None
        
        # Test stop
        await monitor.stop()
        assert monitor.running is False

    @pytest.mark.asyncio
    async def test_real_time_log_monitor_get_stats(self):
        """Test statistics retrieval"""
        config = LogMonitorConfig()
        narrator = AsyncMock()
        logger = MagicMock()
        
        monitor = RealTimeLogMonitor(config, narrator, logger)
        await monitor.start()
        
        stats = monitor.get_stats()
        assert 'total_logs_analyzed' in stats
        assert 'issues_detected' in stats
        assert 'voice_announcements' in stats
        assert 'start_time' in stats
        assert 'uptime_seconds' in stats
        assert 'running' in stats
        
        await monitor.stop()

    @pytest.mark.asyncio
    async def test_get_log_monitor_singleton(self):
        """Test that get_log_monitor returns the same instance"""
        narrator = AsyncMock()
        
        monitor1 = await get_log_monitor(narrator=narrator)
        monitor2 = await get_log_monitor(narrator=narrator)
        
        assert monitor1 is monitor2
        
        # Cleanup
        await stop_global_monitor()

