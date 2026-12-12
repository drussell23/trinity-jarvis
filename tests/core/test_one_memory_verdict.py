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
             "JARVIS_CRITICAL_THRESHOLD_GB", "JARVIS_CLOUD_THRESHOLD_GB", "JARVIS_OPTIMIZE_THRESHOLD_GB")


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

def test_a_cloud_mode_is_a_mode_only_while_a_cloud_can_run_it(kernel, account, monkeypatch):
    assert kernel._cloud_execution_refusal() is None
    assert kernel._compute_ideal_mode(3.0) == "cloud_first"               # tight, and a cloud to take it
    account.note(BILLING)
    assert account.BILLING_DISABLED in kernel._cloud_execution_refusal()
    assert kernel._compute_ideal_mode(3.0) == "sequential"                # tight, and nothing to take it: local, with care
    assert kernel._compute_ideal_mode(1.5) not in kernel._CLOUD_MODES     # even when critical
    assert kernel._compute_ideal_mode(12.0) == "local_full"               # plenty: the cloud was never asked for
    account.reset()
    monkeypatch.setenv("JARVIS_OOMBRIDGE_AVAILABLE", "0")                 # the other way a cloud mode cannot execute
    assert kernel._cloud_execution_refusal() and kernel._compute_ideal_mode(3.0) not in kernel._CLOUD_MODES


def test_the_cpus_part_is_in_the_one_decision(kernel):
    assert kernel._compute_ideal_mode(12.0, cpu_pressure=True) == "local_optimized"
    assert kernel._compute_ideal_mode(8.0) == "local_optimized"            # 3.4 GB after the load: tight
    assert kernel._compute_ideal_mode(8.0, cpu_pressure=True) == "cloud_first"


def test_the_orchestrator_and_every_re_evaluation_ask_that_one_decision():
    import unified_supervisor as us
    tree = ast.parse(inspect.getsource(us.IntelligentResourceOrchestrator.validate_and_optimize).lstrip())
    assigned = [node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Attribute) and t.attr == "_startup_mode" for t in node.targets)]
    assert len(assigned) == 1 and isinstance(assigned[0], ast.Call) \
        and getattr(assigned[0].func, "id", "") == "_compute_ideal_mode"   # no copy of the rules, no literal mode
    for function in (us._compute_ideal_mode, us._reevaluate_mode_at_boundary,
                     us._resolve_local_startup_mode_on_cloud_unavailable):
        assert "JARVIS_PLANNED_ML_GB" not in inspect.getsource(function)   # one planned-load figure
    assert us.IntelligentResourceOrchestrator._PLANNED_ML_WORKLOAD_GB.fget(None) == us._planned_ml_gb()
    assert not hasattr(us.IntelligentResourceOrchestrator, "_ML_WORKLOAD_COMPONENTS")   # the table nothing taught


def _estimator(monkeypatch, tmp_path):
    """A fresh estimator with its history in *tmp_path*, as the process's own."""
    from backend.core import gcp_oom_prevention_bridge as bridge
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
    from backend.core import gcp_oom_prevention_bridge as bridge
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


def test_leaving_a_cloud_mode_with_no_cloud_is_applied_not_discarded(kernel, monkeypatch):
    """Each GCP-probe fallback went through the monotonic rule, which ranks
    "sequential" BELOW the cloud modes: all of them were no-ops."""
    import os
    monkeypatch.setenv("JARVIS_STARTUP_MEMORY_MODE", "cloud_first")
    monkeypatch.setenv("JARVIS_STARTUP_EFFECTIVE_MODE", "cloud_first")
    assert kernel._apply_mode_degradation("sequential", "probe") == "cloud_first"          # a recovery: refused
    assert kernel._apply_mode_degradation("sequential", "probe", cloud_unavailable=True) == "sequential"
    assert os.environ["JARVIS_STARTUP_MEMORY_MODE"] == os.environ["JARVIS_STARTUP_EFFECTIVE_MODE"] == "sequential"
    # ...and only that: a mode that is not a cloud mode still only degrades.
    monkeypatch.setenv("JARVIS_STARTUP_MEMORY_MODE", "minimal")
    assert kernel._apply_mode_degradation("sequential", "probe", cloud_unavailable=True) == "minimal"


def test_a_phase_boundary_leaves_a_cloud_mode_the_account_refuses(kernel, account, monkeypatch):
    import os
    monkeypatch.setenv("JARVIS_STARTUP_MEMORY_MODE", "cloud_first")
    monkeypatch.setenv("JARVIS_STARTUP_EFFECTIVE_MODE", "cloud_first")
    snapshot = {"available_gb": 3.0, "raw_available_gb": 3.0, "source": "test"}
    assert kernel._reevaluate_mode_at_boundary("resources", available_gb=3.0, memory_snapshot=snapshot)[0] == "cloud_first"
    account.note(BILLING)                                                  # learned between two boundaries
    mode, _ = kernel._reevaluate_mode_at_boundary("backend", available_gb=3.0, memory_snapshot=snapshot)
    assert mode == "sequential" and os.environ["JARVIS_STARTUP_EFFECTIVE_MODE"] == "sequential"


def test_the_gcp_probe_does_not_call_credentials_a_cloud():
    import unified_supervisor as us
    source = inspect.getsource(us)
    probe = source[source.index("async def _probe_gcp_availability("):]
    probe = probe[:probe.index("_gcp_reachable = await")]
    assert "_cloud_execution_refusal() is not None" in probe and probe.index("_cloud_execution_refusal") < probe.index("asyncio.gather")
    assert source.count("cloud_unavailable=True") >= 3                     # each fallback of the probe is applied


# -- the OOM bridge ------------------------------------------------------------------------------

def _bridge(enabled: bool = True) -> Any:
    from backend.core import gcp_oom_prevention_bridge as module
    bridge = object.__new__(module.GCPOOMPreventionBridge)
    bridge._gcp_vm_manager = types.SimpleNamespace(enabled=enabled)
    return bridge


def test_an_account_that_refuses_every_call_is_no_cloud_lane(account):
    bridge = _bridge(enabled=True)
    assert bridge._cloud_lane_possible() is True
    account.note(BILLING)
    assert bridge._cloud_lane_possible() is False                           # configured, enabled -- and refused


def test_a_vm_attempt_that_shows_there_is_no_lane_is_decided_as_a_host_without_one(account, monkeypatch):
    from backend.core import gcp_oom_prevention_bridge as module
    bridge = _bridge(enabled=True)
    degraded = []

    async def initialize():
        return None

    async def memory_status():
        return 9.0, 60.0                                                    # 9 GB available, 60% in use

    async def vm_not_ready(**_):
        account.note(BILLING)                                               # Google's answer to the attempt
        return False, None, False

    async def degradation(*_, **__):
        degraded.append(True)
        raise AssertionError("the degradation ladder is for a cloud that failed, not one that does not exist")

    async def no_signal(_result):
        return None

    bridge.initialize, bridge._get_memory_status = initialize, memory_status
    bridge._ensure_gcp_vm_ready_v2, bridge._try_graceful_degradation = vm_not_ready, degradation
    bridge._write_oom_signal, bridge._check_history = no_signal, []
    monkeypatch.setitem(module.OOM_PREVENTION_THRESHOLDS, "cloud_trigger_ram_gb", 8.0)   # so memory asks for the cloud
    result = asyncio.run(bridge.check_memory_before_init("startup_initialization", estimated_mb=3000))
    assert result.decision == module.MemoryDecision.LOCAL and result.can_proceed_locally and not degraded
    assert result.recommended_startup_mode == "local_full"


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
    ("cloud_first", "CLOUD_FIRST", True), ("cloud_only", "CLOUD_ONLY", True),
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
    assert coordinator.component_load_plan("cloud_first") == (False, False, None)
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
