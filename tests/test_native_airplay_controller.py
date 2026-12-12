# [Ouroboros] Modified by Ouroboros (op=op-01a16d50-) at 2026-10-24 09:51 UTC
# Reason: `backend/display/native/native_airplay_controller.py` has no corresponding test module. CREATE `tests/test_native_airpla

import asyncio
import json
import logging
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch, call

from backend.display.native.native_airplay_controller import (
    ConnectionMethod,
    ConnectionResult,
    DisplayDevice,
    SwiftBridgeManager,
    NativeAirPlayController,
)


class TestSwiftBridgeManager:
    def setup_method(self):
        self.swift_file = Path("/fake/swift_file.swift")
        self.config_file = Path("/fake/config.json")
        self.bridge_manager = SwiftBridgeManager(self.swift_file, self.config_file)












class TestNativeAirPlayController:
    def setup_method(self):
        self.controller = NativeAirPlayController()

    def test_init(self):
        assert self.controller.module_dir is not None
        assert self.controller.swift_file is not None
        assert self.controller.config_file is not None
        assert self.controller.is_compiled is False
        assert self.controller.connection_stats is not None

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.ensure_compiled")
    async def test_initialize_success(self, mock_ensure_compiled):
        mock_ensure_compiled.return_value = True
        result = await self.controller.initialize()
        assert result is True
        assert self.controller.is_compiled is True

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.ensure_compiled")
    async def test_initialize_failure(self, mock_ensure_compiled):
        mock_ensure_compiled.return_value = False
        result = await self.controller.initialize()
        assert result is False
        assert self.controller.is_compiled is False

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.execute")
    async def test_discover_displays_success(self, mock_execute):
        mock_execute.return_value = [
            {
                "id": "display1",
                "name": "Display 1",
                "type": "AppleTV",
                "is_available": True,
                "metadata": {}
            }
        ]
        result = await self.controller.discover_displays()
        assert len(result) == 1
        assert result[0].name == "Display 1"

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.execute")
    async def test_discover_displays_no_displays(self, mock_execute):
        mock_execute.return_value = []
        result = await self.controller.discover_displays()
        assert len(result) == 0

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.execute")
    async def test_discover_displays_exception(self, mock_execute):
        mock_execute.side_effect = Exception("Test error")
        result = await self.controller.discover_displays()
        assert len(result) == 0

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.execute")
    async def test_connect_success(self, mock_execute):
        mock_execute.return_value = {
            "success": True,
            "message": "Connected to Display 1",
            "method": "menu_bar_click",
            "duration": 2.5,
            "fallbackUsed": False
        }
        result = await self.controller.connect("Display 1")
        assert result.success is True
        assert result.message == "Connected to Display 1"
        assert result.method == "menu_bar_click"
        assert result.duration == 2.5
        assert result.fallback_used is False

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.execute")
    async def test_connect_failure(self, mock_execute):
        mock_execute.return_value = {
            "success": False,
            "message": "Connection failed",
            "method": "none"
        }
        result = await self.controller.connect("Display 1")
        assert result.success is False
        assert result.message == "Connection failed"
        assert result.method == "none"

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.execute")
    async def test_connect_exception(self, mock_execute):
        mock_execute.side_effect = Exception("Test exception")
        result = await self.controller.connect("Display 1")
        assert result.success is False
        assert "Exception:" in result.message

    @patch("backend.display.native.native_airplay_controller.SwiftBridgeManager.ensure_compiled")
    async def test_connect_bridge_not_compiled(self, mock_ensure_compiled):
        mock_ensure_compiled.return_value = False
        result = await self.controller.connect("Display 1")
        assert result.success is False
        assert "Native bridge unavailable" in result.message

    def test_get_stats(self):
        stats = self.controller.get_stats()
        assert "total_attempts" in stats
        assert "successful" in stats
        assert "failed" in stats
        assert "by_method" in stats



def test_import_smoke():
    """Test that the module can be imported without errors."""
    assert NativeAirPlayController is not None
    assert SwiftBridgeManager is not None
    assert ConnectionMethod is not None
    assert ConnectionResult is not None
    assert DisplayDevice is not None