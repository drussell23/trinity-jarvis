# [Ouroboros] Modified by Ouroboros (op=op-01a16a1c-) at 2026-10-23 18:55 UTC
# Reason: `backend/core/ouroboros/cli/jarvis_thin.py` has no corresponding test module. CREATE `tests/test_jarvis_thin.py` contain

from __future__ import annotations
import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch

class _FakeCockpitAttachClient:
    def __init__(self):
        self.connected = True
        self.on_hydration = None
        self.on_audio_state = None

    async def connect(self):
        return True

    async def close(self):
        pass

class _FakeAudioStateClient:
    def __init__(self):
        self.on_handshake = None

    async def connect(self):
        return True

    async def close(self):
        pass

def test_import_smoke() -> None:
    """Ensure the module imports correctly and exposes expected symbols."""
    from backend.core.ouroboros.cli.jarvis_thin import (
        TopologyMap,
        main,
    )
    assert callable(main)
    assert TopologyMap is not None


def test_topology_map_on_thermal() -> None:
    """Test the on_thermal method handles various thermal states."""
    from backend.core.ouroboros.cli.jarvis_thin import TopologyMap
    topo = TopologyMap()
    
    # Test normal case
    topo.on_thermal("nominal")
    assert topo.state["thermal"] == "nominal"
    
    # Test case insensitivity
    topo.on_thermal("NOMINAL")
    assert topo.state["thermal"] == "nominal"
    
    # Test with None input
    topo.on_thermal(None)
    assert topo.state["thermal"] == "nominal"  # Should remain unchanged
    
    # Test empty string
    topo.on_thermal("")
    assert topo.state["thermal"] == "nominal"  # Should remain unchanged




def test_topology_map_on_audio_state() -> None:
    """Test the on_audio_state method handles various audio states."""
    from backend.core.ouroboros.cli.jarvis_thin import TopologyMap
    topo = TopologyMap()
    
    # Test normal case - SPEAKING
    topo.on_audio_state("SPEAKING")
    assert topo.state["audio"] == "SPEAKING"
    assert topo.state["lease_held"] is True
    
    # Test OFFLINE state
    topo.on_audio_state("OFFLINE")
    assert topo.state["audio"] == "OFFLINE"
    assert topo.state["lease_held"] is False
    
    # Test case insensitivity
    topo.on_audio_state("thinking")
    assert topo.state["audio"] == "THINKING"
    assert topo.state["lease_held"] is True
    
    # Test empty string
    topo.on_audio_state("")
    assert topo.state["audio"] == "THINKING"  # Should remain unchanged


def test_topology_map_on_audio_handshake() -> None:
    """Test the on_audio_handshake method handles various handshake messages."""
    from backend.core.ouroboros.cli.jarvis_thin import TopologyMap
    topo = TopologyMap()
    
    # Test normal case - lease held
    msg = {"lease": {"held": True}}
    topo.on_audio_handshake(msg)
    assert topo.state["lease_held"] is True
    
    # Test case where lease not held
    msg = {"lease": {"held": False}}
    topo.on_audio_handshake(msg)
    assert topo.state["lease_held"] is False
    
    # Test with missing keys
    msg = {"other": "data"}
    topo.on_audio_handshake(msg)
    assert topo.state["lease_held"] is False  # Should remain unchanged
    
    # Test with None message
    topo.on_audio_handshake(None)
    assert topo.state["lease_held"] is False  # Should remain unchanged



async def test_main_help() -> None:
    """Test that main function handles help correctly."""
    from backend.core.ouroboros.cli.jarvis_thin import main
    
    with patch("sys.argv", ["jarvis", "help"]):
        result = await asyncio.get_event_loop().run_in_executor(None, lambda: main())
        assert result == 0

