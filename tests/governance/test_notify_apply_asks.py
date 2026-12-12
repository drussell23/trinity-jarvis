"""A NOTIFY_APPLY op asks an attached cockpit, the way the Iron Gate does.

Pins the 2026-10-21 finding and the operator's choice (2026-10-22):

* GATE logged "auto-applying with notice", but the op was parked on a review
  branch nobody was asked about and expired as a failure after 900 attended
  seconds -- every yellow-tier change of a session thrown away, ``landed 0``;
* with a cockpit attached it is now ASKED, through the Iron Gate's own
  question (numbered choices, standing approvals), and no answer rejects;
* with nobody to ask, the review branch / preview path decides, as before.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.battle_test import operator_prompt_bridge as opb
from backend.core.ouroboros.governance import standing_approvals as sa
from backend.core.ouroboros.governance.phase_runners import gate_runner as gr


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    opb.reset_bridge_for_tests()
    sa.reset_for_tests()
    for name in (sa.ENABLED_ENV, sa.DENY_ENV, gr.NOTIFY_APPLY_ASKS_ENV,
                 "JARVIS_APPROVAL_AUTO_APPROVE", "JARVIS_OV_VOICE_PHRASEBOOK"):
        monkeypatch.delenv(name, raising=False)
    from backend.core.ouroboros.governance.autonomy import sentinel
    monkeypatch.setattr(sentinel, "sentinel_enabled", lambda: False)
    yield
    opb.reset_bridge_for_tests()
    sa.reset_for_tests()


def _flow(monkeypatch, *, cockpits: int):
    import backend.core.ouroboros.battle_test.serpent_flow as sfm
    monkeypatch.setattr(sfm, "_headless_auto_approve_reason", lambda: "no-tty:stdin")
    monkeypatch.setattr(opb, "remote_answerers", lambda: cockpits)
    flow = sfm.SerpentFlow(session_id="t", branch_name="b")
    flow._said = []
    flow.markup_mirror = flow._said.append
    return flow


def _ctx(op="op-1"):
    return SimpleNamespace(
        op_id=op, description="d", target_files=(f"backend/{op}.py",),
        risk_tier=SimpleNamespace(name="NOTIFY_APPLY"),
        risk_reason_code="core_path_modification", validation=None)


def _ask(flow, op="op-1", reason="core_path_modification"):
    return gr.ask_cockpit_notify_apply(
        flow, _ctx(op), reason, {"unified_diff": "--- a\n+++ b\n"}, [])


async def _until(pred, limit=5.0):
    for _ in range(int(limit / 0.02)):
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition never held")


def _text(flow):
    from rich.text import Text
    return "\n".join(Text.from_markup(str(m)).plain for m in flow._said)


async def test_nobody_attached_leaves_it_to_the_review_path(monkeypatch):
    assert await _ask(_flow(monkeypatch, cockpits=0)) is None


async def test_the_switch_turns_the_question_off(monkeypatch):
    monkeypatch.setenv(gr.NOTIFY_APPLY_ASKS_ENV, "off")
    assert await _ask(_flow(monkeypatch, cockpits=1)) is None


async def test_attached_it_asks_and_yes_applies(monkeypatch):
    flow = _flow(monkeypatch, cockpits=1)
    task = asyncio.ensure_future(_ask(flow))
    bridge = opb.get_operator_prompt_bridge()
    await _until(lambda: bridge.pending_ids() == ("iron-gate:op-1",))
    assert bridge.resolve("y", prompt_id="iron-gate:op-1")
    assert await asyncio.wait_for(task, 5) == (False, "", "")
    assert "OK, I'll go ahead with backend/op-1.py." in _text(flow)


async def test_no_keeps_what_the_operator_said(monkeypatch):
    flow = _flow(monkeypatch, cockpits=1)
    task = asyncio.ensure_future(_ask(flow))
    bridge = opb.get_operator_prompt_bridge()
    await _until(lambda: bridge.waiting)
    assert bridge.resolve("n keep the bare except", prompt_id="iron-gate:op-1")
    assert await asyncio.wait_for(task, 5) == (
        True, "user_rejected_notify_apply", "keep the bare except")


async def test_no_answer_rejects_and_says_so(monkeypatch):
    import backend.core.ouroboros.battle_test.serpent_flow as sfm
    monkeypatch.setattr(sfm, "_approval_deadline_s", lambda: 0.3)
    flow = _flow(monkeypatch, cockpits=1)
    assert await asyncio.wait_for(_ask(flow), 5) == (True, "notify_apply_unanswered", "")
    assert "Nobody answered in time, so I didn't change backend/op-1.py." in _text(flow)


async def test_always_covers_the_next_yellow_op_of_its_kind(monkeypatch):
    flow = _flow(monkeypatch, cockpits=1)
    task = asyncio.ensure_future(_ask(flow, "op-1"))
    bridge = opb.get_operator_prompt_bridge()
    await _until(lambda: bridge.waiting)
    assert bridge.resolve("always", prompt_id="iron-gate:op-1")
    assert (await asyncio.wait_for(task, 5))[0] is False
    # Same kind, next op: not asked, and said.
    assert (await asyncio.wait_for(_ask(flow, "op-2"), 5))[0] is False
    assert sa.get_standing_approvals().holds("NOTIFY_APPLY", "core_path_modification")


async def test_a_broken_ask_does_not_apply(monkeypatch):
    monkeypatch.setattr(opb, "remote_answerers", lambda: 1)

    async def boom(*a, **k):
        raise RuntimeError("surface died")

    flow = SimpleNamespace(request_execution_permission=boom)
    assert await _ask(flow) == (True, "notify_apply_ask_failed", "")


def test_the_gate_asks_before_any_review_branch_and_stops_claiming_auto_apply():
    src = inspect.getsource(gr.GATERunner)
    ask_at = src.index("ask_cockpit_notify_apply(")
    review_at = src.index("coordinate_notify_apply_review(")
    assert ask_at < review_at
    # The review branch is only consulted when nobody was asked.
    tree = ast.parse(inspect.getsource(gr))
    guarded = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.If) and "_asked is None" in ast.unparse(n.test)
        and "coordinate_notify_apply_review" in ast.unparse(n)
    ]
    assert guarded
    assert "auto-applying with notice" not in inspect.getsource(gr)


def test_changes_render_as_a_diff_for_the_question():
    ch = SimpleNamespace(path="x.py", old_content="a\n", new_content="b\n")
    diff = gr._changes_as_diff([ch])
    assert "--- a/x.py" in diff and "-a" in diff and "+b" in diff
    assert gr._changes_as_diff(None) == ""
