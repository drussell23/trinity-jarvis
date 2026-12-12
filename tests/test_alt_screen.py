# [Ouroboros] Modified by Ouroboros (op=op-01a16a5f-) at 2026-10-23 20:09 UTC
# Reason: `backend/core/ouroboros/ui/alt_screen.py` has no corresponding test module. CREATE `tests/test_alt_screen.py` containing

from __future__ import annotations
import os
import sys
from contextlib import ExitStack
from unittest.mock import patch, MagicMock
import pytest
from backend.core.ouroboros.ui.alt_screen import (
    alt_screen_enabled,
    in_alternate_screen,
    alternate_screen,
)

class TestAltScreenEnabled:
    """test_alt_screen_enabled"""

    def test_returns_false_when_env_var_is_0(self):
        with patch.dict(os.environ, {"JARVIS_ALT_SCREEN_BOOT": "0"}):
            assert alt_screen_enabled() is False

    def test_returns_false_when_env_var_is_false(self):
        with patch.dict(os.environ, {"JARVIS_ALT_SCREEN_BOOT": "false"}):
            assert alt_screen_enabled() is False

    def test_returns_false_when_env_var_is_no(self):
        with patch.dict(os.environ, {"JARVIS_ALT_SCREEN_BOOT": "no"}):
            assert alt_screen_enabled() is False

    def test_returns_false_when_env_var_is_off(self):
        with patch.dict(os.environ, {"JARVIS_ALT_SCREEN_BOOT": "off"}):
            assert alt_screen_enabled() is False

    def test_returns_true_when_env_var_is_not_set(self):
        with patch.dict(os.environ, {}, clear=True):
            # Mock fullscreen_enabled to return True
            with patch("backend.core.ouroboros.battle_test.bipartite_layout.fullscreen_enabled", return_value=True):
                assert alt_screen_enabled() is True

    def test_returns_true_when_env_var_is_set_to_non_zero(self):
        with patch.dict(os.environ, {"JARVIS_ALT_SCREEN_BOOT": "1"}):
            # Mock fullscreen_enabled to return True
            with patch("backend.core.ouroboros.battle_test.bipartite_layout.fullscreen_enabled", return_value=True):
                assert alt_screen_enabled() is True

    def test_returns_false_when_fullscreen_enabled_returns_false(self):
        with patch.dict(os.environ, {}, clear=True):
            # Mock fullscreen_enabled to return False
            with patch("backend.core.ouroboros.battle_test.bipartite_layout.fullscreen_enabled", return_value=False):
                assert alt_screen_enabled() is False

    def test_returns_false_when_fullscreen_enabled_raises(self):
        with patch.dict(os.environ, {}, clear=True):
            # Mock fullscreen_enabled to raise an exception
            with patch("backend.core.ouroboros.battle_test.bipartite_layout.fullscreen_enabled", side_effect=Exception()):
                assert alt_screen_enabled() is False


class TestInAlternateScreen:
    """test_in_alternate_screen"""

    def test_returns_false_when_depth_is_zero(self):
        # Mock _DEPTH to be 0
        with patch("backend.core.ouroboros.ui.alt_screen._DEPTH", 0):
            assert in_alternate_screen() is False

    def test_returns_true_when_depth_is_positive(self):
        # Mock _DEPTH to be positive
        with patch("backend.core.ouroboros.ui.alt_screen._DEPTH", 1):
            assert in_alternate_screen() is True


class TestAlternateScreen:
    """test_alternate_screen"""


    def test_context_manager_yields_false_when_not_entering(self):
        with patch("backend.core.ouroboros.ui.alt_screen._resolve_sequences", return_value=False):
            with patch("backend.core.ouroboros.ui.alt_screen._capture_fd"):
                with patch("backend.core.ouroboros.ui.alt_screen._install_backstops"):
                    with patch("backend.core.ouroboros.ui.alt_screen._write", return_value=True):
                        with alternate_screen() as entered:
                            assert entered is False



