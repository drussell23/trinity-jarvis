from __future__ import annotations

import pytest

import unified_supervisor as us
from unified_supervisor import _resolve_local_startup_mode


@pytest.fixture(autouse=True)
def _planned_load(monkeypatch):
    monkeypatch.setattr(us, "_planned_ml_gb", lambda: 4.6)
    for name in ("JARVIS_CRITICAL_THRESHOLD_GB", "JARVIS_OPTIMIZE_THRESHOLD_GB", "JARVIS_MINIMAL_THRESHOLD_GB"):
        monkeypatch.delenv(name, raising=False)


def test_low_ram_forces_sequential():
    assert _resolve_local_startup_mode(current_mode="local_full", available_gb=2.6) == "sequential"


def test_the_resolver_only_degrades():
    assert _resolve_local_startup_mode(current_mode="minimal", available_gb=32.0) == "minimal"
    assert _resolve_local_startup_mode(current_mode="local_optimized", available_gb=32.0) == "local_optimized"
    assert _resolve_local_startup_mode(current_mode="local_full", available_gb=32.0) == "local_full"


def test_unknown_memory_keeps_a_conservative_mode():
    assert _resolve_local_startup_mode(current_mode="sequential", available_gb=None) == "sequential"
    assert _resolve_local_startup_mode(current_mode="minimal", available_gb=None) == "minimal"
    assert _resolve_local_startup_mode(current_mode="local_full", available_gb=None) == "local_optimized"


@pytest.mark.parametrize("stale", ["cloud_first", "cloud_only", "", "nonsense"])
def test_a_mode_it_does_not_know_counts_as_local_full(stale):
    assert _resolve_local_startup_mode(current_mode=stale, available_gb=32.0) == "local_full"
    assert _resolve_local_startup_mode(current_mode=stale, available_gb=0.6) == "minimal"


def test_the_cloud_probe_helpers_are_gone():
    for gone in ("_is_cloud_probe_candidate", "_resolve_local_startup_mode_on_cloud_unavailable"):
        assert not hasattr(us, gone)
