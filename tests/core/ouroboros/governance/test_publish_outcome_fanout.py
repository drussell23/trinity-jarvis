"""§108.6 defect 1: the outcome fan-out must run without a LearningBridge.

``_publish_outcome`` returned as soon as ``stack.learning_bridge`` was
``None`` — true on both shipped boots — so the session lesson, the success
pattern store, self-evolution, the RSI trackers and (now) goal memory never
ran, and nothing logged it. Also pins the boot wiring: both boots get their
LearningMemory from the one flag-gated constructor.
"""
from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.ouroboros.governance import adaptive_learning, self_evolution
from backend.core.ouroboros.governance import learning_bridge as lb_mod
from backend.core.ouroboros.governance.ledger import OperationState
from backend.core.ouroboros.governance.op_context import OperationContext
from backend.core.ouroboros.governance.orchestrator import (
    GovernedOrchestrator,
    OrchestratorConfig,
)

_REPO = Path(__file__).resolve().parents[4]


class _Recorder:
    """Stands in for each on-disk learning store (keeps ``~/.jarvis``
    untouched) and records that the fan-out reached it."""

    calls: list = []

    def __init__(self, *a, **kw):
        pass

    def __getattr__(self, name):
        def _call(*a, **kw):
            _Recorder.calls.append((type(self).__name__, name))
            return []
        return _call


@pytest.fixture
def stores(monkeypatch):
    _Recorder.calls = []
    for mod, name in (
        (adaptive_learning, "SuccessPatternStore"),
        (adaptive_learning, "ProviderPerformanceTracker"),
        (adaptive_learning, "LearningConsolidator"),
        (self_evolution, "RuntimePromptAdapter"),
        (self_evolution, "NegativeConstraintStore"),
        (self_evolution, "MultiVersionEvolutionTracker"),
    ):
        monkeypatch.setattr(mod, name, type(name, (_Recorder,), {}))
    return _Recorder


def _orch(tmp_path, *, learning_bridge=None, goal_memory=None):
    stack = MagicMock()
    stack.learning_bridge = learning_bridge
    gls = MagicMock()
    gls._goal_memory_bridge = goal_memory
    gls._personality_engine = None
    gls._emergency_engine = None
    stack.governed_loop_service = gls
    return GovernedOrchestrator(
        stack=stack, generator=MagicMock(), approval_provider=None,
        config=OrchestratorConfig(project_root=tmp_path),
    )


def _ctx(desc="tighten retry jitter"):
    return OperationContext.create(
        target_files=("backend/net/client.py",), description=desc,
    )


@pytest.mark.asyncio
async def test_no_bridge_still_writes_lesson_and_stores(tmp_path, stores):
    orch = _orch(tmp_path)
    await orch._publish_outcome(_ctx(), OperationState.APPLIED)
    texts = [t for _, t in orch._session_lessons]
    assert any(t.startswith("[OK] tighten retry jitter") for t in texts)
    reached = {cls for cls, _ in stores.calls}
    assert {"SuccessPatternStore", "RuntimePromptAdapter",
            "MultiVersionEvolutionTracker"} <= reached


@pytest.mark.asyncio
async def test_no_bridge_failure_writes_fail_lesson_and_constraint(tmp_path, stores):
    orch = _orch(tmp_path)
    await orch._publish_outcome(
        _ctx(), OperationState.FAILED, "verify_regression",
    )
    assert any(t.startswith("[FAIL:verify_regression]")
               for _, t in orch._session_lessons)
    assert ("NegativeConstraintStore", "add_constraint") in stores.calls
    # Success-pattern store is for APPLIED only.
    assert "SuccessPatternStore" not in {c for c, _ in stores.calls}


@pytest.mark.asyncio
async def test_no_bridge_convergence_counters_count(tmp_path, stores):
    orch = _orch(tmp_path)
    before = orch._ops_before_lesson
    await orch._publish_outcome(_ctx(), OperationState.APPLIED)
    assert orch._ops_before_lesson == before + 1


@pytest.mark.asyncio
async def test_no_bridge_logged_once(tmp_path, stores, caplog):
    orch = _orch(tmp_path)
    with caplog.at_level(logging.INFO):
        await orch._publish_outcome(_ctx(), OperationState.APPLIED)
        await orch._publish_outcome(_ctx("second"), OperationState.APPLIED)
    lines = [r for r in caplog.records
             if "No LearningBridge on the governance stack" in r.getMessage()]
    assert len(lines) == 1
    assert "JARVIS_GOVERNANCE_LEARNING_MEMORY_ENABLED" in lines[0].getMessage()


@pytest.mark.asyncio
async def test_bridge_present_publishes_and_no_skip_log(tmp_path, stores, caplog):
    bridge = MagicMock()
    bridge.publish = AsyncMock()
    orch = _orch(tmp_path, learning_bridge=bridge)
    with caplog.at_level(logging.INFO):
        await orch._publish_outcome(_ctx(), OperationState.APPLIED)
    bridge.publish.assert_awaited_once()
    outcome = bridge.publish.await_args.args[0]
    assert outcome.success is True
    assert "No LearningBridge" not in caplog.text
    assert orch._session_lessons


@pytest.mark.asyncio
async def test_bridge_publish_error_does_not_stop_fanout(tmp_path, stores):
    bridge = MagicMock()
    bridge.publish = AsyncMock(side_effect=RuntimeError("boom"))
    orch = _orch(tmp_path, learning_bridge=bridge)
    await orch._publish_outcome(_ctx(), OperationState.APPLIED)
    assert orch._session_lessons


@pytest.mark.asyncio
async def test_goal_memory_outcome_recorded(tmp_path, stores):
    gmb = MagicMock()
    gmb.record_outcome = AsyncMock()
    orch = _orch(tmp_path, goal_memory=gmb)
    ctx = _ctx()
    await orch._publish_outcome(ctx, OperationState.FAILED, "change_engine_failed")
    gmb.record_outcome.assert_awaited_once_with(
        op_id=ctx.op_id,
        description="tighten retry jitter",
        target_files=("backend/net/client.py",),
        success=False,
        failure_reason="change_engine_failed",
    )


@pytest.mark.asyncio
async def test_goal_memory_error_is_isolated(tmp_path, stores, caplog):
    gmb = MagicMock()
    gmb.record_outcome = AsyncMock(side_effect=RuntimeError("chroma"))
    orch = _orch(tmp_path, goal_memory=gmb)
    with caplog.at_level(logging.WARNING):
        await orch._publish_outcome(_ctx(), OperationState.APPLIED)
    assert "GoalMemoryBridge.record_outcome failed" in caplog.text
    assert orch._session_lessons  # the rest of the fan-out still ran


@pytest.mark.asyncio
async def test_no_gls_no_goal_memory_ok(tmp_path, stores):
    orch = _orch(tmp_path)
    orch._stack.governed_loop_service = None
    await orch._publish_outcome(_ctx(), OperationState.APPLIED)
    assert orch._session_lessons


# --------------------------------------------------------------------------
# Boot wiring: one flag-gated constructor
# --------------------------------------------------------------------------


def test_build_learning_memory_off_by_default(monkeypatch):
    monkeypatch.delenv("JARVIS_GOVERNANCE_LEARNING_MEMORY_ENABLED", raising=False)
    assert lb_mod.build_learning_memory() is None


@pytest.mark.parametrize("val", ["1", "true", "YES", " on "])
def test_build_learning_memory_on(monkeypatch, tmp_path, val):
    from backend.core.ouroboros import engine

    monkeypatch.setenv("JARVIS_GOVERNANCE_LEARNING_MEMORY_ENABLED", val)
    real = engine.LearningMemory
    monkeypatch.setattr(engine, "LearningMemory", lambda: real(tmp_path / "lm"))
    mem = lb_mod.build_learning_memory()
    assert isinstance(mem, real)
    assert (tmp_path / "lm").is_dir()


@pytest.mark.parametrize("val", ["0", "false", "", "nope"])
def test_build_learning_memory_off_values(monkeypatch, val):
    monkeypatch.setenv("JARVIS_GOVERNANCE_LEARNING_MEMORY_ENABLED", val)
    assert lb_mod.build_learning_memory() is None


def test_build_learning_memory_failure_logged(monkeypatch, caplog):
    from backend.core.ouroboros import engine

    def _boom():
        raise OSError("read-only")

    monkeypatch.setenv("JARVIS_GOVERNANCE_LEARNING_MEMORY_ENABLED", "true")
    monkeypatch.setattr(engine, "LearningMemory", _boom)
    with caplog.at_level(logging.WARNING):
        assert lb_mod.build_learning_memory() is None
    assert "read-only" in caplog.text


@pytest.mark.asyncio
async def test_stack_gets_bridge_from_built_memory(monkeypatch, tmp_path):
    """The memory the boots build is what ``create_governance_stack`` turns
    into a LearningBridge, and publishing through it records an attempt."""
    from backend.core.ouroboros import engine
    from backend.core.ouroboros.governance.learning_bridge import (
        LearningBridge, OperationOutcome,
    )

    monkeypatch.setenv("JARVIS_GOVERNANCE_LEARNING_MEMORY_ENABLED", "true")
    real = engine.LearningMemory
    monkeypatch.setattr(engine, "LearningMemory", lambda: real(tmp_path / "lm"))
    mem = lb_mod.build_learning_memory()
    bridge = LearningBridge(learning_memory=mem)
    await bridge.publish(OperationOutcome(
        op_id="op", goal="g", target_files=["a.py"],
        final_state=OperationState.APPLIED,
    ))
    assert (tmp_path / "lm" / "memory.json").exists()


def test_both_boots_use_the_shared_constructor():
    harness = (_REPO / "backend/core/ouroboros/battle_test/harness.py").read_text()
    assert "learning_memory=build_learning_memory()" in harness
    sup = (_REPO / "unified_supervisor.py").read_text()
    assert 'getattr(self, "_learning_memory", None),' not in sup
    assert sup.count("learning_memory=self._governance_learning_memory()") == 2
    assert "build_learning_memory()" in sup


def test_flag_registered_default_false():
    from backend.core.ouroboros.governance import flag_registry_seed as seed

    src = Path(seed.__file__).read_text()
    i = src.index('name="JARVIS_GOVERNANCE_LEARNING_MEMORY_ENABLED"')
    assert "default=False" in src[i:i + 200]
