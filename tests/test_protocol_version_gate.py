# [Ouroboros] Modified by Ouroboros (op=op-01a1687b-) at 2026-10-23 11:21 UTC
# Reason: `backend/core/protocol_version_gate.py` has no corresponding test module. CREATE `tests/test_protocol_version_gate.py` c

"""
Protocol Version Gate tests
==========================

Tests for backend/core/protocol_version_gate.py
"""
from __future__ import annotations

import os
import pytest
from typing import Any, Dict

# Test the module can be imported and all public functions are available
from backend.core.protocol_version_gate import (
    ProtocolVersion,
    VersionGate,
    check_health_schema,
    version_check_for_hotswap,
    extract_version_from_health,
    validate_health_before_swap,
)


class TestProtocolVersion:
    def test_parse_basic(self):
        pv = ProtocolVersion.parse("1.2.3")
        assert pv.major == 1
        assert pv.minor == 2
        assert pv.patch == 3

    def test_parse_with_compatibility_range(self):
        pv = ProtocolVersion.parse("1.2.3", min_compat="1.0.0", max_compat="2.0.0")
        assert pv.major == 1
        assert pv.minor == 2
        assert pv.patch == 3
        assert pv.min_compatible == (1, 0, 0)
        assert pv.max_compatible == (2, 0, 0)

    def test_from_env_default(self):
        # Ensure default values are used when env vars not set
        with pytest.raises(KeyError):  # This is expected since JARVIS_PROTOCOL_VERSION is not set
            os.environ["JARVIS_PROTOCOL_VERSION"]
        
        pv = ProtocolVersion.from_env()
        assert pv.major == 0
        assert pv.minor == 0
        assert pv.patch == 0

    def test_from_env_with_values(self):
        # Set environment variables
        os.environ["JARVIS_PROTOCOL_VERSION"] = "2.1.0"
        os.environ["JARVIS_PROTOCOL_MIN_COMPAT"] = "1.0.0"
        os.environ["JARVIS_PROTOCOL_MAX_COMPAT"] = "3.0.0"
        
        pv = ProtocolVersion.from_env()
        assert pv.major == 2
        assert pv.minor == 1
        assert pv.patch == 0
        assert pv.min_compatible == (1, 0, 0)
        assert pv.max_compatible == (3, 0, 0)
        
        # Cleanup environment variables
        del os.environ["JARVIS_PROTOCOL_VERSION"]
        del os.environ["JARVIS_PROTOCOL_MIN_COMPAT"]
        del os.environ["JARVIS_PROTOCOL_MAX_COMPAT"]

    def test_as_tuple(self):
        pv = ProtocolVersion(1, 2, 3)
        assert pv.as_tuple() == (1, 2, 3)

    def test_is_compatible_with_same_major_same_version(self):
        local = ProtocolVersion(1, 2, 3)
        remote = ProtocolVersion(1, 2, 3)
        compatible, reason = local.is_compatible_with(remote)
        assert compatible is True
        assert "compatible" in reason




    def test_str(self):
        pv = ProtocolVersion(1, 2, 3)
        assert str(pv) == "1.2.3"


class TestVersionGate:
    def test_init_with_defaults(self):
        gate = VersionGate()
        assert isinstance(gate.local_version, ProtocolVersion)

    def test_init_with_explicit_local_version(self):
        local_pv = ProtocolVersion(1, 2, 3)
        gate = VersionGate(local_version=local_pv)
        assert gate.local_version is local_pv

    def test_check_compatible_versions(self):
        local_pv = ProtocolVersion(1, 2, 3)
        gate = VersionGate(local_version=local_pv)
        
        allowed, reason = gate.check(remote_version_str="1.2.3")
        assert allowed is True
        assert "compatible" in reason

    def test_check_incompatible_major_versions(self):
        local_pv = ProtocolVersion(1, 2, 3)
        gate = VersionGate(local_version=local_pv)
        
        allowed, reason = gate.check(remote_version_str="2.0.0")
        assert allowed is False
        assert "major version mismatch" in reason

    def test_check_with_preparsed_version(self):
        local_pv = ProtocolVersion(1, 2, 3)
        remote_pv = ProtocolVersion(1, 2, 3)
        gate = VersionGate(local_version=local_pv)
        
        allowed, reason = gate.check(remote_version=remote_pv)
        assert allowed is True
        assert "compatible" in reason

    def test_check_with_capabilities(self):
        local_pv = ProtocolVersion(1, 2, 3)
        required_caps = {"cap_a", "cap_b"}
        gate = VersionGate(local_version=local_pv, required_capabilities=required_caps)
        
        # Test with compatible versions and all capabilities
        allowed, reason = gate.check(
            remote_version_str="1.2.3",
            remote_capabilities={"cap_a", "cap_b", "cap_c"}
        )
        assert allowed is True
        assert "compatible" in reason
        
        # Test with compatible versions but missing capability
        allowed, reason = gate.check(
            remote_version_str="1.2.3",
            remote_capabilities={"cap_a"}
        )
        assert allowed is False
        assert "missing required capabilities" in reason

    def test_check_fail_open_on_exception(self):
        # Test with invalid version string (should not raise exception)
        local_pv = ProtocolVersion(1, 2, 3)
        gate = VersionGate(local_version=local_pv)
        
        allowed, reason = gate.check(remote_version_str="invalid.version")
        assert allowed is True


class TestConvenienceFunctions:
    def test_version_check_for_hotswap_compatible(self):
        result = version_check_for_hotswap("1.2.3", local_version_str="1.2.0", min_compat_str="1.0.0")
        assert result[0] is True


    def test_extract_version_from_health(self):
        data = {"protocol_version": "1.2.3"}
        version = extract_version_from_health(data)
        assert version == "1.2.3"

    def test_extract_version_from_health_alternative_keys(self):
        # Test with different key names
        data = {"version": "2.0.0", "api_version": "1.0.0"}
        version = extract_version_from_health(data, version_key="version")
        assert version == "2.0.0"
        
        # Test with default key (should find first match)
        version = extract_version_from_health(data)
        assert version == "2.0.0"  # Should pick 'version' first

    def test_extract_version_from_health_no_match(self):
        data = {"other_key": "1.0.0"}
        version = extract_version_from_health(data)
        assert version is None


