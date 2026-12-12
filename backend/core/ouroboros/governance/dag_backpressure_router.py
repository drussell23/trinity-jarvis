"""Autonomous DAG Backpressure Router — cryo-suspend Meta-Goal bundles under
CRITICAL host pressure, then autonomously thaw + anti-staleness-revalidate when
pressure recovers. Width morphing (OK/WARN/HIGH) is the gate's existing per-level
fan-out caps; this module owns only the CRITICAL cryo path + thaw. Default-OFF.
"""
from __future__ import annotations

import hashlib
import logging
import os
import pathlib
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
    root = pathlib.Path(project_root)
    out: List[Tuple[str, str]] = []
    for unit in bundle.graph.units:
        for rel in getattr(unit, "target_files", ()) or ():
            try:
                data = (root / rel).read_bytes()
                out.append((rel, hashlib.sha256(data).hexdigest()))
            except OSError:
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
) -> bool:
    """Freeze a bundle into the dedicated cryo DLQ. Returns True only if the row
    was DURABLY written (size grew). Caller MUST recover (re-pool) on False so a
    failed seal under CRITICAL pressure never loses work."""
    p = path or cryo_dlq_path()
    try:
        before = os.path.getsize(p) if os.path.exists(p) else 0
    except OSError:
        before = 0
    # M5: loud-warn if intake DLQ disabled (keep the existing check)
    dlq_enabled = (
        os.environ.get("JARVIS_INTAKE_DLQ_ENABLED", "true").strip().lower()
        not in ("0", "false", "no", "off")
    )
    if not dlq_enabled:
        logger.critical(
            "[DAGBackpressure] intake DLQ disabled — cryo seal for meta=%s will be DROPPED (work at risk)",
            bundle.meta_goal_id,
        )
    try:
        env = _bundle_envelope(bundle, project_root, now_ts)
        append_dlq(env, reason=f"{_CRYO_MARKER}:meta={bundle.meta_goal_id}", path=p)
    except Exception:  # noqa: BLE001
        logger.error(
            "[DAGBackpressure] cryo seal FAILED (envelope/write) meta=%s — bundle NOT frozen",
            getattr(bundle, "meta_goal_id", "?"), exc_info=True)
        return False
    try:
        after = os.path.getsize(p) if os.path.exists(p) else 0
    except OSError:
        after = before
    if after > before:
        logger.warning(
            "[DAGBackpressure] CRYO-SUSPEND meta=%s units=%d -> %s (CRITICAL pressure)",
            bundle.meta_goal_id, len(bundle.graph.units), p)
        return True
    logger.error(
        "[DAGBackpressure] cryo seal NOT DURABLE meta=%s (DLQ disabled or disk write failed) "
        "— bundle NOT frozen; caller must recover", bundle.meta_goal_id)
    return False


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
            raise ValueError("not a cryo envelope")  # keep foreign rows in DLQ
        prior = [tuple(t) for t in env.get("sealed_file_hashes", [])]
        drifted = detect_drift(prior, project_root)
        meta = env.get("meta_goal_id", "?")
        if drifted:
            offered = 0
            for o in env.get("origin_ops", []):
                try:
                    aggregator.offer(PooledOp(
                        op_id=o["op_id"], file_path=o["file_path"],
                        rationale=o.get("rationale", ""), repo=o.get("repo", "jarvis"),
                    ))
                    offered += 1
                except Exception:  # noqa: BLE001
                    continue
            origin_count = len(env.get("origin_ops", []))
            logger.warning(
                "[DAGBackpressure] THAW STALE meta=%s drifted=%s -> re-ingested "
                "%d/%d origin ops FRESH", meta, drifted, offered, origin_count,
            )
            if offered == 0 and origin_count > 0:
                logger.error(
                    "[DAGBackpressure] THAW meta=%s: ALL %d origin-op re-ingests FAILED — work at risk",
                    meta, origin_count,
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
