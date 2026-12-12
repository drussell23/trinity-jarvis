"""
code_safety - validators that read code and report on it. They change nothing.

WHERE THIS CAME FROM
--------------------
These three lived in ``backend.core.coding_council.safety``, beside an engine
that edited the repository on its own. O+V's governance tree may never import
``coding_council`` (``governance/meta/cross_kingdom_boundary``: the two were
kept apart because one of them wrote code without the other's gates). The
validators never were part of that risk -- they are pure readers -- so they
are not part of ``coding_council`` any more: a package of their own, under
neither kingdom, that both may import.

WHAT IS HERE
------------
* :class:`ASTValidator`     dangerous calls and imports, unresolved local
                            imports, complexity (``validate_file``,
                            ``validate_files``, ``validate_source``)
* :class:`SecurityScanner`  OWASP-style patterns; Bandit and pip-audit when
                            installed (``scan_file``, ``scan_files``,
                            ``scan_source``, ``scan_repo``)
* :class:`TypeChecker`      mypy, else pyright, when installed (``check_file``,
                            ``check_files``)

THE RULE THIS PACKAGE KEEPS
---------------------------
It imports the standard library only -- never ``coding_council``, never
``ouroboros`` -- and changes nothing in the code it reads: no source file is
written, no git command is run; the outside checkers it can call (Bandit,
pip-audit, mypy, pyright) are readers too
(``tests/core/test_code_safety_is_neutral.py``).
"""
from __future__ import annotations

from .ast_validator import ASTValidationResult, ASTValidator, ValidationIssue, ValidationSeverity
from .security_scanner import SecurityScanner, SecurityScanResult, SecurityVulnerability, VulnerabilitySeverity
from .type_checker import TypeChecker, TypeCheckResult

__all__ = [
    "ASTValidationResult",
    "ASTValidator",
    "SecurityScanResult",
    "SecurityScanner",
    "SecurityVulnerability",
    "TypeCheckResult",
    "TypeChecker",
    "ValidationIssue",
    "ValidationSeverity",
    "VulnerabilitySeverity",
]
