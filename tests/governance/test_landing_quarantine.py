"""A landing that broke a boot is not applied again, nor anything built on it, until it is approved again."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import kernel_checkout as kc
from backend.core import landing_boot_watch as watch
from backend.core import restart_landings
from backend.core.ouroboros.governance import landing_apply as la
from backend.core.ouroboros.governance import landing_quarantine as lq
from backend.core.ouroboros.governance import landings_repl, main_promoter
from backend.core.ouroboros.governance import ready_landings as rl


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def commit(root: Path, text: str) -> str:
    (root / "a.txt").write_text(text + "\n")
    git(root, "commit", "-q", "-am", text)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """main at a base; `acc` two landings ahead of it; `other` one unrelated commit ahead."""
    root = tmp_path / "checkout"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("one\n")
    (root / ".gitignore").write_text(".jarvis/\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    base = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "-b", "acc")
    two, three = commit(root, "two"), commit(root, "three")
    git(root, "checkout", "-q", "-b", "other", "main")
    apart = commit(root, "apart")
    git(root, "checkout", "-q", "main")
    monkeypatch.setattr(kc, "_running_supervisor", lambda: None)
    monkeypatch.setattr(lq, "path", lambda: tmp_path / "state" / "quarantine.json")
    monkeypatch.setattr(restart_landings, "record_path", lambda: tmp_path / "run" / "landing_boot.json")
    return SimpleNamespace(root=root, base=base, two=two, three=three, apart=apart)


def ready(r, *shas, at=1.0):
    for sha in shas:
        assert rl.keep(r.root, sha=sha, target="main", branch="acc", why="kernel running", clock=lambda: at)


def verdict(r, *applied, said=watch.ROLLED_BACK, at=100.0, root=None):
    watch.write_record(restart_landings.record_path(), {
        "root": str(root or r.root), "target": "main", "applied": list(applied), "verdict": said, "judged_at": at})


def approve(r, sha, at):
    ok, said, _ = rl.approve(r.root, sha, clock=lambda: at)
    assert ok, said


def pending(r):
    return [row["sha"] for row in rl.pending(r.root, la._reached(r.root))]


def ff(r):
    def promote(sha):
        done = subprocess.run(["git", "merge", "-q", "--ff-only", sha], cwd=r.root, capture_output=True, text=True)
        return ("promoted", "") if done.returncode == 0 else ("diverged", done.stderr[:80])
    return promote


# ---------------------------------------------------------------- the crash loop
def test_a_batch_that_broke_the_boot_is_not_applied_at_the_next_restart(repo):
    ready(repo, repo.two)
    report = la.apply_ready(repo.root, promote=ff(repo))
    assert report.applied == [repo.two]
    git(repo.root, "reset", "-q", "--keep", repo.base)                       # what the witness does
    verdict(repo, repo.two)
    again = la.apply_ready(repo.root, promote=ff(repo))
    assert again.ok and again.applied == [] and git(repo.root, "rev-parse", "main") == repo.base
    assert again.said == "no landing is waiting; 1 set aside after a failed start (/landings)"


def test_it_stays_set_aside_once_another_batch_has_replaced_the_verdict(repo):
    ready(repo, repo.two)
    verdict(repo, repo.two)
    la.apply_ready(repo.root, promote=ff(repo))
    verdict(repo, repo.apart, said=watch.SETTLED)
    assert pending(repo) == [] and oct(lq.path().stat().st_mode & 0o777) == "0o600"


def test_a_second_broken_batch_does_not_erase_the_first(repo):
    ready(repo, repo.two, repo.apart)
    for sha in (repo.two, repo.apart):
        verdict(repo, sha)
        lq.learn(repo.root)
    assert set(lq._stored()) == {repo.two, repo.apart} and pending(repo) == []


def test_a_landing_built_on_it_is_held_too_and_an_unrelated_one_is_not(repo):
    ready(repo, repo.two, repo.three, repo.apart)
    verdict(repo, repo.two)
    assert pending(repo) == [repo.apart]
    aside = lq.set_aside(repo.root, la._reached(repo.root))
    assert [(row["sha"], why) for row, why in aside] == [
        (repo.two, "JARVIS did not start on it"), (repo.three, f"built on {repo.two[:12]}, which is set aside")]


@pytest.mark.parametrize("said,held", [(watch.ROLLED_BACK, True), (watch.REFUSED, True), (watch.SETTLED, False),
                                       (watch.TIMED_OUT, False), (watch.STOPPED, False), (None, False)])
def test_only_a_failed_boot_sets_a_landing_aside(repo, said, held):
    ready(repo, repo.two)
    verdict(repo, repo.two, said=said)
    assert pending(repo) == ([] if held else [repo.two])


def test_another_checkouts_failed_boot_is_not_this_ones(repo, tmp_path):
    ready(repo, repo.two)
    verdict(repo, repo.two, root=tmp_path / "elsewhere")
    assert pending(repo) == [repo.two]


# ---------------------------------------------------------------- approving
def test_an_approval_after_the_failure_lets_it_and_what_is_built_on_it_through(repo):
    ready(repo, repo.two, repo.three)
    approve(repo, repo.two, at=50.0)                                         # before the failure: not enough
    verdict(repo, repo.two, at=100.0)
    assert pending(repo) == []
    approve(repo, repo.two, at=101.0)
    assert pending(repo) == [repo.two, repo.three]


def test_approving_only_the_later_one_lets_only_it_through(repo):
    ready(repo, repo.two, repo.three)
    verdict(repo, repo.two)
    approve(repo, repo.three, at=101.0)
    assert pending(repo) == [repo.three]


def test_a_second_failure_after_the_approval_sets_it_aside_again(repo):
    ready(repo, repo.two)
    verdict(repo, repo.two, at=100.0)
    lq.learn(repo.root)
    approve(repo, repo.two, at=101.0)
    verdict(repo, repo.two, at=200.0)
    assert pending(repo) == []                                               # before it is written down
    lq.learn(repo.root)
    assert pending(repo) == [] and lq._stored()[repo.two]["at"] == 200.0
    verdict(repo, repo.two, at=5.0)                                          # an older verdict changes nothing
    lq.learn(repo.root)
    assert lq._stored()[repo.two]["at"] == 200.0


def test_one_that_reached_its_target_another_way_holds_nothing(repo):
    ready(repo, repo.two, repo.three)
    verdict(repo, repo.two)
    git(repo.root, "merge", "-q", "--ff-only", repo.two)
    assert pending(repo) == [repo.three]


# ---------------------------------------------------------------- the operator's own rollback
def test_what_the_operator_took_back_is_set_aside(repo):
    ready(repo, repo.two)
    la.apply_ready(repo.root, promote=ff(repo))
    report = la.roll_back(repo.root)
    assert report.ok and pending(repo) == [] and report.said.endswith("set aside until /landings approve")
    assert lq._stored()[repo.two]["why"] == "taken back by the operator"


def test_a_rollback_that_moves_nothing_does_not_undo_an_approval(repo):
    ready(repo, repo.two)
    la.apply_ready(repo.root, promote=ff(repo))
    assert la.roll_back(repo.root).ok
    before = lq._stored()
    approve(repo, repo.two, at=before[repo.two]["at"] + 1)
    assert la.roll_back(repo.root).ok and pending(repo) == [repo.two] and lq._stored() == before


def test_a_rollback_that_is_refused_sets_nothing_aside(repo):
    ready(repo, repo.two)
    la.apply_ready(repo.root, promote=ff(repo))
    commit(repo.root, "the operator's own")
    assert la.roll_back(repo.root).ok is False and lq._stored() == {}


# ---------------------------------------------------------------- a record that cannot be read
@pytest.mark.parametrize("text", ["{", "[]", '{"x": 1}', '{"x": {}}'])
def test_an_unreadable_record_holds_everything_and_is_never_overwritten(repo, text):
    ready(repo, repo.two)
    lq.path().parent.mkdir(parents=True)
    lq.path().write_text(text)
    [(_row, why)] = lq.set_aside(repo.root, la._reached(repo.root))
    assert pending(repo) == [] and str(lq.path()) in why
    verdict(repo, repo.apart)
    report = la.apply_ready(repo.root, promote=ff(repo))
    assert not report.ok and report.applied == []
    with pytest.raises(ValueError):
        lq.taken_back([repo.two], "main")
    assert lq.path().read_text() == text


def test_an_unreadable_record_says_nothing_of_a_landing_already_applied_or_of_no_checkout(repo):
    ready(repo, repo.two)
    git(repo.root, "merge", "-q", "--ff-only", repo.two)
    lq.path().parent.mkdir(parents=True)
    lq.path().write_text("{")
    assert lq.set_aside(repo.root, la._reached(repo.root)) == []
    assert asyncio.run(main_promoter._held_for_a_failed_boot(SimpleNamespace(), "main", repo.apart, "acc")) is None


def test_a_failure_that_cannot_be_written_down_applies_nothing(repo, monkeypatch):
    ready(repo, repo.apart)
    verdict(repo, repo.two)
    monkeypatch.setattr(lq._sd, "atomic_update_json", lambda *a, **k: 1 / 0)
    assert la.apply_ready(repo.root, promote=ff(repo)).ok is False
    assert git(repo.root, "rev-parse", "main") == repo.base


# ---------------------------------------------------------------- the promoter, and what is shown
def test_the_promoter_refuses_a_new_landing_built_on_it_and_writes_it_down_once(repo):
    verdict(repo, repo.two)
    mgr = SimpleNamespace(_repo_root=repo.root)

    def held(sha):
        return asyncio.run(main_promoter._held_for_a_failed_boot(mgr, "main", sha, "acc"))
    assert held(repo.three) == held(repo.three) == ("held_failed_boot", f"built on {repo.two[:12]}, which is set aside")
    [row] = rl.all_records(repo.root)
    assert (row["sha"], row["branch"], row["target"]) == (repo.three, "acc", "main")
    assert len(rl.ledger_path(repo.root).read_text().splitlines()) == 1
    assert held(repo.apart) is None
    assert asyncio.run(main_promoter._held_for_a_failed_boot(SimpleNamespace(), "main", repo.two, "acc")) is None


def test_promoting_asks_a_person_first_then_the_failed_boots(repo, monkeypatch):
    async def said(value):
        return value
    monkeypatch.setattr(main_promoter, "resolve_target_branch", lambda _m: said("main"))
    monkeypatch.setattr(main_promoter, "resolve_source_branch", lambda _m, _s: said(("acc", "")))
    monkeypatch.setattr(main_promoter, "_held_for_a_person", lambda *_a: said(None))
    monkeypatch.setattr(main_promoter, "_kernel_holding", lambda _m: pytest.fail("asked past a failed boot"))
    verdict(repo, repo.two)
    outcome = asyncio.run(main_promoter.promote_landing(repo.two, manager=SimpleNamespace(_repo_root=repo.root)))
    assert (outcome.verdict.promoted, outcome.verdict.state) == (False, "held_failed_boot")
    monkeypatch.setattr(main_promoter, "_held_for_a_person", lambda *_a: said(("protected_zone_refused", "zone")))
    outcome = asyncio.run(main_promoter.promote_landing(repo.two, manager=SimpleNamespace(_repo_root=repo.root)))
    assert outcome.verdict.state == "protected_zone_refused"


def test_landings_shows_what_is_set_aside_why_and_how_to_try_it_again(repo):
    ready(repo, repo.two)
    assert "set aside" not in landings_repl._render_status_sync(repo.root)
    verdict(repo, repo.two)
    shown = landings_repl._render_status_sync(repo.root)
    assert "set aside after a failed start (/landings approve <sha> to try one again):" in shown
    assert f"    {repo.two[:12]} -> main  JARVIS did not start on it" in shown and "landings: 0 ready to apply" in shown
    assert la.status(repo.root).said == ("0 landing(s) waiting for the kernel to stop; 1 set aside after a failed "
                                         "start (/landings)")


def test_the_record_is_in_the_state_directories_not_the_checkout():
    from backend.core import state_dirs
    assert lq.path() == state_dirs.get().data_dir / "ouroboros" / "landing_quarantine.json"
