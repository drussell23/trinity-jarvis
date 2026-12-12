# [Ouroboros] Modified by Ouroboros (op=op-01a16302-) at 2026-10-22 09:50 UTC
# Reason: `backend/core/progressive_readiness.py` has no corresponding test module. CREATE `tests/test_progressive_readiness.py` c

from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass
from typing import Any, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.core.progressive_readiness import (
    ReadinessTier,
    DAGNode,
    ProgressiveReadiness,
    get_readiness,
)

class TestProgressiveReadinessImport:
    def test_import_smoke(self):
        """Ensure the module can be imported without errors."""
        # This test ensures no syntax or import errors in the module
        assert get_readiness() is not None


class TestProgressiveReadiness:
    @pytest.mark.asyncio
    async def test_initial_state(self):
        """Test that a new instance starts in BOOTING tier with empty nodes."""
        readiness = ProgressiveReadiness()
        assert readiness.tier == ReadinessTier.BOOTING
        assert readiness.is_local_ready is False
        assert readiness.is_full_ready is False
        assert readiness.is_fully_operational is False
        assert readiness._nodes == {}
        assert readiness._tier_timestamps == {}
        assert readiness._listeners == []

    @pytest.mark.asyncio
    async def test_mark_running(self):
        """Test marking a node as running updates its status and timestamp."""
        readiness = ProgressiveReadiness()
        readiness.mark_running("backend", detail="starting backend")
        
        assert "backend" in readiness._nodes
        node = readiness._nodes["backend"]
        assert node.status == "running"
        assert node.started_at > 0
        assert node.detail == "starting backend"

    @pytest.mark.asyncio
    async def test_mark_resolved(self):
        """Test marking a node as resolved updates its status and triggers tier advancement."""
        readiness = ProgressiveReadiness()
        
        # Mark a node as running then resolved
        readiness.mark_running("backend")
        await readiness.mark_resolved("backend", detail="backend ready")
        
        assert "backend" in readiness._nodes
        node = readiness._nodes["backend"]
        assert node.status == "resolved"
        assert node.resolved_at > 0
        assert node.detail == "backend ready"

    @pytest.mark.asyncio
    async def test_mark_failed(self):
        """Test marking a node as failed updates its status and error."""
        readiness = ProgressiveReadiness()
        
        await readiness.mark_failed("backend", error="connection timeout")
        
        assert "backend" in readiness._nodes
        node = readiness._nodes["backend"]
        assert node.status == "failed"
        assert node.resolved_at > 0
        assert node.error == "connection timeout"

    @pytest.mark.asyncio
    async def test_mark_skipped(self):
        """Test marking a node as skipped updates its status."""
        readiness = ProgressiveReadiness()
        
        readiness.mark_skipped("backend", reason="not needed")
        
        assert "backend" in readiness._nodes
        node = readiness._nodes["backend"]
        assert node.status == "skipped"
        assert node.resolved_at > 0
        assert node.detail == "not needed"

    @pytest.mark.asyncio
    async def test_is_settled(self):
        """Test that is_settled returns True for resolved, failed or skipped nodes."""
        readiness = ProgressiveReadiness()
        
        # Test pending node
        assert readiness.is_settled("backend") is False
        
        # Test resolved node
        readiness.mark_running("backend")
        await readiness.mark_resolved("backend")
        assert readiness.is_settled("backend") is True
        
        # Test failed node
        readiness.mark_running("resources")
        await readiness.mark_failed("resources", error="failed")
        assert readiness.is_settled("resources") is True
        
        # Test skipped node
        readiness.mark_skipped("intelligence")
        assert readiness.is_settled("intelligence") is True

    @pytest.mark.asyncio
    async def test_tier_advancement(self):
        """Test that tier advances when all required nodes are resolved."""
        readiness = ProgressiveReadiness()
        
        # Mark all required nodes for ACTIVE_LOCAL as resolved
        readiness.mark_running("clean_slate")
        await readiness.mark_resolved("clean_slate")
        
        readiness.mark_running("backend")
        await readiness.mark_resolved("backend")
        
        readiness.mark_running("intelligence")
        await readiness.mark_resolved("intelligence")
        
        assert readiness.tier == ReadinessTier.ACTIVE_LOCAL
        assert readiness.is_local_ready is True
        assert readiness.is_full_ready is False
        assert readiness.is_fully_operational is False

    @pytest.mark.asyncio
    async def test_tier_advancement_with_failed_nodes(self):
        """Test that tier advances even if some required nodes failed."""
        readiness = ProgressiveReadiness()
        
        # Mark all required nodes for ACTIVE_LOCAL as resolved or failed
        readiness.mark_running("clean_slate")
        await readiness.mark_resolved("clean_slate")
        
        readiness.mark_running("backend")
        await readiness.mark_resolved("backend")
        
        readiness.mark_running("intelligence")
        await readiness.mark_failed("intelligence", error="failed")
        
        assert readiness.tier == ReadinessTier.ACTIVE_LOCAL
        assert readiness.is_local_ready is True


    @pytest.mark.asyncio
    async def test_tier_advancement_to_full(self):
        """Test that tier advances to ACTIVE_FULL when all required nodes are resolved."""
        readiness = ProgressiveReadiness()
        
        # Mark all required nodes for ACTIVE_FULL as resolved
        readiness.mark_running("clean_slate")
        await readiness.mark_resolved("clean_slate")
        
        readiness.mark_running("backend")
        await readiness.mark_resolved("backend")
        
        readiness.mark_running("intelligence")
        await readiness.mark_resolved("intelligence")
        
        readiness.mark_running("trinity")
        await readiness.mark_resolved("trinity")
        
        assert readiness.tier == ReadinessTier.ACTIVE_FULL
        assert readiness.is_local_ready is True
        assert readiness.is_full_ready is True
        assert readiness.is_fully_operational is False

    @pytest.mark.asyncio
    async def test_tier_advancement_to_fully_operational(self):
        """Test that tier advances to FULLY_OPERATIONAL when all required nodes are resolved."""
        readiness = ProgressiveReadiness()
        
        # Mark all required nodes for FULLY_OPERATIONAL as resolved
        readiness.mark_running("clean_slate")
        await readiness.mark_resolved("clean_slate")
        
        readiness.mark_running("backend")
        await readiness.mark_resolved("backend")
        
        readiness.mark_running("intelligence")
        await readiness.mark_resolved("intelligence")
        
        readiness.mark_running("trinity")
        await readiness.mark_resolved("trinity")
        
        readiness.mark_running("governance")
        await readiness.mark_resolved("governance")
        
        assert readiness.tier == ReadinessTier.FULLY_OPERATIONAL
        assert readiness.is_local_ready is True
        assert readiness.is_full_ready is True
        assert readiness.is_fully_operational is True


    @pytest.mark.asyncio
    async def test_snapshot(self):
        """Test that snapshot returns correct state information."""
        readiness = ProgressiveReadiness()
        
        readiness.mark_running("backend")
        await readiness.mark_resolved("backend", detail="ready")
        
        snapshot = readiness.snapshot()
        assert "tier" in snapshot
        assert "tier_value" in snapshot
        assert "elapsed_s" in snapshot
        assert "nodes" in snapshot
        assert "pending" in snapshot
        assert "resolved" in snapshot
        
        assert "backend" in snapshot["nodes"]
        assert snapshot["nodes"]["backend"]["status"] == "resolved"
        assert snapshot["nodes"]["backend"]["detail"] == "ready"


    @pytest.mark.asyncio
    async def test_get_readiness_singleton(self):
        """Test that get_readiness returns the same instance."""
        instance1 = get_readiness()
        instance2 = get_readiness()
        assert instance1 is instance2

    @pytest.mark.asyncio
    async def test_on_tier_change(self):
        """Test that on_tier_change registers listeners correctly."""
        readiness = ProgressiveReadiness()
        
        def dummy_listener(old, new):
            pass
        
        readiness.on_tier_change(dummy_listener)
        assert len(readiness._listeners) == 1
        assert readiness._listeners[0] is dummy_listener

    @pytest.mark.asyncio
    async def test_set_ws_broadcast(self):
        """Test that set_ws_broadcast sets the broadcast function."""
        readiness = ProgressiveReadiness()
        
        def dummy_broadcast():
            pass
        
        readiness.set_ws_broadcast(dummy_broadcast)
        assert readiness._ws_broadcast is dummy_broadcast
