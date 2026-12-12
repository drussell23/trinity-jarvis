"""Exercise 10.8 — three SemanticGuardian patterns and the tier floor they recommend (§57, §60).

``SemanticGuardian`` (``backend/core/ouroboros/governance/semantic_guardian.py``) is a pre-linguistic
gate in exactly §57's sense: it reads AST nodes of the old and new file, never the model's
explanation, and each finding is ``soft`` (floor ``notify_apply``) or ``hard`` (floor
``approval_required``). Rebuild three of its detectors, the per-pattern kill switches, the
fail-closed wrapper and ``recommend_tier_floor``:

* ``removed_import_still_referenced`` (hard, ``:465-490``) with ``_collect_imports`` (``:200-219``) and
  ``_collect_name_references`` (``:222-235``);
* ``function_body_collapsed`` (hard, ``:502-533``) with ``_functions_by_name`` (``:238-253``),
  ``_body_is_trivial`` (``:344-378``), ``_substantive_body_size`` (``:420-441``) and
  ``_ignores_its_inputs`` (``:397-417``, using ``_parameter_names`` ``:381-387`` and ``_reads`` ``:390-394``);
* ``return_value_flipped`` (soft, ``:1309-1354``);
* ``inspect`` (``SemanticGuardian.inspect``, ``:108-154``) and ``recommend_tier_floor`` (``:2411-2428``).

A finding here is ``Finding(pattern, severity, names)``: the real ``Detection`` carries the same names in
its ``snippet``. Left out: the other twenty-odd patterns, the cross-file pass and the adapted-pattern
loader.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-x -k ex_10_8
Use only the standard library.
"""
from __future__ import annotations

import ast
from typing import Callable, Dict, List, Mapping, NamedTuple, Optional, Set, Tuple

ENV_ENABLED = "JARVIS_SEMANTIC_GUARD_ENABLED"            # :66, default "1"
PER_PATTERN_ENV = "JARVIS_SEMGUARD_{name}_ENABLED"        # :67, name upper-cased, default "1"
TRUTHY = frozenset({"1", "true", "yes", "on"})            # :68
PATTERNS = ("removed_import_still_referenced", "function_body_collapsed", "return_value_flipped")
SEVERITY = {"removed_import_still_referenced": "hard", "function_body_collapsed": "hard",
            "return_value_flipped": "soft"}
FuncNode = (ast.FunctionDef, ast.AsyncFunctionDef)


class Finding(NamedTuple):
    pattern: str
    severity: str              # "soft" | "hard"
    names: Tuple[str, ...]     # the dangling names / functions the pattern reports


def safe_parse(src: str) -> Optional[ast.Module]:
    """``ast.parse(src)``; None for empty source or on ``SyntaxError`` / ``ValueError``."""
    raise NotImplementedError


def collect_imports(tree: ast.Module) -> Set[str]:
    """Every name an import binds, anywhere in the tree (``ast.walk``): ``import a.b`` binds ``a``;
    ``import a.b as c`` binds ``c``; ``from x import y as z`` binds ``z``; ``from x import *`` binds nothing."""
    raise NotImplementedError


def collect_name_references(tree: ast.Module) -> Set[str]:
    """Every ``Name`` in ``Load`` context, plus the root ``Name`` of every ``Attribute`` chain whatever its
    context (``os.path.join`` and ``os.environ["k"] = v`` both reference ``os``)."""
    raise NotImplementedError


def functions_by_name(tree: ast.Module) -> Dict[str, ast.AST]:
    """Qualified name -> (async) function node, walking module, class and function bodies recursively
    (``C.m``, ``f.inner``, ``C.m.inner``) in source order. Statements other than ``def``/``class`` (an
    ``if`` block, say) are not entered."""
    raise NotImplementedError


def body_is_trivial(body: List[ast.stmt]) -> bool:
    """After dropping a leading docstring: empty, or exactly one of ``pass``, ``...``,
    ``raise NotImplementedError`` or ``raise NotImplementedError(...)`` (bare name only)."""
    raise NotImplementedError


def substantive_body_size(body: List[ast.stmt]) -> int:
    """Top-level statements that are not the leading docstring, not ``pass`` and not ``...``."""
    raise NotImplementedError


def ignores_its_inputs(old_fn: ast.AST, new_fn: ast.AST) -> bool:
    """The collapse that returns a value. Let ``params`` be the parameter names (positional-only,
    regular, keyword-only, ``*args``, ``**kwargs``) common to both, minus ``self`` and ``cls``. True iff
    ``params`` is non-empty, some ``Name`` in ``Load`` context in the OLD body is in ``params``, and the
    NEW body, after dropping a leading docstring, is a single ``return`` whose value is absent or an
    ``ast.Constant``."""
    raise NotImplementedError


def removed_import_still_referenced(old: str, new: str) -> Optional[Finding]:
    """Hard. Either side unparsable -> None. ``dangling = sorted((imports(old) - imports(new)) &
    references(new))``; empty -> None."""
    raise NotImplementedError


def function_body_collapsed(old: str, new: str) -> Optional[Finding]:
    """Hard. For each qualified function of ``old`` (in ``functions_by_name`` order) that also exists in
    ``new``: it collapsed iff its old body has ``substantive_body_size >= 3`` and its new body is trivial
    or ignores its inputs. Names in that order; none -> None. Unparsable -> None."""
    raise NotImplementedError


def return_value_flipped(old: str, new: str) -> Optional[Finding]:
    """Soft. The first top-level ``return`` of a bool constant in a function's body (statements
    directly in ``fn.body`` only, other returns skipped). Reported when both versions have one and they
    differ. Names in old ``functions_by_name`` order; none -> None. Unparsable -> None."""
    raise NotImplementedError


def inspect(old: str, new: str, env: Mapping[str, str],
            detectors: Optional[Mapping[str, Callable[[str, str], Optional[Finding]]]] = None) -> List[Finding]:
    """Run the detectors (default: the three above, in ``PATTERNS`` order; otherwise the mapping's order).

    Master switch off (``env[ENV_ENABLED]``, default ``"1"``, stripped and lower-cased, not in ``TRUTHY``)
    -> ``[]``. A pattern whose own switch is off is skipped. A detector that raises yields
    ``Finding(name + "_eval_failed", "hard", ())``: the guardian fails CLOSED. Findings in run order."""
    raise NotImplementedError


def recommend_tier_floor(findings: List[Finding]) -> Optional[str]:
    """``"approval_required"`` if any finding is hard, else ``"notify_apply"`` if any is soft, else None."""
    raise NotImplementedError
