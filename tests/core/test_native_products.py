"""The native parts the tests run are made current before any test runs (tests/native_products.py).

A fresh worktree skipped every test of the audio daemon and the DSP extension
-- there was no product -- and a tree with an older product tested the old
code. No compiler runs here: the artifacts are tmp_path files, and the
builder is the kernel's own (``backend.core.native_build``) over them, or a
scripted ``ensure``.
"""
from __future__ import annotations

import asyncio
import re
import sys
import types
from pathlib import Path
from typing import Any, List, Optional

import pytest

from backend.core import native_build as nb
from tests import native_products as npd


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("JARVIS_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("JARVIS_NATIVE_BUILD_NICE", "0")
    monkeypatch.setenv(nb.PRIORITY_ENV, "normal")
    monkeypatch.delenv(nb.MODE_ENV, raising=False)
    monkeypatch.delenv(npd.REQUIRED_ENV, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    nb.reset_builder()
    saved = (dict(npd._PREPARED), dict(npd._SKIPPED))      # the session's own preparation
    npd.reset()
    yield
    npd.reset()
    npd._PREPARED.update(saved[0])
    npd._SKIPPED.update(saved[1])


def artifact(tmp_path: Path, name: str = "thing", *, builds: bool = True) -> nb.Artifact:
    """An artifact whose build writes its product (or fails, *builds* False)."""
    pkg = tmp_path / name
    (pkg / "src").mkdir(parents=True, exist_ok=True)
    (pkg / "out").mkdir(exist_ok=True)
    (pkg / "src" / "main.swift").write_text("print(1)\n")

    def product() -> Optional[Path]:
        built = pkg / "out" / "product"
        return built if built.is_file() else None

    script = "echo ran >> runs.txt; " + ("printf built > out/product" if builds else "exit 3")
    return nb.Artifact(name=name, title=f"the {name}", product=product, sources=(pkg / "src",),
                       command=("sh", "-c", script), cwd=pkg, tools=("sh",))


def runs(a: nb.Artifact) -> int:
    log = a.cwd / "runs.txt"
    return len(log.read_text().splitlines()) if log.exists() else 0


def items(*marks: Any) -> List[Any]:
    """Collected items, each wearing the ``native`` marks given."""
    def item(names):
        return types.SimpleNamespace(iter_markers=lambda name: [types.SimpleNamespace(args=names)]
                                     if name == npd.MARKER and names else [])
    return [item(names) for names in marks]


def known(monkeypatch: pytest.MonkeyPatch, *artifacts: nb.Artifact) -> None:
    monkeypatch.setattr(nb, "ARTIFACTS", {a.name: (lambda a=a: a) for a in artifacts})


def outcome(name: str) -> BaseException:
    """What ``product(name)`` raised. A skip and a failure are both
    ``BaseException``s, so ``pytest.raises(pytest.fail.Exception)`` would let
    a skip escape and turn the test that expects a failure into a skip; here
    each test names the outcome it requires."""
    try:
        npd.product(name)
    except BaseException as raised:                 # noqa: BLE001 -- the outcome is the subject
        return raised
    raise AssertionError(f"product({name!r}) handed over a product")


def skipped(name: str, reason: str) -> None:
    raised = outcome(name)
    assert isinstance(raised, pytest.skip.Exception) and re.search(reason, str(raised)), repr(raised)


def failed(name: str, reason: str) -> None:
    raised = outcome(name)
    assert isinstance(raised, pytest.fail.Exception) and re.search(reason, str(raised)), repr(raised)


def test_the_declared_artifacts_are_those_the_collected_tests_wear():
    assert npd.declared(items(("b", "a"), (), ("a",))) == ["a", "b"]


def test_a_missing_product_is_built_by_the_kernels_builder_once_and_handed_to_tests(monkeypatch, tmp_path):
    thing = artifact(tmp_path)
    known(monkeypatch, thing)
    npd.prepare(items(("thing",), ("thing",)))
    npd.prepare(items(("thing",)))                                     # a second pass builds nothing
    assert runs(thing) == 1 and npd.product("thing") == thing.product()
    assert nb.stale_reason(thing) == ""                                # recorded as built from these sources
    assert npd.summary_lines() == ["thing: current -- built"]


def test_a_product_older_than_its_sources_is_rebuilt_not_tested(monkeypatch, tmp_path):
    thing = artifact(tmp_path)
    known(monkeypatch, thing)
    asyncio.run(nb.ensure(thing))
    (thing.cwd / "src" / "main.swift").write_text("print(2)\n")        # the tree moved on
    npd.prepare(items(("thing",)))
    assert runs(thing) == 2 and npd.product("thing") == thing.product()


def test_a_product_that_could_not_be_rebuilt_is_never_handed_to_a_test(monkeypatch, tmp_path):
    thing = artifact(tmp_path, builds=False)
    (thing.cwd / "out" / "product").write_text("an old build\n")        # there, but not from these sources
    known(monkeypatch, thing)
    npd.prepare(items(("thing",)))
    skipped("thing", "not built from this tree's sources: .*build failed: exit 3")
    assert npd.summary_lines()[0].startswith("thing: NOT CURRENT") and "1 test(s) skipped" in npd.summary_lines()[0]


def test_where_it_cannot_be_built_the_test_is_skipped_with_the_builders_reason(monkeypatch, tmp_path):
    thing = artifact(tmp_path)
    known(monkeypatch, thing)
    monkeypatch.setenv(nb.MODE_ENV, "off")
    npd.prepare(items(("thing",)))
    skipped("thing", "JARVIS_NATIVE_BUILD=off")
    assert runs(thing) == 0


def test_a_run_that_requires_the_native_parts_fails_instead_of_skipping(monkeypatch, tmp_path):
    thing = artifact(tmp_path, builds=False)
    known(monkeypatch, thing)
    monkeypatch.setenv(npd.REQUIRED_ENV, "1")
    npd.prepare(items(("thing",)))
    failed("thing", npd.REQUIRED_ENV)


def test_a_test_that_runs_an_artifact_it_did_not_declare_fails(monkeypatch, tmp_path):
    known(monkeypatch, artifact(tmp_path))
    failed("thing", r"pytest.mark.native\('thing'\)")


def test_a_declared_name_no_artifact_has_fails_rather_than_skips(monkeypatch, tmp_path):
    known(monkeypatch, artifact(tmp_path))
    npd.prepare(items(("thnig",)))
    failed("thnig", "no such artifact")


def test_the_builds_run_before_any_test_through_the_builders_ensure(monkeypatch, tmp_path):
    a, b = artifact(tmp_path, "a"), artifact(tmp_path, "b")
    known(monkeypatch, a, b)
    asked = []

    async def ensure(art):
        asked.append(art.name)
        return await nb.ensure(art)
    npd.prepare(items(("b",), ("a",)), ensure=ensure)
    assert asked == ["a", "b"]


def test_the_suites_that_run_native_parts_declare_them():
    root = Path(__file__).resolve().parents[1]
    for path, name in (("audio/test_mac_audio_link.py", "jarvis-audiod"), ("audio/test_turn_floor.py", "jarvis-audiod"),
                       ("audio/test_dsp_core.py", "jarvis-dsp-core")):
        assert f'pytestmark = pytest.mark.native("{name}")' in (root / path).read_text(), path
        assert name in nb.ARTIFACTS
