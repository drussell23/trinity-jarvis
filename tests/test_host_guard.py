"""The suite's declared host (tests/host_guard.py): every test sees a calm
machine at the local-model admission's live readers unless it asks for the
real ones, by dimension."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance import local_model_admission as lma
from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel, get_default_gate
from tests import host_guard


def _node(*marks):
    """A stand-in test node carrying ``live_host`` markers with *marks* args."""
    found = [SimpleNamespace(args=tuple(m)) for m in marks]
    return SimpleNamespace(iter_markers=lambda name: iter(found if name == host_guard.MARKER else []))


def test_an_unmarked_test_reads_the_declared_calm_host():
    assert lma._read_host_pressure() == host_guard.calm_reading()
    assert lma._read_contention() == host_guard.no_contention()
    assert asyncio.run(lma.warm_contention_async()) is None


def test_the_calm_reading_speaks_the_gates_own_vocabulary():
    level, free_pct, source = host_guard.calm_reading()
    assert level == PressureLevel.OK.value == get_default_gate().level_for_free_pct(free_pct).value
    assert 0.0 <= free_pct <= 100.0 and free_pct == 100.0          # a whole machine free, as a percentage
    assert source == host_guard.SOURCE == "hermetic-test-host"


def test_no_contention_escalates_nothing_and_says_where_it_came_from():
    rungs, reasons, evidence = host_guard.no_contention()
    assert rungs == 0 and reasons == [] and evidence == {"source": host_guard.SOURCE}


def test_the_opt_in_is_the_documented_name():
    assert host_guard.LIVE_ENV == "JARVIS_LIVE_HOST_TESTS" and host_guard.MARKER == "live_host"


def test_a_declared_host_admits_a_local_model():
    """The admission logic itself still runs, on the declared machine."""
    decision = lma.assess(requested_ctx=8192)
    assert decision.proceeds is True and decision.free_pct == host_guard.calm_reading()[1]


@pytest.mark.parametrize("marks, live", [
    ((), frozenset()),
    (((),), host_guard.DIMENSIONS),                                   # bare marker: everything real
    ((("memory",),), frozenset({"memory"})),
    ((("contention",),), frozenset({"contention"})),
    ((("memory",), ("contention",)), host_guard.DIMENSIONS),          # class + method markers combine
])
def test_a_marker_names_the_dimensions_read_for_real(monkeypatch, marks, live):
    monkeypatch.delenv(host_guard.LIVE_ENV, raising=False)
    assert host_guard.live_dimensions(_node(*marks) if marks else _node()) == live
    assert host_guard.live_dimensions(None) == frozenset()


def test_an_unknown_dimension_is_refused_not_silently_pinned(monkeypatch):
    monkeypatch.delenv(host_guard.LIVE_ENV, raising=False)
    with pytest.raises(ValueError, match="memroy"):
        host_guard.live_dimensions(_node(("memroy",)))


@pytest.mark.parametrize("raw, live", [("1", True), ("true", True), ("ON", True), ("yes", True),
                                       ("0", False), ("", False), ("no", False)])
def test_a_whole_run_opts_in_by_environment(monkeypatch, raw, live):
    monkeypatch.setenv(host_guard.LIVE_ENV, raw)
    assert (host_guard.live_dimensions(_node()) == host_guard.DIMENSIONS) is live


@pytest.mark.parametrize("live, kept", [
    (frozenset(), set()),
    (frozenset({"memory"}), {"_read_host_pressure"}),
    (frozenset({"contention"}), {"_read_contention", "warm_contention_async"}),
    (host_guard.DIMENSIONS, {"_read_host_pressure", "_read_contention", "warm_contention_async"}),
])
def test_pinning_keeps_exactly_the_live_dimensions(monkeypatch, live, kept):
    readers = ("_read_host_pressure", "_read_contention", "warm_contention_async")
    marks = {name: object() for name in readers}          # each reader, told apart by identity
    with monkeypatch.context() as m:
        for name in readers:
            m.setattr(lma, name, marks[name])
        host_guard.pin(m, live)
        assert {name for name in readers if getattr(lma, name) is marks[name]} == kept


@pytest.mark.live_host("memory")
def test_a_marked_test_reads_its_real_dimension_and_the_rest_declared():
    assert lma._read_contention() == host_guard.no_contention()
    assert lma._read_host_pressure()[2] != host_guard.SOURCE
