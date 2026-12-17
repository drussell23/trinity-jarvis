"""Screen analysis has a vision lane on a local-first host (2026-10-19).

With paid lanes switched off (JARVIS_PAID_LANES_ENABLED=false) the vision
handler still demanded an Anthropic key, and once VisionCortex ran on Windows
it raised that ValueError -- with a traceback -- every ~8 s. The local vision
model J-Prime serves (vision/local_vision_client) was already configured and
never asked. Now the lane is chosen by the paid-lane authority: Claude where
allowed and held, otherwise the local model, otherwise a stated condition.
"""
from __future__ import annotations

import asyncio
import logging
import types

import pytest

from tests.support.vision_brain_policy import vision_on_the_mind  # noqa: F401 -- the fixture

#: These test J-Prime's path: the brain the policy names for looks is pinned to it.
pytestmark = pytest.mark.usefixtures("vision_on_the_mind")

from backend.vision import local_vision_client as lvc


# --------------------------------------- the local client serves the contract
def _client(monkeypatch, answer):
    client = lvc.LocalVisionClient(base_url="http://jprime/v1", model="vision-model")
    sent = []

    async def chat(messages, *, max_tokens=300, temperature=0.1, priority=None, role=None):
        sent.append(messages)
        return answer

    monkeypatch.setattr(client, "chat", chat)
    monkeypatch.setattr(client, "image_part", lambda image: {"type": "image_url", "image": image})
    return client, sent


def test_one_image_is_answered_in_the_analyzer_shape(monkeypatch):
    client, _ = _client(monkeypatch, lvc.VisionAnswer(ok=True, text="A terminal.", model="vision-model",
                                                      latency_ms=12.3))
    result = asyncio.run(client.analyze_image_with_prompt("png", "what is open?"))
    assert result == {"content": "A terminal.", "success": True, "model": "vision-model",
                      "latency_ms": 12}


def test_several_images_are_introduced_by_their_labels(monkeypatch):
    client, sent = _client(monkeypatch, lvc.VisionAnswer(ok=True, text="Two desktops.", model="m"))
    asyncio.run(client.analyze_multiple_images_with_prompt(
        [{"image": "a", "label": "Desktop 1"}, {"image": "b", "label": "Desktop 2"}], "compare"))
    content = sent[0][0]["content"]
    assert [c.get("text") or c.get("image") for c in content] == [
        "Desktop 1:", "a", "Desktop 2:", "b", "compare"]


@pytest.mark.parametrize("error", ["http_503: busy", "empty_answer", "reasoning_only"])
def test_a_failed_answer_raises_so_the_circuit_breaker_counts_it(monkeypatch, error):
    client, _ = _client(monkeypatch, lvc.VisionAnswer(ok=False, error=error, model="vision-model"))
    with pytest.raises(lvc.VisionUnavailable) as caught:
        asyncio.run(client.analyze_image_with_prompt("png", "x"))
    assert caught.value.reason == error


def test_a_disabled_client_is_unavailable_not_empty(monkeypatch):
    monkeypatch.setenv("JARVIS_LOCAL_VISION_ENABLED", "false")
    client = lvc.LocalVisionClient(base_url="http://jprime/v1", model="vision-model")
    with pytest.raises(lvc.VisionUnavailable):
        asyncio.run(client.analyze_multiple_images_with_prompt([{"image": "a"}], "x"))


# -------------------------------------------------- the handler picks the lane
@pytest.fixture
def vch(monkeypatch):
    vch = pytest.importorskip("backend.api.vision_command_handler")

    class _Intel:
        def __init__(self, client, enable_multi_space=True):
            self.client = client

    monkeypatch.setattr(vch, "PureVisionIntelligence", _Intel)
    monkeypatch.setattr(vch, "ProactiveIntelligence", lambda intel: None)
    monkeypatch.setattr(vch, "WorkflowIntelligence", lambda intel: None)
    return vch


def _handler(vch):
    h = object.__new__(vch.VisionCommandHandler)
    h.intelligence = None
    h.enhanced_system = None
    h.classifier = types.SimpleNamespace(claude="untouched")
    h.smart_router = None
    return h


def _verdict(allowed, reason="paid lanes switched off"):
    return types.SimpleNamespace(allowed=allowed, reason=reason)


def test_paid_lanes_off_means_the_local_model(monkeypatch, vch):
    local = lvc.LocalVisionClient(base_url="http://jprime/v1", model="vision-model")
    monkeypatch.setattr(vch, "_claude_lane_verdict", lambda: _verdict(False))
    monkeypatch.setattr(lvc, "get_local_vision_client", lambda: local)
    monkeypatch.delenv("JARVIS_LOCAL_VISION_ENABLED", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "s" "k-ant-present-but-not-allowed")
    h = _handler(vch)
    asyncio.run(h.initialize_intelligence())
    assert h.intelligence.client is local
    assert h.classifier.claude == "untouched"       # the text classifier never gets the vision model


def test_no_lane_at_all_is_a_stated_condition(monkeypatch, vch):
    local = lvc.LocalVisionClient(base_url="http://jprime/v1", model="")
    monkeypatch.setattr(lvc, "_mind_declared", lambda: False)      # no Mind to ask either
    monkeypatch.setattr(vch, "_claude_lane_verdict", lambda: _verdict(False))
    monkeypatch.setattr(lvc, "get_local_vision_client", lambda: local)
    h = _handler(vch)
    with pytest.raises(vch.VisionLaneUnavailable) as caught:
        asyncio.run(h.initialize_intelligence())
    assert caught.value.claude_reason == "paid lanes switched off"
    assert "JARVIS_VISION_MODEL_NAME" in caught.value.local_reason


def test_claude_allowed_without_a_key_falls_to_the_local_model(monkeypatch, vch):
    local = lvc.LocalVisionClient(base_url="http://jprime/v1", model="vision-model")
    monkeypatch.setattr(vch, "_claude_lane_verdict", lambda: _verdict(True, "allowed"))
    monkeypatch.setattr(lvc, "get_local_vision_client", lambda: local)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    import sys
    monkeypatch.setitem(sys.modules, "core.secret_manager",
                        types.SimpleNamespace(get_anthropic_key=lambda: None))
    h = _handler(vch)
    asyncio.run(h.initialize_intelligence())
    assert h.intelligence.client is local


def test_unavailability_is_reported_once_while_it_lasts(monkeypatch, vch, caplog):
    h = _handler(vch)
    err = vch.VisionLaneUnavailable("paid lanes switched off", "JARVIS_VISION_MODEL_NAME is not set")
    with caplog.at_level(logging.WARNING, logger=vch.logger.name):
        for _ in range(5):
            answer = h._vision_lane_unavailable(err, "what is on my screen?")
    assert answer["handled"] is True and answer["error"] == "vision_lane_unavailable"
    assert len([r for r in caplog.records if "Screen analysis unavailable" in r.getMessage()]) == 1


def test_the_paid_lane_authority_decides_before_any_key_is_looked_up():
    from pathlib import Path
    src = Path("backend/api/vision_command_handler.py").read_text(encoding="utf-8")
    start = src.index("    async def initialize_intelligence(")
    body = src[start:src.index("get_anthropic_key", start)]
    assert "claude_verdict = _claude_lane_verdict()" in body
    assert "No Anthropic API key found" not in src
    assert "using mock responses" not in src
