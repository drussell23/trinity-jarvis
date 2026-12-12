# [Ouroboros] Modified by Ouroboros (op=op-01a127be-) at 2026-10-10 21:36 UTC
# Reason: `backend/tests/conftest.py` has no corresponding test module. CREATE `tests/test_conftest.py` containing focused tests f

from __future__ import annotations
import os
import subprocess
from unittest.mock import patch
import pytest
from backend.tests.conftest import (
    _launch_allowed,
    _is_gui_launch,
    _no_desktop_actuation,
)

class FakeCompletedProcess:
    def __init__(self):
        self.returncode = 0
        self.stdout = b""
        self.stderr = b""

def test__launch_allowed_false_by_default():
    assert _launch_allowed() is False

def test__launch_allowed_true_with_env_var():
    with patch.dict(os.environ, {"JARVIS_TEST_ALLOW_APP_LAUNCH": "1"}):
        assert _launch_allowed() is True

def test__launch_allowed_true_with_variants():
    for val in ("true", "yes", "on"):
        with patch.dict(os.environ, {"JARVIS_TEST_ALLOW_APP_LAUNCH": val}):
            assert _launch_allowed() is True

def test__is_gui_launch_str_open_a():
    assert _is_gui_launch("open -a Weather.app") is True

def test__is_gui_launch_bytes_open_a():
    assert _is_gui_launch(b"open -a Weather.app") is True

def test__is_gui_launch_list_open_a():
    assert _is_gui_launch(["open", "-a", "Weather.app"]) is True

def test__is_gui_launch_not_open_a_str():
    assert _is_gui_launch("ls -la") is False

def test__is_gui_launch_not_open_a_bytes():
    assert _is_gui_launch(b"ls -la") is False

def test__is_gui_launch_not_open_a_list():
    assert _is_gui_launch(["ls", "-la"]) is False

def test__is_gui_launch_empty_args():
    assert _is_gui_launch([]) is False

def test__is_gui_launch_no_args():
    assert _is_gui_launch(None) is False

