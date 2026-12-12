# [Ouroboros] Modified by Ouroboros (op=op-01a13585-) at 2026-10-13 13:56 UTC
# Reason: [auto] uncovered_module: test_space_state_manager.py  `backend/context_intelligence/managers/space_state_manager.py` has

from __future__ import annotations
import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.context_intelligence.managers.space_state_manager import (
    SpaceState,
    WindowState,
    WindowInfo,
    SpaceStateInfo,
    EdgeCaseResult,
    SpaceValidator,
    SpaceTransitionHandler,
    SpaceStateManager,
)


class TestSpaceStateManager:
    def _make_validator(self) -> SpaceValidator:
        return SpaceValidator()

    def _make_transition_handler(self) -> SpaceTransitionHandler:
        return SpaceTransitionHandler()

    def _make_manager(self) -> SpaceStateManager:
        return SpaceStateManager()

    @pytest.mark.asyncio
    async def test_import_smoke(self):
        """Test that the module can be imported and basic classes are accessible."""
        # This test ensures no import errors or syntax issues
        assert SpaceState
        assert WindowState
        assert WindowInfo
        assert SpaceStateInfo
        assert EdgeCaseResult
        assert SpaceValidator
        assert SpaceTransitionHandler
        assert SpaceStateManager

    @pytest.mark.asyncio
    async def test_space_validator_init(self):
        """Test SpaceValidator initialization."""
        validator = self._make_validator()
        assert validator.max_retry == 3
        assert validator.retry_delay == 0.5

    @pytest.mark.asyncio
    async def test_space_transition_handler_init(self):
        """Test SpaceTransitionHandler initialization."""
        handler = self._make_transition_handler()
        assert handler.max_retry == 3
        assert handler.initial_delay == 0.5

    @pytest.mark.asyncio
    async def test_space_manager_init(self):
        """Test SpaceStateManager initialization."""
        manager = self._make_manager()
        assert manager.validator
        assert manager.transition_handler
        assert manager.transition_timeout == 5.0

    @pytest.mark.asyncio
    async def test_validate_space_exists_success(self):
        """Test successful space existence validation."""
        validator = self._make_validator()
        
        # Mock _yabai_query to return spaces data
        with patch('backend.context_intelligence.managers.space_state_manager._yabai_query') as mock_query:
            mock_query.return_value = [
                {'index': 1, 'name': 'Desktop 1'},
                {'index': 2, 'name': 'Desktop 2'}
            ]
            
            exists, max_id = await validator.validate_space_exists(2)
            assert exists is True
            assert max_id == 2

    @pytest.mark.asyncio
    async def test_validate_space_exists_failure(self):
        """Test failed space existence validation."""
        validator = self._make_validator()
        
        # Mock _yabai_query to return spaces data
        with patch('backend.context_intelligence.managers.space_state_manager._yabai_query') as mock_query:
            mock_query.return_value = [
                {'index': 1, 'name': 'Desktop 1'},
                {'index': 2, 'name': 'Desktop 2'}
            ]
            
            exists, max_id = await validator.validate_space_exists(5)
            assert exists is False
            assert max_id == 2

    @pytest.mark.asyncio
    async def test_get_space_window_states(self):
        """Test getting window states for a space."""
        validator = self._make_validator()
        
        # Mock _yabai_query to return windows data
        with patch('backend.context_intelligence.managers.space_state_manager._yabai_query') as mock_query:
            mock_query.return_value = [
                {
                    'id': 1,
                    'app': 'Safari',
                    'title': 'Google',
                    'space': 1,
                    'is-native-fullscreen': False,
                    'is-minimized': False,
                    'is-hidden': False,
                    'frame': {'x': 0, 'y': 0, 'w': 1024, 'h': 768},
                    'has-focus': True
                },
                {
                    'id': 2,
                    'app': 'TextEdit',
                    'title': 'Untitled',
                    'space': 1,
                    'is-native-fullscreen': False,
                    'is-minimized': True,
                    'is-hidden': False,
                    'frame': {'x': 0, 'y': 0, 'w': 512, 'h': 384},
                    'has-focus': False
                }
            ]
            
            windows = await validator.get_space_window_states(1)
            assert len(windows) == 2
            assert windows[0].app == 'Safari'
            assert windows[1].state == WindowState.MINIMIZED

    @pytest.mark.asyncio
    async def test_detect_space_state_empty(self):
        """Test detecting empty space state."""
        validator = self._make_validator()
        
        state = await validator.detect_space_state(1, [])
        assert state == SpaceState.EMPTY

    @pytest.mark.asyncio
    async def test_detect_space_state_fullscreen(self):
        """Test detecting fullscreen space state."""
        validator = self._make_validator()
        
        windows = [
            WindowInfo(
                id=1,
                app='Safari',
                title='Google',
                state=WindowState.FULLSCREEN,
                frame={'x': 0, 'y': 0, 'w': 1024, 'h': 768},
                is_focused=True
            ),
            WindowInfo(
                id=2,
                app='TextEdit',
                title='Untitled',
                state=WindowState.VISIBLE,
                frame={'x': 0, 'y': 0, 'w': 512, 'h': 384},
                is_focused=False
            )
        ]
        
        state = await validator.detect_space_state(1, windows)
        assert state == SpaceState.FULLSCREEN

    @pytest.mark.asyncio
    async def test_detect_space_state_minimized_only(self):
        """Test detecting minimized-only space state."""
        validator = self._make_validator()
        
        windows = [
            WindowInfo(
                id=1,
                app='Safari',
                title='Google',
                state=WindowState.MINIMIZED,
                frame={'x': 0, 'y': 0, 'w': 1024, 'h': 768},
                is_focused=False
            )
        ]
        
        state = await validator.detect_space_state(1, windows)
        assert state == SpaceState.MINIMIZED_ONLY

    @pytest.mark.asyncio
    async def test_detect_space_state_active(self):
        """Test detecting active space state."""
        validator = self._make_validator()
        
        windows = [
            WindowInfo(
                id=1,
                app='Safari',
                title='Google',
                state=WindowState.VISIBLE,
                frame={'x': 0, 'y': 0, 'w': 1024, 'h': 768},
                is_focused=True
            )
        ]
        
        state = await validator.detect_space_state(1, windows)
        assert state == SpaceState.ACTIVE

    @pytest.mark.asyncio
    async def test_is_split_view(self):
        """Test split view detection."""
        validator = self._make_validator()
        
        windows = [
            WindowInfo(
                id=1,
                app='Safari',
                title='Google',
                state=WindowState.VISIBLE,
                frame={'x': 0, 'y': 0, 'w': 500, 'h': 768},
                is_focused=True
            ),
            WindowInfo(
                id=2,
                app='TextEdit',
                title='Untitled',
                state=WindowState.VISIBLE,
                frame={'x': 510, 'y': 0, 'w': 500, 'h': 768},
                is_focused=False
            )
        ]
        
        is_split = await validator._is_split_view(windows)
        assert is_split is True


    @pytest.mark.asyncio
    async def test_retry_operation_success(self):
        """Test retry operation success."""
        handler = self._make_transition_handler()
        
        async def mock_operation():
            return "success"
        
        success, result, retries = await handler.retry_operation(mock_operation, 1)
        assert success is True
        assert result == "success"
        assert retries == 0

    @pytest.mark.asyncio
    async def test_retry_operation_failure(self):
        """Test retry operation failure."""
        handler = self._make_transition_handler()
        
        async def mock_operation():
            raise Exception("Failed")
        
        success, result, retries = await handler.retry_operation(mock_operation, 1)
        assert success is False
        assert result is None
        assert retries == 3

    @pytest.mark.asyncio
    async def test_get_space_state(self):
        """Test getting space state."""
        manager = self._make_manager()
        
        # Mock _yabai_query to return spaces data
        with patch('backend.context_intelligence.managers.space_state_manager._yabai_query') as mock_query:
            mock_query.side_effect = [
                [{'index': 1, 'name': 'Desktop 1', 'is_current': True, 'is_fullscreen': False, 'display_id': 1}],
                [{'id': 1, 'app': 'Safari', 'title': 'Google', 'space': 1, 'is-native-fullscreen': False, 'is-minimized': False, 'is-hidden': False, 'frame': {'x': 0, 'y': 0, 'w': 1024, 'h': 768}, 'has-focus': True}]
            ]
            
            state_info = await manager.get_space_state(1)
            assert state_info.space_id == 1
            assert state_info.state == SpaceState.ACTIVE
            assert state_info.exists is True
            assert state_info.window_count == 1

    @pytest.mark.asyncio
    async def test_get_space_state_not_exist(self):
        """Test getting space state for non-existent space."""
        manager = self._make_manager()
        
        # Mock _yabai_query to return empty spaces data
        with patch('backend.context_intelligence.managers.space_state_manager._yabai_query') as mock_query:
            mock_query.return_value = []
            
            state_info = await manager.get_space_state(5)
            assert state_info.space_id == 5
            assert state_info.state == SpaceState.NOT_EXIST
            assert state_info.exists is False
