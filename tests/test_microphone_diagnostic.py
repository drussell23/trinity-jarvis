# [Ouroboros] Modified by Ouroboros (op=op-01a16dd5-) at 2026-10-24 12:17 UTC
# Reason: `backend/system/microphone_diagnostic.py` has no corresponding test module. CREATE `tests/test_microphone_diagnostic.py`

from __future__ import annotations
from unittest.mock import MagicMock, patch, AsyncMock
import asyncio
import pytest

class MockDiagnosticResult:
    def __init__(self, check_name="test_check", status=True, message="test message",
                 fix_available=False, fix_command=None):
        self.check_name = check_name
        self.status = status
        self.message = message
        self.fix_available = fix_available
        self.fix_command = fix_command

class MockMicrophoneDevice:
    def __init__(self, name="Test Device", device_id="test_id", is_default=False, is_available=True):
        self.name = name
        self.device_id = device_id
        self.is_default = is_default
        self.is_available = is_available

class MockMicrophoneStatus:
    def __init__(self, value="available"):
        self.value = value

@pytest.mark.asyncio
async def test_microphone_diagnostic_import_smoke_test():
    """Ensure the module can be imported without errors."""
    from backend.system.microphone_diagnostic import (
        MicrophoneStatus,
        BrowserType,
        DiagnosticResult,
        MicrophoneDevice,
        MicrophoneDiagnostic,
        run_diagnostic_sync,
        main
    )

    # Test that classes are accessible
    assert MicrophoneStatus
    assert BrowserType
    assert DiagnosticResult
    assert MicrophoneDevice
    assert MicrophoneDiagnostic
    assert run_diagnostic_sync
    assert main


@pytest.mark.asyncio
async def test_microphone_diagnostic_init():
    """Test initialization of MicrophoneDiagnostic."""
    from backend.system.microphone_diagnostic import MicrophoneDiagnostic

    diagnostic = MicrophoneDiagnostic()
    
    assert diagnostic.platform is not None
    assert isinstance(diagnostic.diagnostic_results, list)
    assert isinstance(diagnostic.blocking_apps, list)
    assert isinstance(diagnostic.available_devices, list)
    assert len(diagnostic.audio_apps) > 0






@pytest.mark.asyncio
async def test_list_microphone_devices_success():
    """Test successful microphone device listing."""
    from backend.system.microphone_diagnostic import MicrophoneDiagnostic, MicrophoneDevice

    with patch("platform.system", return_value="Darwin"):
        diagnostic = MicrophoneDiagnostic()
        devices = await asyncio.get_event_loop().run_in_executor(None, diagnostic._list_microphone_devices)
        
        # Should return list of MicrophoneDevice objects
        assert isinstance(devices, list)
        if devices:  # If devices found
            assert isinstance(devices[0], MicrophoneDevice)




@pytest.mark.asyncio
async def test_check_macos_microphone_permission_success():
    """Test successful macOS microphone permission check."""
    from backend.system.microphone_diagnostic import MicrophoneDiagnostic, DiagnosticResult

    with patch("platform.system", return_value="Darwin"):
        with patch("subprocess.run") as mock_subprocess_run:
            # Mock successful permission check
            mock_result = MagicMock()
            mock_result.returncode = 0
            mock_subprocess_run.return_value = mock_result
            
            diagnostic = MicrophoneDiagnostic()
            diagnostic._check_macos_microphone_permission()
            
            # Should have added a diagnostic result
            assert len(diagnostic.diagnostic_results) > 0
            last_result = diagnostic.diagnostic_results[-1]
            assert isinstance(last_result, DiagnosticResult)
            assert last_result.check_name == "Microphone Permission"


