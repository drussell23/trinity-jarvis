# [Ouroboros] Modified by Ouroboros (op=op-01a16de1-) at 2026-10-24 12:30 UTC
# Reason: `backend/hud/consent_bridge.py` has no corresponding test module. CREATE `tests/test_consent_bridge.py` containing focus

from __future__ import annotations
import asyncio
import logging
import os
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.hud.consent_bridge import (
    HUDConsentProvider,
    VoiceConsentProvider,
    hud_consent_enabled,
    install,
)


def test_hud_consent_enabled_default_true():
    """Test that hud_consent_enabled returns True by default."""
    # Ensure the environment variable is not set
    with patch.dict(os.environ, {}, clear=True):
        assert hud_consent_enabled() is True


def test_hud_consent_enabled_false_values():
    """Test that hud_consent_enabled returns False for various false values."""
    false_values = ["0", "false", "no", "off"]
    for value in false_values:
        with patch.dict(os.environ, {"JARVIS_HUD_CONSENT_ENABLED": value}):
            assert hud_consent_enabled() is False


def test_hud_consent_enabled_true_values():
    """Test that hud_consent_enabled returns True for various true values."""
    true_values = ["1", "true", "yes", "on", "anything"]
    for value in true_values:
        with patch.dict(os.environ, {"JARVIS_HUD_CONSENT_ENABLED": value}):
            assert hud_consent_enabled() is True


async def test_hud_consent_provider_request_no_publish():
    """Test HUDConsentProvider.request when no publisher is available."""
    provider = HUDConsentProvider()
    ctx = MagicMock()
    ctx.nonce = "test_nonce"
    ctx.capability = "test_capability"
    
    with patch.object(provider, '_publisher', return_value=None):
        result = await provider.request(ctx)
        assert result == ""


async def test_hud_consent_provider_request_no_nonce():
    """Test HUDConsentProvider.request when no nonce is provided."""
    provider = HUDConsentProvider()
    ctx = MagicMock()
    ctx.nonce = ""
    
    with patch.object(provider, '_publisher', return_value=MagicMock(return_value=1)):
        result = await provider.request(ctx)
        assert result == ""


async def test_hud_consent_provider_request_success():
    """Test HUDConsentProvider.request when everything works correctly."""
    provider = HUDConsentProvider()
    ctx = MagicMock()
    ctx.nonce = "test_nonce"
    ctx.capability = "test_capability"
    ctx.description = "test_description"
    ctx.op_id = "test_op_id"
    ctx.session = "test_session"
    
    with patch.object(provider, '_publisher', return_value=MagicMock(return_value=1)):
        with patch('uuid.uuid4', return_value=MagicMock(hex="test_request_id")):
            result = await provider.request(ctx)
            assert result == "test_request_id"


async def test_hud_consent_provider_request_no_clients():
    """Test HUDConsentProvider.request when no clients are connected."""
    provider = HUDConsentProvider()
    ctx = MagicMock()
    ctx.nonce = "test_nonce"
    
    with patch.object(provider, '_publisher', return_value=MagicMock(return_value=0)):
        result = await provider.request(ctx)
        assert result == ""


async def test_hud_consent_provider_stats():
    """Test HUDConsentProvider.stats method."""
    provider = HUDConsentProvider()
    
    with patch('backend.hud.ipc_server.connected_clients', return_value=3):
        stats = provider.stats()
        assert stats["schema_version"] == "hud_consent.v1"
        assert stats["enabled"] is True
        assert stats["asked"] == 0
        assert stats["unreachable"] == 0
        assert stats["hud_clients"] == 3


async def test_voice_consent_provider_decide_success():
    """Test VoiceConsentProvider.decide when everything works correctly."""
    provider = VoiceConsentProvider()
    ctx = MagicMock()
    ctx.capability = "test_capability"
    
    mock_identity = MagicMock()
    mock_identity.approves = True
    mock_identity.verdict = "approved"
    mock_identity.detail = "test detail"
    
    with patch('backend.hud.utterance_audio.get_utterance_holder', return_value=MagicMock()) as mock_holder:
        with patch('backend.hud.voice_identity.get_voice_identity', return_value=MagicMock()) as mock_identity_provider:
            mock_identity_provider.return_value.identify = AsyncMock(return_value=mock_identity)
            mock_holder.return_value.claim.return_value = MagicMock(audio=b"test_audio", digest="test_digest")
            
            result = await provider.decide(ctx)
            assert result is mock_identity


async def test_voice_consent_provider_decide_exception():
    """Test VoiceConsentProvider.decide when an exception occurs."""
    provider = VoiceConsentProvider()
    ctx = MagicMock()
    
    with patch('backend.hud.utterance_audio.get_utterance_holder', return_value=MagicMock()) as mock_holder:
        with patch('backend.hud.voice_identity.get_voice_identity', return_value=MagicMock()) as mock_identity_provider:
            mock_identity_provider.return_value.identify = AsyncMock(side_effect=Exception("test error"))
            mock_holder.return_value.claim.return_value = MagicMock(audio=b"test_audio", digest="test_digest")
            
            result = await provider.decide(ctx)
            assert result is None


async def test_voice_consent_provider_stats():
    """Test VoiceConsentProvider.stats method."""
    provider = VoiceConsentProvider()
    
    mock_identity_stats = {"model": "test_model", "version": "1.0"}
    
    with patch('backend.hud.voice_identity.get_voice_identity', return_value=MagicMock()) as mock_identity_provider:
        mock_identity_provider.return_value.stats = MagicMock(return_value=mock_identity_stats)
        
        stats = provider.stats()
        assert stats["verified"] == 0
        assert stats["refused"] == 0
        assert stats["identity"] == mock_identity_stats


async def test_install_disabled():
    """Test install function when HUD consent is disabled."""
    with patch.dict(os.environ, {"JARVIS_HUD_CONSENT_ENABLED": "false"}):
        with patch('backend.system_control.capability_router.get_capability_router', return_value=MagicMock()) as mock_router:
            result = install()
            assert result is False
            mock_router.assert_not_called()


async def test_install_already_installed():
    """Test install function when provider is already installed."""
    router = MagicMock()
    router._provider = "existing_provider"
    
    with patch('backend.system_control.capability_router.get_capability_router', return_value=router):
        result = install(router)
        assert result is True
        router.add_authority.assert_not_called()


