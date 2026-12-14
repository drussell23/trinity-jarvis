# Autonomous DAG Backpressure Router — Design Spec

**Date:** 2026-06-26
**Author:** JARVIS Contributors (directing) + O+V
**Branch:** `feature/resource-governor-anti-wedge`
**Status:** Design — APPROVED with refinement (2026-06-26)

> **REFINEMENT (approved during plan-writing):** Recon found `enforce_evaluate_fanout`
> rebuilds its `ExecutionGraph` internally (`parallel_dispatch.py:1375`) and derives
> width from `gate.can_fanout()`. Therefore: (a) **width morphing OK/WARN/HIGH is
> realized through the gate's EXISTING per-level fan-out caps** — set
> `JARVIS_MEMORY_PRESSURE_WARN_FANOUT_CAP=2` / `HIGH_FANOUT_CAP=1` (config, no code);
> (b) `concurrency_limit=1` already serializes, so the **`dependency_ids` serial chain
> is dropped** (redundant + can't survive enforce's rebuild). The router's net-new code
> narrows to **CRITICAL cryo-suspension + autonomous thaw + anti-staleness** (Components
> 2 & 3). Component 1 (§4) becomes gate configuration. Maximum zero-duplication.

---

## 1. Problem

When the Unified System Pressure Gate reports HIGH/CRITICAL, today's fan-out path
either clamps a graph's width and defers overflow (`subagent_scheduler`) or **denies
the submit** entirely at CRITICAL (`parallel_dispatch.enforce_evaluate_fanout` →
`SUBMIT_DENIED`). A denied Meta-Goal bundle can strand. The system *survives* but
*idles* instead of *re-routing*. We want the orchestrator to **morph** the DAG to the
pressure tier and, at the extreme, **cryo-suspend** work losslessly and **thaw** it
when pressure clears.

### Honest scope (corrected during brainstorming)
Remote J-Prime offload was **dropped**: `FailoverLifecycleController` is a *provider-
swing* FSM (it changes which LLM endpoint a generation call uses), **not** a work-unit
relocator — and swinging the provider wouldn't relieve the local resource that
saturates (worktrees + orchestration RAM/disk; cognition is already remote). True
remote work-unit execution is a large new distributed subsystem and is explicitly
out of scope. This router re-routes *locally*: morph + cryo-suspend + thaw.

---

## 2. Reuse map (zero duplication)

| Capability | Existing | Ref |
|---|---|---|
| Serial expression in a DAG | `WorkUnitSpec.dependency_ids` chain + `ExecutionGraph.concurrency_limit`; scheduler enforces dep order; validator rejects cycles | `subagent_types.py:40,150`, `_validate_unit_dag:111` |
| Graph (de)serialization | `execution_graph_to_dict`/`_from_dict` | `subagent_types.py:397` |
| Cryo-DLQ seal | `append_dlq(envelope, *, reason, path=None)` — arbitrary dict, on-disk JSONL, atomic | `intake_dlq.py:95,109` |
| Cryo-DLQ replay | `replay_dlq(path, ingest_fn)` — async drain, dedup by goal_id, survivors kept | `intake_dlq.py:154` |
| Anti-staleness hash compare | `state_drift.detect_drift(prior_hashes, project_root) -> List[str]` (working-tree sha256, zero-LLM, fail-soft) | `state_drift.py:75` |
| Bundle drain driver (tick) | `_meta_goal_drain_loop` (5s, `JARVIS_META_GOAL_TICK_INTERVAL_S`) → `dispatch_ready_bundles` → `enforce_evaluate_fanout` → `scheduler.submit` | `meta_goal_wiring.py:648,436,490`; `parallel_dispatch.py:1426` |
| Pressure read (single-pass) | `MemoryPressureGate.pressure_detail()` (level + per-dim, ONE read) | `memory_pressure_gate.py` (M1) |
| Result composition | `dag_composer.compose_fanout_result` (unchanged — works at any width) | `dag_composer.py:453` |

**Serialization hazard (verified):** `intake_dlq._to_serializable` falls back to a
lossy `repr()` for frozen dataclasses lacking `to_dict()`. The router seals **plain
dicts** (graph via `execution_graph_to_dict`) so replay is faithful.

---

## 3. Architecture

One new pure module + two thin wiring points. All gated default-OFF.

```
_meta_goal_drain_loop (existing 5s tick)
  ├─ dispatch_ready_bundles(agg, scheduler, gate, posture_fn)        [WIRE 1: morph/cryo]
  │     bundles = agg.drain_ready_bundles()
  │     for bundle in bundles:
  │         decision = router.route_bundle(bundle, gate.pressure_detail())   ← NEW
  │         if decision.action == CRYO:   router.seal_bundle_cryo(bundle)    ← NEW (append_dlq, dedicated path)
  │         else:                          submit(router.morph_graph(bundle.graph, level))  ← NEW
  └─ thaw_sealed_bundles(host, gate, scheduler)                       [WIRE 2: thaw, NEW]
        if gate.pressure() in (OK, WARN):
            replay_dlq(cryo_path, ingest_fn=_thaw_ingest)            ← reuse replay
              per envelope: detect_drift(sealed_hashes) →
                 not drifted → submit(morph_graph(rebuilt_graph, level))
                 drifted     → re-ingest origin ops as FRESH (loud log); never silently drop
```

New module: `governance/dag_backpressure_router.py` — pure decision + transform
functions (no I/O except the DLQ seal/replay it delegates to existing helpers).

---

## 4. Component 1 — Elastic Topological Morphing

`morph_graph(graph: ExecutionGraph, level: PressureLevel) -> ExecutionGraph`
(rebuild via `dataclasses.replace`; revalidate through `ExecutionGraph.__post_init__`):

| Tier | concurrency_limit | dependency_ids | Effect |
|---|---|---|---|
| OK | `graph.concurrency_limit` (unchanged, max) | unchanged | full fan-out |
| WARN | `min(graph.concurrency_limit, JARVIS_DAG_BP_WARN_WIDTH=2)` | unchanged | width-capped parallel |
| HIGH | `1` | **chain**: unitᵢ.dependency_ids += (unitᵢ₋₁.unit_id,) | strict serial |
| CRITICAL | — | — | → Component 2 (cryo) |

The chain is built in the existing **owned_paths order** (deterministic); units stay
disjoint (Collision Matrix already guaranteed it), so a linear chain is acyclic and
valid. `compose_fanout_result` is width-agnostic, so APPLY is unchanged. Widths are
env-tunable (`JARVIS_DAG_BP_WARN_WIDTH`, default 2) — no hardcoding.

---

## 5. Component 2 — Smart Cryo-Suspension (zero-loss freeze)

At CRITICAL, `route_bundle` returns `CRYO`; `seal_bundle_cryo(bundle)` calls
`append_dlq` with a **plain-dict** envelope on a **dedicated cryo path**
(`JARVIS_CRYO_DLQ_PATH`, default `.jarvis/cryo_bundles_dlq.jsonl`):

```python
envelope = {
    "meta_goal_id": bundle.meta_goal_id,
    "goal_id": bundle.meta_goal_id,                 # replay dedup key
    "execution_graph": execution_graph_to_dict(bundle.graph),
    "unit_to_op": dict(bundle.unit_to_op),          # granular origin lineage
    "origin_op_ids": [op.op_id for op in bundle.ops],
    "priority": _bundle_priority(bundle),           # preserved priority tag
    "sealed_file_hashes": _snapshot_target_hashes(bundle, project_root),  # for anti-staleness
    "reason_marker": "pressure_cryo",
    "sealed_at": <ts passed in>,                    # no Date.now in pure fn — stamped by caller
}
append_dlq(envelope, reason=f"pressure_cryo:meta={bundle.meta_goal_id}",
           path=cryo_dlq_path())
```

**Dedicated path rationale (key decision):** the shared `.jarvis/intake_dlq.jsonl`
already carries provider-outage entries drained by the failover lifecycle's
`drain_cryo_dlq`. A separate cryo path prevents the two drain loops from fighting over
the same file / mis-ingesting each other's records. Still 100% reuse of the
`append_dlq`/`replay_dlq` machinery — just a distinct file.

`_snapshot_target_hashes` reuses the GENERATE-snapshot idiom (sha256 of each unit's
`target_files` working-tree bytes) so thaw can call `detect_drift` directly.

---

## 6. Component 3 — Autonomous Thaw + Anti-Staleness

New `thaw_sealed_bundles(host, gate, scheduler)` added to `_meta_goal_drain_loop`
(after `_flush_aged_ops`, before `sleep`):

1. **Gate check:** only thaw when `gate.pressure()` is OK or WARN (recovered). At
   HIGH/CRITICAL, leave bundles frozen.
2. **Replay:** `replay_dlq(cryo_dlq_path(), ingest_fn=_thaw_ingest)` — reuses the
   dedup + atomic-survivor-rewrite. `_thaw_ingest(envelope)`:
   - Skip non-`pressure_cryo` rows (defensive; dedicated path should only hold ours).
   - `drifted = detect_drift(envelope["sealed_file_hashes"], project_root)`.
   - **Not drifted →** rebuild graph (`execution_graph_from_dict`), `morph_graph` to
     the *current* level, `await scheduler.submit(...)` (or `enforce_evaluate_fanout`).
     Success → drained (removed from cryo DLQ).
   - **Drifted →** the repo changed under the frozen bundle. **Do not resume the stale
     graph** (would risk merge conflicts the user called out). Re-ingest each origin
     op as a FRESH single-file signal into the aggregator pool so it re-pools and
     re-generates against current code; log `[DAGBackpressure] THAW STALE meta=... drifted=[...]
     -> re-ingested N origin ops fresh`. Re-ingest success → drained; never silent drop.
3. **Fail-soft:** any `_thaw_ingest` exception keeps the entry in the cryo DLQ
   (replay_dlq contract) for the next tick.

**Anti-staleness uses the working-tree hash** (what `detect_drift` does) — this
catches both human edits and concurrent autonomous changes since seal, which is
stricter and safer than `git show HEAD:` (uncommitted local edits also count).

---

## 7. Gating (default-OFF byte-identical)

- Master: `JARVIS_DAG_BACKPRESSURE_ROUTER_ENABLED` (default `false`). When off:
  `dispatch_ready_bundles` submits bundles exactly as today (no morph, no cryo); the
  thaw step is skipped entirely. Byte-identical.
- Sub-knobs (all env, sane defaults): `JARVIS_DAG_BP_WARN_WIDTH` (2),
  `JARVIS_CRYO_DLQ_PATH` (`.jarvis/cryo_bundles_dlq.jsonl`),
  `JARVIS_DAG_BP_THAW_ENABLED` (default `true` *when master on*).
- Composes with the Resource Governor umbrella conceptually but is its own master
  (different subsystem) — do NOT fold into `JARVIS_RESOURCE_GOVERNOR_ENABLED`.

---

## 8. Testing strategy

- **morph_graph (pure):** OK→unchanged; WARN→width=2 (no chain); HIGH→width=1 + linear
  dependency chain in owned_paths order; resulting graph passes `_validate_unit_dag`
  (acyclic); OFF (master off) → identity.
- **route_bundle:** OK/WARN/HIGH → PROCEED(morphed); CRITICAL → CRYO.
- **seal_bundle_cryo:** envelope is a plain JSON-safe dict (round-trips
  `execution_graph_to_dict`→`_from_dict`); written to the dedicated cryo path; faithful
  replay (no lossy repr).
- **thaw anti-staleness:** seal with hashes; mutate a target file; thaw → `detect_drift`
  flags it → drifted path re-ingests fresh (assert origin ops re-pooled, graph NOT
  resubmitted). Unmutated → thaw resubmits the morphed graph.
- **thaw gating:** at CRITICAL, thaw is a no-op; at OK/WARN it drains.
- **OFF parity:** master off → `dispatch_ready_bundles` byte-identical; no cryo file
  created; no thaw.
- Regression: full Resource-Governor + meta-goal suites stay green.

---

## 9. Risks / open questions

- **`drain_ready_bundles` already chunks by `_dynamic_batch_ceiling(gate_allowed,...)`**
  — so at HIGH the aggregator may already emit width-≤3 bundles. The router's morph is
  the authoritative, tier-exact shaping at *submit* time (and the cryo/serial behavior
  the aggregator doesn't do). Confirm no double-clamp surprises in the plan.
- **Origin-op re-ingest API:** the drifted-thaw path needs the aggregator's pooling
  entry point (e.g. `MetaGoalAggregator.add`/`pool_op`) — the plan must name the exact
  method (recon to confirm) so re-ingest is real, not a placeholder.
- **`SUBMIT_DENIED` today:** confirm in the plan whether a denied bundle currently
  strands or falls back to per-op serial — determines how much the morph path improves
  vs. the status quo (it improves either way: cryo+thaw is net-new).

---

## 10. Out of scope

- Remote work-unit execution / J-Prime offload (provider-swing ≠ relocation; large new
  subsystem).
- Changes to `compose_fanout_result`, the Collision Matrix, or the APPLY path.
- Folding into the Resource Governor master flag (separate subsystem, separate master).
