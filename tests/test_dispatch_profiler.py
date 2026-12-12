# [Ouroboros] Modified by Ouroboros (op=op-01a16aa9-) at 2026-10-23 21:30 UTC
# Reason: `backend/core/ouroboros/telemetry/dispatch_profiler.py` has no corresponding test module. CREATE `tests/test_dispatch_pr

from __future__ import annotations
import asyncio
import logging
import os
from collections import deque
from dataclasses import dataclass
from typing import List, Optional
import backend.core.ouroboros.telemetry.dispatch_profiler as dp

class _FakeLogger:
    """Records log calls; returns a scripted result."""

    def __init__(self, result=None):
        self.calls: List[tuple] = []
        self._result = result

    def log(self, level, msg, *args):
        self.calls.append((level, msg, args))
        return self._result

    def info(self, msg, *args):
        self.calls.append((logging.INFO, msg, args))
        return self._result

    def warning(self, msg, *args):
        self.calls.append((logging.WARNING, msg, args))
        return self._result


class _FakeTime:
    """Records time calls; returns a scripted result."""

    def __init__(self, result=0.0):
        self.calls: List[tuple] = []
        self._result = result

    def monotonic(self):
        self.calls.append(());
        return self._result

    def time(self):
        self.calls.append(());
        return self._result


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)

def test_import_smoke_test():
    # Smoke test: ensure the module can be imported without errors
    assert dp.is_enabled is not None
    assert dp.op_session is not None
    assert dp.dispatch_stage is not None
    assert dp.record_stage is not None
    assert dp.get_recent_op_summaries is not None
    assert dp.reset_for_tests is not None

def test_is_enabled_default_false():
    # Test default behavior (disabled)
    os.environ.pop(dp._ENABLED_ENV, None)
    assert dp.is_enabled() is False

def test_is_enabled_env_var_true():
    # Test with various true values
    for val in ('1', 'true', 'yes', 'on'):
        os.environ[dp._ENABLED_ENV] = val
        assert dp.is_enabled() is True

def test_is_enabled_env_var_false():
    # Test with various false values
    for val in ('0', 'false', 'no', 'off', ''):
        os.environ[dp._ENABLED_ENV] = val
        assert dp.is_enabled() is False



def test_dispatch_stage_disabled_noops(monkeypatch):
    # Test that dispatch_stage does nothing when disabled
    monkeypatch.setenv(dp._ENABLED_ENV, "false")
    
    # Mock logger to ensure no calls are made
    fake_logger = _FakeLogger()
    monkeypatch.setattr(dp, 'logger', fake_logger)
    
    async def run_test():
        async with dp.dispatch_stage("TEST_STAGE", op_id="test", model_id="model"):
            pass  # Should not raise or log anything
    
    _run(run_test())
    assert len(fake_logger.calls) == 0


def test_record_stage_disabled_noops(monkeypatch):
    # Test that record_stage does nothing when disabled
    monkeypatch.setenv(dp._ENABLED_ENV, "false")
    
    # Mock logger to ensure no calls are made
    fake_logger = _FakeLogger()
    monkeypatch.setattr(dp, 'logger', fake_logger)
    
    dp.record_stage("TEST_STAGE", op_id="test", model_id="model", duration_ms=100.0)
    assert len(fake_logger.calls) == 0



