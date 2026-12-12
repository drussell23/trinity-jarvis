"""A capability goal says what it will be allowed to do before it is planned (governance/capability_contract.py).

Safeguard 5: new behaviour enters the pipeline only with its safety contract
-- effect and data impact in the plan audit's words, consent whenever the
plan audit would ask (and then a person acknowledges the work), never from a
rejected speaker, recurrence or the operator's confirmation, no protected-zone
target. Enforced at the one route every producer of model-proposed work takes.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import capability_contract as cc
from backend.core.ouroboros.governance.autonomy import proposal_inbox

REPO = Path(__file__).resolve().parents[2]
TARGET = "backend/neural_mesh/synthesis/agents/fullscreen.py"
HOLDS = {"effect_tier": "changes_local", "data_impact": "none", "requires_consent": False,
         "speaker_rejected": False, "sessions": 2}


def refusal(contract=HOLDS, *, source="capability_gap", targets=(TARGET,), ack=False, evidence=None):
    found = evidence if evidence is not None else ({} if contract is None else {cc.EVIDENCE_KEY: dict(contract)})
    return cc.refusal(source, found, targets, requires_human_ack=ack, repo_root=REPO)


def test_capability_goals_are_the_policy_s_and_nothing_else_is_held_to_this():
    assert cc.applies("capability_gap") and not cc.applies("body_sense") and not cc.applies("")
    assert refusal(None, source="body_sense") == "" and refusal(None, source="ai_miner") == ""
    assert policy_file.section("ouroboros_goal_kinds")["capability"]["min_sessions"] == 2


def test_a_contract_that_holds_lets_the_goal_through():
    assert refusal() == ""
    assert refusal({**HOLDS, "effect_tier": "reads"}) == ""
    assert refusal({**HOLDS, "sessions": 0, "operator_confirmed": True}) == ""      # the operator's word
    assert refusal({**HOLDS, "effect_tier": "communicates", "requires_consent": True}, ack=True) == ""
    assert refusal({**HOLDS, "requires_consent": True}, ack=True) == ""            # asking when not required: fine


@pytest.mark.parametrize("contract, ack, said", [
    (None, False, "a capability goal carries no safety contract"),
    ("text", False, "a capability goal carries no safety contract"),
    ({**HOLDS, "effect_tier": "flies"}, False, "its effect_tier 'flies' is not one of"),
    ({k: v for k, v in HOLDS.items() if k != "effect_tier"}, False, "its effect_tier None is not one of"),
    ({**HOLDS, "data_impact": "some"}, False, "its data_impact 'some' is not one of"),
    ({k: v for k, v in HOLDS.items() if k != "requires_consent"}, False,
     "it does not say whether its use requires consent"),
    ({**HOLDS, "requires_consent": "no"}, False, "it does not say whether its use requires consent"),
    ({**HOLDS, "effect_tier": "communicates"}, True, "a capability that communicates with data impact none must ask"),
    ({**HOLDS, "data_impact": "removes_existing"}, True,
     "a capability that changes_local with data impact removes_existing must ask"),
    ({**HOLDS, "effect_tier": "unknown"}, True, "a capability that unknown with data impact none must ask"),
    ({**HOLDS, "effect_tier": "spends", "requires_consent": True}, False,
     "a capability whose use requires consent is acknowledged by a person before it is built"),
    ({k: v for k, v in HOLDS.items() if k != "speaker_rejected"}, False,
     "it does not show its evidence came from the owner's own voice"),
    ({**HOLDS, "speaker_rejected": True}, False, "it does not show its evidence came from the owner's own voice"),
    ({**HOLDS, "sessions": 1}, False, "seen in 1 separate runs, under 2, and not confirmed by the operator"),
    ({**HOLDS, "sessions": True}, False, "seen in True separate runs, under 2"),
    ({**HOLDS, "sessions": "9"}, False, "seen in '9' separate runs, under 2"),
    ({**HOLDS, "sessions": 1, "operator_confirmed": "yes"}, False, "seen in 1 separate runs"),
])
def test_each_term_of_the_contract_is_required(contract, ack, said):
    evidence = {cc.EVIDENCE_KEY: contract} if contract is not None else {}
    assert refusal(evidence=evidence, ack=ack).startswith(said)


def test_a_capability_goal_never_targets_a_protected_zone():
    why = refusal(targets=(TARGET, "backend/core/ouroboros/governance/protected_zones.py"))
    assert why == ("it targets backend/core/ouroboros/governance/protected_zones.py, "
                   "in the protected zone verification_integrity")


def test_rules_that_cannot_be_read_refuse(monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: (
        {"capability": {"sources": ["capability_gap"]}} if n == "ouroboros_goal_kinds" else real(n, *a, **k)))
    assert refusal().startswith("its safety contract could not be checked (KeyError")
    monkeypatch.setattr(cc, "_kind_spec", lambda: None)
    assert refusal() == "the capability goal kind is not in the policy"
    assert refusal(evidence={}, source="body_sense") == ""


# ------------------------------------------------------------------ at the one route
def envelope(contract=HOLDS, *, ack=False, source="capability_gap"):
    return SimpleNamespace(source=source, evidence={cc.EVIDENCE_KEY: dict(contract)} if contract else {},
                           target_files=(TARGET,), requires_human_ack=ack)


class Router:
    def __init__(self):
        self.got = []

    async def ingest(self, env):
        self.got.append(env)
        return "enqueued"


def route(env, *, router, monkeypatch, sanctioned=False, tmp_path=None):
    made, said = [], []
    monkeypatch.setattr(proposal_inbox, "sanction_enabled", lambda: sanctioned)
    from backend.core.ouroboros.governance import proof_of_work
    monkeypatch.setattr(proof_of_work, "emit_evidence", lambda kind, result, detail="": said.append((kind, result)))
    proposal = proposal_inbox.Proposal(producer="capability_gap", target_file=TARGET, description="make it full screen")

    def factory():
        made.append(1)
        return env
    got = asyncio.run(proposal_inbox.route_proposal(router=router, repo_root=tmp_path or REPO, proposal=proposal,
                                                    envelope_factory=factory))
    return got, made, said


def test_a_goal_whose_contract_fails_enters_neither_intake_nor_the_inbox(monkeypatch, caplog, tmp_path):
    caplog.set_level(logging.WARNING, logger="Ouroboros.ProposalInbox")
    router = Router()
    submitted = []
    monkeypatch.setattr(proposal_inbox, "submit", lambda *a, **k: submitted.append(a) or "inboxed")
    for sanctioned in (False, True):
        got, made, said = route(envelope({**HOLDS, "sessions": 1}), router=router, monkeypatch=monkeypatch,
                                sanctioned=sanctioned, tmp_path=tmp_path)
        assert got == proposal_inbox.CAPABILITY_CONTRACT_REFUSED == "refused_capability_contract"
        assert said == [("proposal:capability_gap", "refused_capability_contract")] and made == [1]
    assert router.got == [] and submitted == []
    assert (f"capability_gap's capability goal on {TARGET} refused: seen in 1 separate runs, under 2"
            in caplog.text)


def test_a_goal_whose_contract_holds_is_routed_with_the_one_envelope_made(monkeypatch, tmp_path):
    router = Router()
    env = envelope()
    got, made, _said = route(env, router=router, monkeypatch=monkeypatch)
    assert got == "enqueued" and router.got == [env] and made == [1]           # made once, and that one sent
    monkeypatch.setattr(proposal_inbox, "submit", lambda proposal, root: "inboxed")
    got, made, _said = route(envelope(), router=router, monkeypatch=monkeypatch, sanctioned=True, tmp_path=tmp_path)
    assert got == "inboxed"


def test_work_that_is_no_capability_goal_routes_as_before(monkeypatch):
    router = Router()
    env = envelope(None, source="body_sense")
    got, _made, _said = route(env, router=router, monkeypatch=monkeypatch)
    assert got == "enqueued" and router.got == [env]


def test_a_kind_that_is_not_a_mapping_is_not_in_the_policy(monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: (
        {**real(n), "capability": ["min_sessions", 1]} if n == "ouroboros_goal_kinds" else real(n, *a, **k)))
    monkeypatch.setattr(cc, "applies", lambda source: True)
    assert refusal() == "the capability goal kind is not in the policy"


def test_true_is_not_a_count_of_runs_even_against_a_floor_of_one(monkeypatch):
    monkeypatch.setattr(cc, "_kind_spec", lambda: {"min_sessions": 1})
    assert refusal({**HOLDS, "sessions": 1}) == ""
    assert refusal({**HOLDS, "sessions": True}).startswith("seen in True separate runs, under 1")


def test_the_route_reads_the_envelope_s_own_acknowledgement(monkeypatch, tmp_path):
    asks = {**HOLDS, "effect_tier": "communicates", "requires_consent": True}
    got, _made, _said = route(envelope(asks, ack=False), router=Router(), monkeypatch=monkeypatch)
    assert got == proposal_inbox.CAPABILITY_CONTRACT_REFUSED
    got, _made, _said = route(envelope(asks, ack=True), router=Router(), monkeypatch=monkeypatch)
    assert got == "enqueued"
