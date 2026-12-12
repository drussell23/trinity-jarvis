"""The policy the comparison engine and its sizer read is whole, what the engine switches off
is something no test uses, and every path the sizer's globs name is real."""
from __future__ import annotations

import subprocess
from importlib import metadata
from pathlib import Path

import pytest

from backend.core import policy_file

ROOT = Path(__file__).resolve().parents[1]
NUMBERS = ("min_lanes", "max_lanes", "look_every_s", "min_free_mem_mb", "max_pageins_per_s", "max_load_per_core",
           "file_cap_s", "test_timeout_s", "claim_poll_s", "cold_start_target_s")
#: What a test would write to use each plugin the policy may switch off.
USES = {"langsmith_plugin": r"langsmith", "hypothesispytest": r"^\s*(from|import)\s+hypothesis",
        "anyio": r"pytest\.mark\.anyio|anyio_backend",
        "pytest_cov": r"pytest_cov|mark\.no_cover\b|def test_\w+\([^)]*\bcov\b",
        "pytest_jsonreport": r"json_metadata|pytest_json",
        "metadata": r"pytest_metadata|def test_\w+\([^)]*\binclude_metadata\b"}


@pytest.fixture(scope="module")
def policy() -> dict:
    return policy_file.section("comparison")


def test_every_setting_is_there_and_is_a_positive_number(policy):
    for name in NUMBERS:
        assert isinstance(policy[name], (int, float)) and not isinstance(policy[name], bool) and policy[name] > 0, name
    assert set(policy) == {*NUMBERS, "thread_caps", "disabled_plugins"}


def test_the_bounds_are_in_order(policy):
    assert isinstance(policy["min_lanes"], int) and isinstance(policy["max_lanes"], int)
    assert 1 <= policy["min_lanes"] <= policy["max_lanes"]
    assert policy["test_timeout_s"] < policy["file_cap_s"]          # a test's own limit is reached before its file's


def test_each_thread_cap_is_a_positive_whole_number(policy):
    caps = policy["thread_caps"]
    assert caps and all(name.isupper() and name.endswith("_THREADS") for name in caps)
    assert all(isinstance(value, int) and not isinstance(value, bool) and value >= 1 for value in caps.values())


def test_the_marker_that_lifts_the_caps_is_registered():
    assert "\n    multithreaded:" in (ROOT / "pytest.ini").read_text()


def test_every_plugin_switched_off_is_installed_and_has_a_stated_use(policy):
    installed = {entry.name for entry in metadata.entry_points(group="pytest11")}
    for name in policy["disabled_plugins"]:
        assert name in USES, f"say in USES what a test would write to use {name}"
        assert name in installed, f"{name} is not an installed pytest plugin: the policy names something that is not there"
    assert len(set(policy["disabled_plugins"])) == len(policy["disabled_plugins"])


def test_no_test_uses_a_plugin_the_policy_switches_off(policy):
    for name in policy["disabled_plugins"]:
        found = subprocess.run(["git", "-C", str(ROOT), "grep", "-l", "-E", USES[name], "--", "tests/*.py", "conftest.py",
                                ":!tests/test_comparison_policy.py"], capture_output=True, text=True)
        assert found.returncode == 1 and not found.stdout, f"{name} is used by: {found.stdout[:400]}"


@pytest.mark.parametrize("needed", ["timeout", "asyncio"])
def test_a_plugin_the_suite_runs_on_is_never_switched_off(policy, needed):
    assert needed not in policy["disabled_plugins"]


# ------------------------------------------------------------------ the sizer's section
SIZING_NUMBERS = {"full_suite_fan_in_ratio": float,
                  "max_package_folder_files": int, "static_reach_depth": int, "reverse_index_max_age_commits": int,
                  "anchor_every_n_focused_merges": int, "canary_budget_s": (int, float)}


@pytest.fixture(scope="module")
def sizing() -> dict:
    return policy_file.section("cmp_sizing")


def test_the_sizing_section_is_whole(sizing):
    assert set(sizing) == {*SIZING_NUMBERS, "doc_only_globs", "always_full_globs"}
    for name, kind in SIZING_NUMBERS.items():
        assert isinstance(sizing[name], kind) and not isinstance(sizing[name], bool) and sizing[name] > 0, name
    assert 0 < sizing["full_suite_fan_in_ratio"] <= 1


def test_an_anchor_falls_due_before_the_index_is_refused(sizing):
    assert sizing["anchor_every_n_focused_merges"] < sizing["reverse_index_max_age_commits"]


def test_no_code_or_data_file_counts_as_a_doc(sizing):
    import fnmatch
    for sample in ("backend/core/x.py", "tests/test_x.py", "config/x.json", "scripts/x.sh", "native/src/x.cpp",
                   "backend/core/ouroboros/governance/brain_selection_policy.yaml", "requirements.txt"):
        assert not any(fnmatch.fnmatchcase(sample, glob) for glob in sizing["doc_only_globs"]), sample


def test_no_always_full_glob_takes_in_a_test_file(sizing):
    """A glob such as ``tests/*_guard.py`` (``*`` spans folders) also took in
    ``tests/ui/test_theme_guard.py``: an ordinary test file sent every change
    that touched it to the whole suite."""
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "tests"], capture_output=True, text=True,
                             check=True).stdout.split()
    import fnmatch
    tests = [p for p in tracked if p.rsplit("/", 1)[-1].startswith("test_") and p.endswith(".py")]
    for glob in sizing["always_full_globs"]:
        assert not [p for p in tests if fnmatch.fnmatchcase(p, glob)], glob


def test_every_always_full_glob_names_a_file_that_exists(sizing):
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True).stdout.split()
    import fnmatch
    for glob in sizing["always_full_globs"]:
        assert any(fnmatch.fnmatchcase(path, glob) for path in tracked), f"{glob} matches no tracked file"


# ------------------------------------------------------------------ carrying main results across merges
@pytest.fixture(scope="module")
def carrying() -> dict:
    return policy_file.section("cmp_cache")


def test_the_carrying_section_is_whole_and_in_bounds(carrying):
    assert set(carrying) == {"max_merge_hops", "audit_sample_ratio"}
    hops, ratio = carrying["max_merge_hops"], carrying["audit_sample_ratio"]
    assert isinstance(hops, int) and not isinstance(hops, bool) and hops >= 1
    assert isinstance(ratio, float) and 0 < ratio <= 1


def test_nothing_is_carried_past_the_age_the_sizer_still_trusts(carrying, sizing):
    assert carrying["max_merge_hops"] <= sizing["reverse_index_max_age_commits"]


def test_no_data_file_decides_full_by_name(sizing):
    """A data file reaches its tests through the ones measured opening it and the ones that load a
    module naming it (operator 2026-12-11), so listing one here would size it by hand."""
    import fnmatch
    for sample in ("backend/core/ouroboros/governance/protected_zones.yaml", "backend/core/x.json", "config/x.yaml"):
        assert not any(fnmatch.fnmatchcase(sample, glob) for glob in sizing["always_full_globs"]), sample


@pytest.mark.parametrize("gone", ["max_focused_packages", "package_depth"])
def test_a_change_is_never_sized_by_how_many_packages_it_spans(sizing, gone):
    assert gone not in sizing
