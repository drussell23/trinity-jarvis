"""Tests for the Google Workspace auth recovery state machine data model.

Validates the 5-state AuthState enum and its transition map.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Import helpers — ensure the project root is on sys.path so the module
# resolves regardless of how pytest is invoked.
# ---------------------------------------------------------------------------
_PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from backend.system.google_workspace import (
    AuthState,
    AuthTransition,
    _AUTH_TRANSITIONS,
)


# ===================================================================
# AuthState enum
# ===================================================================


class TestAuthStateEnum:
    """AuthState must expose exactly 5 logical members (NEEDS_REAUTH is an alias)."""

    EXPECTED_NAMES = {
        "UNAUTHENTICATED",
        "AUTHENTICATED",
        "REFRESHING",
        "DEGRADED_VISUAL",
        "NEEDS_REAUTH_GUIDED",
    }

    def test_all_five_members_exist(self):
        """Every canonical member is accessible by name."""
        for name in self.EXPECTED_NAMES:
            member = AuthState[name]
            assert isinstance(member, AuthState)

    def test_members_are_strings(self):
        """AuthState inherits from str — values are plain strings."""
        for member in AuthState:
            assert isinstance(member, str)
            assert isinstance(member.value, str)

    def test_needs_reauth_alias(self):
        """NEEDS_REAUTH is a backward-compatible alias for NEEDS_REAUTH_GUIDED."""
        assert AuthState.NEEDS_REAUTH is AuthState.NEEDS_REAUTH_GUIDED
        assert AuthState.NEEDS_REAUTH == AuthState.NEEDS_REAUTH_GUIDED
        assert AuthState.NEEDS_REAUTH.value == "needs_reauth_guided"

    def test_unique_values(self):
        """Each canonical member has a distinct string value (alias shares value)."""
        values = [m.value for m in AuthState]
        # AuthState.__members__ includes the alias, but iterating the enum
        # only yields canonical members (aliases are deduplicated).
        assert len(values) == 5

    def test_enum_values_are_snake_case(self):
        """Values follow snake_case convention matching the member names."""
        for member in AuthState:
            assert member.value == member.value.lower()
            assert " " not in member.value


# ===================================================================
# AuthTransition table
# ===================================================================


class TestAuthTransitions:
    """Validate the static transition map."""

    def test_minimum_transition_count(self):
        """At least 7 transitions are defined."""
        assert len(_AUTH_TRANSITIONS) >= 7

    def test_each_entry_is_auth_transition(self):
        """Every entry is an AuthTransition namedtuple."""
        for t in _AUTH_TRANSITIONS:
            assert isinstance(t, AuthTransition)

    def test_fields_are_populated(self):
        """Every transition has non-empty from_state, event, to_state, reason_code."""
        for t in _AUTH_TRANSITIONS:
            assert t.from_state, f"Empty from_state in {t}"
            assert t.event, f"Empty event in {t}"
            assert t.to_state, f"Empty to_state in {t}"
            assert t.reason_code, f"Empty reason_code in {t}"

    def test_key_transitions_present(self):
        """Critical transitions that drive the state machine are present."""
        keys = {(t.from_state, t.event) for t in _AUTH_TRANSITIONS}
        assert ("authenticated", "token_expired") in keys
        assert ("refreshing", "refresh_success") in keys
        assert ("refreshing", "permanent_failure") in keys
        assert ("degraded_visual", "write_action") in keys
        assert ("degraded_visual", "api_probe_success") in keys
        assert ("needs_reauth_guided", "token_healed") in keys

    def test_reason_codes_are_prefixed(self):
        """All reason codes start with 'auth_' for consistent telemetry."""
        for t in _AUTH_TRANSITIONS:
            assert t.reason_code.startswith("auth_"), (
                f"Reason code {t.reason_code!r} does not start with 'auth_'"
            )
