"""Tests for DAG Backpressure Router wiring in meta_goal_wiring.py.

Task 3: CRITICAL->cryo interception in dispatch_ready_bundles +
        thaw step in _meta_goal_drain_loop (default-OFF).
"""
from __future__ import annotations
import asyncio, json, pathlib
import backend.core.ouroboros.governance.meta_goal_wiring as W
from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel
from backend.core.ouroboros.governance.autonomy.subagent_types import (
    ExecutionGraph, WorkUnitSpec,
)
from backend.core.ouroboros.governance.meta_goal_aggregator import (
    MetaGoalBundle, PooledOp,
)


class _Gate:
    def __init__(self, level): self._l = level
    def pressure(self): return self._l
    def pressure_detail(self):
        class _D:  # minimal shape
            pass
        d = _D(); d.level = self._l; return d


class _Agg:
    def __init__(self, bundles): self._b = bundles
    def drain_ready_bundles(self): return self._b
    async def prewarm_window(self): pass  # no-op so prewarm seam is satisfied


class _Sched:
    def __init__(self): self.submitted = []
    async def submit(self, g): self.submitted.append(g); return True


def _bundle(tmp_path):
    (tmp_path / "a.py").write_text("x\n")
    u = WorkUnitSpec(unit_id="u1", repo="jarvis", goal="g", target_files=("a.py",))
    g = ExecutionGraph(graph_id="g1", op_id="mg-1", planner_id="t",
                       schema_version="1", units=(u,), concurrency_limit=1)
    return MetaGoalBundle(meta_goal_id="mg-1", graph=g, eligibility=None,
                          unit_to_op={"u1": "op1"},
                          ops=(PooledOp(op_id="op1", file_path="a.py"),))


def test_critical_bundle_is_cryo_sealed_not_dispatched(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_DAG_BACKPRESSURE_ROUTER_ENABLED", "1")
    monkeypatch.setenv("JARVIS_CRYO_DLQ_PATH", str(tmp_path / "cryo.jsonl"))
    monkeypatch.setenv("JARVIS_META_GOAL_PROJECT_ROOT", str(tmp_path))  # if used; else patch host
    agg = _Agg([_bundle(tmp_path)]); sched = _Sched()
    asyncio.run(W.dispatch_ready_bundles(
        agg, scheduler=sched, gate=_Gate(PressureLevel.CRITICAL),
        project_root=str(tmp_path)))
    assert sched.submitted == []  # NOT dispatched
    rows = (tmp_path / "cryo.jsonl").read_text().splitlines()
    assert any("pressure_cryo" in ln for ln in rows)  # sealed


class _AggWithOffer(_Agg):
    """_Agg extended with offer() tracking for the re-pool assertion."""
    def __init__(self, bundles):
        super().__init__(bundles)
        self.offered: list = []

    def offer(self, op):
        self.offered.append(op)


def test_failed_seal_repools_ops(tmp_path, monkeypatch):
    """When cryo seal is not durable (DLQ disabled -> size delta == 0) the
    caller must re-offer the bundle's origin ops into the aggregator so the
    next drain tick can retry.  The bundle must NOT be dispatched."""
    monkeypatch.setenv("JARVIS_DAG_BACKPRESSURE_ROUTER_ENABLED", "1")
    monkeypatch.setenv("JARVIS_INTAKE_DLQ_ENABLED", "false")  # forces seal->False
    monkeypatch.setenv("JARVIS_CRYO_DLQ_PATH", str(tmp_path / "cryo.jsonl"))
    b = _bundle(tmp_path)
    agg = _AggWithOffer([b])
    sched = _Sched()
    asyncio.run(W.dispatch_ready_bundles(
        agg, scheduler=sched, gate=_Gate(PressureLevel.CRITICAL),
        project_root=str(tmp_path)))
    assert sched.submitted == []                # still NOT dispatched on CRITICAL
    assert len(agg.offered) == len(b.ops)       # origin ops re-offered (no loss)


def test_off_is_byte_identical_dispatch(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_DAG_BACKPRESSURE_ROUTER_ENABLED", raising=False)
    # OFF: even at CRITICAL, the router does not intercept — legacy dispatch path runs.
    # (Assert dispatch_ready_bundles attempts the normal enforce path, i.e. does NOT
    #  create a cryo file.)
    monkeypatch.setenv("JARVIS_CRYO_DLQ_PATH", str(tmp_path / "cryo.jsonl"))
    agg = _Agg([_bundle(tmp_path)]); sched = _Sched()
    asyncio.run(W.dispatch_ready_bundles(
        agg, scheduler=sched, gate=_Gate(PressureLevel.CRITICAL)))
    assert not (tmp_path / "cryo.jsonl").exists()  # router inert when off
