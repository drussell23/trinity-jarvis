"""What the account or the host has switched off is neither attempted nor counted as failing.

Live boot 2026-11-25 13:15 (billing disabled):
* 13:18:01 "CloudSQL not available for metrics: type object
  'CloudSQLConnectionManager' has no attribute 'get_instance'" -- a method that
  never existed, for a metrics sync that was never written;
* 13:19:26 the VBI health monitor went healthy -> degraded because the Cloud
  ECAPA client and Cloud SQL, both refused by the account, "never succeeded";
  and the monitor said "Started" twice (two module objects, two singletons).
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import logging
from pathlib import Path

import pytest

from backend.core import gcp_account_state as gas

ROOT = Path(__file__).resolve().parents[2]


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


@pytest.fixture
def cloud_sql(monkeypatch):
    """Cloud SQL's one gate, set by the test: None (it answers) or why not."""
    from backend.intelligence import cloud_sql_connection_manager as csm
    state = {"why": None}
    monkeypatch.setattr(csm, "cloud_sql_unavailable", lambda: state["why"])
    return state


# -- (a) the metrics database -----------------------------------------------------------------------------

def _metrics(tmp_path):
    from backend.voice_unlock.metrics_database import MetricsDatabase
    return MetricsDatabase(sqlite_path=str(tmp_path / "metrics.db"), use_cloud_sql=True)


def test_metrics_ask_the_cloud_sql_gate_and_say_why_they_stay_local(tmp_path, cloud_sql, caplog):
    cloud_sql["why"] = "not_configured"
    with caplog.at_level(logging.INFO):
        db = _metrics(tmp_path)
    assert db.use_cloud_sql is False and db.cloud_db is None
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "Voice unlock metrics: SQLite only (Cloud SQL not used: not_configured)" in said
    assert "get_instance" not in said and "CloudSQL not available" not in said


def test_where_cloud_sql_answers_the_metrics_say_their_sync_was_never_written(tmp_path, cloud_sql, caplog):
    with caplog.at_level(logging.INFO):
        db = _metrics(tmp_path)
    assert db.use_cloud_sql is False
    assert "their Cloud SQL sync was never written" in " ".join(r.getMessage() for r in caplog.records)


def test_a_gate_that_cannot_be_read_attempts_nothing(tmp_path, monkeypatch, caplog):
    from backend.intelligence import cloud_sql_connection_manager as csm

    def broken():
        raise OSError("no config")
    monkeypatch.setattr(csm, "cloud_sql_unavailable", broken)
    with caplog.at_level(logging.INFO):
        db = _metrics(tmp_path)
    assert db.use_cloud_sql is False
    assert "the Cloud SQL gate could not be read (OSError)" in " ".join(r.getMessage() for r in caplog.records)


def test_the_metrics_never_ask_for_a_manager_method_that_does_not_exist():
    source = (ROOT / "backend" / "voice_unlock" / "metrics_database.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == "_init_cloud_sql")
    called = {getattr(c.func, "attr", None) for c in ast.walk(fn) if isinstance(c, ast.Call)}
    assert "get_instance" not in called and "get_connection" not in called


# -- (b) the VBI health monitor ---------------------------------------------------------------------------

@pytest.fixture
def vbi():
    from backend.core import vbi_health_monitor as module
    return module


def test_the_monitor_is_one_module_under_both_names():
    a = importlib.import_module("backend.core.vbi_health_monitor")
    b = importlib.import_module("core.vbi_health_monitor")
    assert a is b and a.get_vbi_health_monitor is b.get_vbi_health_monitor


def test_a_refusing_account_switches_the_cloud_components_off(refused, cloud_sql, vbi):
    off = asyncio.run(vbi.switched_off())
    assert set(off) == {"ecapa_client", "cloud_run", "vm_spot"}
    assert all("refuses every call (billing_disabled)" in why for why in off.values())


def test_cloud_sql_unavailable_switches_cloud_sql_off(open_account, cloud_sql, vbi):
    cloud_sql["why"] = "not_configured"
    assert asyncio.run(vbi.switched_off()) == {"cloudsql": "Cloud SQL is not used (not_configured)"}


def test_an_open_account_and_an_answering_cloud_sql_switch_nothing_off(open_account, cloud_sql, vbi):
    assert asyncio.run(vbi.switched_off()) == {}


async def _monitor(vbi):
    monitor = vbi.VBIHealthMonitor()
    for ct in (vbi.ComponentType.ECAPA_CLIENT, vbi.ComponentType.CLOUDSQL, vbi.ComponentType.SQLITE):
        await monitor.record_heartbeat(component=ct, health_level=vbi.HealthLevel.HEALTHY)
    return monitor


def test_a_switched_off_component_is_never_degraded_for_a_silent_heartbeat(refused, cloud_sql, vbi, caplog):
    cloud_sql["why"] = "not_configured"

    async def go():
        monitor = await _monitor(vbi)
        events = []

        async def listen(kind, data):
            events.append((kind, data))
        monitor._event_callbacks.append(listen)
        for ct in (vbi.ComponentType.ECAPA_CLIENT, vbi.ComponentType.CLOUDSQL):
            health = monitor._component_health[ct]
            health.grace_period_seconds = 0                       # past grace, never succeeded
            before = health.health_level
            await monitor._handle_stale_heartbeat(ct)
            await monitor._handle_stale_heartbeat(ct)             # said once
            assert health.health_level == before
        return events
    with caplog.at_level(logging.INFO, logger="jarvis.vbi_health_monitor"):
        events = asyncio.run(go())
    said = [r.getMessage() for r in caplog.records if "switched off" in r.getMessage()]
    assert len(said) == 2                                         # one per component, not per stale check
    assert [kind for kind, _ in events] == ["component_switched_off"] * 4
    assert {d["component"] for _, d in events} == {"ecapa_client", "cloudsql"}
    assert all(d["why"] for _, d in events)
    assert "never succeeded" not in " ".join(r.getMessage() for r in caplog.records)


def test_a_component_still_in_service_is_judged_as_before(open_account, cloud_sql, vbi):
    async def go():
        monitor = await _monitor(vbi)
        health = monitor._component_health[vbi.ComponentType.ECAPA_CLIENT]
        health.grace_period_seconds = 0
        await monitor._handle_stale_heartbeat(vbi.ComponentType.ECAPA_CLIENT)
        return health.health_level
    assert asyncio.run(go()) == vbi.HealthLevel.DEGRADED                  # never succeeded: capped, as before


def test_switched_off_components_do_not_count_in_the_systems_health(refused, cloud_sql, vbi):
    cloud_sql["why"] = "not_configured"

    async def go():
        monitor = await _monitor(vbi)
        for ct in (vbi.ComponentType.ECAPA_CLIENT, vbi.ComponentType.CLOUDSQL):
            monitor._component_health[ct].health_level = vbi.HealthLevel.UNHEALTHY
        return await monitor.get_system_health()
    health = asyncio.run(go())
    assert set(health["switched_off"]) == {"ecapa_client", "cloud_run", "vm_spot", "cloudsql"}
    assert health["active_components_count"] == 1                        # sqlite alone
    assert health["overall_health_raw"] not in ("unhealthy", "critical", "degraded")
