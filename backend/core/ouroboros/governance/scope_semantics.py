"""Scope semantics — what the compiler decides about each scope, from the compiler.

Why this exists (2026-10-20)
----------------------------
DeepAnalysis reported every statement after ``return`` / ``raise`` /
``break`` / ``continue`` as a PROVEN latent defect, at high urgency, and the
30B deleted what it was pointed at. But a statement that never runs can
still decide what its scope IS:

    async def synthesize(self, view):
        raise RuntimeError("provider exploded")
        yield  # pragma: no cover          <- makes this an async generator

Deleting that ``yield`` (landing 307fd3c0e4, on origin) turned an async
generator into a coroutine: ``BootBriefing`` iterates it with ``async for``,
so the test stopped exercising "provider exploded mid-stream" and started
exercising a TypeError, and stayed green. 46714f3fdf did the same to
test_slice61; four more were refused only by luck of other gates. Unreachable
code that binds a name is the same class: ``return x`` / ``x = 1`` makes ``x``
local to the whole function.

So the question "may this be deleted?" is answered by the compiler, not by a
list of idioms: compile the module as it is and with the statements removed,
and require, for every code object that survives the removal,

* the same KIND (function / generator / coroutine / async generator), from
  ``co_flags`` and the ``inspect`` flag constants;
* the same RESOLUTION for every name its remaining code uses -- local
  (``co_varnames`` / ``co_cellvars``: a captured local moves between the two
  without changing what it is), closure (``co_freevars``) or global/attribute
  (``co_names``). A dead binding of a name nothing else reads is harmless (a
  misplaced ``def`` after ``return``); one that a live read depends on is
  not.

Code objects that exist only inside the removed statements go with them.
Anything that does not compile, or any doubt, answers "not inert" -- the
caller then keeps the code, which is the safe direction.

:func:`function_kinds` is the same reading for a whole file, for comparing
two versions of it (SemanticGuardian ``function_kind_changed``).

Standard library only; pure; NEVER raises.
"""
from __future__ import annotations

import ast
import copy
import inspect
import logging
from types import CodeType
from typing import Dict, FrozenSet, Iterator, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger("Ouroboros.ScopeSemantics")

#: co_flags bit -> the kind it makes a code object, in precedence order.
_KIND_FLAGS: Tuple[Tuple[int, str], ...] = (
    (inspect.CO_ASYNC_GENERATOR, "async generator"),
    (inspect.CO_COROUTINE, "coroutine"),
    (inspect.CO_ITERABLE_COROUTINE, "coroutine"),
    (inspect.CO_GENERATOR, "generator"),
)

#: How a code object resolves the names it uses, in lookup precedence.
_LOCAL, _CLOSURE, _GLOBAL = "local", "closure", "global"


def _resolution(code: CodeType) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for kind, names in ((_GLOBAL, code.co_names), (_CLOSURE, code.co_freevars),
                        (_LOCAL, code.co_cellvars), (_LOCAL, code.co_varnames)):
        out.update(dict.fromkeys(names, kind))
    return out


def kind_of(code: CodeType) -> str:
    return next((k for flag, k in _KIND_FLAGS if code.co_flags & flag), "function")


def _code_objects(code: CodeType) -> Iterator[CodeType]:
    yield code
    for const in code.co_consts:
        if isinstance(const, CodeType):
            yield from _code_objects(const)


def _compile(tree_or_source: Union[ast.AST, str], filename: str) -> Optional[CodeType]:
    try:
        return compile(tree_or_source, filename or "<scope>", "exec",
                       dont_inherit=True, optimize=0)
    except (SyntaxError, ValueError, TypeError, RecursionError):
        return None


def _qualname(code: CodeType) -> str:
    return getattr(code, "co_qualname", code.co_name)   # 3.11+, name before


def scopes(tree_or_source: Union[ast.AST, str], filename: str = "",
           ) -> Optional[Dict[str, List[CodeType]]]:
    """Every code object of the module by qualname (in definition order), or
    None when it does not compile."""
    module = _compile(tree_or_source, filename)
    if module is None:
        return None
    out: Dict[str, List[CodeType]] = {}
    for c in _code_objects(module):
        out.setdefault(_qualname(c), []).append(c)
    return out


def _same_semantics(before: CodeType, after: CodeType) -> bool:
    if kind_of(before) != kind_of(after):
        return False
    was, now = _resolution(before), _resolution(after)
    return all(was.get(name) == how for name, how in now.items())


def function_kinds(source: str, filename: str = "") -> Dict[str, FrozenSet[str]]:
    """``{qualname: kinds}`` for every function in *source* (a name defined
    more than once can carry several kinds). ``{}`` when it does not compile."""
    module = _compile(source, filename)
    if module is None:
        return {}
    out: Dict[str, set] = {}
    for c in _code_objects(module):
        if c is not module and not _qualname(c).endswith(("<lambda>", "<genexpr>",
                                                          "<listcomp>", "<setcomp>",
                                                          "<dictcomp>")):
            out.setdefault(_qualname(c), set()).add(kind_of(c))
    return {k: frozenset(v) for k, v in out.items()}


def removal_is_inert(tree: ast.Module, block: Sequence[ast.stmt], start: int,
                     filename: str = "") -> bool:
    """Whether deleting ``block[start:]`` -- a statement list inside *tree* --
    leaves every scope's kind and bindings exactly as they are."""
    try:
        before = scopes(tree, filename)
        if before is None or not (0 <= start < len(block)):
            return False
        memo: dict = {}
        clone = copy.deepcopy(tree, memo)
        twin = memo.get(id(block))
        if not isinstance(twin, list):
            return False
        del twin[start:]
        if not twin:
            twin.append(ast.Pass())        # a block cannot be empty
        ast.fix_missing_locations(clone)
        after = scopes(clone, filename)
        if after is None:
            return False
        for name, survivors in after.items():
            originals = before.get(name, [])
            # A qualname defined several times pairs in definition order; a
            # survivor with no original means the removal reshaped the scopes.
            if len(survivors) > len(originals):
                return False
            if not all(_same_semantics(b, a) for b, a in zip(originals, survivors)):
                return False
        return True
    except Exception:  # noqa: BLE001 — doubt keeps the code
        logger.debug("[ScopeSemantics] removal check faulted for %s", filename,
                     exc_info=True)
        return False


__all__ = ["function_kinds", "kind_of", "removal_is_inert", "scopes"]
