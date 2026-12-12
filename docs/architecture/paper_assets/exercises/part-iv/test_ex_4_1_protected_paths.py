"""Tests for Exercise 4.1. Run: pytest docs/architecture/paper_assets/exercises/part-iv -k ex_4_1"""
from __future__ import annotations

import os
import random
import re
from pathlib import Path

import pytest

from _exlib import load

m = load("ex_4_1_protected_paths")

GOV = "backend/core/ouroboros/governance/"


@pytest.mark.parametrize("path, pat", [
    (".gitignore", None),                       # ".git/" needs the slash, "/.git" a parent
    ("foo/.gitignore", "/.git"),
    (".github/workflows/x.yml", None),
    ("config/.env.local", ".env"),
    ("docs/secretary_notes.md", "secret"),      # over-blocking by substring
    ("myvenv/lib.py", "venv/"),
    (".ENV", ".env"),                           # case is folded on both sides
    ("Credentials.json", "credentials"),
    (".GIT/config", ".git/"),
    ("backend/core/x/../spatial/a.py", "backend/core/spatial/"),  # only the normalised form matches
    (GOV.upper() + "RISK_ENGINE.py", "ouroboros/governance/risk_engine"),
    (GOV + "risk_engine_helpers.py", "ouroboros/governance/risk_engine"),
    (GOV + "autonomy/sentinel.py", None),       # most of the package is unprotected
    (GOV + "phase_runners/gate_runner.py", None),
    ("backend/core/spatial/adapter.py", "backend/core/spatial/"),
])
def test_examples_from_the_walkthrough(path, pat):
    got = m.is_protected_path(path)
    if pat is None:
        assert got is None
    else:
        assert got == f"protected path pattern {pat!r} matched"


def test_empty_backslash_and_layer_order():
    assert m.is_protected_path("") == "empty path"
    assert m.is_protected_path("a\\.git") == "protected path pattern '/.git' matched"
    # the hard-coded layer wins over the env layer, the env layer over user prefs
    assert m.is_protected_path("x/.env", extra=(".env",)) == "protected path pattern '.env' matched"
    assert m.is_protected_path("docs/private/a.md", extra=("docs/private",),
                                user_pref=("docs/",)) == \
        "protected path pattern 'docs/private' matched (env)"
    assert m.is_protected_path("docs/a.md", extra=("nope",), user_pref=("docs/",)) == \
        "protected path pattern 'docs/' matched (user_pref memory)"


def test_parse_extra():
    assert m.parse_extra("") == ()
    assert m.parse_extra("   ") == ()
    assert m.parse_extra(" docs/private , ,build/,") == ("docs/private", "build/")


def test_sentinel_boundary():
    s = GOV + "risk_engine"
    assert m.sentinel_matches(GOV + "risk_engine.py", s)
    assert m.sentinel_matches(GOV + "risk_engine/sub.py", s)
    assert m.sentinel_matches(GOV + "risk_engine", s)
    assert not m.sentinel_matches(GOV + "risk_engine_helpers.py", s)
    # the first occurrence is not at a boundary, a later one is
    assert m.sentinel_matches(f"{s}_x/{s}.py", s)
    assert not m.sentinel_matches("", s)
    assert m.sentinel_matches(GOV + "Risk_Engine.py", s)        # one file on a case-insensitive disk
    assert not m.sentinel_matches(GOV + "Risk_Engine_Helpers.py", s)


def test_fold_and_forms():
    assert m.fold("A\\B/.Env") == "a/b/.env"
    assert m.fold("\u212a") == "k"                                # the Kelvin sign
    assert m.protection_forms("") == ("",)
    assert m.protection_forms("a/b.py") == ("a/b.py",)
    assert m.protection_forms("A/../b/") == ("a/../b/", "b/")
    assert m.protection_forms("a//b") == ("a//b", "a/b")


def test_sentinel_matches_a_regex_model():
    rng = random.Random(41)
    alphabet = "ab._/"
    for _ in range(3000):
        sentinel = "".join(rng.choice("ab_") for _ in range(rng.randint(1, 3)))
        path = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))
        want = re.search(re.escape(sentinel) + r"(?=[./]|$)", path) is not None
        assert m.sentinel_matches(path, sentinel) == want, (path, sentinel)


def test_apply_time_is_the_union():
    # step 2 spares the helper, step 3 then blocks it: the effective rule is the main list
    r = m.apply_time_reason(GOV + "risk_engine_helpers.py")
    assert r is not None and r.startswith("protected path write blocked: ")
    assert m.apply_time_reason(GOV + "risk_engine.py") == \
        f"immutable governance write blocked: {GOV}risk_engine.py"
    assert m.apply_time_reason("backend/app.py") is None
    assert m.apply_time_reason(".jarvis/x") == \
        "protected path write blocked: .jarvis/x (protected path pattern '.jarvis/' matched)"


def test_string_containment_needs_the_separator():
    assert m.string_contained("/repo", "/repo")
    assert m.string_contained("/repo/a/b", "/repo")
    assert not m.string_contained("/repo2/x", "/repo")     # "/repo2".startswith("/repo") is True
    assert not m.string_contained("/re", "/repo")


def test_policy_resolve(tmp_path):
    root = tmp_path / "repo"
    (root / "backend").mkdir(parents=True)
    (root / "README.md").write_text("x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link_out").symlink_to(outside)
    (root / "link_in").symlink_to(root / "backend")
    (tmp_path / "repo2").mkdir()
    assert m.policy_resolve("backend/../README.md", root) == (root / "README.md").resolve()
    assert m.policy_resolve("../outside", root) is None
    assert m.policy_resolve(str(root / "backend"), root) == (root / "backend").resolve()
    assert m.policy_resolve(str(tmp_path / "repo2" / "x"), root) is None
    assert m.policy_resolve("link_out/f.py", root) is None          # the symlink is followed
    assert m.policy_resolve("link_in/f.py", root) == (root / "backend" / "f.py").resolve()
    assert m.policy_resolve("new/dir/file.py", root) == (root / "new/dir/file.py").resolve()


def _random_paths(seed, n):
    rng = random.Random(seed)
    parts = ["backend", "core", "ouroboros", "governance", "tests", ".git", ".env", "venv",
             "risk_engine.py", "risk_engine_helpers.py", "docs", "secrets.json", "a.py",
             "spatial", "mcp_service.py", "node_modules", "x\\y", ".jarvis", "id_rsa",
             ".GIT", ".Env", "Risk_Engine.py", "Node_Modules", "..", "Path_Protection.py"]
    return ["/".join(rng.choice(parts) for _ in range(rng.randint(1, 6))) for _ in range(n)]


@pytest.mark.oracle
def test_constants_match_the_real_lists():
    te = pytest.importorskip("backend.core.ouroboros.governance.tool_executor")
    ce = pytest.importorskip("backend.core.ouroboros.governance.change_engine")
    assert m.PROTECTED_PATH_SUBSTRINGS == te._PROTECTED_PATH_SUBSTRINGS
    assert m.IMMUTABLE_GOVERNANCE_SENTINELS == ce._IMMUTABLE_GOVERNANCE_SENTINELS


@pytest.mark.oracle
def test_matchers_agree_with_the_real_ones(monkeypatch):
    te = pytest.importorskip("backend.core.ouroboros.governance.tool_executor")
    ce = pytest.importorskip("backend.core.ouroboros.governance.change_engine")
    pz = pytest.importorskip("backend.core.ouroboros.governance.protected_zones")
    monkeypatch.setattr(te, "_user_pref_protected_paths", lambda: ())
    monkeypatch.setattr(pz, "zone_of_name", lambda *a, **k: None)  # the fourth layer is not modelled
    raw = " docs/private , ,tests/fixtures/,"
    monkeypatch.setenv("JARVIS_VENOM_PROTECTED_PATHS", raw)
    assert m.parse_extra(raw) == te._extra_protected_paths()
    for p in _random_paths(7, 2000) + ["", "docs/private/x", "tests/fixtures/a"]:
        assert m.is_protected_path(p, extra=m.parse_extra(raw)) == te._is_protected_path(p), p
        for s in m.IMMUTABLE_GOVERNANCE_SENTINELS:
            assert m.sentinel_matches(p, s) == ce._sentinel_matches_path(p, s)


@pytest.mark.oracle
def test_policy_resolve_agrees_with_the_real_one(tmp_path):
    te = pytest.importorskip("backend.core.ouroboros.governance.tool_executor")
    root = tmp_path / "repo"
    (root / "backend").mkdir(parents=True)
    (root / "link_out").symlink_to(tmp_path)
    for arg in ["backend/../x", "../etc", "link_out/a", str(root / "a"), str(tmp_path / "repo2"),
                "a/./b/../../c", "", "."]:
        assert m.policy_resolve(arg, root) == te._safe_resolve_policy(arg, root), arg
