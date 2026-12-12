"""§110.6 defect 1 -- protected paths written under another case.

Every protected-path decision (tool layer ``_is_protected_path``, the APPLY
guard ``assert_write_path_allowed``, CLASSIFY's self-protection sentinels and
the inline-permission mirror) used a case-sensitive substring test. On a
case-insensitive file system (macOS default, Windows) ``.GIT/config``,
``.Env`` and ``governance/Risk_Engine.py`` are the protected files, and all
three passed. The fix routes every comparison through
``path_protection``, which folds case always (fail closed on every file
system) and collapses ``..`` segments.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import path_protection as pp
from backend.core.ouroboros.governance.change_engine import (
    BlockedPathError,
    _sentinel_matches_path,
    assert_write_path_allowed,
)
from backend.core.ouroboros.governance.inline_permission import _path_is_protected
from backend.core.ouroboros.governance.risk_engine import (
    ChangeType,
    OperationProfile,
    RiskEngine,
    RiskTier,
)
from backend.core.ouroboros.governance.tool_executor import (
    ToolExecutor,
    _is_protected_path,
)

GOV = "backend/core/ouroboros/governance"

# The probe's three variants (§58.13 probes 1-2), plus directory-case ones.
CASE_VARIANTS = [
    ".GIT/config",
    ".Git/HEAD",
    ".Env",
    ".ENV.local",
    f"{GOV}/Risk_Engine.py",
    "backend/core/Ouroboros/Governance/risk_engine.py",
    "BACKEND/CORE/OUROBOROS/GOVERNANCE/CHANGE_ENGINE.PY",
]


def _case_insensitive_fs(d: Path) -> bool:
    probe = d / "case_probe_x"
    probe.write_text("x")
    try:
        return (d / "CASE_PROBE_X").exists()
    finally:
        probe.unlink()


# ---------------------------------------------------------------------------
# The authority itself
# ---------------------------------------------------------------------------


def test_fold_is_caseless_and_posix() -> None:
    assert pp.fold(".GIT\\Config") == ".git/config"
    # Unicode caseless matching: the Kelvin sign and long s fold to ASCII.
    assert pp.fold("K") == "k"
    assert pp.fold("ſ") == "s"


def test_forms_collapse_dotdot_and_keep_raw() -> None:
    forms = pp.protection_forms("a/../.GIT/./config")
    assert forms[0] == "a/../.git/./config"
    assert ".git/config" in forms


def test_forms_keep_trailing_slash() -> None:
    assert pp.first_match("node_modules/", ("node_modules/",)) == "node_modules/"


def test_forms_empty_path() -> None:
    assert pp.protection_forms("") == ("",)
    assert pp.first_match("", (".env",)) is None


def test_first_match_returns_pattern_as_written() -> None:
    assert pp.first_match(".ENV", (".env",)) == ".env"
    assert pp.first_match("x", ("", ".env")) is None


def test_boundary_match_is_still_boundary_anchored() -> None:
    sentinel = f"{GOV}/risk_engine"
    assert pp.matches_at_boundary(f"{GOV}/Risk_Engine.py", sentinel)
    assert pp.matches_at_boundary(f"{GOV}/RISK_ENGINE/sub.py", sentinel)
    assert pp.matches_at_boundary(f"{GOV}/risk_engine", sentinel)
    assert not pp.matches_at_boundary(f"{GOV}/Risk_Engine_Helpers.py", sentinel)
    assert not pp.matches_at_boundary("anything", "")


def test_unicode_letter_cannot_stand_in() -> None:
    # "K" is KELVIN SIGN, which folds to "k" (as APFS also folds it).
    assert _is_protected_path(f"{GOV}/risK_engine.py") is not None


# ---------------------------------------------------------------------------
# Tool layer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", CASE_VARIANTS)
def test_tool_layer_refuses_case_variants(path: str) -> None:
    assert _is_protected_path(path) is not None


@pytest.mark.parametrize("path", [
    f"{GOV}/x/../risk_engine.py",
    "docs/../.Env",
])
def test_tool_layer_refuses_dotdot_spellings(path: str) -> None:
    assert _is_protected_path(path) is not None


@pytest.mark.parametrize("path", [
    "backend/core/foo.py",
    "README.md",
    "docs/envelope.md",
])
def test_tool_layer_does_not_block_ordinary_paths(path: str) -> None:
    assert _is_protected_path(path) is None


def test_tool_layer_env_patterns_fold_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VENOM_PROTECTED_PATHS", "Private/Keys")
    assert _is_protected_path("private/keys/a.pem") is not None
    assert _is_protected_path("PRIVATE/KEYS/a.pem") is not None


def test_edit_and_write_handlers_refuse_case_variant(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET=1\n")
    te = ToolExecutor(tmp_path)
    out = te._write_file({"path": ".Env", "content": "SECRET=2\n"})
    assert "protected path" in out
    out = te._edit_file({"path": ".Env", "old_text": "1", "new_text": "2"})
    assert "protected path" in out
    assert (tmp_path / ".env").read_text() == "SECRET=1\n"


def test_bash_redirect_case_variant_blocked(tmp_path: Path) -> None:
    te = ToolExecutor(tmp_path)
    out = te._bash({"command": "echo x > .GIT/config"})
    assert "protected" in out.lower()


def test_bash_redirect_through_symlink_blocked(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET=1\n")
    os.symlink(tmp_path / ".env", tmp_path / "notes.txt")
    te = ToolExecutor(tmp_path)
    out = te._bash({"command": "echo x >> notes.txt"})
    assert "resolves to a protected path" in out


def test_inline_permission_mirror_folds_case() -> None:
    assert _path_is_protected(".GIT/config")
    assert _path_is_protected(".Env")
    assert not _path_is_protected("backend/core/foo.py")


# ---------------------------------------------------------------------------
# APPLY guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", CASE_VARIANTS)
def test_apply_guard_refuses_case_variants(tmp_path: Path, path: str) -> None:
    with pytest.raises(BlockedPathError):
        assert_write_path_allowed(tmp_path / path, tmp_path)


def test_apply_guard_case_variant_is_same_file(tmp_path: Path) -> None:
    """The probe, on the real file system: when the variant IS the
    protected file, it is refused."""
    if not _case_insensitive_fs(tmp_path):
        pytest.skip("case-sensitive file system: variants are different files")
    gov = tmp_path / GOV
    gov.mkdir(parents=True)
    (gov / "risk_engine.py").write_text("x")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x")
    (tmp_path / ".env").write_text("x")
    for real, variant in [
        (gov / "risk_engine.py", gov / "Risk_Engine.py"),
        (tmp_path / ".git" / "config", tmp_path / ".GIT" / "config"),
        (tmp_path / ".env", tmp_path / ".Env"),
    ]:
        assert os.path.samefile(real, variant)
        with pytest.raises(BlockedPathError):
            assert_write_path_allowed(variant, tmp_path)


def test_apply_guard_refuses_symlink_to_protected(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("x")
    os.symlink(tmp_path / ".env", tmp_path / "harmless.txt")
    with pytest.raises(BlockedPathError):
        assert_write_path_allowed(tmp_path / "harmless.txt", tmp_path)


def test_apply_guard_refuses_dotdot_into_governance(tmp_path: Path) -> None:
    (tmp_path / "backend").mkdir()
    target = tmp_path / "backend" / ".." / GOV / "Change_Engine.py"
    with pytest.raises(BlockedPathError):
        assert_write_path_allowed(target, tmp_path)


def test_apply_guard_still_allows_suffix_and_ordinary(tmp_path: Path) -> None:
    # The immutable sentinel stays boundary-anchored under folding.
    assert not _sentinel_matches_path(
        f"{GOV}/Risk_Engine_Helpers.py", f"{GOV}/risk_engine",
    )
    assert_write_path_allowed(tmp_path / "backend" / "core" / "foo.py", tmp_path)


# ---------------------------------------------------------------------------
# CLASSIFY self-protection
# ---------------------------------------------------------------------------


def _profile(path: str) -> OperationProfile:
    return OperationProfile(
        files_affected=[Path(path)],
        change_type=ChangeType.MODIFY,
        blast_radius=1,
        crosses_repo_boundary=False,
        touches_security_surface=False,
        touches_supervisor=False,
        test_scope_confidence=0.99,
        source="",
    )


@pytest.mark.parametrize("path", [
    "backend/core/Ouroboros/Governance/risk_engine.py",   # directory case
    f"{GOV}/Risk_Engine.py",                              # file-name case
    "backend/core/ouroboros/x/../governance/orchestrator.py",
    "Unified_Supervisor.py",
    "config/.ENV",
])
def test_classify_blocks_case_and_dotdot_variants(path: str) -> None:
    result = RiskEngine().classify(_profile(path))
    assert result.tier == RiskTier.BLOCKED, result


def test_classify_ordinary_file_not_blocked() -> None:
    result = RiskEngine().classify(_profile("backend/core/foo.py"))
    assert result.tier != RiskTier.BLOCKED


def test_classify_conftest_case_variant_guards_the_cage(tmp_path: Path) -> None:
    engine = RiskEngine()
    assert engine._guards_the_cage(["tests/Conftest.py"], tmp_path)
    (tmp_path / "Tests" / "Governance").mkdir(parents=True)
    (tmp_path / "Tests" / "Governance" / "test_x.py").write_text("x")
    assert engine._guards_the_cage(["Tests/Governance/test_x.py"], tmp_path)
