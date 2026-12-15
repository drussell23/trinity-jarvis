# [Ouroboros] Modified by Ouroboros (op=op-01a13598-) at 2026-10-13 14:15 UTC
# Reason: [auto] uncovered_module: test_apps.py  `backend/core_contexts/tools/apps.py` has no corresponding test module. CREATE `t

from __future__ import annotations
import asyncio
import dataclasses
import logging
import os
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.core_contexts.tools.apps import (
    AppInfo,
    SwitchResult,
    SpatialContext,
    open_app,
    activate_app,
    list_running_apps,
    check_app_installed,
    get_spatial_context,
    switch_to_app,
    find_app_window,
)



def _inventory(answer):
    """The inventory service's module, its class held to the real one's surface
    (create_autospec: _check_app keeps its signature and stays async). *answer*:
    what _check_app returns, or an exception it raises."""
    import types
    from unittest.mock import create_autospec
    from backend.neural_mesh.agents.app_inventory_service import AppInventoryService
    cls = create_autospec(AppInventoryService)
    if isinstance(answer, BaseException):
        cls.return_value._check_app.side_effect = answer
    else:
        cls.return_value._check_app.return_value = answer
    return types.SimpleNamespace(AppInventoryService=cls)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """What is installed is what a test says: its own Applications folder,
    never this machine's. Call it with an app's name to install it."""
    from backend.core_contexts.tools import apps
    folder = tmp_path / "Applications"
    folder.mkdir()
    monkeypatch.setattr(apps, "_app_search_dirs", lambda: [folder])

    def install(name: str):
        (folder / f"{name}.app").mkdir()
    return install

@pytest.mark.asyncio
class TestAppsTools:
    """Test suite for apps tools module."""

    async def test_open_app_success(self):
        """Test open_app function with successful execution."""
        mock_proc = AsyncMock()
        mock_proc.wait.return_value = 0
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await open_app("Safari")
            assert result is True

    async def test_open_app_failure(self):
        """Test open_app function with failed execution."""
        mock_proc = AsyncMock()
        mock_proc.wait.return_value = 1
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await open_app("Safari")
            assert result is False

    async def test_open_app_timeout(self):
        """Test open_app function with timeout."""
        mock_proc = AsyncMock()
        mock_proc.wait.side_effect = asyncio.TimeoutError()
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await open_app("Safari")
            assert result is False

    async def test_open_app_exception(self):
        """Test open_app function with exception."""
        with patch("asyncio.create_subprocess_exec", side_effect=Exception("Error")):
            result = await open_app("Safari")
            assert result is False

    async def test_activate_app_success(self):
        """Test activate_app function with successful execution."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"", b"")
        mock_proc.returncode = 0
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await activate_app("Safari")
            assert result is True

    async def test_activate_app_failure(self):
        """Test activate_app function with failed execution."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"", b"Error")
        mock_proc.returncode = 1
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await activate_app("Safari")
            assert result is False

    async def test_activate_app_timeout(self):
        """Test activate_app function with timeout."""
        mock_proc = AsyncMock()
        mock_proc.communicate.side_effect = asyncio.TimeoutError()
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await activate_app("Safari")
            assert result is False

    async def test_activate_app_exception(self):
        """Test activate_app function with exception."""
        with patch("asyncio.create_subprocess_exec", side_effect=Exception("Error")):
            result = await activate_app("Safari")
            assert result is False

    async def test_list_running_apps_success(self):
        """Test list_running_apps function with successful execution."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"Chrome, Safari, Terminal", b"")
        mock_proc.returncode = 0
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await list_running_apps()
            assert result == ["Chrome", "Safari", "Terminal"]

    async def test_list_running_apps_empty(self):
        """Test list_running_apps function with empty result."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"", b"")
        mock_proc.returncode = 0
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await list_running_apps()
            assert result == []

    async def test_list_running_apps_failure(self):
        """Test list_running_apps function with failed execution."""
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b"", b"")
        mock_proc.returncode = 1
        
        with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
            result = await list_running_apps()
            assert result == []

    async def test_list_running_apps_timeout(self):
        """Test list_running_apps function with timeout."""
        with patch("asyncio.create_subprocess_exec", side_effect=asyncio.TimeoutError()):
            result = await list_running_apps()
            assert result == []

    async def test_list_running_apps_exception(self):
        """Test list_running_apps function with exception."""
        with patch("asyncio.create_subprocess_exec", side_effect=Exception("Error")):
            result = await list_running_apps()
            assert result == []


    async def test_check_app_installed_not_found(self, installed):
        """The service's "not found" is the answer, even with an app of that name on disk."""
        installed("NonExistentApp")
        with patch("importlib.import_module", return_value=_inventory({"found": False})):
            assert await check_app_installed("NonExistentApp") is None

    async def test_check_app_installed_found_by_the_service(self, installed):
        found = {"found": True, "app_name": "Safari", "bundle_id": "com.apple.Safari",
                 "path": "/Applications/Safari.app", "is_running": True, "window_count": 2}
        module = _inventory(found)
        with patch("importlib.import_module", return_value=module):
            info = await check_app_installed("safari")
        assert (info.name, info.bundle_id, info.is_running, info.window_count) == ("Safari", "com.apple.Safari", True, 2)
        module.AppInventoryService.return_value._check_app.assert_awaited_once_with(
            {"action": "check_app", "app_name": "safari"})

    async def test_check_app_installed_import_error(self, installed):
        """No inventory service: what is on disk answers."""
        with patch("importlib.import_module", side_effect=ImportError()):
            assert await check_app_installed("Safari") is None
            installed("Safari")
            info = await check_app_installed("Safari")
        assert info is not None and info.name == "Safari" and info.path.endswith("Safari.app")

    async def test_check_app_installed_exception(self, installed):
        """A service that fails: what is on disk answers."""
        module = _inventory(Exception("Error"))
        with patch("importlib.import_module", return_value=module):
            assert await check_app_installed("Safari") is None
            installed("Safari")
            info = await check_app_installed("Safari")
        assert info is not None and info.name == "Safari"
        module.AppInventoryService.return_value._check_app.assert_awaited()

    async def test_get_spatial_context_success(self):
        """Test get_spatial_context function with successful execution."""
        mock_ctx = MagicMock()
        mock_ctx.focused_app = "Safari"
        mock_ctx.current_space_id = 1
        mock_ctx.total_spaces = 3
        mock_ctx.app_locations = {"Safari": [1, 2]}
        mock_ctx.total_windows = 5
        
        mock_get_ctx = AsyncMock(return_value=mock_ctx)
        
        with patch("importlib.import_module", return_value=MagicMock(get_current_context=mock_get_ctx)):
            result = await get_spatial_context()
            assert isinstance(result, SpatialContext)
            assert result.focused_app == "Safari"
            assert result.current_space == 1
            assert result.total_spaces == 3
            assert result.app_locations == {"Safari": [1, 2]}
            assert result.window_count == 5


    async def test_switch_to_app_success(self):
        """Test switch_to_app function with successful execution."""
        mock_op = MagicMock()
        mock_op.result.value = "success"
        mock_op.app_name = "Safari"
        mock_op.from_space = 1
        mock_op.to_space = 2
        mock_op.execution_time_ms = 100.0
        
        mock_switch_fn = AsyncMock(return_value=mock_op)
        
        with patch("importlib.import_module", return_value=MagicMock(switch_to_app_smart=mock_switch_fn)):
            result = await switch_to_app("Safari")
            assert isinstance(result, SwitchResult)
            assert result.success is True
            assert result.app_name == "Safari"
            assert result.from_space == 1
            assert result.to_space == 2
            assert result.duration_ms == 100.0


    async def test_find_app_window_found(self):
        """Test find_app_window function with app found."""
        mock_ctx = SpatialContext(
            focused_app="Safari",
            current_space=1,
            total_spaces=3,
            app_locations={"Safari": [1, 2]},
            window_count=5
        )
        
        with patch("backend.core_contexts.tools.apps.get_spatial_context", return_value=mock_ctx):
            result = await find_app_window("Safari")
            assert result["found"] is True
            assert result["app_name"] == "Safari"
            assert result["spaces"] == [1, 2]
            assert result["is_focused"] is True
            assert result["current_space"] == 1

    async def test_find_app_window_not_found(self):
        """Test find_app_window function with app not found."""
        mock_ctx = SpatialContext(
            focused_app="Chrome",
            current_space=1,
            total_spaces=3,
            app_locations={"Safari": [1, 2]},
            window_count=5
        )
        
        with patch("backend.core_contexts.tools.apps.get_spatial_context", return_value=mock_ctx):
            result = await find_app_window("Firefox")
            assert result["found"] is False
            assert result["app_name"] == "Firefox"
            assert result["spaces"] == []
            assert result["is_focused"] is False
            assert result["current_space"] == 1


def test_the_app_folders_are_the_systems_then_the_users(monkeypatch, tmp_path):
    """Where installed apps are looked for: the system's two folders, then the
    user's own Applications folder under their home."""
    import pathlib
    from backend.core_contexts.tools import apps
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path))
    assert apps._app_search_dirs() == [pathlib.Path("/Applications"), pathlib.Path("/System/Applications"),
                                       tmp_path / "Applications"]
