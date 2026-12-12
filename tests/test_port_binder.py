# [Ouroboros] Modified by Ouroboros (op=op-01a16a1f-) at 2026-10-23 18:59 UTC
# Reason: `backend/core/ouroboros/cli/port_binder.py` has no corresponding test module. CREATE `tests/test_port_binder.py` contain

from __future__ import annotations
import errno
import os
import socket
import time
from typing import Callable, Optional
import pytest
from unittest.mock import patch, MagicMock

# Import the module under test
test_module = "backend.core.ouroboros.cli.port_binder"

def test_import_smoke() -> None:
    """Ensure the module can be imported without errors."""
    from backend.core.ouroboros.cli.port_binder import resilient_detect_port
    assert callable(resilient_detect_port)


class TestEnvVars:
    def test_max_scan_retries_default(self):
        with patch.dict(os.environ, {}, clear=True):
            from backend.core.ouroboros.cli.port_binder import _max_scan_retries
            assert _max_scan_retries() == 8

    def test_max_scan_retries_custom(self):
        with patch.dict(os.environ, {"JARVIS_PORT_BIND_MAX_RETRIES": "15"}):
            from backend.core.ouroboros.cli.port_binder import _max_scan_retries
            assert _max_scan_retries() == 15

    def test_max_scan_retries_invalid(self):
        with patch.dict(os.environ, {"JARVIS_PORT_BIND_MAX_RETRIES": "not_a_number"}):
            from backend.core.ouroboros.cli.port_binder import _max_scan_retries
            assert _max_scan_retries() == 8

    def test_base_backoff_s_default(self):
        with patch.dict(os.environ, {}, clear=True):
            from backend.core.ouroboros.cli.port_binder import _base_backoff_s
            assert _base_backoff_s() == 0.25

    def test_base_backoff_s_custom(self):
        with patch.dict(os.environ, {"JARVIS_PORT_BIND_BACKOFF_S": "0.5"}):
            from backend.core.ouroboros.cli.port_binder import _base_backoff_s
            assert _base_backoff_s() == 0.5

    def test_base_backoff_s_invalid(self):
        with patch.dict(os.environ, {"JARVIS_PORT_BIND_BACKOFF_S": "invalid"}):
            from backend.core.ouroboros.cli.port_binder import _base_backoff_s
            assert _base_backoff_s() == 0.25

    def test_max_backoff_s_default(self):
        with patch.dict(os.environ, {}, clear=True):
            from backend.core.ouroboros.cli.port_binder import _max_backoff_s
            assert _max_backoff_s() == 2.0

    def test_max_backoff_s_custom(self):
        with patch.dict(os.environ, {"JARVIS_PORT_BIND_BACKOFF_CAP_S": "5.0"}):
            from backend.core.ouroboros.cli.port_binder import _max_backoff_s
            assert _max_backoff_s() == 5.0

    def test_max_backoff_s_invalid(self):
        with patch.dict(os.environ, {"JARVIS_PORT_BIND_BACKOFF_CAP_S": "invalid"}):
            from backend.core.ouroboros.cli.port_binder import _max_backoff_s
            assert _max_backoff_s() == 2.0


class TestTryBind:
    def test_bind_success(self):
        with patch("socket.socket") as mock_sock:
            mock_socket = MagicMock()
            mock_sock.return_value.__enter__.return_value = mock_socket

            from backend.core.ouroboros.cli.port_binder import _try_bind
            result = _try_bind(8080)

            assert result == 8080
            mock_socket.bind.assert_called_once_with(("127.0.0.1", 8080))

    def test_bind_in_use(self):
        with patch("socket.socket") as mock_sock:
            mock_socket = MagicMock()
            mock_sock.return_value.__enter__.return_value = mock_socket
            mock_socket.bind.side_effect = OSError(errno.EADDRINUSE, "Address in use")

            from backend.core.ouroboros.cli.port_binder import _try_bind
            result = _try_bind(8080)

            assert result is None

    def test_bind_transient_error(self):
        with patch("socket.socket") as mock_sock:
            mock_socket = MagicMock()
            mock_sock.return_value.__enter__.return_value = mock_socket
            mock_socket.bind.side_effect = OSError(errno.EADDRNOTAVAIL, "Address not available")

            from backend.core.ouroboros.cli.port_binder import _try_bind
            with pytest.raises(OSError) as exc_info:
                _try_bind(8080)

            assert exc_info.value.errno == errno.EADDRNOTAVAIL

    def test_bind_unknown_error(self):
        with patch("socket.socket") as mock_sock:
            mock_socket = MagicMock()
            mock_sock.return_value.__enter__.return_value = mock_socket
            mock_socket.bind.side_effect = OSError(errno.EPERM, "Operation not permitted")

            from backend.core.ouroboros.cli.port_binder import _try_bind
            result = _try_bind(8080)

            assert result is None


class TestResilientDetectPort:
    def test_port_found_on_first_try(self):
        # Mock the binder to succeed immediately on port 8080
        mock_binder = MagicMock(return_value=8080)
        sleeper_mock = MagicMock()

        from backend.core.ouroboros.cli.port_binder import resilient_detect_port
        result = resilient_detect_port(
            start=8080,
            end=8090,
            binder=mock_binder,
            sleeper=sleeper_mock
        )

        assert result == 8080
        mock_binder.assert_called_once_with(8080, "127.0.0.1")
        sleeper_mock.assert_not_called()


    def test_all_ports_taken_returns_start_port(self):
        # All ports return None (taken)
        mock_binder = MagicMock(return_value=None)
        sleeper_mock = MagicMock()

        from backend.core.ouroboros.cli.port_binder import resilient_detect_port
        result = resilient_detect_port(
            start=8080,
            end=8082,
            binder=mock_binder,
            sleeper=sleeper_mock
        )

        assert result == 8080  # Should return start port as last resort
        assert mock_binder.call_count == 3  # Called for each port in range
        sleeper_mock.assert_not_called()

    def test_transient_error_exhausts_retries(self):
        # All attempts fail with transient error (no port found)
        mock_binder = MagicMock(side_effect=OSError(errno.EADDRNOTAVAIL, "Address not available"))
        sleeper_mock = MagicMock()

        from backend.core.ouroboros.cli.port_binder import resilient_detect_port
        result = resilient_detect_port(
            start=8080,
            end=8090,
            binder=mock_binder,
            sleeper=sleeper_mock
        )

        assert result == 8080  # Should return start port after retries exhausted
        assert mock_binder.call_count >= 1  # At least one call attempted
        # Check that sleeper was called with exponential backoff (up to retry limit)
        sleeper_mock.assert_called()
