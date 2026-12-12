from __future__ import annotations
import json, pathlib
import backend.core.ouroboros.governance.dag_backpressure_router as r
from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel
from backend.core.ouroboros.governance.autonomy.subagent_types import (
    ExecutionGraph, WorkUnitSpec, execution_graph_from_dict,
)
from backend.core.ouroboros.governance.meta_goal_aggregator import (
    MetaGoalBundle, PooledOp,
)


def _bundle(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("print('x')\n")
    unit = WorkUnitSpec(unit_id="unit-1", repo="jarvis", goal="fix a",
                        target_files=("a.py",))
    graph = ExecutionGraph(graph_id="g1", op_id="mg-1", planner_id="test",
                           schema_version="1", units=(unit,), concurrency_limit=1)
    op = PooledOp(op_id="op-1", file_path="a.py", rationale="fix a")
    return MetaGoalBundle(meta_goal_id="mg-1", graph=graph, eligibility=None,
                          unit_to_op={"unit-1": "op-1"}, ops=(op,))


def test_route_action_per_tier():
    assert r.route_bundle_action(PressureLevel.OK) == "dispatch"
    assert r.route_bundle_action(PressureLevel.WARN) == "dispatch"
    assert r.route_bundle_action(PressureLevel.HIGH) == "dispatch"
    assert r.route_bundle_action(PressureLevel.CRITICAL) == "cryo"


def test_snapshot_hashes(tmp_path):
    b = _bundle(tmp_path)
    hashes = r.snapshot_bundle_target_hashes(b, tmp_path)
    assert hashes and hashes[0][0] == "a.py" and len(hashes[0][1]) == 64


def test_seal_returns_true_on_success(tmp_path):
    b = _bundle(tmp_path)
    cryo = tmp_path / "cryo_bool.jsonl"
    result = r.seal_bundle_cryo(b, project_root=tmp_path, now_ts=123.0, path=str(cryo))
    assert result is True
    assert cryo.exists() and cryo.stat().st_size > 0


def test_seal_returns_false_when_dlq_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_INTAKE_DLQ_ENABLED", "false")
    b = _bundle(tmp_path)
    cryo = tmp_path / "cryo_disabled.jsonl"
    result = r.seal_bundle_cryo(b, project_root=tmp_path, now_ts=1.0, path=str(cryo))
    assert result is False
    # append_dlq is a no-op when DLQ disabled -> file not written
    assert not cryo.exists() or cryo.stat().st_size == 0


def test_seal_writes_faithful_replayable_dict(tmp_path):
    b = _bundle(tmp_path)
    cryo = tmp_path / "cryo.jsonl"
    r.seal_bundle_cryo(b, project_root=tmp_path, now_ts=123.0, path=str(cryo))
    rows = [json.loads(ln) for ln in cryo.read_text().splitlines() if ln.strip()]
    assert len(rows) == 1
    env = rows[0]["envelope"]
    assert env["reason_marker"] == "pressure_cryo"
    assert env["meta_goal_id"] == "mg-1"
    assert env["sealed_at"] == 123.0
    assert env["origin_ops"][0]["op_id"] == "op-1"
    # graph round-trips (faithful, not lossy repr)
    g = execution_graph_from_dict(env["execution_graph"])
    assert g.units[0].unit_id == "unit-1"


# ---------------------------------------------------------------------------
# Task 2: thaw_sealed_bundles
# ---------------------------------------------------------------------------

import asyncio
from backend.core.ouroboros.governance.meta_goal_aggregator import MetaGoalAggregator


class _FakeGate:
    def __init__(self, level): self._level = level
    def pressure(self): return self._level


class _FakeScheduler:
    def __init__(self): self.submitted = []
    async def submit(self, graph): self.submitted.append(graph); return True


def test_thaw_skipped_when_still_critical(tmp_path):
    b = _bundle(tmp_path)
    cryo = str(tmp_path / "cryo.jsonl")
    r.seal_bundle_cryo(b, project_root=tmp_path, now_ts=1.0, path=cryo)
    agg = MetaGoalAggregator()
    sched = _FakeScheduler()
    n = asyncio.run(r.thaw_sealed_bundles(
        aggregator=agg, scheduler=sched,
        gate=_FakeGate(PressureLevel.CRITICAL), project_root=tmp_path, path=cryo))
    assert n == 0 and sched.submitted == []  # frozen stays frozen


def test_thaw_skipped_when_high(tmp_path):
    b = _bundle(tmp_path)
    cryo = str(tmp_path / "cryo.jsonl")
    r.seal_bundle_cryo(b, project_root=tmp_path, now_ts=1.0, path=cryo)
    agg = MetaGoalAggregator()
    sched = _FakeScheduler()
    n = asyncio.run(r.thaw_sealed_bundles(
        aggregator=agg, scheduler=sched,
        gate=_FakeGate(PressureLevel.HIGH), project_root=tmp_path, path=cryo))
    assert n == 0 and sched.submitted == []  # frozen stays frozen


def test_thaw_resubmits_when_not_drifted(tmp_path):
    b = _bundle(tmp_path)                       # a.py written, unchanged
    cryo = str(tmp_path / "cryo.jsonl")
    r.seal_bundle_cryo(b, project_root=tmp_path, now_ts=1.0, path=cryo)
    agg = MetaGoalAggregator()
    sched = _FakeScheduler()
    n = asyncio.run(r.thaw_sealed_bundles(
        aggregator=agg, scheduler=sched,
        gate=_FakeGate(PressureLevel.OK), project_root=tmp_path, path=cryo))
    assert n == 1
    assert len(sched.submitted) == 1 and sched.submitted[0].units[0].unit_id == "unit-1"
    assert len(agg.pending_ops()) == 0     # not re-pooled (not drifted)


def test_thaw_reingests_fresh_when_drifted(tmp_path):
    b = _bundle(tmp_path)
    cryo = str(tmp_path / "cryo.jsonl")
    r.seal_bundle_cryo(b, project_root=tmp_path, now_ts=1.0, path=cryo)
    (tmp_path / "a.py").write_text("print('CHANGED')\n")   # drift the target
    agg = MetaGoalAggregator()
    sched = _FakeScheduler()
    n = asyncio.run(r.thaw_sealed_bundles(
        aggregator=agg, scheduler=sched,
        gate=_FakeGate(PressureLevel.OK), project_root=tmp_path, path=cryo))
    assert n == 1
    assert sched.submitted == []             # stale graph NOT resubmitted
    assert len(agg.pending_ops()) == 1     # origin op re-pooled FRESH
