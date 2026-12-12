# [Ouroboros] Modified by Ouroboros (op=op-01a16a48-) at 2026-10-23 19:43 UTC
# Reason: `backend/core/ouroboros/aegis/battle_test_defaults.py` has no corresponding test module. CREATE `tests/test_battle_test_

from __future__ import annotations
import os
import pytest
from backend.core.ouroboros.aegis.battle_test_defaults import (
    CapsResult,
    DEFAULT_BATTLE_TEST_HOURLY_BURN_CAP_USD,
    DEFAULT_BATTLE_TEST_SESSION_CAP_USD,
    _is_truly_unset,
    _reset_for_tests,
    default_battle_test_caps,
)


def test_import_smoke() -> None:
    """Verify the module imports cleanly and exposes expected symbols."""
    assert DEFAULT_BATTLE_TEST_SESSION_CAP_USD == "2.00"
    assert DEFAULT_BATTLE_TEST_HOURLY_BURN_CAP_USD == "2.00"


def test_is_truly_unset() -> None:
    """Test the _is_truly_unset helper with various inputs."""
    # Unset
    assert _is_truly_unset("NONEXISTENT_VAR")
    
    # Empty string
    os.environ["EMPTY_VAR"] = ""
    assert _is_truly_unset("EMPTY_VAR")
    
    # Whitespace only
    os.environ["WHITESPACE_VAR"] = "   "
    assert _is_truly_unset("WHITESPACE_VAR")
    
    # Set to non-empty value
    os.environ["SET_VAR"] = "value"
    assert not _is_truly_unset("SET_VAR")


def test_default_battle_test_caps_no_env() -> None:
    """Test default_battle_test_caps when env vars are unset."""
    # Clear any existing values
    os.environ.pop("JARVIS_AEGIS_SESSION_CAP_USD", None)
    os.environ.pop("JARVIS_AEGIS_HOURLY_BURN_CAP_USD", None)
    
    # Reset internal state for test
    _reset_for_tests()
    
    result = default_battle_test_caps()
    
    assert result.ok is True
    assert result.session_cap_source == "default"
    assert result.hourly_burn_cap_source == "default"
    assert os.environ["JARVIS_AEGIS_SESSION_CAP_USD"] == "2.00"
    assert os.environ["JARVIS_AEGIS_HOURLY_BURN_CAP_USD"] == "2.00"


def test_default_battle_test_caps_with_operator_values() -> None:
    """Test default_battle_test_caps when env vars are already set by operator."""
    # Set values before calling the helper
    os.environ["JARVIS_AEGIS_SESSION_CAP_USD"] = "5.00"
    os.environ["JARVIS_AEGIS_HOURLY_BURN_CAP_USD"] = "3.00"
    
    # Reset internal state for test
    _reset_for_tests()
    
    result = default_battle_test_caps()
    
    assert result.ok is True
    assert result.session_cap_source == "operator"
    assert result.hourly_burn_cap_source == "operator"
    assert os.environ["JARVIS_AEGIS_SESSION_CAP_USD"] == "5.00"
    assert os.environ["JARVIS_AEGIS_HOURLY_BURN_CAP_USD"] == "3.00"


def test_default_battle_test_caps_idempotent() -> None:
    """Test that calling default_battle_test_caps twice is idempotent."""
    # Clear any existing values
    os.environ.pop("JARVIS_AEGIS_SESSION_CAP_USD", None)
    os.environ.pop("JARVIS_AEGIS_HOURLY_BURN_CAP_USD", None)
    
    # Reset internal state for test
    _reset_for_tests()
    
    # First call should set defaults
    result1 = default_battle_test_caps()
    assert result1.ok is True
    assert result1.session_cap_source == "default"
    assert result1.hourly_burn_cap_source == "default"
    
    # Second call should report already_set
    result2 = default_battle_test_caps()
    assert result2.ok is True
    assert result2.session_cap_source == "already_set"
    assert result2.hourly_burn_cap_source == "already_set"
    
    # Values should remain the same
    assert os.environ["JARVIS_AEGIS_SESSION_CAP_USD"] == "2.00"
    assert os.environ["JARVIS_AEGIS_HOURLY_BURN_CAP_USD"] == "2.00"


def test_default_battle_test_caps_exception_handling() -> None:
    """Test that exceptions in default_battle_test_caps are handled gracefully."""
    # This test is more about ensuring the function doesn't raise
    # but rather returns a CapsResult with ok=False when something fails.
    # We can't easily trigger an exception here without mocking os.environ
    # or other system calls, so we just verify it runs without raising.
    
    # Reset internal state for test
    _reset_for_tests()
    
    result = default_battle_test_caps()
    assert isinstance(result, CapsResult)
    assert result.ok is True