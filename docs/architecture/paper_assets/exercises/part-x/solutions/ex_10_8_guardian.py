"""Reference solution for Exercise 10.8 — three SemanticGuardian patterns and the tier floor they recommend (§57, §60).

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
    if not src:
        return None
    try:
        return ast.parse(src)
    except (SyntaxError, ValueError):
        return None


def collect_imports(tree: ast.Module) -> Set[str]:
    names: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            names.update(a.asname or a.name for a in node.names if a.name != "*")
    return names


def collect_name_references(tree: ast.Module) -> Set[str]:
    names: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            root: ast.AST = node
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name):
                names.add(root.id)
    return names


def functions_by_name(tree: ast.Module) -> Dict[str, ast.AST]:
    out: Dict[str, ast.AST] = {}

    def walk(scope: str, body: List[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, FuncNode):
                q = scope + node.name
                out[q] = node
                walk(q + ".", node.body)
            elif isinstance(node, ast.ClassDef):
                walk(scope + node.name + ".", node.body)
    walk("", tree.body)
    return out


def _is_docstring(stmt: ast.stmt) -> bool:
    return (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str))


def _is_ellipsis(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis


def body_is_trivial(body: List[ast.stmt]) -> bool:
    stmts = list(body)
    if stmts and _is_docstring(stmts[0]):
        stmts = stmts[1:]
    if not stmts:
        return True
    if len(stmts) != 1:
        return False
    only = stmts[0]
    if isinstance(only, ast.Pass) or _is_ellipsis(only):
        return True
    if isinstance(only, ast.Raise) and only.exc is not None:
        exc = only.exc
        name = exc.id if isinstance(exc, ast.Name) else (
            exc.func.id if isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name) else None)
        return name == "NotImplementedError"
    return False


def substantive_body_size(body: List[ast.stmt]) -> int:
    return sum(1 for i, st in enumerate(body)
               if not (i == 0 and _is_docstring(st)) and not isinstance(st, ast.Pass) and not _is_ellipsis(st))


def _params(fn: ast.AST) -> Set[str]:
    a = getattr(fn, "args", None)
    if a is None:
        return set()
    names = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)}
    names.update(x.arg for x in (a.vararg, a.kwarg) if x is not None)
    return names - {"self", "cls"}


def ignores_its_inputs(old_fn: ast.AST, new_fn: ast.AST) -> bool:
    params = _params(old_fn) & _params(new_fn)
    if not params:
        return False
    # Data dependence, not the constant: the old body must have READ an input.
    if not any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in params
               for st in old_fn.body for n in ast.walk(st)):
        return False
    stmts = list(new_fn.body)
    if stmts and _is_docstring(stmts[0]):
        stmts = stmts[1:]
    if len(stmts) != 1 or not isinstance(stmts[0], ast.Return):
        return False
    return stmts[0].value is None or isinstance(stmts[0].value, ast.Constant)


def _trees(old: str, new: str):
    return safe_parse(old), safe_parse(new)


def removed_import_still_referenced(old: str, new: str) -> Optional[Finding]:
    ot, nt = _trees(old, new)
    if ot is None or nt is None:
        return None
    dangling = sorted((collect_imports(ot) - collect_imports(nt)) & collect_name_references(nt))
    return Finding("removed_import_still_referenced", "hard", tuple(dangling)) if dangling else None


def function_body_collapsed(old: str, new: str) -> Optional[Finding]:
    ot, nt = _trees(old, new)
    if ot is None or nt is None:
        return None
    new_funcs = functions_by_name(nt)
    hit = []
    for name, ofn in functions_by_name(ot).items():
        nfn = new_funcs.get(name)
        if nfn is None or substantive_body_size(ofn.body) < 3:
            continue
        if body_is_trivial(nfn.body) or ignores_its_inputs(ofn, nfn):
            hit.append(name)
    return Finding("function_body_collapsed", "hard", tuple(hit)) if hit else None


def _first_return_bool(fn: ast.AST) -> Optional[bool]:
    for st in fn.body:
        if isinstance(st, ast.Return) and isinstance(st.value, ast.Constant) and isinstance(st.value.value, bool):
            return st.value.value
    return None


def return_value_flipped(old: str, new: str) -> Optional[Finding]:
    ot, nt = _trees(old, new)
    if ot is None or nt is None:
        return None
    new_funcs = functions_by_name(nt)
    hit = []
    for name, ofn in functions_by_name(ot).items():
        nfn = new_funcs.get(name)
        if nfn is None:
            continue
        a, b = _first_return_bool(ofn), _first_return_bool(nfn)
        if a is not None and b is not None and a != b:
            hit.append(name)
    return Finding("return_value_flipped", "soft", tuple(hit)) if hit else None


_DEFAULT = {
    "removed_import_still_referenced": removed_import_still_referenced,
    "function_body_collapsed": function_body_collapsed,
    "return_value_flipped": return_value_flipped,
}


def _on(env: Mapping[str, str], key: str) -> bool:
    return (env.get(key, "1") or "").strip().lower() in TRUTHY


def inspect(old: str, new: str, env: Mapping[str, str],
            detectors: Optional[Mapping[str, Callable[[str, str], Optional[Finding]]]] = None) -> List[Finding]:
    if not _on(env, ENV_ENABLED):
        return []
    out: List[Finding] = []
    for name, detector in (detectors if detectors is not None else _DEFAULT).items():
        if not _on(env, PER_PATTERN_ENV.format(name=name.upper())):
            continue
        try:
            hit = detector(old, new)
        except Exception:  # a detector that cannot decide asks for a person
            out.append(Finding(name + "_eval_failed", "hard", ()))
            continue
        if hit is not None:
            out.append(hit)
    return out


def recommend_tier_floor(findings: List[Finding]) -> Optional[str]:
    if any(f.severity == "hard" for f in findings):
        return "approval_required"
    if any(f.severity == "soft" for f in findings):
        return "notify_apply"
    return None
