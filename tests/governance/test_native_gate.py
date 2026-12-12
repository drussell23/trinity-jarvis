"""The native guardrails gate (operator lock 2026-12-06, rules 1 and 2).

A push that changes the C/C++ tree is built from what git holds and refused
unless every preset the policy lists configures, builds and passes its tests.
Every test builds its own throwaway repository; none touches this checkout's
git state, and every command a test runs is harmless (``python -c``, or the
real CMake presets on a copy of native/).
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core.ouroboros.governance import native_gate as ng  # noqa: E402

PY = sys.executable
GOOD = {"source_dir": "native", "presets": ["a", "b"], "fuzz_seconds": 7, "step_timeout_s": 60}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, message="c"):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    (root / "native").mkdir()
    (root / "native" / "a.cpp").write_text("int a;\n")
    (root / "other.py").write_text("x = 1\n")
    commit(root, "base")
    return root


def with_policy(monkeypatch, own):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"native_guardrails": own} if name == "engineering" else {})


def python_step(preset, stage, code):
    return ng.Step(preset, stage, (PY, "-c", code))


# -- the rule -----------------------------------------------------------------------------------

def test_the_rule_is_read_from_the_policy(monkeypatch):
    with_policy(monkeypatch, GOOD)
    assert ng.rule() == ng.Rule("native", ("a", "b"), 7, 60.0)


def test_the_real_policy_gives_a_rule():
    found = ng.rule()
    assert found.source_dir == "native" and found.presets and found.fuzz_seconds > 0 and found.step_timeout_s > 0


@pytest.mark.parametrize("change", [
    {"source_dir": None}, {"source_dir": ""}, {"source_dir": "   "}, {"source_dir": "/abs"}, {"source_dir": "../out"}, {"source_dir": "."},
    {"source_dir": "a/../.."}, {"presets": []}, {"presets": None}, {"presets": ["a", "a"]}, {"presets": [" a"]},
    {"presets": [""]}, {"presets": [3]}, {"presets": "dev"}, {"fuzz_seconds": 0}, {"fuzz_seconds": -1},
    {"fuzz_seconds": True}, {"fuzz_seconds": "30"}, {"fuzz_seconds": 1.5}, {"step_timeout_s": 0},
    {"step_timeout_s": None}, {"step_timeout_s": False},
])
def test_a_malformed_rule_is_refused(monkeypatch, change):
    with_policy(monkeypatch, {**GOOD, **change})
    with pytest.raises(ValueError):
        ng.rule()


@pytest.mark.parametrize("own", [None, "native", ["native"]])
def test_a_missing_section_is_refused(monkeypatch, own):
    with_policy(monkeypatch, own)
    with pytest.raises(ValueError, match="missing"):
        ng.rule()


def test_the_plan_is_a_fresh_configure_a_build_and_the_tests_for_each_preset_in_order():
    steps = ng.plan(ng.Rule("native", ("x", "y"), 9, 1.0))
    assert [(s.preset, s.stage) for s in steps] == [("x", "configure"), ("x", "build"), ("x", "test"),
                                                     ("y", "configure"), ("y", "build"), ("y", "test")]
    assert steps[0].argv == ("cmake", "--preset", "x", "--fresh", "-DJARVIS_FUZZ_SECONDS=9")
    assert steps[1].argv == ("cmake", "--build", "--preset", "x")
    assert steps[2].argv == ("ctest", "--preset", "x")


# -- what git holds -----------------------------------------------------------------------------

def test_only_paths_under_the_source_dir_count(repo):
    (repo / "other.py").write_text("x = 2\n")
    git(repo, "add", "other.py")
    assert ng.touched(repo, "native", staged=True) == []
    (repo / "native" / "b.hpp").write_text("int b;\n")
    git(repo, "add", "native/b.hpp")
    assert ng.touched(repo, "native", staged=True) == ["native/b.hpp"]


def test_a_directory_whose_name_only_starts_like_the_source_dir_does_not_count(repo):
    (repo / "native_notes").mkdir()
    (repo / "native_notes" / "n.txt").write_text("n\n")
    git(repo, "add", "native_notes/n.txt")
    assert ng.touched(repo, "native", staged=True) == []


def test_a_push_counts_every_commit_it_sends_not_just_the_tip(repo):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "native" / "a.cpp").write_text("int a2;\n")
    commit(repo)
    (repo / "other.py").write_text("x = 3\n")
    tip = commit(repo)
    assert ng.touched(repo, "native", revs=[tip, "^" + base]) == ["native/a.cpp"]
    assert ng.touched(repo, "native", revs=[tip, "^" + git(repo, "rev-parse", "HEAD~1")]) == []


def test_git_that_cannot_answer_is_none(tmp_path):
    assert ng.touched(tmp_path, "native", staged=True) is None
    assert ng.tree_of(tmp_path, staged=True) is None
    assert ng.tree_of(tmp_path, revs=["HEAD"]) is None


def test_the_export_is_what_the_index_holds_not_the_disk(repo, tmp_path):
    (repo / "native" / "a.cpp").write_text("int staged;\n")
    git(repo, "add", "native/a.cpp")
    (repo / "native" / "a.cpp").write_text("int disk_only;\n")
    (repo / "native" / "untracked.cpp").write_text("int u;\n")
    out = tmp_path / "out"
    out.mkdir()
    assert ng.export(repo, ng.tree_of(repo, staged=True), "native", out)
    assert (out / "native" / "a.cpp").read_text() == "int staged;\n"
    assert not (out / "native" / "untracked.cpp").exists()


def test_the_export_of_a_push_is_its_tip(repo, tmp_path):
    (repo / "native" / "a.cpp").write_text("int tip;\n")
    tip = commit(repo)
    (repo / "native" / "a.cpp").write_text("int later;\n")
    commit(repo)
    out = tmp_path / "out"
    out.mkdir()
    assert ng.export(repo, ng.tree_of(repo, revs=[tip, "^HEAD~2"]), "native", out)
    assert (out / "native" / "a.cpp").read_text() == "int tip;\n"


def test_a_source_dir_that_is_a_file_in_the_tree_exports_nothing(repo, tmp_path, monkeypatch):
    git(repo, "rm", "-rq", "native")
    (repo / "native").write_text("not a directory\n")
    git(repo, "add", "native")
    out = tmp_path / "out"
    out.mkdir()
    assert ng.export(repo, ng.tree_of(repo, staged=True), "native", out) is False
    with_policy(monkeypatch, GOOD)
    verdict = ng.gate(repo, staged=True)
    assert verdict.status == ng.FAIL and "is not in the tree" in verdict.reason


def test_a_tree_without_the_source_dir_exports_nothing(repo, tmp_path):
    git(repo, "rm", "-rq", "native")
    out = tmp_path / "out"
    out.mkdir()
    assert ng.export(repo, ng.tree_of(repo, staged=True), "native", out) is False


# -- running the steps --------------------------------------------------------------------------

def run(coro):
    return asyncio.run(coro)


def test_a_step_passes_on_exit_0_and_keeps_its_output(tmp_path):
    passed, out = run(ng.run_step(python_step("p", "build", "print('built here')"), tmp_path, 30))
    assert passed and "built here" in out


def test_a_step_runs_in_the_exported_directory(tmp_path):
    code = "import os,sys; sys.exit(0 if os.getcwd() == os.path.realpath(sys.argv[1]) else 1)"
    step = ng.Step("p", "build", (PY, "-c", code, str(tmp_path)))
    assert run(ng.run_step(step, tmp_path, 30))[0]


def test_a_failing_step_does_not_pass(tmp_path):
    passed, out = run(ng.run_step(python_step("p", "test", "import sys; print('boom'); sys.exit(3)"), tmp_path, 30))
    assert not passed and "boom" in out


def test_a_step_past_its_time_is_stopped_and_does_not_pass(tmp_path):
    passed, out = run(ng.run_step(python_step("p", "test", "import time; time.sleep(30)"), tmp_path, 0.5))
    assert not passed and "ran past 0.5 s" in out


def test_a_tool_that_is_not_installed_does_not_pass(tmp_path):
    passed, out = run(ng.run_step(ng.Step("p", "configure", (str(tmp_path / "no-such-cmake"), "--x")), tmp_path, 30))
    assert not passed and "could not be started" in out


POSIX_PIDS = pytest.mark.skipif(os.name == "nt", reason="probes a pid with signal 0, which means CTRL_C on Windows")


def gone(pid, within_s=10.0):
    """True once *pid* no longer exists, polled until *within_s* (signal 0 only asks)."""
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def leaves_a_grandchild(then):
    """A step that starts a sleeping grandchild (stdout detached, as a test's helper
    would be), writes its pid to ./grandchild, and then runs *then*."""
    return (f"import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
            f"stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); open('grandchild', 'w').write(str(p.pid)); {then}")


@POSIX_PIDS
def test_a_step_stopped_for_time_takes_everything_it_started_with_it(tmp_path):
    step = python_step("p", "test", leaves_a_grandchild("import time; time.sleep(120)"))
    passed, _ = run(ng.run_step(step, tmp_path, 1.0))
    assert not passed and gone(int((tmp_path / "grandchild").read_text()))


@POSIX_PIDS
def test_a_step_that_finishes_leaves_nothing_running_behind_it(tmp_path):
    step = python_step("p", "test", leaves_a_grandchild("pass"))
    passed, _ = run(ng.run_step(step, tmp_path, 60.0))
    assert passed and gone(int((tmp_path / "grandchild").read_text()))


def test_the_plan_stops_at_the_first_failure_and_names_it(tmp_path):
    steps = [python_step("a", "configure", "pass"), python_step("a", "build", "import sys; sys.exit(1)"),
             python_step("a", "test", "open('ran', 'w')")]
    verdict = run(ng.run_plan(steps, tmp_path, 30))
    assert verdict.status == ng.FAIL and verdict.reason == "a: build failed"
    assert [s.stage for s, _ in verdict.ran] == ["configure", "build"] and not (tmp_path / "ran").exists()


def test_a_plan_that_passes_names_every_preset_once(tmp_path):
    steps = [python_step(p, s, "pass") for p in ("a", "b") for s in ("configure", "test")]
    verdict = run(ng.run_plan(steps, tmp_path, 30))
    assert verdict.status == ng.PASS and verdict.reason == "every preset passed (a, b)" and len(verdict.ran) == 4


# -- the gate -----------------------------------------------------------------------------------

def test_nothing_to_judge_is_refused(repo):
    verdict = ng.gate(repo)
    assert verdict.status == ng.FAIL and "nothing to judge" in verdict.reason


def test_a_policy_that_does_not_give_the_rule_is_refused(repo, monkeypatch):
    with_policy(monkeypatch, None)
    verdict = ng.gate(repo, staged=True)
    assert verdict.status == ng.FAIL and "the policy does not give the rule" in verdict.reason


def test_a_change_outside_the_native_tree_is_not_judged(repo, monkeypatch):
    with_policy(monkeypatch, GOOD)
    monkeypatch.setattr(ng, "plan", lambda rule_: pytest.fail("nothing should be built"))
    (repo / "other.py").write_text("x = 9\n")
    git(repo, "add", "other.py")
    verdict = ng.gate(repo, staged=True)
    assert verdict.status == ng.SKIP and "touches nothing under native/" in verdict.reason


def test_git_that_cannot_say_what_changed_is_refused(tmp_path, monkeypatch):
    with_policy(monkeypatch, GOOD)
    verdict = ng.gate(tmp_path, staged=True)
    assert verdict.status == ng.FAIL and "git cannot say" in verdict.reason


def test_a_tree_git_cannot_give_is_refused(repo, monkeypatch):
    with_policy(monkeypatch, GOOD)
    (repo / "native" / "a.cpp").write_text("int z;\n")
    git(repo, "add", "native/a.cpp")
    monkeypatch.setattr(ng, "tree_of", lambda *a, **k: None)
    verdict = ng.gate(repo, staged=True)
    assert verdict.status == ng.FAIL and "cannot give the tree" in verdict.reason


def test_deleting_the_whole_native_tree_is_refused_not_waved_through(repo, monkeypatch):
    with_policy(monkeypatch, GOOD)
    git(repo, "rm", "-rq", "native")
    verdict = ng.gate(repo, staged=True)
    assert verdict.status == ng.FAIL and "is not in the tree" in verdict.reason


def plan_that_reads(expected):
    code = f"import sys; sys.exit(0 if open('a.cpp').read() == {expected!r} else 1)"
    return lambda rule_: [python_step(p, "test", code) for p in rule_.presets]


def test_the_gate_builds_the_staged_tree_and_passes(repo, monkeypatch):
    with_policy(monkeypatch, GOOD)
    monkeypatch.setattr(ng, "plan", plan_that_reads("int staged;\n"))
    (repo / "native" / "a.cpp").write_text("int staged;\n")
    git(repo, "add", "native/a.cpp")
    (repo / "native" / "a.cpp").write_text("int disk;\n")
    verdict = ng.gate(repo, staged=True)
    assert verdict.status == ng.PASS and [s.preset for s, _ in verdict.ran] == ["a", "b"]


def test_the_gate_refuses_when_a_preset_fails(repo, monkeypatch):
    with_policy(monkeypatch, GOOD)
    monkeypatch.setattr(ng, "plan", plan_that_reads("something else"))
    base = git(repo, "rev-parse", "HEAD")
    (repo / "native" / "a.cpp").write_text("int pushed;\n")
    tip = commit(repo)
    verdict = ng.gate(repo, revs=[tip, "^" + base])
    assert verdict.status == ng.FAIL and verdict.reason == "a: test failed"


def test_the_policy_timeout_reaches_every_step(repo, monkeypatch):
    with_policy(monkeypatch, {**GOOD, "step_timeout_s": 1})
    monkeypatch.setattr(ng, "plan", lambda rule_: [python_step("a", "test", "import time; time.sleep(30)")])
    (repo / "native" / "a.cpp").write_text("int t;\n")
    git(repo, "add", "native/a.cpp")
    verdict = ng.gate(repo, staged=True)
    assert verdict.status == ng.FAIL and "ran past 1 s" in verdict.ran[-1][1]


def test_render_shows_each_step_and_the_failing_output_only_on_failure():
    step = python_step("asan-ubsan", "test", "x")
    failed = ng.render(ng.Verdict(ng.FAIL, "asan-ubsan: test failed", [(step, "heap-buffer-overflow\n")]))
    assert failed[0] == "native guardrails: fail -- asan-ubsan: test failed"
    assert "asan-ubsan" in failed[1] and failed[-1] == "heap-buffer-overflow"
    passed = ng.render(ng.Verdict(ng.PASS, "ok", [(step, "noise")]))
    assert "noise" not in "\n".join(passed)


def test_main_exits_1_on_failure_and_0_otherwise(repo, monkeypatch, capsys):
    monkeypatch.setattr(ng, "gate", lambda root, staged, revs: ng.Verdict(ng.FAIL, "bad"))
    assert ng.main(["--root", str(repo), "--staged"]) == 1 and "bad" in capsys.readouterr().err
    monkeypatch.setattr(ng, "gate", lambda root, staged, revs: ng.Verdict(ng.SKIP, "nothing native"))
    assert ng.main(["--root", str(repo), "--commits", "HEAD"]) == 0 and "nothing native" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        ng.main(["--root", str(repo)])


# -- the pre-push hook --------------------------------------------------------------------------

def load_hook():
    spec = importlib.util.spec_from_file_location("pre_push_gate_n", REPO / "scripts" / "hooks" / "pre_push_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def hook_repo(repo):
    """The fixture repository with this checkout's gate module on its path, as the hook runs it."""
    target = repo / "backend" / "core" / "ouroboros" / "governance"
    target.mkdir(parents=True)
    (target / "native_gate.py").write_text("# present: the hook judges this checkout\n")
    return repo


def test_the_hook_waves_through_a_push_that_touches_nothing_native(repo, monkeypatch):
    hook = load_hook()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PYTHONPATH", str(REPO))
    base = git(hook_repo(repo), "rev-parse", "HEAD")
    (repo / "other.py").write_text("x = 4\n")
    tip = commit(repo)
    assert hook._native_gate(repo, "origin", [["refs/heads/x", tip, "refs/heads/x", base]]) == 0


def test_the_hook_refuses_a_native_push_that_does_not_build(repo, monkeypatch, capsys):
    """native/ here has no CMakePresets.json, so the real first step (cmake --preset) fails."""
    hook = load_hook()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PYTHONPATH", str(REPO))
    base = git(hook_repo(repo), "rev-parse", "HEAD")
    (repo / "native" / "a.cpp").write_text("int pushed;\n")
    tip = commit(repo)
    assert hook._native_gate(repo, "origin", [["refs/heads/x", tip, "refs/heads/x", base]]) == 1
    assert "native guardrails failed" in capsys.readouterr().err


def new_branch_push(repo, change, *, remote="origin"):
    """A first push of a branch: the remote has *base* only, and the ref update's remote sha is zero."""
    base = git(hook_repo(repo), "rev-parse", "HEAD")
    if remote:
        git(repo, "remote", "add", remote, str(repo))
        git(repo, "update-ref", f"refs/remotes/{remote}/main", base)
    else:
        git(repo, "update-ref", "refs/remotes/elsewhere/main", base)
    path, text = change
    (repo / path).write_text(text)
    return [["refs/heads/x", commit(repo), "refs/heads/x", "0" * 40]]


@pytest.mark.parametrize("remote", ["origin", None], ids=["named-remote", "bare-url"])
def test_a_new_branch_that_touches_nothing_native_is_waved_through(repo, monkeypatch, capfd, remote):
    hook = load_hook()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PYTHONPATH", str(REPO))
    updates = new_branch_push(repo, ("other.py", "x = 4\n"), remote=remote)
    assert hook._native_gate(repo, remote or "/some/bare/url", updates) == 0
    assert "touches nothing under native/" in capfd.readouterr().out


@pytest.mark.parametrize("remote", ["origin", None], ids=["named-remote", "bare-url"])
def test_a_new_branch_that_changes_native_is_judged(repo, monkeypatch, capfd, remote):
    """native/ here has no CMakePresets.json, so the real first step fails: the gate ran, not argparse."""
    hook = load_hook()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PYTHONPATH", str(REPO))
    updates = new_branch_push(repo, ("native/a.cpp", "int pushed;\n"), remote=remote)
    assert hook._native_gate(repo, remote or "/some/bare/url", updates) == 1
    err = capfd.readouterr().err
    assert "native guardrails failed" in err and "unrecognized arguments" not in err


def test_main_takes_rev_list_limits_after_commits_and_counts_only_what_they_select(repo, capsys):
    """The base commit changed native/; a limit that excludes it leaves nothing native to judge."""
    git(repo, "update-ref", "refs/remotes/origin/main", git(repo, "rev-parse", "HEAD"))
    (repo / "other.py").write_text("x = 5\n")
    tip = commit(repo)
    assert ng.main(["--root", str(repo), "--commits", tip, "--not", "--remotes=origin"]) == 0
    assert "touches nothing under native/" in capsys.readouterr().out


def test_commits_with_no_revisions_is_refused(repo, capsys):
    assert ng.main(["--root", str(repo), "--commits"]) == 1
    assert "nothing to judge" in capsys.readouterr().err


def test_a_checkout_without_the_gate_module_is_not_judged(tmp_path):
    assert load_hook()._native_gate(tmp_path, "origin", [["r", "1" * 40, "r", "0" * 40]]) == 0


# -- the real presets on a copy of native/ ------------------------------------------------------

NEEDS_TOOLS = pytest.mark.skipif(not all(shutil.which(t) for t in ("cmake", "ctest", "ninja")),
                                 reason="cmake, ctest and ninja are needed to build native/")

PLANTED = {
    "heap_overflow": "#include <vector>\nint main(int argc, char **) { std::vector<int> v(4); "
                     "int *p = v.data(); return p[3 + argc]; }\n",
    "data_race": "#include <thread>\nint g = 0;\nint main() { std::thread t([] { for (int i = 0; i < 100000; ++i) "
                 "++g; }); for (int i = 0; i < 100000; ++i) ++g; t.join(); return 0; }\n",
    "warning": "int main() { int unused = 0; return 0; }\n",
}


@pytest.fixture()
def native_copy(tmp_path):
    root = tmp_path / "n"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    shutil.copytree(REPO / "native", root / "native", ignore=shutil.ignore_patterns("build"))
    commit(root, "native as it is")
    return root


def plant(root, name):
    (root / "native" / "tests" / f"{name}.cpp").write_text(PLANTED[name])
    with (root / "native" / "tests" / "CMakeLists.txt").open("a") as fh:
        fh.write(f"add_executable({name} {name}.cpp)\njarvis_guardrails({name})\nadd_test(NAME {name} COMMAND {name})\n")
    git(root, "add", "-A")


def judge(root, monkeypatch, preset):
    with_policy(monkeypatch, {"source_dir": "native", "presets": [preset], "fuzz_seconds": 1, "step_timeout_s": 600})
    return ng.gate(root, staged=True)


@NEEDS_TOOLS
def test_the_real_native_tree_passes_under_the_sanitizers(native_copy, monkeypatch):
    (native_copy / "native" / "src" / "qos.cpp").write_text((REPO / "native/src/qos.cpp").read_text() + "\n")
    git(native_copy, "add", "-A")
    verdict = judge(native_copy, monkeypatch, "asan-ubsan")
    assert verdict.status == ng.PASS, "\n".join(ng.render(verdict))


@NEEDS_TOOLS
@pytest.mark.parametrize("planted, preset, stage, says", [
    ("heap_overflow", "asan-ubsan", "test", "AddressSanitizer"),
    ("data_race", "tsan", "test", "ThreadSanitizer: data race"),
    ("warning", "release", "build", "-Werror"),
])
def test_a_planted_defect_is_refused_by_the_preset_that_catches_it(native_copy, monkeypatch, planted, preset, stage,
                                                                   says):
    plant(native_copy, planted)
    verdict = judge(native_copy, monkeypatch, preset)
    assert verdict.status == ng.FAIL and verdict.reason == f"{preset}: {stage} failed"
    assert says in verdict.ran[-1][1]
