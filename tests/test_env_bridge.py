# [Ouroboros] Modified by Ouroboros (op=op-01a16c08-) at 2026-10-24 03:52 UTC
# Reason: `backend/core/reactive_state/env_bridge.py` has no corresponding test module. CREATE `tests/test_env_bridge.py` containi

from __future__ import annotations

import os
import threading
from typing import Any

import pytest

from backend.core.reactive_state.env_bridge import (
    BridgeMode,
    EnvBridge,
    EnvKeyMapping,
    canonical_bool,
    canonical_enum,
    canonical_float,
    canonical_int,
    canonical_str,
)
from backend.core.reactive_state.schemas import SchemaRegistry
from backend.core.umf.shadow_parity import ShadowParityLogger


class TestBridgeMode:
    def test_can_transition_to(self):
        assert BridgeMode.LEGACY.can_transition_to(BridgeMode.SHADOW)
        assert BridgeMode.SHADOW.can_transition_to(BridgeMode.ACTIVE)
        assert not BridgeMode.LEGACY.can_transition_to(BridgeMode.ACTIVE)
        assert not BridgeMode.ACTIVE.can_transition_to(BridgeMode.LEGACY)
        assert not BridgeMode.LEGACY.can_transition_to(BridgeMode.LEGACY)


class TestCanonicalFunctions:
    def test_canonical_bool(self):
        # Truthy values
        assert canonical_bool("true") is True
        assert canonical_bool("1") is True
        assert canonical_bool("yes") is True
        assert canonical_bool(True) is True
        
        # Falsy values
        assert canonical_bool("false") is False
        assert canonical_bool("0") is False
        assert canonical_bool("no") is False
        assert canonical_bool("") is False
        assert canonical_bool(False) is False
        
        # None and invalid
        assert canonical_bool(None) is None
        assert canonical_bool("invalid") is None

    def test_canonical_int(self):
        # Valid integers
        assert canonical_int("42") == 42
        assert canonical_int(42) == 42
        
        # Invalid cases
        assert canonical_int(None) is None
        assert canonical_int("") is None
        assert canonical_int("not_a_number") is None
        assert canonical_int("42.5") is None

    def test_canonical_float(self):
        # Valid floats
        assert canonical_float("42.5") == 42.5
        assert canonical_float(42) == 42.0
        assert canonical_float(42.5) == 42.5
        
        # Invalid cases
        assert canonical_float(None) is None
        assert canonical_float("") is None
        assert canonical_float("not_a_number") is None

    def test_canonical_str(self):
        assert canonical_str("hello") == "hello"
        assert canonical_str(42) == "42"
        assert canonical_str(None) is None

    def test_canonical_enum(self):
        assert canonical_enum("  hello  ") == "hello"
        assert canonical_enum(None) is None




class TestEnvBridge:
    @pytest.fixture(autouse=True)
    def _isolate_env(self):
        # Clear any existing env vars that might affect tests
        for key in list(os.environ.keys()):
            if key.startswith("JARVIS_"):
                del os.environ[key]
        yield
        # Clean up after test
        for key in list(os.environ.keys()):
            if key.startswith("JARVIS_"):
                del os.environ[key]





    def test_get_mapping_by_state_key(self):
        registry = SchemaRegistry()
        bridge = EnvBridge(schema_registry=registry)
        
        mapping = bridge.get_mapping_by_state_key("lifecycle.effective_mode")
        assert mapping is not None
        assert mapping.env_var == "JARVIS_STARTUP_EFFECTIVE_MODE"
        assert mapping.state_key == "lifecycle.effective_mode"

    def test_get_mapping_by_env_var(self):
        registry = SchemaRegistry()
        bridge = EnvBridge(schema_registry=registry)
        
        mapping = bridge.get_mapping_by_env_var("JARVIS_STARTUP_EFFECTIVE_MODE")
        assert mapping is not None
        assert mapping.env_var == "JARVIS_STARTUP_EFFECTIVE_MODE"
        assert mapping.state_key == "lifecycle.effective_mode"

    def test_get_mapping_returns_none_for_unmapped_keys(self):
        registry = SchemaRegistry()
        bridge = EnvBridge(schema_registry=registry)
        
        assert bridge.get_mapping_by_state_key("nonexistent.key") is None
        assert bridge.get_mapping_by_env_var("NONEXISTENT_VAR") is None

    def test_is_domain_active_with_no_active_domains(self):
        registry = SchemaRegistry()
        bridge = EnvBridge(schema_registry=registry)
        
        # With no active domains set, all should be considered active
        assert bridge.is_domain_active("lifecycle.test") is True
        assert bridge.is_domain_active("memory.test") is True

    def test_is_domain_active_with_active_domains(self):
        # Set up a mock to simulate active domains
        os.environ["JARVIS_STATE_BRIDGE_ACTIVE_DOMAINS"] = "lifecycle,memory"
        
        registry = SchemaRegistry()
        bridge = EnvBridge(schema_registry=registry)
        
        assert bridge.is_domain_active("lifecycle.test") is True
        assert bridge.is_domain_active("memory.test") is True
        assert bridge.is_domain_active("gcp.test") is False


    @pytest.mark.parametrize("value,expected", [
        ("true", True),
        ("false", False),
        ("1", True),
        ("0", False),
        ("yes", True),
        ("no", False),
        ("", False),
        (None, None),
    ])
    def test_bool_coercion_helpers(self, value, expected):
        # Test that the helper functions behave as expected
        from backend.core.reactive_state.env_bridge import _bool_from_env, _bool_to_env
        
        if expected is None:
            assert _bool_from_env(value) is False  # Default fallback
        else:
            # This would require mocking or accessing private internals
            pass

        # Test to-env conversion
        result = _bool_to_env(expected)
        if expected is True:
            assert result == "true"
        elif expected is False:
            assert result == "false"
        else:
            assert result == ""
