"""What this repository's own config collects can be collected: every
marker a test file uses is declared in the one registry, and a root-level
script is withheld before anything imports it.

Under ``--strict-markers`` (pytest.ini) an undeclared marker is not a warning:
it is a collection ERROR for the whole file, and every test in it stops
running. ``tests/governance/test_link_transport.py`` and
``test_link_certs_runner.py`` -- the Body/Engine link's transport and its TLS
certificates -- wore an undeclared ``@pytest.mark.socket`` from 2026-08-14 to
2026-11-30, and none of their tests ran under this repository's own config.

This reads the registry from the running config (pytest.ini plus what
plugins register: ``asyncio``, ``timeout``, pytest's own ``parametrize``...)
and every tracked test file this config would collect, and names each use of a
marker nobody declared -- in source, not by collecting: a file that cannot be
collected cannot report itself.
"""
from __future__ import annotations

import ast
import fnmatch
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterator, List, Set, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _declared(config: pytest.Config) -> Set[str]:
    """Marker names the running config knows: ``name: help`` and
    ``name(args): help`` lines alike."""
    return {line.split(":", 1)[0].split("(", 1)[0].strip() for line in config.getini("markers")}


def _collected_files(config: pytest.Config) -> List[Path]:
    """The tracked files this config collects (``testpaths``, ``python_files``,
    ``norecursedirs``) -- tracked, because ``tests/conftest.py`` drops an
    untracked file from collection anyway."""
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", *config.getini("testpaths")],
                            capture_output=True, check=True).stdout.decode().split("\0")
    names, skip = config.getini("python_files"), config.getini("norecursedirs")
    out = []
    for rel in filter(None, listed):
        path = Path(rel)
        if not any(fnmatch.fnmatch(path.name, pattern) for pattern in names):
            continue
        if any(fnmatch.fnmatch(part, pattern) for part in path.parts[:-1] for pattern in skip):
            continue
        out.append(ROOT / path)
    return out


def marker_uses(source: str) -> Iterator[Tuple[str, int]]:
    """``(marker, line)`` for every ``pytest.mark.<marker>`` the code itself
    uses -- through ``import pytest [as p]`` or ``from pytest import mark
    [as m]``; a marker named in a string or a docstring is not a use."""
    tree = ast.parse(source)
    modules, marks = {"pytest"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == "pytest")
        elif isinstance(node, ast.ImportFrom) and node.module == "pytest":
            marks.update(a.asname or a.name for a in node.names if a.name == "mark")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        owner = node.value
        via_module = (isinstance(owner, ast.Attribute) and owner.attr == "mark"
                      and isinstance(owner.value, ast.Name) and owner.value.id in modules)
        via_mark = isinstance(owner, ast.Name) and owner.id in marks
        if via_module or via_mark:
            yield node.attr, node.lineno


#: Every use reached through ``pytest.mark`` or a bare ``mark`` reads, in the
#: text, as ``mark.<name>``; only ``mark`` imported under another name can
#: hide one. So a file is PARSED only when its text names a marker nobody
#: declared, or renames ``mark`` -- the rest cannot hold an undeclared use,
#: and parsing all ~4,500 files is what made this check slow.
_NAMED = re.compile(r"\bmark\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)")
_RENAMED = re.compile(r"\bimport\b[^\n]*\bmark\s+as\b")


def undeclared_uses(files: List[Path], declared: Set[str]) -> List[str]:
    """``path:line @pytest.mark.<name>`` for each use of a marker not in
    *declared*. A file that cannot be read or parsed is skipped: it fails
    its own collection, loudly."""
    found = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
            if not (set(_NAMED.findall(source)) - declared or _RENAMED.search(source)):
                continue
            uses = list(marker_uses(source))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        shown = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
        found += [f"{shown}:{line} @pytest.mark.{name}" for name, line in uses if name not in declared]
    return found


def test_every_marker_a_test_file_uses_is_declared(pytestconfig):
    files = _collected_files(pytestconfig)
    assert len(files) > 100, "the files this config collects were not found"
    undeclared = undeclared_uses(files, _declared(pytestconfig))
    assert not undeclared, ("markers no registry declares -- every test in these files stops "
                            "running under --strict-markers; declare them in pytest.ini:\n  "
                            + "\n  ".join(undeclared))


def test_the_registry_is_strict_and_knows_the_markers_this_suite_is_built_on(pytestconfig):
    assert pytestconfig.getoption("strict_markers") or "--strict-markers" in pytestconfig.getini("addopts")
    assert {"socket", "pty", "native", "asyncio", "parametrize", "timeout"} <= _declared(pytestconfig)


@pytest.mark.parametrize("source, uses", [
    ("import pytest\n@pytest.mark.socket\ndef t(): pass\n", [("socket", 2)]),
    ("import pytest as p\n@p.mark.slow\n@p.mark.timeout(5)\ndef t(): pass\n", [("slow", 2), ("timeout", 3)]),
    ("from pytest import mark\npytestmark = [mark.e2e]\n", [("e2e", 2)]),
    ("from pytest import mark as m\n@m.vision\ndef t(): pass\n", [("vision", 2)]),
    ('"""use @pytest.mark.nothing like this"""\nx = "@pytest.mark.x"\n', []),
    ("import pytest\npytest.raises(ValueError)\nother.mark.thing\n", []),
])
def test_a_use_is_code_reaching_pytest_mark_never_a_string(source, uses):
    assert sorted(marker_uses(source)) == sorted(uses)


def test_a_renamed_mark_is_parsed_even_when_its_text_names_nothing_undeclared(tmp_path):
    hidden = tmp_path / "test_hidden.py"
    hidden.write_text("from pytest import mark as m\n@m.never_declared_here\ndef test_z(): pass\n")
    spaced = tmp_path / "test_spaced.py"
    spaced.write_text("import pytest\n@pytest.mark .never_declared_here\ndef test_w(): pass\n")
    assert undeclared_uses([hidden, spaced], {"slow"}) == [f"{hidden}:2 @pytest.mark.never_declared_here",
                                                           f"{spaced}:2 @pytest.mark.never_declared_here"]


def test_an_undeclared_marker_is_named_with_where_it_is(tmp_path):
    bad, good, broken = tmp_path / "test_bad.py", tmp_path / "test_good.py", tmp_path / "test_broken.py"
    bad.write_text("import pytest\n\n@pytest.mark.slow\n@pytest.mark.never_declared_here\ndef test_x(): pass\n")
    good.write_text("import pytest\n@pytest.mark.slow\ndef test_y(): pass\n")
    broken.write_text("def (:\n")
    assert undeclared_uses([bad, good, broken], {"slow"}) == [f"{bad}:4 @pytest.mark.never_declared_here"]


def test_the_files_checked_are_the_ones_this_config_collects(pytestconfig):
    files = {p.relative_to(ROOT).as_posix() for p in _collected_files(pytestconfig)}
    assert "tests/governance/test_link_transport.py" in files and "tests/test_collection_integrity.py" in files
    assert not any(f.startswith("docs/") for f in files)                     # the exercises have their own config
    assert all(Path(f).name.startswith("test_") or Path(f).name.endswith("_test.py") for f in files)


# -- the root files ------------------------------------------------------------------------------

def test_the_root_files_collect_and_no_withheld_script_is_imported():
    """``conftest.py`` withholds root scripts (no test of their own, or unsafe
    to import). 2026-11-30: it withheld them through ``collect_ignore``,
    which pytest never applies to a STARTING argument -- and ``testpaths``
    makes every root file one -- so ``test_connector.py`` ran ``sys.exit(1)``
    at import and ended the whole collection with an INTERNALERROR."""
    import conftest as root

    withheld = frozenset(root._resolve_root_ignores())
    assert withheld, "the root gate withholds nothing: its rule found no script"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "--color=no",
         "-o", "addopts=--strict-markers", "-o", "testpaths=test_*.py"],
        cwd=ROOT, capture_output=True, text=True, timeout=600)
    out = done.stdout + done.stderr
    assert "INTERNALERROR" not in out and done.returncode in (0, 5), out[-3000:]
    collected = {line.split("::", 1)[0] for line in done.stdout.splitlines() if "::" in line}
    assert collected and not (collected & withheld), sorted(collected & withheld)
