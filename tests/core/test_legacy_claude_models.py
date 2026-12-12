"""The legacy modules ask the policy file for their Claude model.

They used to name one in code (claude-3-haiku-20240307, claude-3-5-sonnet-20241022,
claude-sonnet-4-20250514, ...); Anthropic retires those and the request then
fails. Each now reads ``assistant_models`` through
``interactive_brain_router.claude_model_for`` / ``policy_model``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.core import interactive_brain_router as router
from backend.core.paid_prices import priced_models
from backend.core.voice_brain_lane import BrainFault, job_model
from tests.paid_egress import unpriced_model_ids

ROOT = Path(__file__).resolve().parents[2]

#: The modules this change moved onto the policy (all reachable from boot).
REPOINTED = (
    "backend/agi_os/jarvis_integration.py",
    "backend/autonomy/autonomous_agent.py",
    "backend/autonomy/hardware_control.py",
    "backend/chatbots/claude_chatbot.py",
    "backend/chatbots/claude_vision_chatbot.py",
    "backend/context_intelligence/automation/claude_streamer.py",
    "backend/context_intelligence/executors/document_writer.py",
    "backend/context_intelligence/executors/intelligent_narrator.py",
    "backend/context_intelligence/handlers/predictive_query_handler.py",
    "backend/context_intelligence/managers/ocr_strategy_manager.py",
    "backend/core/ouroboros/engine.py",
    "backend/core/proactive_command_detector.py",
    "backend/neural_mesh/agents/predictive_planning_agent.py",
    "backend/system_control/claude_command_interpreter.py",
    "backend/vision/claude_vision_analyzer_main.py",
    "backend/vision/intelligent_query_classifier.py",
    "backend/vision/memory_efficient_vision_analyzer.py",
    "backend/vision/omniparser_config.py",
    "backend/vision/omniparser_core.py",
    "backend/vision/optimized_claude_vision.py",
    "backend/vision/screen_capture_fallback.py",
    "backend/voice/jarvis_voice.py",
    "backend/voice/ml_enhanced_voice_system.py",
    "backend/voice/voice_ml_trainer.py",
    "backend/voice_unlock/security/visual_context_integration.py",
)


@pytest.mark.parametrize("rel", REPOINTED)
def test_names_no_unpriced_claude_model(rel: str) -> None:
    text = (ROOT / rel).read_text(encoding="utf-8")
    assert not unpriced_model_ids(text, priced_models("claude")), rel


def test_policy_model_reads_the_policy() -> None:
    assert router.policy_model("screen_observation") == job_model("screen_observation")[1]


def test_policy_model_is_empty_for_an_unnamed_job() -> None:
    with pytest.raises(BrainFault):
        job_model("no_such_job_for_this_test")
    assert router.policy_model("no_such_job_for_this_test") == ""


def test_every_model_the_legacy_modules_ask_for_is_priced() -> None:
    priced = set(priced_models("claude"))
    for complexity in ("trivial", "light", "heavy"):
        assert router.claude_model_for(complexity) in priced, complexity
    for job in ("screen_observation", "hands_vision"):
        assert router.policy_model(job) in priced, job


def test_streamer_fallback_chain_comes_from_the_policy(monkeypatch) -> None:
    monkeypatch.delenv("JARVIS_INTERACTIVE_CLAUDE_MODEL", raising=False)
    from backend.context_intelligence.automation.claude_streamer import ClaudeContentStreamer

    chain = ClaudeContentStreamer.MODELS.fget(None)
    assert chain == {
        "primary": router.claude_model_for("light"),
        "fallback": router.claude_model_for("heavy"),
        "budget": router.claude_model_for("trivial"),
    }


def test_operator_model_wins_over_the_policy(monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_INTERACTIVE_CLAUDE_MODEL", "claude-test-pinned")
    from backend.context_intelligence.executors.document_writer import DocumentRequest

    assert DocumentRequest.__dataclass_fields__["claude_model"].default_factory() == "claude-test-pinned"


def test_vision_chatbot_accepts_priced_models_only() -> None:
    from backend.chatbots.claude_vision_chatbot import ClaudeVisionChatbot

    valid = ClaudeVisionChatbot._is_valid_model
    assert valid(None, router.policy_model("screen_observation"))
    assert not valid(None, "claude-3-5-sonnet-20241022")
    assert not valid(None, "")
