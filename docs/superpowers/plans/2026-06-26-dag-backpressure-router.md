# Autonomous DAG Backpressure Router Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Under sustained CRITICAL host pressure, cryo-suspend whole Meta-Goal bundles losslessly (instead of spawning another worktree on a redlining node), then autonomously thaw + anti-staleness-revalidate them when pressure recovers — reusing the existing gate, DLQ, drift-guard, and drain loop with zero duplication.

**Architecture:** One new module `dag_backpressure_router.py` (route decision + cryo seal + thaw + anti-staleness) wired into two existing seams: the per-bundle dispatch in `meta_goal_wiring.dispatch_ready_bundles` (CRITICAL → cryo, else dispatch as today) and a thaw step in `_meta_goal_drain_loop`. Width morphing (OK/WARN/HIGH) is the gate's existing per-level fan-out caps (config, no code). Everything default-OFF byte-identical.

**Tech Stack:** Python 3.9+ (`from __future__ import annotations`), asyncio, existing `intake_dlq`, `state_drift`, `subagent_types` serialization, pytest.

## Global Constraints

- **Python 3.9+**; `from __future__ import annotations` in every new file; `asyncio.wait_for` not `asyncio.timeout`.
- **No hardcoded magic numbers** — thresholds/paths/widths are env vars with defaults.
- **Default-OFF byte-identical** — master `JARVIS_DAG_BACKPRESSURE_ROUTER_ENABLED` (default `false`). When off: `dispatch_ready_bundles` dispatches exactly as today; the thaw step is skipped; no cryo file created. Per-piece git-HEAD parity.
- **Zero duplication** — reuse `intake_dlq.append_dlq`/`replay_dlq`, `state_drift.detect_drift`, `subagent_types.execution_graph_to_dict`/`execution_graph_from_dict`, `MetaGoalAggregator.offer`, `MemoryPressureGate.pressure_detail`/`pressure`. Do NOT reimplement a DLQ, a drift check, or a graph serializer.
- **Dedicated cryo DLQ path** — `JARVIS_CRYO_DLQ_PATH` (default `.jarvis/cryo_bundles_dlq.jsonl`), separate from `.jarvis/intake_dlq.jsonl` (avoids fighting the failover provider-outage drain).
- **Seal plain dicts only** — never seal a frozen dataclass (the `intake_dlq._to_serializable` repr fallback is lossy/unreplayable). Graph → `execution_graph_to_dict`.
- **Anti-staleness = working-tree hash** via `detect_drift` (catches human + concurrent autonomous edits). Drifted bundle → re-ingest origin ops FRESH via `aggregator.offer()`, never blind-resume, never silent-drop.
- **Width morph = gate caps** — `JARVIS_MEMORY_PRESSURE_WARN_FANOUT_CAP=2`, `JARVIS_MEMORY_PRESSURE_HIGH_FANOUT_CAP=1` (config in omni env; no router code). No `dependency_ids` chain.

---

## Reference signatures (from recon — consume verbatim)

```python
# meta_goal_aggregator.py
@dataclass(frozen=True)
class PooledOp:  # :199
    op_id: str; file_path: str; full_content: str = ""; rationale: str = ""
    repo: str = "jarvis"; offered_at: float = field(default_factory=time.monotonic)
@dataclass(frozen=True)
class MetaGoalBundle:  # :223
    meta_goal_id: str; graph: ExecutionGraph; eligibility: FanoutEligibility
    unit_to_op: Dict[str, str]; ops: Tuple[PooledOp, ...]
class MetaGoalAggregator:
    def offer(self, op: PooledOp) -> None: ...        # :319

# subagent_types.py
def execution_graph_to_dict(g: ExecutionGraph) -> dict: ...   # :397
def execution_graph_from_dict(d: dict) -> ExecutionGraph: ...
# ExecutionGraph.units: Tuple[WorkUnitSpec, ...]; WorkUnitSpec.target_files: Tuple[str, ...]

# intake_dlq.py
def append_dlq(envelope: Any, *, reason: str, path: str | None = None) -> None: ...   # :95
async def replay_dlq(path: str | None, ingest_fn: Callable[[Any], Awaitable[Any]]) -> int: ...  # :154

# state_drift.py
def detect_drift(prior_hashes: Sequence[Tuple[str, str]], project_root: Any) -> List[str]: ...  # :75

# meta_goal_wiring.py
async def dispatch_ready_bundles(aggregator, *, scheduler, gate=None, posture_fn=None,
                                 repo="jarvis", wait_timeout_s=None) -> List[FanoutResult]: ...  # :436
async def _meta_goal_drain_loop(host) -> None: ...   # :648  (after _flush_aged_ops, before asyncio.sleep)

# memory_pressure_gate.py
gate.pressure_detail().level -> PressureLevel    # CRITICAL/HIGH/WARN/OK
gate.pressure() -> PressureLevel
```

---

## File Structure

| File | Responsibility | Action |
|---|---|---|
| `backend/core/ouroboros/governance/dag_backpressure_router.py` | route decision + cryo seal + thaw + anti-staleness + env readers | Create |
| `backend/core/ouroboros/governance/meta_goal_wiring.py` | wire CRITICAL→cryo into `dispatch_ready_bundles`; thaw step into `_meta_goal_drain_loop` | Modify |
| `deploy/ouroboros_omni_prod.env` | gate caps (WARN=2/HIGH=1) + router flags (commented) | Modify |
| `tests/governance/test_dag_backpressure_router.py` | router unit tests | Create |
| `tests/governance/test_dag_backpressure_wiring.py` | wiring + thaw integration tests | Create |

---

## Task 1: Router core — route decision, target-hash snapshot, cryo seal

**Files:**
- Create: `backend/core/ouroboros/governance/dag_backpressure_router.py`
- Test: `tests/governance/test_dag_backpressure_router.py`

**Interfaces:**
- Produces: `router_enabled() -> bool`; `cryo_dlq_path() -> str`; `route_bundle_action(level) -> str` (`"cryo"` | `"dispatch"`); `snapshot_bundle_target_hashes(bundle, project_root) -> List[Tuple[str,str]]`; `seal_bundle_cryo(bundle, *, project_root, now_ts, path=None) -> None`.

- [ ] **Step 1: Write the failing test**

```python
# tests/governance/test_dag_backpressure_router.py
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


def test_seal_writes_faithful_replayable_dict(tmp_path, monkeypatch):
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/governance/test_dag_backpressure_router.py -q`
Expected: FAIL — module / functions undefined.

- [ ] **Step 3: Create the module core**

```python
# backend/core/ouroboros/governance/dag_backpressure_router.py
"""Autonomous DAG Backpressure Router — cryo-suspend Meta-Goal bundles under
CRITICAL host pressure, then autonomously thaw + anti-staleness-revalidate when
pressure recovers. Width morphing (OK/WARN/HIGH) is the gate's existing per-level
fan-out caps; this module owns only the CRITICAL cryo path + thaw. Default-OFF.
"""
from __future__ import annotations

import hashlib
import logging
import os
from typing import Any, List, Tuple

from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel
from backend.core.ouroboros.governance.intake_dlq import append_dlq
from backend.core.ouroboros.governance.autonomy.subagent_types import (
    execution_graph_to_dict,
)

logger = logging.getLogger(__name__)


def router_enabled() -> bool:
    return os.environ.get(
        "JARVIS_DAG_BACKPRESSURE_ROUTER_ENABLED", "false",
    ).strip().lower() in ("1", "true", "yes")


def thaw_enabled() -> bool:
    # On by default WHEN the master is on; master gates everything upstream.
    return os.environ.get(
        "JARVIS_DAG_BP_THAW_ENABLED", "true",
    ).strip().lower() in ("1", "true", "yes")


def cryo_dlq_path() -> str:
    raw = os.environ.get("JARVIS_CRYO_DLQ_PATH", "").strip()
    return raw or os.path.join(".jarvis", "cryo_bundles_dlq.jsonl")


_CRYO_MARKER = "pressure_cryo"


def route_bundle_action(level: "PressureLevel") -> str:
    """CRITICAL -> 'cryo' (seal, don't spawn another worktree on a redlining
    node); every other tier -> 'dispatch' (the gate's per-level fan-out cap
    already morphs width through enforce_evaluate_fanout)."""
    return "cryo" if level == PressureLevel.CRITICAL else "dispatch"


def snapshot_bundle_target_hashes(
    bundle: Any, project_root: Any,
) -> List[Tuple[str, str]]:
    """sha256 of each unit's target files (working-tree bytes) — the baseline
    for the thaw anti-staleness check. Mirrors the GENERATE stale-guard idiom.
    New/unreadable file -> empty hash (detect_drift treats it as non-drift)."""
    import pathlib
    root = pathlib.Path(project_root)
    out: List[Tuple[str, str]] = []
    for unit in bundle.graph.units:
        for rel in getattr(unit, "target_files", ()) or ():
            try:
                data = (root / rel).read_bytes()
                out.append((rel, hashlib.sha256(data).hexdigest()))
            except (OSError, IOError):
                out.append((rel, ""))
    return out


def _bundle_envelope(bundle: Any, project_root: Any, now_ts: float) -> dict:
    return {
        "meta_goal_id": bundle.meta_goal_id,
        "goal_id": bundle.meta_goal_id,  # replay_dlq dedup key
        "execution_graph": execution_graph_to_dict(bundle.graph),
        "unit_to_op": dict(bundle.unit_to_op),
        "origin_ops": [
            {"op_id": o.op_id, "file_path": o.file_path,
             "rationale": o.rationale, "repo": o.repo}
            for o in bundle.ops
        ],
        "sealed_file_hashes": [
            list(t) for t in snapshot_bundle_target_hashes(bundle, project_root)
        ],
        "reason_marker": _CRYO_MARKER,
        "sealed_at": now_ts,
    }


def seal_bundle_cryo(
    bundle: Any, *, project_root: Any, now_ts: float, path: str | None = None,
) -> None:
    """Freeze a whole bundle into the dedicated cryo DLQ (plain dict -> faithful
    replay). Fail-soft: append_dlq never raises."""
    env = _bundle_envelope(bundle, project_root, now_ts)
    append_dlq(
        env,
        reason=f"{_CRYO_MARKER}:meta={bundle.meta_goal_id}",
        path=path or cryo_dlq_path(),
    )
    logger.warning(
        "[DAGBackpressure] CRYO-SUSPEND meta=%s units=%d -> %s (CRITICAL pressure)",
        bundle.meta_goal_id, len(bundle.graph.units), path or cryo_dlq_path(),
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/governance/test_dag_backpressure_router.py -q`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add backend/core/ouroboros/governance/dag_backpressure_router.py tests/governance/test_dag_backpressure_router.py
git commit -m "feat(dag-bp): router core — route decision, target-hash snapshot, cryo seal (default-OFF)"
```

---

## Task 2: Autonomous thaw + anti-staleness

**Files:**
- Modify: `backend/core/ouroboros/governance/dag_backpressure_router.py`
- Test: `tests/governance/test_dag_backpressure_router.py` (append)

**Interfaces:**
- Consumes: `cryo_dlq_path`, `_CRYO_MARKER` (Task 1); `state_drift.detect_drift`; `execution_graph_from_dict`; `replay_dlq`; `aggregator.offer` + `PooledOp`; `scheduler.submit`.
- Produces: `async thaw_sealed_bundles(*, aggregator, scheduler, gate, project_root, path=None) -> int`.

- [ ] **Step 1: Write the failing test (append)**

```python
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
    assert agg.snapshot_pool_size() == 0     # not re-pooled (not drifted)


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
    assert agg.snapshot_pool_size() == 1     # origin op re-pooled FRESH
```

> NOTE: `MetaGoalAggregator` must expose a pool-size accessor for the test. If
> `snapshot_pool_size()` does not exist, use the existing snapshot/inspection
> method found in recon, or assert via `len(agg._pool)` — confirm the real
> accessor when implementing and adjust the assertion to the real one.

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/governance/test_dag_backpressure_router.py -q`
Expected: FAIL — `thaw_sealed_bundles` undefined.

- [ ] **Step 3: Implement thaw**

```python
# append to dag_backpressure_router.py

async def thaw_sealed_bundles(
    *, aggregator: Any, scheduler: Any, gate: Any, project_root: Any,
    path: str | None = None,
) -> int:
    """When pressure recovers to OK/WARN, replay sealed bundles. Anti-staleness:
    not drifted -> resubmit the original graph (the scheduler's per-wave gate
    consult re-clamps width to current pressure); drifted -> re-ingest origin ops
    FRESH via aggregator.offer() (re-pool, re-generate against current code).
    Never blind-resume a stale graph; never silently drop. Returns drained count."""
    if not thaw_enabled():
        return 0
    try:
        level = gate.pressure()
    except Exception:  # noqa: BLE001
        return 0
    if level in (PressureLevel.HIGH, PressureLevel.CRITICAL):
        return 0  # still hot — leave bundles frozen
    from backend.core.ouroboros.governance.intake_dlq import replay_dlq
    from backend.core.ouroboros.governance.state_drift import detect_drift
    from backend.core.ouroboros.governance.autonomy.subagent_types import (
        execution_graph_from_dict,
    )
    from backend.core.ouroboros.governance.meta_goal_aggregator import PooledOp

    async def _ingest(env: Any) -> Any:
        if not isinstance(env, dict) or env.get("reason_marker") != _CRYO_MARKER:
            raise ValueError("not a cryo envelope")  # keep foreign rows
        prior = [tuple(t) for t in env.get("sealed_file_hashes", [])]
        drifted = detect_drift(prior, project_root)
        meta = env.get("meta_goal_id", "?")
        if drifted:
            for o in env.get("origin_ops", []):
                try:
                    aggregator.offer(PooledOp(
                        op_id=o["op_id"], file_path=o["file_path"],
                        rationale=o.get("rationale", ""), repo=o.get("repo", "jarvis"),
                    ))
                except Exception:  # noqa: BLE001
                    continue
            logger.warning(
                "[DAGBackpressure] THAW STALE meta=%s drifted=%s -> re-ingested "
                "%d origin ops FRESH", meta, drifted, len(env.get("origin_ops", [])),
            )
            return True  # drained (handled via re-ingest)
        graph = execution_graph_from_dict(env["execution_graph"])
        await scheduler.submit(graph)
        logger.info(
            "[DAGBackpressure] THAW meta=%s units=%d -> resubmitted (no drift)",
            meta, len(graph.units),
        )
        return True

    try:
        return await replay_dlq(path or cryo_dlq_path(), _ingest)
    except Exception:  # noqa: BLE001
        logger.debug("[DAGBackpressure] thaw replay degraded", exc_info=True)
        return 0
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/governance/test_dag_backpressure_router.py -q`
Expected: PASS (6 tests). (If the pool accessor differs, fix the assertion per the NOTE, not the implementation.)

- [ ] **Step 5: Commit**

```bash
git add backend/core/ouroboros/governance/dag_backpressure_router.py tests/governance/test_dag_backpressure_router.py
git commit -m "feat(dag-bp): autonomous thaw + anti-staleness (detect_drift; drifted->offer fresh)"
```

---

## Task 3: Wire CRITICAL→cryo into dispatch + thaw into the drain loop

**Files:**
- Modify: `backend/core/ouroboros/governance/meta_goal_wiring.py` (`dispatch_ready_bundles` loop `:490`; `_meta_goal_drain_loop` after `_flush_aged_ops` `:679`)
- Test: `tests/governance/test_dag_backpressure_wiring.py`

**Interfaces:**
- Consumes: `router_enabled`, `route_bundle_action`, `seal_bundle_cryo`, `thaw_sealed_bundles` (Tasks 1-2); `gate.pressure_detail().level`.

- [ ] **Step 1: Write the failing test**

```python
# tests/governance/test_dag_backpressure_wiring.py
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
        agg, scheduler=sched, gate=_Gate(PressureLevel.CRITICAL)))
    assert sched.submitted == []  # NOT dispatched
    rows = (tmp_path / "cryo.jsonl").read_text().splitlines()
    assert any("pressure_cryo" in ln for ln in rows)  # sealed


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
```

> NOTE: `dispatch_ready_bundles` needs a `project_root` for the seal. Recon the
> real source (likely `gate`-adjacent host config or a module default); thread it
> through the call (add a `project_root` kwarg defaulting to `"."`). Use `"."` if
> none is resolvable — `detect_drift`/snapshot are relative-path safe from repo root.

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/governance/test_dag_backpressure_wiring.py -q`
Expected: FAIL — CRITICAL bundle is dispatched / cryo file not created (router not wired).

- [ ] **Step 3: Wire the dispatch interception** — in `dispatch_ready_bundles`, inside the `for bundle in bundles:` loop (`:490`), BEFORE `synthetic_generation_for_bundle`:

```python
        # DAG Backpressure Router: CRITICAL -> cryo-suspend the whole bundle
        # (don't spawn another worktree on a redlining node). Else dispatch as
        # today (the gate's per-level fan-out cap already morphs width).
        if router_enabled() and gate is not None:
            try:
                from backend.core.ouroboros.governance.dag_backpressure_router import (  # noqa: E501
                    route_bundle_action, seal_bundle_cryo,
                )
                _level = gate.pressure_detail().level
                if route_bundle_action(_level) == "cryo":
                    import time as _t
                    seal_bundle_cryo(bundle, project_root=project_root,
                                     now_ts=_t.time())
                    continue  # skip enforce_evaluate_fanout for this bundle
            except Exception:  # noqa: BLE001 — never break dispatch on router error
                logger.debug("[DAGBackpressure] route/seal degraded", exc_info=True)
```

Add `project_root: Any = "."` to the `dispatch_ready_bundles` signature, and pass it from the drain loop (`host._config.project_root` if present, else `"."`).

- [ ] **Step 4: Wire the thaw step** — in `_meta_goal_drain_loop` (`:679`), after `await _flush_aged_ops(host, agg)` and before `await asyncio.sleep(interval)`:

```python
                if agg is not None and scheduler is not None:
                    try:
                        from backend.core.ouroboros.governance.dag_backpressure_router import (  # noqa: E501
                            router_enabled as _rt_on, thaw_sealed_bundles as _thaw,
                        )
                        if _rt_on():
                            _root = getattr(
                                getattr(host, "_config", None), "project_root", ".")
                            await _thaw(aggregator=agg, scheduler=scheduler,
                                        gate=_resolve_gate(host), project_root=_root)
                    except Exception:  # noqa: BLE001
                        logger.debug("[DAGBackpressure] thaw tick degraded",
                                     exc_info=True)
```

Add `from backend.core.ouroboros.governance.dag_backpressure_router import router_enabled` at the top of `meta_goal_wiring.py` (or keep the lazy imports as shown).

- [ ] **Step 5: Run tests to verify they pass**

Run: `python3 -m pytest tests/governance/test_dag_backpressure_wiring.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/core/ouroboros/governance/meta_goal_wiring.py tests/governance/test_dag_backpressure_wiring.py
git commit -m "feat(dag-bp): wire CRITICAL->cryo into dispatch + thaw into drain loop (default-OFF)"
```

---

## Task 4: Gate-cap width morph config + regression

**Files:**
- Modify: `deploy/ouroboros_omni_prod.env`

- [ ] **Step 1: Full feature suite**

Run: `python3 -m pytest tests/governance/test_dag_backpressure_router.py tests/governance/test_dag_backpressure_wiring.py -q`
Expected: PASS (all).

- [ ] **Step 2: OFF-parity regression (no pre-existing meta-goal/governor tests broken)**

Run: `python3 -m pytest tests/governance/ -k "meta_goal or memory_pressure or governor or backpressure" -q`
Expected: no NEW failures (pre-existing collection errors in unrelated files OK).

- [ ] **Step 3: Stage the env (commented — width morph = gate caps + router flags)**

```bash
# --- DAG Backpressure Router (flip ON with the governor; needs morph caps below) ---
# export JARVIS_DAG_BACKPRESSURE_ROUTER_ENABLED=1
# export JARVIS_DAG_BP_THAW_ENABLED=1
# export JARVIS_CRYO_DLQ_PATH=.jarvis/cryo_bundles_dlq.jsonl
# --- Elastic width morph via the gate's existing per-level fan-out caps ---
# export JARVIS_MEMORY_PRESSURE_WARN_FANOUT_CAP=2
# export JARVIS_MEMORY_PRESSURE_HIGH_FANOUT_CAP=1
```

- [ ] **Step 4: Commit**

```bash
git add deploy/ouroboros_omni_prod.env
git commit -m "chore(omni): stage DAG Backpressure Router flags + elastic morph gate caps (commented)"
```

---

## Self-Review

- **Spec coverage:** Elastic morph (Component 1) → Task 4 gate-cap config (per approved refinement); Smart cryo-suspension (Component 2) → Task 1 (`route_bundle_action`/`seal_bundle_cryo`) + Task 3 (wire CRITICAL→cryo); Autonomous thaw + anti-staleness (Component 3) → Task 2 (`thaw_sealed_bundles` + `detect_drift` + drifted→`offer`) + Task 3 (drain-loop thaw step); dedicated cryo path, plain-dict seal, default-OFF, gating → all tasks. Covered.
- **Placeholder scan:** two explicit NOTEs (pool-size accessor in Task 2; `project_root` source in Task 3) flag a recon-confirm-at-implementation point with a concrete fallback each — not silent placeholders; the implementer confirms the real accessor and adjusts the assertion/threading. All code steps carry complete code.
- **Type consistency:** `route_bundle_action(level)->str`, `seal_bundle_cryo(bundle,*,project_root,now_ts,path)`, `snapshot_bundle_target_hashes(bundle,project_root)->List[Tuple[str,str]]`, `thaw_sealed_bundles(*,aggregator,scheduler,gate,project_root,path)->int`, `router_enabled/thaw_enabled/cryo_dlq_path` — names consistent across tasks and tests. Envelope keys (`meta_goal_id`/`execution_graph`/`origin_ops`/`sealed_file_hashes`/`reason_marker`/`sealed_at`) consistent between seal (Task 1) and thaw (Task 2).
- **Constraint check:** default-OFF byte-identical (router_enabled gate on both seams); zero-dup (append_dlq/replay_dlq/detect_drift/execution_graph_*/offer reused, nothing reimplemented); plain-dict seal (no frozen repr); dedicated cryo path; drifted→offer-fresh (no blind resume / no silent drop); width morph = gate caps (no code).
