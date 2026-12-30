"""What a sense saw, carried from its proposal to the code that runs (governance/sense_provenance.py).

Pinned end to end: the record is made where the proposal is made, with the
baseline counted as proof of effect will count afterwards; it reaches the
commit by either route (the op's evidence, or the signed goal a sanctioned
proposal became) as verified trailers; ``ready_landings`` keeps it beside a
held landing; and proof of effect opens the cohort only once the RUNNING
kernel's code contains the commit, as of that kernel's start.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance import proof_of_effect as poe
from backend.core.ouroboros.governance import sense_provenance as sp
from backend.core.ouroboros.governance.autonomy.proposal_inbox import Proposal
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss

TARGET = "backend/core/sense_target.py"


@pytest.fixture(autouse=True)
def _fresh():
    poe.reset_for_tests()
    yield
    poe.reset_for_tests()


def cluster(records, key=("slow", "brain")):
    found = ss.SenseCluster(key)
    found.records.extend(records)
    return found


def envelope(**over):
    return SimpleNamespace(**{"source": "body_sense", "target_files": (TARGET,), "requires_human_ack": True,
                              "urgency": "low", **over})


def proposal(**over):
    return Proposal(**{"producer": "body_sense", "target_file": TARGET, "description": "make it quicker",
                       "rationale": "it recurs", "score": 0.6, "evidence": {"kind": "slow"}, **over})


def made(tmp_path, *, sense_id="body", recs=None, clustered=None):
    recs = recs if recs is not None else [{"session": f"s{i}", "turn_id": f"t{i}"} for i in range(8)]
    clustered = clustered if clustered is not None else recs[:2]
    return sp.stamp(proposal(), sense_id=sense_id, cluster=cluster(clustered), records=recs, envelope=envelope(),
                    override_dir=tmp_path)


# ------------------------------------------------------------------ made where the proposal is made
def test_the_baseline_is_counted_as_proof_of_effect_counts_afterwards():
    recs = [{"session": "a"}, {"session": "b"}, {"session": ""}, {"no": "session"}, "junk", {"session": "c"}]
    assert sp.baseline(recs, cluster([recs[0], recs[2]])) == (pytest.approx(1 / 3), 3)  # an unsessioned record is no exposure
    assert sp.baseline([], cluster([])) == (0.0, 0) and sp.baseline(None, cluster([])) == (0.0, 0)


def test_a_stamped_proposal_carries_its_record_written_down_privately_first(tmp_path):
    stamped = made(tmp_path)
    record = sp.from_mapping(stamped.evidence[sp.EVIDENCE_KEY])
    named = proposal(finding=f"body:{cluster([]).fingerprint}")
    assert stamped.evidence["kind"] == "slow" and dataclasses.replace(stamped, evidence={}) == dataclasses.replace(
        named, evidence={})                                            # its name, and nothing else, changes
    from backend.core.ouroboros.governance.autonomy.goal_discovery import model_proposal_work
    assert record == sp.SenseProvenance(
        sense_id="body", cluster_fingerprint=cluster([]).fingerprint,
        goal_id=model_proposal_work(named).goal_id, baseline_defect_rate=0.25, baseline_exposure_count=8,
        target_files=(TARGET,), capability_contract_hash=sp.contract_hash(envelope()))
    assert record.goal_id.startswith("ov-auto-model-proposal-sense-target-")
    ledger = poe.ledger_path(tmp_path, name=sp.LEDGER_FILENAME)
    assert [json.loads(line) for line in ledger.read_text().splitlines()] == [record.as_dict()]
    assert stat.S_IMODE(ledger.stat().st_mode) == 0o600 and stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
    assert not poe.ledger_path(tmp_path).exists()                     # proof of effect's own ledger is untouched


def test_the_contract_hash_changes_with_every_declared_term_and_nothing_else():
    base = sp.contract_hash(envelope())
    for changed in ({"source": "x"}, {"target_files": ("other.py",)}, {"requires_human_ack": False},
                    {"urgency": "high"}):
        assert sp.contract_hash(envelope(**changed)) != base
    assert sp.contract_hash(envelope(target_files=[TARGET])) == base
    assert sp.contract_hash(envelope(description="anything")) == base


def test_a_proposal_whose_record_cannot_be_written_goes_unproven_and_says_so(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="Ouroboros.SenseProvenance")
    monkeypatch.setattr(poe, "_append_event", lambda *a, **k: False)
    assert made(tmp_path) == proposal()
    assert "body's proposal carries no provenance (OSError: the provenance ledger could not be written)" in caplog.text
    assert sp.stamp({"not": "a proposal"}, sense_id="body", cluster=cluster([]), records=[], envelope=envelope(),
                    override_dir=tmp_path) == {"not": "a proposal"}


@pytest.mark.parametrize("change", [
    {"schema": "other"}, {"sense_id": "vision"}, {"sense_id": "Body"}, {"baseline_defect_rate": 0.9},
    {"goal_id": "someone-else"}, {"target_files": ["x.py"]}, {"digest": "0" * 32}, {"cluster_fingerprint": "x"},
    {"capability_contract_hash": "x"}, {"baseline_exposure_count": 99},
])
def test_a_record_that_was_changed_or_is_not_one_is_refused(tmp_path, change):
    raw = made(tmp_path).evidence[sp.EVIDENCE_KEY]
    assert sp.from_mapping(raw) is not None
    assert sp.from_mapping({**raw, **change}) is None
    assert sp.from_mapping({k: v for k, v in raw.items() if k != "goal_id"}) is None
    assert sp.from_mapping("text") is None and sp.from_mapping(None) is None


# ------------------------------------------------------------------ found again at the commit
def test_the_commit_finds_it_in_the_evidence_or_by_the_signed_goal_the_proposal_became(tmp_path):
    first = sp.from_mapping(made(tmp_path).evidence[sp.EVIDENCE_KEY])
    later = sp.from_mapping(made(tmp_path, recs=[{"session": "x"}, {"session": "y"}],
                                 clustered=[]).evidence[sp.EVIDENCE_KEY])
    evidence = json.dumps({sp.EVIDENCE_KEY: first.as_dict()})
    assert sp.for_commit(evidence, override_dir=tmp_path) == first          # routed straight to intake
    assert sp.for_commit(evidence, "any-goal", override_dir=tmp_path) == first
    assert sp.for_commit(json.dumps({"goal_id": first.goal_id}), first.goal_id, override_dir=tmp_path) == later
    assert sp.for_commit("", first.goal_id, override_dir=tmp_path) == later  # the latest record of that work
    assert sp.for_commit("", "", override_dir=tmp_path) is None
    assert sp.for_commit("", "ov-auto-other", override_dir=tmp_path) is None
    assert sp.for_commit("{not json", first.goal_id, override_dir=tmp_path) is None
    tampered = json.dumps({sp.EVIDENCE_KEY: {**first.as_dict(), "baseline_defect_rate": 0.0}})
    assert sp.for_commit(tampered, "", override_dir=tmp_path) is None


def test_the_ledger_skips_lines_that_are_not_records(tmp_path):
    record = sp.from_mapping(made(tmp_path).evidence[sp.EVIDENCE_KEY])
    with open(poe.ledger_path(tmp_path, name=sp.LEDGER_FILENAME), "a") as fh:
        fh.write("{broken\n" + json.dumps({"schema": sp.SCHEMA}) + "\n")
    assert sp.by_goal(record.goal_id, override_dir=tmp_path) == record
    assert sp.by_digest(record.digest, override_dir=tmp_path) == record
    assert sp.by_digest("", override_dir=tmp_path) is None and sp.by_goal("", override_dir=tmp_path) is None
    assert sp.by_goal("x", override_dir=tmp_path / "none") is None


def test_the_committer_writes_the_trailers_and_only_for_sensed_work(tmp_path):
    from backend.core.ouroboros.governance.auto_committer import AutoCommitter
    record = sp.from_mapping(made(tmp_path).evidence[sp.EVIDENCE_KEY])
    message = AutoCommitter(tmp_path)._build_commit_message("op-1", "make it quicker", (TARGET,),
                                                            signal_source="body_sense", sense_provenance=record)
    assert sp.trailers_of(message) == {"Sense-Id": "body", "Sense-Fingerprint": record.cluster_fingerprint,
                                       "Goal-Id": record.goal_id, "Sense-Provenance": record.digest}
    assert "Goal-Kind: runtime_defect" in message                     # body_sense is a runtime defect
    plain = AutoCommitter(tmp_path)._build_commit_message("op-1", "x", ("a.py",), signal_source="ai_miner")
    assert sp.trailers_of(plain) == {}


def test_a_trailer_fault_never_blocks_the_commit_and_is_said(tmp_path, caplog):
    from backend.core.ouroboros.governance.auto_committer import AutoCommitter
    caplog.set_level(logging.WARNING)
    broken = SimpleNamespace(trailer_lines=lambda: 1 / 0)
    message = AutoCommitter(tmp_path)._build_commit_message("op-1", "x", ("a.py",), sense_provenance=broken)
    assert "Op-Id" in message or "op-1" in message
    assert "sense provenance trailers skipped: this landing cannot be judged" in caplog.text


def test_both_commit_call_sites_bind_the_landing_by_one_helper(tmp_path, monkeypatch):
    import inspect

    from backend.core.ouroboros.governance import orchestrator as orch
    from backend.core.ouroboros.governance.phase_runners import slice4b_runner as s4b
    record = sp.from_mapping(made(tmp_path).evidence[sp.EVIDENCE_KEY])
    monkeypatch.setattr(sp, "_ledger", lambda _override: poe.ledger_path(tmp_path, name=sp.LEDGER_FILENAME))
    assert orch._landing_binding_kwargs(json.dumps({sp.EVIDENCE_KEY: record.as_dict()})) == {
        "sense_provenance": record}
    assert s4b._landing_binding_kwargs(json.dumps({sp.EVIDENCE_KEY: record.as_dict()})) == {
        "sense_provenance": record}
    assert orch._landing_binding_kwargs("") == {} and orch._landing_binding_kwargs("{bad") == {}
    assert inspect.getsource(orch).count("**_landing_binding_kwargs(") == 1
    assert inspect.getsource(s4b).count("**_landing_binding_kwargs(") == 1


def test_a_sanctioned_proposal_s_signed_goal_carries_its_provenance_to_the_commit(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import goal_reconciliation_ledger as grl
    from backend.core.ouroboros.governance import orchestrator as orch
    record = sp.from_mapping(made(tmp_path).evidence[sp.EVIDENCE_KEY])
    monkeypatch.setattr(sp, "_ledger", lambda _override: poe.ledger_path(tmp_path, name=sp.LEDGER_FILENAME))
    monkeypatch.setattr(grl, "binding_from_evidence", lambda _e: (record.goal_id, "digest"))
    assert orch._landing_binding_kwargs("{}") == {"roadmap_goal_id": record.goal_id, "roadmap_goal_digest": "digest",
                                                  "sense_provenance": record}


# ------------------------------------------------------------------ read back from a landed commit
def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "backend/core").mkdir(parents=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

    def git(*args, when=None):
        e = dict(env, **({"GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when} if when else {}))
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=e).stdout.strip()
    git("init", "-q", "-b", "main")
    return repo, git


def commit(repo, git, text, body="", when=None):
    (repo / TARGET).write_text(text)
    git("add", TARGET)
    git("commit", "-qm", f"fix: {text}\n\n{body}", when=when)
    return git("rev-parse", "HEAD")


def test_a_landed_commit_gives_back_exactly_the_record_its_trailers_name(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="Ouroboros.SenseProvenance")
    record = sp.from_mapping(made(tmp_path / "led").evidence[sp.EVIDENCE_KEY])
    repo, git = _repo(tmp_path)
    good = commit(repo, git, "a", "\n".join(record.trailer_lines()))
    assert sp.from_commit(repo, good, override_dir=tmp_path / "led") == record
    plain = commit(repo, git, "b")
    assert sp.from_commit(repo, plain, override_dir=tmp_path / "led") is None and caplog.text == ""
    unknown = commit(repo, git, "c", "Sense-Id: body\nSense-Provenance: " + "f" * 32)
    assert sp.from_commit(repo, unknown, override_dir=tmp_path / "led") is None
    assert "names provenance 'ffffffffffffffffffffffffffffffff' that no record hashes to: not judged" in caplog.text
    lies = [line.replace(record.goal_id, "ov-auto-other") for line in record.trailer_lines()]
    lying = commit(repo, git, "d", "\n".join(lies))
    assert sp.from_commit(repo, lying, override_dir=tmp_path / "led") is None
    assert "trailers disagree with the record they name: not judged" in caplog.text
    assert sp.from_commit(repo, "0" * 40, override_dir=tmp_path / "led") is None


def test_a_held_landing_is_written_down_with_what_its_sense_saw(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import ready_landings
    record = sp.from_mapping(made(tmp_path / "led").evidence[sp.EVIDENCE_KEY])
    monkeypatch.setattr(sp, "_ledger", lambda _override: poe.ledger_path(tmp_path / "led", name=sp.LEDGER_FILENAME))
    repo, git = _repo(tmp_path)
    sensed = commit(repo, git, "a", "\n".join(record.trailer_lines()))
    plain = commit(repo, git, "b")
    for sha in (sensed, plain):
        assert ready_landings.keep(repo, sha=sha, target="main", branch="ouroboros/x", why="held")
    rows = {r["sha"]: r for r in ready_landings.all_records(repo)}
    assert rows[sensed][sp.EVIDENCE_KEY] == record.as_dict() and sp.EVIDENCE_KEY not in rows[plain]


# ------------------------------------------------------------------ judged once it runs
def test_cohorts_open_for_the_running_code_s_sense_landings_as_of_the_kernel_s_start(tmp_path):
    led = tmp_path / "led"
    record = sp.from_mapping(made(led).evidence[sp.EVIDENCE_KEY])
    repo, git = _repo(tmp_path)
    now = 1_800_000_000
    commit(repo, git, "base", when=f"@{now - 100}")
    stale = commit(repo, git, "old", "\n".join(record.trailer_lines()), when=f"@{now - 10_000_000}")
    running = commit(repo, git, "fix", "\n".join(record.trailer_lines()), when=f"@{now - 50}")
    commit(repo, git, "plain", when=f"@{now - 40}")
    boot = git("rev-parse", "HEAD")
    later = commit(repo, git, "not yet running", "\n".join(record.trailer_lines()), when=f"@{now - 30}")
    started = float(now - 10)
    poe_dir = tmp_path / "poe"
    opened = poe.open_running_cohorts(repo, running=lambda _r: (boot, started), override_dir=poe_dir,
                                      provenance_dir=led)
    assert opened == [running]                          # not the stale one, not the one not yet running
    cohort = poe.cohorts(override_dir=poe_dir)[running]
    assert (cohort.sense, cohort.fingerprint, cohort.op_id, cohort.target_files, cohort.promoted_at) == (
        "body", record.cluster_fingerprint, record.goal_id, (TARGET,), started)
    assert cohort.baseline_rate == pytest.approx(0.25) and cohort.state == poe.PENDING_EXPOSURE
    real_run, ran = subprocess.run, []
    poe.subprocess.run = lambda *a, **k: ran.append(a) or real_run(*a, **k)
    try:
        assert poe.open_running_cohorts(repo, running=lambda _r: (boot, started), override_dir=poe_dir,
                                        provenance_dir=led) == []                       # once per boot:
        assert ran == []                                                                # git is not even asked
    finally:
        poe.subprocess.run = real_run
    poe.reset_for_tests()
    assert poe.open_running_cohorts(repo, running=lambda _r: (boot, started + 5), override_dir=poe_dir,
                                    provenance_dir=led) == []                           # idempotent per commit
    assert poe.cohorts(override_dir=poe_dir)[running].promoted_at == started
    assert stale not in poe.cohorts(override_dir=poe_dir) and later not in poe.cohorts(override_dir=poe_dir)
    assert poe.open_running_cohorts(repo, running=lambda _r: None, override_dir=poe_dir) == []
    poe.reset_for_tests()
    assert poe.open_running_cohorts(repo, running=lambda _r: ("f" * 40, started), override_dir=poe_dir) == []


def test_a_landing_with_no_baseline_is_judged_against_the_policy_s_default(tmp_path):
    led = tmp_path / "led"
    record = sp.from_mapping(made(led, recs=[]).evidence[sp.EVIDENCE_KEY])
    assert record.baseline_exposure_count == 0
    repo, git = _repo(tmp_path)
    sha = commit(repo, git, "a", "\n".join(record.trailer_lines()))
    assert poe.register_landing_from_git(repo, sha, override_dir=tmp_path / "poe", provenance_dir=led)
    assert poe.cohorts(override_dir=tmp_path / "poe")[sha].baseline_rate == poe.policy().default_baseline_rate
    assert poe.register_landing_from_git(repo, commit(repo, git, "b"), override_dir=tmp_path / "poe") is False


def test_the_running_code_is_the_live_kernel_s_boot_commit_from_this_checkout(tmp_path, monkeypatch):
    from backend.core import kernel_runtime_identity as kri
    live = SimpleNamespace(boot_sha="abc", started=12.5, checkout_root=os.path.realpath(str(tmp_path)))
    monkeypatch.setattr(kri, "read_live", lambda: live)
    assert poe.running_code(tmp_path) == ("abc", 12.5)
    assert poe.running_code(tmp_path / "other") is None
    live.boot_sha = None
    assert poe.running_code(tmp_path) is None
    monkeypatch.setattr(kri, "read_live", lambda: None)
    assert poe.running_code(tmp_path) is None

    def unknown():
        raise kri.IdentityUnknown("cannot tell")
    monkeypatch.setattr(kri, "read_live", unknown)
    assert poe.running_code(tmp_path) is None


def test_the_engine_stamps_each_proposal_and_judges_a_pass_against_the_running_code(tmp_path, monkeypatch):
    from backend.core import policy_file
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: {**real(n), "mode": "propose"} if n == "senses" else real(n, *a, **k))
    recs = [{"session": f"s{i % 3}", "turn_id": f"t{i}", "what": "slow"} for i in range(6)]

    class Body(ss.Sense):
        name, source = "body", "body_sense"

        def policy(self):
            return {"enabled": True, "poll_interval_s": 1, "max_proposals": 1}

        def read(self):
            return recs

        def clusters(self, records, found):
            return ss.clustered(records[:3], lambda r: [((r["what"],), 1.0, None)], min_sessions=1, min_recurrence=1)

        def proposal(self, cluster_, found):
            return proposal()

        def envelope(self, p, repo):
            return envelope()
    routed, seen = [], {}

    async def route(*, router, repo_root, proposal, envelope_factory):
        routed.append(proposal)
        return "inboxed"
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    monkeypatch.setattr(poe, "running_code", lambda root: ("boot-sha", 5.0))
    monkeypatch.setattr(poe, "open_running_cohorts", lambda root, running: seen.setdefault("opened", running(root)))
    monkeypatch.setattr(poe, "observe_sense_pass",
                        lambda name, records, clusters, **kw: seen.setdefault("judged", (name, kw["runtime_commit"])) and [])
    sensor = ss.SenseSensor(Body(), router="r", repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == ["inboxed"]
    record = sp.from_mapping(routed[0].evidence[sp.EVIDENCE_KEY])
    assert (record.sense_id, record.baseline_defect_rate, record.baseline_exposure_count) == ("body", 0.5, 6)
    assert seen == {"opened": ("boot-sha", 5.0), "judged": ("body", "boot-sha")}


def test_the_promoter_no_longer_opens_cohorts_at_promotion():
    import inspect

    from backend.core.ouroboros.governance import main_promoter
    assert "register_landing" not in inspect.getsource(main_promoter)
