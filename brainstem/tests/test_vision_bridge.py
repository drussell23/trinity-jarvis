import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from brainstem.vision_bridge import VisionBridge


def test_vision_bridge_starts_inactive():
    assert not VisionBridge().is_active


@pytest.mark.asyncio
async def test_activate_sets_active():
    bridge = VisionBridge()
    with patch("brainstem.vision_bridge.VisionBridge._start_pipeline", new_callable=AsyncMock) as mock_start:
        mock_start.return_value = True
        await bridge.activate()
        assert bridge.is_active
        mock_start.assert_awaited_once()


def test_a_goal_goes_to_the_one_vision_loop_and_comes_back_counted(monkeypatch):
    from backend.vision import lean_loop
    asked = []

    class Loop:
        async def run(self, goal):
            asked.append(goal)
            return {"success": False, "result": "loop_stagnated: the screen stayed the same",
                    "action_log": [{"result": "success", "modality": "ax_press"},
                                   {"result": "error: x", "modality": "pointer"}]}
    monkeypatch.setattr(lean_loop.LeanVisionLoop, "get_instance", classmethod(lambda cls: Loop()))
    bridge = VisionBridge()
    bridge._active = True
    out = asyncio.run(bridge.execute_goal("open Notes", screenshot_b64="ignored"))
    assert asked == ["open Notes"]
    assert (out["steps_completed"], out["steps_total"]) == (1, 2)
    assert out["layers_used"] == {"ax_press": 1, "pointer": 1}
    assert out["error"].startswith("loop_stagnated")
