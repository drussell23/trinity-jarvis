"""``/undo o-12`` -- take back one piece of work, wherever it sits in the branch's history."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.battle_test import undo_command as uc
from backend.core.ouroboros.governance import op_events, why_engine

OP = "op-aaa"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def commit(repo: Path, path: str, text: str, subject: str, *, op: str = "", ov: bool = True, body: str = "") -> str:
    (repo / path).write_text(text)
    git(repo, "add", path)
    trailers = (f"Op-ID: {op}\n" if op else "") + (uc._OV_TRAILER if ov else "")
    git(repo, "commit", "-q", "-m", f"{subject}\n\n{body}\n\n{trailers}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for key in ("JARVIS_UNDO_ENABLED", "JARVIS_UNDO_MAX_BATCH"):
        monkeypatch.delenv(key, raising=False)
    git(tmp_path, "init", "-q")
    for key, value in (("user.email", "t@example.com"), ("user.name", "T"), ("commit.gpgsign", "false")):
        git(tmp_path, "config", key, value)
    commit(tmp_path, "a.txt", "start\n", "start", ov=False)
    known = {"o-12": OP, "o-7": "o-7"}                      # o-7: remembered only as having been

    def op_of(ref):
        if ref not in known:
            raise why_engine.RefNotFound(ref)
        return known[ref]
    monkeypatch.setattr(why_engine, "op_of", op_of)
    return tmp_path


def run(repo: Path, plan: uc.UndoPlan) -> uc.UndoResult:
    return asyncio.run(uc.UndoExecutor(repo).execute(plan))


# -- the line typed -----------------------------------------------------------------------------------

@pytest.mark.parametrize("line, ref, rest", [
    ("/undo o-12", "o-12", "/undo"), ("/undo preview o-12", "o-12", "/undo preview"),
    ("/undo --hard op-019ff.3", "op-019ff.3", "/undo --hard"), ("/undo o-12 3", "o-12", "/undo 3"),
    ("/undo 3", "", "/undo 3"), ("/undo", "", "/undo"), ("/undo o-1 o-2", "", "/undo o-1 o-2"),
    ("/undo o-x", "", "/undo o-x"), ("/undo xo-12", "", "/undo xo-12"), ("/undo o-12x", "", "/undo o-12x")])
def test_a_line_names_one_piece_of_work_or_none(line, ref, rest):
    assert uc.split_undo_ref(line) == (ref, rest)


def test_what_is_no_ref_is_still_refused_by_the_parser():
    assert uc.parse_undo_args(uc.split_undo_ref("/undo o-1 o-2")[1])[2] == "unknown token 'o-1'"


# -- the plan -----------------------------------------------------------------------------------------

def test_only_that_work_is_taken_back_and_newer_work_stays(repo):
    first = commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    commit(repo, "c.txt", "other\n", "feat: c", op="op-bbb")
    commit(repo, "d.txt", "mine\n", "docs: by hand", ov=False)              # not O+V, not touched, no obstacle
    plan = uc.UndoPlanner(repo).plan_ref("o-12")
    assert plan.is_safe and [t.sha for t in plan.targets] == [first] and plan.ref == "o-12"
    assert plan.safety_warnings == ()
    result = run(repo, plan)
    assert result.executed and result.n_reverted == 1
    assert not (repo / "b.txt").exists() and (repo / "c.txt").exists() and (repo / "d.txt").exists()
    said = git(repo, "log", "-1", "--format=%B")
    assert said.startswith("Revert: undo o-12 (1 autonomous commit)\n") and "Operator-triggered /undo o-12 " in said
    assert uc._OV_TRAILER in said and first[:10] in said


def test_every_commit_of_the_work_is_taken_back_newest_first(repo):
    one = commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    commit(repo, "c.txt", "other\n", "feat: c", op="op-bbb")
    two = commit(repo, "b.txt", "one\ntwo\n", "fix: b", op=OP)
    plan = uc.UndoPlanner(repo).plan_ref(OP)
    assert [t.sha for t in plan.targets] == [two, one] and plan.safety_warnings == ()
    assert run(repo, plan).executed and not (repo / "b.txt").exists() and (repo / "c.txt").exists()
    assert "(2 autonomous commits)" in git(repo, "log", "-1", "--format=%s")


def test_an_id_that_begins_anothers_or_is_quoted_does_not_match(repo):
    commit(repo, "b.txt", "one\n", "feat: b", op=OP + "b")
    commit(repo, "c.txt", "one\n", "feat: c", op="op-c", body=f"This follows Op-ID: {OP} from before.")
    plan = uc.UndoPlanner(repo).plan_ref("o-12")
    assert plan.targets == () and not plan.is_safe


def test_newer_commits_on_the_same_files_are_named_first(repo):
    commit(repo, "b.txt", "".join(f"{n}\n" for n in range(30)), "feat: b", op="op-zzz")
    commit(repo, "b.txt", "top\n" + "".join(f"{n}\n" for n in range(30)), "feat: top", op=OP)
    for n in range(4):
        (repo / "b.txt").write_text((repo / "b.txt").read_text() + f"end {n}\n")
        git(repo, "commit", "-qam", f"chore: end {n}")
    commit(repo, "c.txt", "x\n", "feat: elsewhere", op="op-bbb")
    plan = uc.UndoPlanner(repo).plan_ref("o-12")
    (warning,) = plan.safety_warnings
    assert plan.is_safe and warning.startswith("4 newer commit(s) changed the same files and stay: ")
    assert "chore: end 3" in warning and "and 1 more" in warning and "elsewhere" not in warning and "feat: b" not in warning
    assert run(repo, plan).executed
    text = (repo / "b.txt").read_text()
    assert text.startswith("0\n") and text.endswith("end 3\n")


def test_a_commit_between_two_of_the_work_is_named_too(repo):
    commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    commit(repo, "b.txt", "one\ntheirs\n", "feat: between", op="op-bbb")
    commit(repo, "c.txt", "mine\n", "feat: c", op=OP)
    (warning,) = uc.UndoPlanner(repo).plan_ref("o-12").safety_warnings
    assert warning.startswith("1 newer commit(s)") and "feat: between" in warning


def test_a_long_path_is_not_missed_among_the_newer_commits(repo):
    deep = "a_rather_long_folder_name/" * 5 + "file with a space.txt"
    (repo / deep).parent.mkdir(parents=True)
    one = commit(repo, deep, "one\n", "feat: deep", op=OP)
    commit(repo, deep, "one\ntwo\n", "feat: deeper", op="op-bbb")
    assert deep not in git(repo, "show", "--stat", "--format=", one)              # shortened there
    (warning,) = uc.UndoPlanner(repo).plan_ref("o-12").safety_warnings
    assert "feat: deeper" in warning


def test_a_conflict_on_the_second_of_two_commits_undoes_the_first_revert_too(repo):
    commit(repo, "a.txt", "theirs\n", "feat: a", op=OP)
    commit(repo, "a.txt", "newer\n", "feat: a again", op="op-bbb")
    head = commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    assert not run(repo, uc.UndoPlanner(repo).plan_ref("o-12")).executed
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""
    assert (repo / "a.txt").read_text() == "newer\n" and (repo / "b.txt").exists()


def test_a_conflict_with_newer_work_changes_nothing(repo):
    commit(repo, "a.txt", "theirs\n", "feat: a", op=OP)
    head = commit(repo, "a.txt", "newer\n", "feat: a again", op="op-bbb")
    result = run(repo, uc.UndoPlanner(repo).plan_ref("o-12"))
    assert not result.executed and "git revert failed" in result.error
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""
    assert (repo / "a.txt").read_text() == "newer\n"


def test_work_already_taken_back_is_not_taken_back_twice(repo):
    commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    assert run(repo, uc.UndoPlanner(repo).plan_ref("o-12")).executed
    head = git(repo, "rev-parse", "HEAD")
    assert not run(repo, uc.UndoPlanner(repo).plan_ref("o-12")).executed
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""


# -- the gate -----------------------------------------------------------------------------------------

def refused(plan: uc.UndoPlan, words: str) -> bool:
    return not plan.is_safe and any(words in e for e in plan.safety_errors)


def test_hard_and_a_count_are_refused_for_one_piece_of_work(repo):
    commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    planner = uc.UndoPlanner(repo)
    assert refused(planner.plan_ref("o-12", mode="hard"), "a reset would also take every newer commit")
    assert refused(planner.plan_ref("o-12", n=3), "not both")
    assert planner.plan_ref("o-12", mode="preview").is_safe


def test_the_same_gate_holds_as_for_a_count(repo, monkeypatch):
    commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    busy = uc.UndoPlanner(repo, governed_loop_service=SimpleNamespace(_active_ops={"op-live"}))
    assert refused(busy.plan_ref("o-12"), "in flight")
    assert refused(uc.UndoPlanner(repo).plan_ref("o-12", mode="bogus"), "Unknown undo mode")
    (repo / "a.txt").write_text("dirty\n")
    assert refused(uc.UndoPlanner(repo).plan_ref("o-12"), "not clean")
    git(repo, "checkout", "-q", "a.txt")
    monkeypatch.setenv("JARVIS_UNDO_ENABLED", "0")
    assert refused(uc.UndoPlanner(repo).plan_ref("o-12"), "disabled")


def test_a_commit_that_is_not_ovs_is_refused_even_when_it_names_the_op(repo):
    commit(repo, "b.txt", "one\n", "feat: b", op=OP, ov=False)
    assert refused(uc.UndoPlanner(repo).plan_ref("o-12"), "is not O+V")


def test_more_commits_than_the_cap_are_refused(repo, monkeypatch):
    monkeypatch.setenv("JARVIS_UNDO_MAX_BATCH", "1")
    commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    assert uc.UndoPlanner(repo).plan_ref("o-12").is_safe
    commit(repo, "b.txt", "two\n", "feat: b2", op=OP)
    assert refused(uc.UndoPlanner(repo).plan_ref("o-12"), "over the safety cap")


@pytest.mark.parametrize("ref, words", [("o-99", "not a piece of work this session remembers"),
                                        ("o-7", "not a piece of work this session remembers"),
                                        ("o-12", "still held (/landings)"), ("op-none", "has no commit on this branch")])
def test_work_that_cannot_be_found_says_which(repo, ref, words):
    assert refused(uc.UndoPlanner(repo).plan_ref(ref), words)


# -- what is said ------------------------------------------------------------------------------------

def test_the_spine_and_the_plan_name_the_work(repo, monkeypatch):
    said = []
    monkeypatch.setattr(op_events, "undone", lambda sha, why: said.append((sha, why)))
    sha = commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    plan = uc.UndoPlanner(repo).plan_ref("o-12")
    assert "o-12" in uc._render_plan_plain(plan) and "n=1" in uc._render_plan_plain(uc.UndoPlanner(repo).plan(1))
    run(repo, plan)
    assert said == [(sha, "taken back by the operator (/undo o-12)")]


def test_the_command_takes_back_the_named_work_and_a_preview_takes_nothing(repo):
    from backend.core.ouroboros.battle_test.harness import BattleTestHarness
    commit(repo, "b.txt", "one\n", "feat: b", op=OP)
    commit(repo, "c.txt", "other\n", "feat: c", op="op-bbb")
    shown = []
    host = SimpleNamespace(_config=SimpleNamespace(repo_path=repo), _governed_loop_service=None,
                           _repl_print=shown.append)
    asyncio.run(BattleTestHarness._repl_cmd_undo(host, "/undo preview o-12"))
    asyncio.run(BattleTestHarness._repl_cmd_undo(host, "/undo --hard o-12"))
    assert (repo / "b.txt").exists() and "aborted" in shown[-1]
    asyncio.run(BattleTestHarness._repl_cmd_undo(host, "/undo o-12"))
    assert not (repo / "b.txt").exists() and (repo / "c.txt").exists() and "reverted=" in shown[-1]


def test_a_ref_the_transcript_knows_is_its_op(monkeypatch):
    monkeypatch.setattr(op_events, "op_id_of", lambda _ref: "")
    spine = SimpleNamespace(resolve=lambda token: SimpleNamespace(op_id="op-9") if token == "o-9" else None,
                            was_evicted=lambda token: token == "o-8", page=lambda limit=None: [])
    monkeypatch.setattr(why_engine, "_spine", lambda: spine)
    monkeypatch.setattr(why_engine, "_live_ops", lambda: {})
    assert [uc._op_of_ref(r) for r in ("o-9", "o-8", "o-1", "op-x")] == ["op-9", "", "", "op-x"]
