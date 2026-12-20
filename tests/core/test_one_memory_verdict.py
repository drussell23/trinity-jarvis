"""The boot has ONE memory decision, and it knows whether a cloud exists.

2026-11-16, every boot for at least three days (16 GB Mac, GCP billing
disabled): the kernel chose "cloud_first" from its own thresholds,
"confirmed" it because credentials loaded, planned its load for a VM the
account would never create, and fell to "minimal" when it did not appear.
Eight components were skipped; the ML registry warned, printed a banner and
"fell back" to a model it had loaded seconds before; the AGI OS guard, from
its own megabytes, skipped the hands, the ghost display and both monitors;
and the quantizer beside them read "35% in use, abundant".

The decision was made in four places from three readings:
  * the resource orchestrator and ``_compute_ideal_mode`` (a copy of it);
  * ``MemoryAwareStartup`` (its own thresholds, and ``vm_stat`` in a
    subprocess spawned from the event loop);
  * ``MLConfig.check_memory_pressure`` (its own again);
  * the AGI OS components guard (its own megabytes).
None asked whether the cloud its "cloud" modes are named for exists.

2026-12-19: the cloud modes are gone (GCP removal). Every mode is local, the
kernel's one decision picks among them from memory alone, and a leftover
cloud mode in the environment is said once and replaced with a local one.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import types
from collections import namedtuple
from typing import Any

import pytest

BILLING = "This API method requires billing to be enabled. Please enable billing on project #p"
_MODE_ENV = ("JARVIS_STARTUP_MEMORY_MODE", "JARVIS_STARTUP_EFFECTIVE_MODE", "JARVIS_STARTUP_DESIRED_MODE",
             "JARVIS_OOMBRIDGE_AVAILABLE", "JARVIS_STARTUP_COMPLETE", "JARVIS_PLANNED_ML_GB",
             "JARVIS_CRITICAL_THRESHOLD_GB", "JARVIS_CLOUD_THRESHOLD_GB", "JARVIS_OPTIMIZE_THRESHOLD_GB",
             "JARVIS_MINIMAL_THRESHOLD_GB", "JARVIS_OOM_FAIL_CLOSED_CRITICAL_GB", "JARVIS_OOM_FAIL_CLOSED_LOW_RAM_GB")


@pytest.fixture
def account(monkeypatch):
    """The GCP account authority, answering; and no startup mode in the environment."""
    from backend.core import gcp_account_state as state
    for name in _MODE_ENV:
        monkeypatch.delenv(name, raising=False)
    state.reset()
    yield state
    state.reset()


@pytest.fixture
def kernel(account, monkeypatch):
    import unified_supervisor as us
    monkeypatch.setattr(us, "_planned_ml_gb", lambda: 4.6)       # no learned history: the configured figure
    return us


# -- the kernel's decision ---------------------------------------------------------------------

LOCAL_MODES = ("local_full", "local_optimized", "sequential", "minimal")


def test_every_mode_the_decision_picks_is_local(kernel):
    assert kernel._compute_ideal_mode(12.0) == "local_full"               # plenty
    assert kernel._compute_ideal_mode(8.0) == "local_optimized"            # 3.4 GB after the load: tight
    assert kernel._compute_ideal_mode(3.0) == "sequential"                 # critical after the load: local, with care
    assert kernel._compute_ideal_mode(0.8) == "minimal"                    # critical now
    assert all(kernel._compute_ideal_mode(gb / 4, cpu_pressure=cpu) in LOCAL_MODES
               for gb in range(0, 80) for cpu in (False, True))
    assert set(kernel._MODE_SEVERITY) == set(LOCAL_MODES)
    assert not hasattr(kernel, "_CLOUD_MODES") and not hasattr(kernel, "_cloud_execution_refusal")


def test_the_cloud_threshold_is_read_by_nothing(kernel, monkeypatch):
    before = [kernel._compute_ideal_mode(gb) for gb in (1.0, 3.0, 5.0, 8.0, 12.0)]
    monkeypatch.setenv("JARVIS_CLOUD_THRESHOLD_GB", "50")
    assert [kernel._compute_ideal_mode(gb) for gb in (1.0, 3.0, 5.0, 8.0, 12.0)] == before


def test_the_cpus_part_is_in_the_one_decision(kernel):
    assert kernel._compute_ideal_mode(12.0, cpu_pressure=True) == "local_optimized"
    assert kernel._compute_ideal_mode(8.0, cpu_pressure=True) == "local_optimized"   # tight and busy: the lightest the memory allows


def test_the_orchestrator_and_every_re_evaluation_ask_that_one_decision():
    import unified_supervisor as us
    tree = ast.parse(inspect.getsource(us.IntelligentResourceOrchestrator.validate_and_optimize).lstrip())
    assigned = [node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Attribute) and t.attr == "_startup_mode" for t in node.targets)]
    assert len(assigned) == 1 and isinstance(assigned[0], ast.Call) \
        and getattr(assigned[0].func, "id", "") == "_compute_ideal_mode"   # no copy of the rules, no literal mode
    for function in (us._compute_ideal_mode, us._reevaluate_mode_at_boundary,
                     us._resolve_local_startup_mode, us._local_mode_for_memory):
        assert "JARVIS_PLANNED_ML_GB" not in inspect.getsource(function)   # one planned-load figure
    assert us.IntelligentResourceOrchestrator._PLANNED_ML_WORKLOAD_GB.fget(None) == us._planned_ml_gb()
    assert not hasattr(us.IntelligentResourceOrchestrator, "_ML_WORKLOAD_COMPONENTS")   # the table nothing taught


def _estimator(monkeypatch, tmp_path):
    """A fresh estimator with its history in *tmp_path*, as the process's own."""
    from backend.core import memory_admission as bridge
    estimator = bridge.AdaptiveMemoryEstimator(history_file=tmp_path / "memory_history.json")
    monkeypatch.setattr(bridge, "get_adaptive_estimator", lambda: estimator)
    return estimator


def test_the_planned_load_is_the_configured_one_until_a_boot_has_been_measured(account, monkeypatch, tmp_path):
    import unified_supervisor as us
    monkeypatch.setenv("JARVIS_PLANNED_ML_GB", "4.0")
    estimator = _estimator(monkeypatch, tmp_path)
    assert us._planned_ml_gb() == 4.0                 # nothing learned: the estimator's own table is not history
    estimator.record_actual_usage(us._BOOT_LOAD_COMPONENT, 2200, 4096, True)
    learned = us._planned_ml_gb()
    assert 2.0 <= learned < 4.6 and learned != 4.0    # moved toward what the boot took, within half..twice
    for _ in range(40):
        estimator.record_actual_usage(us._BOOT_LOAD_COMPONENT, 100, 4096, True)
    assert us._planned_ml_gb() == 2.0                 # never below half the configured figure...
    for _ in range(40):
        estimator.record_actual_usage(us._BOOT_LOAD_COMPONENT, 90_000, 4096, True)
    assert us._planned_ml_gb() <= 8.0                 # ...nor above twice
    # ...and it is persisted: the next process plans with it.
    from backend.core import memory_admission as bridge
    assert bridge.AdaptiveMemoryEstimator(history_file=tmp_path / "memory_history.json") \
        .get_estimate(us._BOOT_LOAD_COMPONENT)[1] is True


def test_a_boots_load_is_measured_from_its_first_decision_to_its_completion(account, monkeypatch, tmp_path):
    import unified_supervisor as us
    estimator = _estimator(monkeypatch, tmp_path)
    tree = {"mb": 1500.0}
    monkeypatch.setattr(us._BootLoadMeter, "_tree_private_mb", staticmethod(lambda: tree["mb"]))

    async def boot(grown_to):
        meter = us._BootLoadMeter()
        assert await meter.learn() is None            # nothing measured: nothing learned
        await meter.begin()
        tree["mb"] = grown_to
        await meter.begin()                           # a second decision in the same boot does not move the start
        return await meter.learn()

    assert asyncio.run(boot(3700.0)) == pytest.approx(2200.0)
    assert estimator.get_estimate(us._BOOT_LOAD_COMPONENT)[1] is True
    recorded = estimator._usage_history[us._BOOT_LOAD_COMPONENT][-1]
    assert recorded["actual_mb"] == 2200 and recorded["succeeded"] is True
    tree["mb"] = 1500.0
    assert asyncio.run(boot(1400.0)) is None          # a tree that shrank taught nothing
    assert len(estimator._usage_history[us._BOOT_LOAD_COMPONENT]) == 1

    def broken():
        raise OSError("no process table")
    monkeypatch.setattr(us._BootLoadMeter, "_tree_private_mb", staticmethod(broken))
    assert asyncio.run(boot(0.0)) is None             # never raises into the boot


def test_a_leftover_cloud_mode_is_said_once_and_replaced_with_a_local_one(kernel, monkeypatch, caplog):
    """A .env written for the cloud modes still sets them: one warning, a
    local mode in their place, and the boot goes on."""
    import logging
    import os
    from backend.core import retired_gcp_settings as retired
    monkeypatch.setattr(retired, "_said", False)
    monkeypatch.setattr(kernel, "_read_available_memory_gb", lambda: 3.0)
    monkeypatch.setenv("JARVIS_STARTUP_MEMORY_MODE", "cloud_first")
    monkeypatch.setenv("JARVIS_STARTUP_EFFECTIVE_MODE", "CLOUD_ONLY")
    monkeypatch.setenv("JARVIS_CLOUD_THRESHOLD_GB", "6")
    with caplog.at_level(logging.WARNING, logger=retired.logger.name):
        kernel._retire_cloud_startup_settings()
        kernel._retire_cloud_startup_settings()
    said = [r.getMessage() for r in caplog.records if "[RetiredSettings]" in r.getMessage()]
    assert len(said) == 1 and "JARVIS_CLOUD_THRESHOLD_GB" in said[0] and "JARVIS_STARTUP_MEMORY_MODE" in said[0]
    assert os.environ["JARVIS_STARTUP_MEMORY_MODE"] == os.environ["JARVIS_STARTUP_EFFECTIVE_MODE"] == "sequential"


def test_a_retired_settings_notice_never_stops_a_boot(kernel, monkeypatch):
    from backend.core import retired_gcp_settings as retired

    class Broken(dict):
        def get(self, *_a):
            raise RuntimeError("unreadable")
    assert retired.say_once(Broken()) == []
    monkeypatch.setattr(retired, "say_once", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    kernel._retire_cloud_startup_settings()                                # swallowed


def test_with_nothing_retired_nothing_is_said_or_changed(kernel, monkeypatch, caplog):
    import logging
    import os
    from backend.core import retired_gcp_settings as retired
    monkeypatch.setattr(retired, "_said", False)
    for name in retired.RETIRED_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_STARTUP_MEMORY_MODE", "local_optimized")
    with caplog.at_level(logging.WARNING, logger=retired.logger.name):
        kernel._retire_cloud_startup_settings()
    assert not [r for r in caplog.records if "[RetiredSettings]" in r.getMessage()]
    assert os.environ["JARVIS_STARTUP_MEMORY_MODE"] == "local_optimized"


def test_a_phase_boundary_picks_a_local_mode(kernel, monkeypatch):
    import os
    monkeypatch.setenv("JARVIS_STARTUP_MEMORY_MODE", "local_full")
    monkeypatch.setenv("JARVIS_STARTUP_EFFECTIVE_MODE", "local_full")
    snapshot = {"available_gb": 3.0, "raw_available_gb": 3.0, "source": "test"}
    mode, _ = kernel._reevaluate_mode_at_boundary("backend", available_gb=3.0, memory_snapshot=snapshot)
    assert mode == "sequential" and os.environ["JARVIS_STARTUP_EFFECTIVE_MODE"] == "sequential"


def test_the_kernel_has_no_gcp_probe():
    import unified_supervisor as us
    source = inspect.getsource(us)
    for gone in ("_probe_gcp_availability", "_gcp_unreachable_outcome", "cloud_unavailable=",
                 "_gcp_probe_passed", "cloud_recovery_candidate"):
        assert gone not in source, gone


# -- the followers -------------------------------------------------------------------------------

def _startup(available_gb: float) -> Any:
    from backend.core import memory_aware_startup as module
    manager = object.__new__(module.MemoryAwareStartup)
    manager.full_local_threshold, manager.cloud_first_threshold, manager.cloud_only_threshold = 6.0, 6.0, 2.0
    manager._startup_decision = None
    status = module.MemoryStatus(total_gb=16.0, used_gb=16.0 - available_gb, free_gb=0.1, available_gb=available_gb,
                                 compressed_gb=0.0, wired_gb=3.0, page_outs=0, memory_pressure=80.0)

    async def get_memory_status():
        return status
    manager.get_memory_status = get_memory_status
    return manager, module


@pytest.mark.parametrize("kernel_mode,expected,cloud", [
    ("local_full", "LOCAL_FULL", False), ("local_optimized", "LOCAL_FULL", False),
    ("sequential", "LOCAL_LAZY", False), ("minimal", "LOCAL_LAZY", False),
])
def test_memory_aware_startup_follows_the_kernels_mode(account, monkeypatch, kernel_mode, expected, cloud):
    """With 2.6 GB available its own thresholds said "cloud first" whatever the kernel had decided."""
    monkeypatch.setenv("JARVIS_STARTUP_EFFECTIVE_MODE", kernel_mode)
    manager, module = _startup(available_gb=2.6)
    decision = asyncio.run(manager.determine_startup_mode())
    assert decision.mode == module.StartupMode[expected] and decision.use_cloud_ml is cloud
    assert decision.gcp_vm_required is cloud and kernel_mode in decision.reason


def test_with_no_kernel_and_no_cloud_the_ml_stays_here(account):
    manager, module = _startup(available_gb=2.6)
    assert asyncio.run(manager.determine_startup_mode()).mode == module.StartupMode.CLOUD_FIRST   # its own rule, and a cloud
    account.note(BILLING)
    decision = asyncio.run(manager.determine_startup_mode())
    assert decision.mode == module.StartupMode.LOCAL_LAZY and not decision.use_cloud_ml and not decision.gcp_vm_required
    assert account.BILLING_DISABLED in decision.reason and decision.skip_local_whisper       # nothing preloaded into tight memory
    plenty, module = _startup(available_gb=9.0)
    assert asyncio.run(plenty.determine_startup_mode()).mode == module.StartupMode.LOCAL_FULL


def test_reading_memory_spawns_no_process(monkeypatch):
    """``vm_stat`` and ``sysctl`` were forked from the event loop on every reading."""
    from backend.core import memory_aware_startup as module

    async def no_spawn(*argv, **_):
        raise AssertionError(f"a process was spawned to read memory: {argv[:1]}")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_spawn)
    status = asyncio.run(object.__new__(module.MemoryAwareStartup).get_memory_status())
    assert status.total_gb > 0 and 0 < status.available_gb <= status.total_gb
    assert status.used_gb == pytest.approx(status.total_gb - status.available_gb)


def test_the_ml_registry_says_what_memory_asks_and_separately_whether_a_cloud_exists(account, monkeypatch):
    """Two questions, two answers. Folding "no cloud" into the memory answer
    made "memory is tight and there is no cloud" read as "memory is fine",
    and the boot loaded every registered engine (2026-11-17: two boots died
    loading a speech model nothing reads)."""
    from backend.voice_unlock.ml_engine_registry import MLConfig
    monkeypatch.setattr(MLConfig, "_memory_asks_for_cloud",
                        classmethod(lambda cls: (True, 2.6, "Low RAM: 2.6GB < 6.0GB")))
    assert MLConfig.cloud_refusal() is None
    assert MLConfig.check_memory_pressure() == (True, 2.6, "Low RAM: 2.6GB < 6.0GB")
    account.note(BILLING)
    assert MLConfig.check_memory_pressure() == (True, 2.6, "Low RAM: 2.6GB < 6.0GB")      # memory's answer stands
    assert account.BILLING_DISABLED in (MLConfig.cloud_refusal() or "")
    monkeypatch.setattr(MLConfig, "_memory_asks_for_cloud",
                        classmethod(lambda cls: (False, 9.0, "Sufficient RAM")))
    assert MLConfig.check_memory_pressure() == (False, 9.0, "Sufficient RAM")


def test_the_agi_os_components_follow_the_boots_mode_and_read_nothing_themselves():
    from backend.agi_os import agi_os_coordinator as coordinator
    assert coordinator.component_load_plan("local_full") == (False, False, None)
    assert coordinator.component_load_plan("sequential") == (False, True, None)      # everything, one at a time
    skip, sequential, why = coordinator.component_load_plan("minimal")
    assert skip and sequential and "minimal" in why
    assert coordinator.component_load_plan("") == (False, False, None)
    guard = inspect.getsource(coordinator.AGIOSCoordinator._init_agi_os_components)
    guard = guard[:guard.index("_comp_timeout_cap_env")]
    assert "component_load_plan(" in guard and "virtual_memory" not in guard and "GUARD_MIN_MB" not in guard


# -- the reading ---------------------------------------------------------------------------------

def test_the_quantizer_reads_what_every_other_part_of_the_decision_reads():
    """wired + active (psutil has no compressor field on macOS) read a Mac at
    85% as "35% in use, abundant"."""
    from backend.core.memory_quantizer import MemoryQuantizer
    Mac = namedtuple("Mac", "total available percent used free active inactive wired")
    reading = Mac(total=16_000, available=2_400, percent=85.0, used=13_600, free=100, active=3_200, inactive=3_100,
                  wired=3_100)
    assert MemoryQuantizer._true_used_bytes(reading) == 13_600
    quantizer = object.__new__(MemoryQuantizer)
    assert quantizer._calculate_macos_memory_pressure(reading) == pytest.approx(85.0)
