"""One statement of health for the header box and the checklist (``backend/core/health_snapshot``).

2026-12-27: the startup report's box said HEALTHY above a checklist that
said "Voice -- no voice engine can render JARVIS's voice".
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from backend.core import flight_check as fc
from backend.core import health_snapshot as hs

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh():
    hs.reset_for_tests()
    yield
    hs.reset_for_tests()


async def _never(_limit):
    raise AssertionError("not run")


def _report(*items):
    """A checklist report: (key, title, required, status)."""
    return fc.Report(tuple(
        fc.Result(fc.Item(key, title, title.lower(), _never, required=required), fc.Outcome(status, "found"), 0.1)
        for key, title, required, status in items), 0.5)


VOICE_DOWN = ("mind", "Answering", True, fc.Status.GO), ("voice", "Voice", False, fc.Status.NO_GO)


def test_a_clean_boot_with_a_voice_that_does_not_work_is_not_healthy():
    """The contradiction itself: no logged problem, an optional item that does not work."""
    hs.issues(0, 0, 0)
    snapshot = hs.checked(_report(*VOICE_DOWN))
    assert snapshot.level == hs.DEGRADED and snapshot.checklist == "limited"
    assert snapshot.summary() == "checklist limited: Voice"


@pytest.mark.parametrize("counts, items, level", [
    ((0, 0, 0), (), hs.HEALTHY),
    ((0, 0, 0), (("mind", "Answering", True, fc.Status.GO),), hs.HEALTHY),
    ((0, 0, 0), (("google", "Google", False, fc.Status.LIMITED),), hs.WARNINGS),
    ((0, 0, 0), (("google", "Google", False, fc.Status.SKIPPED),), hs.HEALTHY),
    ((0, 0, 3), (("mind", "Answering", True, fc.Status.GO),), hs.WARNINGS),
    ((0, 0, 3), VOICE_DOWN, hs.DEGRADED),
    ((0, 1, 0), (), hs.DEGRADED),
    ((0, 0, 0), (("mind", "Answering", True, fc.Status.NO_GO),), hs.DEGRADED),
    ((0, 0, 0), (("mind", "Answering", True, fc.Status.LIMITED),), hs.DEGRADED),     # required and not ok
    ((1, 0, 0), VOICE_DOWN, hs.CRITICAL),
])
def test_the_level_is_the_worse_of_the_boot_and_the_checklist(counts, items, level):
    hs.issues(*counts)
    assert hs.checked(_report(*items) if items else None).level == level


def test_an_item_found_working_later_changes_the_one_statement():
    hs.issues(0, 0, 0)
    hs.checked(_report(*VOICE_DOWN))
    seen = []
    stop = hs.subscribe(seen.append)
    after = hs.amended("voice", fc.Outcome(fc.Status.GO, "the audio service's voice is ready"), 0.2)
    assert after.level == hs.HEALTHY and after.checklist == "ready" and after.summary() == ""
    assert hs.current() is after and seen == [after] and after.seq > 0
    stop()
    hs.amended("voice", fc.Outcome(fc.Status.NO_GO, "gone again"))
    assert len(seen) == 1 and hs.current().level == hs.DEGRADED


def test_amending_an_item_no_report_holds_changes_nothing():
    before = hs.current()
    assert hs.amended("voice", fc.Outcome(fc.Status.GO, "ready")) is None and hs.current() is before
    hs.checked(_report(("mind", "Answering", True, fc.Status.GO)))
    assert hs.amended("voice", fc.Outcome(fc.Status.GO, "ready")) is None


def test_a_listener_that_fails_never_hides_health_from_the_others():
    seen = []

    def broken(_snapshot):
        raise RuntimeError("no")
    hs.subscribe(broken)
    hs.subscribe(seen.append)
    assert hs.issues(0, 2, 0).level == hs.DEGRADED and len(seen) == 1


def test_a_snapshot_is_never_changed_in_place():
    snapshot = hs.issues(0, 0, 1)
    with pytest.raises(Exception):
        snapshot.warnings = 0                                 # type: ignore[misc]
    hs.issues(0, 0, 0)
    assert snapshot.warnings == 1 and snapshot.level == hs.WARNINGS


# -- the kernel's two renderers and its checklist stand on it -----------------------------------------

def _kernel_functions():
    source = (REPO / "unified_supervisor.py").read_text()
    return {n.name: ast.get_source_segment(source, n) for n in ast.walk(ast.parse(source))
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name in ("print_health_report", "_print_health_report_rich", "_run_flight_check", "_health_header")}


def test_neither_renderer_works_the_header_out_for_itself():
    """Both draw `_health_header`, which reads the snapshot: no renderer holds its own if-chain."""
    found = _kernel_functions()
    for renderer in ("print_health_report", "_print_health_report_rich"):
        assert "self._health_header(" in found[renderer], renderer
        for label in ("✅ HEALTHY", "❌ DEGRADED", "WARNINGS", "🚨 CRITICAL"):
            assert label not in found[renderer], f"{renderer} still decides {label} itself"
    assert "health_snapshot" in found["_health_header"]


def test_the_checklists_report_is_published_where_it_is_made():
    """Every report `flight_check.run` returns is already in the statement."""
    import asyncio

    async def passes(_limit):
        return fc.Outcome(fc.Status.GO, "works")

    async def fails(_limit):
        return fc.Outcome(fc.Status.NO_GO, "does not")

    async def go(monkeypatch_registry):
        return await fc.run([fc.Item("mind", "Answering", "my model", passes, required=True),
                             fc.Item("voice", "Voice", "my voice", fails)])
    saved = dict(fc._REGISTRY)
    fc._REGISTRY.clear()
    fc._REGISTRY["x"] = fc.Item("x", "X", "x", passes)        # so the built-ins are not registered
    try:
        import unittest.mock as mock
        with mock.patch.object(fc, "_ensure_builtin", lambda: None):
            report = asyncio.run(go(None))
    finally:
        fc._REGISTRY.clear()
        fc._REGISTRY.update(saved)
    assert hs.current().report is report and hs.current().level == hs.DEGRADED
