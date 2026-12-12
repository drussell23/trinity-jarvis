"""The code graph is loaded only while work needs it (oracle_lifecycle: on_demand).

Nothing here loads the real graph: the inner adapter is a stand-in whose
readiness the test controls. What is real: the barrier's waiting, the
eviction's timing by an injected clock, the measurements, and the factory's
reading of the run's posture.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from backend.core import autonomy_posture
from backend.core.ouroboros import oracle_adapter as oa


class Graph:
    """A stand-in inner adapter (the shape of ``InProcessOracleAdapter``)."""

    made: List["Graph"] = []

    def __init__(self, *, load_s: float = 0.0, fails: str = "", never_ready: bool = False) -> None:
        self.load_s, self.fails, self.never_ready = load_s, fails, never_ready
        self._ready = False
        self._init_task: Optional[asyncio.Task] = None
        self.calls: List[Any] = []
        self.shut = 0
        Graph.made.append(self)

    async def start(self) -> None:
        self._init_task = asyncio.ensure_future(self._init())

    async def _init(self) -> None:
        await asyncio.sleep(self.load_s)
        if self.fails:
            raise RuntimeError(self.fails)
        self._ready = not self.never_ready

    @property
    def is_ready(self) -> bool:
        return self._ready

    async def get_metrics(self) -> dict:
        return {"total_nodes": 42}

    async def get_context_for_improvement(self, target: Any, max_depth: int = 2) -> dict:
        self.calls.append(("context", target, max_depth))
        return {"found": True, "target": target}

    async def incremental_update(self, changed_files: Any = None) -> None:
        self.calls.append(("update", changed_files))

    async def shutdown(self) -> None:
        self.shut += 1
        self._ready = False

    @property
    def raw(self) -> Any:
        return "the-raw-graph"

    def get_file_neighborhood(self, path: str) -> str:
        return f"neighbours of {path}"


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def fresh():
    Graph.made = []
    yield


def adapter(*, idle: float = 60.0, level: Optional[List[str]] = None, clock: Any = None, **graph: Any):
    held = level if level is not None else ["ok"]
    return oa.OnDemandOracleAdapter(lambda: Graph(**graph), idle_evict_s=idle, evict_at="warn", refuse_at="critical",
                                    pressure=lambda: held[0], clock=clock)


# -- nothing is loaded until work needs it -------------------------------------------------------------------

def test_at_boot_nothing_is_built_and_a_read_never_starts_a_load():
    async def go():
        graph = adapter()
        await graph.start()
        return (graph.loaded, graph.is_ready, await graph.get_metrics(), graph.raw, len(Graph.made), graph.loads,
                oa.oracle_is_ready(graph))
    assert asyncio.run(go()) == (False, False, {}, None, 0, 0, False)


def test_unloaded_a_graph_method_is_unavailable_so_the_consumer_degrades():
    graph = adapter()
    with pytest.raises(AttributeError, match="the code graph is not loaded"):
        graph.get_file_neighborhood("a.py")
    with pytest.raises(AttributeError):
        graph._private
    assert hasattr(graph, "get_file_neighborhood") is False


# -- the barrier ----------------------------------------------------------------------------------------------

def test_the_barrier_loads_the_graph_and_waits_until_it_can_answer():
    async def go():
        graph = adapter(load_s=0.2)
        waiting = asyncio.ensure_future(graph.ready())
        await asyncio.sleep(0.05)
        mid = (graph.loaded, graph.is_ready, waiting.done())             # building: nobody is told it is ready
        ok = await waiting
        return mid, ok, graph.is_ready, graph.loads, graph.get_file_neighborhood("a.py"), graph.raw
    mid, ok, ready, loads, neighbours, raw = asyncio.run(go())
    assert mid == (True, False, False) and ok is True and ready is True and loads == 1
    assert neighbours == "neighbours of a.py" and raw == "the-raw-graph"


def test_many_operations_asking_at_once_build_one_graph():
    async def go():
        graph = adapter(load_s=0.1)
        answers = await asyncio.gather(*(graph.ready() for _ in range(5)))
        again = await graph.ready()
        return answers, again, len(Graph.made), graph.loads
    assert asyncio.run(go()) == ([True] * 5, True, 1, 1)


def test_context_is_asked_only_of_a_graph_that_is_ready_never_of_an_empty_one():
    async def go():
        graph = adapter(load_s=0.15)
        found = await graph.get_context_for_improvement("backend/x.py", max_depth=3)
        return found, Graph.made[0].calls
    found, calls = asyncio.run(go())
    assert found == {"found": True, "target": "backend/x.py"} and calls == [("context", "backend/x.py", 3)]


def test_an_operation_that_yields_to_a_live_turn_leaves_the_load_for_whoever_asks_next():
    async def go():
        graph = adapter(load_s=0.3)
        first = asyncio.ensure_future(graph.ready())
        await asyncio.sleep(0.05)
        first.cancel()                                                    # the operation is preempted
        try:
            await first
            cancelled = False
        except asyncio.CancelledError:
            cancelled = True
        ok = await graph.ready()                                          # the next one: same graph, no second build
        return cancelled, ok, len(Graph.made), graph._users
    assert asyncio.run(go()) == (True, True, 1, 0)


def test_the_barrier_for_any_oracle_waits_only_on_one_that_loads_on_demand():
    class Eager:
        is_ready = True

    class Cold:
        is_ready = False

    async def go():
        graph = adapter(load_s=0.05)
        return (await oa.oracle_ready(graph), await oa.oracle_ready(Eager()), await oa.oracle_ready(Cold()),
                await oa.oracle_ready(None))
    assert asyncio.run(go()) == (True, True, False, False)


# -- refused and failed: said, never silent ---------------------------------------------------------------------

def test_at_the_refusal_pressure_it_is_not_loaded_and_says_why(caplog):
    async def go():
        graph = adapter(level=["critical"])
        ok = await graph.ready()
        found = await graph.get_context_for_improvement("a.py")
        return ok, found, graph.last_refusal, len(Graph.made)
    with caplog.at_level("WARNING", logger=oa.logger.name):
        ok, found, why, made = asyncio.run(go())
    assert (ok, found, made) == (False, {}, 0) and why == "memory pressure is critical: the code graph is not loaded"
    assert caplog.text.count("the operation runs without it") == 2


@pytest.mark.parametrize("level, loads", [("ok", True), ("warn", True), ("high", True), ("critical", False),
                                          ("", True), ("unheard-of", True)])
def test_only_the_refusal_level_or_worse_refuses_and_an_unread_pressure_never_does(level, loads):
    assert asyncio.run(adapter(level=[level]).ready()) is loads


@pytest.mark.parametrize("graph, why", [({"fails": "chroma locked"}, "could not be loaded (RuntimeError: chroma locked)"),
                                        ({"never_ready": True}, "it started but did not become ready")])
def test_a_load_that_fails_is_dropped_said_and_tried_again_next_time(graph, why, caplog):
    async def go():
        held = adapter(**graph)
        first = await held.ready()
        refusal, loaded, shut = held.last_refusal, held.loaded, Graph.made[0].shut
        Graph.made[0].fails = ""
        second = await held.ready()
        return first, refusal, loaded, shut, second, len(Graph.made)
    with caplog.at_level("WARNING", logger=oa.logger.name):
        first, refusal, loaded, shut, second, made = asyncio.run(go())
    assert first is False and why in refusal and loaded is False and shut == 1
    assert second is False and made == 2                                 # a fresh build was attempted
    assert "the operation runs without it" in caplog.text


def test_a_refusal_is_forgotten_once_a_load_succeeds():
    level = ["critical"]

    async def go():
        graph = adapter(level=level)
        refused = await graph.ready()
        level[0] = "ok"
        return refused, await graph.ready(), graph.last_refusal
    assert asyncio.run(go()) == (False, True, "")


# -- dropped when nothing needs it --------------------------------------------------------------------------------

def test_it_is_dropped_after_the_idle_time_and_not_while_it_is_being_used():
    clock = Clock()

    async def go():
        graph = adapter(idle=0.3, clock=clock)
        await graph.ready()
        inner = Graph.made[0]
        clock.now += 0.2
        graph.get_file_neighborhood("a.py")                               # a use: the idle time starts again
        await asyncio.sleep(0.35)
        kept = graph.loaded                                               # 0.2 + nothing: the clock says still in use
        clock.now += 0.31
        await asyncio.sleep(0.4)
        return kept, graph.loaded, inner.shut, graph.evictions, graph.is_ready
    assert asyncio.run(go()) == (True, False, 1, 1, False)


def test_a_graph_someone_is_using_is_never_dropped_whatever_the_clock_says():
    clock = Clock()

    async def go():
        graph = adapter(idle=10.0, clock=clock)
        await graph.ready()
        graph._users = 1
        clock.now += 1000
        refused = await graph.evict("test")
        graph._users = 0
        return refused, graph.loaded, await graph.evict("test"), graph.loaded
    assert asyncio.run(go()) == (False, True, True, False)


@pytest.mark.parametrize("level, dropped", [("ok", False), ("warn", True), ("high", True), ("critical", True),
                                            ("", False)])
def test_under_pressure_it_is_dropped_as_soon_as_its_last_user_lets_go(level, dropped):
    held = ["ok"]

    async def go():
        graph = adapter(level=held)
        await graph.ready()
        held[0] = level
        await graph.get_context_for_improvement("a.py")                   # used once more, then released
        return graph.loaded
    assert asyncio.run(go()) is (not dropped)


def test_it_comes_back_when_work_needs_it_again():
    async def go():
        graph = adapter()
        await graph.ready()
        await graph.evict("test")
        again = await graph.ready()
        return again, len(Graph.made), graph.loads, graph.evictions, Graph.made[0].shut
    assert asyncio.run(go()) == (True, 2, 2, 1, 1)


def test_updates_that_arrive_while_it_is_unloaded_are_applied_after_the_next_load():
    async def go():
        graph = adapter()
        await graph.incremental_update(["b.py", "a.py"])
        await graph.incremental_update(["a.py"])
        nothing_built = len(Graph.made)
        await graph.ready()
        first = list(Graph.made[0].calls)
        await graph.incremental_update(["c.py"])                          # loaded: straight through
        await graph.evict("test")
        await graph.incremental_update(None)                              # "everything changed" beats a list
        await graph.incremental_update(["d.py"])
        await graph.ready()
        return nothing_built, first, Graph.made[0].calls[-1], Graph.made[1].calls
    nothing_built, first, straight, second = asyncio.run(go())
    assert nothing_built == 0 and first == [("update", ["a.py", "b.py"])] and straight == ("update", ["c.py"])
    assert second == [("update", None)]


def test_shutdown_drops_it_and_ends_the_idle_watch():
    async def go():
        graph = adapter(idle=3600.0)
        await graph.ready()
        watch = graph._evictor
        await asyncio.sleep(0.05)                                         # the watch is inside its idle wait by now
        await graph.shutdown()
        await asyncio.sleep(0.05)
        return graph.loaded, Graph.made[0].shut, watch.done(), graph._evictor
    assert asyncio.run(go()) == (False, 1, True, None)


# -- measured -------------------------------------------------------------------------------------------------------

def test_every_load_is_measured_and_logged(caplog):
    async def go():
        graph = adapter(load_s=0.2)
        before = dict(graph.last_load)
        await graph.ready()
        return before, graph.last_load
    with caplog.at_level("INFO", logger=oa.logger.name):
        before, measured = asyncio.run(go())
    assert before == {} and sorted(measured) == ["max_loop_gap_ms", "oracle_load_ms", "peak_rss_mb"]
    assert 150 <= measured["oracle_load_ms"] < 5000 and measured["peak_rss_mb"] > 1 and measured["max_loop_gap_ms"] >= 0
    assert "loaded (oracle_load_ms=" in caplog.text and "max_loop_gap_ms=" in caplog.text


def test_a_load_that_holds_the_event_loop_shows_up_as_a_loop_gap():
    class Blocking(Graph):
        async def _init(self) -> None:
            await asyncio.sleep(0.1)
            __import__("time").sleep(0.4)                                 # the loop is not served for 0.4 s
            self._ready = True

    async def go():
        graph = oa.OnDemandOracleAdapter(Blocking, idle_evict_s=60.0)
        await graph.ready()
        return graph.last_load["max_loop_gap_ms"]
    assert asyncio.run(go()) >= 300


# -- the factory reads the run's posture -----------------------------------------------------------------------------

def posture_env(monkeypatch, **keys: Any) -> None:
    for field in autonomy_posture.FIELDS:
        if field.env:
            monkeypatch.delenv(field.env, raising=False)
    for name, value in autonomy_posture.environment(autonomy_posture.resolve(keys)).items():
        monkeypatch.setenv(name, value)


def test_the_siblings_posture_gives_an_on_demand_in_process_graph(monkeypatch):
    sibling = autonomy_posture.named("ov_sibling.autonomy")
    posture_env(monkeypatch, **{k: v for k, v in sibling.items() if k != "sentinel"})
    made = oa.make_oracle_adapter(oracle=object())
    assert isinstance(made, oa.OnDemandOracleAdapter) and made.loaded is False
    assert (made._idle_evict_s, made._evict_at, made._refuse_at) == (sibling["oracle_idle_evict_s"], "warn", "critical")
    assert isinstance(made._make_inner(), oa.InProcessOracleAdapter)


@pytest.mark.parametrize("keys", [{}, {"oracle_lifecycle": "eager", "oracle_idle_evict_s": 60},
                                  {"oracle_lifecycle": "on_demand"}])
def test_eager_undeclared_or_without_an_idle_time_it_is_loaded_at_boot_as_before(monkeypatch, keys):
    posture_env(monkeypatch, **keys)
    assert isinstance(oa.make_oracle_adapter(oracle=object()), oa.InProcessOracleAdapter)


def test_the_soak_preset_keeps_its_isolated_graph_loaded_at_boot(monkeypatch, caplog):
    posture_env(monkeypatch, **autonomy_posture.named("autonomy_presets.production_soak"))
    assert isinstance(oa.make_oracle_adapter(proxy=object()), oa.IsolatedOracleAdapter)
    posture_env(monkeypatch, oracle_isolation=True, oracle_lifecycle="on_demand", oracle_idle_evict_s=60)
    monkeypatch.setattr(oa, "_made", lambda n, o, p: "isolated-eager")
    with caplog.at_level("WARNING", logger=oa.logger.name):
        assert oa.make_oracle_adapter() == "isolated-eager"
    assert "the isolated graph is loaded at boot" in caplog.text


def test_a_posture_that_cannot_be_read_loads_at_boot_and_says_so(monkeypatch, caplog):
    def unreadable(env=None):
        raise RuntimeError("no posture")
    monkeypatch.setattr(autonomy_posture, "current", unreadable)
    with caplog.at_level("WARNING", logger=oa.logger.name):
        assert isinstance(oa.make_oracle_adapter(oracle=object()), oa.InProcessOracleAdapter)
    assert "the graph is loaded at boot" in caplog.text


# -- where the barrier stands -------------------------------------------------------------------------------------------

def test_context_expansion_waits_at_the_barrier_before_it_judges_readiness():
    from pathlib import Path
    source = (Path(oa.__file__).parent / "governance" / "context_expander.py").read_text()
    assert source.count("await _oracle_ready(self._oracle)") == 1
    assert source.index("await _oracle_ready(self._oracle)") < source.index("if not _oracle_is_ready(self._oracle):")


# -- what mutation testing showed was unpinned ------------------------------------------------------------------------

def test_a_loaded_graph_answers_reads_and_updates_itself_and_a_use_restarts_the_idle_time():
    clock = Clock()

    async def go():
        graph = adapter(idle=50.0, clock=clock)
        await graph.ready()
        metrics = await graph.get_metrics()
        await graph.incremental_update(["x.py"])
        clock.now += 30
        graph.get_file_neighborhood("a.py")
        used_at = graph._last_use
        clock.now += 30                                                   # 30 s since the use, 60 since the load
        left = graph._last_use + graph._idle_evict_s - clock()
        return metrics, Graph.made[0].calls, used_at, left, graph._pending, graph._pending_all
    metrics, calls, used_at, left, pending, pending_all = asyncio.run(go())
    assert metrics == {"total_nodes": 42} and calls == [("update", ["x.py"])]
    assert used_at == 130.0 and left == 20.0 and pending == set() and pending_all is False


def test_the_barrier_itself_counts_as_a_use_and_a_ready_graph_is_not_loaded_twice():
    clock = Clock()

    async def go():
        graph = adapter(clock=clock)
        await graph.ready()
        clock.now += 7
        again = await graph.ready()
        return again, graph._last_use, graph.loads, len(Graph.made)
    assert asyncio.run(go()) == (True, 107.0, 1, 1)


def test_eviction_is_refused_for_an_unloaded_graph_and_counts_only_real_drops():
    async def go():
        graph = adapter()
        nothing = await graph.evict("never loaded")
        await graph.ready()
        dropped = await graph.evict("test")
        again = await graph.evict("already gone")
        return nothing, dropped, again, graph.evictions
    assert asyncio.run(go()) == (False, True, False, 1)


def test_pressure_levels_are_compared_in_their_own_order_and_an_unknown_one_is_never_past_a_bound():
    past = oa.OnDemandOracleAdapter._at_or_past
    assert [past(level, "warn") for level in ("ok", "warn", "high", "critical")] == [False, True, True, True]
    assert past("critical", "") is False and past("", "warn") is False and past("loud", "warn") is False
    assert past("warn", "loud") is False and past("ok", "ok") is True


def test_the_real_pressure_gate_is_asked_when_none_is_given(monkeypatch):
    from backend.core.ouroboros.governance import memory_pressure_gate as gate

    class Reading:
        def pressure(self):
            return gate.PressureLevel.HIGH
    monkeypatch.setattr(gate, "get_default_gate", lambda: Reading())
    graph = oa.OnDemandOracleAdapter(Graph, idle_evict_s=60.0)
    assert graph._level() == "high"

    def broken():
        raise RuntimeError("gate")
    monkeypatch.setattr(gate, "get_default_gate", broken)
    assert graph._level() == ""


def test_a_failed_load_leaves_nobody_counted_as_using_it_and_no_idle_watch():
    async def go():
        graph = adapter(fails="boom")
        found = await graph.get_context_for_improvement("a.py")
        return found, graph._users, graph._evictor, graph.loads
    assert asyncio.run(go()) == ({}, 0, None, 0)


def test_memory_is_reported_in_megabytes_of_this_process():
    import psutil
    mine = psutil.Process().memory_info().rss / (1024.0 * 1024.0)
    said = oa.OnDemandOracleAdapter._rss_mb()
    assert said is not None and 0.5 * mine < said < 2 * mine
