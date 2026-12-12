"""The Iron Gate asks the operator, the way Claude Code asks for permission.

Pins the 2026-10-20 findings and the policy the operator chose:

* the production daemon has no terminal, so every APPROVAL_REQUIRED gate
  auto-approved ("headless: no-tty") even with a cockpit attached -- it now
  ASKS an attached cockpit, and approves unattended only when nobody is;
* once a human has been asked, nothing answers for them: no answer rejects;
* the single-slot bridge let a second gate cancel the first, which then
  approved itself as "every approval surface dead" -- gates now wait side by
  side, each answered by its own id;
* "yes, and don't ask again for this kind" is a standing approval for the
  session: it answers the waiting gates of its kind and the later ones, is
  announced every time, and is revocable;
* the question is O+V's sentence with numbered answers, and a key sends the
  same word a typed answer would.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.battle_test import operator_prompt_bridge as opb
from backend.core.ouroboros.governance import standing_approvals as sa


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    opb.reset_bridge_for_tests()
    sa.reset_for_tests()
    for name in (sa.ENABLED_ENV, sa.WORDS_ENV, sa.TTL_ENV, sa.MAX_USES_ENV, sa.DENY_ENV,
                 "JARVIS_APPROVAL_AUTO_APPROVE", "JARVIS_OV_VOICE_PHRASEBOOK"):
        monkeypatch.delenv(name, raising=False)
    from backend.core.ouroboros.governance.autonomy import sentinel
    monkeypatch.setattr(sentinel, "sentinel_enabled", lambda: False)
    yield
    opb.reset_bridge_for_tests()
    sa.reset_for_tests()


def _flow(monkeypatch, *, cockpits: int, tty: bool = False):
    import backend.core.ouroboros.battle_test.serpent_flow as sfm
    monkeypatch.setattr(sfm, "_headless_auto_approve_reason",
                        lambda: None if tty else "no-tty:stdin")
    monkeypatch.setattr(opb, "remote_answerers", lambda: cockpits)
    flow = sfm.SerpentFlow(session_id="t", branch_name="b")
    flow._said = []
    flow.markup_mirror = flow._said.append
    return flow


def _ctx(reason="core_path_modification"):
    return SimpleNamespace(risk_tier=SimpleNamespace(name="APPROVAL_REQUIRED"),
                           risk_reason_code=reason, validation=None)


def _gate(flow, op, reason="core_path_modification"):
    return flow.request_execution_permission(
        op_id=op, description="d", target_files=[f"backend/{op}.py"],
        ctx=_ctx(reason))


async def _until(pred, limit=5.0):
    for _ in range(int(limit / 0.02)):
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition never held")


def _text(flow):
    from rich.text import Text
    return "\n".join(Text.from_markup(str(m)).plain for m in flow._said)


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------


def _opted_in(monkeypatch, *, tty=False):
    import backend.core.ouroboros.battle_test.serpent_flow as sfm
    monkeypatch.setattr(sfm, "_headless_auto_approve_reason",
                        lambda: "env:JARVIS_APPROVAL_AUTO_APPROVE")
    monkeypatch.setattr(sfm, "_has_local_terminal", lambda: tty)


def _sentinel_says(monkeypatch, *, approved=False, reason="always a human"):
    from backend.core.ouroboros.governance.autonomy import sentinel
    monkeypatch.setattr(sentinel, "sentinel_enabled", lambda: True)
    monkeypatch.setattr(sentinel, "auto_approval_verdict", lambda *a, **k: sentinel.AutoApprovalVerdict(
        approved, reason, "APPROVAL_REQUIRED"))


async def test_unattended_rejects_and_says_so(monkeypatch):
    flow = _flow(monkeypatch, cockpits=0)
    assert await _gate(flow, "op-1") is False
    assert "Nobody is attached to ask, so I didn't change backend/op-1.py." in _text(flow)
    from backend.core.ouroboros.battle_test.serpent_flow import _gate_approver
    assert _gate_approver(flow, "op-1").startswith("auto:")      # not "operator"


async def test_the_env_opt_in_proceeds_and_says_so(monkeypatch):
    flow = _flow(monkeypatch, cockpits=0)
    _opted_in(monkeypatch)
    assert await _gate(flow, "op-1") is True
    assert "Nobody is attached to ask, so I'm going ahead with backend/op-1.py" in _text(flow)
    from backend.core.ouroboros.battle_test.serpent_flow import _gate_approver
    assert _gate_approver(flow, "op-1").startswith("auto:")


async def test_a_sentinel_refusal_is_not_approved_by_nobody_being_there(monkeypatch):
    flow = _flow(monkeypatch, cockpits=0)
    _sentinel_says(monkeypatch)
    assert await _gate(flow, "op-1") is False


async def test_the_env_opt_in_does_not_override_a_sentinel_refusal(monkeypatch):
    flow = _flow(monkeypatch, cockpits=0)
    _opted_in(monkeypatch)
    _sentinel_says(monkeypatch)
    assert await _gate(flow, "op-1") is False


async def test_a_degraded_sentinel_is_a_refusal(monkeypatch):
    from backend.core.ouroboros.governance.autonomy import sentinel
    flow = _flow(monkeypatch, cockpits=0)
    _opted_in(monkeypatch)
    monkeypatch.setattr(sentinel, "sentinel_enabled", lambda: True)

    def _boom(*a, **k):
        raise RuntimeError("no verdict")
    monkeypatch.setattr(sentinel, "auto_approval_verdict", _boom)
    assert await _gate(flow, "op-1") is False


async def test_a_sentinel_approval_still_proceeds_unattended(monkeypatch):
    flow = _flow(monkeypatch, cockpits=0)
    _sentinel_says(monkeypatch, approved=True, reason="compliance 100%")
    assert await _gate(flow, "op-1") is True


@pytest.mark.parametrize("cockpits,tty", [(1, False), (0, True)])
async def test_a_refusal_still_reaches_a_human_who_is_there(monkeypatch, cockpits, tty):
    import backend.core.ouroboros.battle_test.serpent_flow as sfm
    monkeypatch.setattr(sfm, "_approval_deadline_s", lambda: 0.3)
    flow = _flow(monkeypatch, cockpits=cockpits)
    _opted_in(monkeypatch, tty=tty)
    _sentinel_says(monkeypatch)
    assert await asyncio.wait_for(_gate(flow, "op-1"), 5) is False
    assert "Nobody answered in time, so I didn't change backend/op-1.py." in _text(flow)


async def test_with_a_cockpit_attached_it_asks(monkeypatch):
    flow = _flow(monkeypatch, cockpits=1)
    task = asyncio.ensure_future(_gate(flow, "op-1"))
    bridge = opb.get_operator_prompt_bridge()
    await _until(lambda: bridge.waiting)
    assert bridge.resolve("y", prompt_id="iron-gate:op-1")
    assert await asyncio.wait_for(task, 5) is True
    assert "OK, I'll go ahead with backend/op-1.py." in _text(flow)


async def test_no_answer_is_a_rejection_never_an_approval(monkeypatch):
    import backend.core.ouroboros.battle_test.serpent_flow as sfm
    monkeypatch.setattr(sfm, "_approval_deadline_s", lambda: 0.3)
    flow = _flow(monkeypatch, cockpits=1)
    assert await asyncio.wait_for(_gate(flow, "op-1"), 5) is False
    assert "Nobody answered in time, so I didn't change backend/op-1.py." in _text(flow)


async def test_a_second_gate_does_not_approve_the_first(monkeypatch):
    """Single-slot: the second begin cancelled the first, whose race ran out
    of surfaces and returned 'every surface dead' -> approved."""
    import backend.core.ouroboros.battle_test.serpent_flow as sfm
    monkeypatch.setattr(sfm, "_approval_deadline_s", lambda: 1.0)
    flow = _flow(monkeypatch, cockpits=1)
    first = asyncio.ensure_future(_gate(flow, "op-1"))
    bridge = opb.get_operator_prompt_bridge()
    await _until(lambda: bridge.pending_ids() == ("iron-gate:op-1",))
    second = asyncio.ensure_future(_gate(flow, "op-2", reason="dependency_change"))
    await _until(lambda: len(bridge.pending_ids()) == 2)
    assert not first.done()                                  # still waiting, not approved
    assert bridge.resolve("y") is False                      # names no gate, two open
    assert bridge.resolve("n it pins an old version", prompt_id="iron-gate:op-2")
    assert await asyncio.wait_for(second, 5) is False
    assert await asyncio.wait_for(first, 5) is False         # unanswered -> rejected


async def test_a_rejection_keeps_the_operators_reason_per_op(monkeypatch):
    from backend.core.ouroboros.battle_test.serpent_flow import _reject_args
    flow = _flow(monkeypatch, cockpits=1)
    task = asyncio.ensure_future(_gate(flow, "op-1"))
    bridge = opb.get_operator_prompt_bridge()
    await _until(lambda: bridge.waiting)
    assert bridge.resolve("n it loosens the gate", prompt_id="iron-gate:op-1")
    assert await asyncio.wait_for(task, 5) is False
    assert _reject_args(flow, "rejected via Iron Gate", "op-1") == ("it loosens the gate", "stated")


# ---------------------------------------------------------------------------
# Standing approvals
# ---------------------------------------------------------------------------


async def test_always_approves_this_kind_and_the_ones_waiting(monkeypatch):
    flow = _flow(monkeypatch, cockpits=1)
    bridge = opb.get_operator_prompt_bridge()
    first = asyncio.ensure_future(_gate(flow, "op-1"))
    twin = asyncio.ensure_future(_gate(flow, "op-2"))                 # same kind
    other = asyncio.ensure_future(_gate(flow, "op-3", reason="dependency_change"))
    await _until(lambda: len(bridge.pending_ids()) == 3)
    assert bridge.resolve("always", prompt_id="iron-gate:op-1")
    assert await asyncio.wait_for(first, 5) is True
    assert await asyncio.wait_for(twin, 5) is True                   # answered by the grant
    assert not other.done()                                          # a different kind still asks
    said = _text(flow)
    assert "I won't ask again about changes to core code this session" in said
    # A later gate of the kind does not ask at all, and says why.
    assert await asyncio.wait_for(_gate(flow, "op-4"), 5) is True
    assert "you said yes to changes to core code for this session" in _text(flow)
    bridge.resolve("n", prompt_id="iron-gate:op-3")
    assert await asyncio.wait_for(other, 5) is False


def test_a_grant_needs_a_reason_and_can_be_denied_or_revoked(monkeypatch):
    s = sa.StandingApprovals()
    assert s.grant("APPROVAL_REQUIRED", "") is None                  # a blank cheque
    monkeypatch.setenv(sa.DENY_ENV, "delete_operation")
    assert s.grant("APPROVAL_REQUIRED", "delete_operation") is None
    assert s.grant("APPROVAL_REQUIRED", "similarity_escalation: near copy of a.py")
    # The kind is the code; the detail differs per op.
    assert s.covering("APPROVAL_REQUIRED", "similarity_escalation: near copy of b.py")
    assert s.covering("NOTIFY_APPLY", "similarity_escalation") is None   # tier is part of the kind
    assert s.revoke("similarity_escalation") == 1 and not s.grants()


def test_a_grant_expires_and_runs_out(monkeypatch):
    s = sa.StandingApprovals()
    monkeypatch.setenv(sa.MAX_USES_ENV, "2")
    s.grant("APPROVAL_REQUIRED", "too_many_files")
    assert s.covering("APPROVAL_REQUIRED", "too_many_files")
    assert s.covering("APPROVAL_REQUIRED", "too_many_files")
    assert s.covering("APPROVAL_REQUIRED", "too_many_files") is None


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text,addressed,want", [
    ("y", False, True),
    ("go fix the flaky test", False, None),          # unaddressed sentence: a goal
    ("n it loosens the gate", True, False),           # addressed: the reason travels
    ("always", True, True),
    ("always and forever", True, None),               # the wide scope only bare
    ("2 more tests", True, None),
])
def test_what_counts_as_an_answer(text, addressed, want):
    assert opb.is_answer(text, addressed=addressed) is want


# ---------------------------------------------------------------------------
# The question
# ---------------------------------------------------------------------------


def test_the_question_reads_like_a_permission_prompt():
    from backend.core.ouroboros.battle_test.focus_shield import PendingPrompt
    from backend.core.ouroboros.cli.ov import gate_lines
    from backend.core.ouroboros.ui import op_voice
    choices = op_voice.gate_choices(standing_word="always", kind_words=op_voice.kind("core_path_modification"))
    prompt = PendingPrompt("iron-gate:op-1", text="I need your OK to change backend/x.py: it changes core code.",
                           timeout_s=0, choices=choices, received_at=1.0)
    lines = gate_lines(prompt, markup=False)
    assert lines[0].endswith(" I need your OK to change backend/x.py: it changes core code.")
    assert lines[1:] == [
        "  ⎿  1  Yes",
        "     2  Yes, and don't ask again for changes to core code this session",
        "     3  No, and tell me what to do differently",
        "     press 1, 2 or 3 or type y, n, or n and why",
    ]


def test_an_ungrantable_gate_offers_two_answers():
    from backend.core.ouroboros.ui import op_voice
    assert [a for a, _l in op_voice.gate_choices()] == ["yes", "no"]


def test_number_keys_send_the_answer_word():
    from prompt_toolkit.key_binding import KeyBindings
    from backend.core.ouroboros.battle_test import menu_bindings as mb
    from backend.core.ouroboros.ui import op_voice
    shown = SimpleNamespace(choices=op_voice.gate_choices(standing_word="always", kind_words="x"))
    sent = []
    kb = KeyBindings()
    assert mb.install_gate_choice_actions(kb, showing=lambda: shown, answer=sent.append) == 3
    for b in kb.bindings:
        b.handler(SimpleNamespace())
    assert sent == ["yes", "always", "no"]


def test_the_frame_carries_the_choices():
    from backend.core.ouroboros.battle_test.focus_shield import parse_prompt_frame
    p = parse_prompt_frame({"prompt_id": "iron-gate:op-1", "text": "q",
                            "choices": [["yes", "Yes"], ["no", "No"], ["", "dropped"]]})
    assert p.choices == (("yes", "Yes"), ("no", "No"))


def test_blocked_is_a_refusal_not_a_question():
    from backend.core.ouroboros.ui import op_voice
    said = op_voice.say("blocked", what="governance/x.py",
                        reason=op_voice.reason("self_modification_unsanctioned_source"))
    assert said == ("I won't change governance/x.py on my own: that's part of my own "
                    "governance. If it should change, that's yours to make.")
    assert "sign-off" not in said and "/review" not in said


# ---------------------------------------------------------------------------
# The gate knows what it is asking about
# ---------------------------------------------------------------------------


def test_gate_settles_a_reason_and_approve_stamps_it():
    import inspect
    from backend.core.ouroboros.governance.phase_runners import gate_runner, slice4b_runner
    from backend.core.ouroboros.governance import orchestrator
    assert '"risk_reason": settled_reason(ctx, self._tier_reason(risk_tier))' in inspect.getsource(gate_runner)
    s4b = inspect.getsource(slice4b_runner.Slice4bRunner.run)
    assert "ctx.advance(OperationPhase.APPROVE, risk_tier=risk_tier," in s4b
    assert "risk_reason_code=_gate_reason" in inspect.getsource(orchestrator)
    sf = inspect.getsource(__import__(
        "backend.core.ouroboros.battle_test.serpent_flow", fromlist=["x"]).SerpentApprovalProvider)
    assert 'getattr(ctx, "terminal_reason_code"' not in sf
    assert 'risk_reason=str(getattr(ctx, "risk_reason_code", "") or "")' in sf
