"""Documents, tests and JARVIS's own code land without a person; every guard, and the engine itself, does not
(operator, 2026-12-31: governance/self_landing.py)."""
from __future__ import annotations

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import main_promoter as mp
from backend.core.ouroboros.governance import proactive_mode as pm
from backend.core.ouroboros.governance import risk_tier_floor as rtf
from backend.core.ouroboros.governance import self_landing as sl

ORDINARY = ["docs/README.md", "docs/a/b/c.md", "reports/2026-12-31-x.md", "README.md", "backend/voice/README.md",
            "tests/test_a.py", "tests/core/test_b.py", "backend/core/a.py", "backend/vision/lean_loop.py", "unified_supervisor.py",
           "frontend/src/components/Orb.jsx", "scripts/run.sh"]
WAITS = ["backend/requirements.txt", "setup.py", "config/x.yaml", "backend/core/restart_landings.py", "backend/core/voice_gate.py",
         "backend/core/ouroboros/governance/risk_engine.py", "backend/core/ouroboros/battle_test/harness.py",
         "native/a.cpp", "JARVIS-Apple/a.swift", ".env", "backend/core/auth/login.py", "tests/conftest.py", "tests/core/conftest.py",
         "tests/core/helpers.py", "tests/core/baseline.json", "tests/security/test_a.py", "tests/core/test_safety_x.py",
         "tests/core/test_PRIVACY.py", "docs/security/plan.md", "CLAUDE.md", "docs/../backend/README.md", "/docs/a.md",
         "../docs/a.md", "backend/core/ouroboros/governance/protected_zones.yaml", ""]


@pytest.fixture
def at_rest(monkeypatch):
    """The policy's resting floor, and nobody at the dial."""
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", "approval_required")
    for name in ("JARVIS_PARANOIA_MODE", "JARVIS_AUTO_APPLY_QUIET_HOURS"):
        monkeypatch.delenv(name, raising=False)
    dial = pm.ProactiveModeController()
    monkeypatch.setattr(pm, "get_controller", lambda: dial)
    return dial


def floor(*files):
    return rtf.apply_floor_to_name("safe_auto", target_files=files)[0]


@pytest.mark.parametrize("name", ORDINARY)
def test_a_document_or_an_ordinary_test_is_shown_and_applied(at_rest, name):
    assert sl.lands_by_itself([name]) and floor(name) == "notify_apply"


@pytest.mark.parametrize("name", WAITS)
def test_anything_else_waits_for_a_person(at_rest, name):
    assert not sl.lands_by_itself([name]) and floor(name) == "approval_required"


def test_one_other_file_holds_the_whole_change(at_rest):
    assert floor("docs/README.md", "tests/test_a.py") == "notify_apply"
    assert floor("backend/core/a.py", "tests/core/test_a.py") == "notify_apply"
    assert floor("docs/README.md", "setup.py") == "approval_required"
    assert sl.needs_a_person(["docs/README.md", "setup.py"]) == ("setup.py",)


def test_more_files_than_the_risk_engine_allows_at_once_wait(at_rest):
    assert floor("backend/core/a.py", "backend/core/b.py", "backend/core/c.py") == "approval_required"


def test_a_change_whose_files_are_not_known_waits(at_rest):
    assert floor() == "approval_required" and not sl.lands_by_itself([])


@pytest.mark.parametrize("rung", ["approval_required", "explore", "watch"])
def test_a_rung_a_person_asked_for_is_not_eased(at_rest, rung):
    at_rest.request("cockpit-1", rung)
    assert floor("docs/README.md") == "approval_required"


def test_only_the_resting_floor_is_eased(at_rest, monkeypatch):
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", "blocked")
    assert floor("docs/README.md") == "blocked"
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", "safe_auto")
    assert floor("docs/README.md") == "safe_auto"


RULE = {"documents": ["docs/**"], "tests": ["tests/**"], "code": ["**/*.py"], "guard_words": ["x"]}


@pytest.mark.parametrize("raw", [None, {}, *({k: v for k, v in RULE.items() if k != gone} for gone in RULE),
                                 *({**RULE, key: bad} for key in RULE for bad in ([], "docs/**", [""], [3]))])
def test_a_rule_that_does_not_hold_eases_nothing(at_rest, monkeypatch, raw):
    monkeypatch.setattr(policy_file, "section", lambda name: {"by_itself": raw})
    assert sl.rule() is None and floor("docs/README.md") == "approval_required"


def test_a_dial_that_cannot_be_read_eases_nothing(at_rest, monkeypatch):
    def gone():
        raise RuntimeError("no dial")
    monkeypatch.setattr(pm, "get_controller", gone)
    assert floor("docs/README.md") == "approval_required"


# -- the landing asks again, of the change itself ---------------------------------------------------------------

def held(*changed, this_repo=True, stamped=False, deleted=()):
    found = mp._held_by_what_it_changes(changed, deleted, this_repo=this_repo, stamped=stamped)
    return found and found[0]


def test_the_landing_of_documents_tests_and_code_needs_nobody():
    assert held("docs/README.md") is None and held("tests/test_a.py", "reports/a.md") is None
    assert held("backend/core/a.py", "tests/core/test_a.py") is None


def test_a_deletion_is_seen_by_a_person():
    assert held("backend/core/a.py", deleted=["backend/core/a.py"]) == "needs_human_review"
    assert held("backend/core/a.py", deleted=["backend/core/a.py"], stamped=True) is None


def test_code_is_what_is_neither_a_test_nor_a_document():
    assert sl.changes_code(["docs/a.md", "backend/core/a.py"])
    assert not sl.changes_code(["docs/a.md", "tests/core/test_a.py", "tests/conftest.py"])


def test_a_file_carried_along_holds_the_landing():
    assert held("docs/README.md", "setup.py") == "needs_human_review"
    assert held("tests/test_a.py", "tests/conftest.py") == "needs_human_review"
    assert held("tests/security/test_a.py") == "needs_human_review"


def test_the_operators_stamp_lands_it():
    assert held("backend/core/voice_gate.py", stamped=True) is None and held("tests/conftest.py", stamped=True) is None


def test_a_sibling_repository_lands_nothing_by_itself():
    assert held("docs/README.md", this_repo=False) == "needs_human_review"
    assert held("tests/test_a.py", this_repo=False) == "needs_human_review"


def test_the_gate_asks_about_every_file_the_candidate_writes():
    import inspect
    from backend.core.ouroboros.governance.phase_runners import gate_runner
    src = inspect.getsource(gate_runner)
    assert "target_files=[*ctx.effective_targets(), *_inspected_paths]" in src


def test_a_protected_zone_stands_over_the_rule(at_rest, monkeypatch):
    from backend.core.ouroboros.governance import protected_zones as zones
    monkeypatch.setattr(zones, "zone_of_name", lambda name: object() if name == "docs/held.md" else None)
    assert floor("docs/README.md") == "notify_apply" and floor("docs/held.md") == "approval_required"


def test_the_inline_gate_asks_about_the_declared_and_the_written_files():
    from pathlib import Path
    from backend.core.ouroboros.governance import orchestrator
    src = Path(orchestrator.__file__).read_text(encoding="utf-8")
    asked = src[src.index("_cur_name = risk_tier.name.lower()"):src.index("[Orchestrator] GATE: MIN_RISK_TIER floor")]
    assert "_target_files = ctx.effective_targets()" in asked and "target_files=_target_files" in asked


def test_a_rename_is_a_deletion_and_both_names_are_asked_about(tmp_path):
    import asyncio
    import subprocess

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=tmp_path,
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    (tmp_path / "old.py").write_text("X = 1\n" * 20)
    git("add", "old.py")
    git("commit", "-qm", "one")
    git("mv", "old.py", "new.py")
    git("commit", "-qm", "two")
    changed, deleted = asyncio.run(mp._changed_files(tmp_path, "HEAD~1", "HEAD"))
    assert sorted(changed) == ["new.py", "old.py"] and deleted == ["old.py"]
    with pytest.raises(RuntimeError):
        asyncio.run(mp._changed_files(tmp_path, "nothing", "HEAD"))
