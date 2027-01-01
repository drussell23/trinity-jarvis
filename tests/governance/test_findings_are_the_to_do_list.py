"""What the senses notice is the engine's to-do list (operator, 2026-12-31): a finding is chosen before
test-writing for its own sake, never before a failing test, and every finding gets its turn."""
from __future__ import annotations

import asyncio
import dataclasses

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import sense_provenance as sp
from backend.core.ouroboros.governance.autonomy import goal_discovery as gd
from backend.core.ouroboros.governance.autonomy import proposal_inbox
from backend.core.ouroboros.governance.autonomy.proposal_inbox import Proposal
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss

UNCOVERED, RED = gd._KIND_WEIGHT["uncovered_module"], gd._KIND_WEIGHT["ambient_red"]


def proposal(score: float, *, measured: bool = True) -> Proposal:
    record = sp.SenseProvenance(sense_id="body", cluster_fingerprint="f1", goal_id="g1", baseline_defect_rate=0.5,
                                baseline_exposure_count=10, target_files=("backend/core/a.py",), capability_contract_hash="h")
    return Proposal(producer="body_sense", target_file="backend/core/a.py", description="fix it", rationale="why", score=score,
                    evidence={sp.EVIDENCE_KEY: record.as_dict()} if measured else {})


def with_weight(monkeypatch, raw):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n: {**real(n), "findings": {"goal_weight": raw}} if n == "senses" else real(n))


@pytest.mark.parametrize("score", [0.01, 0.5, 1.0])
def test_a_measured_finding_is_chosen_before_an_untested_module_and_after_a_failing_test(score):
    assert UNCOVERED < gd._proposal_work(proposal(score)).weight < RED


def test_the_heavier_finding_comes_first():
    assert gd._proposal_work(proposal(0.9)).weight > gd._proposal_work(proposal(0.2)).weight


def test_what_a_model_only_thought_of_stays_below_every_fact():
    assert gd._proposal_work(proposal(1.0, measured=False)).weight < UNCOVERED


def test_a_record_that_was_changed_is_no_measurement():
    p = proposal(1.0)
    raw = {**p.evidence[sp.EVIDENCE_KEY], "baseline_defect_rate": 0.9}
    assert gd._proposal_work(dataclasses.replace(p, evidence={sp.EVIDENCE_KEY: raw})).weight < UNCOVERED


@pytest.mark.parametrize("raw", [None, True, "0.9", UNCOVERED, RED, 2, float("nan")])
def test_a_weight_that_does_not_hold_gives_no_finding_a_lead(monkeypatch, raw):
    with_weight(monkeypatch, raw)
    assert gd._proposal_work(proposal(1.0)).weight < UNCOVERED


def test_the_shipped_policy_makes_findings_work():
    assert policy_file.section("senses")["mode"] == "propose" and ss.mode() == "propose"


class Four(ss.Sense):
    """Four findings, two places a pass."""
    name, source = "body", "body_sense"

    def policy(self):
        return {"enabled": True, "poll_interval_s": 1, "max_proposals": 2}

    def read(self):
        return [{"session": s, "what": w} for w in "abcd" for s in ("r1", "r2")]

    def clusters(self, records, found):
        return ss.clustered(records, lambda r: [((r["what"],), 1.0, None)], min_sessions=2, min_recurrence=2)

    def proposal(self, cluster, found):
        return cluster.key[0]

    def envelope(self, proposal, repo):
        return proposal


def test_a_finding_already_in_the_inbox_does_not_take_the_next_ones_turn(monkeypatch):
    inbox = []

    async def route(*, proposal, **_):
        if proposal in inbox:
            return proposal_inbox.DUPLICATE
        inbox.append(proposal)
        return proposal_inbox.INBOXED
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    monkeypatch.setattr(sp, "stamp", lambda p, **_: p)
    sensor = ss.SenseSensor(Four(), router=None, repo="jarvis", project_root=None)
    asyncio.run(sensor.scan_once())
    assert len(inbox) == 2
    asyncio.run(sensor.scan_once())
    assert sorted(inbox) == ["a", "b", "c", "d"]
