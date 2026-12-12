# [Ouroboros] Modified by Ouroboros (op=op-01a169de-) at 2026-10-23 17:48 UTC
# Reason: `backend/core/ouroboros/terminal_capability.py` has no corresponding test module. CREATE `tests/test_terminal_capability

from __future__ import annotations
import asyncio
import os
import sys
from typing import Optional
import pytest
from unittest.mock import patch, MagicMock

from backend.core.ouroboros.terminal_capability import (
    KeyReleaseSupport,
    terminal_hint,
    probe_key_release_support,
)


def test_import_smoke():
    # Ensure all public symbols can be imported
    assert KeyReleaseSupport
    assert terminal_hint
    assert probe_key_release_support


def test_terminal_hint_no_env_vars():
    with patch.dict(os.environ, {}, clear=True):
        hint = terminal_hint()
        assert isinstance(hint, str)
        assert hint == "unknown"


def test_terminal_hint_with_term_program():
    with patch.dict(os.environ, {"TERM_PROGRAM": "kitty"}):
        hint = terminal_hint()
        assert hint == "kitty"


def test_terminal_hint_with_term():
    with patch.dict(os.environ, {"TERM": "xterm-256color"}):
        hint = terminal_hint()
        assert hint == "xterm-256color"


def test_terminal_hint_with_likely_support():
    for term in ("kitty", "wezterm", "foot", "ghostty"):
        with patch.dict(os.environ, {"TERM": term}):
            hint = terminal_hint()
            assert hint == term


def test_key_release_support_has_release():
    assert KeyReleaseSupport.SUPPORTED.has_release is True
    assert KeyReleaseSupport.FORCED_ON.has_release is True
    assert KeyReleaseSupport.UNSUPPORTED.has_release is False
    assert KeyReleaseSupport.NO_TTY.has_release is False
    assert KeyReleaseSupport.TIMEOUT.has_release is False
    assert KeyReleaseSupport.FORCED_OFF.has_release is False
    assert KeyReleaseSupport.ERROR.has_release is False


class _FakeStdin:
    def __init__(self):
        self._fileno = 0
    def fileno(self):
        return self._fileno

class _FakeStdout:
    def __init__(self):
        self.written = b""
    def write(self, data):
        self.written += data.encode("utf-8") if isinstance(data, str) else data
    def flush(self):
        pass


def test_probe_key_release_support_no_tty():
    with patch("sys.__stdin__", new_callable=_FakeStdin), \
         patch("sys.__stdout__", new_callable=_FakeStdout), \
         patch("backend.core.ouroboros.terminal_capability._is_real_tty", return_value=False):
        verdict, telemetry = probe_key_release_support()
        assert verdict is KeyReleaseSupport.NO_TTY
        assert telemetry["reason"] == "not_a_tty"












def test_probe_key_release_support_forced_on():
    with patch.dict(os.environ, {"JARVIS_PTT_KEY_RELEASE_SUPPORTED": "1"}):
        verdict, telemetry = probe_key_release_support()
        assert verdict is KeyReleaseSupport.FORCED_ON
        assert telemetry["reason"] == "env_override"


def test_probe_key_release_support_forced_off():
    with patch.dict(os.environ, {"JARVIS_PTT_KEY_RELEASE_SUPPORTED": "0"}):
        verdict, telemetry = probe_key_release_support()
        assert verdict is KeyReleaseSupport.FORCED_OFF
        assert telemetry["reason"] == "env_override"
