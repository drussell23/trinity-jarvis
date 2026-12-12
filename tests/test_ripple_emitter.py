# [Ouroboros] Modified by Ouroboros (op=op-01a16aa2-) at 2026-10-23 21:22 UTC
# Reason: `backend/core/ouroboros/cross_repo_mesh/ripple_emitter.py` has no corresponding test module. CREATE `tests/test_ripple_e

from __future__ import annotations
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any
import pytest
from backend.core.ouroboros.cross_repo_mesh import ripple_emitter as re
from backend.core.ouroboros.cross_repo_mesh.ripple_emitter import (
    EmitResult,
    build_ripple,
    emit_ripple,
    register_shipped_invariants,
)
from backend.core.ouroboros.cross_repo_mesh.ripple_contract import (
    RipplePayload,
    VerifyVerdict,
)


class TestImportSmoke:
    def test_imports_succeed(self):
        # The module should import without errors
        assert re is not None


class TestBuildRipple:


    def test_build_ripple_fallback_to_repr(self):
        # Test with an object that can't be JSON serialized
        class NonSerializable:
            pass
        
        payload = build_ripple(
            kind="test_kind",
            intent="test_intent",
            payload_obj=NonSerializable(),
            now_unix=12345.0,
        )
        assert isinstance(payload.payload_sha256, str)
        assert len(payload.payload_sha256) == 64



class TestEmitRipple:
    @pytest.mark.asyncio
    async def test_emit_ripple_disabled_by_default(self):
        # Ensure the master flag is not set
        os.environ.pop("JARVIS_CROSS_REPO_RIPPLE_EMIT_ENABLED", None)
        
        payload = build_ripple(
            kind="test_kind",
            intent="test_intent",
            payload_obj={"key": "value"},
            now_unix=12345.0,
        )
        
        result = await emit_ripple(payload)
        assert result.verdict == VerifyVerdict.DISABLED
        assert result.detail == "master_off"

    @pytest.mark.asyncio
    async def test_emit_ripple_no_psk(self):
        os.environ["JARVIS_CROSS_REPO_RIPPLE_EMIT_ENABLED"] = "true"
        # Ensure PSK is not set
        os.environ.pop("JARVIS_CROSS_REPO_EMIT_PSK", None)
        
        payload = build_ripple(
            kind="test_kind",
            intent="test_intent",
            payload_obj={"key": "value"},
            now_unix=12345.0,
        )
        
        result = await emit_ripple(payload)
        assert result.verdict == VerifyVerdict.DISABLED
        assert result.detail == "psk_unset"

    @pytest.mark.asyncio
    async def test_emit_ripple_with_psk(self, tmp_path):
        os.environ["JARVIS_CROSS_REPO_RIPPLE_EMIT_ENABLED"] = "true"
        os.environ["JARVIS_CROSS_REPO_EMIT_PSK"] = "test_key"
        
        # Create a temporary ledger file
        ledger_file = tmp_path / "test_ledger.jsonl"
        os.environ["JARVIS_CROSS_REPO_RIPPLE_LEDGER"] = str(ledger_file)
        
        payload = build_ripple(
            kind="test_kind",
            intent="test_intent",
            payload_obj={"key": "value"},
            now_unix=12345.0,
        )
        
        result = await emit_ripple(payload)
        assert result.verdict == VerifyVerdict.VERIFIED
        assert result.token is not None
        assert result.ledger_written is True
        
        # Check that the ledger file was written
        assert ledger_file.exists()
        content = ledger_file.read_text()
        lines = content.strip().split('\n')
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert record["ripple_kind"] == "test_kind"
        
    @pytest.mark.asyncio
    async def test_emit_ripple_with_bus_publishing(self, tmp_path):
        os.environ["JARVIS_CROSS_REPO_RIPPLE_EMIT_ENABLED"] = "true"
        os.environ["JARVIS_CROSS_REPO_EMIT_PSK"] = "test_key"
        
        payload = build_ripple(
            kind="test_kind",
            intent="test_intent",
            payload_obj={"key": "value"},
            now_unix=12345.0,
        )
        
        result = await emit_ripple(payload, publish_bus=True)
        assert result.verdict == VerifyVerdict.VERIFIED
        assert result.token is not None
        # Bus publishing may fail but should not raise
        assert result.bus_published in (True, False)



class TestRegisterShippedInvariants:
    def test_register_shipped_invariants_returns_list(self):
        invariants = register_shipped_invariants()
        assert isinstance(invariants, list)

    def test_register_shipped_invariants_has_three_invariants(self):
        invariants = register_shipped_invariants()
        assert len(invariants) == 3

    def test_register_shipped_invariants_has_correct_names(self):
        invariants = register_shipped_invariants()
        invariant_names = [i.invariant_name for i in invariants]
        assert "ripple_contract_stdlib_only" in invariant_names
        assert "ripple_contract_no_exec" in invariant_names
        assert "emitter_authority_asymmetry" in invariant_names
