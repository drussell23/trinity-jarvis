"""Vision providers: the Mind first (it picks the model that sees and declares
its grid), Claude as the paid fallback the one authority allows -- and every
answer's positions in the CU screenshot's pixels, from the answering model's
own frame (2026-11-13: a Qwen3-VL answer on its 0-1000 grid read as pixels)."""
from __future__ import annotations

import asyncio
import base64
import io
from unittest.mock import AsyncMock, patch

from PIL import Image

from backend.vision import lean_loop
from backend.vision.lean_loop import LeanVisionLoop
from backend.vision.local_vision_client import LocalVisionClient, VisionAnswer

ANSWER = {"goal_achieved": False, "next_action": {"action": "wait"}}


def _think(allowed, mind=ANSWER, claude=ANSWER):
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    calls = []

    def rec(name, value):
        async def ask(*_a, **_k):
            calls.append(name)
            return value
        return ask

    loop._agentic_ask_mind = rec("mind", mind)
    loop._agentic_ask_claude = rec("claude", claude)
    with patch("backend.core.ouroboros.governance.paid_lanes.paid_lane_allowed",
               side_effect=lambda lane: lane in allowed):
        out = asyncio.run(loop._agentic_think("g", [("AAAA", "")], [], 1))
    return out, calls


def test_the_mind_leads():
    out, calls = _think({"claude"})
    assert calls == ["mind"] and out == ANSWER


def test_claude_is_the_paid_fallback():
    _, calls = _think({"claude"}, mind=None)
    assert calls == ["mind", "claude"]


def test_a_lane_the_authority_refuses_is_never_called():
    out, calls = _think(set(), mind=None)
    assert calls == ["mind"] and out is None


def test_claude_computer_use_runs_only_when_the_agentic_loop_could_not_start():
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    loop._loop_agentic = AsyncMock(return_value={"success": False, "result": "tried"})
    loop._loop_computer_use = AsyncMock(return_value={"success": True})
    with patch("backend.core.ouroboros.governance.paid_lanes.paid_lane_allowed", return_value=True):
        out = asyncio.run(loop._loop("g"))
    loop._loop_computer_use.assert_not_called()          # never re-acts after a real attempt
    assert out["result"] == "tried"


# -- coordinates -------------------------------------------------------------------
def _png(w, h) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (w, h)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _mind_answering(monkeypatch, text, grid, max_dim=None):
    client = LocalVisionClient(base_url="http://mind", model="jarvis-prime", max_dim=max_dim)
    sent = {}

    async def chat(messages, **_k):
        sent["messages"] = messages
        return VisionAnswer(ok=True, text=text, model="Qwen/Qwen3-VL", grid=grid)

    client.chat = chat
    monkeypatch.setattr("backend.vision.local_vision_client.get_local_vision_client", lambda: client)
    return sent


def test_a_mind_answer_on_its_grid_becomes_cu_pixels(monkeypatch):
    W, H = lean_loop._CU_DISPLAY_W, lean_loop._CU_DISPLAY_H
    _mind_answering(monkeypatch, '{"goal_achieved": false, "next_action": '
                                 '{"action": "left_click", "coordinate": [500, 978]}}', grid=1000)
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    content = [{"type": "image", "source": {"data": _png(W, H)}}, {"type": "text", "text": "go"}]
    out = asyncio.run(loop._agentic_ask_mind("system", content))
    assert out["next_action"]["coordinate"] == [round(0.5 * W), round(0.978 * H)]


def test_a_mind_answer_in_pixels_is_measured_against_the_image_it_was_sent(monkeypatch):
    W, H = lean_loop._CU_DISPLAY_W, lean_loop._CU_DISPLAY_H
    _mind_answering(monkeypatch, '{"next_action": {"action": "left_click", "coordinate": [320, 200]}}',
                    grid=None, max_dim=W // 2)                # the image is sent at half size
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    content = [{"type": "image", "source": {"data": _png(W, H)}}]
    out = asyncio.run(loop._agentic_ask_mind("system", content))
    assert out["next_action"]["coordinate"] == [round(320 / (W // 2) * W), round(200 / (H // 2) * H)]


def test_the_prompt_never_names_a_frame_the_model_does_not_use():
    prompt = LeanVisionLoop.__new__(LeanVisionLoop)._build_agentic_system_prompt()
    assert "pixel space" not in prompt and "0-1000" not in prompt
    assert "natively locate points" in prompt


def test_positions_past_the_edge_are_clamped_into_the_frame():
    W, H = lean_loop._CU_DISPLAY_W, lean_loop._CU_DISPLAY_H
    out = lean_loop._in_cu_frame({"next_action": {"coordinate": [1003, -4]}}, grid=1000, sent=(W, H))
    assert out["next_action"]["coordinate"] == [W - 1, 0]
