"""Memory admission: a heavy load runs here, or is refused -- decided from this machine alone.

Ported from the GCP OOM bridge's local half (2026-12-17). Its 2026-10-19 lesson
stands: steady-state memory PRESSURE is not a reason to refuse; the room a load
leaves is. A 50 MB screen analysis at 84 % pressure with 10 GB free runs.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.core import memory_admission as ma


@pytest.fixture
def floors(monkeypatch):
    monkeypatch.setitem(ma.THRESHOLDS, "critical_ram_gb", 1.5)
    monkeypatch.setitem(ma.THRESHOLDS, "min_free_ram_gb", 2.0)
    monkeypatch.delenv("JARVIS_OOM_FAIL_CLOSED_LOW_RAM_GB", raising=False)


# -- the decision -----------------------------------------------------------------------------

def test_a_load_that_leaves_room_runs_here(floors):
    decision, reason, recs = ma.decide("vision_analysis", available_gb=10.0, required_gb=0.05)
    assert decision is ma.MemoryDecision.LOCAL and reason.startswith("Sufficient RAM")
    assert recs == ["Safe to load vision_analysis locally"]


def test_a_load_that_leaves_little_room_runs_with_a_warning(floors):
    decision, reason, recs = ma.decide("x", available_gb=3.5, required_gb=1.6)   # 1.9 left: < 2.0, >= 1.5
    assert decision is ma.MemoryDecision.LOCAL and reason.startswith("Borderline RAM")
    assert "Low RAM warning" in recs[0]


def test_the_floors_are_inclusive_where_the_room_equals_them(floors):
    assert ma.decide("x", available_gb=3.5, required_gb=1.5)[1].startswith("Sufficient")   # exactly 2.0 left
    assert ma.decide("x", available_gb=3.0, required_gb=1.5)[0] is ma.MemoryDecision.LOCAL  # exactly 1.5 left


def test_a_load_that_would_leave_the_host_critical_is_refused(floors):
    decision, reason, recs = ma.decide("x", available_gb=2.0, required_gb=1.0)    # 1.0 left: < 1.5
    assert decision is ma.MemoryDecision.ABORT
    assert "would leave only 1.0GB free (< 1.5GB critical)" in reason
    assert recs == ["Free memory before loading x"]


# -- the mode a refused boot goes on in ----------------------------------------------------------

@pytest.mark.parametrize("available, mode", [
    (None, "sequential"), (0.4, "minimal"), (1.49, "minimal"), (1.5, "sequential"),
    (3.99, "sequential"), (4.0, "local_optimized"), (12.0, "local_optimized"),
])
def test_the_fail_closed_mode_follows_the_room_there_is(floors, available, mode):
    assert ma.fail_closed_startup_mode(available) == mode


def test_the_fail_closed_floors_are_configurable(floors, monkeypatch):
    monkeypatch.setenv("JARVIS_OOM_FAIL_CLOSED_LOW_RAM_GB", "6.0")
    assert ma.fail_closed_startup_mode(5.0) == "sequential"
    monkeypatch.setitem(ma.THRESHOLDS, "critical_ram_gb", 0.2)          # never below half a GB
    assert ma.fail_closed_startup_mode(0.45) == "minimal"


# -- the whole check ---------------------------------------------------------------------------

def _status(monkeypatch, available_gb: float, pressure: float = 60.0) -> None:
    async def status():
        return available_gb, pressure
    monkeypatch.setattr(ma, "_memory_status", status)


def test_an_admitted_load_keeps_the_full_local_mode(floors, monkeypatch):
    _status(monkeypatch, 10.0, pressure=84.2)
    result = asyncio.run(ma.check_memory_before_heavy_init("vision_analysis", estimated_mb=50))
    assert result.decision is ma.MemoryDecision.LOCAL and result.can_proceed_locally
    assert (result.recommended_startup_mode, result.force_mode_apply, result.skip_local_prewarm) \
        == ("local_full", False, False)
    assert result.memory_pressure_percent == 84.2 and result.actual_estimate_mb == 50


def test_a_refused_load_names_the_careful_mode_and_forces_it(floors, monkeypatch):
    _status(monkeypatch, 3.0)
    result = asyncio.run(ma.check_memory_before_heavy_init("startup_pipeline", estimated_mb=3000))
    assert result.decision is ma.MemoryDecision.ABORT and not result.can_proceed_locally
    assert (result.recommended_startup_mode, result.force_mode_apply, result.skip_local_prewarm) \
        == ("sequential", True, True)


def test_without_an_estimate_the_learned_figure_is_asked(floors, monkeypatch, tmp_path):
    estimator = ma.AdaptiveMemoryEstimator(history_file=tmp_path / "h.json")
    monkeypatch.setattr(ma, "get_adaptive_estimator", lambda: estimator)
    _status(monkeypatch, 10.0)
    result = asyncio.run(ma.check_memory_before_heavy_init("vision_system"))
    assert result.actual_estimate_mb == 1500 and result.adaptive_estimate_used is False
    estimator.record_actual_usage("vision_system", 1000, 1500, True)
    result = asyncio.run(ma.check_memory_before_heavy_init("vision_system"))
    assert result.adaptive_estimate_used is True and result.actual_estimate_mb != 1500


# -- where memory is read from -----------------------------------------------------------------

def test_the_boots_own_measurement_is_read_first(monkeypatch):
    monkeypatch.setenv("JARVIS_MEASURED_AVAILABLE_GB", "7.25")
    available, pressure = asyncio.run(ma._memory_status())
    assert available == 7.25 and 0.0 <= pressure <= 100.0


@pytest.mark.parametrize("total_gb, pressure", [(16.0, 54.6875), (4.0, 0.0)])
def test_a_measurement_beyond_the_seen_total_is_no_pressure(monkeypatch, total_gb, pressure):
    """A 7 GB runner once read 7.25 GB free as -3.6 % pressure."""
    import psutil
    from types import SimpleNamespace
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=total_gb * 1024 ** 3))
    monkeypatch.setenv("JARVIS_MEASURED_AVAILABLE_GB", "7.25")
    assert ma._measured_status() == (7.25, pressure)


@pytest.mark.parametrize("available, total, pressure", [(1.0, 4.0, 75.0), (-1.0, 4.0, 100.0),
                                                        (5.0, 4.0, 0.0), (1.0, 0.0, 50.0)])
def test_pressure_is_held_to_a_percentage(available, total, pressure):
    assert ma._pressure_percent(available, total) == pressure


def test_an_unparseable_measurement_is_not_a_reading(monkeypatch):
    monkeypatch.setenv("JARVIS_MEASURED_AVAILABLE_GB", "lots")
    assert ma._measured_status() is None
    monkeypatch.delenv("JARVIS_MEASURED_AVAILABLE_GB")
    assert ma._measured_status() is None


# -- what a load takes, learned ------------------------------------------------------------------

def test_an_unknown_load_is_planned_from_the_default(tmp_path):
    estimator = ma.AdaptiveMemoryEstimator(history_file=tmp_path / "h.json")
    assert estimator.get_estimate("Something_New") == (500, False)
    assert estimator.get_estimate("WHISPER_LARGE") == (3000, False)       # names are case-blind


def test_learning_moves_toward_the_measurement_within_half_to_twice(tmp_path, monkeypatch):
    monkeypatch.setitem(ma.THRESHOLDS, "adaptive_learning_rate", 0.3)
    monkeypatch.setitem(ma.THRESHOLDS, "estimation_safety_factor", 1.2)
    estimator = ma.AdaptiveMemoryEstimator(history_file=tmp_path / "h.json")
    estimator.record_actual_usage("vosk", 1000, 2000, True)               # 2000*0.7 + 1000*0.3
    assert estimator.get_estimate("vosk") == (int(1700 * 1.2), True)
    assert estimator.get_estimate("vosk", use_base=True) == (2000, False)
    for _ in range(40):
        estimator.record_actual_usage("vosk", 1, 2000, True)
    assert estimator._learned_estimates["vosk"] == 1000                    # half the table's 2000
    for _ in range(40):
        estimator.record_actual_usage("vosk", 99_999, 2000, True)
    assert estimator._learned_estimates["vosk"] == 4000                    # twice


def test_history_is_bounded_and_persisted(tmp_path):
    path = tmp_path / "state" / "h.json"
    estimator = ma.AdaptiveMemoryEstimator(history_file=path)
    for i in range(15):
        estimator.record_actual_usage("agi_hub", 3000 + i, 4000, True)
    assert len(estimator._usage_history["agi_hub"]) == 10
    assert estimator._usage_history["agi_hub"][-1]["actual_mb"] == 3014
    again = ma.AdaptiveMemoryEstimator(history_file=path)
    assert again.get_estimate("agi_hub")[1] is True
    assert again._usage_history == estimator._usage_history


def test_an_unreadable_history_plans_from_the_table(tmp_path):
    path = tmp_path / "h.json"
    path.write_text("{not json")
    assert ma.AdaptiveMemoryEstimator(history_file=path).get_estimate("vosk") == (2000, False)


def test_the_history_file_follows_the_configured_location(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_HISTORY", str(tmp_path / "mh.json"))
    ma.AdaptiveMemoryEstimator().record_actual_usage("vosk", 1000, 2000, True)
    assert (tmp_path / "mh.json").exists()


def test_the_process_has_one_estimator(monkeypatch):
    monkeypatch.setattr(ma, "_adaptive_estimator", None)
    monkeypatch.setattr(ma, "AdaptiveMemoryEstimator", lambda: object())
    first = ma.get_adaptive_estimator()
    assert ma.get_adaptive_estimator() is first
