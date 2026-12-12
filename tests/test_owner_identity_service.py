# [Ouroboros] Modified by Ouroboros (op=op-01a156cc-) at 2026-10-20 01:11 UTC
# Reason: `backend/agi_os/owner_identity_service.py` has no corresponding test module. CREATE `tests/test_owner_identity_service.p

from __future__ import annotations
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.agi_os.owner_identity_service import (
    IdentitySource,
    IdentityConfidence,
    OwnerProfile,
    IdentityContext,
    OwnerIdentityService,
    get_owner_identity,
    get_owner_name,
    verify_is_owner,
    create_identity_context,
)


class TestOwnerIdentityService:
    @pytest.mark.asyncio
    async def test_initialization_with_dependencies(self):
        """Test service initialization with speaker verification and learning DB."""
        mock_sv = AsyncMock()
        mock_db = AsyncMock()
        
        service = OwnerIdentityService()
        await service.initialize(speaker_verification=mock_sv, learning_db=mock_db)
        
        assert service._initialized is True
        assert service._speaker_verification is mock_sv
        assert service._learning_db is mock_db

    @pytest.mark.asyncio
    async def test_initialization_without_dependencies(self):
        """Test service initialization without dependencies (fallback mode)."""
        service = OwnerIdentityService()
        await service.initialize()
        
        assert service._initialized is True
        assert service._speaker_verification is None
        assert service._learning_db is None




    @pytest.mark.asyncio
    async def test_verify_owner_voice_no_service(self):
        """Test voice verification when no speaker verification service is available."""
        service = OwnerIdentityService()
        await service.initialize()
        
        is_owner, confidence = await service.verify_owner_voice(b'some_audio')
        
        assert is_owner is False
        assert confidence == 0.0

    @pytest.mark.asyncio
    async def test_get_owner_name_with_audio(self):
        """Test getting owner name with audio verification."""
        mock_sv = AsyncMock()
        mock_sv.verify_speaker.return_value = {
            'verified': True,
            'is_owner': True,
            'speaker_name': 'John',
            'confidence': 0.95
        }
        
        service = OwnerIdentityService()
        await service.initialize(speaker_verification=mock_sv)
        
        # Mock the fallback owner setting
        with patch.object(service, '_set_fallback_owner') as mock_fallback:
            mock_fallback.return_value = None
            
            name = await service.get_owner_name(audio_data=b'some_audio')
            assert name == 'John'



    @pytest.mark.asyncio
    async def test_is_owner_verified_true(self):
        """Test is_owner_verified when owner is verified."""
        service = OwnerIdentityService()
        
        # Set up a verified owner
        service._current_owner = OwnerProfile(
            name='John',
            identity_confidence=IdentityConfidence.VERIFIED,
            identity_source=IdentitySource.VOICE_BIOMETRIC,
        )
        
        result = await service.is_owner_verified()
        assert result is True

    @pytest.mark.asyncio
    async def test_is_owner_verified_false(self):
        """Test is_owner_verified when owner is not verified."""
        service = OwnerIdentityService()
        
        # Set up an unverified owner
        service._current_owner = OwnerProfile(
            name='John',
            identity_confidence=IdentityConfidence.LOW,
            identity_source=IdentitySource.MACOS_SYSTEM,
        )
        
        result = await service.is_owner_verified()
        assert result is False

    @pytest.mark.asyncio
    async def test_get_identity_confidence(self):
        """Test getting identity confidence."""
        service = OwnerIdentityService()
        
        # Set up an owner with moderate confidence
        service._current_owner = OwnerProfile(
            name='John',
            identity_confidence=IdentityConfidence.MODERATE,
            identity_source=IdentitySource.DATABASE_PROFILE,
        )
        
        confidence = await service.get_identity_confidence()
        assert confidence == IdentityConfidence.MODERATE

    @pytest.mark.asyncio
    async def test_get_owner_stats(self):
        """Test getting owner stats."""
        service = OwnerIdentityService()
        
        # Set up an owner
        service._current_owner = OwnerProfile(
            name='John',
            identity_confidence=IdentityConfidence.HIGH,
            identity_source=IdentitySource.VOICE_BIOMETRIC,
            last_voice_verification=datetime.now(),
        )
        
        stats = await service.get_owner_stats()
        assert 'current_owner' in stats
        assert 'identity_confidence' in stats
        assert 'service_stats' in stats

    @pytest.mark.asyncio
    async def test_get_owner_identity_singleton(self):
        """Test that get_owner_identity returns the same instance."""
        service1 = await get_owner_identity()
        service2 = await get_owner_identity()
        
        assert service1 is service2

    @pytest.mark.asyncio
    async def test_create_identity_context(self):
        """Test creating an identity context."""
        context = create_identity_context(
            audio_data=b'test_audio',
            require_verification=True,
            max_cache_age=1800
        )
        
        assert context.audio_data == b'test_audio'
        assert context.require_voice_verification is True
        assert context.max_cache_age_seconds == 1800

    @pytest.mark.asyncio
    async def test_get_owner_name_convenience_function(self):
        """Test convenience function get_owner_name."""
        mock_service = AsyncMock()
        mock_service.get_owner_name.return_value = 'John'
        
        with patch('backend.agi_os.owner_identity_service.get_owner_identity') as mock_get:
            mock_get.return_value = mock_service
            
            name = await get_owner_name()
            assert name == 'John'

    @pytest.mark.asyncio
    async def test_verify_is_owner_convenience_function(self):
        """Test convenience function verify_is_owner."""
        mock_service = AsyncMock()
        mock_service.verify_owner_voice.return_value = (True, 0.95)
        
        with patch('backend.agi_os.owner_identity_service.get_owner_identity') as mock_get:
            mock_get.return_value = mock_service
            
            result = await verify_is_owner(b'test_audio')
            assert result == (True, 0.95)