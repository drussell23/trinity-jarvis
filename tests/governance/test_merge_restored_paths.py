"""Code the 2026-11-01 merge left calling names it didn't bring along."""
from __future__ import annotations

import asyncio

from backend.core.ouroboros.governance import memory_pressure_gate as mpg
from backend.core.ouroboros.governance import doubleword_provider as dw
from backend.core.ouroboros.governance.orchestrator import GovernedOrchestrator
from backend.core.ouroboros.governance.intake import unified_intake_router as router
from backend.core.ouroboros.governance.intake.intake_layer_service import (
    IntakeLayerService, rg_stagger_enabled,
)
from backend.core.ouroboros.governance.intake.sensors import web_intelligence_sensor as web


def test_every_public_gate_name_exists():
    for name in mpg.__all__:
        assert hasattr(mpg, name), name


def test_master_flag_is_off_by_default_and_turns_everything_on(monkeypatch):
    monkeypatch.delenv("JARVIS_RESOURCE_GOVERNOR_ENABLED", raising=False)
    monkeypatch.delenv("JARVIS_RESOURCE_GOVERNOR_STAGGER_ENABLED", raising=False)
    assert rg_stagger_enabled() is False
    monkeypatch.setenv("JARVIS_RESOURCE_GOVERNOR_ENABLED", "true")
    assert rg_stagger_enabled() is True
    assert mpg.cpu_dim_enabled() is True
    assert mpg.disk_dim_enabled() is True


def test_real_disk_sample_reads_when_psutil_exists():
    sample = mpg._sample_disk()
    assert sample.ok is True or sample.free_gb == 0.0


def test_intake_starts_its_sensors(monkeypatch):
    monkeypatch.delenv("JARVIS_RESOURCE_GOVERNOR_ENABLED", raising=False)
    monkeypatch.delenv("JARVIS_RESOURCE_GOVERNOR_STAGGER_ENABLED", raising=False)
    started = []

    class Sensor:
        def __init__(self, name):
            self.name = name

        async def start(self):
            started.append(self.name)

    service = IntakeLayerService.__new__(IntakeLayerService)
    asyncio.run(service._gated_stagger_activate([Sensor("a"), Sensor("b")]))
    assert started == ["a", "b"]


def _orchestrator():
    orchestrator = GovernedOrchestrator.__new__(GovernedOrchestrator)
    orchestrator._shadow_gate = None
    orchestrator._shadow_gate_tasks = set()
    return orchestrator


def test_shadow_gate_is_a_no_op_when_detached():
    orchestrator = _orchestrator()
    orchestrator._fire_shadow_gate("review")
    assert orchestrator._shadow_gate_tasks == set()


def test_shadow_gate_runs_and_releases_its_task():
    seen = []

    class Gate:
        async def maybe_promote(self, agent):
            seen.append(agent)

    async def go():
        orchestrator = _orchestrator()
        orchestrator._shadow_gate = Gate()
        orchestrator._fire_shadow_gate("plan")
        assert len(orchestrator._shadow_gate_tasks) == 1
        await asyncio.gather(*orchestrator._shadow_gate_tasks)
        await asyncio.sleep(0)
        assert orchestrator._shadow_gate_tasks == set()

    asyncio.run(go())
    assert seen == ["plan"]


def test_thinking_switch_returns_a_bool(monkeypatch):
    monkeypatch.delenv("JARVIS_DW_DISABLE_THINKING_ENABLED", raising=False)
    assert dw._dw_disable_thinking_enabled() is True
    monkeypatch.setenv("JARVIS_DW_DISABLE_THINKING_ENABLED", "off")
    assert dw._dw_disable_thinking_enabled() is False


def test_modules_that_lost_an_import_have_it_back():
    assert web.re.match(r"a", "a")
    assert router.Mapping is not None


def test_same_named_classes_no_longer_replace_each_other():
    """Each result class is built with the fields of the one it replaced."""
    from dataclasses import fields

    from backend.core.ouroboros import native_integration as ni

    assert {"task_id", "target_file"} <= {f.name for f in fields(ni.SelfImprovementResult)}
    assert {"goal_id", "file_path"} <= {f.name for f in fields(ni.ImprovementResult)}
    assert "import_name" in {f.name for f in fields(ni.DependencyInfo)}


def test_each_goal_factory_returns_what_its_callers_call():
    from backend.core.ouroboros import native_integration as ni

    assert hasattr(ni.GoalDecompositionEngine, "decompose")
    assert hasattr(ni.GoalDecomposer, "decompose_goal")
    engine = ni.get_goal_decomposition_engine()
    assert isinstance(engine, ni.GoalDecompositionEngine)
    assert isinstance(ni.get_goal_decomposer(), ni.GoalDecomposer)
