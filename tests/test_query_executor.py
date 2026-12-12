# [Ouroboros] Modified by Ouroboros (op=op-01a16de5-) at 2026-10-24 12:33 UTC
# Reason: `backend/hud/query_executor.py` has no corresponding test module. CREATE `tests/test_query_executor.py` containing focus

from __future__ import annotations
import pytest
from unittest.mock import AsyncMock, MagicMock
from backend.hud.query_executor import QueryExecutor

class _FakeDoubleword:
    def __init__(self, response):
        self.response = response
        self.prompt_only = AsyncMock(return_value=self.response)


@pytest.mark.asyncio
async def test_answer_returns_response_from_doubleword():
    fake_dw = _FakeDoubleword("The answer is 42.")
    executor = QueryExecutor(fake_dw)
    result = await executor.answer("What is the meaning of life?")
    assert result == "The answer is 42."
    fake_dw.prompt_only.assert_awaited_once_with(
        "Answer this question concisely:\n\nWhat is the meaning of life?",
        role="voice_fast",
        caller_id="voice_query",
        max_tokens=500,
    )


@pytest.mark.asyncio
async def test_answer_includes_screenshot_description():
    fake_dw = _FakeDoubleword("The screen shows a file.")
    executor = QueryExecutor(fake_dw)
    result = await executor.answer(
        "What is on the screen?", screenshot_description="file x.py"
    )
    assert result == "The screen shows a file."
    fake_dw.prompt_only.assert_awaited_once_with(
        "Answer this question concisely:\n\nWhat is on the screen?\n\nContext (what's on screen): file x.py",
        role="voice_fast",
        caller_id="voice_query",
        max_tokens=500,
    )


@pytest.mark.asyncio
async def test_answer_handles_empty_response():
    fake_dw = _FakeDoubleword("")
    executor = QueryExecutor(fake_dw)
    result = await executor.answer("Any question?")
    assert result == "I don't have an answer for that."


@pytest.mark.asyncio
async def test_answer_handles_exception():
    fake_dw = _FakeDoubleword(None)
    fake_dw.prompt_only = AsyncMock(side_effect=Exception("Network error"))
    executor = QueryExecutor(fake_dw)
    result = await executor.answer("Does this work?")
    assert result == "Sorry, I couldn't process that question."
