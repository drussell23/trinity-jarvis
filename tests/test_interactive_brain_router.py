# [Ouroboros] Modified by Ouroboros (op=op-01a1689b-) at 2026-10-23 11:55 UTC
# Reason: `backend/core/interactive_brain_router.py` has no corresponding test module. CREATE `tests/test_interactive_brain_router

from __future__ import annotations
import os
import pytest
from unittest.mock import patch, MagicMock
from backend.core.interactive_brain_router import (
    InteractiveBrainSelection,
    InteractiveBrainRouter,
    get_interactive_brain_router,
)


def test_import_smoke_test():
    # Ensure the module can be imported without errors
    assert get_interactive_brain_router is not None


def test_get_interactive_brain_router_singleton():
    router1 = get_interactive_brain_router()
    router2 = get_interactive_brain_router()
    assert router1 is router2


def test_select_for_task_basic():
    router = InteractiveBrainRouter()
    selection = router.select_for_task("classification", "test command")
    assert isinstance(selection, InteractiveBrainSelection)
    assert selection.task_type == "classification"
    assert selection.complexity == "light"


def test_select_for_task_vision_task():
    router = InteractiveBrainRouter()
    selection = router.select_for_task("vision_action", "test command")
    assert isinstance(selection, InteractiveBrainSelection)
    assert selection.task_type == "vision_action"
    assert selection.complexity == "heavy"


def test_select_for_task_complex_escalation():
    router = InteractiveBrainRouter()
    # Command with complex keywords should escalate to "complex"
    selection = router.select_for_task("classification", "analyze this data")
    assert selection.complexity == "complex"


def test_select_for_task_trivial_de_escalation():
    router = InteractiveBrainRouter()
    # Command with trivial keywords should de-escalate from "light" to "trivial"
    selection = router.select_for_task("classification", "what time is it")
    assert selection.complexity == "trivial"


def test_select_for_task_default_brain_mapping():
    router = InteractiveBrainRouter()
    
    # Test trivial task
    selection = router.select_for_task("workspace_fastpath", "test command")
    assert selection.brain_id == "phi3_lightweight"
    
    # Test light task
    selection = router.select_for_task("classification", "test command")
    assert selection.brain_id == "qwen_coder"
    
    # Test heavy task
    selection = router.select_for_task("vision_action", "test command")
    assert selection.brain_id == "qwen_coder"
    
    # Test complex task
    selection = router.select_for_task("multi_step_planning", "test command")
    assert selection.brain_id == "qwen_coder_32b"


def test_select_for_task_fallback_chain():
    router = InteractiveBrainRouter()
    selection = router.select_for_task("classification", "test command")
    assert isinstance(selection.fallback_chain, list)


def test_get_vision_model():
    router = InteractiveBrainRouter()
    vision_model = router.get_vision_model()
    assert isinstance(vision_model, str)


def test_get_claude_model():
    router = InteractiveBrainRouter()
    claude_model = router.get_claude_model("light")
    assert isinstance(claude_model, str)
    
    # Test default fallback
    claude_model_default = router.get_claude_model()
    assert isinstance(claude_model_default, str)






def test_select_for_task_env_override_claude_model():
    with patch.dict(os.environ, {'JARVIS_INTERACTIVE_CLAUDE_MODEL': 'custom-claude-model'}):
        router = InteractiveBrainRouter()
        selection = router.select_for_task("classification", "test command")
        assert selection.claude_model == "custom-claude-model"


