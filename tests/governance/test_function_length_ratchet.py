"""engineering.max_function_lines: no function over the limit; the baseline only goes down.

The first test is the gate: it fails the change that adds a function over the
limit, grows one the baseline names, or leaves the baseline looser than the code.
"""
import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import function_length as fl

REPO = Path(__file__).resolve().parents[2]


def test_this_repository_keeps_the_rule():
    reading = fl.check_repo(REPO, allow_full_scan=True)
    assert reading.ok, "\n" + "\n".join(fl.render(reading, cap=40))


# ------------------------------------------------------------------ counting

def body(n, *, doc=False, comments=0, blanks=0, indent="    "):
    lines = [f'{indent}"""doc\n{indent}more doc"""'] if doc else []
    lines += [f"{indent}x{i} = {i}" for i in range(n)]
    lines += [f"{indent}# note {i}" for i in range(comments)] + [""] * blanks
    return "\n".join(lines)


def length(source, name="f"):
    return fl.measure("m.py", source)[f"m.py::{name}"]


def test_only_executable_lines_are_counted():
    assert length(f"def f(\n    a,\n    b,\n):\n{body(5, doc=True, comments=3, blanks=4)}\n") == 5
    assert length("@dec\n@dec2(1,\n     2)\ndef f():\n    return 1\n") == 1
    assert length("def f():\n    '''only a docstring'''\n") == 0
    assert length("def f():\n    x = [\n        1,\n\n        # c\n        2,\n    ]\n") == 4   # the blank and comment inside are not


def test_a_string_that_is_not_the_docstring_counts():
    assert length("def f():\n    x = 1\n    '''not a docstring'''\n") == 2


def test_a_nested_function_counts_toward_its_outer_one_and_is_named():
    got = fl.measure("m.py", "class C:\n    def f(self):\n        def g():\n            return 1\n        return g\n")
    assert got == {"m.py::C.f": 3, "m.py::C.f.g": 1}


def test_functions_inside_control_flow_and_async_ones_are_found():
    src = "if X:\n    def f():\n        return 1\nelse:\n    def f():\n        return 2\n        pass\nasync def h():\n    await x\n"
    assert fl.measure("m.py", src) == {"m.py::f": 1, "m.py::f#2": 2, "m.py::h": 1}


def test_decorator_lines_inside_a_function_count_toward_it():
    src = "def f():\n    @dec\n    @dec2\n    def g():\n        return 1\n    return g\n"
    assert fl.measure("m.py", src) == {"m.py::f": 5, "m.py::f.g": 1}


def test_a_name_defined_three_times_gets_three_keys():
    src = "".join(f"if X{i}:\n    def f():\n" + "        pass\n" * i for i in range(1, 4))
    assert fl.measure("m.py", src) == {"m.py::f": 1, "m.py::f#2": 2, "m.py::f#3": 3}


def test_a_file_that_does_not_parse_raises():
    with pytest.raises(SyntaxError):
        fl.measure("m.py", "def f(:\n")


# ------------------------------------------------------------------ the policy

@pytest.fixture
def policy(monkeypatch):
    from backend.core import policy_file
    given = {"engineering": {"max_function_lines": 3, "function_length": {"exclude": ["vendor/"], "full_scan_workers": 2}}}
    monkeypatch.setattr(policy_file, "section", lambda name: dict(given.get(name) or {}))
    return given


def test_the_rule_is_read_from_the_policy(policy):
    assert fl.rule() == fl.Rule(3, ("vendor/",), 2)
    assert fl.rule().covers("a/b.py") and not fl.rule().covers("vendor/x.py") and not fl.rule().covers("a.txt")


@pytest.mark.parametrize("limit", [None, 0, -1, True, "30", 2.5])
def test_a_limit_that_is_not_a_positive_whole_number_is_refused(policy, limit):
    policy["engineering"]["max_function_lines"] = limit
    with pytest.raises(ValueError):
        fl.rule()


@pytest.mark.parametrize("workers", [None, 0, True, "4", 1.5])
def test_full_scan_workers_must_be_a_positive_whole_number(policy, workers):
    policy["engineering"]["function_length"]["full_scan_workers"] = workers
    with pytest.raises(ValueError):
        fl.rule()


@pytest.mark.parametrize("exclude", [None, "vendor/", [1], {"a": 1}])
def test_an_exclude_that_is_not_a_list_of_prefixes_is_refused(policy, exclude):
    policy["engineering"]["function_length"]["exclude"] = exclude
    with pytest.raises(ValueError):
        fl.rule()


def test_the_shipped_policy_gives_the_operators_limit():
    assert fl.rule().limit == 30


# ------------------------------------------------------------------ judging

def test_a_full_scan_in_workers_gives_what_one_process_gives(repo):
    (repo / "bad.py").write_text("def f(:\n")
    paths = ["a.py", "b.py", "bad.py", "gone.py", "vendor/v.py"]
    alone = list(fl.measure_all(repo, paths, 1))
    assert list(fl.measure_all(repo, paths, 3)) == alone
    assert alone[2][1] is None and alone[2][2].startswith("SyntaxError") and alone[3] == ("gone.py", {}, "")


def test_the_first_baseline_refuses_a_file_it_cannot_measure(repo):
    (repo / "bad.py").write_text("def f(:\n")
    with pytest.raises(ValueError, match="bad.py"):
        fl.record_all(repo, fl.rule())


def test_only_a_full_scan_uses_workers(repo, monkeypatch):
    seen = []
    real = fl.measure_all
    monkeypatch.setattr(fl, "measure_all", lambda root, paths, workers: seen.append(workers) or real(root, paths, workers))
    (repo / "c.py").write_text(fn("fresh", 1))
    fl.check_repo(repo, allow_full_scan=False)
    fl.check(repo, fl.Baseline.load(fl.baseline_path(repo)), fl.rule(), None)
    assert seen == [1, 2]


def test_a_full_scan_of_many_files_runs_in_the_pool_and_one_file_or_worker_runs_here(repo, monkeypatch):
    import concurrent.futures as cf
    pools = []
    class Pool:
        def __init__(self, max_workers):
            pools.append(max_workers)
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def map(self, f, jobs, chunksize):
            return map(f, jobs)
    monkeypatch.setattr(cf, "ProcessPoolExecutor", Pool)
    list(fl.measure_all(repo, ["a.py"], 3))
    list(fl.measure_all(repo, ["a.py", "b.py"], 1))
    assert pools == []
    assert list(fl.measure_all(repo, ["a.py", "b.py"], 3)) == list(fl.measure_all(repo, ["a.py", "b.py"], 1))
    assert pools == [3]


def test_the_first_baseline_leaves_out_a_function_exactly_at_the_limit(repo):
    (repo / "c.py").write_text(fn("at", 3) + fn("over", 4))
    got = fl.record_all(repo, fl.rule()).functions
    assert got["c.py::over"] == 4 and "c.py::at" not in got


def test_when_git_cannot_say_what_changed_the_answer_is_unknown_not_nothing(repo, monkeypatch):
    real = fl._git
    for failing in ("diff", "ls-files"):
        monkeypatch.setattr(fl, "_git", lambda root, *args, f=failing: None if args[0] == f else real(root, *args))
        assert fl.changed_files(repo, str(fl.baseline_path(repo).relative_to(repo))) is None
        with pytest.raises(fl.FullScanRefused):
            fl.check_repo(repo, allow_full_scan=False)


RULE = fl.Rule(3)


def judged(now, allowed, path="m.py"):
    out = fl.Reading()
    fl.judge_file(path, {f"{path}::{k}": v for k, v in now.items()},
                  fl.Baseline(3, {f"{path}::{k}": v for k, v in allowed.items()}), 3, out)
    return out


def test_new_grown_and_loose_are_each_found():
    out = judged({"ok": 3, "new": 4, "same": 9, "grown": 8, "shrunk": 5}, {"same": 9, "grown": 7, "shrunk": 6, "gone": 12})
    assert out.new == {"m.py::new": 4}
    assert out.grew == {"m.py::grown": (7, 8)}
    assert out.loose == {"m.py::shrunk": (6, 5), "m.py::gone": (12, None)}


def test_the_limit_itself_is_allowed():
    assert judged({"f": 3}, {}).ok and not judged({"f": 4}, {}).ok


def test_another_files_entries_are_not_this_files():
    out = fl.Reading()
    fl.judge_file("m.py", {}, fl.Baseline(3, {"m.py.bak::f": 9, "other.py::f": 9}), 3, out)
    assert out.ok


# ------------------------------------------------------------------ a real repository

def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


def fn(name, n):
    return f"def {name}():\n" + body(n) + "\n"


@pytest.fixture
def repo(tmp_path, policy):
    root = tmp_path / "r"
    (root / "backend/core/ouroboros/governance").mkdir(parents=True)
    git(root, "init", "-q")
    (root / "a.py").write_text(fn("small", 2) + fn("big", 9))
    (root / "b.py").write_text(fn("other", 7))
    (root / "vendor").mkdir()
    (root / "vendor/v.py").write_text(fn("huge", 50))
    base = fl.record_all(root, fl.rule())
    base.save(fl.baseline_path(root))
    git(root, "add", "-A")
    git(root, "commit", "-qm", "baseline")
    return root


def test_the_first_baseline_names_only_what_is_over_the_limit_outside_excluded_paths(repo):
    assert fl.Baseline.load(fl.baseline_path(repo)).functions == {"a.py::big": 9, "b.py::other": 7}


def test_a_clean_tree_checks_nothing_and_passes(repo):
    reading = fl.check_repo(repo, allow_full_scan=False)
    assert reading.ok and reading.scanned == 0 and not reading.full_scan


def test_only_changed_and_new_files_are_read(repo):
    (repo / "a.py").write_text(fn("small", 2) + fn("big", 9) + "\n")
    (repo / "c.py").write_text(fn("fresh", 1))
    (repo / "notes.txt").write_text("x")
    reading = fl.check_repo(repo, allow_full_scan=False)
    assert sorted(reading.measured) == ["a.py", "c.py"] and reading.ok


def test_a_new_function_over_the_limit_fails_in_a_new_or_a_changed_file(repo):
    (repo / "c.py").write_text(fn("fresh", 4))
    (repo / "b.py").write_text(fn("other", 7) + fn("added", 5))
    reading = fl.check_repo(repo, allow_full_scan=False)
    assert reading.new == {"c.py::fresh": 4, "b.py::added": 5} and not reading.ok


def test_growth_fails_and_a_committed_change_is_still_checked(repo):
    (repo / "a.py").write_text(fn("small", 2) + fn("big", 10))
    git(repo, "commit", "-qam", "grow it")
    assert fl.check_repo(repo, allow_full_scan=False).grew == {"a.py::big": (9, 10)}


def test_a_function_renamed_while_over_the_limit_is_new(repo):
    (repo / "a.py").write_text(fn("small", 2) + fn("bigger", 9))
    reading = fl.check_repo(repo, allow_full_scan=False)
    assert reading.new == {"a.py::bigger": 9} and reading.loose == {"a.py::big": (9, None)}


def test_shrinking_leaves_the_baseline_loose_until_it_is_tightened(repo):
    (repo / "a.py").write_text(fn("small", 2) + fn("big", 6))
    (repo / "b.py").write_text(fn("other", 3))
    reading = fl.check_repo(repo, allow_full_scan=False)
    assert reading.loose == {"a.py::big": (9, 6), "b.py::other": (7, 3)} and not reading.ok
    base = fl.Baseline.load(fl.baseline_path(repo))
    assert fl.tighten(base, reading) == 2 and base.functions == {"a.py::big": 6}
    base.save(fl.baseline_path(repo))
    assert fl.check_repo(repo, allow_full_scan=False).ok


def test_a_deleted_file_leaves_its_entries_loose(repo):
    os.remove(repo / "b.py")
    assert fl.check_repo(repo, allow_full_scan=False).loose == {"b.py::other": (7, None)}


def test_tightening_is_refused_while_anything_is_new_grown_or_unreadable(repo):
    base = fl.Baseline(3, {"a.py::big": 9})
    for bad in (fl.Reading(new={"x": 4}), fl.Reading(grew={"x": (4, 5)}), fl.Reading(unreadable={"x": "y"})):
        bad.loose["a.py::big"] = (9, 5)
        with pytest.raises(ValueError):
            fl.tighten(base, bad)
    assert base.functions == {"a.py::big": 9}


def test_a_file_that_does_not_parse_fails_the_check(repo):
    (repo / "a.py").write_text("def f(:\n")
    reading = fl.check_repo(repo, allow_full_scan=False)
    assert "a.py" in reading.unreadable and not reading.ok


def test_a_baseline_recorded_at_another_limit_fails_closed(repo, policy):
    policy["engineering"]["max_function_lines"] = 4
    reading = fl.check_repo(repo, allow_full_scan=True)
    assert "<baseline>" in reading.unreadable and not reading.ok


def test_a_baseline_never_committed_means_a_full_scan_or_a_refusal(tmp_path, policy):
    root = tmp_path / "fresh"
    (root / "backend/core/ouroboros/governance").mkdir(parents=True)
    git(root, "init", "-q")
    (root / "a.py").write_text(fn("big", 9))
    git(root, "add", "a.py")
    git(root, "commit", "-qm", "code only")
    (root / "c.py").write_text(fn("fresh", 4))
    fl.Baseline(3, {"a.py::big": 9}).save(fl.baseline_path(root))
    with pytest.raises(fl.FullScanRefused):
        fl.check_repo(root, allow_full_scan=False)
    reading = fl.check_repo(root, allow_full_scan=True)
    assert reading.full_scan and reading.new == {"c.py::fresh": 4} and sorted(reading.measured) == ["a.py", "c.py"]


def test_a_clone_cut_before_the_baselines_last_change_means_a_full_scan(repo, tmp_path):
    """GitHub checks out one commit. Git shows it as the baseline's own last change, so "changed
    since" was nothing and the rule passed without reading a file (2027-01-01)."""
    (repo / "later.py").write_text(fn("fresh", 4))
    git(repo, "add", "later.py")
    git(repo, "commit", "-qm", "over the limit, baseline untouched")
    cut = tmp_path / "cut"
    git(tmp_path, "clone", "-q", "--depth=1", repo.as_uri(), str(cut))
    reading = fl.check_repo(cut, allow_full_scan=True)
    assert reading.full_scan and reading.new == {"later.py::fresh": 4} and not reading.ok
    with pytest.raises(fl.FullScanRefused):
        fl.check_repo(cut, allow_full_scan=False)


def test_a_clone_cut_further_back_still_reads_only_what_changed(repo, tmp_path):
    (repo / "later.py").write_text(fn("fresh", 4))
    path = fl.baseline_path(repo)
    path.write_text(path.read_text() + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "the baseline's last change")
    cut = tmp_path / "cut"
    git(tmp_path, "clone", "-q", "--depth=2", repo.as_uri(), str(cut))
    (cut / "new.py").write_text(fn("new", 4))
    assert fl.changed_files(cut, str(fl.baseline_path(cut).relative_to(cut))) == ["new.py"]


def test_without_git_nothing_can_be_listed_and_the_check_fails(repo):
    import shutil
    shutil.rmtree(repo / ".git")
    reading = fl.check_repo(repo, allow_full_scan=True)
    assert "<files>" in reading.unreadable and not reading.ok and reading.scanned == 0
    with pytest.raises(ValueError):
        fl.record_all(repo, fl.rule())


def test_a_missing_or_foreign_baseline_fails_closed(tmp_path):
    with pytest.raises(FileNotFoundError):
        fl.Baseline.load(tmp_path / "none.json")
    (tmp_path / "b.json").write_text(json.dumps({"schema": "other", "functions": {}}))
    with pytest.raises(ValueError):
        fl.Baseline.load(tmp_path / "b.json")


def test_the_baseline_is_one_entry_per_line_in_a_stable_order(tmp_path):
    fl.Baseline(3, {"z.py::f": 4, "a.py::g": 5}).save(tmp_path / "b.json")
    text = (tmp_path / "b.json").read_text()
    assert text.index("a.py::g") < text.index("z.py::f")
    assert any(line.startswith('"a.py::g": 5') for line in text.splitlines())


def test_the_command_line_tightens_and_refuses_to_re_record(repo, capsys):
    (repo / "a.py").write_text(fn("small", 2) + fn("big", 5))
    assert fl.main(["--root", str(repo)]) == 1
    assert fl.main(["--root", str(repo), "--tighten"]) == 0
    assert fl.Baseline.load(fl.baseline_path(repo)).functions == {"a.py::big": 5, "b.py::other": 7}
    assert fl.main(["--root", str(repo)]) == 0
    assert fl.main(["--root", str(repo), "--record-all"]) == 1
    assert "only ever tightened" in capsys.readouterr().out


def test_the_command_line_will_not_tighten_past_a_regression(repo):
    (repo / "a.py").write_text(fn("small", 2) + fn("big", 5) + fn("new", 4))
    assert fl.main(["--root", str(repo), "--tighten"]) == 1
    assert fl.Baseline.load(fl.baseline_path(repo)).functions["a.py::big"] == 9


def test_render_names_each_kind_and_caps_the_list():
    reading = fl.Reading(new={f"m.py::f{i}": 40 for i in range(5)}, loose={"m.py::g": (9, None)}, scanned=2)
    text = "\n".join(fl.render(reading, cap=2))
    assert "over the limit and not in the baseline: 5" in text and "... and 3 more" in text
    assert "m.py::g: 9 -> gone" in text and text.endswith("2 file(s) checked (files changed since the baseline); FAILED")
    assert fl.render(fl.Reading(full_scan=True), cap=2) == ["0 file(s) checked (every file); OK"]


def test_the_check_runs_off_the_event_loop_and_refuses_a_full_scan_by_default(repo, monkeypatch):
    import threading
    seen = []
    real = fl.check_repo
    monkeypatch.setattr(fl, "check_repo", lambda root, **kw: seen.append((threading.current_thread().name, kw)) or real(root, **kw))
    async def go():
        return await fl.check_async(repo)
    assert asyncio.run(go()).ok
    assert seen[0][0] != threading.main_thread().name and seen[0][1] == {"allow_full_scan": False}


# ------------------------------------------------------------------ the verb and the watchdog

def test_the_verb_and_the_watchdog_are_mounted():
    from backend.core.ouroboros.battle_test import repl_dispatch_registry as registry
    from backend.core.ouroboros.governance import audit_ratchet
    registry.prime_registry()
    assert "funclen" in registry._VERB_TO_DISPATCHER
    assert "funclen" in [r.instrument.name for r in audit_ratchet.registered_ratchets()]


def test_the_verb_reports_a_check_and_never_raises(repo, monkeypatch):
    from backend.core.ouroboros.governance import funclen_repl as verb
    monkeypatch.setenv("JARVIS_PROJECT_ROOT", str(repo))
    run = lambda line: asyncio.run(verb.dispatch_funclen_command(line))
    assert run("/funclen check").ok and "OK" in run("/funclen check").text
    (repo / "c.py").write_text(fn("fresh", 4))
    bad = run("/funclen check")
    assert not bad.ok and "c.py::fresh: 4 lines" in bad.text
    assert "engineering.max_function_lines" in run("/funclen help").text
    assert run("/funclen nonsense").matched is False
    os.remove(fl.baseline_path(repo))
    assert run("/funclen check").text.startswith("check unavailable:")


def test_the_verb_never_runs_a_full_scan(repo, monkeypatch):
    from backend.core.ouroboros.governance import funclen_repl as verb
    monkeypatch.setenv("JARVIS_PROJECT_ROOT", str(repo))
    monkeypatch.setattr(fl, "changed_files", lambda root, baseline: None)
    got = asyncio.run(verb.dispatch_funclen_command("/funclen check"))
    assert not got.ok and got.text.startswith("check unavailable: FullScanRefused")


def test_the_watchdog_counts_new_and_grown_functions_only():
    from backend.core.ouroboros.governance import funclen_repl as verb
    reading = fl.Reading(new={"b::x": 4, "a::y": 5}, grew={"c::z": (4, 5)}, loose={"d::w": (9, 3)})
    assert verb._findings(reading) == {"new": ("a::y", "b::x"), "grew": ("c::z",)}


def test_the_files_that_enforce_the_rule_cannot_be_edited_by_o_plus_v():
    from backend.core.ouroboros.governance.tool_executor import _PROTECTED_PATH_SUBSTRINGS
    from backend.core.ouroboros.governance.path_protection import first_match
    for path in ("backend/core/ouroboros/governance/function_length.py",
                 "backend/core/ouroboros/governance/function_length_baseline.json",
                 "backend/core/ouroboros/governance/funclen_repl.py"):
        assert first_match(path, _PROTECTED_PATH_SUBSTRINGS)
