"""An operation that steps aside to resume later -- for money, or for the user -- has not ended: the
orchestrator's own exit says it is paused, and its goal stays its own (no second job starts for it)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.core import event_spine
from backend.core.ouroboros.governance import budget_desk as bd, goal_reconciliation_ledger as gr, op_events
from backend.core.ouroboros.governance.budget_wait import Waiting
from backend.core.ouroboros.governance.observability import phase8_producers, trajectory_recorder
from backend.core.ouroboros.governance.op_context import OperationContext
from backend.core.ouroboros.governance.orchestrator import GovernedOrchestrator
from backend.core.ouroboros.governance.preemption import OperationPreemptedError
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, fold

WAIT = bd.WaitForBudget(Waiting("op-1", "ouroboros:goal:g-1", "claude", 0.4, 5000.0, "day"))


@pytest.fixture
def said(monkeypatch):
    kept, released = [], []

    def publish(kind, say, **fields):
        kept.append({"kind": kind, "say": say, "at": 1.0, "seq": len(kept) + 1, **fields})
        return True

    async def terminal(*, goal_id, op_id, outcome="", **_):
        released.append((goal_id, op_id, outcome))
    op_events.reset_for_tests()
    monkeypatch.setattr(event_spine, "publish", publish)
    monkeypatch.setattr(event_spine, "spine", lambda: SimpleNamespace(s=SimpleNamespace(op_refs_max=9)))
    for name in ("new_id", "new_id_now"):
        monkeypatch.setattr(event_spine, name, lambda family: f"{family}-1")
    monkeypatch.setattr(gr, "record_terminal", terminal)
    verdicts = []

    async def decided(**kw):
        verdicts.append(kw["phase"])
    monkeypatch.setattr(phase8_producers, "record_decision_async", decided)
    monkeypatch.setattr(trajectory_recorder, "record_outcome", lambda **kw: verdicts.append("outcome"))
    yield SimpleNamespace(events=kept, released=released, verdicts=verdicts)
    op_events.reset_for_tests()


async def leave(raising):
    """The real ``run`` around a pipeline that leaves by *raising*."""
    ctx = OperationContext.create(target_files=("a.py",), description="d", op_id="op-1",
                                  intake_evidence_json='{"goal_id": "g-1", "goal_digest": "d"}')

    async def pipeline(_ctx):
        raise raising

    async def record(*_a, **_k):
        return None
    orch = GovernedOrchestrator.__new__(GovernedOrchestrator)
    orch._run_pipeline, orch._record_ledger = pipeline, record
    return await orch.run(ctx)


@pytest.mark.parametrize("raising, phase", [(WAIT, "waiting for budget"), (OperationPreemptedError("op-1"), "paused")])
async def test_a_paused_op_is_still_live_and_keeps_its_goal(said, raising, phase):
    with pytest.raises(type(raising)):
        await leave(raising)
    assert [e["kind"] for e in said.events] == ["op.started", "op.phase"] and said.released == []
    assert said.verdicts == []
    [op] = fold(CockpitViewModel(), said.events, 0).live_ops
    assert op.phase == phase


async def test_an_op_that_failed_ends_and_lets_its_goal_go(said):
    await leave(ValueError("a bug"))
    assert said.events[-1]["kind"] == "op.failed" and said.verdicts == ["OP_TERMINAL", "outcome"]
    assert said.released == [("g-1", "op-1", "POSTMORTEM:unhandled_pipeline_exception")]
