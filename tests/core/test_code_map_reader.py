"""The code map's reader: every call points at the full name of what it calls."""
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from backend.core.code_map import reader


def _read(source, path="pkg/mod.py"):
    return reader.read(textwrap.dedent(source), path)


def _uses(module, kind=reader.CALLS):
    return [(r.source, r.target) for r in module.references if r.kind == kind]


@pytest.mark.parametrize("path, name", [("a/b.py", "a.b"), ("a/__init__.py", "a"), ("a\\b.py", "a.b"), ("x.py", "x"),
                                        ("__init__.py", "__init__")])
def test_a_file_has_the_name_it_is_imported_by(path, name):
    assert reader.module_name(path) == name


def test_what_a_file_defines_with_its_lines_and_first_doc_line():
    found = _read('''\
        """The top.

        More."""
        LIMIT = 1
        class A:
            size = 2
            def run(self):
                """Runs."""
                inner = 3
        async def go():
            def deep(): pass
        ''').symbols
    assert [(s.name, s.kind, s.line, s.end_line, s.doc) for s in sorted(found, key=lambda s: s.line)] == [
        ("pkg.mod", "module", 1, 12, "The top."), ("pkg.mod.LIMIT", "variable", 4, 4, ""),
        ("pkg.mod.A", "class", 5, 9, ""), ("pkg.mod.A.size", "variable", 6, 6, ""),
        ("pkg.mod.A.run", "method", 7, 9, "Runs."), ("pkg.mod.go", "function", 10, 11, ""),
        ("pkg.mod.go.deep", "function", 11, 11, "")]


def test_calls_within_a_file():
    assert _uses(_read('''
        def helper(): pass
        class A:
            def run(self):
                helper()
                self.stop()
                A.make()
            def stop(self): pass
            @classmethod
            def make(cls): cls.stop()
            @staticmethod
            def loose(thing): thing.stop()
        helper()
        ''')) == [("pkg.mod.A.run", "pkg.mod.helper"), ("pkg.mod.A.run", "pkg.mod.A.stop"),
                  ("pkg.mod.A.run", "pkg.mod.A.make"), ("pkg.mod.A.make", "pkg.mod.A.stop"),
                  ("pkg.mod.A.loose", "?.stop"), ("pkg.mod", "pkg.mod.helper")]


def test_calls_through_every_kind_of_import():
    assert _uses(_read('''
        import os.path
        import a.b as short
        from x.y import thing, other as another
        from . import near
        from ..up import far
        def f():
            from late import later
            os.path.join(); short.go(); thing(); another.go(); near.go(); far(); later()
        ''', "pkg/sub/mod.py")) == [("pkg.sub.mod.f", t) for t in (
        "os.path.join", "a.b.go", "x.y.thing", "x.y.other.go", "pkg.sub.near.go", "pkg.up.far", "late.later")]


def test_dots_in_a_package_count_from_the_package_itself():
    module = _read("from .a import b\nfrom ..c import d\nfrom . import e\n", "pkg/sub/__init__.py")
    assert module.aliases == {"pkg.sub.b": "pkg.sub.a.b", "pkg.sub.d": "pkg.c.d", "pkg.sub.e": "pkg.sub.e"}


def test_what_is_imported_and_what_is_passed_on():
    module = _read("import os.path\nfrom a import b as c\nfrom d import *\ndef f():\n    from late import later\n")
    assert _uses(module, reader.IMPORTS) == [("pkg.mod", "os.path"), ("pkg.mod", "a.b"), ("pkg.mod", "d"),
                                             ("pkg.mod.f", "late.later")]
    assert module.aliases == {"pkg.mod.c": "a.b"}


def test_bases_and_super():
    module = _read('''
        from x import Base
        class A(Base[int], metaclass=Meta): 
            def run(self):
                super().run()
                def later(): super().stop()
        class B:
            def run(self): super().run()
        ''')
    assert _uses(module, reader.INHERITS) == [("pkg.mod.A", "x.Base")]
    assert _uses(module) == [("pkg.mod.A.run", "x.Base.run"), ("pkg.mod.A.run.later", "x.Base.stop"),
                             ("pkg.mod.B.run", "?.run")]


def test_a_base_that_is_made_on_the_spot_is_not_known():
    module = _read("""\
        class A(make()):
            def run(self):
                super().run()
        """)
    assert _uses(module, reader.INHERITS) == [] and ("pkg.mod.A.run", "?.run") in _uses(module)


def test_a_name_used_for_something_else_here_is_not_the_import():
    assert _uses(_read('''
        from x import job
        def f(job): job.go(); job()
        def g():
            job = make()
            job.go()
        def h(*job, **rest): job.go(); rest.go()
        later = lambda job: job.go()
        sure = lambda: job.go()
        ''')) == [("pkg.mod.f", "?.go"), ("pkg.mod.g", "?.go"), ("pkg.mod.h", "?.go"), ("pkg.mod.h", "?.go"),
                  ("pkg.mod", "?.go"), ("pkg.mod", "x.job.go")]


def test_an_import_wins_over_the_none_that_stands_in_for_it():
    source = "try:\n    from x import job\nexcept ImportError:\n    job = None\njob()\n"
    assert _uses(_read(source)) == [("pkg.mod", "x.job")]


def test_a_class_does_not_lend_its_names_to_its_methods():
    assert _uses(_read('''
        def size(): pass
        class A:
            def size(self): pass
            now = size()
            def run(self): size()
        ''')) == [("pkg.mod.A", "pkg.mod.A.size"), ("pkg.mod.A.run", "pkg.mod.size")]


def test_decorators_defaults_and_bases_run_where_the_definition_stands():
    assert sorted(_uses(_read('''
        from x import mark, base, cost
        @mark(1)
        def f(a=cost()): pass
        class A(base()): pass
        '''))) == [("pkg.mod", "x.base"), ("pkg.mod", "x.cost"), ("pkg.mod", "x.mark")]


def test_a_chain_of_unknowns_stays_unknown():
    assert _uses(_read("def f(a):\n    a.b.c()\n    print()\n    (a or 1).go()\n")) == [
        ("pkg.mod.f", "?.c"), ("pkg.mod.f", "?.go")]


def test_a_file_python_refuses_is_refused():
    with pytest.raises(SyntaxError):
        _read("def (:")


def test_reading_loads_nothing_but_the_standard_library():
    code = ("import sys; import backend.core.code_map.reader; "
            "print([m for m in ('torch','transformers','sentence_transformers','fastembed','networkx','chromadb','numpy') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=30,
                         cwd=Path(__file__).resolve().parents[2])
    assert out.stdout.strip() == "[]", out.stderr
