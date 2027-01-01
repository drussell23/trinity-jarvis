"""Third-party libraries are quieted the way each supports.

"The following layers were not sharded: encoder.layer.*..." was printed at
every model load in every boot. The cause was in JARVIS: to quiet
transformers, three places set a level on ``transformers.modeling_utils`` --
and transformers 4.57's ``from_pretrained`` reads that logger's own level;
at WARNING or above it verifies a tensor-parallel plan no model here has and
reports every layer. (The level set on ``transformers`` itself never held:
the library resets its root logger when it is imported.)

Measured, all-MiniLM-L6-v2: untouched -> no report; levels on its loggers ->
the report; ``TRANSFORMERS_VERBOSITY=error`` -> no report, library at ERROR.
"""
from __future__ import annotations

import ast
import logging
import subprocess
import sys
import types
from pathlib import Path
from typing import List

import pytest

from backend.core import library_logging as ll

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def clean(monkeypatch):
    monkeypatch.delenv("TRANSFORMERS_VERBOSITY", raising=False)
    monkeypatch.delitem(sys.modules, "transformers", raising=False)
    monkeypatch.delitem(sys.modules, "transformers.utils", raising=False)
    names = ("transformers", "transformers.modeling_utils", "speechbrain", "urllib3", "a_plain_library")
    before = {name: logging.getLogger(name).level for name in names}
    yield
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)


def test_a_plain_library_gets_its_level_and_transformers_gets_no_level_on_any_logger(clean, monkeypatch):
    import os
    ll.quiet_libraries({"a_plain_library": logging.ERROR, "urllib3": logging.WARNING,
                        "transformers": logging.ERROR, "transformers.modeling_utils": logging.ERROR})
    assert logging.getLogger("a_plain_library").level == logging.ERROR
    assert logging.getLogger("urllib3").level == logging.WARNING
    # The logger whose level switches the "not sharded" report on is left with none...
    assert logging.getLogger("transformers.modeling_utils").level == logging.NOTSET
    assert logging.getLogger("transformers").level == logging.NOTSET
    # ...and the library is quieted through its own switch, read when it is imported.
    assert os.environ["TRANSFORMERS_VERBOSITY"] == "error"


def test_the_operators_own_verbosity_stands_and_the_quietest_level_asked_wins(clean, monkeypatch):
    import os
    ll.quiet_libraries({"transformers": logging.WARNING, "transformers.modeling_utils": logging.ERROR})
    assert os.environ["TRANSFORMERS_VERBOSITY"] == "error"
    monkeypatch.setenv("TRANSFORMERS_VERBOSITY", "info")
    ll.quiet_libraries({"transformers": logging.ERROR})
    assert os.environ["TRANSFORMERS_VERBOSITY"] == "info"


def test_a_transformers_already_imported_is_told_through_its_own_api(clean, monkeypatch):
    told: List[int] = []
    library = types.ModuleType("transformers")
    utils = types.ModuleType("transformers.utils")
    utils.logging = types.SimpleNamespace(set_verbosity=told.append)
    library.utils = utils
    monkeypatch.setitem(sys.modules, "transformers", library)
    monkeypatch.setitem(sys.modules, "transformers.utils", utils)
    ll.quiet_libraries({"transformers": logging.ERROR})
    assert told == [logging.ERROR] and logging.getLogger("transformers").level == logging.NOTSET


def test_quieting_never_raises(clean, monkeypatch):
    def broken(level: int) -> None:
        raise RuntimeError("the library changed its API")
    monkeypatch.setitem(ll._OWN_VERBOSITY, "transformers", broken)
    ll.quiet_libraries({"transformers": logging.ERROR, "a_plain_library": logging.ERROR})
    assert logging.getLogger("a_plain_library").level == logging.ERROR


@pytest.mark.parametrize("name", ["", "root"])
def test_the_programs_own_logger_is_no_library(clean, name):
    """``getLogger("")`` is the root: a level set there silences JARVIS itself
    (and, in the suite, every later test's warnings)."""
    root = logging.getLogger()
    before = root.level
    try:
        ll.quiet_libraries({name: logging.CRITICAL, "a_plain_library": logging.ERROR})
        assert root.level == before
        assert logging.getLogger("a_plain_library").level == logging.ERROR
    finally:
        root.setLevel(before)


def _levels_set_on_transformers(source: str) -> List[int]:
    """Lines where a level is set on a ``transformers`` logger by name:
    ``getLogger("transformers...").setLevel(...)``, or the same through a
    loop over names that include one."""
    tree = ast.parse(source)
    hits: List[int] = []

    def names_transformers(node: ast.AST) -> bool:
        return isinstance(node, ast.Constant) and isinstance(node.value, str) and (
            node.value == "transformers" or node.value.startswith("transformers."))

    def sets_level_on(call: ast.AST, named) -> bool:
        return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "setLevel"
                and isinstance(call.func.value, ast.Call)
                and getattr(call.func.value.func, "attr", getattr(call.func.value.func, "id", "")) == "getLogger"
                and call.func.value.args and named(call.func.value.args[0]))

    for node in ast.walk(tree):
        if sets_level_on(node, names_transformers):
            hits.append(node.lineno)
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) \
                and isinstance(node.iter, (ast.List, ast.Tuple)) and any(names_transformers(e) for e in node.iter.elts):
            target = node.target.id
            for inner in ast.walk(node):
                if sets_level_on(inner, lambda arg: isinstance(arg, ast.Name) and arg.id == target):
                    hits.append(inner.lineno)
    return hits


def test_the_detector_knows_the_shapes_that_switched_the_report_on():
    looped = ('import logging\nfor name in ["speechbrain", "transformers.modeling_utils"]:\n'
              '    logging.getLogger(name).setLevel(logging.ERROR)\n')
    direct = 'import logging\nlogging.getLogger("transformers").setLevel(40)\n'
    filtered = ('import logging\nfor name in ["transformers.modeling_utils"]:\n'
                '    logging.getLogger(name).addFilter(object())\n')
    assert _levels_set_on_transformers(looped) == [3] and _levels_set_on_transformers(direct) == [2]
    assert _levels_set_on_transformers(filtered) == []            # a filter is not a level


def test_no_first_party_code_sets_a_level_on_a_transformers_logger():
    tracked = subprocess.run(["git", "ls-files", "-z", "--", "backend/*.py", ":(glob)*.py"], cwd=REPO,
                             capture_output=True, check=True).stdout.decode().split("\0")
    offenders: List[str] = []
    for relative in filter(None, tracked):
        if relative == "backend/core/library_logging.py":
            continue
        try:
            source = (REPO / relative).read_text(errors="replace")
        except OSError:
            continue
        if "transformers" not in source or "setLevel" not in source:
            continue                                               # cannot contain the shape: not parsed
        try:
            offenders += [f"{relative}:{line}" for line in _levels_set_on_transformers(source)]
        except SyntaxError:
            continue
    assert not offenders, "quiet transformers through backend.core.library_logging:\n" + "\n".join(offenders)
