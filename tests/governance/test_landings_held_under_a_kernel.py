"""A landing never moves the checkout a JARVIS kernel is running from (Senses -> O+V, step 6a).

``main_promoter`` fast-forwards local ``main`` -- the branch the kernel has
checked out. While a kernel runs from that checkout the landing is held:
nothing moves, and it is written down as ready (``ready_landings``) for
whoever restarts the kernel.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.core import kernel_checkout as kc
from backend.core.ouroboros.governance import main_promoter as mp
from backend.core.ouroboros.governance import ready_landings as rl
from tests.governance.test_main_promotion import _git, _passing_verify, _run, repo  # noqa: F401 -- the fixture


def state(root, *, command="python unified_supervisor.py --restart", pid=4242, cwd=None):
    return {"pid": pid, "command_line": command, "working_dir": str(cwd if cwd is not None else root)}


# -- which checkout a kernel runs from ------------------------------------------------------------------

def test_the_kernels_checkout_is_where_its_script_is(tmp_path):
    assert kc.code_root(state(tmp_path)) == Path(str(tmp_path)).resolve()
    assert kc.code_root(state("/elsewhere", command=f"/x/python {tmp_path}/unified_supervisor.py")) == tmp_path.resolve()
    assert kc.code_root(state(tmp_path, command=f"python '{tmp_path}/with space/unified_supervisor.py'")) == (
        tmp_path / "with space").resolve()
    assert kc.code_root(state(tmp_path, command="python something_else.py")) is None
    assert kc.code_root(state(tmp_path, command="python unified_supervisor.py", cwd="")) is None
    assert kc.code_root({"command_line": "python 'unterminated unified_supervisor.py"}) is None


def test_a_link_to_the_checkout_is_the_same_checkout(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    monkeypatch.setattr(kc, "_running_supervisor", lambda: state(real))
    holder = kc.running_from(tmp_path / "link")
    assert holder is not None and holder.pid == 4242 and holder.root == real.resolve()
    assert holder.said() == f"JARVIS kernel PID 4242 is running from {real.resolve()}"


def test_no_kernel_or_a_kernel_elsewhere_holds_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(kc, "_running_supervisor", lambda: None)
    assert kc.running_from(tmp_path) is None
    monkeypatch.setattr(kc, "_running_supervisor", lambda: state(tmp_path / "other"))
    assert kc.running_from(tmp_path) is None


def test_a_kernel_whose_checkout_cannot_be_told_holds_every_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(kc, "_running_supervisor", lambda: state(tmp_path, command="python -m something"))
    holder = kc.running_from(tmp_path / "anywhere")
    assert holder == kc.Holder(4242, None) and "a checkout its record does not name" in holder.said()


def test_the_running_supervisor_is_the_singletons_own_record(monkeypatch):
    from backend.core import supervisor_singleton
    monkeypatch.setattr(supervisor_singleton, "is_supervisor_running", lambda: (True, {"pid": 7}))
    assert kc._running_supervisor() == {"pid": 7}
    monkeypatch.setattr(supervisor_singleton, "is_supervisor_running", lambda: (False, {"pid": 7}))
    assert kc._running_supervisor() is None
    monkeypatch.setattr(supervisor_singleton, "is_supervisor_running", lambda: (True, None))
    assert kc._running_supervisor() is None


# -- the promoter holds -----------------------------------------------------------------------------------

@pytest.fixture
def promotable(repo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_TARGET", "main")
    monkeypatch.setattr(mp, "_held_for_a_person", _nobody_needed)
    monkeypatch.setattr("backend.core.ouroboros.governance.accumulation_promotion_gate.promote_accumulation_commit",
                        _promotes)
    return repo


async def _nobody_needed(mgr, target, sha):
    return None


PROMOTED = []


async def _promotes(*, sha, branch, repo_root, manager, target_branch, python_bin):
    from backend.core.ouroboros.governance.accumulation_promotion_gate import PromotionVerdict
    PROMOTED.append(sha)
    return PromotionVerdict(True, "promoted", (sha,), (sha,))


def test_with_no_kernel_running_a_landing_is_promoted_as_before(promotable, monkeypatch):
    PROMOTED.clear()
    monkeypatch.setattr(kc, "_running_supervisor", lambda: None)
    out = _run(mp.promote_landing(promotable.landing, manager=promotable.mgr))
    assert out.verdict.promoted and PROMOTED == [promotable.landing]
    assert rl.records(mp._checkout_root(promotable.mgr)) == []


def test_under_a_running_kernel_nothing_moves_and_the_landing_is_written_down_as_ready(promotable, monkeypatch):
    PROMOTED.clear()
    root = mp._checkout_root(promotable.mgr)
    monkeypatch.setattr(kc, "_running_supervisor", lambda: state(root))
    before = _git(root, "rev-parse", "main")
    out = _run(mp.promote_landing(promotable.landing, manager=promotable.mgr))
    assert out.verdict.promoted is False and out.verdict.state == mp.HELD_KERNEL_RUNNING
    assert "JARVIS kernel PID 4242 is running from" in out.verdict.detail and "applied when it stops" in out.verdict.detail
    assert PROMOTED == [] and _git(root, "rev-parse", "main") == before
    [ready] = rl.records(root)
    assert (ready["sha"], ready["target"], ready["schema"]) == (promotable.landing, "main", rl.SCHEMA)
    assert ready["branch"] and "PID 4242" in ready["why"]


def test_a_kernel_from_another_checkout_does_not_hold_this_one(promotable, monkeypatch, tmp_path):
    PROMOTED.clear()
    monkeypatch.setattr(kc, "_running_supervisor", lambda: state(tmp_path / "another-checkout"))
    assert _run(mp.promote_landing(promotable.landing, manager=promotable.mgr)).verdict.promoted is True


def test_when_the_check_cannot_be_made_the_landing_is_held_not_risked(promotable, monkeypatch):
    PROMOTED.clear()

    def unreadable():
        raise OSError("lock state unreadable")
    monkeypatch.setattr(kc, "_running_supervisor", unreadable)
    out = _run(mp.promote_landing(promotable.landing, manager=promotable.mgr))
    assert out.verdict.state == mp.HELD_KERNEL_RUNNING and "could not be told (OSError)" in out.verdict.detail
    assert PROMOTED == []


def test_a_landing_a_person_must_see_is_refused_for_that_and_is_not_ready(repo, monkeypatch):  # noqa: F811
    async def needs_review(mgr, target, sha):
        return "needs_human_review", "production code is reviewed by a person"
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_TARGET", "main")
    monkeypatch.setattr(mp, "_held_for_a_person", needs_review)
    monkeypatch.setattr(kc, "_running_supervisor", lambda: state(mp._checkout_root(repo.mgr)))
    out = _run(mp.promote_landing(repo.landing, manager=repo.mgr))
    assert out.verdict.state == "needs_human_review" and rl.records(mp._checkout_root(repo.mgr)) == []


# -- the ready ledger -------------------------------------------------------------------------------------

def test_a_landing_kept_twice_is_one_and_what_reached_its_target_no_longer_waits(tmp_path):
    assert rl.keep(tmp_path, sha="a" * 40, target="main", branch="b1", why="kernel", clock=lambda: 10.0) is True
    assert rl.keep(tmp_path, sha="a" * 40, target="main", branch="b1", why="again", clock=lambda: 20.0) is True
    assert rl.keep(tmp_path, sha="b" * 40, target="main", branch="b2", why="kernel " + "x" * 400) is True
    rows = rl.records(tmp_path)
    assert [(r["sha"][0], r["why"][:6]) for r in rows] == [("a", "kernel"), ("b", "kernel")] and rows[0]["at"] == 10.0
    assert len(rows[1]["why"]) == 300
    assert [r["sha"][0] for r in rl.pending(tmp_path, lambda sha, target: sha[0] == "a")] == ["b"]
    assert len(rl.pending(tmp_path, lambda sha, target: None)) == 2          # git could not say: still waiting
    assert rl.ledger_path(tmp_path) == tmp_path / ".jarvis" / "ready_landings.jsonl"


def test_the_ledger_skips_what_it_cannot_read_and_no_ledger_is_nothing(tmp_path):
    assert rl.records(tmp_path) == []
    path = rl.ledger_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("not json\n" + json.dumps(["list"]) + "\n" + json.dumps({"schema": "other", "sha": "x"}) + "\n"
                    + json.dumps({"schema": rl.SCHEMA, "sha": ""}) + "\n"
                    + json.dumps({"schema": rl.SCHEMA, "sha": "c" * 40, "target": "main"}) + "\n")
    assert [r["sha"] for r in rl.records(tmp_path)] == ["c" * 40]


def test_a_note_that_cannot_be_written_never_raises(tmp_path, monkeypatch, caplog):
    from backend.core.ouroboros.governance import cross_process_jsonl

    def broken(path, line, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(cross_process_jsonl, "flock_append_line", broken)
    with caplog.at_level("WARNING", logger=rl.logger.name):
        assert rl.keep(tmp_path, sha="d" * 40, target="main", branch="b", why="kernel") is False
    assert "could not be written down as ready" in caplog.text


def test_a_note_without_a_target_is_asked_about_with_none(tmp_path):
    path = rl.ledger_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema": rl.SCHEMA, "sha": "e" * 40}) + "\n")
    asked = []
    assert len(rl.pending(tmp_path, lambda sha, target: asked.append((sha, target)))) == 1
    assert asked == [("e" * 40, "")]
