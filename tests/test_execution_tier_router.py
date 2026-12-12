# [Ouroboros] Modified by Ouroboros (op=op-01a16945-) at 2026-10-23 15:00 UTC
# Reason: `backend/neural_mesh/agents/execution_tier_router.py` has no corresponding test module. CREATE `tests/test_execution_tie

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.neural_mesh.agents.execution_tier_router import (
    ExecutionTier,
    ExecutionTierRouter,
)


class TestExecutionTierRouter:
    """Test suite for ExecutionTierRouter."""

    def test_import_smoke(self):
        """Ensure the module imports without errors."""
        assert ExecutionTierRouter is not None
        assert ExecutionTier is not None

    def test_decide_tier_visual_override(self):
        """Test that force_visual=True always returns BROWSER tier."""
        router = ExecutionTierRouter()
        result = router.decide_tier(
            goal="some task",
            force_visual=True,
        )
        assert result == ExecutionTier.BROWSER

    def test_decide_tier_workspace_service_api(self):
        """Test that workspace_service in _API_SERVICES returns API tier."""
        router = ExecutionTierRouter()
        for service in ["gmail", "calendar", "drive", "docs", "sheets", "contacts"]:
            result = router.decide_tier(
                goal="some task",
                workspace_service=service,
            )
            assert result == ExecutionTier.API

    def test_decide_tier_target_app_installed_true(self):
        """Test that target_app with app_installed=True returns NATIVE_APP tier."""
        router = ExecutionTierRouter()
        result = router.decide_tier(
            goal="some task",
            target_app="WhatsApp",
            app_installed=True,
        )
        assert result == ExecutionTier.NATIVE_APP

    def test_decide_tier_target_app_installed_false(self):
        """Test that target_app with app_installed=False returns BROWSER tier."""
        router = ExecutionTierRouter()
        result = router.decide_tier(
            goal="some task",
            target_app="WhatsApp",
            app_installed=False,
        )
        assert result == ExecutionTier.BROWSER

    def test_decide_tier_keyword_match_api(self):
        """Test that goal text with API keywords returns API tier."""
        router = ExecutionTierRouter()
        for keyword in ["email", "e-mail", "calendar", "event", "schedule", "appointment", "drive", "document", "spreadsheet", "sheet", "contact", "gmail", "calendar", "drive", "docs", "sheets", "contacts"]:
            result = router.decide_tier(
                goal=f"{keyword} task",
            )
            assert result == ExecutionTier.API

    def test_decide_tier_default_fallback(self):
        """Test that default case returns BROWSER tier."""
        router = ExecutionTierRouter()
        result = router.decide_tier(
            goal="some task",
        )
        assert result == ExecutionTier.BROWSER

    @pytest.mark.asyncio
    async def test_decide_tier_async_with_inventory_service(self):
        """Test async decision with AppInventoryService available."""
        router = ExecutionTierRouter()
        
        # Mock the app inventory service
        mock_svc = AsyncMock()
        mock_svc.execute_task = AsyncMock(return_value={"found": True})
        router._app_inventory_service = mock_svc
        
        result = await router.decide_tier_async(
            goal="some task",
            target_app="WhatsApp",
            app_installed=None,
        )
        assert result == ExecutionTier.NATIVE_APP

    @pytest.mark.asyncio
    async def test_decide_tier_async_with_inventory_service_not_found(self):
        """Test async decision with AppInventoryService but app not found."""
        router = ExecutionTierRouter()
        
        # Mock the app inventory service
        mock_svc = AsyncMock()
        mock_svc.execute_task = AsyncMock(return_value={"found": False})
        router._app_inventory_service = mock_svc
        
        result = await router.decide_tier_async(
            goal="some task",
            target_app="WhatsApp",
            app_installed=None,
        )
        assert result == ExecutionTier.BROWSER

    @pytest.mark.asyncio
    async def test_decide_tier_async_with_inventory_service_error(self):
        """Test async decision with AppInventoryService error fallbacks to BROWSER."""
        router = ExecutionTierRouter()
        
        # Mock the app inventory service
        mock_svc = AsyncMock()
        mock_svc.execute_task = AsyncMock(side_effect=Exception("test error"))
        router._app_inventory_service = mock_svc
        
        with patch("core.trinity_event_bus.get_event_bus_if_exists") as mock_bus:
            mock_bus.return_value = None  # No event bus to avoid side effects
            result = await router.decide_tier_async(
                goal="some task",
                target_app="WhatsApp",
                app_installed=None,
            )
            assert result == ExecutionTier.BROWSER

    def test_get_web_alternative_exact_match(self):
        """Test that get_web_alternative returns exact match for canonical keys."""
        router = ExecutionTierRouter()
        result = router.get_web_alternative("WhatsApp")
        assert result == "https://web.whatsapp.com"

    def test_get_web_alternative_case_insensitive(self):
        """Test that get_web_alternative is case-insensitive."""
        router = ExecutionTierRouter()
        result = router.get_web_alternative("whatsapp")
        assert result == "https://web.whatsapp.com"

    def test_get_web_alternative_no_match(self):
        """Test that get_web_alternative returns None for unknown apps."""
        router = ExecutionTierRouter()
        result = router.get_web_alternative("UnknownApp")
        assert result is None

    @pytest.mark.asyncio
    async def test_execute_task_decide_tier(self):
        """Test execute_task with decide_tier action."""
        router = ExecutionTierRouter()
        payload = {
            "action": "decide_tier",
            "goal": "send email",
            "workspace_service": "gmail",
        }
        
        result = await router.execute_task(payload)
        assert result["tier"] == "api"
        assert result["goal"] == "send email"

    @pytest.mark.asyncio
    async def test_execute_task_unknown_action(self):
        """Test execute_task with unknown action raises ValueError."""
        router = ExecutionTierRouter()
        payload = {"action": "unknown_action"}
        
        with pytest.raises(ValueError, match="Unknown action"):
            await router.execute_task(payload)

    @pytest.mark.asyncio
    async def test_on_initialize_with_app_inventory_service(self):
        """Test on_initialize successfully wires up AppInventoryService."""
        router = ExecutionTierRouter()
        
        with patch("importlib.import_module") as mock_import:
            mock_module = MagicMock()
            mock_svc_cls = MagicMock()
            mock_svc_cls.return_value = "mock_service_instance"
            setattr(mock_module, "AppInventoryService", mock_svc_cls)
            mock_import.return_value = mock_module
            
            await router.on_initialize()
            assert router._app_inventory_service == "mock_service_instance"

    @pytest.mark.asyncio
    async def test_on_initialize_without_app_inventory_service(self):
        """Test on_initialize handles missing AppInventoryService gracefully."""
        router = ExecutionTierRouter()
        
        with patch("importlib.import_module") as mock_import:
            mock_import.side_effect = ImportError("Module not found")
            await router.on_initialize()
            assert router._app_inventory_service is None
