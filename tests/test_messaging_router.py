# [Ouroboros] Modified by Ouroboros (op=op-01a16dc2-) at 2026-10-24 11:56 UTC
# Reason: `backend/system/messaging_router.py` has no corresponding test module. CREATE `tests/test_messaging_router.py` containin

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from dataclasses import dataclass
import pytest

from backend.system.messaging_router import (
    RoutingResult,
    MessagingRouter,
    get_messaging_router,
)


@dataclass
class FakeContact:
    name: str = "John Doe"
    phones: list = None
    emails: list = None

    def __post_init__(self):
        if self.phones is None:
            self.phones = ["+1234567890"]
        if self.emails is None:
            self.emails = ["john.doe@example.com"]


class TestMessagingRouter:
    def test_singleton_pattern(self):
        router1 = get_messaging_router()
        router2 = get_messaging_router()
        assert router1 is router2


    def test_learn_records_mapping(self):
        router = MessagingRouter()
        router.learn("Jane", "Messages")
        assert "jane" in router._learned
        assert router._learned["jane"]["app"] == "Messages"









    @pytest.mark.asyncio
    async def test_contact_context_failure(self):
        router = MessagingRouter()
        with patch("backend.system.contact_resolver.get_contact_resolver") as mock_resolver:
            mock_resolver.return_value.resolve.side_effect = Exception("Test error")
            result = await router._contact_context("John")
            assert result is None

    @pytest.mark.asyncio
    async def test_discover_installed_cached(self):
        router = MessagingRouter()
        router._installed_cache = ["WhatsApp"]
        router._installed_cache_at = 1234567890.0
        result = await router._discover_installed()
        assert result == ["WhatsApp"]

