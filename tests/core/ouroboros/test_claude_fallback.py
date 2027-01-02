"""
Tests for claude_fallback module
==================================

Coverage:
- test_claude_inference_module_exists: import check
- test_claude_inference_returns_none_without_key: no ANTHROPIC_API_KEY -> None
- test_claude_inference_returns_none_on_empty_key: empty key -> None
- test_claude_inference_returns_text_on_success: stand-in client -> response text
- test_claude_inference_returns_none_on_sdk_error: SDK raises -> None
- test_claude_inference_returns_none_on_empty_response: empty content -> None

The client comes from the one factory (aegis_provider_bridge.make_async_anthropic_client,
which returns the metered client), so that is what the SDK tests stand in for. They
used to stub ``sys.modules["anthropic"]``, which the factory never reads: two of
them passed only because the retired default model was refused by the paid seam
before anything was sent, and the success test could not pass at all.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Module import smoke test
# ---------------------------------------------------------------------------


def test_claude_inference_module_exists():
    """The claude_fallback module can be imported without error."""
    from backend.core.ouroboros.claude_fallback import claude_inference
    assert callable(claude_inference)


# ---------------------------------------------------------------------------
# Missing / empty API key
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_claude_inference_returns_none_without_key(monkeypatch):
    """Returns None when ANTHROPIC_API_KEY is not set at all."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    from backend.core.ouroboros.claude_fallback import claude_inference
    result = await claude_inference("test prompt", caller_id="test")
    assert result is None


@pytest.mark.asyncio
async def test_claude_inference_returns_none_on_empty_key(monkeypatch):
    """Returns None when ANTHROPIC_API_KEY is empty string."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")

    from backend.core.ouroboros.claude_fallback import claude_inference
    result = await claude_inference("test prompt", caller_id="test")
    assert result is None


# ---------------------------------------------------------------------------
# The client, as the one factory would hand it over
# ---------------------------------------------------------------------------


@pytest.fixture
def client(monkeypatch):
    """A stand-in for the factory's client; the lane allowed, no Aegis lease."""
    from backend.core.ouroboros.governance import aegis_provider_bridge, paid_lanes

    instance = MagicMock()
    instance.messages = MagicMock()

    async def no_lease(**kwargs):
        return None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key-123")
    monkeypatch.setattr(paid_lanes, "allowed_verdict", lambda provider: paid_lanes.LaneVerdict(True, "test"))
    monkeypatch.setattr(aegis_provider_bridge, "make_async_anthropic_client", lambda **kwargs: instance)
    monkeypatch.setattr(aegis_provider_bridge, "acquire_call_lease", no_lease)
    return instance


@pytest.mark.asyncio
async def test_claude_inference_returns_text_on_success(client):
    """When SDK returns a valid response, claude_inference returns the text."""
    mock_block = MagicMock()
    mock_block.text = '{"gaps": []}'
    mock_response = MagicMock()
    mock_response.content = [mock_block]
    client.messages.create = AsyncMock(return_value=mock_response)

    from backend.core.ouroboros import claude_fallback
    result = await claude_fallback.claude_inference("test prompt", caller_id="test")

    assert result == '{"gaps": []}'
    from backend.core.ouroboros.governance.metered_claude import default_model
    assert client.messages.create.await_args.kwargs["model"] == default_model()


@pytest.mark.asyncio
async def test_claude_inference_returns_none_on_sdk_error(client):
    """Returns None when the SDK raises an exception."""
    client.messages.create = AsyncMock(side_effect=RuntimeError("API error"))

    from backend.core.ouroboros import claude_fallback
    result = await claude_fallback.claude_inference("test prompt", caller_id="test")

    assert result is None
    assert client.messages.create.await_count == 1


@pytest.mark.asyncio
async def test_claude_inference_returns_none_on_empty_response(client):
    """Returns None when the response has no text blocks."""
    mock_response = MagicMock()
    mock_response.content = []
    client.messages.create = AsyncMock(return_value=mock_response)

    from backend.core.ouroboros import claude_fallback
    result = await claude_fallback.claude_inference("test prompt", caller_id="test")

    assert result is None
    assert client.messages.create.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("wanted,json_asked", [(None, False), ({"type": "json_object"}, True)])
async def test_a_caller_that_asked_for_words_is_not_told_to_return_json(client, wanted, json_asked):
    """The attach greeting arrived as ``{"answer": ...`` (2026-12-31)."""
    client.messages.create = AsyncMock(return_value=MagicMock(content=[MagicMock(text="Hello.")]))
    from backend.core.ouroboros import claude_fallback
    assert await claude_fallback.claude_inference("say hello", caller_id="test", response_format=wanted) == "Hello."
    assert ("JSON" in client.messages.create.await_args.kwargs["system"]) is json_asked
