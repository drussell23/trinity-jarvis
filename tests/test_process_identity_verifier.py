# [Ouroboros] Modified by Ouroboros (op=op-01a16921-) at 2026-10-23 14:21 UTC
# Reason: `backend/core/process_identity_verifier.py` has no corresponding test module. CREATE `tests/test_process_identity_verifi

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.process_identity_verifier import (
    ComponentType,
    ProcessVerificationResult,
    ProcessFingerprint,
    VerificationResult,
    ComponentPatternMatcher,
    ProcessIdentityVerifier,
    get_process_identity_verifier,
    verify_port_owner,
)


class TestComponentPatternMatcher:
    def test_match_external_process(self):
        # Test matching external process (should return EXTERNAL type)
        matcher = ComponentPatternMatcher()
        fingerprint = ProcessFingerprint(
            pid=1234,
            name="some_process",
            cmdline="some_cmdline",
            exe_path="/usr/bin/some_process",
            ports_listening=[],
        )
        
        component_type, confidence, reasons = matcher.match(fingerprint)
        assert component_type == ComponentType.EXTERNAL
        assert confidence == 0.0
        assert reasons == []

    def test_match_jarvis_body(self):
        # Test matching JARVIS body component
        matcher = ComponentPatternMatcher()
        fingerprint = ProcessFingerprint(
            pid=1234,
            name="python",
            cmdline="backend.main",
            exe_path="/usr/bin/python",
            ports_listening=[8010],
        )
        
        component_type, confidence, reasons = matcher.match(fingerprint)
        assert component_type == ComponentType.JARVIS_BODY
        assert confidence > 0.0
        assert "cmdline_match:backend.main" in reasons

    def test_match_system_process(self):
        # Test matching system process (should return EXTERNAL type)
        matcher = ComponentPatternMatcher()
        fingerprint = ProcessFingerprint(
            pid=1,
            name="launchd",
            cmdline="",
            exe_path="/sbin/launchd",
            ports_listening=[],
        )
        
        component_type, confidence, reasons = matcher.match(fingerprint)
        assert component_type == ComponentType.EXTERNAL
        assert "system_process" in reasons

    def test_match_generic_jarvis(self):
        # Test matching generic JARVIS indicators
        matcher = ComponentPatternMatcher()
        fingerprint = ProcessFingerprint(
            pid=1234,
            name="python",
            cmdline="jarvis something here",
            exe_path="/usr/bin/python",
            ports_listening=[],
            env_hints={"JARVIS_VAR": "value"}
        )
        
        component_type, confidence, reasons = matcher.match(fingerprint)
        assert component_type == ComponentType.UNKNOWN_JARVIS
        assert "generic_jarvis:jarvis" in reasons
        assert "env_hint:JARVIS_VAR" in reasons


class TestProcessIdentityVerifier:
    async def test_verify_port_owner_no_process(self):
        # Test verify_port_owner when no process is found on port
        verifier = ProcessIdentityVerifier()
        
        with patch.object(verifier, '_get_pid_on_port', return_value=None):
            result = await verifier.verify_port_owner(8010)
            
        assert result.result == ProcessVerificationResult.PROCESS_GONE
        assert result.is_adoptable is False
        assert result.should_use_fallback is False

    async def test_verify_port_owner_permission_denied(self):
        # Test verify_port_owner when permission denied to inspect process
        verifier = ProcessIdentityVerifier()
        
        with patch.object(verifier, '_get_pid_on_port', return_value=1234):
            with patch.object(verifier, '_get_fingerprint', return_value=None):
                result = await verifier.verify_port_owner(8010)
                
        assert result.result == ProcessVerificationResult.PERMISSION_DENIED
        assert result.is_adoptable is False
        assert result.should_use_fallback is True
        assert "Cannot inspect PID 1234" in result.error

    async def test_verify_port_owner_healthy_jarvis(self):
        # Test verify_port_owner with healthy JARVIS component
        verifier = ProcessIdentityVerifier()
        
        fingerprint = ProcessFingerprint(
            pid=1234,
            name="python",
            cmdline="backend.main",
            exe_path="/usr/bin/python",
            ports_listening=[8010],
            component_type=ComponentType.JARVIS_BODY,
            confidence=0.9
        )
        
        with patch.object(verifier, '_get_pid_on_port', return_value=1234):
            with patch.object(verifier, '_get_fingerprint', return_value=fingerprint):
                with patch.object(verifier, '_determine_result', return_value=VerificationResult(
                    result=ProcessVerificationResult.JARVIS_HEALTHY,
                    is_adoptable=True,
                    should_use_fallback=False
                )):
                    result = await verifier.verify_port_owner(8010)
                    
        assert result.result == ProcessVerificationResult.JARVIS_HEALTHY
        assert result.is_adoptable is True
        assert result.should_use_fallback is False

    async def test_verify_port_owner_external_process(self):
        # Test verify_port_owner with external process
        verifier = ProcessIdentityVerifier()
        
        fingerprint = ProcessFingerprint(
            pid=1234,
            name="some_process",
            cmdline="some_cmdline",
            exe_path="/usr/bin/some_process",
            ports_listening=[8010],
            component_type=ComponentType.EXTERNAL,
            confidence=0.1
        )
        
        with patch.object(verifier, '_get_pid_on_port', return_value=1234):
            with patch.object(verifier, '_get_fingerprint', return_value=fingerprint):
                with patch.object(verifier, '_determine_result', return_value=VerificationResult(
                    result=ProcessVerificationResult.EXTERNAL_PROCESS,
                    is_adoptable=False,
                    should_use_fallback=True
                )):
                    result = await verifier.verify_port_owner(8010)
                    
        assert result.result == ProcessVerificationResult.EXTERNAL_PROCESS
        assert result.is_adoptable is False
        assert result.should_use_fallback is True


class TestGlobalFunctions:
    async def test_get_process_identity_verifier(self):
        # Test global function get_process_identity_verifier
        verifier = await get_process_identity_verifier()
        assert isinstance(verifier, ProcessIdentityVerifier)

    async def test_verify_port_owner_convenience_function(self):
        # Test convenience function verify_port_owner
        with patch("backend.core.process_identity_verifier.get_process_identity_verifier") as mock_get_verifier:
            mock_verifier = AsyncMock()
            mock_verifier.verify_port_owner = AsyncMock(return_value=VerificationResult(
                result=ProcessVerificationResult.PROCESS_GONE,
                is_adoptable=False,
                should_use_fallback=False
            ))
            mock_get_verifier.return_value = mock_verifier
            
            result = await verify_port_owner(8010)
            
        assert result.result == ProcessVerificationResult.PROCESS_GONE
        mock_verifier.verify_port_owner.assert_called_once_with(8010, None)
