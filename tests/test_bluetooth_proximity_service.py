# [Ouroboros] Modified by Ouroboros (op=op-01a16d91-) at 2026-10-24 11:01 UTC
# Reason: `backend/proximity/bluetooth_proximity_service.py` has no corresponding test module. CREATE `tests/test_bluetooth_proxim

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime

from backend.proximity.bluetooth_proximity_service import (
    BluetoothProximityService,
    KalmanFilter
)
from backend.proximity.proximity_display_context import (
    ProximityData,
    ProximityZone,
    ProximityThresholds
)


class MockBluetoothProximityService(BluetoothProximityService):
    def __init__(self):
        super().__init__()
        # Override the actual system calls with mocks
        self._parse_bluetooth_data = AsyncMock()
        self._get_device_rssi = AsyncMock()
        self._create_proximity_data = AsyncMock()


class MockProximityData:
    def __init__(self, device_name="Test Device", device_uuid="test-uuid-123", rssi=-60, estimated_distance=1.0, proximity_zone=ProximityZone.NEAR):
        self.device_name = device_name
        self.device_uuid = device_uuid
        self.rssi = rssi
        self.estimated_distance = estimated_distance
        self.proximity_zone = proximity_zone
        self.timestamp = datetime.now()
        self.confidence = 0.9
        self.signal_quality = 0.8

    def __call__(self, device_name, device_uuid, rssi):
        return ProximityData(
            device_name=device_name,
            device_uuid=device_uuid,
            device_type="unknown",
            rssi=rssi,
            estimated_distance=self.estimated_distance,
            proximity_zone=self.proximity_zone,
            timestamp=self.timestamp,
            confidence=self.confidence,
            signal_quality=self.signal_quality
        )


@pytest.mark.asyncio
async def test_bluetooth_proximity_service_init():
    service = BluetoothProximityService()
    assert service is not None
    assert hasattr(service, 'tracked_devices')
    assert hasattr(service, 'kalman_filters')
    assert hasattr(service, 'rssi_history')
    assert hasattr(service, 'thresholds')
    assert hasattr(service, 'is_scanning')
    assert hasattr(service, 'last_scan_time')
    assert hasattr(service, 'bluetooth_available')


@pytest.mark.asyncio
async def test_check_bluetooth_availability_success():
    service = MockBluetoothProximityService()
    
    # Mock system_profiler subprocess to return success with data
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.communicate = AsyncMock(return_value=(b'{"SPBluetoothDataType": [{"device_connected": []}] }', b''))
    
    with patch('asyncio.create_subprocess_exec', return_value=mock_result):
        result = await service.check_bluetooth_availability()
        assert result is True


@pytest.mark.asyncio
async def test_check_bluetooth_availability_no_hardware():
    service = MockBluetoothProximityService()
    
    # Mock system_profiler subprocess to return success but no devices
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.communicate = AsyncMock(return_value=(b'{"SPBluetoothDataType": []}', b''))
    
    with patch('asyncio.create_subprocess_exec', return_value=mock_result):
        result = await service.check_bluetooth_availability()
        assert result is False


@pytest.mark.asyncio
async def test_check_bluetooth_availability_timeout():
    service = MockBluetoothProximityService()
    
    with patch('asyncio.create_subprocess_exec', side_effect=asyncio.TimeoutError):
        result = await service.check_bluetooth_availability()
        assert result is False


@pytest.mark.asyncio
async def test_scan_for_devices_success():
    service = MockBluetoothProximityService()
    
    # Mock the availability check to return True
    service.check_bluetooth_availability = AsyncMock(return_value=True)
    
    # Mock system_profiler subprocess to return success with data
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.communicate = AsyncMock(return_value=(b'{"SPBluetoothDataType": [{"device_connected": [{"device_name": "Test Device", "device_address": "AA:BB:CC:DD:EE:FF"}]}] }', b''))
    
    # Mock the parsing to return a list with one device
    mock_proximity_data = MockProximityData()
    service._parse_bluetooth_data = AsyncMock(return_value=[mock_proximity_data("Test Device", "AA:BB:CC:DD:EE:FF", -60)])
    
    with patch('asyncio.create_subprocess_exec', return_value=mock_result):
        result = await service.scan_for_devices()
        assert len(result) == 1
        assert result[0].device_name == "Test Device"


@pytest.mark.asyncio
async def test_scan_for_devices_no_bluetooth():
    service = MockBluetoothProximityService()
    
    # Mock the availability check to return False
    service.check_bluetooth_availability = AsyncMock(return_value=False)
    
    result = await service.scan_for_devices()
    assert len(result) == 0


@pytest.mark.asyncio
async def test_scan_for_devices_timeout():
    service = MockBluetoothProximityService()
    
    # Mock the availability check to return True
    service.check_bluetooth_availability = AsyncMock(return_value=True)
    
    with patch('asyncio.create_subprocess_exec', side_effect=asyncio.TimeoutError):
        result = await service.scan_for_devices()
        assert len(result) == 0


@pytest.mark.asyncio
async def test_get_closest_device_success():
    service = MockBluetoothProximityService()
    
    # Mock the scan to return multiple devices
    mock_proximity_data1 = MockProximityData(device_name="Device A", device_uuid="uuid-a", rssi=-70, estimated_distance=2.0)
    mock_proximity_data2 = MockProximityData(device_name="Device B", device_uuid="uuid-b", rssi=-80, estimated_distance=5.0)
    
    service.scan_for_devices = AsyncMock(return_value=[
        mock_proximity_data1("Device A", "uuid-a", -70),
        mock_proximity_data2("Device B", "uuid-b", -80)
    ])
    
    result = await service.get_closest_device()
    assert result is not None
    assert result.device_name == "Device A"


@pytest.mark.asyncio
async def test_get_closest_device_no_devices():
    service = MockBluetoothProximityService()
    
    service.scan_for_devices = AsyncMock(return_value=[])
    
    result = await service.get_closest_device()
    assert result is None


@pytest.mark.asyncio
async def test_get_devices_in_zone():
    service = MockBluetoothProximityService()
    
    # Mock the scan to return devices
    mock_proximity_data1 = MockProximityData(device_name="Device A", device_uuid="uuid-a", rssi=-70, estimated_distance=2.0, proximity_zone=ProximityZone.NEAR)
    mock_proximity_data2 = MockProximityData(device_name="Device B", device_uuid="uuid-b", rssi=-80, estimated_distance=10.0, proximity_zone=ProximityZone.FAR)
    
    service.scan_for_devices = AsyncMock(return_value=[
        mock_proximity_data1("Device A", "uuid-a", -70),
        mock_proximity_data2("Device B", "uuid-b", -80)
    ])
    
    result = await service.get_devices_in_zone(ProximityZone.NEAR)
    assert len(result) == 1
    assert result[0].device_name == "Device A"


@pytest.mark.asyncio
async def test_cleanup_stale_devices():
    service = MockBluetoothProximityService()
    
    # Add a device to tracked devices
    service.tracked_devices = {
        "test-device": {
            "last_seen": datetime.now(),
            "proximity_data": MockProximityData()
        }
    }
    
    # Cleanup with a very short max_age
    service.cleanup_stale_devices(max_age_seconds=0.0)
    
    assert len(service.tracked_devices) == 0


@pytest.mark.asyncio
async def test_get_tracked_device_count():
    service = MockBluetoothProximityService()
    
    # Add a device to tracked devices
    service.tracked_devices = {
        "test-device": {
            "last_seen": datetime.now(),
            "proximity_data": MockProximityData()
        }
    }
    
    count = service.get_tracked_device_count()
    assert count == 1




