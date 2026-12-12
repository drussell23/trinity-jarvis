# [Ouroboros] Modified by Ouroboros (op=op-01a12796-) at 2026-10-10 20:54 UTC
# Reason: `backend/voice_unlock/proximity_voice_auth/auth_engine/security_logger.py` has no corresponding test module. CREATE `tes

from __future__ import annotations
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from backend.voice_unlock.proximity_voice_auth.auth_engine.security_logger import SecurityLogger

class TestSecurityLogger:
    async def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert SecurityLogger is not None

    async def test_log_event_writes_to_file_and_logs(self, tmp_path):
        """Test that log_event writes to file and logs to standard logger."""
        mock_logger = MagicMock()
        with patch('backend.voice_unlock.proximity_voice_auth.auth_engine.security_logger.logger', mock_logger):
            logger_instance = SecurityLogger(log_dir=tmp_path)
            
            await logger_instance.log_event("test_event", key="value")
            
            # Check that file was written to
            log_file = tmp_path / f"security_{datetime.now().strftime('%Y%m%d')}.log"
            assert log_file.exists()
            
            # Check that logger.info was called
            mock_logger.info.assert_called()

    async def test_log_authentication_attempt_calls_log_event(self, tmp_path):
        """Test that log_authentication_attempt properly calls log_event."""
        logger_instance = SecurityLogger(log_dir=tmp_path)
        logger_instance.log_event = AsyncMock()
        
        await logger_instance.log_authentication_attempt("user123", True, "voice", {"device": "phone"})
        
        logger_instance.log_event.assert_called_once_with(
            "authentication_attempt",
            user_id="user123",
            success=True,
            method="voice",
            details={"device": "phone"}
        )

    async def test_log_threat_detected_logs_high_severity(self, tmp_path):
        """Test that log_threat_detected logs warning for high severity threats."""
        mock_logger = MagicMock()
        with patch('backend.voice_unlock.proximity_voice_auth.auth_engine.security_logger.logger', mock_logger):
            logger_instance = SecurityLogger(log_dir=tmp_path)
            
            await logger_instance.log_threat_detected("brute_force", "high", {"target": "user123"})
            
            # Check that warning was logged for high severity
            mock_logger.warning.assert_called()

    async def test_log_threat_detected_no_warning_for_low_severity(self, tmp_path):
        """Test that log_threat_detected does not log warning for low severity threats."""
        mock_logger = MagicMock()
        with patch('backend.voice_unlock.proximity_voice_auth.auth_engine.security_logger.logger', mock_logger):
            logger_instance = SecurityLogger(log_dir=tmp_path)
            
            await logger_instance.log_threat_detected("brute_force", "low", {"target": "user123"})
            
            # Check that warning was NOT logged for low severity
            mock_logger.warning.assert_not_called()

    async def test_log_access_granted_calls_log_event(self, tmp_path):
        """Test that log_access_granted properly calls log_event."""
        logger_instance = SecurityLogger(log_dir=tmp_path)
        logger_instance.log_event = AsyncMock()
        
        await logger_instance.log_access_granted("user123", "/api/data", "dual_factor")
        
        logger_instance.log_event.assert_called_once_with(
            "access_granted",
            user_id="user123",
            resource="/api/data",
            method="dual_factor"
        )

    async def test_log_lockout_calls_log_event(self, tmp_path):
        """Test that log_lockout properly calls log_event."""
        logger_instance = SecurityLogger(log_dir=tmp_path)
        logger_instance.log_event = AsyncMock()
        
        await logger_instance.log_lockout("user123", "too_many_failures", 3600)
        
        logger_instance.log_event.assert_called_once_with(
            "user_lockout",
            user_id="user123",
            reason="too_many_failures",
            duration_seconds=3600
        )

    async def test_get_recent_events_returns_empty_list_when_no_log_file(self, tmp_path):
        """Test that get_recent_events returns empty list when no log file exists."""
        logger_instance = SecurityLogger(log_dir=tmp_path)
        
        result = logger_instance.get_recent_events()
        assert result == []

    async def test_get_recent_events_handles_json_decode_error(self, tmp_path):
        """Test that get_recent_events handles JSON decode errors gracefully."""
        logger_instance = SecurityLogger(log_dir=tmp_path)
        
        # Create a log file with invalid JSON
        log_file = tmp_path / f"security_{datetime.now().strftime('%Y%m%d')}.log"
        log_file.write_text("invalid json\n")
        
        result = logger_instance.get_recent_events()
        assert result == []

    async def test_get_recent_events_filters_by_event_type(self, tmp_path):
        """Test that get_recent_events filters events by event type."""
        logger_instance = SecurityLogger(log_dir=tmp_path)
        
        # Write some test events
        log_file = tmp_path / f"security_{datetime.now().strftime('%Y%m%d')}.log"
        log_file.write_text(json.dumps({
            "timestamp": datetime.now().isoformat(),
            "event_type": "authentication_attempt",
            "data": {"user_id": "user123", "success": True}
        }) + "\n")
        
        result = logger_instance.get_recent_events(event_type="authentication_attempt")
        assert len(result) == 1
        assert result[0]["event_type"] == "authentication_attempt"

    async def test_analyze_threats_handles_empty_log(self, tmp_path):
        """Test that analyze_threats handles empty log gracefully."""
        logger_instance = SecurityLogger(log_dir=tmp_path)
        
        result = logger_instance.analyze_threats()
        assert isinstance(result, dict)
        assert result["total_events"] == 0

    async def test_analyze_threats_counts_failed_attempts(self, tmp_path):
        """Test that analyze_threats correctly counts failed authentication attempts."""
        logger_instance = SecurityLogger(log_dir=tmp_path)
        
        # Write some test events
        log_file = tmp_path / f"security_{datetime.now().strftime('%Y%m%d')}.log"
        log_file.write_text(json.dumps({
            "timestamp": datetime.now().isoformat(),
            "event_type": "authentication_attempt",
            "data": {"user_id": "user123", "success": False}
        }) + "\n")
        
        result = logger_instance.analyze_threats()
        assert result["failed_attempts"] == 1

