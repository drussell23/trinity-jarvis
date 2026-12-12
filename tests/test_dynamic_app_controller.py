# [Ouroboros] Modified by Ouroboros (op=op-01a1355f-) at 2026-10-13 13:11 UTC
# Reason: [auto] uncovered_module: test_dynamic_app_controller.py  `backend/system_control/dynamic_app_controller.py` has no corre

from __future__ import annotations
import asyncio
import os
import subprocess
import plistlib
from pathlib import Path
import pytest
from unittest.mock import patch, MagicMock

# Import the module under test
class _FakePlistLib:
    def load(self, f):
        return {'CFBundleIdentifier': 'com.test.app', 'CFBundleDisplayName': 'Test App'}


class _FakeSubprocess:
    def run(self, *args, **kwargs):
        class R:
            returncode = 0
            stdout = ''
            stderr = ''
        return R()


def test_import_smoke_test():
    """Ensure the module can be imported without errors."""
    from backend.system_control.dynamic_app_controller import DynamicAppController, get_dynamic_app_controller
    assert DynamicAppController is not None
    assert get_dynamic_app_controller is not None


def test_singleton_pattern():
    """Test that DynamicAppController follows singleton pattern."""
    from backend.system_control.dynamic_app_controller import DynamicAppController
    
    controller1 = DynamicAppController()
    controller2 = DynamicAppController()
    
    assert controller1 is controller2




def test_find_app_by_name_fuzzy_matching():
    """Test fuzzy name matching functionality."""
    from backend.system_control.dynamic_app_controller import DynamicAppController
    
    controller = DynamicAppController()
    controller._scanned = True          # this catalog is given: no scan of the real /Applications replaces it
    
    # Add a test app to cache
    controller.installed_apps_cache['testapp'] = {
        'name': 'Test App',
        'path': '/Applications/Test.app',
        'bundle_id': 'com.test.app',
        'actual_name': 'TestApp'
    }
    
    # Test exact match
    result = controller.find_app_by_name('testapp')
    assert result is not None
    assert result['name'] == 'Test App'
    
    # Test fuzzy match
    result = controller.find_app_by_name('test app')
    assert result is not None
    assert result['name'] == 'Test App'




# is_app_running / get_all_running_apps / open_app_by_name were deleted
# (2026-11-25): they ran osascript and open as blocking processes on the event
# loop; opening goes through the one opener (core.desktop_open) --
# tests/core/test_loop_blockers_policy_apps_spawn.py.


def test_get_app_suggestions():
    """Test get_app_suggestions functionality."""
    from backend.system_control.dynamic_app_controller import DynamicAppController
    
    controller = DynamicAppController()
    controller._scanned = True          # this catalog is given: no scan of the real /Applications replaces it
    
    # Add some apps to cache
    controller.installed_apps_cache['testapp'] = {
        'name': 'Test App',
        'path': '/Applications/Test.app',
        'bundle_id': 'com.test.app',
        'actual_name': 'TestApp'
    }
    
    controller.installed_apps_cache['anotherapp'] = {
        'name': 'Another App',
        'path': '/Applications/Another.app',
        'bundle_id': 'com.another.app',
        'actual_name': 'AnotherApp'
    }
    
    # Test suggestions with partial match
    suggestions = controller.get_app_suggestions('test')
    assert len(suggestions) >= 1


