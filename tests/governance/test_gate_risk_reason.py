"""NOTIFY_APPLY reports why: the classifier's reason reaches the gate.

Both GATE paths read ``ctx.risk_reason_code`` -- a field nothing defined or
wrote -- so every op that kept its CLASSIFY tier logged ``reason=notify_apply``
(live 2026-10-20: op 01a157e2 classified ``core_path_modification`` gated as
``reason=notify_apply``).
"""
from __future__ import annotations

import ast
import dataclasses
from pathlib import Path
from types import SimpleNamespace

from backend.core.ouroboros.governance.op_context import OperationContext, OperationPhase
from backend.core.ouroboros.governance.phase_runners.gate_runner import notify_apply_reason
from backend.core.ouroboros.governance.risk_engine import RiskTier

_GOV = Path(__file__).resolve().parents[2] / "backend" / "core" / "ouroboros" / "governance"


def _routed(reason: str = "core_path_modification") -> OperationContext:
    ctx = OperationContext.create(target_files=("backend/x.py",), description="d")
    return ctx.advance(OperationPhase.ROUTE, risk_tier=RiskTier.NOTIFY_APPLY,
                       risk_reason_code=reason)


def test_the_context_carries_the_classifier_reason():
    ctx = _routed()
    assert ctx.risk_reason_code == "core_path_modification"
    # Carried forward by later phases, and part of the hash chain.
    later = ctx.advance(OperationPhase.CONTEXT_EXPANSION)
    assert later.risk_reason_code == "core_path_modification"
    assert _routed("a").context_hash != _routed("b").context_hash


def test_a_fresh_context_has_no_reason():
    assert OperationContext.create(target_files=("x.py",), description="d").risk_reason_code == ""


def test_notify_reason_precedence():
    ctx = _routed()
    assert notify_apply_reason(ctx, "security_surface") == "security_surface"   # the gate's own change
    assert notify_apply_reason(ctx) == "core_path_modification"               # kept CLASSIFY's tier
    assert notify_apply_reason(_routed("")) == "notify_apply"                 # nothing known
    assert notify_apply_reason(SimpleNamespace()) == "notify_apply"           # duck-typed context


def _route_advances(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "advance" and node.args
                and isinstance(node.args[0], ast.Attribute) and node.args[0].attr == "ROUTE"):
            yield {kw.arg for kw in node.keywords}


def test_both_classify_paths_stamp_the_reason_with_the_tier():
    for path in (_GOV / "phase_runners" / "classify_runner.py", _GOV / "orchestrator.py"):
        advances = [kws for kws in _route_advances(path) if "risk_tier" in kws]
        assert advances, f"no ROUTE advance with risk_tier in {path.name}"
        for kws in advances:
            assert "risk_reason_code" in kws, f"{path.name}: tier stamped without its reason"


def test_every_reader_names_a_real_field():
    fields = {f.name for f in dataclasses.fields(OperationContext)}
    assert "risk_reason_code" in fields
