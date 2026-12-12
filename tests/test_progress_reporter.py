# [Ouroboros] Modified by Ouroboros (op=op-01a16d61-) at 2026-10-24 10:12 UTC
# Reason: `backend/loading_server/progress_reporter.py` has no corresponding test module. CREATE `tests/test_progress_reporter.py`

import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock
import pytest
from backend.loading_server.progress_reporter import (
    ProgressReporter,
    ProgressUpdate,
    StageProgress,
    SyncStageProgress,
    get_reporter,
    report_progress,
)
from backend.loading_server.tracing import W3CTraceContext


class TestProgressReporter:
    def test_import_smoke(self):
        # Ensure the module can be imported without errors
        assert ProgressReporter is not None
        assert ProgressUpdate is not None
        assert StageProgress is not None
        assert SyncStageProgress is not None

    def test_progress_reporter_initialization(self):
        reporter = ProgressReporter()
        assert reporter.host == "localhost"
        assert reporter.port == 8080
        assert reporter.timeout == 5.0
        assert reporter.max_retries == 3
        assert reporter.retry_backoff == 0.5
        assert reporter.batch_interval == 0.1

    def test_progress_reporter_custom_initialization(self):
        reporter = ProgressReporter(
            host="testhost",
            port=9090,
            timeout=10.0,
            max_retries=5,
            retry_backoff=1.0,
            batch_interval=0.2
        )
        assert reporter.host == "testhost"
        assert reporter.port == 9090
        assert reporter.timeout == 10.0
        assert reporter.max_retries == 5
        assert reporter.retry_backoff == 1.0
        assert reporter.batch_interval == 0.2

    def test_base_url_property(self):
        reporter = ProgressReporter(host="testhost", port=9090)
        assert reporter.base_url == "http://testhost:9090"

    def test_update_endpoint_property(self):
        reporter = ProgressReporter(host="testhost", port=9090)
        assert reporter.update_endpoint == "http://testhost:9090/api/update-progress"

    def test_set_trace_context(self):
        reporter = ProgressReporter()
        trace_context = W3CTraceContext(
            trace_id="1234567890abcdef1234567890abcdef",
            span_id="1234567890abcdef",
        )
        reporter.set_trace_context(trace_context)
        assert reporter._trace_context is trace_context

    def test_set_session_id(self):
        reporter = ProgressReporter()
        reporter.set_session_id("session123")
        assert reporter._session_id == "session123"

    @pytest.mark.asyncio
    async def test_check_ready_success(self):
        reporter = ProgressReporter()
        with patch("backend.loading_server.progress_reporter.urllib.request") as mock_request:
            mock_response = MagicMock()
            mock_response.status = 200
            mock_request.urlopen.return_value.__enter__.return_value = mock_response
            
            result = await reporter.check_ready()
            assert result is True
            assert reporter._is_ready is True

    @pytest.mark.asyncio
    async def test_check_ready_failure(self):
        reporter = ProgressReporter()
        with patch("backend.loading_server.progress_reporter.urllib.request") as mock_request:
            mock_request.urlopen.side_effect = Exception("Network error")
            
            result = await reporter.check_ready()
            assert result is False
            assert reporter._is_ready is False

    @pytest.mark.asyncio
    async def test_update_progress_success(self):
        reporter = ProgressReporter()
        with patch.object(reporter, "_send_update", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = True
            
            result = await reporter.update_progress(50, "test_stage")
            assert result is True

    @pytest.mark.asyncio
    async def test_update_progress_force(self):
        reporter = ProgressReporter()
        with patch.object(reporter, "_send_update", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = True
            
            result = await reporter.update_progress(50, "test_stage", force=True)
            assert result is True
            mock_send.assert_called_once()

    @pytest.mark.asyncio
    async def test_update_progress_monotonic(self):
        reporter = ProgressReporter()
        # First update
        with patch.object(reporter, "_send_update", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = True
            await reporter.update_progress(50, "test_stage")
            
        # Second update with lower progress should be clamped
        with patch.object(reporter, "_send_update", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = True
            await reporter.update_progress(25, "test_stage")
            
        # Verify that last_progress was updated to 50 (not 25)
        assert reporter._last_progress == 50.0

    @pytest.mark.asyncio
    async def test_update_progress_sync_success(self):
        reporter = ProgressReporter()
        with patch.object(reporter, "_send_sync") as mock_send:
            mock_send.return_value = True
            
            result = reporter.update_progress_sync(50, "test_stage")
            assert result is True

    @pytest.mark.asyncio
    async def test_update_progress_sync_failure(self):
        reporter = ProgressReporter()
        with patch.object(reporter, "_send_sync") as mock_send:
            mock_send.return_value = False
            
            result = reporter.update_progress_sync(50, "test_stage")
            assert result is False


    @pytest.mark.asyncio
    async def test_error_success(self):
        reporter = ProgressReporter()
        with patch.object(reporter, "update_progress", new_callable=AsyncMock) as mock_update:
            mock_update.return_value = True
            
            result = await reporter.error("Test error")
            assert result is True
            mock_update.assert_called_once_with(
                progress=0.0,
                stage="error",
                message="Error: Test error",
                component_status={"error": "Test error"},
                force=True
            )

    @pytest.mark.asyncio
    async def test_stage_context_manager(self):
        reporter = ProgressReporter()
        with patch.object(reporter, "update_progress", new_callable=AsyncMock) as mock_update:
            mock_update.return_value = True
            
            async with reporter.stage_context("test_stage") as stage:
                assert isinstance(stage, StageProgress)
                assert stage.reporter is reporter
                assert stage.stage == "test_stage"
                
            # Verify start and complete were called
            assert mock_update.call_count == 2






class TestProgressUpdate:
    def test_progress_update_creation(self):
        update = ProgressUpdate(progress=50, stage="test_stage")
        assert update.progress == 50
        assert update.stage == "test_stage"
        assert update.message is None
        assert update.component_status is None
        assert update.trace_id is None
        assert isinstance(update.timestamp, float)

    def test_progress_update_with_all_fields(self):
        update = ProgressUpdate(
            progress=75,
            stage="test_stage",
            message="Test message",
            component_status={"status": "ok"},
            trace_id="trace123"
        )
        assert update.progress == 75
        assert update.stage == "test_stage"
        assert update.message == "Test message"
        assert update.component_status == {"status": "ok"}
        assert update.trace_id == "trace123"


class TestStageProgress:
    def test_stage_progress_creation(self):
        reporter = ProgressReporter()
        stage = StageProgress(reporter, "test_stage")
        assert stage.reporter is reporter
        assert stage.stage == "test_stage"
        assert stage.start_progress == 0.0
        assert stage.end_progress == 100.0

    def test_stage_progress_custom_bounds(self):
        reporter = ProgressReporter()
        stage = StageProgress(reporter, "test_stage", 25, 75)
        assert stage.start_progress == 25.0
        assert stage.end_progress == 75.0

    @pytest.mark.asyncio
    async def test_stage_progress_start(self):
        reporter = ProgressReporter()
        stage = StageProgress(reporter, "test_stage")
        with patch.object(reporter, "update_progress", new_callable=AsyncMock) as mock_update:
            mock_update.return_value = True
            
            await stage.start("Test start message")
            mock_update.assert_called_once_with(
                0.0,
                "test_stage",
                "Test start message"
            )

    @pytest.mark.asyncio
    async def test_stage_progress_update(self):
        reporter = ProgressReporter()
        stage = StageProgress(reporter, "test_stage", 25, 75)
        with patch.object(reporter, "update_progress", new_callable=AsyncMock) as mock_update:
            mock_update.return_value = True
            
            await stage.update(50, "Test update message")
            # Should convert 50% within stage to actual progress (25 + (75-25)*50/100 = 50)
            mock_update.assert_called_once_with(
                50.0,
                "test_stage",
                "Test update message"
            )

    @pytest.mark.asyncio
    async def test_stage_progress_complete(self):
        reporter = ProgressReporter()
        stage = StageProgress(reporter, "test_stage", 25, 75)
        with patch.object(reporter, "update_progress", new_callable=AsyncMock) as mock_update:
            mock_update.return_value = True
            
            await stage.complete("Test complete message")
            mock_update.assert_called_once_with(
                75.0,
                "test_stage",
                "Test complete message"
            )

    @pytest.mark.asyncio
    async def test_stage_progress_error(self):
        reporter = ProgressReporter()
        stage = StageProgress(reporter, "test_stage")
        with patch.object(reporter, "error", new_callable=AsyncMock) as mock_error:
            mock_error.return_value = True
            
            await stage.error("Test error message")
            mock_error.assert_called_once_with("Test error message", "test_stage")


class TestSyncStageProgress:
    def test_sync_stage_progress_creation(self):
        reporter = ProgressReporter()
        stage = SyncStageProgress(reporter, "test_stage")
        assert stage.reporter is reporter
        assert stage.stage == "test_stage"
        assert stage.start_progress == 0.0
        assert stage.end_progress == 100.0

    def test_sync_stage_progress_custom_bounds(self):
        reporter = ProgressReporter()
        stage = SyncStageProgress(reporter, "test_stage", 25, 75)
        assert stage.start_progress == 25.0
        assert stage.end_progress == 75.0






class TestHelperFunctions:
    def test_get_reporter(self):
        reporter = get_reporter()
        assert isinstance(reporter, ProgressReporter)
        assert reporter.port == 8080

    def test_get_reporter_custom_port(self):
        reporter = get_reporter(port=9090)
        assert isinstance(reporter, ProgressReporter)
        assert reporter.port == 9090

    def test_report_progress_sync(self):
        with patch("backend.loading_server.progress_reporter.get_reporter") as mock_get_reporter:
            mock_reporter = MagicMock()
            mock_get_reporter.return_value = mock_reporter
            mock_reporter.update_progress_sync.return_value = True
            
            result = report_progress(50, "test_stage", "Test message")
            assert result is True
            mock_reporter.update_progress_sync.assert_called_once_with(
                50,
                "test_stage",
                "Test message"
            )