"""Parity tests for :class:`PLANRunner` (Wave 2 (5) Slice 3).

Verbatim transcription of orchestrator.py PLAN block (~2259-3012, the
big one at ~750 lines). Pins observable output across five terminal
exit paths + the happy success path to GENERATE.

Parity contract:

1. PlanGenerator.generate_plan runs with deadline + wait_for
2. plan_required_unavailable terminal (review required + no plan)
3. the plan gate (governance.plan_gate) answered on its one rendezvous,
   PlanApprovalController -- never an approval provider's method
4. plan_rejected terminal (human rejection)
5. deferred_approval_channel / plan_approval_expired terminals (nobody
   attached / attended and undecided): an expiry never goes on
6. user_cancelled terminal (pre-GENERATE cancel check)
7. Happy path — advance to GENERATE with implementation_plan stamped
8. Tier 6 personality voice line reads advisory from constructor
9. Authority invariant: no forbidden execution-engine imports
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.ouroboros.governance.ledger import OperationState
from backend.core.ouroboros.governance.op_context import (
    OperationContext,
    OperationPhase,
)
from backend.core.ouroboros.governance.phase_runner import (
    PhaseResult,
    PhaseRunner,
)
from backend.core.ouroboros.governance.phase_runners.plan_runner import (
    PLANRunner,
)
from backend.core.ouroboros.governance.risk_engine import RiskTier


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeComm:
    def __init__(self):
        self.heartbeats: List[Dict[str, Any]] = []

    async def emit_heartbeat(self, **kwargs):
        self.heartbeats.append(kwargs)


class _FakeStack:
    def __init__(self):
        self.comm = _FakeComm()
        self._emergency_engine = None
        self.governed_loop_service = None


@dataclass
class _FakeConfig:
    project_root: Path


@dataclass
class _FakeOrchestrator:
    _stack: _FakeStack
    _config: _FakeConfig
    _generator: Any = None
    _approval_provider: Any = None
    _pre_action_narrator: Any = None
    _reasoning_narrator: Any = None
    ledger_records: List = field(default_factory=list)
    session_lessons: List = field(default_factory=list)
    plan_shadow_calls: int = 0
    cancel_requested: bool = False

    async def _run_plan_shadow(self, ctx):
        self.plan_shadow_calls += 1
        return ctx

    async def _record_ledger(self, ctx, state: OperationState, extra: Dict[str, Any]):
        self.ledger_records.append((ctx, state, extra))

    def _add_session_lesson(self, kind: str, msg: str, op_id: str):
        self.session_lessons.append((kind, msg, op_id))

    def _is_cancel_requested(self, op_id: str) -> bool:
        return self.cancel_requested


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _plan_ctx(tmp_path: Path) -> OperationContext:
    (tmp_path / "a.py").write_text("pass\n")
    return (
        OperationContext.create(
            target_files=(str(tmp_path / "a.py"),), description="plan parity",
        )
        .advance(OperationPhase.ROUTE, risk_tier=RiskTier.SAFE_AUTO)
        .advance(OperationPhase.PLAN)
    )


@pytest.fixture
def ctx(tmp_path):
    return _plan_ctx(tmp_path)


def _gate(monkeypatch, **changes):
    """The plan gate's policy with *changes* (its bounds are policy, not env)."""
    from backend.core.ouroboros.governance import plan_gate
    found = plan_gate.parse(_policy_section())
    monkeypatch.setattr(plan_gate, "settings", lambda: plan_gate.Settings(**{**found.__dict__, **changes}))


def _policy_section():
    from backend.core import policy_file
    return policy_file.section("plan_approval")


@pytest.fixture(autouse=True)
def _disable_plan_approval(monkeypatch):
    # Keep tests deterministic: the gate is off unless a case turns it on.
    _gate(monkeypatch, enabled=False)
    monkeypatch.delenv("JARVIS_PLAN_APPROVAL_MODE", raising=False)


@pytest.fixture
def plan_controller(monkeypatch):
    from backend.core.ouroboros.governance import attention_ledger, plan_approval
    ctrl = plan_approval.PlanApprovalController(max_pending=4, default_timeout_s=60.0)
    monkeypatch.setattr(plan_approval, "get_default_controller", lambda: ctrl)
    attention_ledger.reset_attention_ledger_for_tests()
    yield ctrl
    attention_ledger.reset_attention_ledger_for_tests()


def _answer(ctrl, answer) -> None:
    """A person at a surface: *answer(ctrl, op_id)* once a plan starts to wait."""
    import asyncio
    loop = asyncio.get_running_loop()
    ctrl.on_transition(lambda e: e["event_type"] == "plan_pending"
                       and loop.call_soon(answer, ctrl, e["projection"]["op_id"]))


def _orch(tmp_path: Path, **overrides) -> _FakeOrchestrator:
    base = dict(
        _stack=_FakeStack(),
        _config=_FakeConfig(project_root=tmp_path),
    )
    base.update(overrides)
    return _FakeOrchestrator(**base)


def _mock_plan_result(*, skipped: bool = False, complexity: str = "simple"):
    m = MagicMock()
    m.skipped = skipped
    m.plan_json = "{}" if not skipped else ""
    m.complexity = complexity
    m.ordered_changes = []
    m.risk_factors = []
    m.test_strategy = ""
    m.approach = ""
    m.architectural_notes = ""          # every field PlanResult has (the gate digests them)
    m.planning_duration_s = 0.1
    m.skip_reason = "trivial_op" if skipped else ""
    m.to_prompt_section = MagicMock(return_value="# Plan")
    return m


# ---------------------------------------------------------------------------
# (1) Class wiring
# ---------------------------------------------------------------------------


def test_plan_runner_is_phase_runner():
    assert issubclass(PLANRunner, PhaseRunner)
    assert PLANRunner.phase is OperationPhase.PLAN


# ---------------------------------------------------------------------------
# (2) Happy path — advance to GENERATE with plan stamped
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_happy_path_plan_skipped_advances_to_generate(ctx, tmp_path):
    orch = _orch(tmp_path)
    with patch(
        "backend.core.ouroboros.governance.plan_generator.PlanGenerator"
    ) as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(skipped=True))
        MockPG.return_value = _inst

        result = await PLANRunner(orch, None).run(ctx)

    assert result.status == "ok"
    assert result.reason == "planned"
    assert result.next_phase is OperationPhase.GENERATE
    assert result.next_ctx.phase is OperationPhase.GENERATE
    assert orch.plan_shadow_calls == 1


@pytest.mark.asyncio
async def test_happy_path_plan_success_stamps_implementation_plan(ctx, tmp_path):
    orch = _orch(tmp_path)
    plan = _mock_plan_result(skipped=False)
    plan.plan_json = '{"approach": "refactor"}'
    with patch(
        "backend.core.ouroboros.governance.plan_generator.PlanGenerator"
    ) as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=plan)
        MockPG.return_value = _inst

        result = await PLANRunner(orch, None).run(ctx)

    assert result.status == "ok"
    assert result.next_ctx.implementation_plan == '{"approach": "refactor"}'


# ---------------------------------------------------------------------------
# (3) Terminal — plan_required_unavailable
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_required_but_missing_cancels(ctx, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_SHOW_PLAN_BEFORE_EXECUTE", "true")
    orch = _orch(tmp_path)
    with patch(
        "backend.core.ouroboros.governance.plan_generator.PlanGenerator"
    ) as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(skipped=True))
        MockPG.return_value = _inst

        result = await PLANRunner(orch, None).run(ctx)

    assert result.status == "fail"
    assert result.reason == "plan_required_unavailable"
    assert result.next_phase is None
    assert result.next_ctx.phase is OperationPhase.CANCELLED
    assert result.next_ctx.terminal_reason_code == "plan_required_unavailable"
    assert orch.ledger_records
    assert orch.ledger_records[0][1] is OperationState.FAILED


# ---------------------------------------------------------------------------
# (4) Terminal — plan_rejected
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_stated_plan_rejection_is_remembered_in_the_declared_checkout_not_the_working_folder(
    ctx, tmp_path, monkeypatch, plan_controller,
):
    """As ``test_slice4b_runner_parity``: the hook's store was the WORKING
    folder's, so this file's rejection reached the operator's own
    ``.jarvis/user_preferences`` (2026-07-21)."""
    from backend.core.ouroboros.governance import user_preference_memory as upm
    _gate(monkeypatch, enabled=True, complexities=frozenset({"simple", "complex"}))
    _answer(plan_controller, lambda c, op: c.reject(op, reason="bad approach", reviewer="tester"))
    monkeypatch.delenv("JARVIS_OV_STATE_DIR", raising=False)
    project, elsewhere = tmp_path / "declared", tmp_path / "working-folder"
    project.mkdir()
    elsewhere.mkdir()
    monkeypatch.setenv("JARVIS_OV_WORKSPACE_REDIRECT", f"{elsewhere}{os.pathsep}{project}")
    monkeypatch.chdir(elsewhere)

    orch = _orch(project)
    upm.reset_default_store()
    try:
        with patch(
            "backend.core.ouroboros.governance.plan_generator.PlanGenerator"
        ) as MockPG:
            _inst = MagicMock()
            _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(complexity="simple"))
            MockPG.return_value = _inst
            result = await PLANRunner(orch, None).run(ctx)
    finally:
        upm.reset_default_store()
    assert result.reason == "plan_rejected"
    kept = sorted(p.name for p in (project / ".jarvis" / "user_preferences").glob("feedback_rejection_*.md"))
    assert len(kept) == 1, kept
    assert not (elsewhere / ".jarvis").exists()


@pytest.mark.asyncio
async def test_plan_rejected_terminal(ctx, tmp_path, monkeypatch, plan_controller):
    _gate(monkeypatch, enabled=True, complexities=frozenset({"simple", "complex"}))
    _answer(plan_controller, lambda c, op: c.reject(op, reason="bad approach", reviewer="tester"))
    orch = _orch(tmp_path)

    with patch(
        "backend.core.ouroboros.governance.plan_generator.PlanGenerator"
    ) as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(complexity="simple"))
        MockPG.return_value = _inst

        result = await PLANRunner(orch, None).run(ctx)

    assert result.status == "fail"
    assert result.reason == "plan_rejected"
    assert result.next_ctx.phase is OperationPhase.CANCELLED
    assert orch.session_lessons  # session lesson recorded


# ---------------------------------------------------------------------------
# (5) Terminal — plan_approval_expired (strict)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_approval_expired_strict_cancels(ctx, tmp_path, monkeypatch, plan_controller):
    """Someone attached and nobody decided within the attended window: the
    op EXPIRES (the retired EXPIRE_GRACE knob, set, changes nothing)."""
    from backend.core.ouroboros.governance import attention_ledger
    _gate(monkeypatch, enabled=True, complexities=frozenset({"simple"}), decision_s=0.1, absent_s=30.0)
    monkeypatch.setenv("JARVIS_PLAN_APPROVAL_EXPIRE_GRACE", "true")
    attention_ledger.get_attention_ledger().set_count(attention_ledger.SOURCE_REPL, 1)
    orch = _orch(tmp_path)

    with patch(
        "backend.core.ouroboros.governance.plan_generator.PlanGenerator"
    ) as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(complexity="simple"))
        MockPG.return_value = _inst

        result = await PLANRunner(orch, None).run(ctx)

    assert result.status == "fail"
    assert result.reason == "plan_approval_expired"
    assert result.next_ctx.phase is OperationPhase.EXPIRED


@pytest.mark.asyncio
async def test_nobody_to_ask_defers(ctx, tmp_path, monkeypatch, plan_controller):
    _gate(monkeypatch, enabled=True, complexities=frozenset({"simple"}), decision_s=30.0, absent_s=0.1)
    orch = _orch(tmp_path)
    with patch("backend.core.ouroboros.governance.plan_generator.PlanGenerator") as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(complexity="simple"))
        MockPG.return_value = _inst
        result = await PLANRunner(orch, None).run(ctx)
    assert (result.status, result.reason) == ("fail", "deferred_approval_channel")
    assert result.next_ctx.phase is OperationPhase.CANCELLED
    assert orch.ledger_records[-1][2]["reason"] == "deferred_approval_channel"


@pytest.mark.asyncio
async def test_approval_goes_on_to_generate(ctx, tmp_path, monkeypatch, plan_controller):
    _gate(monkeypatch, enabled=True, complexities=frozenset({"simple"}))
    _answer(plan_controller, lambda c, op: c.approve(op, reviewer="tester"))
    orch = _orch(tmp_path)
    with patch("backend.core.ouroboros.governance.plan_generator.PlanGenerator") as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(complexity="simple"))
        MockPG.return_value = _inst
        result = await PLANRunner(orch, None).run(ctx)
    assert result.next_phase is OperationPhase.GENERATE
    assert plan_controller.snapshot(ctx.op_id)["state"] == "approved"


# ---------------------------------------------------------------------------
# (6) Terminal — user_cancelled (cooperative pre-GENERATE)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_cancelled_terminal(ctx, tmp_path):
    orch = _orch(tmp_path)
    orch.cancel_requested = True
    with patch(
        "backend.core.ouroboros.governance.plan_generator.PlanGenerator"
    ) as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(skipped=True))
        MockPG.return_value = _inst

        result = await PLANRunner(orch, None).run(ctx)

    assert result.status == "fail"
    assert result.reason == "user_cancelled"
    assert result.next_ctx.phase is OperationPhase.CANCELLED


# ---------------------------------------------------------------------------
# (7) Advisory threading (CLASSIFY → PLAN artifact consumption)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_advisory_passed_via_constructor(ctx, tmp_path):
    """Tier 6 personality reads ``_advisory.chronic_entropy`` — parity
    requires the runner to accept advisory via constructor."""
    orch = _orch(tmp_path)
    advisory = MagicMock()
    advisory.chronic_entropy = 0.5
    runner = PLANRunner(orch, None, advisory=advisory)
    # Verify the arg is plumbed through to the instance
    assert runner._advisory is advisory


# ---------------------------------------------------------------------------
# (8) PLAN-shadow hook always runs (Phase B)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_shadow_hook_fires(ctx, tmp_path):
    orch = _orch(tmp_path)
    with patch(
        "backend.core.ouroboros.governance.plan_generator.PlanGenerator"
    ) as MockPG:
        _inst = MagicMock()
        _inst.generate_plan = AsyncMock(return_value=_mock_plan_result(skipped=True))
        MockPG.return_value = _inst

        await PLANRunner(orch, None).run(ctx)

    assert orch.plan_shadow_calls == 1


# ---------------------------------------------------------------------------
# (9) Authority invariant
# ---------------------------------------------------------------------------


def test_plan_runner_bans_execution_authority_imports():
    import inspect
    from backend.core.ouroboros.governance.phase_runners import plan_runner

    src = inspect.getsource(plan_runner)
    for banned in ("candidate_generator", "iron_gate", "change_engine"):
        for line in src.splitlines():
            s = line.strip()
            if s.startswith(("import ", "from ")):
                assert banned not in s, (
                    f"plan_runner.py must not import {banned}: {s}"
                )


# ---------------------------------------------------------------------------
# (10) PlanGenerator ImportError is swallowed — continues to GENERATE
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_generator_import_error_continues_to_generate(ctx, tmp_path):
    orch = _orch(tmp_path)
    with patch(
        "backend.core.ouroboros.governance.plan_generator.PlanGenerator",
        side_effect=ImportError("missing"),
    ):
        result = await PLANRunner(orch, None).run(ctx)
    assert result.status == "ok"
    assert result.next_phase is OperationPhase.GENERATE


__all__ = []
