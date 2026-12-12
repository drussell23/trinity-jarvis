"""The risk approval and the hearing confirm-back as ONE question, never weaker than either.

* The lattice: disclosures are a union; each constraint is the strictest
  (shortest lifetime, highest voice assurance, a code over a yes); a
  receipt grants each claim for each step's exact content, to one voice,
  in time, once -- and each gate checks only its own claim.
* The plan: on a doubtfully heard request with a risky step, the plan
  audit's ONE question also says what JARVIS understood; a yes from the
  owner's voice gives every covered step its receipt; the hearing gate then
  runs without asking again; a risky step whose content changed since is
  refused; a stop revokes what is unused.
* What is learned: a bare no to a combined question is ambiguous (never
  counted against the recogniser); "no, I said ..." is a correction.
"""
from __future__ import annotations

import asyncio
import json
import time
import types
from typing import Any, Dict, List

import pytest

from backend.core import agent_bindings as ab
from backend.core import command_identity as ci
from backend.core import consent_lattice as cl
from backend.core import ghost_task, intent_audit, policy_file, refusal
from backend.core.voice_gate import Assurance, Standing
from backend.voice import contextual_arbiter as ca
from backend.voice import hearing_confirm as hc
from backend.voice import hearing_outcomes as ho

CONFIRM = {"enabled": True, "lifetime_s": 45.0, "compose_timeout_s": 1.0, "compose_max_tokens": 80,
           "max_question_chars": 200}
OWNER = Standing.VERIFIED_OWNER.value


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    ghost_task.reset_for_tests()
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(CONFIRM) if n == "asr_confirm"
                        else real(n, *a, **k))
    yield
    ghost_task.reset_for_tests()


def req(claim, step=0, digest="d0", disclosure="x", ttl=10.0, assurance=Assurance.SPEAKER.value, reply=cl.REPLY_YES):
    return cl.Requirement(claim, step, digest, disclosure, ttl, assurance, reply)


# -- the lattice ---------------------------------------------------------------------------------------

def test_the_constraints_are_the_strictest_and_the_disclosures_a_union():
    c = cl.compose([req(cl.RISK_APPROVAL, ttl=60.0, assurance=Assurance.LIVE_SPEAKER.value, reply=cl.REPLY_CODE,
                        disclosure="send Sam money"),
                    req(cl.HEARING_DOUBT, ttl=45.0, disclosure="Send Sam 50 dollars"),
                    req(cl.HEARING_DOUBT, step=1, digest="d1", ttl=45.0, disclosure="Send Sam 50 dollars")])
    assert (c.ttl_s, c.assurance, c.reply) == (45.0, Assurance.LIVE_SPEAKER.value, cl.REPLY_CODE)
    assert c.disclosures == ("send Sam money", "Send Sam 50 dollars")                    # once each, in order
    assert c.claims() == {"d0": {cl.RISK_APPROVAL, cl.HEARING_DOUBT}, "d1": {cl.HEARING_DOUBT}}
    assert [r.step for r in c.of(cl.HEARING_DOUBT)] == [0, 1]


def test_an_unknown_assurance_is_the_strictest_and_never_weakens():
    c = cl.compose([req(cl.RISK_APPROVAL, assurance=Assurance.LIVE_SPEAKER.value),
                    req(cl.HEARING_DOUBT, assurance="made_up")])
    assert c.assurance == "made_up"


@pytest.mark.parametrize("bad", [req("made_up"), req(cl.HEARING_DOUBT, reply="nod"), req(cl.HEARING_DOUBT, digest=""),
                                 req(cl.HEARING_DOUBT, ttl=0)])
def test_a_requirement_no_gate_can_name_is_refused(bad):
    with pytest.raises(ValueError):
        cl.compose([bad])
    assert cl.compose([]) is None


def test_a_receipt_grants_each_claim_for_its_exact_step_to_one_voice_in_time_once():
    c = cl.compose([req(cl.RISK_APPROVAL, reply=cl.REPLY_CODE), req(cl.HEARING_DOUBT)])
    r = cl.Receipt.granted(c, OWNER, now=100.0)
    assert r.until == 110.0 and r.holds(cl.HEARING_DOUBT) == frozenset({"d0"})
    assert not r.satisfies(cl.HEARING_DOUBT, "d9", OWNER, now=101.0)                     # other content
    weaker = cl.Receipt.granted(c, "uncertain_or_missing", now=100.0)
    assert not weaker.satisfies(cl.HEARING_DOUBT, "d0", OWNER, now=101.0)              # a less sure answer
    assert r.satisfies(cl.HEARING_DOUBT, "d0", "", now=101.0)                           # sure answer, unchecked ask
    assert r.satisfies(cl.HEARING_DOUBT, "d0", "uncertain_or_missing", now=101.0)
    assert not cl.Receipt.granted(c, "made_up", now=100.0).satisfies(cl.HEARING_DOUBT, "d0", "", now=101.0)
    assert not r.satisfies(cl.HEARING_DOUBT, "d0", OWNER, now=110.0)                     # past its time
    assert r.consume(cl.HEARING_DOUBT, "d0", OWNER, now=101.0)
    assert not r.consume(cl.HEARING_DOUBT, "d0", OWNER, now=101.0)                       # once
    assert r.satisfies(cl.RISK_APPROVAL, "d0", OWNER, now=101.0)                         # the other claim stands
    r.revoke()
    assert not r.satisfies(cl.RISK_APPROVAL, "d0", OWNER, now=101.0)


def test_a_receipt_nobody_answered_grants_nothing():
    r = cl.Receipt.granted(cl.compose([req(cl.HEARING_DOUBT)]), "", now=0.0)
    assert not r.satisfies(cl.HEARING_DOUBT, "d0", "", now=1.0)


# -- the plan's one question ---------------------------------------------------------------------------

def doubtful() -> ci.Utterance:
    from backend.voice import recognition as rec
    words = tuple(rec.Word(t, c, c, ()) for t, c in (("jarvis", 0.99), ("pay", 0.4), ("sam", 0.97), ("fifty", 0.95)))
    return ci.Utterance(client="page", audio=b"RIFF-doubt", spoken=True, turn_id="u1",
                        recognition=rec.Recognition(words, 0.8, 0.4),
                        contextual_reading=ca.Reading("jarvis pay sam fifty", "jarvis pay sam fifty",
                                                      (ca.Change(1, 1, "pay", "pay", "alternatives"),), 0.9,
                                                      ("pay",)))


PAY = {"goal": "Pay Sam 50 dollars", "capability": "send_money", "args": {"to": "Sam", "amount": "50"},
       "effect_class": "spends"}
OPEN = {"goal": "Open the Notes app", "capability": "open_for_user", "args": {}, "effect_class": "changes_local"}
TEXT = {"goal": "Text Sam I paid", "capability": "send_message", "args": {"to": "Sam"}, "effect_class": "communicates"}


class Gate:
    def __init__(self, ttl=60.0):
        self.ttl = ttl

    def timeout_s(self):
        return self.ttl


def risky(i, text="pay Sam 50 dollars"):
    return (i, types.SimpleNamespace(text=text))


def plan_of(*steps):
    return [dict(s) for s in steps]


def for_plan(steps, risks, declined=(), gate=None):
    with ci.utterance_scope(doubtful()):
        return cl.for_plan(steps, risks, declined=set(declined), gate=gate or Gate())


def test_a_doubtful_plan_with_a_risky_step_is_asked_once_for_both_reasons(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    steps = plan_of(PAY, OPEN, TEXT)
    consent = for_plan(steps, [risky(0)])
    claims = consent.composite.claims()
    pay, text = (hc.digest(s["capability"], s["args"], s["goal"]) for s in (PAY, TEXT))
    assert claims == {pay: {cl.RISK_APPROVAL, cl.HEARING_DOUBT}, text: {cl.HEARING_DOUBT}}   # the open is not asked
    assert consent.composite.reply == cl.REPLY_CODE and consent.composite.ttl_s == 45.0       # min(60, 45)
    assert consent.hearing() == ("Pay Sam 50 dollars", "Text Sam I paid")                    # every name and number


def test_a_step_that_replaces_what_is_there_is_confirmed_with_the_approval(monkeypatch):
    """What a step costs (``data_impact``, recorded by ``_authorize``) is
    weighed with what it does: a local edit that wipes a note, planned from
    a doubtful hearing, is said in the one question -- with its arguments."""
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    wipe = {"goal": "Clear the Sam note and write fifty", "capability": "operate_app",
            "args": {"app_name": "Notes"}, "effect_class": "changes_local", "data_impact": "replaces_existing"}
    consent = for_plan(plan_of(PAY, wipe), [risky(0)])
    digest = hc.digest(wipe["capability"], wipe["args"], wipe["goal"])
    assert digest in consent.composite.claims() and "Clear the Sam note and write fifty" in consent.hearing()
    adds = dict(wipe, data_impact="none")
    assert hc.digest(adds["capability"], adds["args"], adds["goal"]) not in for_plan(
        plan_of(PAY, adds), [risky(0)]).composite.claims()


def test_a_clear_request_or_nothing_risky_asks_the_approval_alone(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    assert for_plan(plan_of(PAY), []) is None
    with ci.utterance_scope(ci.Utterance(client="page", spoken=True)):
        assert cl.for_plan(plan_of(PAY), [risky(0)], declined=set(), gate=Gate()) is None
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(CONFIRM, enabled=False))
    assert for_plan(plan_of(PAY), [risky(0)]) is None


def test_a_gate_that_cannot_say_how_long_it_waits_is_asked_alone(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    assert for_plan(plan_of(PAY), [risky(0)], gate=object()) is None


def test_steps_declined_unsayable_or_past_the_length_bound_are_left_to_their_own_gate(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    monkeypatch.setattr(policy_file, "section", lambda n, *a, real=policy_file.section, **k: (
        dict(CONFIRM, max_question_chars=30) if n == "asr_confirm" else real(n, *a, **k)))
    long = dict(TEXT, goal="Text Sam that the payment of fifty dollars went through just now")
    consent = for_plan(plan_of(PAY, long, TEXT), [risky(0)], declined={2})
    assert [r.step for r in consent.composite.of(cl.HEARING_DOUBT)] == [0]                 # 1 too long, 2 declined
    from backend.core import action_descriptor
    monkeypatch.setattr(action_descriptor, "scrubbed", lambda text, beside=(): action_descriptor.UNREADABLE)
    assert for_plan(plan_of(PAY), [risky(0)]) is None                                    # nothing sayable: alone


def test_a_declined_step_is_never_in_the_question(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    consent = for_plan(plan_of(PAY, TEXT), [risky(0)], declined={1})
    assert [r.step for r in consent.composite.of(cl.HEARING_DOUBT)] == [0]


def test_a_yes_from_the_owners_voice_gives_each_covered_step_its_receipt(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    steps = plan_of(PAY, OPEN, TEXT)
    consent = for_plan(steps, [risky(0)])
    assert consent.grant(steps) is None and "consent_receipt" not in steps[0]           # nobody answered yet
    consent.owner = OWNER
    receipt = consent.grant(steps)
    assert steps[0]["consent_receipt"] is receipt and steps[2]["consent_receipt"] is receipt
    assert "consent_receipt" not in steps[1]


def test_the_channel_is_told_what_else_to_say_and_the_strictest_constraints(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    ev = for_plan(plan_of(PAY), [risky(0)]).evidence()
    assert ev == {"hearing": ["Pay Sam 50 dollars"], "assurance": Assurance.SPEAKER.value, "reply": cl.REPLY_CODE,
                  "ttl_s": 45.0}


# -- what is learned ---------------------------------------------------------------------------------------

def _settle(monkeypatch, status, words="", judged=None):
    from tests.voice.test_hearing_outcomes import EVIDENCE, OUTCOMES
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    real = policy_file.section
    sections = {"asr_outcomes": OUTCOMES, "asr_evidence": EVIDENCE, "asr_confirm": CONFIRM,
                "asr_lattice": {"lock_min_confidence": 0.9, "wake_junction_words": 2}}
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(sections[n]) if n in sections
                        else real(n, *a, **k))
    kept: List[Any] = []
    monkeypatch.setattr(ho, "_keep", lambda entry: kept.append(entry))
    if judged is not None:
        monkeypatch.setattr(intent_audit, "_default_brain", Judge(judged))
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    consent = for_plan(plan_of(PAY), [risky(0)])
    consent.owner = OWNER
    asyncio.run(consent.settled(status, words))
    return kept


def test_a_yes_to_the_combined_question_confirms_the_reading(monkeypatch):
    (entry,) = _settle(monkeypatch, "approved")
    assert entry["outcome"] == ho.CONFIRMED_YES


def test_a_bare_no_to_the_combined_question_is_ambiguous_never_against_the_recogniser(monkeypatch):
    (entry,) = _settle(monkeypatch, "rejected", "no cancel it", {"answer": "no", "quote": "no"})
    assert entry["outcome"] == ho.REJECTED_COMBINED_AMBIGUOUS and entry["tier"] == "A"
    from backend.voice import asr_context
    assert not asr_context.verified(entry, {"implicit_min_confidence": 0.8, "implicit_min_snr_db": 20})


def test_a_no_that_says_what_was_meant_is_a_correction(monkeypatch):
    (entry,) = _settle(monkeypatch, "rejected", "no I said fifteen",
                       {"answer": "no", "quote": "no", "instead": "fifteen"})
    assert entry["outcome"] == ho.REJECTED_WITH_CORRECTION


def test_a_no_with_no_words_and_no_answer_at_all_are_kept_apart(monkeypatch):
    (entry,) = _settle(monkeypatch, "rejected", "")
    assert entry["outcome"] == ho.REJECTED_COMBINED_AMBIGUOUS
    (entry,) = _settle(monkeypatch, "expired")
    assert entry["outcome"] == ho.EXPIRED_OR_UNRELATED


def test_learning_never_changes_the_answer(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    consent = for_plan(plan_of(PAY), [risky(0)])
    monkeypatch.setattr(ho, "confirm_settled", lambda *a, **k: 1 / 0)
    asyncio.run(consent.settled("approved"))                                            # no raise
    consent.doubt = None
    asyncio.run(consent.settled("approved"))


# -- the gate and the voice channel -----------------------------------------------------------------------

def _gate_with(monkeypatch, status, approver, words=""):
    from backend.core import agentic_safety_gate as asg
    from backend.core.ouroboros.governance.approval_provider import ApprovalResult, ApprovalStatus
    seen: Dict[str, Any] = {}

    class Provider:
        async def request(self, context):
            seen["evidence"] = json.loads(context.intake_evidence_json)
            return "rid"

        async def await_decision(self, request_id, timeout_s):
            seen["timeout"] = timeout_s
            return ApprovalResult(status=getattr(ApprovalStatus, status), approver=approver, reason=None,
                                  decided_at=None, request_id=request_id)

        def words_of(self, request_id):
            return words
    gate = asg.AgenticSafetyGate(confirmation_timeout_s=60.0)
    gate._provider = Provider()
    monkeypatch.setattr(gate, "start", lambda: asyncio.sleep(0))
    monkeypatch.setattr(gate, "kill_switch_active", lambda: False)
    audit = asg.PlanAudit(steps=[asg.StepAssessment(0, "pay Sam", "action", "red", "spends: money", True,
                                                    effect="spends")])
    return gate, audit, seen


def test_the_gate_asks_once_with_the_composed_question_and_binds_the_owners_answer(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    gate, audit, seen = _gate_with(monkeypatch, "APPROVED", "voice:owner")
    consent = for_plan(plan_of(PAY), [risky(0)])
    settled: List[str] = []

    async def note(status, words=""):
        settled.append(status)
    monkeypatch.setattr(consent, "settled", note)
    assert asyncio.run(gate.confirm(audit, "pay sam", consent=consent)) is True
    assert seen["evidence"]["consent"]["hearing"] == ["Pay Sam 50 dollars"] and seen["timeout"] == 45.0
    assert consent.owner == OWNER and settled == ["approved"]


@pytest.mark.parametrize("status,approver,owner,told", [("APPROVED", "cli", "", "approved"),
                                                        ("REJECTED", "voice", "", "rejected"),
                                                        ("EXPIRED", None, "", "expired")])
def test_only_the_owners_voice_binds_a_receipt(monkeypatch, status, approver, owner, told):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    gate, audit, _seen = _gate_with(monkeypatch, status, approver, words="no")
    consent = for_plan(plan_of(PAY), [risky(0)])
    settled: List[Any] = []

    async def note(s, words=""):
        settled.append((s, words))
    monkeypatch.setattr(consent, "settled", note)
    asyncio.run(gate.confirm(audit, "pay sam", consent=consent))
    assert consent.owner == owner and settled == [(told, "no")]


def test_without_a_composed_question_the_gate_asks_as_before(monkeypatch):
    gate, audit, seen = _gate_with(monkeypatch, "APPROVED", "voice:owner")
    assert asyncio.run(gate.confirm(audit, "pay sam")) is True
    assert "consent" not in seen["evidence"] and seen["timeout"] == 60.0


def test_the_voice_approval_says_what_it_understood_and_holds_the_strictest_voice(monkeypatch):
    from backend.core import voice_approval as va
    ctx = types.SimpleNamespace(description="d", intake_evidence_json=json.dumps({
        "risky_steps": [{"step": 1, "text": "pay Sam", "kind": "action", "reason": "spends"}],
        "consent": {"hearing": ["Pay Sam 50 dollars"], "assurance": Assurance.LIVE_SPEAKER.value}}))
    entry = va._Request("r", ctx, code="1234")
    prompt = va.VoiceApprovalProvider._prompt(entry)
    assert "I may have misheard you, so to be sure: Pay Sam 50 dollars." in prompt and "say the code" in prompt
    assert entry.level() is Assurance.LIVE_SPEAKER                                       # stricter than its own
    weaker = va._Request("r", types.SimpleNamespace(description="d", intake_evidence_json=json.dumps(
        {"consent": {"assurance": Assurance.NONE.value}})), code="1")
    assert weaker.level() is va.assurance()                                              # never weaker
    for odd in ('{"consent": {"assurance": "made_up"}}', '{"consent": "x"}', "not json"):
        entry = va._Request("r", types.SimpleNamespace(description="d", intake_evidence_json=odd), code="1")
        assert entry.level() is va.assurance() and "misheard" not in va.VoiceApprovalProvider._prompt(entry)


def test_the_words_that_cancelled_are_kept_for_whoever_asked(monkeypatch):
    from backend.core import voice_approval as va
    provider = va.VoiceApprovalProvider()
    entry = va._Request("r", types.SimpleNamespace(description="d", intake_evidence_json="{}"), code="12")
    provider._requests["r"] = entry
    monkeypatch.setattr(provider, "_say", lambda *a, **k: asyncio.sleep(0, True))
    asyncio.run(provider._answer(entry, types.SimpleNamespace(contaminated=False), "no I said fifteen cancel"))
    assert provider.words_of("r") == "no I said fifteen cancel" and provider.words_of("gone") == ""


# -- each gate checks its own claim ------------------------------------------------------------------------

STEP = hc.Step("s1", "send_money", {"to": "Sam", "amount": "50"}, "Pay Sam 50 dollars", "spends")


def receipt_for(*claims, owner=OWNER):
    reqs = [req(c, digest=STEP.digest, reply=cl.REPLY_CODE if c == cl.RISK_APPROVAL else cl.REPLY_YES)
            for c in claims]
    return cl.Receipt.granted(cl.compose(reqs), owner)


def barrier(step, receipt, asked_as=STEP.digest, standing=OWNER, task=None):
    task = task or types.SimpleNamespace(hearing_doubt=hc.Doubt(("pay",), "pay sam"))
    return asyncio.run(hc.barrier(task, step, types.SimpleNamespace(standing=standing), receipt=receipt,
                                  asked_as=asked_as))


def test_the_hearing_gate_runs_on_the_combined_yes_without_asking_again(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    r = receipt_for(cl.RISK_APPROVAL, cl.HEARING_DOUBT)
    assert barrier(STEP, r).kind == hc.PROCEED and ghost_task.awaiting() == []
    assert not r.holds(cl.HEARING_DOUBT) and not r.holds(cl.RISK_APPROVAL)               # both used


def test_a_risky_step_changed_since_its_approval_is_refused_never_run(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    r = receipt_for(cl.RISK_APPROVAL, cl.HEARING_DOUBT)
    changed = hc.Step("s1", "send_money", {"to": "Sam", "amount": "50"}, "Pay Sam 500 dollars", "spends")
    verdict = barrier(changed, r)
    assert (verdict.kind, verdict.refusal) == (hc.DECLINED, refusal.POLICY) and "changed" in verdict.said


def test_a_changed_step_with_only_a_hearing_claim_is_asked_again_about_what_it_runs(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)

    async def asks(goal, capability, args, doubt, found):
        return f"{goal}?"
    monkeypatch.setattr(hc, "compose", asks)
    r = receipt_for(cl.HEARING_DOUBT)
    changed = hc.Step("s1", "send_money", {"to": "Sam", "amount": "50"}, "Pay Sam 500 dollars", "spends")
    assert barrier(changed, r).kind == hc.ASK
    assert ghost_task.awaiting()[0].question == "Pay Sam 500 dollars?"


def test_another_voice_or_a_receipt_without_the_hearing_claim_asks(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)

    async def asks(goal, capability, args, doubt, found):
        return f"{goal}?"
    monkeypatch.setattr(hc, "compose", asks)
    assert barrier(STEP, receipt_for(cl.HEARING_DOUBT, owner="uncertain_or_missing")).kind == hc.ASK
    ghost_task.reset_for_tests()
    assert barrier(STEP, receipt_for(cl.RISK_APPROVAL)).kind == hc.ASK                  # approved, not confirmed
    ghost_task.reset_for_tests()
    assert barrier(STEP, receipt_for(cl.HEARING_DOUBT), asked_as="").kind == hc.ASK      # nothing it was asked as


def test_a_stop_revokes_every_unused_grant_and_receipt():
    r = receipt_for(cl.RISK_APPROVAL, cl.HEARING_DOUBT)
    task = types.SimpleNamespace(consent_receipts=[r], hearing_grants={"s2": hc.Grant("d", OWNER, 1e18)})
    hc.revoke(task)
    assert task.hearing_grants == {} and not r.holds(cl.HEARING_DOUBT) and not r.holds(cl.RISK_APPROVAL)
    hc.revoke(types.SimpleNamespace())                                                   # nothing held: no fault


# -- the orchestrator composes; the deep brain's hooks keep the receipts -----------------------------------

def _authorize(monkeypatch, approved: bool, utterance):
    from backend.core import agentic_safety_gate as asg, headless_command
    from backend.core import runtime_task_orchestrator as rto
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "")
    monkeypatch.setattr(ab, "gates_itself", lambda c: False)
    asked: List[Any] = []

    class AGate:
        def timeout_s(self):
            return 60.0

        async def audit_plan(self, plan, goal="", bound=None):
            return asg.PlanAudit(steps=[asg.StepAssessment(0, "pay Sam", "action", "red", "spends: money", True,
                                                           effect="spends")])

        async def confirm(self, audit, goal="", **kw):
            asked.append(kw.get("consent"))
            if kw.get("consent") is not None:
                kw["consent"].owner = OWNER if approved else ""
            return approved
    monkeypatch.setattr(headless_command, "action_gate", lambda: AGate())
    with ci.utterance_scope(utterance):
        out = asyncio.run(rto.RuntimeTaskOrchestrator()._authorize(plan_of(PAY), "pay sam"))
    return out, asked


def test_a_doubtful_risky_plan_is_asked_once_and_its_steps_carry_the_receipt(monkeypatch):
    out, asked = _authorize(monkeypatch, True, doubtful())
    (consent,) = asked
    assert consent is not None and not out.declined
    receipt = out.steps[0]["consent_receipt"]
    digest = hc.digest(PAY["capability"], PAY["args"], PAY["goal"])
    assert receipt.holds(cl.RISK_APPROVAL) == receipt.holds(cl.HEARING_DOUBT) == frozenset({digest})


def test_a_no_declines_the_risky_step_and_grants_nothing(monkeypatch):
    out, asked = _authorize(monkeypatch, False, doubtful())
    assert asked[0] is not None and out.declined and "consent_receipt" not in out.steps[0]


@pytest.mark.parametrize("approved,sent", [(True, 1), (False, 0)])
def test_a_message_is_signed_before_the_question_and_never_allowed_out_once_declined(monkeypatch, approved, sent):
    """Signing comes first (what is granted is the step as it will run); a
    no declines the step, and its message is not among those the run may send."""
    from backend.core import agentic_safety_gate as asg, headless_command, outbound_message
    monkeypatch.setattr(outbound_message, "signed_goal", lambda goal, message: goal + " -- signed")
    message = object()
    real = asg.PlanAudit

    def with_message(*a, steps=(), **k):
        import dataclasses
        return real(*a, steps=[dataclasses.replace(s, message=message) for s in steps], **k)
    monkeypatch.setattr(asg, "PlanAudit", with_message)
    out, asked = _authorize(monkeypatch, approved, doubtful())
    assert out.steps[0]["goal"] == "Pay Sam 50 dollars -- signed" and len(out.messages) == sent
    if approved:
        digest = hc.digest(PAY["capability"], PAY["args"], "Pay Sam 50 dollars -- signed")
        assert out.steps[0]["consent_receipt"].holds(cl.HEARING_DOUBT) == frozenset({digest})


def test_a_clearly_heard_risky_plan_is_asked_as_before(monkeypatch):
    out, asked = _authorize(monkeypatch, True, ci.Utterance(client="page", spoken=True))
    assert asked == [None] and "consent_receipt" not in out.steps[0]


def test_the_hooks_read_the_receipt_from_the_plan_as_authorized_not_the_nodes_context(monkeypatch):
    """The DAG node's context carries what the executor needs; what an answer
    granted the step is read from the plan the hooks were handed."""
    from backend.core import voice_deep_brain as vdb
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    with ci.utterance_scope(doubtful()):
        deep = vdb.DeepTask("pay Sam", decision=__import__("backend.core.voice_brain_lane", fromlist=["x"]).LaneDecision(
            allowed=True, reason="test"))
    deep.report.steps["s1"] = vdb.StepRecord("s1", PAY["goal"], PAY["capability"], args=dict(PAY["args"]))
    hooks = vdb._ChainHooks(deep, ["s1"], {})
    r = receipt_for(cl.HEARING_DOUBT)
    hooks.plan_authorized([dict(PAY, consent_receipt=r)])

    async def never(*a, **k):
        raise AssertionError("asked although the receipt holds the claim")
    monkeypatch.setattr(hc, "compose", never)
    asyncio.run(hooks._hearing_confirmed(deep.report.steps["s1"], {"goal": PAY["goal"]},
                                         types.SimpleNamespace(standing=OWNER)))
    assert not r.holds(cl.HEARING_DOUBT)                                                  # used, from the plan


def test_the_deep_brains_hooks_keep_each_receipt_once_for_a_stop_to_revoke():
    from backend.core import voice_deep_brain as vdb
    r = receipt_for(cl.HEARING_DOUBT)
    task = types.SimpleNamespace()
    hooks = vdb._ChainHooks(task, ["s1", "s2"], {})
    hooks.plan_authorized([{"goal": "a", "consent_receipt": r}, {"goal": "b", "consent_receipt": r}, {"goal": "c"}])
    assert task.consent_receipts == [r]


# -- end to end: the real two-brain turn, deep brain, _authorize and hooks ---------------------------------

from tests.core.test_voice_two_brain import _pinned_marks, go, plan, step, turn, world  # noqa: E402,F401


def test_a_doubtful_risky_send_is_asked_once_and_runs_once(world, monkeypatch):
    """One approval question (with what JARVIS understood) and no separate
    confirm-back: the hearing gate finds its claim on the receipt."""
    from backend.core import agentic_safety_gate as asg, headless_command
    from tests.core.dw_stub import StubDW, call
    monkeypatch.setattr(ab, "ceiling_of", lambda c: "")
    monkeypatch.setattr(ab, "gates_itself", lambda c: False)
    asked: List[Any] = []

    class AGate:
        def timeout_s(self):
            return 60.0

        async def audit_plan(self, plan_, goal="", bound=None):
            return asg.PlanAudit(steps=[asg.StepAssessment(0, "send Sam", "action", "red", "communicates: Sam",
                                                           True, effect="communicates")])

        async def confirm(self, audit, goal="", **kw):
            consent = kw.get("consent")
            asked.append(consent.hearing() if consent is not None else None)
            consent.owner = OWNER
            return True
    monkeypatch.setattr(headless_command, "action_gate", lambda: AGate())

    async def never(*a, **k):
        raise AssertionError("asked a second time")
    monkeypatch.setattr(hc, "compose", never)
    utterance = ci.Utterance(client="page", audio=b"RIFF-doubt", spoken=True, contextual_reading=ca.Reading(
        "jarvis next sam running late", "jarvis text sam running late",
        (ca.Change(1, 1, "next", "text", "second_hearing"),), 0.9))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "text Sam running late", "say": ""}))
            dw.script("plan", call("run_steps", plan(step("s1", "send Sam running late", "send_email"))))
            await turn(world, dw, "jarvis text sam running late", utterance=utterance)
    go(scenario)
    assert asked == [("send Sam running late",)]
    assert [c["capability"] for c in world.agents.calls] == ["send_email"] and ghost_task.awaiting() == []


def test_a_receipt_is_never_used_by_a_reply_with_too_little_speech(monkeypatch):
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)

    async def asks(goal, capability, args, doubt, found):
        return f"{goal}?"
    monkeypatch.setattr(hc, "compose", asks)
    r = receipt_for(cl.RISK_APPROVAL, cl.HEARING_DOUBT, owner=Standing.INSUFFICIENT_SPEECH.value)
    assert barrier(STEP, r, standing=Standing.INSUFFICIENT_SPEECH.value).kind == hc.ASK
    assert r.holds(cl.HEARING_DOUBT) and r.holds(cl.RISK_APPROVAL)                     # nothing used
