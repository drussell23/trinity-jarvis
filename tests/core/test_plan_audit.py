"""A task's plan is judged by what it does before any of it runs: the user is
asked once about what reaches another person (unless their words named it),
a declined step never runs, and a message goes out signed -- whichever
capability carries it out (2026-11-14 00:57: two sends, neither asked, one to
a conversation nobody named, both unsigned)."""
from __future__ import annotations

import asyncio
import types
from typing import Any, Dict, List

import pytest

from backend.core import headless_command, runtime_task_orchestrator as rto
from backend.core.agentic_safety_gate import AgenticSafetyGate
from backend.core.outbound_message import Outbound

SIG = "~ sig"
ZACH = 'In WhatsApp, open the chat with Zach, then type and send the message "testing jarvis".'
RECENT = 'In Messages, open the most recent conversation, then send the message "testing jarvis".'


class _Switch:
    def __init__(self, active=False):
        self.active = active

    def is_kill_switch_active(self):
        return self.active


class _Provider:
    """The approval channel: records what it was asked, answers *decision*."""

    def __init__(self, approve: bool):
        self.approve, self.asked = approve, []

    async def request(self, context):
        self.asked.append(context.description)
        return "r1"

    async def await_decision(self, request_id, timeout):
        from backend.core.ouroboros.governance.approval_provider import ApprovalStatus
        return types.SimpleNamespace(status=ApprovalStatus.APPROVED if self.approve else ApprovalStatus.REJECTED,
                                     approver="operator")


def _auditor(words: str):
    """The semantic auditor, scripted from each step's text."""
    from backend.core import intent_audit as ia
    seen: List[List[str]] = []

    async def audit(texts, *, goal=""):
        seen.append(list(texts))
        out = []
        for i, text in enumerate(texts):
            if "Zach" in text:
                m = Outbound("testing jarvis", "Zach", "WhatsApp")
            elif "most recent" in text:
                m = Outbound("testing jarvis", "the most recent conversation", "Messages")
            else:
                out.append(ia.Verdict(i, "changes_local", "x"))
                continue
            out.append(ia.Verdict(i, "communicates", "sends", m, ia.grounded(m, words)))
        return out
    audit.seen = seen
    return audit


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setenv("JARVIS_MSG_SIGNATURE", SIG)

    def make(*, approve=False, killed=False, words="whatsapp message zach saying testing jarvis"):
        g = AgenticSafetyGate(confirmation_timeout_s=1, safety_manager=_Switch(killed),
                              provider=_Provider(approve), auditor=_auditor(words))
        monkeypatch.setattr(headless_command, "action_gate", lambda: g)
        return g
    return make


def _authorize(steps: List[Dict[str, Any]]):
    orchestrator = rto.RuntimeTaskOrchestrator.__new__(rto.RuntimeTaskOrchestrator)
    return asyncio.run(orchestrator._authorize(steps, "open whatsapp and message zach saying testing jarvis"))


def _steps():
    return [{"goal": "Open WhatsApp.", "capability": "open_for_user"},
            {"goal": ZACH, "capability": "operate_app"},
            {"goal": RECENT, "capability": "operate_app"},
            {"goal": "What is on screen?", "capability": "look_at_screen"},
            {"goal": "Run ls", "capability": "run_command"}]


def test_the_send_the_user_named_goes_signed_the_invented_one_is_asked_who_not_approved(gate):
    """A conversation nobody named, in an app whose recipients are people in
    Contacts (Messages): it is not even put to the user for approval -- whom
    it is for is not settled (``recipient_resolution``), so the step waits on
    the user saying who, and nothing is sent."""
    g = gate(approve=False)
    out = _authorize(_steps())
    assert g._provider.asked == []                                        # nothing to approve yet
    assert set(out.declined) == {2} and "couldn't find" in out.declined[2] and "Who should I send it to" in out.declined[2]
    assert out.steps[1]["goal"].endswith('send the message "testing jarvis ~ sig".')
    assert [m.recipient for m in out.messages] == ["Zach"]
    # Only steps that could reach someone were judged: not the open (its ceiling
    # is a local change), the reader, or the command (gated where it runs).
    # Each as what would run -- its capability first, then how the planner
    # put it (``action_descriptor``).
    [judged] = g._auditor.seen
    assert [t.split(" | planned as: ")[-1] for t in judged] == [ZACH, RECENT]
    assert all(t.startswith("operate_app: ") for t in judged)


def test_approved_the_asked_send_goes_too_signed(gate):
    """A send that is asked about -- the user named nobody in WhatsApp's
    terms here, but approves -- goes out signed; the Messages one whose
    recipient was never settled still does not."""
    g = gate(approve=True, words="send it")
    out = _authorize(_steps())
    assert len(g._provider.asked) == 1 and "Zach" in g._provider.asked[0]
    assert set(out.declined) == {2} and SIG in out.steps[1]["goal"] and len(out.messages) == 1


def test_no_signature_configured_declines_every_send(gate, monkeypatch):
    gate(approve=True)
    monkeypatch.delenv("JARVIS_MSG_SIGNATURE")
    out = _authorize(_steps())
    assert set(out.declined) == {1, 2} and out.messages == []
    assert "JARVIS_MSG_SIGNATURE is not set" in out.declined[1]


def test_the_kill_switch_blocks_the_plan(gate):
    gate(killed=True)
    assert "kill switch" in _authorize(_steps()).blocked


def test_a_plan_that_only_reads_is_not_judged_at_all(gate):
    g = gate()
    out = _authorize([{"goal": "What is on screen?", "capability": "look_at_screen"}])
    assert g._auditor.seen == [] and out.declined == {} and out.messages == []


def test_a_declined_step_never_runs_on_any_path():
    orchestrator = rto.RuntimeTaskOrchestrator.__new__(rto.RuntimeTaskOrchestrator)
    declined = rto.StepResolution(step_goal="x", resolution=rto.TaskResolution.DECLINED, agent_name=None,
                                  capability_used="operate_app", synthesized=False, error="not approved")
    with pytest.raises(rto.StepNotRun, match="not approved"):
        asyncio.run(orchestrator._dispatch_resolved(declined, "x", {}))
    # The sequential fallback hands it back as it is, with its reason.
    assert asyncio.run(orchestrator._execute_single(declined, {"goal": "x"}, {})).error == "not approved"


def test_the_messages_the_plan_allows_are_in_scope_while_its_steps_run():
    from backend.core import outbound_message as om

    seen = []

    class _Orchestrator(rto.RuntimeTaskOrchestrator):
        async def _decompose(self, query, ctx):
            return [{"goal": ZACH, "capability": "operate_app"}], ""

        async def _authorize(self, plan_steps, query):
            return rto._Authorized(plan_steps, messages=[Outbound("testing jarvis", "Zach", "WhatsApp")])

        async def _resolve_step(self, step, ctx):
            return rto.StepResolution(step_goal=step["goal"], resolution=rto.TaskResolution.EXISTING_AGENT,
                                      agent_name="app_hands", capability_used="operate_app", synthesized=False)

        async def _execute_steps(self, resolutions, plan_steps, ctx):
            seen.append(om.allowed())
            return resolutions

        async def _record_outcome(self, *args, **kwargs):
            return None

    orchestrator = _Orchestrator.__new__(_Orchestrator)
    for name in ("_registry", "_orchestrator", "_planner", "_tier_router", "_topology", "_classifier",
                 "_consciousness", "_gls", "_prime", "_bus"):
        setattr(orchestrator, name, None)
    orchestrator._live_agents = {}
    try:
        asyncio.run(orchestrator.execute("message zach saying testing jarvis"))
    except Exception:  # noqa: BLE001 -- what happens after the steps is not this test's
        pass
    assert seen and [m.recipient for m in seen[0]] == ["Zach"]
    assert om.allowed() == ()


def test_a_capability_whose_most_is_a_local_change_is_not_judged_unless_that_asks(gate, monkeypatch):
    """Opening an app can reach no one: no model call before "open Safari"
    (agent_bindings ceiling) -- unless the operator asks about local changes."""
    from backend.core import agent_bindings

    assert agent_bindings.ceiling_of("open_for_user") == "changes_local"
    assert agent_bindings.ceiling_of("operate_app") == ""                 # no ceiling: judged
    g = gate()
    _authorize([{"goal": "Open Safari.", "capability": "open_for_user"}])
    assert g._auditor.seen == []
    monkeypatch.setenv("JARVIS_CONFIRM_EFFECTS", "changes_local,communicates")
    g = gate()
    _authorize([{"goal": "Open Safari.", "capability": "open_for_user"}])
    [[judged]] = g._auditor.seen
    assert judged.startswith("open_for_user: ") and judged.endswith(" | planned as: Open Safari.")
