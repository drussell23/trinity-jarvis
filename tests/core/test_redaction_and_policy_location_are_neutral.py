"""The redactor and the policy file's location belong to neither the engine nor O+V, so both may use them.

Ferrari PR2-2a (reports/ferrari-pr2-audit-2026-11-25.md §4; operator's
decisions 2026-11-26): the desktop engine ships to consumers and O+V does
not (desktop_distribution.md D2), yet the engine reached O+V for two things
that are neither's:

* the redactor -- ``egress_redactor`` and ``spoken_secrets`` -- now
  ``backend.core.redaction``, with the one Shannon-entropy function it needs
  (O+V's entropy calculator imports it from there);
* where ``brain_selection_policy.yaml`` is -- ``policy_file.location()``,
  which O+V's ``provider_topology._locate_policy_yaml`` now asks.

The old O+V names are the SAME modules (``module_identity.moved``), so O+V's
callers, and every test that patches them, reach the code that runs.
"""
from __future__ import annotations

import ast
import importlib
import sys
import types
from pathlib import Path

import pytest

from backend.core import module_identity, policy_file

REPO = Path(__file__).resolve().parents[2]
REDACTION = REPO / "backend" / "core" / "redaction"
MOVED = {"backend.core.ouroboros.governance.egress_redactor": "backend.core.redaction.egress_redactor",
         "backend.core.ouroboros.governance.spoken_secrets": "backend.core.redaction.spoken_secrets"}


def _ov(name: str) -> bool:
    return name.startswith(("backend.core.ouroboros", "core.ouroboros"))


# ------------------------------------------------------------------ neutral
@pytest.mark.parametrize("path", sorted(REDACTION.glob("*.py")) + [REPO / "backend/core/policy_file.py"],
                         ids=lambda p: p.name)
def test_the_neutral_modules_import_nothing_from_o_v(path):
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if _ov(a.name)]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and _ov(node.module or ""):
            found.append(node.module or "")
        elif isinstance(node, ast.ImportFrom) and node.level and "ouroboros" in (node.module or ""):
            found.append("." * node.level + (node.module or ""))
    assert found == [], f"{path.name} imports {found}"


def test_nothing_outside_o_v_reaches_the_redactor_by_its_o_v_name():
    """The old names serve O+V's own callers; everything else uses the neutral one."""
    out = []
    files = [p for p in (REPO / "backend").rglob("*.py") if "ouroboros" not in p.parts] + [REPO / "unified_supervisor.py"]
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        if "egress_redactor" not in text and "spoken_secrets" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and _ov(node.module) and (
                    node.module.endswith(("egress_redactor", "spoken_secrets"))
                    or any(a.name in ("egress_redactor", "spoken_secrets") for a in node.names)):
                out.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert out == []


# ------------------------------------------------------------------ one module under both names
@pytest.mark.parametrize("old, new", sorted(MOVED.items()))
def test_the_old_name_is_the_same_module_in_every_form(old, new):
    moved, kept = importlib.import_module(old), importlib.import_module(new)
    assert moved is kept and sys.modules[old] is kept
    parent, _, child = old.rpartition(".")
    assert getattr(importlib.import_module(parent), child) is kept
    exec(f"from {parent} import {child} as _via", globals())
    assert globals().pop("_via") is kept


def test_a_patch_through_the_old_name_reaches_the_code_that_runs(monkeypatch):
    from backend.core.redaction import egress_redactor
    monkeypatch.setattr("backend.core.ouroboros.governance.egress_redactor.redact_text", lambda *a, **k: "patched")
    assert egress_redactor.redact_text("anything") == "patched"
    from backend.core.redaction import spoken_secrets
    monkeypatch.setattr("backend.core.ouroboros.governance.spoken_secrets.RULES_VERSION", "test-version")
    assert spoken_secrets.RULES_VERSION == "test-version"


def test_the_redactor_and_o_v_share_one_entropy_function():
    from backend.core.ouroboros.governance import entropy_calculator
    from backend.core.redaction import entropy
    assert entropy_calculator.shannon_entropy is entropy.shannon_entropy
    assert entropy.shannon_entropy(()) == 0.0 and entropy.shannon_entropy((0, 0)) == 0.0
    assert entropy.shannon_entropy((4,)) == 0.0 and entropy.shannon_entropy((1, 1)) == pytest.approx(1.0)
    assert entropy.shannon_entropy((1, 1, 1, 1)) == pytest.approx(2.0)
    assert entropy.shannon_entropy((3, 1)) == pytest.approx(0.8112781244591328)


@pytest.mark.parametrize("old, new", sorted(MOVED.items()))
def test_each_stub_only_names_where_its_module_went(old, new):
    path = REPO / (old.replace(".", "/") + ".py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "moved"]
    assert len(calls) == 1
    target = calls[0].args[1]
    assert isinstance(target, ast.Constant) and target.value == new and (REPO / (new.replace(".", "/") + ".py")).is_file()
    assert not [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.Assign))]


def test_moved_makes_one_module_of_two_names_with_or_without_backend(tmp_path, monkeypatch):  # noqa: D103
    package = tmp_path / "backend" / "probe_moved_pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "new_home.py").write_text("VALUE = 41\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in [n for n in sys.modules if "probe_moved_pkg" in n]:
        monkeypatch.delitem(sys.modules, name)
    import backend
    monkeypatch.setattr(backend, "__path__", list(backend.__path__) + [str(tmp_path / "backend")])
    old = types.ModuleType("backend.probe_moved_pkg.old_home")
    monkeypatch.setitem(sys.modules, "backend.probe_moved_pkg.old_home", old)
    module = module_identity.moved("backend.probe_moved_pkg.old_home", "backend.probe_moved_pkg.new_home")
    assert module.VALUE == 41 and sys.modules["backend.probe_moved_pkg.old_home"] is module
    assert sys.modules["probe_moved_pkg.old_home"] is module                   # the other form, as unify gives
    assert sys.modules["backend.probe_moved_pkg"].old_home is module
    for name in [n for n in list(sys.modules) if "probe_moved_pkg" in n]:
        sys.modules.pop(name, None)


# ------------------------------------------------------------------ protected where it now lives
def test_the_redactor_is_protected_where_it_lives_and_at_its_old_names():
    from backend.core.ouroboros.governance import protected_zones as pz
    for rel in ("backend/core/redaction/egress_redactor.py", "backend/core/redaction/spoken_secrets.py",
                "backend/core/redaction/entropy.py", "backend/core/redaction/__init__.py",
                "backend/core/redaction/any_new_module.py",
                "backend/core/ouroboros/governance/egress_redactor.py",
                "backend/core/ouroboros/governance/spoken_secrets.py"):
        found = pz.zone_of(rel, REPO)
        assert found is not None and found.zone == "privacy_and_runtime_safety", rel


# ------------------------------------------------------------------ the policy file's one location
def test_the_policy_file_is_where_policy_file_says_and_o_v_asks_it():
    from backend.core.ouroboros.governance import provider_topology
    found = policy_file.location()
    assert found is not None and found.is_file() and found.name == "brain_selection_policy.yaml"
    assert found == (REPO / "backend/core/ouroboros/governance/brain_selection_policy.yaml").resolve()
    assert provider_topology._locate_policy_yaml() == found
    assert policy_file.section("desktop")                                     # read through it


def test_a_missing_policy_file_is_said_by_both_and_never_guessed(monkeypatch, tmp_path, caplog):
    import logging
    from backend.core.ouroboros.governance import provider_topology
    monkeypatch.setattr(policy_file, "_LOCATION", ("no", "such", "policy.yaml"))
    monkeypatch.setattr(policy_file, "_READ", {})
    assert policy_file.location() is None
    with pytest.raises(FileNotFoundError, match="policy.yaml"):
        policy_file.section("desktop")
    caplog.set_level(logging.WARNING, logger=provider_topology.logger.name)
    assert provider_topology._locate_policy_yaml() is None
    assert any("not found" in r.getMessage() for r in caplog.records)


def test_the_policy_file_is_followed_at_its_one_location(monkeypatch):
    import asyncio
    from backend.core import file_watch
    watched = []

    class Watch:
        def __init__(self, paths):
            watched.extend(paths)
            raise OSError("stop here")
    monkeypatch.setattr(file_watch, "available", lambda: True)
    monkeypatch.setattr(file_watch, "FileWatch", Watch)
    asyncio.run(policy_file.follow())
    assert watched == [policy_file.location()]
    monkeypatch.setattr(policy_file, "location", lambda: None)
    watched.clear()
    asyncio.run(policy_file.follow())
    assert watched == []
