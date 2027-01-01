"""core.native_presence: a native part that is not built is said at boot, once, with what its
absence costs; one that is there says nothing; the check imports no extension and the boot goes on.

The parts and the "is it there" probes are fakes. The two tests that read the real manifest only
read (the manifest, the policy, the disk): nothing is imported as an extension, loaded or built.
"""
from __future__ import annotations

import ast
import asyncio
import dataclasses
import logging
import re
import sys
import textwrap
import types
from pathlib import Path
from typing import Any, List, Optional, Tuple

import pytest

from backend.core import native_presence as presence
from tests.support import ast_contract

REPO = Path(__file__).resolve().parents[2]
_REPO_FILE = re.compile(r"[\w./-]+/[\w.-]+\.py")


def _part(name: str, there: bool, unbuildable: str = "", asked: Optional[List[str]] = None) -> presence.Part:
    def why() -> str:
        if asked is not None:
            asked.append(name)
        return unbuildable
    return presence.Part(name, f"the {name} part", lambda: there, why, f"Python does {name}'s work (backend/x.py)")


# -- the check -----------------------------------------------------------------------------------

def test_a_missing_part_gives_its_sentence() -> None:
    found = presence.missing([_part("alpha", False, "cargo not found (install Rust)")])
    assert [m.part.name for m in found] == ["alpha"]
    assert found[0].sentence == ("The alpha part (alpha) is not built (cargo not found (install Rust)); "
                                 "without it, Python does alpha's work (backend/x.py).")


def test_a_part_the_kernel_can_build_here_says_that_it_will() -> None:
    (found,) = presence.missing([_part("alpha", False)])
    assert found.why == "the kernel builds it when its owner starts" and found.why in found.sentence


def test_a_part_that_is_there_gives_nothing_and_is_asked_nothing_more() -> None:
    asked: List[str] = []
    found = presence.missing([_part("alpha", True, asked=asked), _part("beta", False, asked=asked),
                              _part("gamma", True, asked=asked)])
    assert [m.part.name for m in found] == ["beta"] and asked == ["beta"]


def test_a_part_that_cannot_be_looked_for_is_never_taken_for_present() -> None:
    def broken() -> bool:
        raise OSError("unreadable")
    part = dataclasses.replace(_part("alpha", True), there=broken)
    with pytest.raises(OSError):                       # the kernel's step says it and the boot goes on
        presence.missing([part])
    with pytest.raises(OSError):
        asyncio.run(presence.said_at_boot(lambda text: None, lambda what, why: None, [part]))


def test_the_check_imports_nothing() -> None:
    before = set(sys.modules)
    presence.missing([_part("alpha", False, "no toolchain"), _part("beta", True)])
    assert set(sys.modules) == before


def test_the_check_of_the_real_manifest_imports_no_extension() -> None:
    """Looking for the real parts never imports one -- nor a native library that cannot share the
    kernel's process (``native_conflicts``)."""
    from backend.core import native_build, native_conflicts

    before = set(sys.modules)
    found = presence.missing()
    new = set(sys.modules) - before
    products = [make().expected for make in native_build.ARTIFACTS.values()]
    extensions = {p().name.split(".")[0] for p in products if p is not None and p().suffix in (".so", ".pyd")}
    assert extensions                                                    # the manifest does hold extensions
    forbidden = extensions | {native_conflicts.COREMLTOOLS, native_conflicts.TENSORFLOW, "sentencepiece"}
    assert not {name for name in new if name.split(".")[-1] in forbidden or name.split(".")[0] in forbidden}
    assert all(m.part.name in native_build.ARTIFACTS and m.why for m in found)


# -- what each sentence may say ------------------------------------------------------------------

def test_every_part_of_the_manifest_says_what_stands_in_for_it_and_where() -> None:
    from backend.core import native_build

    parts = presence.declared()
    assert [p.name for p in parts] == list(native_build.ARTIFACTS)
    assert set(presence.WITHOUT) == set(native_build.ARTIFACTS)          # none unsaid, none left behind
    for part in parts:
        assert part.without == presence.WITHOUT[part.name]
        named = _REPO_FILE.findall(part.without)
        assert named and all((REPO / path).is_file() for path in named), part.name


def test_a_part_the_table_does_not_know_still_says_so() -> None:
    assert "not written down" in presence.without("no-such-part")


def test_the_sentences_name_no_path_outside_the_repository(tmp_path) -> None:
    root = tmp_path / "checkout"
    manifest = types.SimpleNamespace(
        repo_root=lambda: root, built_on_this_system=lambda: True,
        can_build=lambda artifact: f"its sources are not here ({root / 'backend' / 'native_extensions'})")
    artifact = types.SimpleNamespace(name="jarvis-dsp-core", title="the audio DSP extension", product=lambda: None)
    (found,) = presence.missing([presence._of_manifest(manifest, artifact)])
    assert found.why == f"its sources are not here ({Path('backend') / 'native_extensions'})"
    for part in presence.declared():
        sentence = presence.Missing(part, found.why).sentence
        assert str(tmp_path) not in sentence and str(Path.home()) not in sentence and str(REPO) not in sentence
        assert not re.search(r"(^|[\s(])(/|~|[A-Za-z]:\\)", sentence), sentence


# -- the boot ------------------------------------------------------------------------------------

def _boot(parts: List[presence.Part]) -> Tuple[List[str], List[Tuple[str, str]], Tuple[presence.Missing, ...]]:
    warned: List[str] = []
    collected: List[Tuple[str, str]] = []
    found = asyncio.run(presence.said_at_boot(warned.append, lambda what, why: collected.append((what, why)), parts))
    return warned, collected, found


def test_the_boot_says_each_missing_part_once() -> None:
    parts = [_part("alpha", False, "built on the Mac"), _part("beta", True), _part("gamma", False, "built on the Mac"),
             _part("delta", False, "cargo not found")]
    warned, collected, found = _boot(parts)
    assert [m.part.name for m in found] == ["alpha", "gamma", "delta"]
    assert len(warned) == 1 and all(warned[0].count(m.sentence) == 1 for m in found)
    assert "beta" not in warned[0]
    assert collected == [("3 native parts are not built: alpha, gamma, delta", "built on the Mac; cargo not found")]


def test_a_system_the_parts_are_not_built_on_is_not_missing_them() -> None:
    asked: List[str] = []
    part = dataclasses.replace(_part("alpha", False, "built elsewhere", asked=asked), here=lambda: False)
    assert presence.missing([part]) == () and asked == []            # not missing, and not looked for
    assert _boot([part, _part("beta", True)]) == ([], [], ())         # nothing said, nothing in the health report
    manifest = types.SimpleNamespace(repo_root=lambda: REPO, can_build=lambda artifact: "built elsewhere",
                                     built_on_this_system=lambda: False)
    artifact = types.SimpleNamespace(name="jarvis-dsp-core", title="the audio DSP extension", product=lambda: None)
    assert presence.missing([presence._of_manifest(manifest, artifact)]) == ()


def test_the_manifest_says_which_system_native_parts_are_built_on(monkeypatch) -> None:
    from backend.core import native_build

    monkeypatch.setattr(native_build.sys, "platform", "linux")
    assert not native_build.built_on_this_system()
    monkeypatch.setattr(native_build.sys, "platform", "darwin")
    assert native_build.built_on_this_system()
    assert all(part.here is native_build.built_on_this_system for part in presence.declared())


def test_one_missing_part_is_one_part() -> None:
    _warned, collected, _found = _boot([_part("alpha", False, "cargo not found")])
    assert collected == [("1 native part is not built: alpha", "cargo not found")]


def test_the_boot_is_silent_when_every_part_is_there() -> None:
    assert _boot([_part("alpha", True), _part("beta", True)]) == ([], [], ())
    assert _boot([]) == ([], [], ())


def test_the_parts_are_looked_for_off_the_event_loop(monkeypatch) -> None:
    from backend.core import async_offload

    handed: List[Any] = []

    async def off_loop(fn: Any, *args: Any) -> Any:
        handed.append(fn)
        return fn(*args)
    monkeypatch.setattr(async_offload, "call_off_loop", off_loop)
    warned, _collected, found = _boot([_part("alpha", False, "cargo not found")])
    assert handed == [presence.missing] and len(warned) == 1 and len(found) == 1


# -- a build that is there and cannot be used ----------------------------------------------------

@pytest.mark.parametrize("why, level", [
    ("jarvis_dsp_core.abi3.so did not load (ImportError: no)", logging.WARNING),
    ("jarvis_dsp_core.abi3.so was refused: its fade is wrong", logging.WARNING),
    ("not built", logging.INFO),                       # the boot said it: not said twice as a problem
    ("JARVIS_DSP_NATIVE=off", logging.INFO),           # the operator's own word
])
def test_a_dsp_build_that_is_there_and_cannot_be_used_is_a_warning(monkeypatch, caplog, why: str, level: int) -> None:
    """The boot check reads the disk and imports nothing, so a product that is there and then
    does not load is the loader's to say: loudly, once."""
    from backend.audio import dsp_core

    dsp_core.reset_for_tests()
    monkeypatch.setattr(dsp_core, "_load", lambda: (None, why))
    try:
        with caplog.at_level(logging.INFO, logger=dsp_core.logger.name):
            assert dsp_core.native() is None and dsp_core.native() is None
    finally:
        dsp_core.reset_for_tests()
    said = [r for r in caplog.records if "not in use" in r.getMessage()]
    assert [r.levelno for r in said] == [level] and why in said[0].getMessage()


def _kernel_boot_step() -> ast.AST:
    """The kernel's small boot step at the head of Phase 0, parsed on its own."""
    kernel = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    assert kernel.count("await self._boot_body_services()") == 1         # run once a boot
    assert kernel.count("native_presence.said_at_boot(") == 1            # and the one place that says it
    begin, end = kernel.index("    async def _boot_body_services"), kernel.index("    async def _stop_body_services")
    return ast.parse(textwrap.dedent(kernel[begin:end]))


def test_the_kernel_says_it_once_at_boot_in_its_log_and_its_health_report() -> None:
    """One call, in the small step at the head of Phase 0: a warning in the kernel's log and an
    entry in the startup issue collector (the health report). The boot is not refused: the step
    is one of those ``_boot_body_services`` runs each on its own."""
    boot = _kernel_boot_step()
    step = ast_contract.function_named(boot, "native_parts")
    (said,) = ast_contract.calls_to(step, "said_at_boot")
    warn, collect = said.args
    assert ast.unparse(warn) == "self.logger.warning"
    (add,) = ast_contract.calls_to(collect, "add_warning")
    assert ast.unparse(add.args[1]) == "IssueCategory.SYSTEM" and ast_contract.keyword_argument(add, "suggestion")
    ast_contract.assert_assigned_from(step, target="issues", expected="get_startup_issue_collector()")
    (each,) = [node for node in ast.walk(boot) if isinstance(node, ast.For)]
    assert "native_parts" in ast.unparse(each.iter)
    (guarded,) = [node for node in each.body if isinstance(node, ast.Try)]
    assert ast.unparse(guarded.handlers[0].type) == "Exception"          # a check that breaks is logged; the boot goes on
