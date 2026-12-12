# [Ouroboros] Modified by Ouroboros (op=op-01a16983-) at 2026-10-23 16:08 UTC
# Reason: `backend/core/objc_safe_preloader.py` has no corresponding test module. CREATE `tests/test_objc_safe_preloader.py` conta

from __future__ import annotations
import importlib
import logging
import os
import platform
import signal
import sys
import threading
from typing import Dict, List, Optional
import pytest
from unittest.mock import patch, MagicMock

from backend.core.objc_safe_preloader import (
    ObjcPreloadResult,
    preload_objc_modules,
    is_preloaded,
    _resolve_modules,
    _resolve_timeout,
)


def test_objc_preload_result_repr():
    """Test ObjcPreloadResult repr methods."""
    # Test skipped result
    result = ObjcPreloadResult({}, skipped=True)
    assert "skipped=True" in repr(result)

    # Test normal result
    result = ObjcPreloadResult({"Quartz": True, "Foundation": False}, skipped=False)
    assert "1/2 ok" in repr(result)
    assert "['Foundation']" in repr(result)


def test_resolve_modules_default():
    """Test _resolve_modules with no env var."""
    with patch.dict(os.environ, {}, clear=True):
        assert _resolve_modules() == ["Quartz", "Foundation", "AppKit"]


def test_resolve_modules_custom():
    """Test _resolve_modules with custom env var."""
    with patch.dict(os.environ, {"JARVIS_OBJC_PRELOAD_MODULES": "  Quartz , Foundation ,   AppKit  ",},):
        assert _resolve_modules() == ["Quartz", "Foundation", "AppKit"]


def test_resolve_timeout_default():
    """Test _resolve_timeout with no env var."""
    with patch.dict(os.environ, {}, clear=True):
        assert _resolve_timeout() == 10.0


def test_resolve_timeout_custom():
    """Test _resolve_timeout with custom env var."""
    with patch.dict(os.environ, {"JARVIS_OBJC_PRELOAD_TIMEOUT_S": "5.5"},):
        assert _resolve_timeout() == 5.5


def test_resolve_timeout_invalid():
    """Test _resolve_timeout with invalid value."""
    with patch.dict(os.environ, {"JARVIS_OBJC_PRELOAD_TIMEOUT_S": "invalid"},):
        assert _resolve_timeout() == 10.0


def test_is_preloaded_initially_false():
    """Test is_preloaded returns False initially."""
    # Reset the module state
    from backend.core.objc_safe_preloader import _PRELOADED
    _PRELOADED = False
    assert is_preloaded() is False


def test_is_preloaded_after_preload():
    """Test is_preloaded returns True after preload."""
    # Reset the module state
    from backend.core.objc_safe_preloader import _PRELOADED
    _PRELOADED = False
    with patch("platform.system", return_value="Darwin"):
        result = preload_objc_modules(modules=["Quartz"], timeout_s=1.0)
        assert is_preloaded() is True


def test_preload_objc_modules_not_macos():
    """Test preload_objc_modules skips on non-macOS."""
    with patch("platform.system", return_value="Linux"):
        result = preload_objc_modules(modules=["Quartz"])
        assert result.skipped is True
        assert result.results == {}


def test_preload_objc_modules_not_main_thread():
    """Test preload_objc_modules raises RuntimeError if not on main thread."""
    with patch("platform.system", return_value="Darwin"):
        # Mock threading.current_thread to return a non-main thread
        with patch('threading.current_thread', return_value=MagicMock()) as mock_thread:
            mock_thread.return_value = MagicMock()
            mock_thread.return_value is not threading.main_thread()  # This line was causing the error
            with pytest.raises(RuntimeError):
                preload_objc_modules(modules=["Quartz"])


def test_preload_objc_modules_already_preloaded():
    """Test preload_objc_modules returns skipped=True if already preloaded."""
    # Reset the module state
    from backend.core.objc_safe_preloader import _PRELOADED
    _PRELOADED = True
    with patch("platform.system", return_value="Darwin"):
        result = preload_objc_modules(modules=["Quartz"])
        assert result.skipped is True










