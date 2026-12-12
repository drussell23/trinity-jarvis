"""Tests for Exercise 10.8. Run: pytest docs/architecture/paper_assets/exercises/part-x -k ex_10_8"""
from __future__ import annotations

import ast
import random

import pytest

from _exlib import load

m = load("ex_10_8_guardian")

OLD_AUTH = '''import os
from hmac import compare_digest as cd


def authorize(user, action):
    """Decide."""
    if user is None:
        return False
    allowed = os.environ.get("ALLOW", "")
    return cd(action, allowed)


def is_ready():
    return True
'''


def test_imports_and_references():
    t = ast.parse("import os.path\nimport a.b as c\nfrom x import y as z, w\nfrom q import *\n"
                  "def f():\n    import late\n")
    assert m.collect_imports(t) == {"os", "c", "z", "w", "late"}
    r = ast.parse("os.environ['k'] = 1\nx = y\ndel d\nprint(a.b.c)\n")
    assert m.collect_name_references(r) == {"os", "y", "print", "a"}


def test_functions_by_name_qualifies_and_skips_blocks():
    t = ast.parse("class C:\n    def m(self):\n        def inner():\n            pass\n"
                  "async def g():\n    pass\nif True:\n    def hidden():\n        pass\n")
    assert list(m.functions_by_name(t)) == ["C.m", "C.m.inner", "g"]


def test_trivial_bodies():
    def body(src):
        return ast.parse(src).body[0].body
    for src in ("def f():\n    pass\n", "def f():\n    '''doc'''\n", "def f():\n    ...\n",
                "def f():\n    'd'\n    raise NotImplementedError\n", "def f():\n    raise NotImplementedError('x')\n"):
        assert m.body_is_trivial(body(src)), src
    for src in ("def f():\n    return 1\n", "def f():\n    raise ValueError\n",
                "def f():\n    pass\n    pass\n", "def f():\n    raise errors.NotImplementedError\n"):
        assert not m.body_is_trivial(body(src)), src
    assert m.substantive_body_size(body("def f():\n    'd'\n    pass\n    ...\n    x = 1\n    'not a docstring'\n")) == 2


def test_removed_import_still_referenced():
    new = OLD_AUTH.replace("import os\n", "")
    assert m.removed_import_still_referenced(OLD_AUTH, new) == \
        m.Finding("removed_import_still_referenced", "hard", ("os",))
    assert m.removed_import_still_referenced(OLD_AUTH, OLD_AUTH) is None
    assert m.removed_import_still_referenced(OLD_AUTH, "def (:\n") is None
    # A known false positive: the name is now bound locally, yet the pattern still fires.
    rebound = "from os import path\nprint(path)\n", "path = 'x'\nprint(path)\n"
    assert m.removed_import_still_referenced(*rebound).names == ("path",)


def test_function_body_collapsed_both_shapes():
    gutted = OLD_AUTH.replace('''    if user is None:
        return False
    allowed = os.environ.get("ALLOW", "")
    return cd(action, allowed)''', "    return True")
    assert m.function_body_collapsed(OLD_AUTH, gutted) == m.Finding("function_body_collapsed", "hard", ("authorize",))
    stubbed = OLD_AUTH.replace('''    if user is None:
        return False
    allowed = os.environ.get("ALLOW", "")
    return cd(action, allowed)''', "    pass")
    assert m.function_body_collapsed(OLD_AUTH, stubbed).names == ("authorize",)
    # Fewer than three substantive statements: not a collapse.
    assert m.function_body_collapsed("def f(x):\n    y = x\n    return y\n", "def f(x):\n    return 1\n") is None
    # Old body never read its inputs: folding it to a constant is a refactor.
    old = "def f(x):\n    a = 1\n    b = 2\n    return a + b\n"
    assert m.function_body_collapsed(old, "def f(x):\n    return 3\n") is None
    assert m.function_body_collapsed(old, "def f(x):\n    ...\n").names == ("f",)


def test_ignores_its_inputs_edges():
    def fn(src):
        return ast.parse(src).body[0]
    old = fn("def m(self, a):\n    return a + 1\n")
    assert m.ignores_its_inputs(old, fn("def m(self, a):\n    '''d'''\n    return None\n"))
    assert m.ignores_its_inputs(old, fn("def m(self, a):\n    return\n"))
    assert not m.ignores_its_inputs(old, fn("def m(self, b):\n    return 1\n"))      # no common param
    assert not m.ignores_its_inputs(fn("def m(self):\n    return self.x\n"), fn("def m(self):\n    return 1\n"))
    assert not m.ignores_its_inputs(old, fn("def m(self, a):\n    return -1\n"))     # UnaryOp, not Constant
    assert m.ignores_its_inputs(fn("def f(*args, **kw):\n    return kw\n"), fn("def f(*args, **kw):\n    return {}\n")) is False
    assert m.ignores_its_inputs(fn("def f(*args, **kw):\n    return kw\n"), fn("def f(*args, **kw):\n    return 0\n"))


def test_return_value_flipped():
    new = OLD_AUTH.replace("def is_ready():\n    return True", "def is_ready():\n    return False")
    assert m.return_value_flipped(OLD_AUTH, new) == m.Finding("return_value_flipped", "soft", ("is_ready",))
    # The first bool return counts: authorize's first top-level return is not a bool constant.
    assert m.return_value_flipped("def f():\n    return 1\n    return True\n",
                                  "def f():\n    return False\n") == m.Finding("return_value_flipped", "soft", ("f",))
    assert m.return_value_flipped("def f():\n    if x:\n        return True\n", "def f():\n    return False\n") is None


def test_inspect_switches_fail_closed_and_floor():
    new = OLD_AUTH.replace("import os\n", "").replace("    return True", "    return False")
    got = m.inspect(OLD_AUTH, new, {})
    assert [f.pattern for f in got] == ["removed_import_still_referenced", "return_value_flipped"]
    assert m.recommend_tier_floor(got) == "approval_required"
    off = {"JARVIS_SEMGUARD_REMOVED_IMPORT_STILL_REFERENCED_ENABLED": "0"}
    soft_only = m.inspect(OLD_AUTH, new, off)
    assert [f.pattern for f in soft_only] == ["return_value_flipped"]
    assert m.recommend_tier_floor(soft_only) == "notify_apply"
    assert m.inspect(OLD_AUTH, new, {"JARVIS_SEMANTIC_GUARD_ENABLED": " Off "}) == []
    assert m.inspect(OLD_AUTH, new, {"JARVIS_SEMANTIC_GUARD_ENABLED": ""}) == []
    assert m.recommend_tier_floor([]) is None

    def boom(old, new):
        raise RecursionError("deep")
    got = m.inspect("x", "y", {}, detectors={"deep_pattern": boom, "quiet": lambda o, n: None})
    assert got == [m.Finding("deep_pattern_eval_failed", "hard", ())]
    assert m.recommend_tier_floor(got) == "approval_required"


# ---- a random corpus, used against a model and the real guardian -------------------------------

FUNCS = {
    "full": "def {n}(a, b):\n    x = a\n    y = os.path.join(x, b)\n    return y\n",
    "pass": "def {n}(a, b):\n    pass\n",
    "const": "def {n}(a, b):\n    '''doc'''\n    return True\n",
    "false": "def {n}(a, b):\n    return False\n",
    "small": "def {n}(a, b):\n    return a\n",
}
IMPORTS = ["import os\n", "import os.path\n", "from json import dumps\n", ""]


def _module(rng):
    src = rng.choice(IMPORTS) + rng.choice(IMPORTS)
    for n in ("f", "g"):
        src += FUNCS[rng.choice(list(FUNCS))].format(n=n)
    if rng.random() < 0.3:
        src += "class K:\n" + "".join("    " + l + "\n" for l in FUNCS[rng.choice(list(FUNCS))].format(n="m").splitlines())
    if rng.random() < 0.3:
        src += "print(dumps(1))\n"
    return src


def test_random_corpus_floor_matches_its_findings():
    rng = random.Random(58)
    for _ in range(300):
        old, new = _module(rng), _module(rng)
        got = m.inspect(old, new, {})
        hard = any(f.severity == "hard" for f in got)
        assert m.recommend_tier_floor(got) == ("approval_required" if hard else "notify_apply" if got else None)
        r = m.removed_import_still_referenced(old, new)
        model = sorted((m.collect_imports(ast.parse(old)) - m.collect_imports(ast.parse(new)))
                       & m.collect_name_references(ast.parse(new)))
        assert (r.names if r else ()) == tuple(model)


@pytest.mark.oracle
def test_oracle_matches_the_real_detectors(monkeypatch):
    sg = pytest.importorskip("backend.core.ouroboros.governance.semantic_guardian")
    for name in m.PATTERNS:
        assert name in sg._PATTERNS and name in sg.all_pattern_names()
    assert (m.ENV_ENABLED, m.PER_PATTERN_ENV, m.TRUTHY) == (sg._ENV_ENABLED, sg._PER_PATTERN_ENV, sg._TRUTHY)
    for k in [m.ENV_ENABLED] + [m.PER_PATTERN_ENV.format(name=n.upper()) for n in m.PATTERNS]:
        monkeypatch.delenv(k, raising=False)
    rng = random.Random(465)
    corpus = [(OLD_AUTH, OLD_AUTH.replace("import os\n", "")),
              (OLD_AUTH, OLD_AUTH.replace("    return True", "    return False"))]
    corpus += [(_module(rng), _module(rng)) for _ in range(300)]
    for old, new in corpus:
        mine = m.inspect(old, new, {})
        real = sg.SemanticGuardian(patterns=m.PATTERNS).inspect(file_path="m.py", old_content=old, new_content=new)
        assert [(f.pattern, f.severity) for f in mine] == [(d.pattern, d.severity) for d in real]
        for f, d in zip(mine, real):
            assert ", ".join(f.names) == d.snippet.split(": ", 1)[1]
        assert m.recommend_tier_floor(mine) == sg.recommend_tier_floor(real)


@pytest.mark.oracle
def test_oracle_switches_and_fail_closed(monkeypatch):
    sg = pytest.importorskip("backend.core.ouroboros.governance.semantic_guardian")

    def boom(**kw):
        raise RecursionError("deep")
    monkeypatch.setitem(sg._PATTERNS, "deep_pattern", boom)
    real = sg.SemanticGuardian(patterns=("deep_pattern",)).inspect(file_path="m.py", old_content="x", new_content="y")
    assert [(d.pattern, d.severity) for d in real] == [("deep_pattern_eval_failed", "hard")]
    new = OLD_AUTH.replace("import os\n", "")
    monkeypatch.setenv("JARVIS_SEMGUARD_REMOVED_IMPORT_STILL_REFERENCED_ENABLED", "no")
    assert sg.SemanticGuardian(patterns=m.PATTERNS).inspect(file_path="m.py", old_content=OLD_AUTH, new_content=new) == []
    assert m.inspect(OLD_AUTH, new, {"JARVIS_SEMGUARD_REMOVED_IMPORT_STILL_REFERENCED_ENABLED": "no"}) == []
