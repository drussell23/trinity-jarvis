"""The steps of stopping JARVIS that the 2026-12-27 live stops showed to be waits, not work.

Measured from the signal to the process's exit (Ctrl-C 10.1 s, closed terminal 7.9 s):
  * the farewell was said BEFORE anything stopped (1.9 s; 5 s when the voice was busy);
  * the second half of the stop waited 2 s for every loose task to end by itself -- a set
    that held the task doing the waiting -- then cancelled them all, itself included, so
    it never finished (0 of 17 kept logs);
  * the third-party cleanup polled 1.25 s for threads nothing had asked to end;
  * independent steps ran one after the other.
"""
from __future__ import annotations

import ast
import asyncio
import re
import textwrap
import threading
import time
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from backend.core import async_safety, policy_file, teardown, thread_manager

REPO = Path(__file__).resolve().parents[2]
SUPERVISOR = REPO / "unified_supervisor.py"
POLICY = REPO / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
READERS = ("unified_supervisor.py", "backend/core/thread_manager.py")


@lru_cache(maxsize=None)
def _method(name: str) -> str:
    """The source of the kernel's method *name* (the kernel itself is never imported here).
    Other classes in the file have methods of the same name; the kernel's is the longest."""
    found = re.findall(rf"^    (?:async )?def {name}\(\s*self.*?(?=^    (?:async def |def |@)|^\S)",
                       SUPERVISOR.read_text(), re.S | re.M)
    assert found, f"the kernel has no method {name}"
    return textwrap.dedent(max(found, key=len))


def _bound(name: str, **scope):
    """The kernel's method *name*, compiled alone with *scope* as its module."""
    space = {"asyncio": asyncio, "time": time, **scope}
    exec(compile(_method(name), f"<kernel {name}>", "exec"), space)   # noqa: S102 -- the repo's own source
    return space[name]


# ------------------------------------------------------------------ who is there to hear it

@pytest.fixture
def declared(monkeypatch):
    held = {}
    monkeypatch.setattr(policy_file, "section", lambda name: dict(held) if name == "teardown" else {})
    return held


@pytest.mark.parametrize("reason, nobody", [("SIGHUP", True), ("sighup", True), (" SIGHUP ", True),
                                            ("SIGINT", False), ("SIGTERM", False), ("", False), (None, False)])
def test_a_stop_is_unattended_only_for_the_reasons_the_policy_names(declared, reason, nobody):
    declared["unattended_reasons"] = ["SIGHUP"]
    assert teardown.unattended(reason) is nobody


@pytest.mark.parametrize("named", [None, "SIGHUP", 7, {"SIGHUP": True}, [None, 3]])
def test_a_list_that_is_not_one_names_nobody(declared, named):
    declared["unattended_reasons"] = named
    assert teardown.unattended("SIGHUP") is False


def test_a_policy_that_cannot_be_read_means_somebody_may_be_listening(monkeypatch):
    def unreadable(name):
        raise OSError("the policy file is gone")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert teardown.unattended("SIGHUP") is False


# ----------------------------------------------------------------------------- the farewell

class _Narrator:
    def __init__(self, takes_s: float):
        self.takes_s, self.said, self.cut = takes_s, False, False

    async def narrate_shutdown(self, reason: str = "") -> None:
        try:
            await asyncio.sleep(self.takes_s)
            self.said = True
        except asyncio.CancelledError:
            self.cut = True
            raise


def _kernel(narrator, wait_s: float = 5.0):
    kernel = SimpleNamespace(_narrator=narrator, logger=SimpleNamespace(info=lambda *a, **k: None))
    scope = {"create_safe_task": lambda coro, name=None: asyncio.ensure_future(coro),
             "_teardown_seconds": lambda key, fallback: {"farewell_wait_s": wait_s}[key]}
    begin, finish = _bound("_begin_farewell", **scope), _bound("_finish_farewell", **scope)
    return kernel, (lambda reason: begin(kernel, reason)), (lambda reason: finish(kernel, reason))


def test_the_farewell_is_started_and_the_stop_goes_on():
    async def scenario():
        narrator = _Narrator(takes_s=0.4)
        _, begin, finish = _kernel(narrator)
        t0 = time.monotonic()
        begin("SIGINT")
        started_in = time.monotonic() - t0
        await asyncio.sleep(0.15)                      # the kernel stops other things meanwhile
        await finish("SIGINT")
        return started_in, time.monotonic() - t0, narrator
    started_in, whole, narrator = asyncio.run(scenario())
    assert started_in < 0.05, "beginning the farewell waited for it"
    assert narrator.said and not narrator.cut
    assert 0.35 <= whole < 0.6, f"the farewell and the stop did not overlap ({whole:.2f} s)"


def test_nobody_waits_for_a_farewell_nobody_hears(declared):
    declared["unattended_reasons"] = ["SIGHUP"]

    async def scenario():
        narrator = _Narrator(takes_s=5.0)
        _, begin, finish = _kernel(narrator)
        begin("SIGHUP")
        await asyncio.sleep(0.05)
        t0 = time.monotonic()
        await finish("SIGHUP")
        waited = time.monotonic() - t0
        await asyncio.sleep(0)                          # the cancellation is delivered
        return waited, narrator.cut, narrator.said      # read HERE: a closing loop cancels every task by itself
    waited, cut, said = asyncio.run(scenario())
    assert waited < 0.05, f"a closed terminal waited {waited:.2f} s for the farewell"
    assert cut and not said, "the kernel left the farewell running behind it"


def test_a_farewell_has_its_time_from_when_it_began_and_no_longer(declared):
    declared["unattended_reasons"] = ["SIGHUP"]

    async def scenario():
        narrator = _Narrator(takes_s=5.0)                # the voice is busy: it never gets said
        _, begin, finish = _kernel(narrator, wait_s=0.5)
        t0 = time.monotonic()
        begin("SIGINT")
        await asyncio.sleep(0.3)                         # 0.3 s of the 0.5 s went by while the kernel stopped
        await finish("SIGINT")
        whole = time.monotonic() - t0
        await asyncio.sleep(0)
        return whole, narrator.cut                       # read before the loop closes
    whole, cut = asyncio.run(scenario())
    assert 0.45 <= whole < 0.7, f"the farewell held the stop {whole:.2f} s (its time is 0.5 s from its start)"
    assert cut, "the kernel left the farewell running behind it"


def test_no_narrator_no_farewell():
    async def scenario():
        _, begin, finish = _kernel(None)
        begin("SIGINT")
        await finish("SIGINT")
    asyncio.run(scenario())


def test_cleanup_begins_the_farewell_first_and_gives_it_its_time_just_before_the_voice_stops():
    source = _method("cleanup")
    begins, finishes = source.index("self._begin_farewell("), source.index("await self._finish_farewell(")
    assert begins < source.index("LogSection.SHUTDOWN") < finishes < source.index("self._voice_orchestrator.stop()")
    assert "narrate_shutdown" not in source, "cleanup still says the farewell itself"


# ------------------------------------------------------------------------- loose tasks

def test_ending_the_loose_tasks_neither_waits_for_nor_cancels_the_task_that_asks():
    """The second half of every stop did both: it waited 2 s for 'all loose
    tasks' -- itself among them -- then cancelled them all, so its own next
    step raised CancelledError and the rest of it never ran."""
    async def scenario():
        loops = []

        async def forever():
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                loops.append("ended")
                raise

        async def stopper():
            async_safety.create_safe_task(forever(), name="a-loop")
            await asyncio.sleep(0)
            t0 = time.monotonic()
            left = await async_safety.end_fire_and_forget_tasks(timeout=2.0)
            took = time.monotonic() - t0
            await asyncio.sleep(0.01)                   # a task that cancelled itself dies here
            return left, took

        task = async_safety.create_safe_task(stopper(), name="the-stop")
        return await task, loops
    (left, took), loops = asyncio.run(scenario())
    assert left == 0 and loops == ["ended"]
    assert took < 0.5, f"ending the loose tasks took {took:.2f} s: it waited for a task that never ends"


def test_a_task_the_stop_still_needs_is_spared():
    async def scenario():
        async def forever():
            await asyncio.sleep(3600)

        needed = async_safety.create_safe_task(forever(), name="the-reporter")
        other = async_safety.create_safe_task(forever(), name="a-loop")
        await asyncio.sleep(0)
        left = await async_safety.end_fire_and_forget_tasks(timeout=1.0, spare={needed})
        state = (left, needed.cancelled() or needed.done(), other.cancelled())
        needed.cancel()
        return state
    assert asyncio.run(scenario()) == (0, False, True)


def test_a_task_that_will_not_end_is_counted_and_waited_for_no_longer_than_the_bound():
    async def scenario():
        async def stubborn():
            while True:
                try:
                    await asyncio.sleep(3600)
                except asyncio.CancelledError:
                    await asyncio.sleep(0.6)            # it takes its time to give up
                    raise

        task = async_safety.create_safe_task(stubborn(), name="stubborn")
        await asyncio.sleep(0)
        t0 = time.monotonic()
        left = await async_safety.end_fire_and_forget_tasks(timeout=0.2)
        took = time.monotonic() - t0
        await asyncio.gather(task, return_exceptions=True)
        return left, took
    left, took = asyncio.run(scenario())
    assert left == 1 and 0.15 <= took < 0.45


def test_the_wait_that_waited_for_itself_is_gone():
    assert not hasattr(async_safety, "wait_for_fire_and_forget_tasks")
    assert "wait_for_fire_and_forget_tasks" not in SUPERVISOR.read_text()


def _needs(**held):
    """What the kernel's shutdown spares, for a kernel holding *held*."""
    import contextlib
    kernel = SimpleNamespace(**held)
    needs = _bound("_tasks_the_shutdown_needs", Set=set)
    awaiting = contextlib.contextmanager(_bound("_awaiting_the_shutdown"))     # its decorator, as in the kernel
    return kernel, (lambda: needs(kernel)), (lambda: awaiting(kernel))


def test_a_shutdown_spares_the_tasks_it_needs_and_whoever_awaits_it():
    async def scenario():
        async def idle():
            await asyncio.sleep(3600)
        lifecycle, emergency, reporter = (asyncio.ensure_future(idle()) for _ in range(3))
        kernel, needs, awaiting = _needs(_lifecycle_task=lifecycle, _emergency_shutdown_task=emergency,
                                         _shutdown_reporter=reporter)
        before = needs()
        with awaiting():
            during = needs()
        after = needs()
        me = asyncio.current_task()
        for task in (lifecycle, emergency, reporter):
            task.cancel()
        return before == {lifecycle, emergency, reporter}, during == {lifecycle, emergency, reporter, me}, after == before
    assert asyncio.run(scenario()) == (True, True, True)


def test_a_kernel_that_holds_none_of_them_spares_nothing():
    async def scenario():
        _, needs, _ = _needs(_lifecycle_task=None)
        return needs()
    assert asyncio.run(scenario()) == set()


def test_whoever_stops_awaiting_is_no_longer_spared_even_if_the_wait_failed():
    async def scenario():
        kernel, needs, awaiting = _needs()
        with pytest.raises(RuntimeError):
            with awaiting():
                raise RuntimeError("the shutdown failed")
        return needs()
    assert asyncio.run(scenario()) == set()


def test_the_drain_that_cancelled_its_own_awaiter_spares_it_now():
    """The shutdown's last drain gathers every task there is. One of them was
    the task awaiting the shutdown: the drain waited its whole window for it,
    then cancelled it, and the caller went on as if the shutdown had ended."""
    source = _method("emergency_shutdown")
    assert "with self._awaiting_the_shutdown():" in source
    held = source[source.index("with self._awaiting_the_shutdown():"):]
    assert held.count("await asyncio.shield(") == 3, "an await of the shutdown is outside the spared stretch"


def test_the_emergency_shutdown_ends_the_loose_tasks_and_spares_what_it_needs():
    source = _method("_emergency_shutdown")
    assert "wait_for_fire_and_forget_tasks" not in source
    call = source[source.index("end_fire_and_forget_tasks("):][:200]
    assert "spare=self._tasks_the_shutdown_needs()" in call
    assert source.count("self._tasks_the_shutdown_needs()") == 2, "the two drains spare different tasks"


# ------------------------------------------------------------------- the last threads

def test_the_third_party_cleanup_does_not_wait_for_threads_nothing_asked_to_end():
    """It polled a quarter of the final cleanup's time (1.25 s) for every
    non-daemon thread to be gone; nothing in it asks one to end, and three
    idle pool workers are always there."""
    release = threading.Event()
    parked = threading.Thread(target=release.wait, name="parked-non-daemon")
    parked.start()
    try:
        t0 = time.monotonic()
        stats = thread_manager.shutdown_third_party_threads()
        took = time.monotonic() - t0
    finally:
        release.set()
        parked.join(2)
    assert took < 0.6, f"it waited {took:.2f} s"
    assert stats["remaining_non_daemon"] >= 1


def test_the_third_party_cleanup_takes_no_time_to_wait_with():
    import inspect
    assert "timeout" not in inspect.signature(thread_manager.shutdown_third_party_threads).parameters
    source = inspect.getsource(thread_manager.shutdown_third_party_threads)
    assert "gc.collect" not in source, "it frees memory the exit reclaims"


def test_independent_steps_run_at_the_same_time():
    def slow(value):
        time.sleep(0.3)
        return value
    t0 = time.monotonic()
    done = thread_manager.together({"a": lambda: slow(1), "b": lambda: slow(2)}, timeout=2.0)
    took = time.monotonic() - t0
    assert done == {"a": 1, "b": 2}
    assert took < 0.5, f"two 0.3 s steps took {took:.2f} s: one after the other"


def test_a_step_that_fails_does_not_take_the_others_with_it():
    def fails():
        raise RuntimeError("no torch here")
    done = thread_manager.together({"bad": fails, "good": lambda: "ok"}, timeout=1.0)
    assert done["good"] == "ok" and isinstance(done["bad"], RuntimeError)


def test_a_step_still_running_at_the_bound_is_left_behind():
    release = threading.Event()
    try:
        t0 = time.monotonic()
        done = thread_manager.together({"hung": release.wait, "quick": lambda: 1}, timeout=0.3)
        took = time.monotonic() - t0
    finally:
        release.set()
    assert done == {"quick": 1} and 0.25 <= took < 0.6


def test_the_final_cleanup_stops_the_executors_and_the_third_party_threads_together(monkeypatch):
    order = []

    class _Registry:
        def shutdown_all(self, **_):
            order.append("executors began")
            time.sleep(0.3)
            return {"successful": 4}

    def third_party():
        order.append("third party began")
        time.sleep(0.3)
        return {"pytorch_cleaned": True}

    monkeypatch.setattr(thread_manager, "get_executor_registry", lambda: _Registry())
    monkeypatch.setattr(thread_manager, "shutdown_third_party_threads", third_party)
    monkeypatch.setattr(thread_manager, "_force_exit_stragglers", lambda: 0)
    t0 = time.monotonic()
    stats = thread_manager.final_thread_cleanup(timeout=4.0)
    took = time.monotonic() - t0
    assert stats["executors_shutdown"] == 4 and stats["third_party_cleaned"] is True
    assert sorted(order) == ["executors began", "third party began"]
    assert took < 0.55, f"the two steps took {took:.2f} s: one after the other"


def _quiet_cleanup(monkeypatch, stragglers):
    """The final cleanup with its two concurrent steps stubbed out and the
    force-exit step recorded."""
    monkeypatch.setattr(thread_manager, "_stop_executors_and_third_party", lambda _timeout: (0, True))
    monkeypatch.setattr(thread_manager, "_force_exit_stragglers", lambda: stragglers.append("asked") or 2)


def test_the_final_cleanup_force_exits_threads_only_when_asked_to(monkeypatch):
    asked: list = []
    _quiet_cleanup(monkeypatch, asked)
    assert thread_manager.final_thread_cleanup(force_terminate=False)["threads_force_terminated"] == 0
    assert asked == []
    assert thread_manager.final_thread_cleanup(force_terminate=True)["threads_force_terminated"] == 2
    assert asked == ["asked"]


def test_the_final_cleanup_succeeded_only_if_no_thread_holds_the_exit(monkeypatch):
    _quiet_cleanup(monkeypatch, [])
    let_go = threading.Event()
    holder = threading.Thread(target=let_go.wait, name="holds-the-exit", daemon=False)
    holder.start()
    try:
        held = thread_manager.final_thread_cleanup(force_terminate=False)
    finally:
        let_go.set()
        holder.join(5)
    assert held["success"] is False and "holds-the-exit" in held["remaining_thread_names"]
    free = thread_manager.final_thread_cleanup(force_terminate=False)
    assert "holds-the-exit" not in free["remaining_thread_names"]
    assert free["success"] is (free["remaining_non_daemon"] == 0)


def test_the_final_cleanup_collects_no_garbage():
    import inspect
    assert "gc.collect" not in inspect.getsource(thread_manager.final_thread_cleanup)


# -------------------------------------------------------- every bound is the policy's

def _literal_bounds(name: str):
    """Each time bound written as a number inside the kernel's method *name*."""
    found = []
    for node in ast.walk(ast.parse(_method(name))):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg in ("timeout", "timeout_s", "timeout_per") and isinstance(keyword.value, ast.Constant):
                found.append(f"line {node.lineno}: {keyword.arg}={keyword.value.value!r}")
        if getattr(node.func, "id", "") == "_get_env_float" and len(node.args) == 2 \
                and isinstance(node.args[1], ast.Constant):
            found.append(f"line {node.lineno}: _get_env_float({node.args[0].value!r}, {node.args[1].value!r})")
    return found


@pytest.mark.parametrize("name", ["cleanup", "_emergency_shutdown"])
def test_no_step_of_the_stop_carries_its_own_number(name):
    assert _literal_bounds(name) == []


def _keys_read():
    text = "\n".join((REPO / reader).read_text() for reader in READERS)
    return set(re.findall(r'(?:_teardown_seconds|teardown\.seconds)\(\s*"([a-z0-9_]+)"', text))


def test_the_shipped_policy_declares_every_bound_the_stop_reads_and_no_other():
    shipped = yaml.safe_load(POLICY.read_text())["teardown"]
    bounds = {key: value for key, value in shipped.items() if key != "unattended_reasons"}
    assert set(bounds) == _keys_read()
    assert all(teardown._positive(value) is not None for value in bounds.values())
    assert shipped["unattended_reasons"] == ["SIGHUP"]


def test_the_farewell_fits_inside_the_stop_the_operator_asked_for():
    shipped = yaml.safe_load(POLICY.read_text())["teardown"]
    assert shipped["farewell_wait_s"] <= 2.5, "a busy voice would hold a stop past 5 s"
