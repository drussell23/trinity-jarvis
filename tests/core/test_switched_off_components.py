"""What the account has switched off is neither attempted nor counted as failing.

Live boot 2026-11-25 13:19:26 (billing disabled): the VBI health monitor went
healthy -> degraded because the Cloud ECAPA client, refused by the account,
"never succeeded"; and the monitor said "Started" twice (two module objects,
two singletons).
"""
from __future__ import annotations

import asyncio
import importlib
import logging

import pytest

from backend.core import gcp_account_state as gas


class Billing(Exception):
    def __str__(self):
        return "403: This API method requires billing to be enabled"


@pytest.fixture
def refused():
    gas.reset()
    gas.note(Billing(), source="a test")
    yield
    gas.reset()


@pytest.fixture
def open_account():
    gas.reset()
    yield
    gas.reset()


# -- the VBI health monitor ---------------------------------------------------------------------------

@pytest.fixture
def vbi():
    from backend.core import vbi_health_monitor as module
    return module


def test_the_monitor_is_one_module_under_both_names():
    a = importlib.import_module("backend.core.vbi_health_monitor")
    b = importlib.import_module("core.vbi_health_monitor")
    assert a is b and a.get_vbi_health_monitor is b.get_vbi_health_monitor


def test_a_refusing_account_switches_the_cloud_components_off(refused, vbi):
    off = asyncio.run(vbi.switched_off())
    assert set(off) == {"ecapa_client", "cloud_run", "vm_spot"}
    assert all("refuses every call (billing_disabled)" in why for why in off.values())


def test_an_open_account_switches_nothing_off(open_account, vbi):
    assert asyncio.run(vbi.switched_off()) == {}


async def _monitor(vbi):
    monitor = vbi.VBIHealthMonitor()
    for ct in (vbi.ComponentType.ECAPA_CLIENT, vbi.ComponentType.SQLITE):
        await monitor.record_heartbeat(component=ct, health_level=vbi.HealthLevel.HEALTHY)
    return monitor


def test_a_switched_off_component_is_never_degraded_for_a_silent_heartbeat(refused, vbi, caplog):
    async def go():
        monitor = await _monitor(vbi)
        events = []

        async def listen(kind, data):
            events.append((kind, data))
        monitor._event_callbacks.append(listen)
        ct = vbi.ComponentType.ECAPA_CLIENT
        health = monitor._component_health[ct]
        health.grace_period_seconds = 0                           # past grace, never succeeded
        before = health.health_level
        await monitor._handle_stale_heartbeat(ct)
        await monitor._handle_stale_heartbeat(ct)                 # said once
        assert health.health_level == before
        return events
    with caplog.at_level(logging.INFO, logger="jarvis.vbi_health_monitor"):
        events = asyncio.run(go())
    said = [r.getMessage() for r in caplog.records if "switched off" in r.getMessage()]
    assert len(said) == 1                                         # once, not per stale check
    assert [kind for kind, _ in events] == ["component_switched_off"] * 2
    assert {d["component"] for _, d in events} == {"ecapa_client"}
    assert all(d["why"] for _, d in events)
    assert "never succeeded" not in " ".join(r.getMessage() for r in caplog.records)


def _after_silence(vbi, *beats, failed=False):
    """The system's health once a component that sent *beats*, and that nothing has used, went quiet."""
    async def go():
        monitor, ct = vbi.VBIHealthMonitor(), vbi.ComponentType.SQLITE
        for level in beats:
            await monitor.record_heartbeat(component=ct, health_level=level)
        health = monitor._component_health[ct]
        health.grace_period_seconds = 0
        if failed:
            health.record_failure("locked")
        await monitor._handle_stale_heartbeat(ct)
        return monitor._component_health[ct].health_level, (await monitor.get_system_health())["overall_health_raw"]
    return asyncio.run(go())


def test_a_component_registered_well_and_never_used_is_not_degraded(open_account, vbi, caplog):
    """Live 2026-12-31 22:36: healthy -> degraded, for a database registered at boot that no turn had needed."""
    with caplog.at_level(logging.INFO, logger="jarvis.vbi_health_monitor"):
        assert _after_silence(vbi, vbi.HealthLevel.HEALTHY) == (vbi.HealthLevel.HEALTHY, "healthy")
    assert "never succeeded" not in " ".join(r.getMessage() for r in caplog.records)


def test_a_component_registered_unwell_or_gone_quiet_after_beating_is_degraded(open_account, vbi):
    fine, poor = vbi.HealthLevel.HEALTHY, vbi.HealthLevel.DEGRADED
    assert _after_silence(vbi, vbi.HealthLevel.UNKNOWN)[0] == poor        # it never said it was well
    assert _after_silence(vbi, fine, fine)[0] == poor                     # it was beating, and stopped
    assert _after_silence(vbi)[0] == poor                                 # it said nothing at all
    assert _after_silence(vbi, fine, failed=True)[0] == vbi.HealthLevel.UNHEALTHY     # it was used, and failed


def test_switched_off_components_do_not_count_in_the_systems_health(refused, vbi):
    async def go():
        monitor = await _monitor(vbi)
        monitor._component_health[vbi.ComponentType.ECAPA_CLIENT].health_level = vbi.HealthLevel.UNHEALTHY
        return await monitor.get_system_health()
    health = asyncio.run(go())
    assert set(health["switched_off"]) == {"ecapa_client", "cloud_run", "vm_spot"}
    assert health["active_components_count"] == 1                        # sqlite alone
    assert health["overall_health_raw"] not in ("unhealthy", "critical", "degraded")
