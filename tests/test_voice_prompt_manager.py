# [Ouroboros] Modified by Ouroboros (op=op-01a16d85-) at 2026-10-24 10:49 UTC
# Reason: `backend/proximity/voice_prompt_manager.py` has no corresponding test module. CREATE `tests/test_voice_prompt_manager.py

# Copyright (c) 2025 JARVIS Authors
#
# This file is part of the JARVIS project, distributed under the MIT License.
# See LICENSE.md for details.

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.proximity.voice_prompt_manager import (
    PromptState,
    VoicePromptManager,
    get_voice_prompt_manager,
)
from backend.proximity.proximity_display_context import (
    ConnectionAction,
    ConnectionDecision,
)

class _FakeConnectionDecision:
    def __init__(self, action=ConnectionAction.PROMPT_USER):
        self.display_id = 1
        self.display_name = "Test Display"
        self.action = action
        self.proximity_distance = 2.0
        self.proximity_zone = MagicMock()
        self.proximity_zone.value = "near"

class _FakeAutoConnectionManager:
    def __init__(self):
        self.register_user_override = AsyncMock()
        self.evaluate_and_execute = AsyncMock(return_value=MagicMock(success=True))


def test_get_voice_prompt_manager_singleton():
    manager1 = get_voice_prompt_manager()
    manager2 = get_voice_prompt_manager()
    assert manager1 is manager2






@pytest.mark.asyncio
async def test_generate_prompt_for_decision_already_waiting():
    manager = VoicePromptManager()
    # Set up already waiting state
    manager.prompt_state = PromptState.WAITING_FOR_RESPONSE
    
    decision = _FakeConnectionDecision()
    result = await manager.generate_prompt_for_decision(decision)
    assert result is None
    assert manager.prompt_state == PromptState.WAITING_FOR_RESPONSE


@pytest.mark.asyncio
async def test_generate_prompt_for_decision_success():
    manager = VoicePromptManager()
    decision = _FakeConnectionDecision()
    
    prompt = await manager.generate_prompt_for_decision(decision)
    assert prompt is not None
    assert "Test Display" in prompt
    assert manager.prompt_state == PromptState.WAITING_FOR_RESPONSE
    assert manager.pending_decision is decision




@pytest.mark.asyncio
async def test_handle_voice_response_not_waiting():
    manager = VoicePromptManager()
    
    result = await manager.handle_voice_response("yes")
    assert result["handled"] is False
    assert result["reason"] == "No pending prompt"








@pytest.mark.asyncio
async def test_handle_voice_response_unclear():
    manager = VoicePromptManager()
    decision = _FakeConnectionDecision()
    await manager.generate_prompt_for_decision(decision)
    
    result = await manager.handle_voice_response("maybe")
    assert result["handled"] is True
    assert result["action"] == "clarify"
    assert "didn't quite catch that" in result["response"]


@pytest.mark.asyncio
async def test_handle_voice_response_exception_handling():
    manager = VoicePromptManager()
    
    # Mock a failing response handling to ensure error doesn't crash the system
    with patch.object(manager, "_is_prompt_expired", side_effect=Exception("Test exception")):
        decision = _FakeConnectionDecision()
        await manager.generate_prompt_for_decision(decision)
        result = await manager.handle_voice_response("yes")
        assert result["handled"] is False


def test_get_prompt_stats():
    manager = VoicePromptManager()
    
    # Check initial state
    stats = manager.get_prompt_stats()
    assert stats["total_prompts"] == 0
    assert stats["current_state"] == "idle"
    assert stats["has_pending_prompt"] is False
    
    # After generating a prompt
    decision = _FakeConnectionDecision()
    asyncio.run(manager.generate_prompt_for_decision(decision))
    stats = manager.get_prompt_stats()
    assert stats["total_prompts"] == 1
    assert stats["current_state"] == "waiting_for_response"
    assert stats["has_pending_prompt"] is True
