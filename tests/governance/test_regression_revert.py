"""A regressed landing is undone the way any landing arrives (proof_of_effect.prepare_revert).

Nothing is reverted onto the target. The revert is tried in a throwaway
checkout of the target's tip and proven by the tests that cover it. A clean,
green revert is kept on a session branch and held as a landing; anything
else (newer work on its files, a conflict, no proof) becomes a P0 forward
fix naming why. These drive real git repositories and the real worktree
manager; only the landing ledger's classifier is stood in.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys

import pytest

from backend.core.ouroboros.governance import proof_of_effect as poe
from backend.core.ouroboros.governance.worktree_manager import WorktreeManager

TARGET = "backend/sense_target.py"
SESSION = "bt-2026-11-30-000000"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(repo, *args, check=True):
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, env=ENV)
    if check and done.returncode != 0:
        raise AssertionError(done.stderr)
    return done.stdout.strip()


def write_commit(repo, files, message):
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
        git(repo, "add", rel)
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "t")
    git(root, "config", "user.email", "t@example.invalid")
    write_commit(root, {TARGET: "x = 1\n", "tests/test_sense_target.py":
                        "from backend.sense_target import x\n\ndef test_x():\n    assert x in (1, 2)\n"}, "base")
    return root


def cohort(sha, files=(TARGET,)):
    return poe.EffectCohort(sha=sha, sense="body", fingerprint="fp", target_branch="main", target_files=tuple(files),
                            baseline_rate=0.25, state=poe.REGRESSION_DETECTED, exposures=14, failures=9,
                            sessions={"a", "b", "c"}, reason="regression: 9/14 against 25%")


class Hold:
    def __init__(self, state="pending_operator_stamp"):
        self.state, self.seen = state, []

    async def __call__(self, sha, *, manager):
        self.seen.append((sha, manager))
        return self.state


def prepare(repo, c, *, session=SESSION, hold=None, manager=None):
    return asyncio.run(poe.prepare_revert(repo, c, session_id=session, manager=manager or WorktreeManager(repo),
                                          python_bin=sys.executable, hold=hold or Hold()))


def leftovers(repo):
    listed = git(repo, "worktree", "list", "--porcelain")
    return [line for line in listed.splitlines() if line.startswith("worktree ")][1:]


# ------------------------------------------------------------------ clean and proven: held as a landing
def test_a_clean_proven_revert_is_kept_on_a_session_branch_and_held_never_applied(repo):
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: the body's slow stage")
    hold = Hold()
    plan = prepare(repo, cohort(fix), hold=hold)
    assert plan.strategy == poe.REVERT_HELD and plan.landing_state == "pending_operator_stamp"
    branch = f"ouroboros/auto/{SESSION}-revert-{fix[:12]}"
    assert git(repo, "rev-parse", branch) == plan.revert_sha
    assert hold.seen and hold.seen[0][0] == plan.revert_sha
    assert git(repo, "rev-parse", "main") == fix                              # the target is untouched
    assert git(repo, "show", f"{plan.revert_sha}:{TARGET}") == "x = 1"        # the revert undoes exactly it
    assert git(repo, "rev-parse", f"{plan.revert_sha}^") == fix
    body = git(repo, "log", "-1", "--format=%B", plan.revert_sha)
    assert f"Reverts: {fix}" in body and f"Session: {SESSION}" in body
    assert "Signal: proof_of_effect_regression | Urgency: critical" in body
    assert "9 of 14 exposures across 3 runs still showed the defect" in body
    assert f"held on {branch} as pending_operator_stamp" in plan.summary and "green:" in plan.summary
    assert leftovers(repo) == []                                              # the throwaway checkout is gone


def test_the_promoter_can_find_the_revert_s_branch_by_its_session(repo):
    from backend.core.ouroboros.governance.main_promoter import resolve_source_branch
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: a")
    plan = prepare(repo, cohort(fix))
    branch, why = asyncio.run(resolve_source_branch(WorktreeManager(repo), plan.revert_sha))
    assert (branch, why) == (f"ouroboros/auto/{SESSION}-revert-{fix[:12]}", "")


# ------------------------------------------------------------------ anything else: a P0 forward fix
def test_newer_work_on_its_files_is_never_guessed_at(repo):
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: a")
    later = write_commit(repo, {TARGET: "x = 2\ny = 3\n"}, "feat: someone's work")
    plan = prepare(repo, cohort(fix))
    assert plan.strategy == poe.P0_FORWARD and plan.conflicting_commits == (later,)
    assert "1 newer commit(s) touched its files" in plan.summary and plan.revert_sha == ""
    assert git(repo, "branch", "--list", "ouroboros/*") == "" and leftovers(repo) == []


def test_a_revert_that_conflicts_names_the_files_and_leaves_nothing_behind(repo):
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: a")
    write_commit(repo, {TARGET: "x = 4\n"}, "feat: later")
    plan = prepare(repo, cohort(fix, files=()))                 # no files named: the revert itself is tried
    assert plan.strategy == poe.P0_FORWARD and plan.conflicted_files == (TARGET,)
    assert f"its revert conflicts with the target in {TARGET}" in plan.summary
    assert git(repo, "status", "--porcelain") == "" and leftovers(repo) == []
    assert git(repo, "branch", "--list", "ouroboros/*") == ""


def test_a_revert_its_tests_refuse_is_not_held(repo):
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: a")
    later = write_commit(repo, {"tests/test_sense_target.py":
                                "from backend.sense_target import x\n\ndef test_x():\n    assert x == 2\n"},
                         "test: pin the fix")
    plan = prepare(repo, cohort(fix))
    assert plan.strategy == poe.P0_FORWARD and plan.revert_sha
    assert "its revert is not proven by tests" in plan.summary and "failing" in plan.summary
    assert git(repo, "branch", "--list", "ouroboros/*") == "" and git(repo, "rev-parse", "main") == later
    assert leftovers(repo) == []


def test_a_revert_no_test_covers_is_not_held(repo):
    fix = write_commit(repo, {"backend/other.py": "y = 2\n"}, "fix: uncovered")
    plan = prepare(repo, cohort(fix, files=("backend/other.py",)))
    assert plan.strategy == poe.P0_FORWARD and "its revert is not proven by tests (no tests/**/test_<stem>.py" in plan.summary


@pytest.mark.parametrize("session", ["", "   "])
def test_with_no_session_there_is_no_branch_to_hold_a_revert_on(repo, session):
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: a")
    plan = prepare(repo, cohort(fix), session=session)
    assert plan.strategy == poe.P0_FORWARD and plan.summary.endswith("no O+V session to hold a revert under")


def test_an_unreadable_target_or_history_is_a_p0_never_a_guess(repo):
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: a")
    gone = poe.EffectCohort(**{**cohort(fix).__dict__, "target_branch": "nowhere"})
    plan = prepare(repo, gone)
    assert plan.strategy == poe.P0_FORWARD and "the target's later history could not be read" in plan.summary
    plan = prepare(repo, poe.EffectCohort(**{**cohort(fix, files=()).__dict__, "target_branch": "nowhere"}))
    assert plan.strategy == poe.P0_FORWARD and "the target 'nowhere' cannot be read" in plan.summary


def test_a_fault_anywhere_is_a_p0_and_never_raised(repo):
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: a")

    class Broken:
        def detached_checkout(self, sha):
            raise RuntimeError("no room")
    plan = prepare(repo, cohort(fix), manager=Broken())
    assert plan.strategy == poe.P0_FORWARD and "its revert could not be prepared (RuntimeError: no room)" in plan.summary


def test_a_branch_that_already_holds_a_revert_is_said_not_overwritten(repo):
    fix = write_commit(repo, {TARGET: "x = 2\n"}, "fix: a")
    git(repo, "branch", f"ouroboros/auto/{SESSION}-revert-{fix[:12]}", fix)
    plan = prepare(repo, cohort(fix))
    assert plan.strategy == poe.P0_FORWARD and "its revert could not be kept on" in plan.summary
    assert git(repo, "rev-parse", f"ouroboros/auto/{SESSION}-revert-{fix[:12]}") == fix


# ------------------------------------------------------------------ routed once
def test_a_held_revert_proposes_nothing_and_is_routed_once(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    routed, asked = [], []

    async def route(**kw):
        routed.append(kw)
        return "inboxed"
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    monkeypatch.setenv("JARVIS_OUROBOROS_SESSION_ID", SESSION)

    async def held(root, c, *, session_id):
        asked.append(session_id)
        return poe.RemediationPlan(sha=c.sha, strategy=poe.REVERT_HELD, summary="held it", revert_sha="r" * 40,
                                   landing_state="auto_promotable")
    poe.register_landing(sha="a" * 40, sense="body", target_files=(TARGET,), override_dir=tmp_path)
    c = poe.cohorts(override_dir=tmp_path)["a" * 40]
    got = asyncio.run(poe.route_regression_remediation(cohort=c, router=object(), repo_root=tmp_path,
                                                       override_dir=tmp_path, prepare=held))
    assert got == "revert_held:auto_promotable" and routed == [] and asked == [SESSION]
    again = poe.cohorts(override_dir=tmp_path)["a" * 40]
    assert asyncio.run(poe.route_regression_remediation(cohort=again, router=object(), repo_root=tmp_path,
                                                        override_dir=tmp_path, prepare=held)) == got
    assert asked == [SESSION]                                            # never prepared twice


def test_a_revert_that_cannot_be_held_becomes_one_p0_naming_why(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    routed = []

    async def route(*, router, repo_root, proposal, envelope_factory):
        routed.append((proposal, envelope_factory()))
        return "inboxed"
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)

    async def refused(root, c, *, session_id):
        return poe.RemediationPlan(sha=c.sha, strategy=poe.P0_FORWARD, summary="its revert conflicts",
                                   conflicted_files=(TARGET,), revert_sha="")
    poe.register_landing(sha="b" * 40, sense="body", target_files=(TARGET,), override_dir=tmp_path)
    c = poe.cohorts(override_dir=tmp_path)["b" * 40]
    assert asyncio.run(poe.route_regression_remediation(cohort=c, router=object(), repo_root=tmp_path,
                                                        override_dir=tmp_path, prepare=refused)) == "inboxed"
    proposal, envelope = routed[0]
    assert proposal.evidence["strategy"] == poe.P0_FORWARD and proposal.evidence["conflicted_files"] == [TARGET]
    assert envelope.source == "proof_of_effect_regression" and envelope.urgency == "critical"
    assert "its revert conflicts" in proposal.description


@pytest.mark.parametrize("declared, read", [(7, 7.0), (0, 300.0), (-1, 300.0)])
def test_the_revert_timeout_is_the_policy_s_and_a_bad_one_is_refused(monkeypatch, declared, read):
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: (
        {**real(n), "revert_test_timeout_s": declared} if n == "proof_of_effect" else real(n, *a, **k)))
    assert poe.policy().revert_test_timeout_s == read
    assert real("proof_of_effect")["revert_test_timeout_s"] == 300
