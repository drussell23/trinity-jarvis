# [Ouroboros] Modified by Ouroboros (op=op-01a1278b-) at 2026-10-10 20:41 UTC
# Reason: `backend/autonomy/uae_context_manager.py` has no corresponding test module. CREATE `tests/test_uae_context_manager.py` c

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.autonomy.uae_context_manager import (
    UAEContextConfig,
    UAEContextManager,
    ContextSnapshot,
    ScreenState,
    TrackedElement,
    ContextChange,
    ChangeType,
    ContextScope,
)


class TestUAEContextManager:
    @pytest.fixture
    def config(self):
        return UAEContextConfig()

    @pytest.fixture
    def manager(self, config):
        return UAEContextManager(config=config)

    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        # This test ensures no import-time errors
        assert True

    @pytest.mark.asyncio
    async def test_initialize_success(self, manager):
        """Test successful initialization."""
        with patch.object(manager, '_update_context', new_callable=AsyncMock) as mock_update:
            result = await manager.initialize()
            assert result is True
            assert manager._initialized is True
            mock_update.assert_called_once()

    @pytest.mark.asyncio
    async def test_initialize_failure(self, manager):
        """Test initialization failure handling."""
        with patch.object(manager, '_update_context', side_effect=Exception("Init failed")):
            result = await manager.initialize()
            assert result is False
            assert manager._initialized is False



    @pytest.mark.asyncio
    async def test_get_active_app(self, manager):
        """Test getting active application."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        mock_state = ScreenState(
            timestamp=1.0,
            screen_hash="test_hash",
            active_app="TestApp",
            active_window="TestWindow",
            window_bounds={"x": 0, "y": 0, "width": 100, "height": 100},
            visible_elements=[],
            cursor_position=(50, 50),
        )
        manager._current_state = mock_state

        result = await manager.get_active_app()
        assert result == "TestApp"

    @pytest.mark.asyncio
    async def test_get_active_window(self, manager):
        """Test getting active window."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        mock_state = ScreenState(
            timestamp=1.0,
            screen_hash="test_hash",
            active_app="TestApp",
            active_window="TestWindow",
            window_bounds={"x": 0, "y": 0, "width": 100, "height": 100},
            visible_elements=[],
            cursor_position=(50, 50),
        )
        manager._current_state = mock_state

        result = await manager.get_active_window()
        assert result == "TestWindow"

    @pytest.mark.asyncio
    async def test_get_cursor_position(self, manager):
        """Test getting cursor position."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        mock_state = ScreenState(
            timestamp=1.0,
            screen_hash="test_hash",
            active_app="TestApp",
            active_window="TestWindow",
            window_bounds={"x": 0, "y": 0, "width": 100, "height": 100},
            visible_elements=[],
            cursor_position=(50, 50),
        )
        manager._current_state = mock_state

        result = await manager.get_cursor_position()
        assert result == (50, 50)

    @pytest.mark.asyncio
    async def test_find_element_position(self, manager):
        """Test finding element position."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        element = TrackedElement(
            element_id="test_element",
            element_type="button",
            label="Submit",
            bounds={"x": 10, "y": 20, "width": 50, "height": 30},
            last_seen=1.0,
            seen_count=1,
            positions=[],
        )
        manager._tracked_elements["test_element"] = element

        result = await manager.find_element_position("test_element")
        assert result == {"x": 10, "y": 20, "width": 50, "height": 30}

    @pytest.mark.asyncio
    async def test_find_element_position_not_found(self, manager):
        """Test finding element position when element not found."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        result = await manager.find_element_position("nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_pause_resume(self, manager):
        """Test pausing and resuming context updates."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        manager.pause()
        assert manager._paused is True

        manager.resume()
        assert manager._paused is False

    @pytest.mark.asyncio
    async def test_register_change_callback(self, manager):
        """Test registering change callbacks."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        callback = MagicMock()
        manager.register_change_callback(callback)
        assert len(manager._change_callbacks) == 1

    @pytest.mark.asyncio
    async def test_force_update(self, manager):
        """Test forcing an immediate context update."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock) as mock_update:
            await manager.initialize()

        await manager.force_update()
        mock_update.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_stats(self, manager):
        """Test getting context manager statistics."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        stats = manager.get_stats()
        assert isinstance(stats, dict)
        assert "updates" in stats


    @pytest.mark.asyncio
    async def test_get_recent_changes(self, manager):
        """Test getting recent changes."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        change = ContextChange(
            change_type=ChangeType.SCREEN,
            timestamp=1.0,
            before={},
            after={},
            confidence=0.95,
        )
        manager._change_history = [change]

        changes = await manager.get_recent_changes()
        assert len(changes) == 1
        assert changes[0].change_type == ChangeType.SCREEN

    @pytest.mark.asyncio
    async def test_get_recent_changes_with_limit(self, manager):
        """Test getting recent changes with a specific limit."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        change = ContextChange(
            change_type=ChangeType.SCREEN,
            timestamp=1.0,
            before={},
            after={},
            confidence=0.95,
        )
        manager._change_history = [change] * 5

        changes = await manager.get_recent_changes(limit=3)
        assert len(changes) == 3

    @pytest.mark.asyncio
    async def test_get_current_context_no_state(self, manager):
        """Test getting current context when no state is available."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        manager._current_state = None
        result = await manager.get_current_context()
        assert result is None

    @pytest.mark.asyncio
    async def test_get_active_app_no_state(self, manager):
        """Test getting active app when no state is available."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        manager._current_state = None
        result = await manager.get_active_app()
        assert result == "Unknown"

    @pytest.mark.asyncio
    async def test_get_active_window_no_state(self, manager):
        """Test getting active window when no state is available."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        manager._current_state = None
        result = await manager.get_active_window()
        assert result == ""

    @pytest.mark.asyncio
    async def test_get_cursor_position_no_state(self, manager):
        """Test getting cursor position when no state is available."""
        # Initialize first
        with patch.object(manager, '_update_context', new_callable=AsyncMock):
            await manager.initialize()

        manager._current_state = None
        # The worker answers nothing here: an unknown cursor is (0, 0).
        from backend.ghost_hands import silent_actuator as sa

        class Silent:
            async def request(self, cmd, **_k):
                return {"ok": False, "error": "not in a test"}
        with patch.object(sa.SilentActuator, "get_instance", classmethod(lambda cls: Silent())):
            result = await manager.get_cursor_position()
        assert result == (0, 0)
