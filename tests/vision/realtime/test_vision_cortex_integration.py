"""Integration smoke test: VisionCortex starts with real subsystems.

(It also wired itself to a realtime VisionActionLoop's frame pipeline and
knowledge fabric. Nothing ever started that loop, and it is gone; where the
host has native capture the cortex reads the main display's one stream.)
"""
from __future__ import annotations

import pytest

from backend.vision.realtime.vision_cortex import VisionCortex


@pytest.fixture(autouse=True)
def clean_singletons():
    """Guarantee isolated singleton state for every test."""
    VisionCortex.set_instance(None)
    yield
    VisionCortex.set_instance(None)


@pytest.mark.asyncio
async def test_graceful_degradation_without_a_frame_pipeline():
    """VisionCortex starts cleanly and a perception cycle is a no-op when no
    frame pipeline is available."""
    cortex = VisionCortex()
    await cortex._discover_subsystems()

    # No Ferrari Engine -- frame_pipeline must be None
    assert cortex._frame_pipeline is None

    # Perception cycle must be a silent no-op, not raise
    await cortex._run_one_perception_cycle()


def test_the_cortex_asks_no_vision_action_loop():
    import inspect

    from backend.vision.realtime import vision_cortex

    code = inspect.getsource(vision_cortex).replace(vision_cortex.VisionCortex._discover_subsystems.__doc__ or "", "")
    assert "vision_action_loop import" not in code and "knowledge_fabric" not in code
