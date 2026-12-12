"""The code validators belong to neither kingdom, so both may use them.

They lived in ``backend.core.coding_council.safety``. O+V's governance tree
may never import ``coding_council`` (``meta/cross_kingdom_boundary``: an
operator's standing rule, with an exemption list that is empty by design),
so O+V could not use them -- and its code reviewer, outside ``governance/``,
called methods on them that they never had. They are readers; they moved to
a package of their own.
"""
from __future__ import annotations

import ast
import asyncio
import sys
from pathlib import Path
from typing import List

from backend.core import code_safety
from backend.core.ouroboros.governance.meta import cross_kingdom_boundary as boundary

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "backend" / "core" / "code_safety"


def _imports(path: Path) -> List[str]:
    names: List[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.append(node.module)
    return names


def test_the_package_imports_the_standard_library_only():
    stdlib = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else None
    for path in sorted(PACKAGE.glob("*.py")):
        for name in _imports(path):
            assert not name.startswith(("backend", "core")), f"{path.name} imports {name}"
            if stdlib is not None:
                assert name.split(".")[0] in stdlib, f"{path.name} imports {name}"


def test_the_wall_stands_with_no_exemption_and_governance_may_import_the_validators():
    assert boundary._BOUNDARY_EXEMPTIONS == frozenset()                    # empty by design, still
    assert boundary.scan_governance_tree() == ()                           # nothing in governance/ imports coding_council
    assert not code_safety.__name__.startswith(boundary._FORBIDDEN_IMPORT_PREFIX)
    assert not list((REPO / "backend" / "core" / "coding_council" / "safety").rglob("*.py"))


def test_candidate_text_is_validated_without_a_file(tmp_path):
    validator = code_safety.ASTValidator(tmp_path)
    assert validator.validate_source("x = 1\n").valid
    broken = validator.validate_source("def broken(:\n", "candidate.py")
    assert not broken.valid and broken.errors[0].code == "SYN001" and broken.errors[0].file_path == "candidate.py"
    flagged = validator.validate_source("import os\nos.system('rm -rf /')\nvalue = eval(input())\n")
    codes = {issue.code for issue in flagged.errors + flagged.warnings}
    assert {"AST002", "AST011"} <= codes
    assert list(tmp_path.iterdir()) == []                                  # a reader: nothing was written


def test_candidate_text_is_scanned_without_a_file(tmp_path):
    scanner = code_safety.SecurityScanner(tmp_path)
    assert scanner.scan_source("x = 1\n").secure
    found = scanner.scan_source("import subprocess\nsubprocess.run(cmd, shell=True)\n", "candidate.py")
    assert any(v.vulnerability_type == "COMMAND_INJECTION" for v in found.vulnerabilities)
    assert found.files_scanned == 1 and list(tmp_path.iterdir()) == []


def test_o_and_vs_reviewer_runs_the_validators_it_named():
    """It called ``validate`` and ``scan``: AttributeError, logged as a
    warning, and the review went on as if the code were clean."""
    from backend.core.ouroboros.trinity_integration import TrinityCodeReviewer

    reviewer = TrinityCodeReviewer()
    original = "def run(cmd):\n    return cmd\n"
    risky = "import subprocess\ndef run(cmd):\n    return subprocess.run(cmd, shell=True)\n"
    review = asyncio.run(reviewer.review_improvement(original, risky, goal="run commands", file_path="tool.py"))
    clean = asyncio.run(reviewer.review_improvement(original, "def run(cmd):\n    return [cmd]\n", goal="g",
                                                    file_path="tool.py"))
    assert review.security_issues and any("COMMAND_INJECTION" in issue for issue in review.security_issues)
    assert review.risk_score > clean.risk_score and not clean.security_issues
    source = (REPO / "backend" / "core" / "ouroboros" / "trinity_integration.py").read_text()
    assert "backend.core.coding_council" not in source and "backend.core.code_safety" in source
