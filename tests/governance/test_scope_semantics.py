"""Unreachable code is deletable only when the compiler agrees it is inert.

Pins the deep_analysis "unreachable code" findings that the 30B acted on:
307fd3c0e4 (origin) deleted the `yield` keeping `raise ...` an async
generator, 46714f3fdf the `return` / `yield` empty-generator marker -- both
silently changed what their tests exercise.
"""
from __future__ import annotations

import ast
import textwrap

import pytest

from backend.core.ouroboros.governance.intake.sensors.deep_analysis_sensor import (
    _SourceCorpus,
    analyze_latent_defects,
)
from backend.core.ouroboros.governance.scope_semantics import (
    function_kinds,
    removal_is_inert,
    scopes,
)
from backend.core.ouroboros.governance.semantic_guardian import (
    SemanticGuardian,
    recommend_tier_floor,
)


def _src(text: str) -> str:
    return textwrap.dedent(text).lstrip("\n")


def _first_exit_block(tree: ast.Module):
    """``(block, index after the exit)`` of the first exit followed by code."""
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list):
            for i, stmt in enumerate(body[:-1]):
                if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                    return body, i + 1
    raise AssertionError("no exit followed by code")


def _inert(text: str) -> bool:
    tree = ast.parse(_src(text))
    block, start = _first_exit_block(tree)
    return removal_is_inert(tree, block, start)


@pytest.mark.parametrize("label,text", [
    ("empty async generator (46714f3fdf)", """
        async def _agen():
            return
            yield
    """),
    ("raising async generator (307fd3c0e4)", """
        class S:
            async def synthesize(self, view):
                raise RuntimeError("provider exploded")
                yield
    """),
    ("empty sync generator", """
        def g():
            return
            yield
    """),
    ("contextmanager body (6bc8a5fdeb)", """
        import contextlib
        @contextlib.contextmanager
        def held():
            raise OSError("busy")
            yield
    """),
    ("dead binding makes a name local", """
        x = 0
        def f():
            return x
            x = 1
    """),
])
def test_load_bearing_dead_code_is_not_inert(label, text):
    assert not _inert(text), label


@pytest.mark.parametrize("label,text", [
    ("dead call after return", """
        def f():
            return 1
            print("never")
    """),
    ("dead yield in a generator that yields anyway (77804983a3)", """
        def _bad_gen():
            yield 1
            raise RuntimeError("mid-iter")
            yield 2
    """),
    ("dead code after break", """
        def f(items):
            for i in items:
                break
                print(i)
    """),
    ("misplaced def after return (vision_ui_navigator.py:2121)", """
        def get_navigator():
            return 1

            def get_status(self):
                return {}
    """),
    ("dead read of a captured name", """
        def outer():
            x = 1
            def inner():
                return
                print(x)
            return inner
    """),
])
def test_genuinely_dead_code_is_inert(label, text):
    assert _inert(text), label


def test_uncompilable_source_is_never_inert():
    tree = ast.parse("def f():\n    return\n    print(1)\n")
    block, start = _first_exit_block(tree)
    assert removal_is_inert(tree, block, start)
    assert scopes("def f(:\n") is None
    assert not removal_is_inert(tree, block, 99)


def test_function_kinds_reads_the_compiler():
    kinds = function_kinds(_src("""
        def f(): return 1
        def g(): yield 1
        async def h(): return 1
        async def a(): yield 1
        class C:
            def m(self): pass
    """))
    assert kinds == {
        "f": {"function"}, "g": {"generator"}, "h": {"coroutine"},
        "a": {"async generator"}, "C": {"function"}, "C.m": {"function"},
    }
    assert function_kinds("def f(:\n") == {}


# ---------------------------------------------------------------------------
# DeepAnalysis: the sensor no longer reports load-bearing dead code
# ---------------------------------------------------------------------------


def _findings(tmp_path, text):
    path = tmp_path / "mod.py"
    path.write_text(_src(text), encoding="utf-8")
    out = analyze_latent_defects(repo_root=tmp_path,
                                 corpus=_SourceCorpus(tmp_path, only=[path]))
    return [f for f in out if f.evidence.get("subcategory") == "unreachable_code"]


def test_sensor_ignores_the_empty_generator_marker(tmp_path):
    assert _findings(tmp_path, """
        async def _agen():
            return
            yield  # pragma: no cover
    """) == []


def test_sensor_still_reports_dead_code(tmp_path):
    (hit,) = _findings(tmp_path, """
        def f():
            return 1
            print("never")
    """)
    assert hit.line == 3 and "after return on line 2" in hit.description


# ---------------------------------------------------------------------------
# SemanticGuardian: a function changing kind needs a person
# ---------------------------------------------------------------------------

_BEFORE = _src("""
    class ExplodingSynth:
        async def synthesize(self, view):
            raise RuntimeError("provider exploded")
            yield  # pragma: no cover
""")


def test_guardian_flags_the_landed_change():
    after = "".join(ln for ln in _BEFORE.splitlines(keepends=True)
                    if ln.strip() != "yield  # pragma: no cover")
    assert after != _BEFORE
    findings = SemanticGuardian().inspect(
        file_path="tests/voice/test_karen_boot_briefing.py",
        old_content=_BEFORE, new_content=after,
    )
    (hit,) = [f for f in findings if f.pattern == "function_kind_changed"]
    assert hit.severity == "hard"
    assert "ExplodingSynth.synthesize (async generator -> coroutine)" in hit.message
    assert recommend_tier_floor([hit]) == "approval_required"


def test_guardian_is_quiet_when_kinds_hold():
    after = _BEFORE.replace('"provider exploded"', '"provider exploded!"')
    findings = SemanticGuardian().inspect(
        file_path="m.py", old_content=_BEFORE, new_content=after,
    )
    assert not [f for f in findings if f.pattern == "function_kind_changed"]


def test_guardian_ignores_new_and_removed_functions():
    findings = SemanticGuardian().inspect(
        file_path="m.py", old_content="def a():\n    return 1\n",
        new_content="async def b():\n    yield 1\n",
    )
    assert not [f for f in findings if f.pattern == "function_kind_changed"]
