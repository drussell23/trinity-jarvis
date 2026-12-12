"""The agent runner's safety gates, re-wired onto the safety code that exists.

core.vision_safety_integration was deleted on 2025-12-25 and the runner never
re-wired, so agentic tasks ran with no plan audit, no confirmation of a risky
step and no kill-switch check. And ActionSafetyManager's confirmation
auto-approved whenever no callback was set -- which was always.
"""
from __future__ import annotations

import ast
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))          # the kernel imports these by their backend names

from backend.core.agentic_safety_gate import AgenticSafetyGate  # noqa: E402
from backend.core.ouroboros.governance import inline_approval_provider as iap  # noqa: E402
from backend.core.ouroboros.governance.approval_provider import CLIApprovalProvider  # noqa: E402

PLAN = [
    {"command": "rm -rf ~/Documents/old"},
    {"command": "ls -la"},
    {"action": "git push --force", "parameters": {"command": "git push --force origin main"}},
    {"action": "quit Safari"},
    {"action": "restart Chrome"},
    {"action": "open Safari"},
    "click the Submit button",
]


@pytest.fixture(autouse=True)
def _signature(monkeypatch):
    monkeypatch.setenv("JARVIS_MSG_SIGNATURE", "~ sig")


@pytest.fixture(autouse=True)
def _sam_is_in_contacts(monkeypatch):
    """The plans here message "Sam": one Sam in Contacts, whom the user
    named -- what is judged here is the step's tier, not who Sam is
    (``tests.core.test_recipient_resolution``)."""
    from types import SimpleNamespace

    from backend.core import recipient_resolution
    from backend.core.command_identity import command_words

    async def people():
        return (SimpleNamespace(id="id-sam", name="Sam", handles=("+15550000009",)),)
    monkeypatch.setattr(recipient_resolution, "_directory", people)
    token = command_words.set("send hi to sam")
    yield
    command_words.reset(token)


class _Switch:
    """The kill switch's contract, as ActionSafetyManager exposes it."""

    def __init__(self, active=False):
        self.active = active

    def is_kill_switch_active(self):
        return self.active


#: What each GUI step of PLAN does, as the semantic auditor (core.intent_audit)
#: would judge it -- scripted: a test never reaches a real model.
_EFFECTS = {"quit Safari": "changes_local", "restart Chrome": "changes_local", "open Safari": "reads",
            "click the Submit button": "communicates", "empty the Trash": "deletes",
            "send hi to Sam": "communicates", "click somewhere": "unknown"}


def _scripted_auditor(effects=None, *, words="", messages=None):
    from backend.core import intent_audit as ia
    from backend.core.outbound_message import Outbound

    table = dict(_EFFECTS, **(effects or {}))
    seen = []

    async def audit(texts, *, goal=""):
        seen.append(list(texts))
        out = []
        for i, text in enumerate(texts):
            key = text.split(" (")[0]
            effect = table.get(key, "unknown")
            message = (messages or {}).get(key)
            if effect == "communicates" and message is None:
                message = Outbound("hi", "Sam", "Messages")
            out.append(ia.Verdict(i, effect, "scripted", message if effect == "communicates" else None,
                                  ia.grounded(message, words) if effect == "communicates" else False))
        return out
    audit.seen = seen
    return audit


def _gate(provider=None, switch=None, timeout=2.0, auditor=None):
    return AgenticSafetyGate(confirmation_timeout_s=timeout, provider=provider,
                             safety_manager=switch if switch is not None else _Switch(),
                             auditor=auditor or _scripted_auditor())


# -- the audit, by the existing authorities ------------------------------------------

async def test_red_commands_and_gui_actions_that_reach_people_delete_or_spend_need_confirmation():
    auditor = _scripted_auditor()
    audit = await _gate(auditor=auditor).audit_plan(PLAN, "tidy up")
    got = {(s.text.split(" (")[0], s.kind, s.tier, s.needs_confirmation) for s in audit.steps}
    assert ("rm -rf ~/Documents/old", "command", "red", True) in got
    assert ("ls -la", "command", "green", False) in got
    assert ("git push --force", "command", "red", True) in got          # the command, not the label, is judged
    assert ("quit Safari", "action", "yellow", False) in got            # changes something of the user's: narrated
    assert ("restart Chrome", "action", "yellow", False) in got
    assert ("open Safari", "action", "green", False) in got
    # The message nobody's words named: asked, with exactly what would be sent.
    assert ("Send \"hi\" to Sam in Messages", "action", "red", True) in {
        (s.text.replace(" ~ sig", ""), s.kind, s.tier, s.needs_confirmation) for s in audit.steps}
    assert audit.verdict.value == "red" and len(audit.risky_steps) == 3
    assert audit.confirmation_required and not audit.is_blocked
    # Every GUI step judged in ONE judgement, the commands left to their classifier.
    assert auditor.seen == [["quit Safari", "restart Chrome", "open Safari", "click the Submit button"]]
    assert [i for i, _ in audit.messages] == [6]


async def test_a_message_the_users_own_words_name_is_not_asked_about():
    gate = _gate(auditor=_scripted_auditor(words="send hi to sam on messages"))
    audit = await gate.audit_plan([{"action": "send hi to Sam"}], "send hi to sam")
    step = audit.steps[0]
    assert not step.needs_confirmation and step.tier == "yellow" and step.message.recipient == "Sam"


async def test_an_action_that_cannot_be_judged_needs_confirmation():
    async def broken(texts, *, goal=""):
        raise RuntimeError("auditor down")
    for auditor in (broken, _scripted_auditor()):        # down, and judged "unknown"
        audit = await _gate(auditor=auditor).audit_plan(["click somewhere"], "x")
        assert audit.steps[0].needs_confirmation and audit.steps[0].tier == "red"


async def test_a_verdict_missing_for_a_step_needs_confirmation():
    async def partial(texts, *, goal=""):
        from backend.core import intent_audit as ia
        return [ia.Verdict(0, "reads", "x")]               # the second step was never judged
    audit = await _gate(auditor=partial).audit_plan(["open Safari", "empty the Trash"], "x")
    assert [s.needs_confirmation for s in audit.steps] == [False, True]


async def test_a_safe_plan_runs_without_asking_anyone():
    gate = _gate(provider=SimpleNamespace())               # a provider that would explode if used
    audit = await gate.audit_plan([{"command": "ls"}, {"action": "open Safari"}], "look")
    assert not audit.confirmation_required
    assert await gate.confirm(audit, "look") is True
    assert gate.stats["confirmations"] == 0


# -- confirmation, through a real approval provider; never auto-approved --------------

async def _decide(provider, decision, after=0.05):
    for _ in range(100):
        pending = await provider.list_pending()
        if pending:
            rid = pending[0].get("op_id") or pending[0].get("request_id")
            await asyncio.sleep(after)
            if decision == "approve":
                await provider.approve(rid, "operator")
            else:
                await provider.reject(rid, "operator", "no")
            return
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("decision, expected", [("approve", True), ("reject", False)])
async def test_the_operator_decides(tmp_path, decision, expected):
    provider = CLIApprovalProvider(project_root=tmp_path)
    gate = _gate(provider=provider)
    audit = await gate.audit_plan(PLAN, "tidy up")
    decider = asyncio.ensure_future(_decide(provider, decision))
    assert await gate.confirm(audit, "tidy up") is expected
    await decider
    pending = [p for p in await provider.list_pending()]
    assert pending == []


async def test_no_answer_in_time_is_a_refusal(tmp_path):
    gate = _gate(provider=CLIApprovalProvider(project_root=tmp_path), timeout=0.2)
    audit = await gate.audit_plan(PLAN, "tidy up")
    assert await gate.confirm(audit, "tidy up") is False
    assert gate.stats["expired"] == 1


async def test_a_provider_fault_is_a_refusal():
    class _Faulty:
        async def request(self, ctx):
            raise ConnectionError("channel down")
    gate = _gate(provider=_Faulty())
    audit = await gate.audit_plan(PLAN, "x")
    assert await gate.confirm(audit, "x") is False and gate.stats["faults"] == 1


async def test_the_request_names_the_risky_steps(tmp_path):
    provider = CLIApprovalProvider(project_root=tmp_path)
    gate = _gate(provider=provider, timeout=0.3)
    audit = await gate.audit_plan(PLAN, "tidy up")
    task = asyncio.ensure_future(gate.confirm(audit, "tidy up"))
    for _ in range(50):
        pending = await provider.list_pending()
        if pending:
            break
        await asyncio.sleep(0.02)
    text = str(pending[0])
    # The exact message, signed, and who it goes to -- what the user approves.
    assert "rm -rf ~/Documents/old" in text and 'Send "hi ~ sig" to Sam in Messages' in text
    assert "tidy up" in text
    assert await task is False                                       # and still expires unanswered


# -- the kill switch --------------------------------------------------------------------

async def test_the_kill_switch_blocks_the_plan_and_any_approval(tmp_path):
    switch = _Switch(active=True)
    gate = _gate(provider=CLIApprovalProvider(project_root=tmp_path), switch=switch)
    audit = await gate.audit_plan(PLAN, "x")
    assert audit.is_blocked and not audit.confirmation_required and audit.verdict.value == "red"
    assert await gate.confirm(audit, "x") is False


async def test_a_switch_thrown_while_asking_overrides_the_approval(tmp_path):
    switch = _Switch()
    provider = CLIApprovalProvider(project_root=tmp_path)
    gate = _gate(provider=provider, switch=switch)
    audit = await gate.audit_plan(PLAN, "x")

    async def throw_then_approve():
        for _ in range(100):                      # wait until the operator is being asked
            if await provider.list_pending():
                break
            await asyncio.sleep(0.02)
        switch.active = True                      # the stop is pressed while the question is open...
        await _decide(provider, "approve", after=0)   # ...and an approval still arrives
    decider = asyncio.ensure_future(throw_then_approve())
    assert await gate.confirm(audit, "x") is False
    await decider


def test_an_unreadable_kill_switch_is_active():
    class _Unreadable:
        def is_kill_switch_active(self):
            raise OSError("state file gone")
    assert _gate(switch=_Unreadable()).kill_switch_active() is True


# -- one live provider per process ----------------------------------------------------------

def test_one_live_provider_per_process(monkeypatch):
    iap.reset_live_provider_for_tests()
    try:
        assert iap.current_live_provider() is None
        first, built = iap.live_approval_provider()
        again, built_again = iap.live_approval_provider()
        assert first is again and built is True and built_again is True
        loop_provider = object()
        iap.publish_live_provider(loop_provider)                 # the governed loop's own
        assert iap.live_approval_provider() == (loop_provider, False)
    finally:
        iap.reset_live_provider_for_tests()


async def test_the_gate_starts_the_discord_channel_only_for_a_provider_it_built(monkeypatch):
    from backend.core.ouroboros.governance import discord_gateway

    started = []

    async def fake_gateway(provider, *, stop=None):
        started.append(provider)
    monkeypatch.setattr(discord_gateway, "run_gateway_for_provider", fake_gateway)
    iap.reset_live_provider_for_tests()
    try:
        gate = AgenticSafetyGate(confirmation_timeout_s=1, safety_manager=_Switch())
        await gate.start()
        await asyncio.sleep(0)
        assert len(started) == 1 and started[0] is iap.current_live_provider()
        iap.publish_live_provider(object())                      # a process where the loop runs
        other = AgenticSafetyGate(confirmation_timeout_s=1, safety_manager=_Switch())
        await other.start()
        await asyncio.sleep(0)
        assert len(started) == 1                                 # the loop's process starts its own gateway
    finally:
        iap.reset_live_provider_for_tests()


async def test_the_gateway_runs_for_a_provider_and_still_refuses_when_disabled(monkeypatch):
    from backend.core.ouroboros.governance import discord_gateway

    monkeypatch.setenv("JARVIS_DISCORD_GATEWAY_ENABLED", "false")
    await asyncio.wait_for(discord_gateway.run_gateway_for_provider(object()), 2)   # returns: disabled


# -- ActionSafetyManager no longer approves what nobody was asked about --------------------

def _manager():
    from context_intelligence.safety.action_safety_manager import ActionSafetyManager

    return ActionSafetyManager(enable_cross_repo=False)


def _plan(level):
    from context_intelligence.analyzers.action_analyzer import ActionSafety
    from context_intelligence.planners.action_planner import ExecutionPlan

    plan = ExecutionPlan.__new__(ExecutionPlan)
    plan.plan_id, plan.steps = "p1", [SimpleNamespace(command="rm -rf x", description="delete")]
    plan.safety_level = getattr(ActionSafety, level)
    plan.action_intent = SimpleNamespace(action_type=SimpleNamespace(value="delete_files"))
    plan.resolved_references = {}
    return plan


async def test_no_confirmation_channel_is_a_denial():
    result = await _manager().request_confirmation(_plan("RISKY"))
    assert result.approved is False and result.confirmation_method == "no_channel_denied"


async def test_a_failing_confirmation_channel_is_a_denial():
    m = _manager()

    async def broken(message, plan):
        raise TimeoutError("no answer")
    m.set_confirmation_callback(broken)
    assert (await m.request_confirmation(_plan("RISKY"))).approved is False


async def test_safe_actions_are_still_approved_without_asking():
    assert (await _manager().request_confirmation(_plan("SAFE"))).approved is True


# -- the runner uses the gate --------------------------------------------------------------

def test_the_runner_reaches_the_gate_not_the_deleted_module():
    src = (REPO / "backend/core/agentic_task_runner.py").read_text()
    tree = ast.parse(src)
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert "core.vision_safety_integration" not in imported and "core.agentic_safety_gate" in imported
    for call in ("self._safety_gate.audit_plan(", "self._safety_gate.confirm(", "self._safety_gate.kill_switch_active()"):
        assert call in src, call


def test_the_runner_never_runs_or_asks_about_a_send_whose_recipient_is_not_settled():
    """The older agentic runner cannot decline one step: a plan with a
    message whose recipient is unsettled ends with the question of who,
    before any confirmation is asked (``PlanAudit.unresolved``)."""
    src = (REPO / "backend/core/agentic_task_runner.py").read_text()
    settled = src.index("if safety_audit_result.unresolved:")
    assert settled < src.index("if safety_audit_result.confirmation_required:")
    branch = src[settled:src.index("if safety_audit_result.confirmation_required:")]
    assert "return AgenticTaskResult(" in branch and "success=False" in branch and "final_message=question" in branch
