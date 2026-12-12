# [Ouroboros] Modified by Ouroboros (op=op-01a16db5-) at 2026-10-24 11:41 UTC
# Reason: `backend/proximity/proximity_command_router.py` has no corresponding test module. CREATE `tests/test_proximity_command_r

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.proximity.proximity_command_router import ProximityCommandRouter, get_proximity_command_router
from backend.proximity.proximity_display_context import (
    ProximityData,
    DisplayLocation,
    ProximityDisplayContext,
    ProximityZone
)


class _FakeBridge:
    def __init__(self):
        self.context = None
        
    async def get_proximity_display_context(self, displays):
        return self.context


def test_import_smoke_test():
    # Ensure the module can be imported without errors
    assert ProximityCommandRouter is not None
    assert get_proximity_command_router is not None




@pytest.mark.asyncio
async def test_route_command_without_proximity_data():
    router = ProximityCommandRouter()
    
    # Mock bridge to return context without proximity data
    fake_bridge = _FakeBridge()
    fake_bridge.context = ProximityDisplayContext(
        user_proximity=None,
        available_displays=[{
            "display_id": 1,
            "name": "Living Room TV",
            "is_primary": True
        }],
        display_locations={},
        proximity_scores={},
        nearest_display=None,
        connection_states={},
        recommended_action=None
    )
    
    router.bridge = fake_bridge
    
    result = await router.route_command("test command")
    
    assert result["success"] is True
    assert result["proximity_based"] is False
    assert "Living Room TV" in result["voice_response"]


@pytest.mark.asyncio
async def test_route_command_no_displays_available():
    router = ProximityCommandRouter()
    
    # Mock bridge to return context with no displays
    fake_bridge = _FakeBridge()
    fake_bridge.context = ProximityDisplayContext(
        user_proximity=None,
        available_displays=[],
        display_locations={},
        proximity_scores={},
        nearest_display=None,
        connection_states={},
        recommended_action=None
    )
    
    router.bridge = fake_bridge
    
    result = await router.route_command("test command")
    
    assert result["success"] is False
    assert result["error"] == "No displays available"


@pytest.mark.asyncio
async def test_route_command_exception_handling():
    router = ProximityCommandRouter()
    
    # Mock bridge to raise an exception
    fake_bridge = _FakeBridge()
    fake_bridge.get_proximity_display_context = AsyncMock(side_effect=RuntimeError("Test error"))
    router.bridge = fake_bridge
    
    result = await router.route_command("test command")
    
    assert result["success"] is False
    assert "Test error" in result["error"]


@pytest.mark.asyncio
async def test_generate_proximity_acknowledgment():
    router = ProximityCommandRouter()
    
    context = ProximityDisplayContext(
        user_proximity=ProximityData(
            device_name="Test Device",
            device_uuid="test-uuid",
            device_type="iphone",
            rssi=-60,
            estimated_distance=1.5,
            proximity_zone=ProximityZone.NEAR,
            timestamp=asyncio.get_event_loop().time(),
        ),
        available_displays=[{
            "display_id": 1,
            "name": "Living Room TV",
            "is_primary": True
        }],
        display_locations={
            1: DisplayLocation(
                display_id=1,
                location_name="Living Room TV",
                zone="living_room",
                expected_proximity_range=(0.5, 3.0)
            )
        },
        proximity_scores={1: 0.7},
        nearest_display={"display_id": 1, "name": "Living Room TV"},
        connection_states={1: None},
        recommended_action=None
    )
    
    response = await router.generate_proximity_acknowledgment(context)
    
    assert response is not None
    assert "Living Room TV" in response
    assert "1.5m" in response


@pytest.mark.asyncio
async def test_generate_proximity_acknowledgment_out_of_range():
    router = ProximityCommandRouter()
    
    context = ProximityDisplayContext(
        user_proximity=ProximityData(
            device_name="Test Device",
            device_uuid="test-uuid",
            device_type="iphone",
            rssi=-60,
            estimated_distance=20.0,
            proximity_zone=ProximityZone.OUT_OF_RANGE,
            timestamp=asyncio.get_event_loop().time(),
        ),
        available_displays=[{
            "display_id": 1,
            "name": "Living Room TV",
            "is_primary": True
        }],
        display_locations={
            1: DisplayLocation(
                display_id=1,
                location_name="Living Room TV",
                zone="living_room",
                expected_proximity_range=(0.5, 3.0)
            )
        },
        proximity_scores={1: 0.7},
        nearest_display={"display_id": 1, "name": "Living Room TV"},
        connection_states={1: None},
        recommended_action=None
    )
    
    response = await router.generate_proximity_acknowledgment(context)
    
    assert response is None


def test_get_router_stats():
    router = ProximityCommandRouter()
    
    # Test initial stats
    stats = router.get_router_stats()
    assert stats["total_routes"] == 0
    assert stats["proximity_routes"] == 0
    assert stats["fallback_routes"] == 0
    
    # Test after routing
    fake_bridge = _FakeBridge()
    fake_bridge.context = ProximityDisplayContext(
        user_proximity=None,
        available_displays=[{"display_id": 1, "name": "Test Display"}],
        display_locations={},
        proximity_scores={},
        nearest_display=None,
        connection_states={},
        recommended_action=None
    )
    router.bridge = fake_bridge
    
    # Call route_command to increment stats
    asyncio.run(router.route_command("test"))
    
    stats = router.get_router_stats()
    assert stats["total_routes"] == 1
    assert stats["proximity_routes"] == 0
    assert stats["fallback_routes"] == 1


@pytest.mark.asyncio
async def test_singleton_instance():
    # Test that get_proximity_command_router returns the same instance
    router1 = get_proximity_command_router()
    router2 = get_proximity_command_router()
    
    assert router1 is router2
