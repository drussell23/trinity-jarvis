"""The cockpit shows, live, where each op is in the pipeline and in the risk
ladder, and why.

Before (screenshot 2026-10-19 21:28):

    ○ classify  ✓ route  ✓ context  ✓ plan  ✓ generate  ✓ validate  ● gate
    gate notify apply

* CLASSIFY read "not reached" on every op: an op is born in it (``create()``)
  and only ``advance()`` notifies, so nothing ever announced it. Stages behind
  a checkpoint resume read the same way.
* The tier was printed once on the header; its reason was dropped at INTENT,
  every change GATE made (up to 15 checks) was silent, and NOTIFY_APPLY's
  reason was the literal placeholder ``"notify_apply"``.
* ROUTE's lane choice arrived as a DECISION and was discarded; an op waiting
  on a person looked like a stalled stage.
"""
from __future__ import annotations

import ast
import inspect
import time
from typing import Any, List

import pytest

from backend.core.ouroboros.ui import pipeline_view as pv
from backend.core.ouroboros.ui.block_protocol import PIPELINE


def _plain(markup: str) -> str:
    from rich.text import Text
    return Text.from_markup(markup).plain


def _text(state: pv.PipelineState) -> str:
    return "\n".join(_plain(x) for x in pv.expanded_lines(state))


# --------------------------------------------------------------------------
# 1. the pipeline position
# --------------------------------------------------------------------------

def test_the_origin_is_derived_from_the_state_machine() -> None:
    assert pv.origin() == "CLASSIFY"


def test_intent_marks_the_stage_the_op_was_born_in() -> None:
    st = pv.PipelineState("op-1", sensor="TestFailure")
    st.classified("SAFE_AUTO", "test_file_only")
    assert st.phase == "CLASSIFY"
    st.enter("ROUTE")
    assert "✓ classify" in _plain(pv.expanded_lines(st)[1])


def test_stages_behind_a_resume_read_as_passed_and_optional_ones_stay_hidden() -> None:
    st = pv.PipelineState("op-r")
    st.enter("VALIDATE")            # resumed straight into VALIDATE
    strip = _plain(pv.expanded_lines(st)[1])
    for done in ("✓ classify", "✓ route", "✓ generate"):
        assert done in strip
    assert "● validate" in strip and "○ gate" in strip
    assert "plan" not in strip and "context" not in strip


def test_a_stage_shows_its_decision_and_a_wait_lasts_only_while_current() -> None:
    st = pv.PipelineState("op-d")
    st.classified("NOTIFY_APPLY")
    st.enter("ROUTE")
    st.decide("standard")
    st.enter("GENERATE")
    assert "✓ route standard" in _plain(pv.expanded_lines(st)[1])
    st.enter("GATE"); st.enter("APPROVE")
    st.wait("waiting for operator until 22:41")
    assert "● approve waiting for operator until 22:41" in _plain(pv.expanded_lines(st)[1])
    st.enter("APPLY")
    strip = _plain(pv.expanded_lines(st)[1])
    assert "✓ approve" in strip and "waiting" not in strip


# --------------------------------------------------------------------------
# 2. the risk position
# --------------------------------------------------------------------------

def test_the_tiers_are_risk_tiers_own_in_severity_order() -> None:
    from backend.core.ouroboros.governance.risk_engine import RiskTier
    assert [t.name for t in pv.tiers()] == [t.name for t in sorted(RiskTier, key=lambda t: t.value)]


def test_the_ladder_lights_the_current_tier_and_says_why() -> None:
    st = pv.PipelineState("op-k")
    st.classified("NOTIFY_APPLY", "multi_file")
    text = _text(st)
    assert "risk" in text and "● notify" in text and "○ safe" in text
    assert "multi file" in text
    assert "notify" in _plain(pv.collapsed_line(st))


def test_gate_changes_show_where_the_tier_came_from_and_why() -> None:
    st = pv.PipelineState("op-e")
    st.classified("SAFE_AUTO", "test_file_only")
    changed = st.settle("APPROVAL_REQUIRED", [
        {"from": "SAFE_AUTO", "to": "NOTIFY_APPLY", "why": "test_only_notify_floor"},
        {"from": "NOTIFY_APPLY", "to": "APPROVAL_REQUIRED", "why": "semantic_guardian: removed_import"},
    ])
    assert changed and not st.settle("APPROVAL_REQUIRED", list(st.risk_steps))
    text = _text(st)
    assert "● approval" in text
    assert "gate raised it from safe" in text
    assert "test only notify floor" in text and "semantic guardian" in text


def test_no_tier_no_ladder() -> None:
    st = pv.PipelineState("op-n")
    st.enter("GENERATE")
    assert "risk" not in _text(st)


# --------------------------------------------------------------------------
# 3. the production transport carries all of it
# --------------------------------------------------------------------------

class _Console:
    def print(self, *_a: Any, **_k: Any) -> None:
        pass


@pytest.fixture()
def transport():
    from backend.core.ouroboros.governance.claude_style_transport import ClaudeStyleTransport
    t = ClaudeStyleTransport(_Console())
    sent: List[Any] = []
    t.block_sink = sent.append
    t.sent = sent
    yield t
    t.shutdown()


def _last(transport) -> str:
    blocks = [b for b in transport.sent if b.kind == PIPELINE]
    return "\n".join(_plain(x) for x in blocks[-1].lines)


def test_the_transport_shows_position_route_tier_and_wait(transport) -> None:
    from backend.core.ouroboros.governance.op_context import _notify_phase_transition
    op = "op-live"
    transport._handle_intent(op, {"goal": "add tests", "target_files": ["a.py"],
                                  "risk_tier": "SAFE_AUTO", "risk_reason": "test_file_only"})
    assert "● classify" in _last(transport) and "● safe" in _last(transport)
    _notify_phase_transition(op, "ROUTE")
    transport._handle_decision(op, {"outcome": "standard", "route": "standard",
                                    "reason_code": "urgency_route:default"})
    _notify_phase_transition(op, "GENERATE")
    _notify_phase_transition(op, "VALIDATE")
    _notify_phase_transition(op, "GATE")
    transport._handle_heartbeat(op, {"phase": "gate", "progress_pct": 50.0,
                                     "risk_tier": "APPROVAL_REQUIRED", "risk_steps": [
                                         {"from": "SAFE_AUTO", "to": "APPROVAL_REQUIRED",
                                          "why": "similarity_escalation: rewrite"}]})
    _notify_phase_transition(op, "APPROVE")
    transport._handle_heartbeat(op, {"phase": "approve", "progress_pct": 0.0,
                                     "awaiting": "operator", "risk_tier": "APPROVAL_REQUIRED",
                                     "deadline_epoch": time.time() + 600})
    text = _last(transport)
    assert "✓ classify" in text and "✓ route standard" in text
    assert "● approve waiting for operator until" in text
    assert "● approval" in text and "gate raised it from safe" in text
    assert op in transport._op_state, "a route DECISION must not close the op"


# --------------------------------------------------------------------------
# 4. the producers
# --------------------------------------------------------------------------

def _gate_run_tree() -> ast.AsyncFunctionDef:
    from backend.core.ouroboros.governance.phase_runners import gate_runner
    tree = ast.parse(inspect.getsource(gate_runner.GATERunner))
    return next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "run")


def test_every_tier_change_in_gate_goes_through_the_recorder() -> None:
    """Structural: a new gate check that assigns ``risk_tier`` directly would
    be invisible to the cockpit. Each assignment must be ``self._settle(...)``
    (the one ``= self._risk_tier`` seed excepted)."""
    bad = []
    for node in ast.walk(_gate_run_tree()):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for t in targets:
            names = [e.id for e in ast.walk(t) if isinstance(e, ast.Name)]
            if "risk_tier" not in names:
                continue
            v = node.value
            ok = (isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute)
                  and v.func.attr == "_settle") or (
                isinstance(v, ast.Attribute) and v.attr == "_risk_tier")
            if not ok or isinstance(t, ast.Tuple):
                bad.append(node.lineno)
    assert not bad, f"GATERunner.run moves risk_tier without _settle at lines {bad}"


def test_the_recorder_keeps_changes_and_names_the_reason() -> None:
    from backend.core.ouroboros.governance.phase_runners.gate_runner import GATERunner
    from backend.core.ouroboros.governance.risk_engine import RiskTier as T
    g = GATERunner.__new__(GATERunner)
    g._tier_steps = []
    tier = g._settle(T.SAFE_AUTO, T.SAFE_AUTO, "no-op")
    tier = g._settle(tier, T.NOTIFY_APPLY, "test_only_notify_floor")
    tier = g._settle(tier, None, "a helper that returned nothing")
    assert tier is T.NOTIFY_APPLY
    assert g._tier_steps == [("SAFE_AUTO", "NOTIFY_APPLY", "test_only_notify_floor")]
    assert g._tier_reason(T.NOTIFY_APPLY) == "test_only_notify_floor"
    assert g._tier_reason(T.SAFE_AUTO) == ""


def test_intent_carries_the_classifier_reason() -> None:
    import asyncio
    from backend.core.ouroboros.governance.comm_protocol import CommProtocol

    seen = []

    class _T:
        async def send(self, msg):
            seen.append(msg)

    comm = CommProtocol(transports=[_T()])
    asyncio.run(comm.emit_intent(op_id="op-i", goal="g", target_files=[], risk_tier="NOTIFY_APPLY",
                                 blast_radius=0, risk_reason="multi_file"))
    assert seen[-1].payload["risk_reason"] == "multi_file"
    asyncio.run(comm.emit_intent(op_id="op-j", goal="g", target_files=[], risk_tier="SAFE_AUTO",
                                 blast_radius=0))
    assert "risk_reason" not in seen[-1].payload
