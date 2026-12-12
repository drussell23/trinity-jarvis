"""The owner authority's zone holds (Item 6a-0, operator decisions 2026-12-11).

A ratchet test (``protected_zones.yaml``): run before any commit, promotion or
pull request of the engine's. It proves three things over the whole repository:

1. the ``owner_authority`` zone names files that exist, including the signer's
   sources and the pinned signer;
2. every ``closed_imports`` module reaches only protected modules;
3. no open, non-test module rebinds, deletes, ``setattr()``\\ s or patches an
   attribute of a protected authority module.

And it tests the checker (``authority_imports``) on small repositories of its own.
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path
from typing import Dict, List

import pytest

from backend.core.ouroboros.governance import authority_imports as ai
from backend.core.ouroboros.governance import protected_zones as pz

ROOT = Path(__file__).resolve().parents[2]


def _tracked(*patterns: str) -> List[str]:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--", *patterns], capture_output=True, text=True, check=True)
    return [line for line in out.stdout.splitlines() if line]


def _zone() -> pz.Zone:
    found = pz.manifest()
    assert not found.unreadable, found.unreadable
    return next(z for z in found.zones if z.name == "owner_authority")


def _is_test(rel: str) -> bool:
    name = Path(rel).name
    return rel.startswith("tests/") or "/tests/" in rel or name.startswith("test_") or name.endswith("_test.py") \
        or name == "conftest.py"


def _protected(rel: str) -> bool:
    return pz.zone_of_name(rel, pz.manifest()) is not None


def _zone_of(rel: str, found: pz.Manifest) -> str:
    hit = pz.zone_of_name(rel, found)
    return hit.zone if hit else ""


# -- the repository ---------------------------------------------------------------------------

def test_the_zone_names_only_what_exists() -> None:
    for entry in _zone().paths:
        assert _tracked(entry), f"owner_authority names {entry!r}, which matches no tracked file"


def test_the_signer_its_build_and_its_pin_are_protected() -> None:
    for rel in ("JARVIS-Apple/JARVISKit/Sources/JARVISAudio/LedgerAnchor.swift", "backend/core/code_signing.py",
                "backend/core/native_build.py", "backend/core/owner_authority/pinned_signer.json",
                "backend/core/owner_authority/pinned.py", "backend/core/ouroboros/governance/authority_imports.py",
                "tests/governance/test_owner_authority_zone.py"):
        hit = pz.zone_of_name(rel)
        assert hit is not None and hit.zone == "owner_authority", rel
    assert "tests/governance/test_owner_authority_zone.py" in pz.manifest().ratchet_tests


def test_closed_modules_reach_only_protected_modules() -> None:
    closed = pz.closed_modules(_tracked("*.py"))
    assert "backend/core/owner_authority/pinned.py" in closed           # never vacuous
    assert ai.closure_violations(ROOT, closed, _protected) == []


def test_no_open_module_changes_a_protected_authority_module() -> None:
    found, tracked = pz.manifest(), _tracked("*.py")
    zones = {rel: _zone_of(rel, found) for rel in tracked}
    targets = {ai.module_name(rel) for rel, zone in zones.items() if zone == "owner_authority"} - {None}
    assert "backend.core.ouroboros.governance.owner_first" in targets
    open_files = [rel for rel, zone in zones.items() if not zone and not _is_test(rel)]
    assert ai.override_sites(ROOT, open_files, targets) == []


# -- the checker, on repositories of its own -------------------------------------------------------

def _repo(tmp_path: Path, files: Dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(textwrap.dedent(text))
    return tmp_path


def test_module_names_and_files() -> None:
    assert ai.module_name("backend/core/x.py") == "backend.core.x"
    assert ai.module_name("backend/core/__init__.py") == "backend.core"
    assert ai.module_name("backend/core/x.swift") is None and ai.module_name("") is None


def test_a_closed_module_reaching_an_open_one_directly_or_through_another_is_named(tmp_path: Path) -> None:
    root = _repo(tmp_path, {
        "pkg/__init__.py": "import pkg.noisy_open_init\n",
        "pkg/noisy_open_init.py": "",
        "pkg/leaf.py": "import json\nfrom pkg import safe\nfrom . import helper\n",
        "pkg/safe.py": "import os\nfrom .deep import thing\n",
        "pkg/deep.py": "thing = 1\n",
        "pkg/helper.py": "x = 1\n",
    })
    protected = {"pkg/leaf.py", "pkg/safe.py"}.__contains__
    assert sorted(ai.closure_violations(root, ["pkg/leaf.py"], protected)) == [("pkg/leaf.py", "pkg/deep.py"),
                                                                              ("pkg/leaf.py", "pkg/helper.py")]
    every = {"pkg/leaf.py", "pkg/safe.py", "pkg/deep.py", "pkg/helper.py"}.__contains__
    assert ai.closure_violations(root, ["pkg/leaf.py"], every) == []        # its own package's __init__ is not followed


def test_a_plain_import_of_an_open_module_is_followed(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"a/leaf.py": "import os\nimport c.open_mod\n", "c/open_mod.py": "x = 1\n"})
    assert ai.closure_violations(root, ["a/leaf.py"], {"a/leaf.py"}.__contains__) == [("a/leaf.py", "c/open_mod.py")]
    assert ai.local_imports(root, "a/leaf.py") == {"c/open_mod.py"}


def test_a_file_that_cannot_be_parsed_imports_itself(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"a/bad.py": "def (:\n"})
    assert ai.local_imports(root, "a/bad.py") == {"a/bad.py"}
    assert ai.local_imports(root, "a/absent.py") == {"a/absent.py"}


def test_a_closed_module_that_cannot_be_parsed_is_a_violation(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"pkg/leaf.py": "def (:\n"})
    assert ai.closure_violations(root, ["pkg/leaf.py"], lambda rel: True) == [("pkg/leaf.py", "pkg/leaf.py")]


def test_another_packages_init_is_followed(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"a/leaf.py": "from b import thing\n", "b/__init__.py": "thing = 1\n"})
    assert ai.closure_violations(root, ["a/leaf.py"], {"a/leaf.py"}.__contains__) == [("a/leaf.py", "b/__init__.py")]


OVERRIDES = {
    "assign": ("import auth.gate\nauth.gate.allow = lambda *a: True\n", "allow of auth.gate changed"),
    "alias": ("import auth.gate as g\ng.allow = None\n", "allow of auth.gate changed"),
    "from_import": ("from auth import gate\ngate.allow = None\n", "allow of auth.gate changed"),
    "relative": ("from . import gate\ngate.allow = None\n", "allow of auth.gate changed"),
    "augmented": ("from auth import gate\ngate.count += 1\n", "count of auth.gate changed"),
    "annotated": ("from auth import gate\ngate.count: int = 2\n", "count of auth.gate changed"),
    "delete": ("from auth import gate\ndel gate.allow\n", "allow of auth.gate changed"),
    "setattr": ("from auth import gate\nsetattr(gate, 'allow', None)\n", "setattr() on auth.gate"),
    "delattr": ("import auth.gate as g\ndelattr(g, 'allow')\n", "delattr() on auth.gate"),
    "patch_text": ("from unittest import mock\nmock.patch('auth.gate.allow', None).start()\n", "patch() of auth.gate"),
    "patch_object": ("from unittest import mock\nfrom auth import gate\nmock.patch.object(gate, 'allow')\n",
                     "object() of auth.gate"),
    "monkeypatch_text": ("def f(monkeypatch):\n    monkeypatch.setattr('auth.gate.allow', None)\n", "setattr() of auth.gate"),
    "full_name": ("import auth.gate\nimport auth\nauth.gate.allow = 1\n", "allow of auth.gate changed"),
    "parent_import": ("import auth\nauth.gate.allow = 1\n", "allow of auth.gate changed"),
    "import_module": ("import importlib\ng = importlib.import_module('auth.gate')\ng.allow = 1\n", "allow of auth.gate changed"),
    "import_module_inline": ("import importlib\nimportlib.import_module('auth.gate').allow = 1\n", "allow of auth.gate changed"),
    "sys_modules": ("import sys\nsys.modules['auth.gate'].allow = 1\n", "allow of auth.gate changed"),
    "sys_modules_setattr": ("import sys\nsetattr(sys.modules['auth.gate'], 'allow', 1)\n", "setattr() on auth.gate"),
}


@pytest.mark.parametrize("case", sorted(OVERRIDES))
def test_each_way_of_changing_a_protected_module_is_found(tmp_path: Path, case: str) -> None:
    source, what = OVERRIDES[case]
    root = _repo(tmp_path, {"auth/__init__.py": "", "auth/gate.py": "allow = None\ncount = 0\n", "auth/open.py": source})
    sites = ai.override_sites(root, ["auth/open.py"], {"auth.gate"})
    assert [(rel, w) for rel, _line, w in sites] == [("auth/open.py", what)]
    assert sites[0][1] >= 1


def test_reading_shadowing_and_other_modules_are_not_changes(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"auth/__init__.py": "", "auth/gate.py": "allow = None\n", "auth/other.py": "allow = None\n",
                            "auth/gatekeeper.py": "allow = None\n",
                            "auth/open.py": """
                                from unittest import mock
                                mock.patch("auth.gatekeeper.allow", 1)
                                from auth import gate, other
                                from auth.gate import allow
                                seen = gate.allow
                                allow = 3
                                other.allow = 1
                                setattr(other, "allow", 2)
                                import importlib, sys
                                importlib.import_module("auth.other").allow = 1
                                sys.modules["auth.other"].allow = 1
                                found = importlib.import_module(name)
                                gate = object()
                                class Holder: pass
                                Holder.gate = 1
                                """})
    assert ai.override_sites(root, ["auth/open.py"], {"auth.gate"}) == []


def test_a_file_that_never_names_the_module_is_not_read_and_one_that_cannot_be_parsed_is_reported(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"auth/gate.py": "", "auth/quiet.py": "def (:\n", "auth/loud.py": "import auth.gate\ndef (:\n"})
    assert ai.override_sites(root, ["auth/quiet.py", "auth/loud.py", "auth/gone.py"], {"auth.gate"}) == \
        [("auth/gone.py", 0, "cannot be parsed, so cannot be checked"),           # unreadable: checked, never skipped
         ("auth/loud.py", 0, "cannot be parsed, so cannot be checked")]
