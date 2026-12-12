# [Ouroboros] Modified by Ouroboros (op=op-01a16d44-) at 2026-10-24 09:38 UTC
# Reason: `backend/display/display_state_verifier.py` has no corresponding test module. CREATE `tests/test_display_state_verifier.

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime
from backend.display.display_state_verifier import DisplayStateVerifier

class MockDisplayStateVerifier(DisplayStateVerifier):
    def __init__(self):
        super().__init__()
        # Override the actual system calls with mocks
        self._verify_via_system_profiler = AsyncMock()
        self._verify_via_window_server = AsyncMock()
        self._verify_via_airplay_status = AsyncMock()

class MockSystemProfilerResult:
    def __init__(self, is_connected=True, connection_mode='extended', confidence=0.95, method='system_profiler'):
        self.is_connected = is_connected
        self.connection_mode = connection_mode
        self.confidence = confidence
        self.method = method
        
    def __call__(self, display_name):
        return {
            'is_connected': self.is_connected,
            'connection_mode': self.connection_mode,
            'confidence': self.confidence,
            'method': self.method,
            'timestamp': datetime.now()
        }

class MockWindowServerResult:
    def __init__(self, is_connected=True, connection_mode='extended', confidence=0.8, method='window_server'):
        self.is_connected = is_connected
        self.connection_mode = connection_mode
        self.confidence = confidence
        self.method = method
        
    def __call__(self, display_name):
        return {
            'is_connected': self.is_connected,
            'connection_mode': self.connection_mode,
            'confidence': self.confidence,
            'method': self.method,
            'timestamp': datetime.now()
        }

class MockAirPlayResult:
    def __init__(self, is_connected=True, connection_mode='airplay', confidence=0.7, method='airplay_process'):
        self.is_connected = is_connected
        self.connection_mode = connection_mode
        self.confidence = confidence
        self.method = method
        
    def __call__(self, display_name):
        return {
            'is_connected': self.is_connected,
            'connection_mode': self.connection_mode,
            'confidence': self.confidence,
            'method': self.method,
            'timestamp': datetime.now()
        }

@pytest.mark.asyncio
async def test_display_state_verifier_init():
    verifier = DisplayStateVerifier()
    assert verifier is not None
    assert hasattr(verifier, 'last_verification')
    assert hasattr(verifier, 'verification_cache_ttl')
    assert verifier.verification_cache_ttl == 2




@pytest.mark.asyncio
async def test_verify_actual_connection_system_profiler_high_confidence():
    verifier = MockDisplayStateVerifier()
    
    # Set up system profiler to return high confidence result
    mock_result = MockSystemProfilerResult(is_connected=True, connection_mode='mirrored', confidence=0.95)
    verifier._verify_via_system_profiler = AsyncMock(side_effect=mock_result)
    
    result = await verifier.verify_actual_connection("Test Display")
    
    assert result['is_connected'] is True
    assert result['connection_mode'] == 'mirrored'
    assert result['confidence'] == 0.95
    assert result['method'] == 'system_profiler'


@pytest.mark.asyncio
async def test_verify_actual_connection_window_server_medium_confidence():
    verifier = MockDisplayStateVerifier()
    
    # Set up system profiler to return low confidence result
    mock_system_result = MockSystemProfilerResult(is_connected=False, confidence=0.1)
    verifier._verify_via_system_profiler = AsyncMock(side_effect=mock_system_result)
    
    # Set up window server to return medium confidence result
    mock_window_result = MockWindowServerResult(is_connected=True, connection_mode='extended', confidence=0.8)
    verifier._verify_via_window_server = AsyncMock(side_effect=mock_window_result)
    
    result = await verifier.verify_actual_connection("Test Display")
    
    assert result['is_connected'] is True
    assert result['connection_mode'] == 'extended'
    assert result['confidence'] == 0.8
    assert result['method'] == 'window_server'


@pytest.mark.asyncio
async def test_verify_actual_connection_airplay_low_confidence():
    verifier = MockDisplayStateVerifier()
    
    # Set up system profiler to return low confidence result
    mock_system_result = MockSystemProfilerResult(is_connected=False, confidence=0.1)
    verifier._verify_via_system_profiler = AsyncMock(side_effect=mock_system_result)
    
    # Set up window server to return low confidence result
    mock_window_result = MockWindowServerResult(is_connected=False, confidence=0.1)
    verifier._verify_via_window_server = AsyncMock(side_effect=mock_window_result)
    
    # Set up airplay to return low confidence result
    mock_airplay_result = MockAirPlayResult(is_connected=True, connection_mode='airplay', confidence=0.7)
    verifier._verify_via_airplay_status = AsyncMock(side_effect=mock_airplay_result)
    
    result = await verifier.verify_actual_connection("Test Display")
    
    assert result['is_connected'] is True
    assert result['connection_mode'] == 'airplay'
    assert result['confidence'] == 0.7
    assert result['method'] == 'airplay_process'




@pytest.mark.asyncio
async def test_get_all_displays_smoke_test():
    verifier = DisplayStateVerifier()
    # This should not raise any exceptions
    with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
        mock_process = MagicMock()
        mock_process.communicate = AsyncMock(return_value=(b'{"SPDisplaysDataType": []}', b''))
        mock_process.returncode = 0
        mock_create_subprocess.return_value = mock_process
        
        result = await verifier.get_all_displays()
        assert isinstance(result, list)


@pytest.mark.asyncio
async def test_matches_display_name_direct_match():
    verifier = DisplayStateVerifier()
    display_info = {'name': 'Samsung TV', 'vendor': 'Samsung', 'airplay': True}
    
    # Direct match should return True
    assert verifier._matches_display_name('Samsung TV', display_info) is True


@pytest.mark.asyncio
async def test_matches_display_name_tv_pattern():
    verifier = DisplayStateVerifier()
    display_info = {'name': 'Living Room Display', 'vendor': 'Generic', 'airplay': True}
    
    # Should match TV pattern when target contains 'tv'
    assert verifier._matches_display_name('Living Room TV', display_info) is True


@pytest.mark.asyncio
async def test_matches_display_name_airplay_connection():
    verifier = DisplayStateVerifier()
    display_info = {'name': 'Generic Display', 'vendor': 'Generic', 'airplay': True, 'connection': 'AirPlay'}
    
    # Should match when target contains 'tv' and connection is AirPlay
    assert verifier._matches_display_name('Living Room TV', display_info) is True




@pytest.mark.asyncio
async def test_fuzzy_match_common_words():
    verifier = DisplayStateVerifier()
    
    # Should match if there are common words
    assert verifier._fuzzy_match('Samsung Smart TV', 'Samsung TV') is True
    assert verifier._fuzzy_match('Living Room Display', 'Living Room TV') is True


@pytest.mark.asyncio
async def test_fuzzy_match_no_match():
    verifier = DisplayStateVerifier()
    
    # Should not match if no common words or direct contains
    assert verifier._fuzzy_match('Samsung TV', 'Dell Monitor') is False
