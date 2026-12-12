# [Ouroboros] Modified by Ouroboros (op=op-01a16847-) at 2026-10-23 10:24 UTC
# Reason: `backend/core/pressure_aware_watchdog.py` has no corresponding test module. CREATE `tests/test_pressure_aware_watchdog.p

"""
Test module for pressure_aware_watchdog.py

Tests public behavior and edge cases of the PressureOracle singleton.
"""
import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

from backend.core.pressure_aware_watchdog import (
    PressureLevel,
    PressureOracle,
    get_pressure_oracle,
    should_defer_destructive_action,
    pressure_multiplier,
)


def test_import_smoke():
    """Verify the module can be imported without errors."""
    # This is a smoke test that ensures no import-time errors occur.
    assert PressureLevel is not None
    assert PressureOracle is not None
    assert get_pressure_oracle is not None
    assert should_defer_destructive_action is not None
    assert pressure_multiplier is not None




def test_pressure_oracle_initialization():
    """Test initialization with custom parameters."""
    # Ensure clean state
    PressureOracle._instance = None

    # Test default values
    oracle = PressureOracle()
    assert oracle._sample_interval == 5.0
    assert oracle._history.maxlen == 60

    # Test custom values via env var
    with patch.dict(os.environ, {"JARVIS_PRESSURE_SAMPLE_INTERVAL": "10.0"}):
        PressureOracle._instance = None  # Reset singleton
        oracle = PressureOracle()
        assert oracle._sample_interval == 10.0






def test_pressure_multiplier():
    """Test pressure_multiplier returns correct multipliers."""
    # Ensure clean state
    PressureOracle._instance = None

    oracle = PressureOracle.get_instance()
    
    # Test UNKNOWN pressure
    with patch.object(oracle, 'current_pressure', return_value=PressureLevel.UNKNOWN):
        multiplier = oracle.pressure_multiplier()
        assert multiplier == 1.0
    
    # Test LIGHT pressure
    with patch.object(oracle, 'current_pressure', return_value=PressureLevel.LIGHT):
        multiplier = oracle.pressure_multiplier()
        assert multiplier == 1.5
    
    # Test MODERATE pressure
    with patch.object(oracle, 'current_pressure', return_value=PressureLevel.MODERATE):
        multiplier = oracle.pressure_multiplier()
        assert multiplier == 2.0
    
    # Test SEVERE pressure
    with patch.object(oracle, 'current_pressure', return_value=PressureLevel.SEVERE):
        multiplier = oracle.pressure_multiplier()
        assert multiplier == 3.0




def test_should_defer_destructive_action_function():
    """Test should_defer_destructive_action function."""
    # Ensure clean state
    PressureOracle._instance = None

    # Should return (False, '') when no instance exists
    defer, reason = should_defer_destructive_action("test")
    assert defer is False
    assert reason == ""

    # Should work with existing instance
    oracle = PressureOracle.get_instance()
    
    with patch.object(oracle, 'should_defer_destructive_action', return_value=(True, "test reason")):
        defer, reason = should_defer_destructive_action("test")
        assert defer is True
        assert reason == "test reason"


def test_pressure_multiplier_function():
    """Test pressure_multiplier function."""
    # Ensure clean state
    PressureOracle._instance = None

    # Should return 1.0 when no instance exists
    multiplier = pressure_multiplier()
    assert multiplier == 1.0

    # Should work with existing instance
    oracle = PressureOracle.get_instance()
    
    with patch.object(oracle, 'pressure_multiplier', return_value=2.5):
        multiplier = pressure_multiplier()
        assert multiplier == 2.5


def test_samplers_and_history():
    """Test that sampling loop and history work correctly."""
    # Ensure clean state
    PressureOracle._instance = None

    oracle = PressureOracle.get_instance()
    
    # Test initial state
    assert len(oracle._history) == 0
    assert not oracle._running

    # Mock the sampling loop to avoid blocking during test
    with patch.object(oracle, '_take_sample', return_value=MagicMock(level=PressureLevel.NONE)):
        with patch.object(oracle, '_measure_event_loop_lag', return_value=1.0):
            
            # Start and stop sampling (test lifecycle)
            asyncio.run(oracle.start_sampling())
            assert oracle._running
            
            # Stop sampling
            oracle.stop_sampling()
            assert not oracle._running
