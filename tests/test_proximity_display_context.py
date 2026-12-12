# [Ouroboros] Modified by Ouroboros (op=op-01a16da6-) at 2026-10-24 11:26 UTC
# Reason: `backend/proximity/proximity_display_context.py` has no corresponding test module. CREATE `tests/test_proximity_display_

import pytest
from datetime import datetime
from backend.proximity.proximity_display_context import (
    ProximityZone,
    ConnectionState,
    ConnectionAction,
    ProximityData,
    DisplayLocation,
    ProximityDisplayContext,
    ConnectionDecision,
    ProximityThresholds
)

class TestProximityZone:
    def test_enum_values(self):
        assert ProximityZone.IMMEDIATE.value == "immediate"
        assert ProximityZone.NEAR.value == "near"
        assert ProximityZone.ROOM.value == "room"
        assert ProximityZone.FAR.value == "far"
        assert ProximityZone.OUT_OF_RANGE.value == "out_of_range"


class TestProximityData:
    def test_classify_zone(self):
        # Test IMMEDIATE zone (distance < 1.0)
        assert ProximityData.classify_zone(0.5) == ProximityZone.IMMEDIATE
        assert ProximityData.classify_zone(0.99) == ProximityZone.IMMEDIATE
        
        # Test NEAR zone (1.0 <= distance < 3.0)
        assert ProximityData.classify_zone(1.0) == ProximityZone.NEAR
        assert ProximityData.classify_zone(2.99) == ProximityZone.NEAR
        
        # Test ROOM zone (3.0 <= distance < 8.0)
        assert ProximityData.classify_zone(3.0) == ProximityZone.ROOM
        assert ProximityData.classify_zone(7.99) == ProximityZone.ROOM
        
        # Test FAR zone (8.0 <= distance < 15.0)
        assert ProximityData.classify_zone(8.0) == ProximityZone.FAR
        assert ProximityData.classify_zone(14.99) == ProximityZone.FAR
        
        # Test OUT_OF_RANGE zone (distance >= 15.0)
        assert ProximityData.classify_zone(15.0) == ProximityZone.OUT_OF_RANGE
        assert ProximityData.classify_zone(20.0) == ProximityZone.OUT_OF_RANGE

    def test_to_dict(self):
        data = ProximityData(
            device_name="Test Device",
            device_uuid="test-uuid",
            device_type="iphone",
            rssi=-65,
            estimated_distance=2.5,
            proximity_zone=ProximityZone.NEAR,
            timestamp=datetime(2025, 1, 1, 12, 0, 0)
        )
        
        result = data.to_dict()
        expected = {
            "device_name": "Test Device",
            "device_uuid": "test-uuid",
            "device_type": "iphone",
            "rssi": -65,
            "estimated_distance": 2.5,
            "proximity_zone": "near",
            "timestamp": "2025-01-01T12:00:00",
            "confidence": 1.0,
            "signal_quality": 1.0
        }
        assert result == expected


class TestDisplayLocation:
    def test_is_in_range(self):
        location = DisplayLocation(
            display_id=1,
            location_name="Living Room TV",
            zone="living_room",
            expected_proximity_range=(2.0, 10.0),
            tags=["tv", "living_room"]
        )
        
        # Test within range
        assert location.is_in_range(5.0) is True
        
        # Test below range
        assert location.is_in_range(1.0) is False
        
        # Test above range
        assert location.is_in_range(15.0) is False
        
        # Test boundary values
        assert location.is_in_range(2.0) is True  # Lower bound
        assert location.is_in_range(10.0) is True  # Upper bound

    def test_from_dict(self):
        data = {
            "display_id": 1,
            "location_name": "Living Room TV",
            "zone": "living_room",
            "expected_proximity_range": [2.0, 10.0],
            "bluetooth_beacon_uuid": "beacon-uuid",
            "position_3d": [1.0, 2.0, 3.0],
            "auto_connect_enabled": True,
            "connection_priority": 0.8,
            "tags": ["tv", "living_room"]
        }
        
        location = DisplayLocation.from_dict(data)
        assert location.display_id == 1
        assert location.location_name == "Living Room TV"
        assert location.zone == "living_room"
        assert location.expected_proximity_range == (2.0, 10.0)
        assert location.bluetooth_beacon_uuid == "beacon-uuid"
        assert location.position_3d == (1.0, 2.0, 3.0)
        assert location.auto_connect_enabled is True
        assert location.connection_priority == 0.8
        assert location.tags == ["tv", "living_room"]

    def test_to_dict(self):
        location = DisplayLocation(
            display_id=1,
            location_name="Living Room TV",
            zone="living_room",
            expected_proximity_range=(2.0, 10.0),
            bluetooth_beacon_uuid="beacon-uuid",
            position_3d=(1.0, 2.0, 3.0),
            auto_connect_enabled=True,
            connection_priority=0.8,
            tags=["tv", "living_room"]
        )
        
        result = location.to_dict()
        expected = {
            "display_id": 1,
            "location_name": "Living Room TV",
            "zone": "living_room",
            "expected_proximity_range": [2.0, 10.0],
            "bluetooth_beacon_uuid": "beacon-uuid",
            "position_3d": [1.0, 2.0, 3.0],
            "auto_connect_enabled": True,
            "connection_priority": 0.8,
            "tags": ["tv", "living_room"]
        }
        assert result == expected


class TestProximityDisplayContext:
    def test_get_displays_in_zone_no_user_proximity(self):
        context = ProximityDisplayContext(
            user_proximity=None,
            available_displays=[],
            display_locations={},
            proximity_scores={},
            nearest_display=None,
            connection_states={},
            recommended_action=None
        )
        
        result = context.get_displays_in_zone(ProximityZone.IMMEDIATE)
        assert result == []


    def test_to_dict(self):
        context = ProximityDisplayContext(
            user_proximity=ProximityData(
                device_name="Test Device",
                device_uuid="test-uuid",
                device_type="iphone",
                rssi=-65,
                estimated_distance=2.5,
                proximity_zone=ProximityZone.NEAR,
                timestamp=datetime(2025, 1, 1, 12, 0, 0)
            ),
            available_displays=[{"display_id": 1, "name": "TV 1"}],
            display_locations={
                1: DisplayLocation(
                    display_id=1,
                    location_name="Living Room TV",
                    zone="living_room",
                    expected_proximity_range=(2.0, 10.0),
                    tags=["tv"]
                )
            },
            proximity_scores={1: 0.85},
            nearest_display={"display_id": 1, "name": "TV 1"},
            connection_states={1: ConnectionState.CONNECTED},
            recommended_action=ConnectionAction.AUTO_CONNECT
        )
        
        result = context.to_dict()
        assert result["user_proximity"] is not None
        assert len(result["available_displays"]) == 1
        assert "1" in result["display_locations"]
        assert "1" in result["proximity_scores"]
        assert result["nearest_display"] is not None
        assert "1" in result["connection_states"]
        assert result["recommended_action"] == "auto_connect"


class TestConnectionDecision:
    def test_should_auto_connect(self):
        # Test case where auto-connect should be True
        decision = ConnectionDecision(
            display_id=1,
            display_name="Living Room TV",
            action=ConnectionAction.AUTO_CONNECT,
            confidence=0.9,
            reason="User is close to device",
            proximity_distance=1.2,
            proximity_zone=ProximityZone.IMMEDIATE
        )
        assert decision.should_auto_connect is True
        
        # Test case where auto-connect should be False (low confidence)
        decision = ConnectionDecision(
            display_id=1,
            display_name="Living Room TV",
            action=ConnectionAction.AUTO_CONNECT,
            confidence=0.7,
            reason="User is close to device",
            proximity_distance=1.2,
            proximity_zone=ProximityZone.IMMEDIATE
        )
        assert decision.should_auto_connect is False
        
        # Test case where auto-connect should be False (wrong zone)
        decision = ConnectionDecision(
            display_id=1,
            display_name="Living Room TV",
            action=ConnectionAction.AUTO_CONNECT,
            confidence=0.9,
            reason="User is close to device",
            proximity_distance=10.0,
            proximity_zone=ProximityZone.FAR
        )
        assert decision.should_auto_connect is False
        
        # Test case where auto-connect should be False (wrong action)
        decision = ConnectionDecision(
            display_id=1,
            display_name="Living Room TV",
            action=ConnectionAction.PROMPT_USER,
            confidence=0.9,
            reason="User is close to device",
            proximity_distance=1.2,
            proximity_zone=ProximityZone.IMMEDIATE
        )
        assert decision.should_auto_connect is False

    def test_to_dict(self):
        decision = ConnectionDecision(
            display_id=1,
            display_name="Living Room TV",
            action=ConnectionAction.AUTO_CONNECT,
            confidence=0.9,
            reason="User is close to device",
            proximity_distance=1.2,
            proximity_zone=ProximityZone.IMMEDIATE
        )
        
        result = decision.to_dict()
        expected = {
            "display_id": 1,
            "display_name": "Living Room TV",
            "action": "auto_connect",
            "confidence": 0.9,
            "reason": "User is close to device",
            "proximity_distance": 1.2,
            "proximity_zone": "immediate",
            "user_preference_score": 0.5,
            "metadata": {}
        }
        assert result == expected


class TestProximityThresholds:
    def test_to_dict(self):
        thresholds = ProximityThresholds(
            immediate_distance=1.0,
            near_distance=3.0,
            room_distance=8.0,
            far_distance=15.0,
            auto_connect_distance=1.5,
            auto_connect_confidence=0.8,
            prompt_user_confidence=0.5,
            debounce_time_seconds=3.0,
            rssi_smoothing_window=5
        )
        
        result = thresholds.to_dict()
        expected = {
            "immediate_distance": 1.0,
            "near_distance": 3.0,
            "room_distance": 8.0,
            "far_distance": 15.0,
            "auto_connect_distance": 1.5,
            "auto_connect_confidence": 0.8,
            "prompt_user_confidence": 0.5,
            "debounce_time_seconds": 3.0,
            "rssi_smoothing_window": 5
        }
        assert result == expected

    def test_from_dict(self):
        data = {
            "immediate_distance": 1.0,
            "near_distance": 3.0,
            "room_distance": 8.0,
            "far_distance": 15.0,
            "auto_connect_distance": 1.5,
            "auto_connect_confidence": 0.8,
            "prompt_user_confidence": 0.5,
            "debounce_time_seconds": 3.0,
            "rssi_smoothing_window": 5
        }
        
        thresholds = ProximityThresholds.from_dict(data)
        assert thresholds.immediate_distance == 1.0
        assert thresholds.near_distance == 3.0
        assert thresholds.room_distance == 8.0
        assert thresholds.far_distance == 15.0
        assert thresholds.auto_connect_distance == 1.5
        assert thresholds.auto_connect_confidence == 0.8
        assert thresholds.prompt_user_confidence == 0.5
        assert thresholds.debounce_time_seconds == 3.0
        assert thresholds.rssi_smoothing_window == 5
