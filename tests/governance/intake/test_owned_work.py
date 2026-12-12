"""intake.owned_work: what a service started, it stops and waits for -- within a bound, and said when not.

Adversarial: a task that swallows its cancellation, a task of another loop,
the stopping task itself among its own tasks, a stop that forgets its task
before anyone awaited it, a policy that does not hold -- and the source
contract the whole approach rests on (a background task is HELD by what
started it).
"""
from __future__ import annotations

import ast
import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core import policy_file
from backend.core import recurring_failure
from backend.core.ouroboros.governance.intake import owned_work as ow
from backend.core.ouroboros.governance.intake.intake_layer_service import IntakeLayerConfig, IntakeServiceState

REPO = Path(__file__).resolve().parents[3]
INTAKE = "backend/core/ouroboros/governance/intake"


@pytest.fixture(autouse=True)
def _fresh():
    ow.reset_for_tests()
    yield
    ow.reset_for_tests()


def use(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    def section(name: str) -> Any:
        assert name == ow.SECTION
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(policy_file, "section", section)


@pytest.fixture
def notes(monkeypatch) -> List[Tuple[str, str, str]]:
    seen: List[Tuple[str, str, str]] = []
    monkeypatch.setattr(recurring_failure, "note",
                        lambda exc, *, site, now=None: seen.append((type(exc).__name__, str(exc), site)) or 0.0)
    return seen


async def forever() -> None:
    await asyncio.Event().wait()


async def deaf(release: asyncio.Event) -> None:
    """Swallows every cancellation until *release*: the task a stop cannot end."""
    while not release.is_set():
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass


# ------------------------------------------------------------------ the policy
def test_the_shipped_policy_holds():
    assert isinstance(ow.parse(policy_file.section(ow.SECTION)), ow.Bounds)
    assert ow.bounds().stop_timeout_s > 0


@pytest.mark.parametrize("section", [None, [], {}, {"stop_timeout_s": -1}, {"stop_timeout_s": True},
                                     {"stop_timeout_s": "10"}, {"stop_timeout_s": float("nan")},
                                     {"stop_timeout": 10}])
def test_a_section_that_does_not_hold_is_refused(section):
    with pytest.raises(ValueError):
        ow.parse(section)


@pytest.mark.parametrize("section, said", [
    (None, "not a mapping"), ([], "not a mapping"), ({}, "None is not a number of seconds"),
    ({"stop_timeout_s": -2}, "-2 is not a number of seconds"),
])
def test_the_refusal_names_what_does_not_hold(section, said):
    with pytest.raises(ValueError, match=said):
        ow.parse(section)


def test_zero_and_fractions_are_seconds():
    assert ow.parse({"stop_timeout_s": 0}) == ow.Bounds(0.0)
    assert ow.parse({"stop_timeout_s": 2.5, "other": 1}) == ow.Bounds(2.5)


@pytest.mark.parametrize("bad", [{"stop_timeout_s": -1}, RuntimeError("no policy")])
def test_a_policy_that_does_not_hold_is_said_once(monkeypatch, caplog, bad):
    use(monkeypatch, bad)
    with caplog.at_level(logging.WARNING, logger=ow.logger.name):
        assert ow.bounds() is None and ow.bounds() is None
    said = [r.getMessage() for r in caplog.records if "does not hold" in r.getMessage()]
    assert len(said) == 1 and repr(ow.SECTION) in said[0]


# ------------------------------------------------------------------ what an owner holds
async def test_every_task_an_attribute_references_is_found_and_nothing_else():
    made = [asyncio.ensure_future(forever()) for _ in range(6)]

    class Owner:
        def __init__(self) -> None:
            self.one = made[0]
            self.listed = [made[1], "not a task", None]
            self.tupled = (made[2],)
            self.in_set = {made[3]}
            self.by_key = {"k": made[4], "other": 7}
            self.nested = [[made[5]]]               # two levels down: not held by the contract
            self.number, self.text, self.nothing = 3, "task", None

    class Slotted:
        __slots__ = ()
    try:
        assert ow.tasks_held_by(Owner()) == set(made[:5])
        assert ow.tasks_held_by() == set() and ow.tasks_held_by(None, Slotted(), 5, "x") == set()
        assert ow.tasks_held_by(Owner(), None, Owner()) == set(made[:5]), "several owners, one set"
        first, second, third = (type("Part", (), {})() for _ in range(3))
        first.task, second.task, third.tasks = made[0], made[1], [made[5]]
        assert ow.tasks_held_by(first, second, third) == {made[0], made[1], made[5]}, "each owner's, not the first's"
        assert ow.tasks_held_by(third, first) == {made[0], made[5]}
    finally:
        for task in made:
            task.cancel()
        await asyncio.gather(*made, return_exceptions=True)


async def test_finished_tasks_are_held_too_and_left_alone_by_the_settle(notes):
    done = asyncio.ensure_future(asyncio.sleep(0))
    await done

    class Owner:
        task = None

        def __init__(self) -> None:
            self.task = done
    assert ow.tasks_held_by(Owner()) == {done}
    assert await ow.settle({done}, site="t") == () and not done.cancelled() and notes == []


# ------------------------------------------------------------------ settle
async def test_what_still_runs_is_cancelled_and_has_ended_when_settle_returns(notes):
    tasks = {asyncio.ensure_future(forever()) for _ in range(5)}
    await asyncio.sleep(0)
    assert await ow.settle(tasks, site="t") == ()
    assert all(t.done() and t.cancelled() for t in tasks) and notes == []


async def test_a_task_that_takes_turns_to_end_is_waited_for():
    ended: List[str] = []

    async def slow_to_end() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            for _ in range(25):
                await asyncio.sleep(0)              # flushing something on its way out
            ended.append("flushed")
            raise
    task = asyncio.ensure_future(slow_to_end())
    await asyncio.sleep(0)
    assert await ow.settle([task], site="t") == () and ended == ["flushed"] and task.done()


async def test_a_task_its_owner_already_cancelled_is_not_cancelled_again_inside_its_cleanup():
    """A second cancel lands in the cleanup the first one started, and cuts it short."""
    steps: List[str] = []

    async def cleans_up() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            for _ in range(10):
                await asyncio.sleep(0)              # a flush that takes turns
            steps.append("flushed")
            raise
    task = asyncio.ensure_future(cleans_up())
    await asyncio.sleep(0)
    task.cancel()                                   # its owner's stop
    await asyncio.sleep(0)                          # ...and it is now inside its cleanup
    assert await ow.settle([task], site="t") == ()
    assert steps == ["flushed"] and task.cancelled() and task.cancelling() == 1


async def test_where_the_interpreter_cannot_say_a_task_is_cancelled_again():
    class Old:
        """A task of an interpreter without ``cancelling()``."""
    assert ow._asked_to_end(Old()) is False
    fresh = asyncio.ensure_future(forever())
    await asyncio.sleep(0)
    assert ow._asked_to_end(fresh) is False
    fresh.cancel()
    assert ow._asked_to_end(fresh) is True
    await asyncio.gather(fresh, return_exceptions=True)


async def test_the_caller_is_never_cancelled_by_its_own_stop():
    me = asyncio.current_task()
    other = asyncio.ensure_future(forever())
    await asyncio.sleep(0)
    assert await ow.settle({me, other}, site="t") == ()
    assert other.cancelled() and not me.cancelling()


def test_a_task_of_another_loop_is_left_to_its_loop():
    async def make() -> "asyncio.Task[Any]":
        return asyncio.ensure_future(asyncio.sleep(0))
    loop = asyncio.new_event_loop()
    try:
        foreign = loop.run_until_complete(make())   # pending, on a loop that is not running

        async def go() -> Tuple[str, ...]:
            return await ow.settle({foreign}, site="t")
        assert asyncio.run(go()) == ()
        assert not foreign.done() and not foreign.cancelling(), "never touched from another loop"
        loop.run_until_complete(foreign)
    finally:
        loop.close()


async def test_a_task_that_will_not_end_is_named_and_said_through_k6_within_the_bound(monkeypatch, notes):
    use(monkeypatch, {"stop_timeout_s": 0.05})
    release = asyncio.Event()
    stubborn = asyncio.ensure_future(deaf(release))
    stubborn.set_name("wedged-sensor")
    polite = asyncio.ensure_future(forever())
    await asyncio.sleep(0)
    loop = asyncio.get_running_loop()
    began = loop.time()
    try:
        names = await ow.settle({stubborn, polite}, site="IntakeLayerService.stop")
        waited = loop.time() - began
    finally:
        release.set()
        await stubborn
    assert names == ("wedged-sensor (deaf)",) and polite.cancelled()
    assert 0.04 <= waited < 5, "the policy's bound, not for ever"
    assert notes == [("TimeoutError", "wedged-sensor (deaf) still runs 0.05s after it was cancelled",
                      "IntakeLayerService.stop: wedged-sensor (deaf)")]


async def test_each_stubborn_task_is_its_own_site_and_the_names_are_sorted(monkeypatch, notes):
    use(monkeypatch, {"stop_timeout_s": 0})
    release = asyncio.Event()
    tasks = []
    for name in ("zeta", "alpha"):
        task = asyncio.ensure_future(deaf(release))
        task.set_name(name)
        tasks.append(task)
    await asyncio.sleep(0)
    try:
        names = await ow.settle(tasks, site="S")
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert names == ("alpha (deaf)", "zeta (deaf)")
    assert [site for _, _, site in notes] == ["S: alpha (deaf)", "S: zeta (deaf)"]


async def test_with_no_policy_the_tasks_are_cancelled_and_the_wait_is_one_turn(monkeypatch, notes):
    use(monkeypatch, RuntimeError("no policy"))
    release = asyncio.Event()
    stubborn = asyncio.ensure_future(deaf(release))
    polite = asyncio.ensure_future(forever())
    await asyncio.sleep(0)
    turns: List[float] = []
    sleep = asyncio.sleep

    async def counted(delay: float) -> None:
        turns.append(delay)
        await sleep(delay)
    monkeypatch.setattr(asyncio, "sleep", counted)
    try:
        assert await ow.settle({stubborn, polite}, site="t") == ()
    finally:
        monkeypatch.undo()
        release.set()
        await stubborn
    assert turns == [0] and polite.cancelling() and notes == [], "a missing setting never becomes a hang or a claim"


async def test_nothing_to_stop_reads_no_policy_and_waits_for_nothing(monkeypatch, notes):
    read: List[str] = []
    monkeypatch.setattr(policy_file, "section", lambda name: read.append(name) or {"stop_timeout_s": 5})
    finished = asyncio.ensure_future(asyncio.sleep(0))
    await finished
    turns: List[float] = []
    sleep = asyncio.sleep

    async def counted(delay: float) -> None:
        turns.append(delay)
        await sleep(delay)
    monkeypatch.setattr(asyncio, "sleep", counted)
    assert await ow.settle([], site="t") == ()
    assert await ow.settle(iter(()), site="t") == ()
    assert await ow.settle([finished, asyncio.current_task()], site="t") == (), "finished, and the caller: nothing to stop"
    assert read == [] and turns == [] and notes == []


# ------------------------------------------------------------------ the service's stop
def _gls() -> MagicMock:
    gls = MagicMock()
    gls.submit = AsyncMock()
    return gls


class ForgetfulSensor:
    """A sensor whose stop cancels its task and FORGETS it, as fifteen did."""

    def __init__(self) -> None:
        self.ended: List[str] = []
        self._task: Any = None

    def begin(self) -> None:
        self._task = asyncio.ensure_future(self._loop())

    async def _loop(self) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            for _ in range(10):
                await asyncio.sleep(0)
            self.ended.append("ended")
            raise

    def stop(self) -> None:
        self._task.cancel()
        self._task = None


def test_the_real_intake_mark_is_registered_with_what_it_means(pytestconfig):
    """Read here, in a file that does not use the mark: an unregistered mark is a collection error where it is used."""
    said = [line for line in pytestconfig.getini("markers") if line.startswith("real_intake:")]
    assert len(said) == 1 and "stubs nothing" in said[0]


async def test_a_service_that_never_started_stops_nothing(intake, tmp_path, monkeypatch, caplog):
    svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))
    calls: List[bool] = []
    real = svc._stop_everything

    async def spied(*, loud: bool) -> None:
        calls.append(loud)
        await real(loud=loud)
    monkeypatch.setattr(svc, "_stop_everything", spied)
    with caplog.at_level(logging.INFO):
        await svc.stop()
        await svc.stop()
    assert calls == [] and svc.state is IntakeServiceState.INACTIVE
    assert not any("[IntakeLayer] Stopped." in r.getMessage() for r in caplog.records)
    await svc.start()
    await svc.stop()
    await svc.stop()
    assert calls == [True], "one stop for one start"


async def test_a_sensors_task_has_ended_when_the_service_stop_returns_even_if_its_stop_forgot_it(intake, tmp_path,
                                                                                               monkeypatch):
    svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))
    await svc.start()
    sensor = ForgetfulSensor()
    sensor.begin()
    task = sensor._task
    svc._sensors.append(sensor)
    await asyncio.sleep(0)
    given: List[Any] = []
    settle = ow.settle

    async def watched(tasks: Any, *, site: str) -> Tuple[str, ...]:
        given.extend(tasks)
        return await settle(tasks, site=site)
    monkeypatch.setattr(ow, "settle", watched)
    await svc.stop()
    assert task in given and sensor._task is None, "read BEFORE the stop that forgot it, so it could be awaited"
    assert task.done() and sensor.ended == ["ended"]
    assert svc.state is IntakeServiceState.INACTIVE and svc._sensors == []


async def test_the_stop_goes_sensors_then_parts_then_tasks_then_what_it_shares(intake, tmp_path, monkeypatch):
    svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))
    await svc.start()
    order: List[str] = []
    for name in ("_stop_merkle_hydration", "_stop_sensors"):
        real = getattr(svc, name)

        async def step(*a: Any, _real: Any = real, _name: str = name, **k: Any) -> Any:
            order.append(_name)
            return await _real(*a, **k)
        monkeypatch.setattr(svc, name, step)
    stop_part = svc._stop_part

    async def part(label: str, attr: str, loud: bool) -> None:
        order.append(f"part:{label}")
        await stop_part(label, attr, loud)
    monkeypatch.setattr(svc, "_stop_part", part)
    settle = ow.settle

    async def settled(tasks: Any, *, site: str) -> Tuple[str, ...]:
        order.append(f"settle:{site}")
        return await settle(tasks, site=site)
    monkeypatch.setattr(ow, "settle", settled)
    release = svc._shared.release

    async def released() -> None:
        order.append("release")
        await release()
    monkeypatch.setattr(svc._shared, "release", released)
    await svc.stop()
    assert order == ["_stop_merkle_hydration", "_stop_sensors", "part:EventChannelServer", "part:OrganismBusHost",
                     "part:ReactorEventConsumer", "part:Router", "part:FS bridge",
                     "settle:IntakeLayerService.stop", "release"]


async def test_a_task_that_outlives_the_stop_is_said_and_the_rest_is_still_released(intake, tmp_path, monkeypatch,
                                                                                    caplog, notes):
    use_section = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: (
        {"stop_timeout_s": 0.05} if name == ow.SECTION else use_section(name)))
    svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))
    await svc.start()
    release = asyncio.Event()
    svc._wedged = asyncio.ensure_future(deaf(release))
    svc._wedged.set_name("wedged")
    await asyncio.sleep(0)
    try:
        with caplog.at_level(logging.WARNING):
            await svc.stop()
        assert svc.state is IntakeServiceState.INACTIVE and svc._shared.names() == (), "the stop still finished"
        said = [r.getMessage() for r in caplog.records if "outlived the stop" in r.getMessage()]
        assert said == ["[IntakeLayer] 1 task(s) outlived the stop: wedged (deaf)"]
        assert [site for _, _, site in notes] == ["IntakeLayerService.stop: wedged (deaf)"]
    finally:
        release.set()
        await svc._wedged


async def test_a_parts_stop_that_raises_never_keeps_the_rest_from_stopping(intake, tmp_path, caplog):
    svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))
    await svc.start()
    router = svc._router
    stopped: List[str] = []

    class Broken:
        async def stop(self) -> None:
            stopped.append("consumer")
            raise RuntimeError("will not stop")
    real = svc._reactor_consumer
    svc._reactor_consumer = Broken()
    with caplog.at_level(logging.WARNING):
        await svc.stop()
    if real is not None:
        await real.stop()
    assert stopped == ["consumer"] and svc._reactor_consumer is None and svc._router is None
    assert not router._running if hasattr(router, "_running") else True
    assert any("ReactorEventConsumer stop error: will not stop" in r.getMessage() for r in caplog.records)
    assert svc._shared.names() == ()


# ------------------------------------------------------------------ the contract: a task is held by what started it
SPAWNERS = ("create_task", "ensure_future")
#: The intake layer's own sources: every sensor, and the parts its stop stops.
HELD_BY_THEIR_OWNER = ("sensors/*.py", "intake_layer_service.py", "unified_intake_router.py", "fs_event_bridge.py")


def _on_self(target: ast.AST) -> bool:
    return isinstance(target, ast.Attribute) and getattr(target.value, "id", None) == "self"


def _kept_later(fn: ast.AST, local: str) -> bool:
    """``self.x = local`` or ``self.x.add(local)`` / ``.append(local)`` somewhere in the same function."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and getattr(node.value, "id", None) == local and any(map(_on_self, node.targets)):
            return True
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) in ("add", "append") \
                and _on_self(getattr(node.func, "value", None)) and [getattr(a, "id", None) for a in node.args] == [local]:
            return True
    return False


def unheld_spawns(source: str) -> List[int]:
    """Lines that start a task nothing of ``self`` holds."""
    tree = ast.parse(source)
    parent: Dict[ast.AST, ast.AST] = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}

    def function_of(node: ast.AST) -> ast.AST:
        while node in parent and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node = parent[node]
        return node
    unheld = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) in SPAWNERS):
            continue
        holder = parent[node]
        targets = holder.targets if isinstance(holder, ast.Assign) else [getattr(holder, "target", None)]
        if isinstance(holder, (ast.Assign, ast.AnnAssign)) and any(map(_on_self, targets)):
            continue
        if isinstance(holder, ast.Assign) and isinstance(targets[0], ast.Name) \
                and _kept_later(function_of(node), targets[0].id):
            continue
        unheld.append(node.lineno)
    return sorted(unheld)


def test_the_contract_check_tells_held_from_unheld():
    held = ("class S:\n async def start(self):\n  self._task = asyncio.create_task(self._loop())\n"
            "  t = asyncio.ensure_future(x())\n  self._tasks.add(t)\n"
            "  u = loop.create_task(y())\n  self._u = u\n  self._typed: Any = asyncio.create_task(z())\n")
    assert unheld_spawns(held) == []
    assert unheld_spawns("class S:\n def go(self):\n  asyncio.create_task(self._pump())\n") == [3]
    assert unheld_spawns("class S:\n def go(self):\n  t = asyncio.ensure_future(p())\n  return t\n") == [3]
    assert unheld_spawns("class S:\n def go(self):\n  other.task = loop.create_task(p())\n") == [3]
    assert unheld_spawns("class S:\n def go(self):\n  t = loop.create_task(p())\n  elsewhere.add(t)\n") == [3]


def test_every_background_task_of_the_intake_layer_is_held_by_what_started_it():
    """tasks_held_by() is the WHOLE of what a stop must await only while this
    holds: a task started and dropped is one no stop can find."""
    files = sorted(p for pattern in HELD_BY_THEIR_OWNER for p in (REPO / INTAKE).glob(pattern))
    assert len(files) > 20, "the sensors were found"
    unheld = {str(p.relative_to(REPO)): unheld_spawns(p.read_text(encoding="utf-8")) for p in files}
    unheld = {path: lines for path, lines in unheld.items() if lines}
    assert not unheld, (f"tasks started and held by nothing (file: lines) {unheld}: assign each to an attribute of "
                        "the object that starts it (self._task = ...), so the service's stop can await it")
