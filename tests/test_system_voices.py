# [Ouroboros] Modified by Ouroboros (op=op-01a168b4-) at 2026-10-23 12:23 UTC
# Reason: `backend/core/system_voices.py` has no corresponding test module. CREATE `tests/test_system_voices.py` containing focuse

"""Tests for backend/core/system_voices.py.

This module tests the public interface of system voices, focusing on:
- Import smoke test
- The `voice_catalog_raw` function's behavior under normal and error conditions
- Edge cases like force-refreshing and concurrent access
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Optional

import pytest

# Test imports
from backend.core.system_voices import (
    SYSTEM_VOICES_SCHEMA_VERSION,
    reset_for_tests,
    voice_catalog_raw,
)

class _FakeCompletedProcess:
    """Helper for mocking subprocess.CompletedProcess."""
    def __init__(self, returncode: int, stdout: str = ""):
        self.returncode = returncode
        self.stdout = stdout


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    # These tests are about the lookup. A machine without `say` is not asked at all
    # (None, for good -- since 2026-12-27), so the lookup is made to exist on every platform.
    monkeypatch.setattr("backend.core.system_voices._say_present", lambda: True)
    reset_for_tests()
    yield
    reset_for_tests()


@pytest.mark.parametrize("env_var,value", [
    ("JARVIS_VOICE_CATALOG_TIMEOUT_S", "1.5"),
    ("JARVIS_VOICE_CATALOG_TIMEOUT_S", "0"),
    ("JARVIS_VOICE_CATALOG_TIMEOUT_S", "999"),
    ("JARVIS_VOICE_CATALOG_TIMEOUT_S", "not_a_number"),
])
def test_timeout_s(env_var, value, monkeypatch):
    monkeypatch.setenv(env_var, value)

    # We're not testing the internal logic of _timeout_s,
    # just that it returns a float in expected bounds
    from backend.core.system_voices import _timeout_s

    timeout = _timeout_s()
    assert isinstance(timeout, float)
    assert 0.5 <= timeout <= 60.0


def test_import_smoke_test():
    # The module should import without error.
    # This checks for syntax errors or missing dependencies.
    from backend.core.system_voices import (
        SYSTEM_VOICES_SCHEMA_VERSION,
        reset_for_tests,
        voice_catalog_raw,
    )

    assert SYSTEM_VOICES_SCHEMA_VERSION == "system_voices.1"


def test_voice_catalog_raw_first_call(monkeypatch):
    # Mock run_bounded to simulate a successful call.
    mock_result = _FakeCompletedProcess(returncode=0, stdout="mock voice data")

    monkeypatch.setattr(
        "backend.core.bounded_subprocess.run_bounded", lambda *a, **k: mock_result
    )

    result = voice_catalog_raw()
    assert result == "mock voice data"


def test_voice_catalog_raw_second_call_cached(monkeypatch):
    # First call caches the result.
    mock_result = _FakeCompletedProcess(returncode=0, stdout="cached voice data")
    monkeypatch.setattr(
        "backend.core.bounded_subprocess.run_bounded", lambda *a, **k: mock_result
    )

    first_result = voice_catalog_raw()
    second_result = voice_catalog_raw()  # Should be cached.

    assert first_result == "cached voice data"
    assert second_result == "cached voice data"


def test_voice_catalog_raw_force_refresh(monkeypatch):
    # Test that force=True bypasses cache.
    mock_calls = []

    def mock_run_bounded(*args, **kwargs):
        mock_calls.append((args, kwargs))
        return _FakeCompletedProcess(returncode=0, stdout=f"call_{len(mock_calls)}")

    monkeypatch.setattr("backend.core.bounded_subprocess.run_bounded", mock_run_bounded)

    result1 = voice_catalog_raw()
    result2 = voice_catalog_raw(force=True)  # Should re-call.

    assert len(mock_calls) == 2
    assert result1 == "call_1"
    assert result2 == "call_2"


def test_voice_catalog_raw_timeout_failure(monkeypatch):
    monkeypatch.setattr(
        "backend.core.bounded_subprocess.run_bounded", lambda *a, **k: None  # timeout
    )

    result = voice_catalog_raw()
    assert result is None




def test_voice_catalog_raw_exception(monkeypatch):
    # Mock run_bounded to raise an exception.
    def raising_run_bounded(*args, **kwargs):
        raise RuntimeError("test exception")

    monkeypatch.setattr(
        "backend.core.bounded_subprocess.run_bounded", raising_run_bounded
    )

    result = voice_catalog_raw()
    assert result is None




def test_concurrent_access(monkeypatch):
    # Ensure thread safety with concurrent calls
    mock_calls = []
    results = []

    def mock_run_bounded(*args, **kwargs):
        mock_calls.append((args, kwargs))
        return _FakeCompletedProcess(returncode=0, stdout="concurrent test")

    monkeypatch.setattr("backend.core.bounded_subprocess.run_bounded", mock_run_bounded)

    def call_voice_catalog_raw():
        result = voice_catalog_raw()
        results.append(result)

    threads = [threading.Thread(target=call_voice_catalog_raw) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 5
    for r in results:
        assert r == "concurrent test"

    # Only one call should have happened (caching)
    assert len(mock_calls) == 1
