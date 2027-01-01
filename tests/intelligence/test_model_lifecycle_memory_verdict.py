"""The model lifecycle manager judges this Mac's memory by the one verdict,
not psutil's percent used (which read "Critical RAM pressure" 38 times with
nothing loaded, 2026-12-06)."""
from __future__ import annotations

import asyncio
import os
from dataclasses import replace

from backend.core import sovereign_state as ss
from backend.intelligence.model_lifecycle_manager import AdaptiveModelLifecycleManager

S = ss.settings()
FREE_AT = ss.act_at(S, "model_lifecycle", "free_at_tier")


def _manager():
    manager = AdaptiveModelLifecycleManager.__new__(AdaptiveModelLifecycleManager)
    manager.local_verdict, manager.freed = None, []

    async def free(backend, gb):
        manager.freed.append((backend, round(gb * 1024)))
        return 0.0

    manager._free_ram = free
    return manager


def _reading(tier: str, headroom: float) -> ss.Reading:
    state = ss.SovereignState(schema_version=1, clock=ss.clock(), generation_seq=1, writer_pid=os.getpid(),
                              writer_boot_session_uuid="b", published_mono_ns=ss.now_ns(), lease_ttl_ns=10**10,
                              pressure_tier=tier, pressure_velocity_mb_s=0.0, wired_gpu_mb=0.0, swap_used_mb=0.0,
                              available_headroom_mb=headroom)
    return ss.Reading(state, tier)


def _tier(level: int) -> str:
    return S.calm_tier if level == 0 else S.tiers[level - 1].name


def _feed(manager, readings):
    async def go():
        last = 0
        for reading in readings:
            last = await manager._on_memory_verdict(reading, S, FREE_AT, last)
        return last
    return asyncio.run(go())


def test_models_are_freed_once_when_the_tier_rises_by_its_deficit():
    manager, at = _manager(), _tier(FREE_AT)
    exit_band = S.tiers[FREE_AT - 1].exit_above_mb
    held = _reading(at, exit_band - 500)
    _feed(manager, [_reading(S.calm_tier, 9000), held, held, replace(held)])
    assert manager.freed == [("local", 500)]                 # once per rise, not each sample


def test_a_calm_or_low_tier_frees_nothing():
    manager = _manager()
    _feed(manager, [_reading(_tier(level), 9000) for level in range(FREE_AT)])
    assert manager.freed == []


def test_a_stale_verdict_frees_nothing_and_a_new_rise_acts_again():
    manager, at = _manager(), _tier(FREE_AT)
    stale = ss.Reading(None, S.stale_posture, "lease expired")
    _feed(manager, [_reading(at, 0), stale, stale, _reading(at, 0)])
    assert len(manager.freed) == 2 and manager.local_verdict.state is not None


def test_the_idle_sweep_reads_the_verdict_for_this_mac():
    manager = _manager()
    unload_at = ss.act_at(S, "model_lifecycle", "unload_idle_at_tier")
    assert asyncio.run(manager._pressed_for_idle("local"))[0] is False           # no verdict yet
    manager.local_verdict = _reading(_tier(unload_at), 0)
    assert asyncio.run(manager._pressed_for_idle("local"))[0] is True
    manager.local_verdict = _reading(_tier(unload_at - 1), 9000)
    assert asyncio.run(manager._pressed_for_idle("local"))[0] is False
