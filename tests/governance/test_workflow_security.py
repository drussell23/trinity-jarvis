"""Every GitHub workflow meets ``ci.workflow_governance``; what already broke a rule only improves.

2026-12-12 audit of the private repository: a ``pull_request_target`` job with a
write token, 203 actions on movable tags, 13 files with no ``permissions``, a
secret kept for five bots that never ran, two jobs past 40,000 runs, a schedule
queued 24 hours at a time on a runner nobody registered.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import function_length as fl
from backend.core.ouroboros.governance import workflow_governance as wg

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40


@pytest.fixture(scope="module")
def rules() -> wg.Rules:
    return wg.rules()


def counts(text: str, rules: wg.Rules) -> dict:
    return {k.split("::", 1)[1]: v for k, v in wg.measure("w.yml", text, rules).items()}


CLEAN = f"""
on:
  pull_request: {{}}
permissions: {{}}
concurrency: {{group: x, cancel-in-progress: true}}
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@{SHA}
      - uses: ./.github/actions/local
"""


def test_the_repositorys_workflows_meet_the_rules_or_their_baseline(rules) -> None:
    reading = wg.check(ROOT, rules, wg.load_baseline(wg.baseline_path(ROOT)))
    assert reading.ok, "\n".join(fl.render(reading, 50))


def test_a_clean_workflow_breaks_nothing(rules) -> None:
    assert counts(CLEAN, rules) == {}


@pytest.mark.parametrize("edit, rule", [
    (("pull_request: {}", "pull_request_target: {}"), "forbidden_trigger"),
    (("permissions: {}", "permissions: write-all"), "top_permissions"),
    (("permissions: {}\n", ""), "top_permissions"),
    ((f"actions/checkout@{SHA}", "actions/checkout@v4"), "unpinned_action"),
    (("ubuntu-latest", "[self-hosted, macOS]"), "self_hosted"),
    (("    timeout-minutes: 30\n", ""), "job_timeout"),
    (("timeout-minutes: 30", "timeout-minutes: 100000"), "job_timeout"),
    (("concurrency: {group: x, cancel-in-progress: true}\n", ""), "concurrency"),
    (("    timeout-minutes: 30\n", "    timeout-minutes: 30\n    env:\n      K: ${{ secrets.ANTHROPIC_API_KEY }}\n"),
     "retired_secret"),
    (("    timeout-minutes: 30\n", "    timeout-minutes: 30\n    env: {MODEL: claude-sonnet-4-20250514}\n"), "model_id"),
])
def test_each_rule_finds_its_break(rules, edit, rule) -> None:
    old, new = edit
    assert old in CLEAN
    assert counts(CLEAN.replace(old, new), rules).get(rule, 0) >= 1


def test_a_schedule_more_often_than_the_floor_is_a_storm(rules) -> None:
    often = CLEAN.replace("  pull_request: {}", "  schedule:\n    - cron: '*/15 8-23 * * *'")
    assert counts(often, rules).get("cron_floor") == 1
    daily = CLEAN.replace("  pull_request: {}", "  schedule:\n    - cron: '0 6 * * 1'")
    assert "cron_floor" not in counts(daily, rules)


@pytest.mark.parametrize("cron, minutes", [("*/15 * * * *", 15), ("0 * * * *", 60), ("0,30 * * * *", 30),
                                           ("0 */6 * * *", 360), ("0 9 * * *", 1440), ("* * * * *", 1)])
def test_a_crons_shortest_gap(cron, minutes) -> None:
    assert wg.cron_minutes(cron) == minutes


def test_a_job_that_writes_on_a_bots_event_carries_the_guard(rules) -> None:
    writes = CLEAN.replace("    timeout-minutes: 30\n", "    timeout-minutes: 30\n    permissions: {pull-requests: write}\n")
    assert counts(writes, rules).get("bot_guard") == 1
    guarded = writes.replace("    runs-on:", f"    if: ${{{{ {rules.bot_guard} }}}}\n    runs-on:")
    assert "bot_guard" not in counts(guarded, rules)


def test_a_reusable_workflow_call_is_pinned_and_needs_no_timeout(rules) -> None:
    call = CLEAN.replace("jobs:\n", f"jobs:\n  called:\n    uses: org/repo/.github/workflows/x.yml@{SHA}\n")
    assert counts(call, rules) == {}


def test_a_stray_copy_beside_the_workflows_is_found(tmp_path, rules) -> None:
    folder = tmp_path / rules.workflows_dir
    folder.mkdir(parents=True)
    (folder / "ok.yml").write_text(CLEAN)
    (folder / "old.yml.bak").write_text(CLEAN)
    found = wg.measure_repo(tmp_path, rules)
    assert found[f"{rules.workflows_dir}/old.yml.bak"] == {f"{rules.workflows_dir}/old.yml.bak::stray_file": 1}
    assert found[f"{rules.workflows_dir}/ok.yml"] == {}


def test_a_new_or_grown_break_fails_and_a_fixed_one_must_be_tightened(tmp_path, rules) -> None:
    folder = tmp_path / rules.workflows_dir
    folder.mkdir(parents=True)
    path = f"{rules.workflows_dir}/w.yml"
    (folder / "w.yml").write_text(CLEAN.replace(f"actions/checkout@{SHA}", "actions/checkout@v4"))
    base = fl.Baseline(0, {})
    assert wg.check(tmp_path, rules, base).new == {f"{path}::unpinned_action": 1}
    base = fl.Baseline(0, {f"{path}::unpinned_action": 1})
    assert wg.check(tmp_path, rules, base).ok
    (folder / "w.yml").write_text(CLEAN)                                  # fixed
    reading = wg.check(tmp_path, rules, base)
    assert reading.loose == {f"{path}::unpinned_action": (1, None)}
    fl.tighten(base, reading)
    assert base.functions == {} and wg.check(tmp_path, rules, base).ok


def test_a_file_yaml_cannot_read_is_never_passed(rules) -> None:
    assert counts("on: [push\n", rules) == {"unreadable": 1}


def test_model_names_come_from_the_policys_catalogue() -> None:
    providers = {"a": {"models": {"acme-big-1": {}, "acme-small-2": {}}}, "b": {"models": {"solo": {}}}}
    assert wg.model_id_prefixes(providers) == ("acme-", "solo")


def test_a_policy_without_the_section_refuses(monkeypatch) -> None:
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    with pytest.raises(ValueError, match="ci.workflow_governance"):
        wg.rules()


def test_a_policy_value_of_the_wrong_kind_refuses(monkeypatch) -> None:
    from backend.core import policy_file
    real = policy_file.section

    def bent(name):
        got = real(name)
        if name == "ci":
            got["workflow_governance"] = {**got["workflow_governance"], "timeout_minutes_ceiling": "lots"}
        return got
    monkeypatch.setattr(policy_file, "section", bent)
    with pytest.raises(ValueError, match="timeout_minutes_ceiling"):
        wg.rules()
