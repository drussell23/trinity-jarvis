# [Ouroboros] Modified by Ouroboros (op=op-01a16d23-) at 2026-10-24 09:02 UTC
# Reason: `backend/core/connection/proactive_proxy_detector.py` has no corresponding test module. CREATE `tests/test_proactive_pro

import asyncio
import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch, call
import pytest

from backend.core.connection.proactive_proxy_detector import (
    ProxyStatus,
    ProxyDetectorConfig,
    ProactiveProxyDetector,
)


class TestProactiveProxyDetector:
    """Test ProactiveProxyDetector public interface and behavior."""

    @pytest.fixture
    def config(self):
        """Create default config."""
        return ProxyDetectorConfig()

    @pytest.fixture
    def detector(self, config):
        """Create detector instance."""
        return ProactiveProxyDetector(config)

    def test_import_smoke_test(self):
        """Test that module can be imported and classes are accessible."""
        from backend.core.connection.proactive_proxy_detector import (
            ProxyStatus,
            ProxyDetectorConfig,
            ProactiveProxyDetector,
        )
        assert ProxyStatus is not None
        assert ProxyDetectorConfig is not None
        assert ProactiveProxyDetector is not None

    def test_init_with_config(self, config):
        """Test initialization with custom config."""
        detector = ProactiveProxyDetector(config)
        assert detector.config == config

    def test_init_default_config(self):
        """Test initialization with default config."""
        detector = ProactiveProxyDetector()
        assert detector.config.proxy_host == "127.0.0.1"
        assert detector.config.proxy_port == 5432
        assert detector.config.socket_timeout_ms == 50
        assert detector.config.cache_ttl_seconds == 2.0
        assert detector.config.process_name == "cloud_sql_proxy"

    @pytest.mark.asyncio
    async def test_detect_cache_valid(self, detector):
        """Test detect returns cached status when valid."""
        # Set up cache
        detector._cached_status = ProxyStatus.AVAILABLE
        detector._cache_time = datetime.now()

        result = await detector.detect()
        assert result == (ProxyStatus.AVAILABLE, "Cached status")





    def test_invalidate_cache(self, detector):
        """Test invalidate_cache clears cache."""
        detector._cached_status = ProxyStatus.AVAILABLE
        detector._cache_time = datetime.now()
        
        detector.invalidate_cache()
        assert detector._cached_status is None
        assert detector._cache_time is None

    def test_is_cache_valid(self, detector):
        """Test _is_cache_valid returns correct values."""
        # Cache not set
        assert detector._is_cache_valid() is False
        
        # Valid cache
        detector._cached_status = ProxyStatus.AVAILABLE
        detector._cache_time = datetime.now()
        assert detector._is_cache_valid() is True
        
        # Invalid cache
        detector._cache_time = datetime.now() - timedelta(seconds=10)
        assert detector._is_cache_valid() is False



class TestSocketCheck:
    """Test _check_socket_fast method edge cases."""

    @pytest.fixture
    def detector(self):
        """Create detector instance."""
        return ProactiveProxyDetector()

    @pytest.mark.asyncio
    async def test_check_socket_fast_connection_refused(self, detector):
        """Test socket check returns UNAVAILABLE on connection refused error codes."""
        with patch('socket.socket') as mock_socket:
            mock_sock = MagicMock()
            mock_socket.return_value = mock_sock
            mock_sock.connect_ex.return_value = 111  # ECONNREFUSED
            
            result = await detector._check_socket_fast()
            assert result == (ProxyStatus.UNAVAILABLE, "Connection refused (proxy not running)")

    @pytest.mark.asyncio
    async def test_check_socket_fast_connection_in_progress_timeout(self, detector):
        """Test socket check handles connection in progress timeout."""
        with patch('socket.socket') as mock_socket:
            mock_sock = MagicMock()
            mock_socket.return_value = mock_sock
            mock_sock.connect_ex.return_value = 115  # EINPROGRESS
            
            with patch('asyncio.get_running_loop') as mock_loop:
                mock_loop.return_value.sock_connect.side_effect = asyncio.TimeoutError()
                
                result = await detector._check_socket_fast()
                assert result == (ProxyStatus.UNAVAILABLE, "Connection timeout (proxy not responding)")

    @pytest.mark.asyncio
    async def test_check_socket_fast_success(self, detector):
        """Test socket check returns AVAILABLE when connection succeeds."""
        with patch('socket.socket') as mock_socket:
            mock_sock = MagicMock()
            mock_socket.return_value = mock_sock
            mock_sock.connect_ex.return_value = 0  # Success
            
            result = await detector._check_socket_fast()
            assert result == (ProxyStatus.AVAILABLE, "Port accepting connections")

    @pytest.mark.asyncio
    async def test_check_socket_fast_unknown_error(self, detector):
        """Test socket check returns UNKNOWN on unexpected socket errors."""
        with patch('socket.socket') as mock_socket:
            mock_sock = MagicMock()
            mock_socket.return_value = mock_sock
            mock_sock.connect_ex.return_value = 999  # Unknown error code
            
            result = await detector._check_socket_fast()
            assert result[0] == ProxyStatus.UNKNOWN

    @pytest.mark.asyncio
    async def test_check_socket_fast_oserror(self, detector):
        """Test socket check handles OSError gracefully."""
        with patch('socket.socket') as mock_socket:
            mock_socket.side_effect = OSError("Connection refused")
            
            result = await detector._check_socket_fast()
            assert result == (ProxyStatus.UNAVAILABLE, "Connection refused")


class TestProcessCheck:
    """Test _check_process method edge cases."""

    @pytest.fixture
    def detector(self):
        """Create detector instance."""
        return ProactiveProxyDetector()

    @pytest.mark.asyncio
    async def test_check_process_success(self, detector):
        """Test process check returns True when process found."""
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            mock_proc = AsyncMock()
            mock_proc.wait.return_value = None  # Process running
            mock_proc.returncode = 0
            mock_create_subprocess.return_value = mock_proc
            
            result = await detector._check_process()
            assert result is True

    @pytest.mark.asyncio
    async def test_check_process_not_found(self, detector):
        """Test process check returns False when process not found."""
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            mock_proc = AsyncMock()
            mock_proc.wait.return_value = None
            mock_proc.returncode = 1
            mock_create_subprocess.return_value = mock_proc
            
            result = await detector._check_process()
            assert result is False

    @pytest.mark.asyncio
    async def test_check_process_timeout(self, detector):
        """Test process check handles timeout gracefully."""
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            mock_proc = AsyncMock()
            mock_proc.wait.side_effect = asyncio.TimeoutError()
            mock_create_subprocess.return_value = mock_proc
            
            result = await detector._check_process()
            assert result is True  # Assume running on timeout

    @pytest.mark.asyncio
    async def test_check_process_not_available(self, detector):
        """Test process check handles pgrep not available."""
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            mock_create_subprocess.side_effect = FileNotFoundError()
            
            result = await detector._check_process()
            assert result is True  # Assume running on error
            assert detector._process_check_available is False

    @pytest.mark.asyncio
    async def test_check_process_error(self, detector):
        """Test process check handles general errors gracefully."""
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            mock_create_subprocess.side_effect = Exception("Unexpected error")
            
            result = await detector._check_process()
            assert result is True  # Assume running on error
