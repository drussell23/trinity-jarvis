"""Page-ins are thrashing only while the kernel is reclaiming memory.

2026-11-16 18:26:47: a boot loading its models paged in at ~2900 pages/s
(EMA ~5200) with 64% of memory free and the kernel at NORMAL. The counter
counts every page read from disk, first reads included, so the quantizer
declared "emergency" thrashing, the gauge went "critical", and the ghost
display and its hands were skipped "for memory pressure". A page can only be
RE-read after it was evicted, and nothing is evicted while the kernel says
NORMAL.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from backend.core import memory_quantizer as mq_mod
from backend.core.memory_quantizer import MemoryPressure, MemoryQuantizer

#: The boot's own reading: raw and smoothed page-ins per second.
BOOT_RAW, BOOT_EMA = 2922.0, 5233.0


def _quantizer(pressure, state="healthy"):
    q = MemoryQuantizer.__new__(MemoryQuantizer)
    q._thrash_state = state
    q._thrash_callbacks, q._recovery_callbacks = [], []
    q._thrash_warning_since = q._thrash_emergency_since = q._thrash_recovery_since = 0.0
    q._pagein_rate, q._pagein_rate_ema = BOOT_RAW, BOOT_EMA
    q.current_metrics = None if pressure is None else types.SimpleNamespace(
        pressure=pressure, tier=mq_mod.MemoryTier.ABUNDANT)
    return q


def _settle(q, clock, monkeypatch, seconds):
    """Judge the same reading as time passes, as the monitor loop does."""
    now = [clock]
    monkeypatch.setattr(mq_mod.time, "time", lambda: now[0])
    for _ in range(int(seconds) + 2):
        asyncio.run(q._check_thrash_state())
        now[0] += 1.0


def test_reading_files_with_the_kernel_at_normal_is_not_thrashing(monkeypatch):
    q = _quantizer(MemoryPressure.NORMAL)
    _settle(q, 1000.0, monkeypatch, mq_mod.THRASH_EMERGENCY_SUSTAINED_SECONDS)
    assert q.thrash_state == "healthy"


@pytest.mark.parametrize("pressure", [MemoryPressure.WARN, MemoryPressure.CRITICAL])
def test_the_same_paging_while_the_kernel_reclaims_is_thrashing(monkeypatch, pressure):
    q = _quantizer(pressure)
    _settle(q, 1000.0, monkeypatch, mq_mod.THRASH_EMERGENCY_SUSTAINED_SECONDS)
    assert q.thrash_state == "emergency"


def test_before_any_reading_paging_still_counts(monkeypatch):
    """No pressure reading yet: eviction cannot be ruled out."""
    q = _quantizer(None)
    _settle(q, 1000.0, monkeypatch, mq_mod.THRASH_EMERGENCY_SUSTAINED_SECONDS)
    assert q.thrash_state == "emergency"


def test_thrashing_recovers_through_the_sustained_wait_once_the_kernel_is_normal(monkeypatch):
    q = _quantizer(MemoryPressure.NORMAL, state="emergency")
    now = [1000.0]
    monkeypatch.setattr(mq_mod.time, "time", lambda: now[0])
    asyncio.run(q._check_thrash_state())
    assert q.thrash_state == "emergency"                 # not at once: recovery is sustained
    now[0] += mq_mod.THRASH_RECOVERY_SUSTAINED_SECONDS + 1
    asyncio.run(q._check_thrash_state())
    assert q.thrash_state == "healthy"


def test_the_gauge_is_not_critical_for_reading_files(monkeypatch):
    """The boot's whole picture: 36% in use, kernel NORMAL, models loading."""
    q = _quantizer(MemoryPressure.NORMAL)
    _settle(q, 1000.0, monkeypatch, mq_mod.THRASH_EMERGENCY_SUSTAINED_SECONDS)
    q._tier_measured = False
    policy = mq_mod.host_pressure_policy(16.0)
    tier = q._calculate_tier_macos(MemoryPressure.NORMAL, 36.0, policy)
    assert tier.severity < mq_mod.MemoryTier.CONSTRAINED.severity
