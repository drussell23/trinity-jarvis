# [Ouroboros] Modified by Ouroboros (op=op-01a169f7-) at 2026-10-23 18:15 UTC
# Reason: `backend/core/cloud_capacity_controller.py` has no corresponding test module. CREATE `tests/test_cloud_capacity_controll

from __future__ import annotations
import asyncio
import logging
import os
from unittest.mock import MagicMock, patch

import pytest

from backend.core.cloud_capacity_controller import (
    CloudCapacityController,
    get_cloud_capacity_controller,
)
from backend.core.memory_types import (
    CloudCapacityAction,
    PressureTier,
)


def test_import_smoke() -> None:
    """Ensure the module imports without errors."""
    assert CloudCapacityController is not None
    assert get_cloud_capacity_controller is not None


@pytest.mark.asyncio
async def test_evaluate_stay_local() -> None:
    """Test that STAY_LOCAL is returned under low pressure and low queue depth."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    # Test with OPTIMAL tier and low queue
    action = controller.evaluate(tier=PressureTier.OPTIMAL, queue_depth=0)
    assert action == CloudCapacityAction.STAY_LOCAL
    
    # Test with ELEVATED tier and low queue
    action = controller.evaluate(tier=PressureTier.ELEVATED, queue_depth=5)
    assert action == CloudCapacityAction.STAY_LOCAL


@pytest.mark.asyncio
async def test_evaluate_critical_sustained_spot_available() -> None:
    """Test that SPIN_SPOT is returned when critical and sustained with available spot."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    # Simulate sustained critical pressure
    now = asyncio.get_event_loop().time()
    controller._first_critical_at = now - 70  # 70 seconds, exceeds _CRITICAL_SUSTAIN_S
    controller._last_spot_create = now - 360  # 6 minutes ago, exceeds cooldown
    
    action = controller.evaluate(tier=PressureTier.CRITICAL)
    assert action == CloudCapacityAction.SPIN_SPOT


@pytest.mark.asyncio
async def test_evaluate_critical_sustained_spot_unavailable() -> None:
    """Test that FALLBACK_ONDEMAND is returned when critical and sustained but no spot."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    # Simulate sustained critical pressure
    now = asyncio.get_event_loop().time()
    controller._first_critical_at = now - 70  # 70 seconds, exceeds _CRITICAL_SUSTAIN_S
    controller._last_spot_create = now - 360  # 6 minutes ago, exceeds cooldown
    controller._spot_available = False  # Spot unavailable
    
    action = controller.evaluate(tier=PressureTier.CRITICAL)
    assert action == CloudCapacityAction.FALLBACK_ONDEMAND




@pytest.mark.asyncio
async def test_evaluate_constrained_queue_offload() -> None:
    """Test that OFFLOAD_PARTIAL is returned when constrained and high queue depth."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    action = controller.evaluate(tier=PressureTier.CONSTRAINED, queue_depth=10)
    assert action == CloudCapacityAction.OFFLOAD_PARTIAL


@pytest.mark.asyncio
async def test_evaluate_constrained_latency_violations() -> None:
    """Test that OFFLOAD_PARTIAL is returned when constrained and latency violations."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    action = controller.evaluate(tier=PressureTier.CONSTRAINED, latency_violations=1)
    assert action == CloudCapacityAction.OFFLOAD_PARTIAL


@pytest.mark.asyncio
async def test_evaluate_constrained_no_queue_or_latency() -> None:
    """Test that DEGRADE_LOCAL is returned when constrained but no queue or violations."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    action = controller.evaluate(tier=PressureTier.CONSTRAINED)
    assert action == CloudCapacityAction.DEGRADE_LOCAL


@pytest.mark.asyncio
async def test_record_spot_created() -> None:
    """Test that record_spot_created updates the last spot create time."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    # Record a spot creation
    controller.record_spot_created()
    
    # Check that _last_spot_create was updated
    assert controller._last_spot_create > 0


@pytest.mark.asyncio
async def test_mark_spot_unavailable() -> None:
    """Test that mark_spot_unavailable sets spot as unavailable."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    # Mark spot as unavailable
    controller.mark_spot_unavailable()
    
    # Check that _spot_available is False
    assert controller._spot_available is False


@pytest.mark.asyncio
async def test_mark_spot_available() -> None:
    """Test that mark_spot_available sets spot as available."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    # Mark spot as unavailable first
    controller.mark_spot_unavailable()
    assert controller._spot_available is False
    
    # Then mark it as available again
    controller.mark_spot_available()
    
    # Check that _spot_available is True
    assert controller._spot_available is True




@pytest.mark.asyncio
async def test_singleton_pattern() -> None:
    """Test that get_cloud_capacity_controller returns the singleton instance."""
    broker = MagicMock()
    controller1 = CloudCapacityController(broker)
    controller2 = get_cloud_capacity_controller()
    
    assert controller1 is controller2


@pytest.mark.asyncio
async def test_pressure_tier_change_tracking() -> None:
    """Test that pressure tier changes are tracked correctly."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    # Simulate a pressure change
    await controller._on_pressure_change(PressureTier.CRITICAL, None)
    
    assert controller._current_tier == PressureTier.CRITICAL
    assert controller._first_critical_at is not None


@pytest.mark.asyncio
async def test_pressure_tier_change_reset() -> None:
    """Test that pressure tier changes reset critical tracking."""
    broker = MagicMock()
    controller = CloudCapacityController(broker)
    
    # Simulate sustained critical pressure
    now = asyncio.get_event_loop().time()
    controller._first_critical_at = now - 70
    
    # Change to a non-critical tier
    await controller._on_pressure_change(PressureTier.OPTIMAL, None)
    
    assert controller._first_critical_at is None
