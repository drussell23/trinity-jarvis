"""Dependency manifests are held for a person (autonomy stage 1, 2026-12-07).

The risk engine's Rule 5 (``dependency_change`` -> APPROVAL_REQUIRED,
requires_human) never fired: the orchestrator's profile hardcoded
``is_dependency_change=False``, so an upgrade proposed by the runtime-health
audit would reach GATE with no floor at all. The profile now asks the
policy's ``dependency_manifests``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.core.ouroboros.governance import dependency_file_gate as gate
from backend.core.ouroboros.governance import orchestrator as orch


@pytest.mark.parametrize("path", ["requirements.txt", "backend/requirements-governance.txt", "pyproject.toml",
                                  "a/b/Cargo.lock", "ui/package.json", "Package.swift", "dev-requirements.txt",
                                  "C:\\repo\\setup.cfg", "setup.py", "uv.lock", "poetry.lock", "ios/Package.resolved",
                                  "native/CMakeLists.txt", "Pyproject.TOML"])
def test_a_manifest_is_recognised(path):
    assert gate.is_dependency_manifest(path)


@pytest.mark.parametrize("path", ["", "backend/core/setup_wizard.py", "docs/requirements.md", "package.py"])
def test_ordinary_files_are_not(path):
    assert not gate.is_dependency_manifest(path)


def test_without_the_policy_list_requirements_still_count(monkeypatch):
    monkeypatch.setattr(gate, "_manifest_names", lambda: ())
    assert gate.is_dependency_manifest("requirements.txt")
    assert not gate.is_dependency_manifest("pyproject.toml")


def test_the_profile_marks_a_manifest_change():
    assert orch._touches_dependency_manifest([Path("x.py"), Path("requirements.txt")])
    assert not orch._touches_dependency_manifest([Path("x.py")])


def test_an_unanswerable_check_holds_for_review(monkeypatch):
    def _boom(_p):
        raise RuntimeError("policy gone")
    monkeypatch.setattr(gate, "is_dependency_manifest", _boom)
    assert orch._touches_dependency_manifest([Path("x.py")])


def test_rule_5_holds_a_manifest_change_for_a_person():
    from backend.core.ouroboros.governance.risk_engine import (
        ChangeType, OperationProfile, RiskEngine, RiskTier,
    )
    paths = [Path("requirements.txt")]
    profile = OperationProfile(files_affected=paths, change_type=ChangeType.MODIFY, blast_radius=1,
                               crosses_repo_boundary=False, touches_security_surface=False,
                               touches_supervisor=False, test_scope_confidence=0.8,
                               is_dependency_change=orch._touches_dependency_manifest(paths),
                               is_core_orchestration_path=False)
    verdict = RiskEngine().classify(profile)
    assert verdict.tier is RiskTier.APPROVAL_REQUIRED and verdict.reason_code == "dependency_change"
    assert verdict.requires_human


def test_the_production_profile_asks_the_policy():
    from tests.source_probe import code_of
    code = code_of(orch.GovernedOrchestrator._build_profile)
    assert "is_dependency_change=False" not in code
    assert "_touches_dependency_manifest" in code


def test_a_symlink_to_a_manifest_is_one(tmp_path):
    (tmp_path / "requirements.txt").write_text("x==1\n")
    (tmp_path / "deps.txt").symlink_to(tmp_path / "requirements.txt")
    assert gate.is_dependency_manifest("deps.txt", str(tmp_path))
    assert not gate.is_dependency_manifest("deps.txt")                 # no root: only its own name
    assert orch._touches_dependency_manifest([Path("deps.txt")], tmp_path)


def test_the_profile_resolves_under_the_project_root():
    from tests.source_probe import code_of
    assert "project_root" in code_of(orch.GovernedOrchestrator._build_profile)


def test_an_empty_path_is_never_a_manifest_even_under_a_root_named_like_one(tmp_path):
    root = tmp_path / "package.json"          # realpath("") would resolve to the root itself
    root.mkdir()
    assert not gate.is_dependency_manifest("", str(root))


@pytest.mark.parametrize("section", [{"names": ["  ", ""]}, RuntimeError("policy unreadable")])
def test_a_blank_or_unreadable_list_falls_back_to_the_requirements_grammar(monkeypatch, section):
    from backend.core import policy_file

    def _section(_name):
        if isinstance(section, Exception):
            raise section
        return section
    monkeypatch.setattr(policy_file, "section", _section)
    assert gate.is_dependency_manifest("requirements.txt")
    assert not gate.is_dependency_manifest("pyproject.toml")


@pytest.mark.parametrize("path", ["", None])
def test_an_empty_path_is_never_a_manifest_even_for_a_wildcard_list(monkeypatch, path):
    monkeypatch.setattr(gate, "_manifest_names", lambda: ("*",))
    assert not gate.is_dependency_manifest(path)


def test_a_link_named_like_a_manifest_is_one_whatever_its_case_or_target(tmp_path):
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / "Pyproject.TOML").symlink_to(tmp_path / "notes.txt")
    assert gate.is_dependency_manifest("Pyproject.TOML", str(tmp_path))
