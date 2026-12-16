"""Boot builds nothing on the event loop: a ratchet on the loop's longest gap.

The live session of 2026-11-25 22:19 held the kernel's loop for up to 5.10 s at
a time while boot built its components inside coroutines: the agentic
runner's ~20 imports and construction, a 28,068-line import for three names,
the langfuse client, Playwright forked at boot, the display server asked on
the loop, the command processor built inside the first spoken turn, yabai
probed synchronously (reports/2026-11-25-live-rca_loop_stalls.md, R1-R4).
Each was fixed by moving the work through the one offload seam
(``backend/core/async_offload``).

These tests drive the REAL initializers with their external effects replaced
by stand-ins that HOLD (:func:`hold`): each waits until the loop itself answers
it. Run on the loop thread, a stand-in is caught at once; run anywhere else
while the loop cannot run (it waits on a lock the stand-in's thread holds), the
answer never comes and that is caught too. Nothing is timed, so a loaded
machine cannot fail a test that is right or pass one that is wrong. Beside the
stand-ins, every callback the loop runs is measured in the LOOP THREAD'S OWN
CPU time (``time.thread_time``: what a busy machine cannot inflate), against
``boot_loop.max_loop_gap_ms`` (brain_selection_policy.yaml).

That includes Python's import lock. A module imported off the loop holds its
module lock until its body has run; a coroutine that imports the same module
inline meanwhile makes the LOOP THREAD wait on that lock -- the 12.38 s wedge
of 2026-08-06 (``async_offload``'s docstring). The stand-in modules here are
real imports through a meta-path finder, so that wait is a real wait, and
:func:`test_the_probe_catches_the_loop_waiting_on_an_import_lock` proves the
ratchet catches it.
"""
from __future__ import annotations

import asyncio
import enum
import importlib
import importlib.abc
import importlib.util
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Awaitable, Dict, List, Optional, Tuple

import pytest

REPO = Path(__file__).resolve().parents[2]

#: The stand-in modules' own namespace: nothing real lives under it.
ROOT = "jarvis_boot_loop_standin"


# ── the bound, and the probe ───────────────────────────────────────────────
#: The thread-name prefix of the serialized import worker (``async_offload``).
IMPORT_WORKER = "jarvis-import"


#: How long a test waits for a stand-in to be reached before it fails (a
#: test's own bound, so a defect fails it instead of hanging it).
REACHED_S = 30.0


async def reached(event: threading.Event) -> None:
    """Wait, off the loop, until a stand-in module's body has begun."""
    assert await asyncio.to_thread(event.wait, REACHED_S), "the stand-in was never reached"


async def until(condition: Any) -> None:
    """Yield to the loop until *condition()* holds (bounded by REACHED_S)."""
    deadline = time.monotonic() + REACHED_S
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        await asyncio.sleep(0)


def max_loop_gap_s() -> float:
    from backend.core import policy_file

    return float(policy_file.section("boot_loop")["max_loop_gap_ms"]) / 1000.0


class _Watched:
    """The loop a :class:`Gap` is watching, and what it saw."""

    def __init__(self, loop: asyncio.AbstractEventLoop, answer_within_s: float) -> None:
        self.loop, self.thread = loop, threading.current_thread()
        self.answer_within_s = answer_within_s
        self.held: List[str] = []
        self.lock = threading.Lock()

    def saw(self, what: str) -> None:
        with self.lock:
            self.held.append(what)


_WATCHED: Optional[_Watched] = None


def hold(what: str = "a stand-in") -> None:
    """A stand-in's work: done only once the watched loop has answered. On
    the loop thread it is the defect itself (the loop could answer nothing
    while it ran); elsewhere, a loop that does not answer is a loop that
    could not run -- it waits on something this thread holds. Outside a
    watch it does nothing."""
    watched = _WATCHED
    if watched is None:
        return
    if threading.current_thread() is watched.thread:
        watched.saw(f"{what} ran on the loop thread")
        return
    answered = threading.Event()
    try:
        watched.loop.call_soon_threadsafe(answered.set)
    except RuntimeError:                              # the loop has closed: nothing to hold
        return
    if not answered.wait(watched.answer_within_s):
        watched.saw(f"{what}: the loop did not answer while it ran ({threading.current_thread().name})")


def _spin_cpu(seconds: float) -> None:
    """Work that keeps the calling thread busy for *seconds* of its own CPU."""
    began = time.thread_time()
    while time.thread_time() - began < seconds:
        pass


class Gap:
    """One piece of boot, watched: its stand-ins must each be answered by the
    loop, and no callback the loop runs may use more than the bound of the
    loop thread's own CPU."""

    def __init__(self) -> None:
        self.bound_s = max_loop_gap_s()
        #: How much work a stand-in stands for (a spin control's CPU): three bounds.
        self.slow_s = 3.0 * self.bound_s

    async def watch(self, body: Awaitable[Any], *,
                    answer_within_s: float = REACHED_S) -> Tuple[Any, Dict[str, Any]]:
        global _WATCHED
        from backend.core import async_offload

        # The offload seam's own pools exist before boot builds anything (the
        # kernel's first offloaded call makes them, once). Their first making
        # imports the thread manager and builds a managed pool on the calling
        # thread -- the seam's one-time cost (measured 0.12 s, 2026-11-26), not
        # an initializer's, so it is paid before the measurement starts.
        async_offload._get_pool("import")
        async_offload._get_pool("call")
        watched = _Watched(asyncio.get_running_loop(), answer_within_s)
        worst: List[Tuple[float, str]] = [(0.0, "")]
        real_run = asyncio.events.Handle._run

        def timed(handle: Any) -> None:
            if threading.current_thread() is not watched.thread:
                return real_run(handle)
            began = time.thread_time()
            try:
                return real_run(handle)
            finally:
                used = time.thread_time() - began
                if used > worst[0][0]:
                    worst[0] = (used, repr(handle)[:160])
        asyncio.events.Handle._run = timed            # type: ignore[method-assign]
        _WATCHED = watched
        try:
            await asyncio.sleep(0)                    # the body starts in a callback the timer sees
            try:
                result = await body
            finally:
                await asyncio.sleep(0)                # ... and the callback it ended in is counted
        finally:
            _WATCHED = None
            asyncio.events.Handle._run = real_run     # type: ignore[method-assign]
        over = [f"a loop callback used {worst[0][0]:.3f}s of CPU: {worst[0][1]}"] if worst[0][0] > self.bound_s else []
        stalls = watched.held + over
        return result, {"stalls": len(stalls), "worst_lag_s": round(worst[0][0], 4), "recent": stalls}

    @staticmethod
    def held(health: Dict[str, Any]) -> str:
        return f"the loop was held: worst callback {health['worst_lag_s']}s of CPU; {health['recent']}"


@pytest.fixture
def gap() -> Gap:
    return Gap()


# ── stand-in modules: real imports, slow by design ─────────────────────────
class SlowModules(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serves the modules it is given: each one's body holds (*seconds* set:
    :func:`hold`), then fails or defines its names. Records which thread ran each body."""

    def __init__(self) -> None:
        self.table: Dict[str, Tuple[float, Optional[BaseException], Dict[str, Any]]] = {}
        self.packages: set = set()
        self.on_loop_thread: Dict[str, bool] = {}
        #: The thread that ran each body: the import worker's are ``jarvis-import-*``.
        self.thread_of: Dict[str, str] = {}
        self.started: Dict[str, threading.Event] = {}
        self.after: Dict[str, threading.Event] = {}

    def add(self, name: str, seconds: float = 0.0, fail: Optional[BaseException] = None,
            after: Optional[threading.Event] = None, **names: Any) -> threading.Event:
        """*after*: the body holds only once it is set (a control that must
        order its hold after something the loop does)."""
        self.table[name] = (seconds, fail, names)
        if after is not None:
            self.after[name] = after
        parts = name.split(".")
        for i in range(1, len(parts)):
            parent = ".".join(parts[:i])
            self.packages.add(parent)
            self.table.setdefault(parent, (0.0, None, {}))
        self.started[name] = threading.Event()
        return self.started[name]

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if fullname not in self.table:
            return None
        return importlib.util.spec_from_loader(fullname, self, is_package=fullname in self.packages)

    def create_module(self, spec: Any) -> Any:
        return None

    def exec_module(self, module: Any) -> None:
        seconds, fail, names = self.table[module.__name__]
        self.on_loop_thread[module.__name__] = threading.current_thread() is threading.main_thread()
        self.thread_of[module.__name__] = threading.current_thread().name
        if module.__name__ in self.started:
            self.started[module.__name__].set()
        if module.__name__ in self.after:
            assert self.after[module.__name__].wait(REACHED_S), "the control never reached its import"
        if seconds:
            hold(f"the import of {module.__name__}")
        if fail is not None:
            raise fail
        module.__dict__.update(names)


@pytest.fixture
def slow() -> SlowModules:
    finder = SlowModules()
    sys.meta_path.insert(0, finder)
    yield finder
    sys.meta_path.remove(finder)
    for name in list(sys.modules):
        if name in finder.table or name == ROOT or name.startswith(ROOT + "."):
            sys.modules.pop(name, None)


# ── the ratchet bites ──────────────────────────────────────────────────────
def test_the_policy_bounds_the_boot_loop_gap() -> None:
    import yaml

    shipped = yaml.safe_load((REPO / "backend/core/ouroboros/governance/brain_selection_policy.yaml")
                             .read_text(encoding="utf-8"))["boot_loop"]
    assert shipped == {"max_loop_gap_ms": 100} and max_loop_gap_s() == pytest.approx(0.1)


def test_the_probe_catches_blocking_work_on_the_loop(gap: Gap) -> None:
    async def body() -> None:
        hold("the blocking call")                   # the defect: blocking work in a coroutine

    _, health = asyncio.run(gap.watch(body()))
    assert health["recent"] == ["the blocking call ran on the loop thread"]


def test_the_probe_catches_busy_work_on_the_loop(gap: Gap) -> None:
    async def body() -> None:
        _spin_cpu(gap.slow_s)                       # the defect: computing in a coroutine

    _, health = asyncio.run(gap.watch(body()))
    assert health["stalls"] == 1 and health["worst_lag_s"] > gap.bound_s


def test_the_probe_passes_work_that_waits_off_the_loop(gap: Gap) -> None:
    from backend.core.async_offload import call_off_loop

    _, health = asyncio.run(gap.watch(call_off_loop(hold, "the offloaded call")))
    assert health["stalls"] == 0, gap.held(health)


def test_the_probe_passes_busy_work_off_the_loop(gap: Gap) -> None:
    from backend.core.async_offload import call_off_loop

    _, health = asyncio.run(gap.watch(call_off_loop(_spin_cpu, gap.slow_s)))
    assert health["stalls"] == 0, gap.held(health)


def test_outside_a_watch_a_stand_in_holds_nothing() -> None:
    assert _WATCHED is None
    hold("unwatched")                               # returns at once, says nothing


def test_the_probe_catches_the_loop_waiting_on_an_import_lock(gap: Gap, slow: SlowModules) -> None:
    """The import goes off the loop; then the loop imports the same module
    inline, and waits on the module lock the import worker holds."""
    from backend.core.async_offload import import_off_loop

    name = f"{ROOT}.lockheld"
    importing = threading.Event()
    begun = slow.add(name, gap.slow_s, after=importing, marker=1)

    async def body() -> int:
        off = asyncio.ensure_future(import_off_loop(name, "marker"))
        await reached(begun)                          # the worker is inside the module's body
        # From here the loop thread runs no callback until its import returns:
        # the worker holds only after this, so its answer cannot come first.
        importing.set()
        inline = importlib.import_module(name)       # the loop thread waits for its lock
        assert await off == inline.marker
        return inline.marker

    # The worker waits for an answer the loop cannot give (it waits for the
    # worker's lock): this control is the one case that pays its wait, so it
    # waits ten bounds, not the default's REACHED_S.
    marker, health = asyncio.run(gap.watch(body(), answer_within_s=10 * gap.bound_s))
    assert marker == 1 and slow.on_loop_thread[name] is False
    assert health["recent"] == [f"the import of {name}: the loop did not answer while it ran "
                                f"({slow.thread_of[name]})"]


# ── 1. the agentic runner ──────────────────────────────────────────────────
@pytest.fixture
def runner_components(slow: SlowModules, gap: Gap, monkeypatch: pytest.MonkeyPatch) -> Dict[str, bool]:
    """A component table of stand-ins: two slow and available, one whose module
    lacks a name, one whose module does not exist."""
    from backend.core import agentic_task_runner as atr

    slow.add(f"{ROOT}.runner.alpha", gap.slow_s, Alpha=object)
    slow.add(f"{ROOT}.runner.beta", gap.slow_s, Beta=object)
    slow.add(f"{ROOT}.runner.gamma", gap.slow_s, Gamma=object)
    slow.add(f"{ROOT}.runner.short", 0.0, Other=object)
    monkeypatch.setattr(atr, "_COMPONENTS", (
        ("alpha", ((f"{ROOT}.runner.alpha", ("Alpha",)),)),
        ("beta_gamma", ((f"{ROOT}.runner.beta", ("Beta",)), (f"{ROOT}.runner.gamma", ("Gamma",)))),
        ("lacks_a_name", ((f"{ROOT}.runner.short", ("Missing",)),)),
        ("not_there", ((f"{ROOT}_absent.module", ("Anything",)),)),
    ))
    return {"alpha": True, "beta_gamma": True, "lacks_a_name": False, "not_there": False}


def test_the_runner_is_built_off_the_loop_once_for_every_caller(
        gap: Gap, slow: SlowModules, runner_components: Dict[str, bool],
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel's call and the visual monitor's, concurrently: one runner,
    its availability imported and its constructor run off the loop."""
    from backend.core import agentic_task_runner as atr
    from backend.core.async_safety import LazyAsyncLock

    built_on_loop_thread: List[bool] = []

    def slow_constructor_tail(self: Any) -> None:     # runs inside __init__
        built_on_loop_thread.append(threading.current_thread() is threading.main_thread())
        hold("the runner's construction")

    async def initialized(self: Any) -> bool:
        return True
    monkeypatch.setattr(atr.AgenticTaskRunner, "_log_availability", slow_constructor_tail)
    monkeypatch.setattr(atr.AgenticTaskRunner, "initialize", initialized)
    monkeypatch.setattr(atr, "_runner_instance", None)
    monkeypatch.setattr(atr, "_runner_lock", LazyAsyncLock())

    async def body() -> Tuple[Any, Any]:
        kernel = asyncio.ensure_future(atr.get_or_create_agentic_runner(timeout=60.0))
        monitor = asyncio.ensure_future(atr.get_or_create_agentic_runner(timeout=60.0))
        return await kernel, await monitor

    (first, second), health = asyncio.run(gap.watch(body()))
    assert health["stalls"] == 0, gap.held(health)
    assert first is second is atr.get_agentic_runner()
    assert built_on_loop_thread == [False]
    assert first._availability == runner_components
    assert {n: slow.on_loop_thread[n] for n in (f"{ROOT}.runner.alpha", f"{ROOT}.runner.beta",
                                                f"{ROOT}.runner.gamma")} == {
        f"{ROOT}.runner.alpha": False, f"{ROOT}.runner.beta": False, f"{ROOT}.runner.gamma": False}
    assert slow.thread_of[f"{ROOT}.runner.alpha"].startswith(IMPORT_WORKER)


def test_the_off_loop_availability_answers_as_the_inline_one(
        runner_components: Dict[str, bool]) -> None:
    from backend.core import agentic_task_runner as atr

    assert asyncio.run(atr.check_component_availability()) == runner_components
    assert atr._check_component_availability() == runner_components


def test_a_runner_given_its_availability_does_not_ask_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import agentic_task_runner as atr

    asked: List[int] = []
    monkeypatch.setattr(atr, "_check_component_availability", lambda: asked.append(1) or {"asked": True})
    given = {"alpha": True}
    runner = atr.AgenticTaskRunner(availability=given)
    assert runner._availability == given and runner._availability is not given and asked == []
    assert atr.AgenticTaskRunner()._availability == {"asked": True} and asked == [1]


def test_a_module_raising_other_than_import_error_is_not_called_unavailable(
        slow: SlowModules, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import agentic_task_runner as atr

    slow.add(f"{ROOT}.runner.broken", 0.0, fail=RuntimeError("its body is broken"))
    monkeypatch.setattr(atr, "_COMPONENTS", (("broken", ((f"{ROOT}.runner.broken", ("X",)),)),))
    with pytest.raises(RuntimeError, match="its body is broken"):
        asyncio.run(atr.check_component_availability())


def test_the_component_table_is_the_one_the_runner_always_checked() -> None:
    from backend.core import agentic_task_runner as atr

    assert [key for key, _ in atr._COMPONENTS] == [
        "computer_use_tool", "autonomous_agent", "uae", "neural_mesh", "watchdog", "voice_auth_layer",
        "phase_manager", "tool_registry", "memory_manager", "error_recovery", "uae_context",
        "intervention", "vision_cognitive_loop", "vision_bridge", "yabai_detector", "safety_gate",
        "cognitive_architecture"]
    needs = dict(atr._COMPONENTS)
    assert needs["uae"] == (("intelligence.uae_integration", ("get_uae", "get_enhanced_uae", "initialize_uae")),
                            ("intelligence.unified_awareness_engine", ("UnifiedAwarenessEngine",)))
    assert needs["cognitive_architecture"] == (("core.cognitive_architecture", (
        "CognitiveSystem", "get_cognitive_system", "shutdown_cognitive_system")),)


def test_the_runner_module_is_one_module_under_both_names() -> None:
    probe = ("import sys; sys.path.insert(0, 'backend'); "
             "import backend.core.agentic_task_runner as a; import core.agentic_task_runner as b; "
             "print(a is b, a._runner_instance is b._runner_instance)")
    out = subprocess.run([sys.executable, "-c", probe], cwd=str(REPO), capture_output=True, text=True,
                         timeout=300)
    assert out.stdout.split() == ["True", "True"], out.stderr[-2000:]


def test_the_kernel_makes_its_runner_the_one_way_every_caller_does() -> None:
    source = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    at = source.index('"core.agentic_task_runner",\n                        "backend.core.agentic_task_runner"')
    block = source[at:at + 6000]
    assert "await _runner_mod.get_or_create_agentic_runner(" in block and "timeout=_runner_base_timeout" in block
    assert "set_agentic_runner(" not in block and " create_agentic_runner(" not in block


# ── 2. neural-mesh agents ──────────────────────────────────────────────────
def _agent_class(name: str, kind: str, seconds: float, built: List[Tuple[str, bool]],
                 fail: Optional[BaseException] = None) -> type:
    def __init__(self: Any) -> None:
        built.append((name, threading.current_thread() is threading.main_thread()))
        if seconds:
            hold(f"{name}'s construction")
        if fail is not None:
            raise fail
        self.agent_name, self.agent_type = name, kind
    return type(name, (), {"__init__": __init__})


class _Coordinator:
    def __init__(self) -> None:
        self.registered: List[Any] = []

    async def register_agent(self, agent: Any) -> None:
        self.registered.append(agent)


def test_agents_are_constructed_off_the_loop_once_each_and_registered_in_order(
        gap: Gap, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.neural_mesh.agents import agent_initializer as ai

    built: List[Tuple[str, bool]] = []
    other = _agent_class("OtherAgent", "autonomy", gap.slow_s, built)
    intel = _agent_class("IntelAgent", "intelligence", gap.slow_s, built)
    core = _agent_class("CoreAgent", "core", gap.slow_s, built)
    monkeypatch.setattr(ai, "PRODUCTION_AGENTS", [other, intel, core])
    coordinator = _Coordinator()

    registered, health = asyncio.run(gap.watch(ai.AgentInitializer(coordinator).initialize_all_agents()))
    assert health["stalls"] == 0, gap.held(health)
    assert built == [("OtherAgent", False), ("IntelAgent", False), ("CoreAgent", False)]  # once each
    assert [a.agent_name for a in coordinator.registered] == ["CoreAgent", "IntelAgent", "OtherAgent"]
    assert list(registered.values()) == coordinator.registered


def test_an_agent_that_cannot_be_constructed_is_skipped_or_tried_once_more(
        gap: Gap, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.neural_mesh.agents import agent_initializer as ai

    built: List[Tuple[str, bool]] = []
    abstract = _agent_class("AbstractAgent", "core", 0.0, built, fail=TypeError("abstract"))
    flaky = _agent_class("FlakyAgent", "core", 0.0, built, fail=ValueError("no config"))
    fine = _agent_class("FineAgent", "core", 0.0, built)
    monkeypatch.setattr(ai, "PRODUCTION_AGENTS", [abstract, flaky, fine])
    coordinator = _Coordinator()
    initializer = ai.AgentInitializer(coordinator)

    registered = asyncio.run(initializer.initialize_all_agents())
    # TypeError: not retried. Any other fault: built again at registration (and failed again).
    assert [n for n, _ in built] == ["AbstractAgent", "FlakyAgent", "FineAgent", "FlakyAgent"]
    assert list(registered) == ["FineAgent"] and [a.agent_name for a in coordinator.registered] == ["FineAgent"]
    assert all(on_loop is False for _, on_loop in built)
    assert initializer._initialized_classes >= {"AbstractAgent", "FlakyAgent", "FineAgent"}


def test_one_agent_initialized_by_class_is_built_off_the_loop(gap: Gap) -> None:
    from backend.neural_mesh.agents import agent_initializer as ai

    built: List[Tuple[str, bool]] = []
    coordinator = _Coordinator()
    agent, health = asyncio.run(gap.watch(ai.AgentInitializer(coordinator).initialize_agent(
        _agent_class("OneAgent", "core", gap.slow_s, built))))
    assert health["stalls"] == 0, gap.held(health)
    assert built == [("OneAgent", False)] and coordinator.registered == [agent]


# ── 3. web research: no boot import, built on first search ─────────────────
class _Extractor:
    made: List[bool] = []

    instances: List["_Extractor"] = []

    def __init__(self, config: Any) -> None:
        _Extractor.made.append(threading.current_thread() is threading.main_thread())
        _Extractor.instances.append(self)
        if config.slow_s:
            hold("the extractor's construction")
        self.config, self.shut = config, False

    async def initialize(self) -> None:
        pass

    async def search(self, query: str, **_: Any) -> List[Any]:
        return [SimpleNamespace(title="T", url="https://example.org/a", snippet="s", provider="p",
                                result_type=SimpleNamespace(value="web_page"), relevance_score=1.0,
                                cached=False, domain="example.org")]

    async def shutdown(self) -> None:
        self.shut = True


class _ResultType(enum.Enum):
    WEB_PAGE = "web_page"


@pytest.fixture
def research(slow: SlowModules, gap: Gap, monkeypatch: pytest.MonkeyPatch) -> Any:
    from backend.intelligence import web_research_service as wrs

    name = f"{ROOT}.native_integration"

    class _Config:
        def __init__(self) -> None:
            self.slow_s = gap.slow_s
            self.max_results_per_query, self.request_timeout, self.connection_timeout = 1, 1.0, 1.0
    slow.add(name, gap.slow_s, SearchResultType=_ResultType, WebSearchConfig=_Config,
             WebSearchExtractor=_Extractor)
    monkeypatch.setattr(wrs, "_OUROBOROS_SEARCH_MODULE", name)
    _Extractor.made, _Extractor.instances = [], []
    service = wrs.WebResearchService(wrs.WebResearchConfig(use_ouroboros_backend=True))
    service.module_name = name

    async def no_network(query: str, max_results: int) -> List[Dict[str, Any]]:
        service.fallbacks = getattr(service, "fallbacks", 0) + 1
        return []
    monkeypatch.setattr(service, "_fallback_search", no_network)
    return service


def test_web_research_initializes_without_its_search_backend(gap: Gap, research: Any) -> None:
    _, health = asyncio.run(gap.watch(_then_shutdown(research, research.initialize())))
    assert health["stalls"] == 0, gap.held(health)
    assert research.module_name not in sys.modules and _Extractor.made == []


def test_the_first_search_builds_the_backend_off_the_loop_once(
        gap: Gap, slow: SlowModules, research: Any) -> None:
    async def body() -> Tuple[Any, Any]:
        await research.initialize()
        first = asyncio.ensure_future(research.search("one"))
        second = asyncio.ensure_future(research.search("two"))
        return await first, await second

    (first, second), health = asyncio.run(gap.watch(_then_shutdown(research, body())))
    assert health["stalls"] == 0, gap.held(health)
    assert slow.on_loop_thread[research.module_name] is False and _Extractor.made == [False]
    assert slow.thread_of[research.module_name].startswith(IMPORT_WORKER)
    assert first[0]["url"] == second[0]["url"] == "https://example.org/a"
    assert research.get_metrics()["backend"] == "ouroboros"
    # Configured from the service's limits where they are the larger.
    built = _Extractor.instances[0].config
    assert (built.max_results_per_query, built.request_timeout, built.connection_timeout) == (
        research.config.max_results_per_query, research.config.request_timeout_seconds,
        research.config.connect_timeout_seconds)


def test_a_backend_that_cannot_be_had_is_not_tried_on_every_search(
        slow: SlowModules, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.intelligence import web_research_service as wrs

    name = f"{ROOT}.broken_native"
    slow.add(name, 0.0, fail=ImportError("no such backend"))
    monkeypatch.setattr(wrs, "_OUROBOROS_SEARCH_MODULE", name)
    service = wrs.WebResearchService(wrs.WebResearchConfig(use_ouroboros_backend=True))
    tried: List[int] = []
    real = service._initialize_ouroboros_backend

    async def counted() -> None:
        tried.append(1)
        await real()
    monkeypatch.setattr(service, "_initialize_ouroboros_backend", counted)

    async def no_network(query: str, max_results: int) -> List[Dict[str, Any]]:
        return []
    monkeypatch.setattr(service, "_fallback_search", no_network)

    async def body() -> None:
        assert await service.search("a") == [] and await service.search("b") == []
        assert tried == [1] and service._search_backend is None
        assert service.get_metrics()["backend"] == "fallback"
        await service.shutdown()                    # a new life tries again
        assert await service.search("c") == [] and tried == [1, 1]
        await service.shutdown()
    asyncio.run(body())


def test_a_backend_switched_off_is_never_imported(research: Any) -> None:
    research.config.use_ouroboros_backend = False

    async def body() -> List[Dict[str, Any]]:
        return await research.search("q")
    assert asyncio.run(_then_shutdown(research, body())) == []
    assert research.module_name not in sys.modules and research.fallbacks == 1


def test_a_search_cancelled_while_the_backend_is_built_leaves_it_to_the_next(
        gap: Gap, research: Any) -> None:
    async def body() -> List[Dict[str, Any]]:
        first = asyncio.ensure_future(research.search("one"))
        await until(lambda: research._backend_lock is not None and research._backend_lock.locked())
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert research._backend_tried is False
        return await research.search("two")
    found = asyncio.run(_then_shutdown(research, body()))
    assert found[0]["url"] == "https://example.org/a"


def test_a_shutdown_waits_for_a_backend_being_built_and_ends_it(research: Any) -> None:
    async def body() -> None:
        search = asyncio.ensure_future(research.search("one"))
        await until(lambda: research._backend_lock is not None and research._backend_lock.locked())
        shutdown = asyncio.ensure_future(research.shutdown())
        await asyncio.gather(search, shutdown)
    asyncio.run(body())
    assert len(_Extractor.instances) == 1 and _Extractor.instances[0].shut is True
    assert research._search_result_type_enum is None
    assert research._search_backend is None and research._backend_tried is False


def test_web_research_imports_nothing_heavy_at_boot() -> None:
    probe = ("import asyncio, sys\n"
             "from backend.intelligence.web_research_service import WebResearchService\n"
             "async def go():\n"
             "    s = WebResearchService(); await s.initialize(); await s.shutdown()\n"
             "asyncio.run(go())\n"
             "print('backend.core.ouroboros.native_integration' in sys.modules)\n")
    out = subprocess.run([sys.executable, "-c", probe], cwd=str(REPO), capture_output=True, text=True,
                         timeout=300)
    assert out.stdout.split() == ["False"], out.stderr[-2000:]


async def _then_shutdown(service: Any, body: Awaitable[Any]) -> Any:
    try:
        return await body
    finally:
        await service.shutdown()


# ── 4. langfuse: built on the first send ───────────────────────────────────
def _message(kind: str, op_id: str = "op-1") -> Any:
    from backend.core.ouroboros.governance.comm_protocol import CommMessage, MessageType

    return CommMessage(msg_type=getattr(MessageType, kind), op_id=op_id, seq=1, causal_parent_seq=None,
                       payload={"goal": "g", "risk_tier": "SAFE_AUTO"})


@pytest.fixture
def langfuse_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    for name in [n for n in sys.modules if n == "langfuse" or n.startswith("langfuse.")]:
        monkeypatch.delitem(sys.modules, name)


def test_the_langfuse_client_is_built_off_the_loop_on_the_first_send(
        gap: Gap, slow: SlowModules, langfuse_keys: None) -> None:
    from backend.core.ouroboros.governance.comms.langfuse_transport import LangfuseTransport

    made: List[bool] = []
    traces: List[str] = []

    class Langfuse:
        def __init__(self, **kwargs: Any) -> None:
            made.append(threading.current_thread() is threading.main_thread())
            hold("the langfuse client's construction")

        def trace(self, **kwargs: Any) -> Any:
            traces.append(kwargs["id"])
            return SimpleNamespace(span=lambda **k: None, update=lambda **k: None)

        def flush(self) -> None:
            pass
    slow.add("langfuse", gap.slow_s, Langfuse=Langfuse)

    transport = LangfuseTransport()
    assert "langfuse" not in sys.modules and made == [] and transport.is_active

    async def body() -> None:
        await asyncio.gather(transport.send(_message("INTENT", "op-a")), transport.send(_message("INTENT", "op-b")))
    _, health = asyncio.run(gap.watch(body()))
    assert health["stalls"] == 0, gap.held(health)
    assert slow.on_loop_thread["langfuse"] is False and made == [False]
    assert slow.thread_of["langfuse"].startswith(IMPORT_WORKER)
    assert sorted(traces) == ["op-a", "op-b"] and transport.is_active


def test_langfuse_not_installed_disables_the_transport_at_its_first_send(
        slow: SlowModules, langfuse_keys: None) -> None:
    from backend.core.ouroboros.governance.comms.langfuse_transport import LangfuseTransport

    slow.add("langfuse", 0.0, fail=ImportError("not installed"))
    transport = LangfuseTransport()
    assert transport.is_active
    asyncio.run(transport.send(_message("INTENT")))
    assert not transport.is_active and transport._langfuse is None


def test_a_broken_langfuse_package_disables_the_transport(
        slow: SlowModules, langfuse_keys: None, caplog: pytest.LogCaptureFixture) -> None:
    from backend.core.ouroboros.governance.comms.langfuse_transport import LangfuseTransport

    slow.add("langfuse", 0.0, fail=RuntimeError("a broken exporter"))
    transport = LangfuseTransport()
    dispatched: List[Any] = []

    async def dispatch(msg: Any) -> None:
        dispatched.append(msg)
    transport._dispatch = dispatch
    with caplog.at_level(logging.WARNING, logger="Ouroboros.LangfuseTransport"):
        asyncio.run(transport.send(_message("INTENT")))
    assert not transport.is_active and dispatched == []
    assert [r.getMessage() for r in caplog.records
            if r.name == "Ouroboros.LangfuseTransport"] == ["Langfuse client creation failed: a broken exporter"]


def test_without_keys_langfuse_is_never_imported(slow: SlowModules, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core.ouroboros.governance.comms.langfuse_transport import LangfuseTransport

    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    begun = slow.add("langfuse", 0.0, Langfuse=object)
    transport = LangfuseTransport()
    dispatched: List[Any] = []

    async def dispatch(msg: Any) -> None:
        dispatched.append(msg)
    transport._dispatch = dispatch
    asyncio.run(transport.send(_message("INTENT")))
    assert not transport.is_active and not begun.is_set() and dispatched == []


def test_a_send_cancelled_while_the_client_is_built_leaves_it_to_the_next(
        gap: Gap, slow: SlowModules, langfuse_keys: None) -> None:
    from backend.core.ouroboros.governance.comms.langfuse_transport import LangfuseTransport

    class Langfuse:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def trace(self, **kwargs: Any) -> Any:
            return SimpleNamespace()
    begun = slow.add("langfuse", gap.slow_s, Langfuse=Langfuse)
    transport = LangfuseTransport()

    async def body() -> None:
        first = asyncio.ensure_future(transport.send(_message("INTENT")))
        await reached(begun)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert transport._client_pending is True and transport._langfuse is None
        await transport.send(_message("INTENT"))
    asyncio.run(body())
    assert transport._langfuse is not None and transport._client_pending is False


def test_a_given_client_is_used_as_given() -> None:
    from backend.core.ouroboros.governance.comms.langfuse_transport import LangfuseTransport

    client = object()
    transport = LangfuseTransport(langfuse_client=client)
    assert transport._langfuse is client and transport._client_pending is False and transport.is_active


# ── 5. browsing: Playwright on the first navigation ───────────────────────
class _FakeEngine:
    def __init__(self, outcomes: List[Tuple[bool, bool]]) -> None:
        self._initialized, self.missing, self.starts = False, False, 0
        self._outcomes = outcomes

    async def initialize(self) -> bool:
        self.starts += 1
        await asyncio.sleep(0)
        started, missing = self._outcomes.pop(0)
        self._initialized, self.missing = started, missing
        return started

    async def navigate(self, url: str, **_: Any) -> Dict[str, Any]:
        return {"success": True, "url": url, "title": "T"}

    async def get_page(self, tab_id: Any = None) -> None:
        return None

    async def shutdown(self) -> None:
        pass


def _browsing_agent(monkeypatch: pytest.MonkeyPatch, outcomes: List[Tuple[bool, bool]]) -> Any:
    from backend.browsing import browsing_agent as ba

    monkeypatch.setattr(ba, "_playwright_installed", lambda: True)
    agent = ba.BrowsingAgent()
    agent._engine = _FakeEngine(outcomes)
    agent._telemetry = SimpleNamespace(emit=_no_emit)
    return agent


async def _no_emit(*args: Any, **kwargs: Any) -> None:
    pass


def test_the_browsing_agent_starts_no_browser_at_boot(gap: Gap, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.browsing import browsing_agent as ba

    async def must_not_start(self: Any) -> bool:
        raise AssertionError("Playwright started at boot")
    monkeypatch.setattr(ba.BrowsingEngine, "initialize", must_not_start)
    monkeypatch.setattr(ba, "_browsing_agent", None)
    monkeypatch.setattr(ba, "_browsing_async_lock", None)
    monkeypatch.setattr(ba, "_atexit_registered", True)
    monkeypatch.delenv("BROWSE_DISABLED", raising=False)

    agent, health = asyncio.run(gap.watch(ba.get_browsing_agent()))
    assert health["stalls"] == 0, gap.held(health)
    assert agent is not None and agent._engine._initialized is False
    assert agent._playwright_available is ba._playwright_installed()


def test_the_first_navigation_starts_the_browser_once(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _browsing_agent(monkeypatch, [(True, False)])

    async def body() -> List[Any]:
        await agent.on_initialize()
        assert agent._engine.starts == 0
        both = await asyncio.gather(agent.execute_task({"action": "navigate", "url": "example.org"}),
                                    agent.execute_task({"action": "navigate", "url": "example.com"}))
        return list(both)
    results = asyncio.run(body())
    assert agent._engine.starts == 1 and [r["success"] for r in results] == [True, True]
    assert results[0]["url"] == "https://example.org"


def test_actions_without_a_page_never_start_the_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _browsing_agent(monkeypatch, [])

    async def body() -> List[Any]:
        await agent.on_initialize()
        return [await agent.execute_task({"action": a, "tab_id": "t", "selector": "body"})
                for a in ("extract", "get_page_content", "fill_form", "summarize_page", "query_elements")] + [
            await agent.execute_task({"action": "navigate", "url": ""})]
    results = asyncio.run(body())
    assert agent._engine.starts == 0
    assert [r["error"] for r in results] == ["No active page"] * 5 + ["No URL provided"]


def test_playwright_found_missing_at_start_is_not_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _browsing_agent(monkeypatch, [(False, True)])

    async def body() -> List[Any]:
        await agent.on_initialize()
        return [await agent.execute_task({"action": "navigate", "url": "example.org"}) for _ in range(2)]
    results = asyncio.run(body())
    assert agent._engine.starts == 1 and agent._playwright_available is False
    assert [r["success"] for r in results] == [False, False]


def test_a_browser_that_failed_to_start_is_tried_by_the_next_navigation(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _browsing_agent(monkeypatch, [(False, False), (True, False)])

    async def body() -> List[Any]:
        await agent.on_initialize()
        return [await agent.execute_task({"action": "navigate", "url": "example.org"}) for _ in range(2)]
    results = asyncio.run(body())
    assert agent._engine.starts == 2 and [r["success"] for r in results] == [False, True]
    assert agent._playwright_available is True


def test_a_second_navigation_uses_the_browser_the_first_started(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _browsing_agent(monkeypatch, [(True, False)])

    async def body() -> List[Any]:
        await agent.on_initialize()
        return [await agent.execute_task({"action": "navigate", "url": u}) for u in ("a.org", "b.org")]
    results = asyncio.run(body())
    assert agent._engine.starts == 1 and [r["success"] for r in results] == [True, True]


def test_no_browser_is_started_when_playwright_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _browsing_agent(monkeypatch, [(True, False)])
    agent._playwright_available = False
    assert asyncio.run(agent._engine_ready()) is False and agent._engine.starts == 0


def test_a_real_engine_whose_driver_fails_is_not_called_missing(
        slow: SlowModules, monkeypatch: pytest.MonkeyPatch) -> None:
    """Playwright imports but its driver does not start: the engine says it
    failed (not that Playwright is missing), so the next navigation tries again."""
    from backend.browsing import browsing_agent as ba

    for name in [n for n in sys.modules if n == "playwright" or n.startswith("playwright.")]:
        monkeypatch.delitem(sys.modules, name)
    starts: List[int] = []

    class Driver:
        async def start(self) -> Any:
            starts.append(1)
            raise RuntimeError("the driver did not start")
    slow.add("playwright.async_api", 0.0, async_playwright=Driver)
    monkeypatch.setattr(ba, "_playwright_installed", lambda: True)
    agent = ba.BrowsingAgent()
    agent._telemetry = SimpleNamespace(emit=_no_emit)

    async def body() -> List[Any]:
        await agent.on_initialize()
        return [await agent.execute_task({"action": "navigate", "url": "example.org"}) for _ in range(2)]
    results = asyncio.run(body())
    assert [r["success"] for r in results] == [False, False] and starts == [1, 1]
    assert agent._engine.missing is False and agent._playwright_available is True
    assert agent._engine._initialized is False


def test_the_engine_says_playwright_is_missing(slow: SlowModules) -> None:
    from backend.browsing.browsing_agent import BrowsingEngine

    for name in [n for n in sys.modules if n == "playwright" or n.startswith("playwright.")]:
        sys.modules.pop(name)
    slow.add("playwright.async_api", 0.0, fail=ImportError("not installed"))
    engine = BrowsingEngine()
    assert asyncio.run(engine.initialize()) is False and engine.missing is True


def test_playwright_is_looked_for_without_being_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.browsing import browsing_agent as ba

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == "playwright" else object())
    assert ba._playwright_installed() is False

    def broken(name: str) -> Any:
        raise ValueError("playwright.__spec__ is None")
    monkeypatch.setattr(importlib.util, "find_spec", broken)
    assert ba._playwright_installed() is False


# ── 6. the display server is not asked on the loop ─────────────────────────
WATCHED = ({"id": 2, "name": "LG", "main": False, "frame": (1440, 0, 2560, 1440), "visible": (1440, 0, 2560, 1440),
            "scale": 1.0},
           {"id": 1, "name": "Built-in", "main": True, "frame": (0, 0, 1440, 900), "visible": (0, 25, 1440, 875),
            "scale": 2.0})


def test_the_display_module_offers_its_off_loop_readers() -> None:
    from backend.core import native_display

    assert {"display_of_window", "displays", "displays_from_watch", "displays_off_loop", "main_display_size",
            "refresh_hz"} == set(native_display.__all__)
    assert all(callable(getattr(native_display, name)) for name in native_display.__all__)


def test_the_watch_displays_are_read_in_the_display_servers_shape() -> None:
    from backend.core.native_display import displays_from_watch

    assert displays_from_watch(WATCHED) == [
        {"display_id": 1, "width": 1440, "height": 900, "position": (0, 0), "is_primary": True},
        {"display_id": 2, "width": 2560, "height": 1440, "position": (1440, 0), "is_primary": False}]
    assert displays_from_watch(()) == [] and displays_from_watch(None) == []
    assert displays_from_watch(({"id": None, "main": True, "frame": (0, 0, 1, 1)},) + WATCHED) == []
    assert displays_from_watch(({"id": True, "main": True, "frame": (0, 0, 1, 1)},)) == []
    assert displays_from_watch(({"id": 3, "main": True, "frame": (0, 0, 1)},)) == []
    assert displays_from_watch(("not a display",)) == []


@pytest.fixture
def display_server(gap: Gap, monkeypatch: pytest.MonkeyPatch) -> List[bool]:
    """The display server, slow (as during a reconfiguration); who asked it."""
    from backend.core import native_display

    asked: List[bool] = []

    def displays() -> List[Dict[str, Any]]:
        asked.append(threading.current_thread() is threading.main_thread())
        hold("the display server's answer")
        return [{"display_id": 7, "width": 1512, "height": 982, "position": (0, 0), "is_primary": True}]
    monkeypatch.setattr(native_display, "displays", displays)
    return asked


def test_a_scan_with_no_watch_report_asks_the_display_server_off_the_loop(
        gap: Gap, display_server: List[bool]) -> None:
    from backend.core import desktop_watch
    from backend.vision.situational_awareness.core_engine import SituationalAwarenessEngine

    desktop_watch.reset_for_tests()
    engine = SituationalAwarenessEngine()
    snapshot, health = asyncio.run(gap.watch(engine._capture_environment_snapshot()))
    assert health["stalls"] == 0, gap.held(health)
    assert display_server == [False]
    assert snapshot.screen_resolution == (1512, 982) and snapshot.display_topology["display_count"] == 1


def test_a_scan_takes_the_displays_of_the_event_that_woke_it(display_server: List[bool]) -> None:
    from backend.core import desktop_watch
    from backend.vision.situational_awareness.core_engine import SituationalAwarenessEngine

    event = desktop_watch.DesktopEvent(desktop_watch.DISPLAYS_CHANGED,
                                       desktop_watch.DesktopState(displays=WATCHED), None)
    snapshot = asyncio.run(SituationalAwarenessEngine()._capture_environment_snapshot(event))
    assert display_server == []
    assert snapshot.screen_resolution == (1440, 900)
    assert snapshot.display_topology["primary_display_id"] == 1 and snapshot.display_topology["display_count"] == 2


def test_a_scan_with_no_event_takes_the_live_watchs_displays(
        display_server: List[bool], monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import desktop_watch
    from backend.vision.situational_awareness.core_engine import SituationalAwarenessEngine

    desktop_watch.reset_for_tests()
    watch = desktop_watch.get_desktop_watch()
    watch.state = desktop_watch.DesktopState(displays=WATCHED)
    monkeypatch.setattr(watch, "_live", True)
    try:
        snapshot = asyncio.run(SituationalAwarenessEngine()._capture_environment_snapshot())
    finally:
        desktop_watch.reset_for_tests()
    assert display_server == [] and snapshot.screen_resolution == (1440, 900)


def test_an_unchanged_topology_is_not_said_to_have_changed(
        caplog: pytest.LogCaptureFixture, display_server: List[bool]) -> None:
    from backend.core.native_display import displays_from_watch
    from backend.vision.situational_awareness.core_engine import MultiDisplayAwareness

    awareness = MultiDisplayAwareness()
    shown = displays_from_watch(WATCHED)

    async def body() -> None:
        first = await awareness.update_topology(shown)
        second = await awareness.update_topology(list(shown))
        assert first == second and "timestamp" not in second
    with caplog.at_level(logging.DEBUG):
        asyncio.run(body())
    said = [r.levelno for r in caplog.records if "[SAI-DISPLAY] Updated topology" in r.getMessage()]
    assert said == [logging.INFO, logging.DEBUG] and display_server == []
    assert awareness.last_update > 0


def test_the_monitoring_loop_hands_each_scan_the_event_that_woke_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.vision.situational_awareness.core_engine import SituationalAwarenessEngine

    engine = SituationalAwarenessEngine()
    woke = [SimpleNamespace(state="first"), None]
    scanned: List[Any] = []

    async def capture(event: Any = None) -> Any:
        scanned.append(event)
        return SimpleNamespace(has_changed_from=lambda other: False)

    async def until_next() -> Any:
        if not woke:
            engine.is_monitoring = False
            return None
        return woke.pop(0)
    monkeypatch.setattr(engine, "_capture_environment_snapshot", capture)
    monkeypatch.setattr(engine, "_until_next_scan", until_next)
    engine.is_monitoring = True
    engine.current_snapshot = SimpleNamespace()
    asyncio.run(engine._monitoring_loop())
    assert [getattr(e, "state", e) for e in scanned] == [None, "first", None]

def test_a_scan_that_failed_is_retried_without_the_event_that_woke_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure after a scan (its changes, or the wait for the next) is not
    the next scan's reason: it scans as on the backstop, without that event."""
    from backend.vision.situational_awareness.core_engine import SituationalAwarenessEngine

    engine = SituationalAwarenessEngine()
    engine.monitoring_interval = 0.0
    woke: List[Any] = [SimpleNamespace(state="first"), RuntimeError("the watch broke")]
    scanned: List[Any] = []

    async def capture(event: Any = None) -> Any:
        scanned.append(event)
        return SimpleNamespace(has_changed_from=lambda other: False)

    async def until_next() -> Any:
        if not woke:
            engine.is_monitoring = False
            return None
        step = woke.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step
    monkeypatch.setattr(engine, "_capture_environment_snapshot", capture)
    monkeypatch.setattr(engine, "_until_next_scan", until_next)
    engine.is_monitoring = True
    engine.current_snapshot = SimpleNamespace()
    asyncio.run(engine._monitoring_loop())
    assert [getattr(e, "state", e) for e in scanned] == [None, "first", None]


def test_the_next_scan_waits_for_the_watchs_event_and_hands_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import desktop_watch
    from backend.vision.situational_awareness.core_engine import SituationalAwarenessEngine

    asked: List[Any] = []
    event = SimpleNamespace(kind=desktop_watch.DISPLAYS_CHANGED)

    class Watch:
        live = True

        def start(self) -> bool:
            return True

        async def next_event(self, kinds: Any, timeout: float) -> Any:
            asked.append((tuple(kinds), timeout))
            return event
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: Watch())
    monkeypatch.setenv("JARVIS_SAI_BACKSTOP_S", "")             # set but empty: the default stands
    assert asyncio.run(SituationalAwarenessEngine()._until_next_scan()) is event
    assert asked == [((desktop_watch.DISPLAYS_CHANGED, desktop_watch.SPACE_CHANGED), 300.0)]


def test_with_no_watch_the_next_scan_waits_its_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import desktop_watch
    from backend.vision.situational_awareness.core_engine import SituationalAwarenessEngine

    class NoWatch:
        live = False

        def start(self) -> bool:
            return False
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: NoWatch())
    engine = SituationalAwarenessEngine()
    engine.monitoring_interval = max_loop_gap_s()

    async def body() -> Tuple[Any, float]:
        began = time.monotonic()
        woke = await engine._until_next_scan()
        return woke, time.monotonic() - began
    woke, waited = asyncio.run(body())
    assert woke is None and waited >= engine.monitoring_interval


# ── 7. the command processor, before the first turn ───────────────────────
class _Processor:
    async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
        return {"response": f"did {text}", "id": request_id}


@pytest.fixture
def processor_module(slow: SlowModules, gap: Gap, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    from backend.audio import mac_voice_loop as mvl

    made: List[bool] = []

    def get_unified_processor() -> _Processor:
        made.append(threading.current_thread() is threading.main_thread())
        hold("the command processor's construction")
        return _Processor()
    name = f"{ROOT}.unified_command_processor"
    begun = slow.add(name, gap.slow_s, get_unified_processor=get_unified_processor)
    monkeypatch.setattr(mvl, "_PROCESSOR_MODULE", name)
    monkeypatch.setattr(mvl, "_PROCESSOR", {})
    return {"name": name, "made": made, "begun": begun}


def test_a_first_turn_during_the_build_waits_for_it_not_the_loop(
        gap: Gap, slow: SlowModules, processor_module: Dict[str, Any]) -> None:
    """install's build is under way (its module's lock held by the import
    worker) when the first turn asks for the processor: the turn's command
    waits, the loop does not."""
    from backend.audio import mac_voice_loop as mvl

    async def body() -> Any:
        build = asyncio.ensure_future(mvl._prepare_processor())
        await reached(processor_module["begun"])
        processor = mvl._default_processor()           # what _on_turn asks
        result = await processor.process_command("hello", request_id="c1")
        await build
        return processor, result

    (processor, result), health = asyncio.run(gap.watch(body()))
    assert health["stalls"] == 0, gap.held(health)
    assert isinstance(processor, mvl._ProcessorBeingBuilt)
    assert result == {"response": "did hello", "id": "c1"}
    assert slow.on_loop_thread[processor_module["name"]] is False and processor_module["made"] == [False]
    assert slow.thread_of[processor_module["name"]].startswith(IMPORT_WORKER)
    assert isinstance(mvl._default_processor(), _Processor)   # every later turn: the processor itself


def _stub_install(monkeypatch: pytest.MonkeyPatch) -> Any:
    """``install``'s other effects (the daemon, the voiceprint model, the DSP
    build) stubbed; a link that accepts what it is sent."""
    from backend.audio import dsp_core
    from backend.audio import mac_voice_loop as mvl
    from backend.hud import voice_identity
    # What install() itself imports (it is synchronous): loaded by the boot
    # long before the voice loop is installed, so loaded here too -- the
    # measurement is of the processor, not of these first imports.
    importlib.import_module("backend.voice.asr_context")
    importlib.import_module("backend.voice.turn_lexicon")
    importlib.import_module("backend.core.spend_pools")
    importlib.import_module("backend.core.progress_feedback")
    importlib.import_module("backend.core.ouroboros.governance.link_transport")

    async def nothing() -> None:
        pass
    monkeypatch.setattr(mvl, "_warm_first_turn", nothing)
    monkeypatch.setattr(mvl, "_engage_model_pin", lambda: None)
    monkeypatch.setattr(dsp_core, "ensure_native", nothing)
    monkeypatch.setattr(voice_identity, "get_voice_identity", lambda: SimpleNamespace(warm=nothing))

    class Link:
        _config = staticmethod(lambda: {})

        def on(self, kind: str, fn: Any) -> None:
            pass

        async def _send(self, msg: Dict[str, Any]) -> bool:
            return True

        async def set_asr_context(self, phrases: Any, digest: str) -> bool:
            return True
    return Link()


def test_install_builds_the_processor_before_any_turn(
        gap: Gap, processor_module: Dict[str, Any], monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture) -> None:
    from backend.audio import mac_voice_loop as mvl

    link = _stub_install(monkeypatch)

    async def body() -> Any:
        loop = mvl.install(link)
        await asyncio.gather(*list(loop._tasks), return_exceptions=True)
        return loop
    with caplog.at_level(logging.INFO, logger="JARVIS.MacVoiceLoop"):
        loop, health = asyncio.run(gap.watch(body()))
    assert health["stalls"] == 0, gap.held(health)
    assert any("command processor ready (built off the loop in" in r.getMessage() for r in caplog.records)
    assert processor_module["made"] == [False] and isinstance(mvl._PROCESSOR.get("ready"), _Processor)
    assert loop._processor is None


def test_install_given_a_processor_builds_none(processor_module: Dict[str, Any],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.audio import mac_voice_loop as mvl

    link = _stub_install(monkeypatch)
    given = _Processor()

    async def body() -> Any:
        loop = mvl.install(link, processor=given)
        await asyncio.gather(*list(loop._tasks), return_exceptions=True)
        return loop
    loop = asyncio.run(body())
    assert loop._processor is given and processor_module["made"] == [] and mvl._PROCESSOR == {}
    assert not processor_module["begun"].is_set()


def test_a_failed_build_fails_that_command_and_is_begun_again(
        slow: SlowModules, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    from backend.audio import mac_voice_loop as mvl

    name = f"{ROOT}.broken_processor"
    slow.add(name, 0.0, fail=ImportError("its module is broken"))
    monkeypatch.setattr(mvl, "_PROCESSOR_MODULE", name)
    monkeypatch.setattr(mvl, "_PROCESSOR", {})

    async def body() -> Tuple[Any, Any]:
        await mvl._prepare_processor()               # says so; never raises
        first = mvl._PROCESSOR["building"]
        with pytest.raises(ImportError):
            await mvl._default_processor().process_command("x")
        slow.table[name] = (0.0, None, {"get_unified_processor": _Processor})
        sys.modules.pop(name, None)
        result = await mvl._default_processor().process_command("y", request_id="r")
        return first, result
    with caplog.at_level(logging.WARNING, logger="JARVIS.MacVoiceLoop"):
        first, result = asyncio.run(body())
    assert first is not mvl._PROCESSOR["building"] and result == {"response": "did y", "id": "r"}
    said = [r for r in caplog.records if "command processor not built ahead of the first turn" in r.getMessage()]
    assert len(said) == 1 and said[0].exc_info and said[0].exc_info[0] is ImportError   # once, with its cause


def test_preparing_the_processor_passes_a_cancellation_through(processor_module: Dict[str, Any]) -> None:
    from backend.audio import mac_voice_loop as mvl

    async def body() -> Tuple[bool, Any]:
        prepare = asyncio.ensure_future(mvl._prepare_processor())
        await reached(processor_module["begun"])
        prepare.cancel()
        try:
            await prepare
        except asyncio.CancelledError:
            pass
        return prepare.cancelled(), await mvl._PROCESSOR["building"]   # the build itself goes on
    cancelled, built = asyncio.run(body())
    assert cancelled is True and isinstance(built, _Processor)


def test_a_command_cancelled_while_waiting_leaves_the_build_running(
        processor_module: Dict[str, Any]) -> None:
    from backend.audio import mac_voice_loop as mvl

    async def body() -> Any:
        waiting = asyncio.ensure_future(mvl._default_processor().process_command("x"))
        await reached(processor_module["begun"])
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        build = mvl._PROCESSOR["building"]
        assert not build.cancelled()
        return await build
    assert isinstance(asyncio.run(body()), _Processor)


def test_a_build_of_a_closed_loop_is_not_awaited_on_a_new_one(processor_module: Dict[str, Any]) -> None:
    from backend.audio import mac_voice_loop as mvl

    async def start() -> Any:
        return mvl._processor_build()
    stale = asyncio.run(start())                     # that loop closed with the build in it

    async def again() -> Any:
        fresh = mvl._processor_build()
        assert fresh is not stale and fresh is mvl._processor_build()
        return await fresh
    assert isinstance(asyncio.run(again()), _Processor)


def test_with_no_running_loop_the_processor_is_built_where_asked(processor_module: Dict[str, Any]) -> None:
    from backend.audio import mac_voice_loop as mvl

    made: Dict[str, Any] = {}

    def elsewhere() -> None:
        made["p"] = mvl._default_processor()
    worker = threading.Thread(target=elsewhere)
    worker.start()
    worker.join(timeout=60)
    assert isinstance(made["p"], _Processor) and mvl._PROCESSOR["ready"] is made["p"]
    assert mvl._default_processor() is made["p"]


# ── 8. yabai: desktop truth's async look ──────────────────────────────────
@pytest.fixture
def yabai_look(gap: Gap, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    from backend.core import desktop_truth

    state: Dict[str, Any] = {"asked_on_loop_thread": [], "answers": True}

    def look(*, fresh: bool = False) -> Any:
        state["asked_on_loop_thread"].append(threading.current_thread() is threading.main_thread())
        hold("yabai's answer")
        return desktop_truth.YabaiHealth(
            desktop_truth.RUNNING_HEALTHY if state["answers"] else desktop_truth.NOT_INSTALLED)
    monkeypatch.setattr(desktop_truth, "yabai_health_sync", look)
    return state


def test_yabai_intelligence_asks_yabai_off_the_loop(gap: Gap, yabai_look: Dict[str, Any],
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.intelligence import yabai_spatial_intelligence as ysi

    monkeypatch.setattr(ysi, "_yabai_instance", None)

    async def body() -> Tuple[Any, bool]:
        si = await ysi.get_yabai_intelligence()
        return si, si.yabai_available

    (si, available), health = asyncio.run(gap.watch(body()))
    assert health["stalls"] == 0, gap.held(health)
    assert available is True and yabai_look["asked_on_loop_thread"] == [False]
    assert si.get_metrics()["yabai_available"] is True


def test_a_stale_yabai_answer_is_refreshed_in_the_background(
        gap: Gap, yabai_look: Dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import desktop_truth
    from backend.intelligence.yabai_spatial_intelligence import YabaiSpatialIntelligence

    si = YabaiSpatialIntelligence()
    assert yabai_look["asked_on_loop_thread"] == []           # construction asks nothing
    monkeypatch.setattr(desktop_truth, "health_ttl_s", lambda: 0.0)

    async def body() -> List[bool]:
        seen = [si.yabai_available]                          # never asked: False, a look begun
        refresh = si._yabai_refresh
        seen.append(si.yabai_available)                      # one look at a time
        assert si._yabai_refresh is refresh
        await refresh
        yabai_look["answers"] = False
        seen.append(si.yabai_available)                      # the last answer, a new look begun
        await si._yabai_refresh
        seen.append(si.yabai_available)
        await si._yabai_refresh
        return seen
    seen, health = asyncio.run(gap.watch(body()))
    assert health["stalls"] == 0, gap.held(health)
    assert seen == [False, False, True, False]
    assert yabai_look["asked_on_loop_thread"] and not any(yabai_look["asked_on_loop_thread"])


def test_a_fresh_yabai_answer_asks_nothing(yabai_look: Dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import desktop_truth
    from backend.intelligence.yabai_spatial_intelligence import YabaiSpatialIntelligence

    si = YabaiSpatialIntelligence()
    monkeypatch.setattr(desktop_truth, "health_ttl_s", lambda: 3600.0)

    async def body() -> Tuple[bool, bool]:
        first = await si.refresh_yabai_available()
        return first, si.yabai_available
    assert asyncio.run(body()) == (True, True)
    assert len(yabai_look["asked_on_loop_thread"]) == 1 and si._yabai_refresh is None


def test_the_yabai_watch_tells_the_answer(yabai_look: Dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import desktop_truth
    from backend.intelligence.yabai_spatial_intelligence import YabaiSpatialIntelligence

    si = YabaiSpatialIntelligence()
    monkeypatch.setattr(desktop_truth, "health_ttl_s", lambda: 3600.0)

    async def body() -> bool:
        await si._follow_yabai(SimpleNamespace(available=True))
        return si.yabai_available
    assert asyncio.run(body()) is True and yabai_look["asked_on_loop_thread"] == []


def test_off_any_loop_yabai_is_asked_on_the_callers_thread(yabai_look: Dict[str, Any]) -> None:
    from backend.intelligence.yabai_spatial_intelligence import YabaiSpatialIntelligence

    si = YabaiSpatialIntelligence()
    seen: Dict[str, bool] = {}
    worker = threading.Thread(target=lambda: seen.update(available=si.yabai_available))
    worker.start()
    worker.join(timeout=60)
    assert seen == {"available": True} and yabai_look["asked_on_loop_thread"] == [False]


def test_a_failed_yabai_look_answers_no(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import desktop_truth
    from backend.intelligence.yabai_spatial_intelligence import YabaiSpatialIntelligence

    def broken(*, fresh: bool = False) -> Any:
        raise OSError("no socket")
    monkeypatch.setattr(desktop_truth, "yabai_health_sync", broken)
    si = YabaiSpatialIntelligence()
    si._yabai_answers = True
    assert asyncio.run(si.refresh_yabai_available()) is False and si._yabai_answers is False
    si._yabai_answers = True
    assert si._check_yabai_fast() is False



def test_failed_yabai_looks_are_said(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    from backend.core import desktop_truth
    from backend.intelligence.yabai_spatial_intelligence import YabaiSpatialIntelligence

    async def refused() -> Any:
        raise OSError("no socket")

    def no_ttl() -> float:
        raise RuntimeError("no ttl")
    monkeypatch.setattr(desktop_truth, "yabai_health", refused)
    monkeypatch.setattr(desktop_truth, "health_ttl_s", no_ttl)
    si = YabaiSpatialIntelligence()
    si._yabai_answers = True                        # an answer to judge the age of
    with caplog.at_level(logging.DEBUG, logger="backend.intelligence.yabai_spatial_intelligence"):
        si._refresh_when_stale()
        assert asyncio.run(si.refresh_yabai_available()) is False
    said = [r.getMessage() for r in caplog.records]
    assert "[YABAI-SI] background yabai look not started: no ttl" in said
    assert "[YABAI-SI] yabai look failed: no socket" in said

# ── 9. the screencapture fallback's image work ────────────────────────────
@pytest.fixture
def capture_loop(gap: Gap, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """A LeanVisionLoop whose screencapture child is a stand-in that writes a
    picture (nothing is captured), and whose encode is slow."""
    from PIL import Image

    from backend.vision import lean_loop

    state: Dict[str, Any] = {"spawned": [], "encoded_on_loop_thread": [], "rc": 0}
    monkeypatch.setattr(lean_loop, "_TMP_DIR", str(tmp_path / "cu"))

    class Child:
        def __init__(self, path: str) -> None:
            self.path = path

        async def wait(self) -> int:
            if state["rc"] == 0:
                Image.new("RGB", (64, 40), (10, 20, 30)).save(self.path)
            return state["rc"]

    async def spawn(*argv: Any, **kwargs: Any) -> Child:
        state["spawned"].append(argv)
        return Child(argv[-1])
    monkeypatch.setattr(lean_loop.asyncio, "create_subprocess_exec", spawn)
    real = lean_loop.LeanVisionLoop._encode_cu_frame

    def slow_encode(self: Any, img: Any) -> str:
        state["encoded_on_loop_thread"].append(threading.current_thread() is threading.main_thread())
        hold("the frame's encode")
        return real(self, img)
    monkeypatch.setattr(lean_loop.LeanVisionLoop, "_encode_cu_frame", slow_encode)
    vision = lean_loop.LeanVisionLoop()
    vision._screen_size = (1440, 900)
    state["loop"], state["dir"] = vision, tmp_path / "cu"
    return state


def test_the_screencapture_frame_is_encoded_off_the_loop(gap: Gap, capture_loop: Dict[str, Any]) -> None:
    import base64

    frame, health = asyncio.run(gap.watch(capture_loop["loop"]._screencapture_fallback()))
    assert health["stalls"] == 0, gap.held(health)
    assert capture_loop["encoded_on_loop_thread"] == [False]
    assert base64.b64decode(frame)[:8] == b"\x89PNG\r\n\x1a\n"
    assert capture_loop["loop"]._cu_scale == (1440 / 1280, 900 / 800)
    assert capture_loop["spawned"][0][:4] == ("screencapture", "-x", "-m", "-C")
    assert list(capture_loop["dir"].iterdir()) == []                 # its temp file removed


def test_a_capture_folder_that_exists_already_is_used(capture_loop: Dict[str, Any]) -> None:
    capture_loop["dir"].mkdir(parents=True)
    assert asyncio.run(capture_loop["loop"]._screencapture_fallback())
    assert list(capture_loop["dir"].iterdir()) == []


def test_a_failed_screencapture_leaves_no_file_and_no_frame(capture_loop: Dict[str, Any]) -> None:
    capture_loop["rc"] = 1
    assert asyncio.run(capture_loop["loop"]._screencapture_fallback()) is None
    assert capture_loop["encoded_on_loop_thread"] == [] and list(capture_loop["dir"].iterdir()) == []


def test_an_unreadable_capture_is_an_error_not_a_frame(capture_loop: Dict[str, Any],
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.vision import lean_loop

    def unreadable(self: Any, path: str) -> str:
        raise OSError("cannot identify image file")
    monkeypatch.setattr(lean_loop.LeanVisionLoop, "_encode_cu_file", unreadable)
    assert asyncio.run(capture_loop["loop"]._screencapture_fallback()) is None
    assert list(capture_loop["dir"].iterdir()) == []


def test_the_windows_grab_is_encoded_off_the_loop(gap: Gap, capture_loop: Dict[str, Any],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image, ImageGrab

    monkeypatch.setattr(ImageGrab, "grab", lambda: Image.new("RGB", (64, 40)))
    frame, health = asyncio.run(gap.watch(capture_loop["loop"]._imagegrab_capture()))
    assert health["stalls"] == 0, gap.held(health)
    assert frame and capture_loop["encoded_on_loop_thread"] == [False]


def test_discarding_a_file_that_is_gone_is_fine(tmp_path: Path) -> None:
    from backend.vision.lean_loop import LeanVisionLoop

    there = tmp_path / "x.png"
    there.write_bytes(b"x")
    LeanVisionLoop._discard_file(str(there))
    LeanVisionLoop._discard_file(str(there))
    assert not there.exists()
