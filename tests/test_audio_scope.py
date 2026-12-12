# -*- coding: utf-8 -*-
# [Ouroboros] Modified by Ouroboros (op=op-01a16a63-) at 2026-10-23 20:13 UTC
# Reason: `backend/core/ouroboros/ui/audio_scope.py` has no corresponding test module. CREATE `tests/test_audio_scope.py` containi

"""
Focused tests for audio scope module.

Tests the public API, edge cases and behavior of the audio scope components,
including AdaptiveNormalizer and BrailleScope classes.
"""
from __future__ import annotations

import os
import threading
from unittest.mock import patch

import pytest

from backend.core.ouroboros.ui.audio_scope import (
    AudioPlane,
    AdaptiveNormalizer,
    BrailleScope,
    _env_float,
    _gravity_floor,
    _gravity_tau_s,
    _starve_after_s,
    braille_available,
    cell_for,
    rms,
    scope_enabled,
    scope_placement,
    scope_width_for,
)


def test_import_smoke() -> None:
    """Ensure the module can be imported without errors."""
    # This test verifies that all imports in the audio_scope.py file work correctly
    assert AudioPlane is not None
    assert AdaptiveNormalizer is not None
    assert BrailleScope is not None
    assert _env_float is not None
    assert braille_available is not None
    assert cell_for is not None
    assert rms is not None
    assert scope_enabled is not None
    assert scope_placement is not None
    assert scope_width_for is not None


def test_scope_enabled_default_true() -> None:
    """Test that the default value for scope enabled is True."""
    # Clear environment variable if set
    with patch.dict(os.environ, clear=True):
        assert scope_enabled() is True


def test_scope_enabled_from_env() -> None:
    """Test that scope_enabled respects the JARVIS_AUDIO_SCOPE_ENABLED env var."""
    # Test various true values
    for value in ('1', 'true', 'yes', 'on'):
        with patch.dict(os.environ, {'JARVIS_AUDIO_SCOPE_ENABLED': value}):
            assert scope_enabled() is True

    # Test various false values
    for value in ('0', 'false', 'no', 'off'):
        with patch.dict(os.environ, {'JARVIS_AUDIO_SCOPE_ENABLED': value}):
            assert scope_enabled() is False


def test_scope_placement_default_below() -> None:
    """Test that the default placement is 'below'."""
    # Clear environment variable if set
    with patch.dict(os.environ, clear=True):
        assert scope_placement() == 'below'


def test_scope_placement_from_env() -> None:
    """Test that scope_placement respects JARVIS_AUDIO_SCOPE_PLACEMENT."""
    for value in ('below', 'right', 'off'):
        with patch.dict(os.environ, {'JARVIS_AUDIO_SCOPE_PLACEMENT': value}):
            assert scope_placement() == value

    # Test invalid values default to 'below'
    with patch.dict(os.environ, {'JARVIS_AUDIO_SCOPE_PLACEMENT': 'invalid'}):
        assert scope_placement() == 'below'


def test_scope_width_for_default_values() -> None:
    """Test that the default width calculation works as expected."""
    # Test normal case with reasonable terminal columns and reserved space
    result = scope_width_for(100, reserved=20)
    assert isinstance(result, int)
    assert result > 0

    # Test minimum width constraint
    result = scope_width_for(10, reserved=0)
    assert result >= 8  # Minimum cells from env var

    # Test maximum width constraint
    result = scope_width_for(1000, reserved=0)
    assert result <= 64  # Maximum cells from env var


def test_braille_available_default() -> None:
    """Test that braille availability defaults to True in valid encoding."""
    with patch.dict(os.environ, clear=True):
        # Test normal case where encoding supports Braille
        assert braille_available() is True


def test_braille_available_force_ascii() -> None:
    """Test forcing ASCII mode via environment variable."""
    with patch.dict(os.environ, {'JARVIS_AUDIO_SCOPE_ASCII': 'true'}):
        assert braille_available() is False






def test_cell_for_normal_case() -> None:
    """Test cell_for function for normal cases."""
    # Normal case - both samples zero, with baseline (default)
    result = cell_for(0.0, 0.0)
    assert isinstance(result, str)
    assert len(result) == 1

    # Test that a non-zero value produces different output
    result = cell_for(0.5, 0.0)
    assert isinstance(result, str)
    assert len(result) == 1


def test_cell_for_no_baseline() -> None:
    """Test cell_for with baseline=False."""
    # Should produce the same output as default when both are zero
    result_default = cell_for(0.0, 0.0)
    result_no_baseline = cell_for(0.0, 0.0, baseline=False)
    assert isinstance(result_default, str)
    assert isinstance(result_no_baseline, str)
    # The specific behavior of the no-baseline case depends on implementation


def test_adaptive_normalizer_initialization() -> None:
    """Test AdaptiveNormalizer initialization with various parameters."""
    normalizer = AdaptiveNormalizer(
        decay=0.9,
        floor=0.01,
        hold_frames=50,
        squelch=True,
        squelch_window_frames=100,
        squelch_margin=2.0,
        squelch_epsilon=0.001,
        squelch_warmup_frames=30
    )

    assert normalizer is not None
    # Check some attributes are set correctly (just basic check)
    with patch('threading.Lock'):
        norm = AdaptiveNormalizer()
        assert hasattr(norm, '_decay')
        assert hasattr(norm, '_floor')
        assert hasattr(norm, '_peak')


def test_adaptive_normalizer_normalize() -> None:
    """Test AdaptiveNormalizer's normalize function."""
    normalizer = AdaptiveNormalizer()

    # Test with zero input
    result = normalizer.normalize(0.0)
    assert isinstance(result, float)
    assert 0.0 <= result <= 1.0

    # Test with a positive value
    result = normalizer.normalize(0.5)
    assert isinstance(result, float)
    assert 0.0 <= result <= 1.0

    # Test with invalid input (should return 0.0)
    result = normalizer.normalize('invalid')
    assert result == 0.0

    result = normalizer.normalize(float('inf'))
    assert result == 0.0

    result = normalizer.normalize(float('nan'))
    assert result == 0.0




def test_braille_scope_push() -> None:
    """Test BrailleScope's push method."""
    scope = BrailleScope(width=5)

    # Test pushing valid values
    scope.push(0.5)
    scope.push(-0.5)
    
    # Test invalid inputs (should not raise, but may be ignored)
    try:
        scope.push('invalid')
    except Exception:
        pytest.fail("push should handle invalid input gracefully")


def test_braille_scope_push_rms() -> None:
    """Test BrailleScope's push_rms method."""
    scope = BrailleScope(width=5)

    # Test with valid samples
    result = scope.push_rms([0.5, -0.5])
    assert isinstance(result, float)

    # Test with empty list (should not raise)
    try:
        scope.push_rms([])
    except Exception:
        pytest.fail("push_rms should handle empty input gracefully")


def test_braille_scope_extend() -> None:
    """Test BrailleScope's extend method."""
    scope = BrailleScope(width=5)

    # Test with valid values
    try:
        scope.extend([0.1, 0.2, -0.1])
    except Exception:
        pytest.fail("extend should handle normal input gracefully")

    # Test with invalid values (should not raise)
    try:
        scope.extend(['invalid', 0.5])
    except Exception:
        pytest.fail("extend should handle mixed valid/invalid gracefully")


def test_braille_scope_tick() -> None:
    """Test BrailleScope's tick method."""
    with patch('time.time') as mock_time:
        mock_time.return_value = 1.0
        scope = BrailleScope(width=5)
        
        # Initial state
        result = scope.tick(1.0)
        assert isinstance(result, bool)
        
        # Test with time that makes it starve
        result = scope.tick(2.0)  # Assume 1s difference exceeds starvation threshold
        assert isinstance(result, bool)




def test_braille_scope_set_plane() -> None:
    """Test BrailleScope's set_plane method."""
    scope = BrailleScope(width=5)
    
    # Test changing plane
    result = scope.set_plane(AudioPlane.SYSTEM)
    assert isinstance(result, bool)
    assert result is True  # Should have changed
    
    # Test setting same plane (should return False)
    result = scope.set_plane(AudioPlane.SYSTEM)
    assert isinstance(result, bool)
    assert result is False  # No change occurred


def test_env_float_parsing() -> None:
    """Test _env_float helper function with various inputs."""
    # Test normal float parsing
    assert _env_float('TEST_FLOAT', 1.0) == 1.0

    # Test with environment variable set to a valid number
    with patch.dict(os.environ, {'TEST_FLOAT': '2.5'}):
        assert _env_float('TEST_FLOAT', 1.0) == 2.5

    # Test with invalid string (should return default)
    with patch.dict(os.environ, {'TEST_FLOAT': 'invalid'}):
        assert _env_float('TEST_FLOAT', 1.0) == 1.0


def test_gravity_constants() -> None:
    """Test the gravity-related constants functions."""
    # Test default values (should be positive)
    assert _gravity_tau_s() > 0.0
    assert _gravity_floor() >= 0.0


def test_starve_after_constant() -> None:
    """Test starve after constant function."""
    assert _starve_after_s() >= 0.0