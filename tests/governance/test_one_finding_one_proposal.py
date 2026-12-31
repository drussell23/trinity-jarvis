"""One finding of a sense is one piece of work, however often it recurs -- and may be
proposed again once a fix for it is judged not to have worked.

A sense's proposal says how often it saw the finding, and a proposal's identity was
its words: every new occurrence made a new proposal and a new goal for the same work.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
from typing import Any, List

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import proof_of_effect as poe, sense_provenance as sp
from backend.core.ouroboros.governance.autonomy import proposal_inbox as pi
from backend.core.ouroboros.governance.autonomy.goal_discovery import model_proposal_work
from backend.core.ouroboros.governance.intake.sensors import body_sense as bs, sense_sensor as ss

PLACE = "backend/core/turn_trace.py in span"


def finding(times: int, stage: str = "brain.fast") -> bs.BodyCluster:
    found = bs.BodyCluster(key=(bs.SLOW, stage))
    for n in range(times):
        found.sessions.add(f"s{n}")
        found.recurrence += 1
        found.weight += 1.0
        found.carry(PLACE)
    return found


def proposed(times: int, tmp_path, *, stage: str = "brain.fast", sense_id: str = "body") -> pi.Proposal:
    cluster = finding(times, stage)
    made = bs.BodySense().proposal(cluster, {"min_recurrence": 3})
    assert made is not None
    return sp.named(made, sense_id=sense_id, cluster=cluster, override_dir=tmp_path)


def goal_id(proposal: pi.Proposal) -> str:
    return model_proposal_work(proposal).goal_id


def judged(tmp_path, sha: str, state: str, *, sense: str = "body", fingerprint: str = "") -> None:
    fingerprint = fingerprint or finding(1).fingerprint
    for row in ({"event": "cohort_opened", "sense": sense, "fingerprint": fingerprint, "promoted_at": 1.0},
                {"event": "exposure_batch", "state": state, "exposures": 5, "failures": 4}):
        assert poe._append_event({"schema": poe.SCHEMA, "sha": sha, "at": 1.0, **row}, override_dir=tmp_path)


def test_a_finding_that_recurs_keeps_its_key_and_its_goal(tmp_path):
    three, four = proposed(3, tmp_path), proposed(4, tmp_path)
    assert three.description != four.description
    assert three.key == four.key and goal_id(three) == goal_id(four)


def test_two_findings_on_one_file_are_two_pieces_of_work(tmp_path):
    one, other = proposed(3, tmp_path), proposed(3, tmp_path, stage="brain.deep")
    assert one.target_file == other.target_file and one.key != other.key and goal_id(one) != goal_id(other)
    assert one.key != proposed(3, tmp_path, sense_id="hands").key
    assert one.key != dataclasses.replace(one, target_file="backend/core/other.py").key


def test_a_proposal_without_a_named_finding_is_known_by_its_words_as_before():
    said = pi.Proposal(producer="x", target_file="a.py", description="Do  This")
    assert said.key == dataclasses.replace(said, description="do this").key
    assert said.key != dataclasses.replace(said, description="do that").key
    import hashlib
    assert said.key == hashlib.sha256(b"a.py\ndo this").hexdigest()[:16]              # goals already signed keep their id


def test_words_that_look_like_a_finding_are_not_one():
    words = pi.Proposal(producer="x", target_file="a.py", description="body:abc")
    assert words.key != pi.Proposal(producer="x", target_file="a.py", description="", finding="body:abc").key


@pytest.mark.parametrize("state", [poe.PENDING_EXPOSURE, poe.GRADUATED_EFFECTIVE])
def test_while_a_fix_is_judged_or_once_it_held_the_finding_is_the_same_work(tmp_path, state):
    before = proposed(3, tmp_path)
    judged(tmp_path, "a" * 40, state)
    assert proposed(5, tmp_path).key == before.key


@pytest.mark.parametrize("state", [poe.REGRESSION_DETECTED, poe.INCONCLUSIVE_EXHAUSTED])
def test_after_a_fix_that_did_not_work_it_is_new_work_once_for_each_such_fix(tmp_path, state):
    names = [proposed(3, tmp_path)]
    for sha in ("b" * 40, "a" * 40):
        judged(tmp_path, sha, state)
        names.append(proposed(3, tmp_path))
        assert proposed(9, tmp_path).key == names[-1].key
    assert len({p.key for p in names}) == 3 and len({goal_id(p) for p in names}) == 3


def test_a_failed_fix_of_another_finding_or_sense_changes_nothing(tmp_path):
    before = proposed(3, tmp_path)
    judged(tmp_path, "c" * 40, poe.REGRESSION_DETECTED, fingerprint="another")
    judged(tmp_path, "d" * 40, poe.REGRESSION_DETECTED, sense="hands")
    assert proposed(3, tmp_path).key == before.key


def test_the_inbox_takes_it_once_and_keeps_its_name(tmp_path):
    assert pi.submit(proposed(3, tmp_path), tmp_path, work_queue_files=[]) == pi.INBOXED
    assert pi.submit(proposed(4, tmp_path), tmp_path, work_queue_files=[]) == pi.DUPLICATE
    (held,) = pi.pending(tmp_path, include_claimed=True)
    assert held.finding == proposed(3, tmp_path).finding and held.key == proposed(7, tmp_path).key


def test_the_inbox_keeps_a_proposal_tidied_and_dated(tmp_path):
    messy = pi.Proposal(producer="x", target_file="/a\\b.py ", description=" do it ", rationale=" why ", score=7.0)
    assert pi.submit(messy, tmp_path, now=1e10, work_queue_files=[]) == pi.INBOXED
    (held,) = pi.pending(tmp_path, now=1e10, include_claimed=True)
    assert (held.target_file, held.description, held.rationale) == ("a/b.py", "do it", "why")
    assert held.score == 1.0 and held.created_unix == 1e10
    assert pi._as_held(messy, "t", {}, 1.0).score == 1.0 and pi._as_held(
        dataclasses.replace(messy, score=-1), "t", {}, 1.0).score == 0.0


def test_a_proposal_kept_before_findings_were_named_is_still_read(tmp_path):
    path = pi._resolved(pi.inbox_path(tmp_path))
    path.parent.mkdir(parents=True, exist_ok=True)
    old = dataclasses.asdict(pi.Proposal(producer="x", target_file="a.py", description="do it", created_unix=9e9))
    old.pop("finding")
    path.write_text(json.dumps(old) + "\n")
    (held,) = pi.pending(tmp_path, include_claimed=True)
    assert held.finding == "" and held.description == "do it"


def test_a_finding_whose_fix_could_never_be_judged_keeps_its_old_name(tmp_path, monkeypatch):
    monkeypatch.setattr(poe, "_append_event", lambda *a, **k: False)
    cluster = finding(3)
    made = bs.BodySense().proposal(cluster, {"min_recurrence": 3})
    envelope = bs.BodySense().envelope(made, "jarvis")
    out = sp.stamp(made, sense_id="body", cluster=cluster, records=[], envelope=envelope, override_dir=tmp_path)
    # A fixed name changes only when a fix is judged to have failed; without a record none ever is.
    assert out == made and out.finding == "" and out.key != proposed(3, tmp_path).key


def test_the_engine_routes_a_growing_finding_as_one_piece_of_work(tmp_path, monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: {**real(n), "mode": "propose"} if n == "senses" else real(n, *a, **k))
    routed: List[Any] = []

    async def route(*, router, repo_root, proposal, envelope_factory):
        routed.append(proposal)
        return "inboxed"
    monkeypatch.setattr(pi, "route_proposal", route)

    class Growing(bs.BodySense):
        times = 3

        def read(self):
            return []

        def clusters(self, records, found):
            return [finding(self.times)]
    sense = Growing()
    sensor = ss.SenseSensor(sense, router=None, repo="jarvis", project_root=tmp_path)
    for sense.times in (3, 4):
        assert asyncio.run(sensor.scan_once()) == ["inboxed"]
    first, second = routed
    assert first.description != second.description and first.key == second.key
    ids = [p.evidence[sp.EVIDENCE_KEY]["goal_id"] for p in routed]
    assert ids[0] == ids[1] == goal_id(first)
