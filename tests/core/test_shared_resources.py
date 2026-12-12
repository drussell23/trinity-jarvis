"""core.shared_resources: what the process shares is stopped by its last holder, and only then.

Adversarial: a service that stops twice beside one still running, a holder
arriving while the last one tears the resource down, a give-back that fails,
a worker that will not end, a thread that will not end, a policy that does
not hold.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from typing import Any, List

import multiprocessing
import pytest

from backend.core import policy_file
from backend.core import shared_resources as sr

GOOD = {"linger_s": 0, "stop_timeout_s": 5}


@pytest.fixture(autouse=True)
def _policy(monkeypatch):
    sr.reset_for_tests()
    section = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: dict(GOOD) if name == sr.SECTION else section(name))
    yield
    sr.reset_for_tests()


def use(monkeypatch, value: Any) -> None:
    def section(name: str) -> Any:
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(policy_file, "section", section)


class Thing:
    """A shared resource that records every start and stop."""

    def __init__(self, **kwargs: Any) -> None:
        self.started: List[int] = []
        self.stopped: List[Any] = []
        self.gate: Any = None
        self.stop_error: Any = None
        self.shared = sr.Shared("Thing", start=self.start, stop=self.stop, **kwargs)

    async def start(self) -> int:
        self.started.append(len(self.started) + 1)
        return self.started[-1]

    async def stop(self, what: Any) -> None:
        if self.gate is not None:
            await self.gate.wait()
        self.stopped.append(what)
        if self.stop_error is not None:
            raise self.stop_error


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ------------------------------------------------------------------ the policy
def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    assert isinstance(sr.parse(policy_file.section(sr.SECTION)), sr.Bounds)


@pytest.mark.parametrize("section", [
    None, [], {}, {"linger_s": 0}, {"stop_timeout_s": 5},
    {"linger_s": -1, "stop_timeout_s": 5}, {"linger_s": 0, "stop_timeout_s": -0.1},
    {"linger_s": True, "stop_timeout_s": 5}, {"linger_s": 0, "stop_timeout_s": False},
    {"linger_s": "0", "stop_timeout_s": 5}, {"linger_s": float("nan"), "stop_timeout_s": 5},
])
def test_a_section_that_does_not_hold_is_refused(section):
    with pytest.raises(ValueError):
        sr.parse(section)


@pytest.mark.parametrize("section, said", [
    (None, "not a mapping"), ([], "not a mapping"), ("linger_s", "not a mapping"),
    ({}, "None is not a number of seconds"), ({"linger_s": 0, "stop_timeout_s": -2}, "-2 is not a number of seconds"),
])
def test_the_refusal_names_what_does_not_hold(section, said):
    with pytest.raises(ValueError, match=said):
        sr.parse(section)


def test_zero_and_fractions_are_seconds():
    assert sr.parse({"linger_s": 0, "stop_timeout_s": 0}) == sr.Bounds(0.0, 0.0)
    assert sr.parse({"linger_s": 1.5, "stop_timeout_s": 2}) == sr.Bounds(1.5, 2.0)


@pytest.mark.parametrize("bad", [{"linger_s": -1, "stop_timeout_s": 5}, RuntimeError("no policy")])
def test_a_policy_that_does_not_hold_is_said_once_and_nothing_waits(monkeypatch, caplog, bad):
    use(monkeypatch, bad)
    with caplog.at_level(logging.WARNING, logger=sr.logger.name):
        assert sr.bounds() is None and sr.bounds() is None
        assert sr.stop_timeout_s() == 0.0 and sr._linger_s("any") == 0.0
    said = [r for r in caplog.records if "does not hold" in r.getMessage()]
    assert len(said) == 1 and sr.SECTION in said[0].getMessage()


def test_the_bounds_are_read_each_time(monkeypatch):
    use(monkeypatch, {"linger_s": 7, "stop_timeout_s": 3})
    assert (sr._linger_s("k"), sr.stop_timeout_s()) == (7.0, 3.0)
    use(monkeypatch, {"linger_s": 0, "stop_timeout_s": 9})
    assert (sr._linger_s("k"), sr.stop_timeout_s()) == (0.0, 9.0)


# ------------------------------------------------------------------ holding
def test_the_first_holder_starts_it_and_the_last_one_has_stopped_it_when_release_returns():
    async def go():
        t = Thing()
        a, b = sr.Holding(), sr.Holding()
        got = (await a.take(t.shared), await b.take(t.shared))
        running = (t.shared.running(), t.shared.holders(), list(t.stopped))
        await a.release()
        one_left = (t.shared.running(), t.shared.holders(), list(t.stopped))
        await b.release()
        return got, running, one_left, (t.shared.running(), t.shared.holders(), t.stopped, t.started)
    got, running, one_left, end = run(go())
    assert got == (1, 1) and running == (1, 2, [])
    assert one_left == (1, 1, [])
    assert end == (None, 0, [1], [1])


def test_a_service_that_stops_twice_never_takes_its_siblings_hold():
    async def go():
        t = Thing()
        mine, sibling = sr.Holding(), sr.Holding()
        await mine.take(t.shared)
        await sibling.take(t.shared)
        for _ in range(3):
            await mine.release()                    # its stop(), a finally, a teardown
        return t.shared.holders(), t.stopped, t.shared.running(), mine.names(), sibling.names()
    assert run(go()) == (1, [], 1, (), ("Thing",))


def test_the_next_holder_gets_a_new_resource():
    async def go():
        t = Thing()
        first = sr.Holding()
        one = await first.take(t.shared)
        await first.release()
        second = sr.Holding()
        two = await second.take(t.shared)
        await second.release()
        return one, two, t.stopped
    assert run(go()) == (1, 2, [1, 2])


def test_a_holder_arriving_during_the_teardown_waits_for_it():
    async def go():
        t = Thing()
        t.gate = asyncio.Event()
        last = sr.Holding()
        await last.take(t.shared)
        leaving = asyncio.ensure_future(last.release())
        await asyncio.sleep(0.02)
        arriving = asyncio.ensure_future(sr.Holding().take(t.shared))
        await asyncio.sleep(0.02)
        mid = (leaving.done(), arriving.done(), list(t.started), list(t.stopped))
        t.gate.set()
        got = await asyncio.wait_for(arriving, 2.0)
        await asyncio.wait_for(leaving, 2.0)
        return mid, got, t.started, t.stopped
    mid, got, started, stopped = run(go())
    assert mid == (False, False, [1], []), "neither is done while the stop is under way"
    assert got == 2 and started == [1, 2] and stopped == [1]


def test_a_detached_resource_does_not_make_the_next_holder_wait():
    async def go():
        slot = {"live": "pool-1"}
        t = Thing(detach=lambda _marker: slot.pop("live", None))
        t.gate = asyncio.Event()
        last = sr.Holding()
        await last.take(t.shared)
        leaving = asyncio.ensure_future(last.release())
        await asyncio.sleep(0.02)
        got = await asyncio.wait_for(sr.Holding().take(t.shared), 1.0)
        mid = (leaving.done(), dict(slot), list(t.stopped))
        t.gate.set()
        await asyncio.wait_for(leaving, 2.0)
        return got, mid, t.stopped
    got, mid, stopped = run(go())
    assert got == 2 and mid == (False, {}, []), "out of its slot at once; drained while the next one runs"
    assert stopped == ["pool-1"], "the stop was given what was detached, not the marker"


def test_holds_are_given_back_in_the_order_taken_and_one_that_fails_keeps_none_held(caplog):
    async def go():
        order: List[str] = []
        things = []
        for name in ("bus", "pool-a", "pool-b"):
            t = Thing()
            t.shared.name = name
            t.stop = None
            things.append(t)

        def stopper(name: str, fail: bool) -> Any:
            async def stop(_what: Any) -> None:
                order.append(name)
                if fail:
                    raise RuntimeError("will not stop")
            return stop
        for t, fail in zip(things, (False, True, False)):
            t.shared._leases.stop = stopper(t.shared.name, fail)
        holding = sr.Holding()
        for t in things:
            await holding.take(t.shared)
        names = holding.names()
        await holding.release()
        return names, order, [t.shared.holders() for t in things], holding.names()
    with caplog.at_level(logging.WARNING):
        names, order, holders, left = run(go())
    assert names == ("bus", "pool-a", "pool-b") and order == ["bus", "pool-a", "pool-b"]
    assert holders == [0, 0, 0] and left == ()


def test_a_give_back_that_raises_is_said_and_the_rest_are_still_given_back(caplog, monkeypatch):
    async def go():
        a, b = Thing(), Thing()
        a.shared.name, b.shared.name = "first", "second"
        holding = sr.Holding()
        await holding.take(a.shared)
        await holding.take(b.shared)

        async def broken(_lease: Any) -> None:
            raise RuntimeError("registry gone")
        a.shared.give_back = broken
        await holding.release()
        return b.shared.holders(), b.stopped
    with caplog.at_level(logging.WARNING, logger=sr.logger.name):
        assert run(go()) == (0, [1])
    assert any("giving back first failed" in r.getMessage() for r in caplog.records)


def test_a_resource_that_failed_is_replaced_by_the_next_hold():
    async def go():
        dead: List[int] = []
        t = Thing(failed=lambda what: what in dead)
        a = sr.Holding()
        one = await a.take(t.shared)
        dead.append(one)
        two = await sr.Holding().take(t.shared)
        return one, two, t.stopped
    assert run(go()) == (1, 2, [1])


def test_stop_now_stops_it_whoever_holds_and_a_late_release_is_harmless():
    async def go():
        t = Thing()
        holding = sr.Holding()
        await holding.take(t.shared)
        await t.shared.stop_now()
        gone = (t.shared.running(), list(t.stopped))
        await holding.release()
        return gone, t.stopped, t.shared.holders()
    assert run(go()) == ((None, [1]), [1], 0)


def test_the_linger_keeps_it_for_the_next_holder(monkeypatch):
    use(monkeypatch, {"linger_s": 60, "stop_timeout_s": 5})

    async def go():
        t = Thing()
        first = sr.Holding()
        await first.take(t.shared)
        await first.release()
        kept = (t.shared.running(), list(t.stopped))
        again = await sr.Holding().take(t.shared)
        t.shared.reset_for_tests()
        return kept, again, t.started
    assert run(go()) == ((1, []), 1, [1])


# ------------------------------------------------------------------ the bounded stop of a process pool
def _pool() -> ProcessPoolExecutor:
    return ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))


def _settled(pool: ProcessPoolExecutor, procs: List[Any], manager: Any) -> None:
    assert not any(p.is_alive() for p in procs), "a worker outlived the drain"
    assert manager is None or not manager.is_alive(), "the pool's manager thread outlived the drain"


def test_an_idle_pool_drains_gracefully_and_leaves_no_worker_or_thread():
    pool = _pool()
    assert pool.submit(pow, 2, 5).result(30) == 32
    procs, manager = list(pool._processes.values()), pool._executor_manager_thread
    assert procs and manager.is_alive()
    assert sr.drain_pool(pool, 10.0) == "graceful"
    _settled(pool, procs, manager)
    with pytest.raises(RuntimeError):
        pool.submit(pow, 2, 2)                      # no new work


def test_work_given_before_the_stop_is_finished():
    pool = _pool()
    assert pool.submit(pow, 2, 2).result(30) == 4           # its worker is up
    work = [pool.submit(time.sleep, 0.2)] + [pool.submit(pow, 3, n) for n in range(4)]
    procs, manager = list(pool._processes.values()), pool._executor_manager_thread
    assert sr.drain_pool(pool, 30.0) == "graceful"
    assert [w.result(0) for w in work[1:]] == [1, 3, 9, 27], "queued before the stop: all of it ran"
    _settled(pool, procs, manager)


def test_dropped_work_is_what_no_worker_had_taken_yet():
    pool = _pool()
    assert pool.submit(pow, 2, 2).result(30) == 4
    work = [pool.submit(time.sleep, 0.5)] + [pool.submit(pow, 3, n) for n in range(6)]
    procs, manager = list(pool._processes.values()), pool._executor_manager_thread
    assert sr.drain_pool(pool, 30.0, drop_queued=True) == "graceful"
    assert work[-1].cancelled(), "the back of the queue never ran"
    assert all(w.done() for w in work)
    _settled(pool, procs, manager)


def test_a_worker_that_will_not_end_is_terminated_within_the_bound():
    pool = _pool()
    assert pool.submit(pow, 2, 2).result(30) == 4
    stuck = pool.submit(time.sleep, 600)
    procs, manager = list(pool._processes.values()), pool._executor_manager_thread
    time.sleep(0.2)                                 # the worker has taken the sleep
    began = time.monotonic()
    assert sr.drain_pool(pool, 0.3) == "escalated"
    assert time.monotonic() - began < 10
    _settled(pool, procs, manager)
    assert stuck.done() and stuck.exception() is not None


def test_a_worker_given_no_time_at_all_is_still_gone_when_the_drain_returns():
    """Deadline 0: terminate and kill follow at once, and the kill is waited for (the policy's bound)."""
    pool = _pool()
    assert pool.submit(pow, 2, 2).result(30) == 4
    pool.submit(time.sleep, 600)
    procs, manager = list(pool._processes.values()), pool._executor_manager_thread
    time.sleep(0.2)
    assert sr.drain_pool(pool, 0.0) == "escalated"
    _settled(pool, procs, manager)


def test_the_wait_for_a_kill_is_the_larger_of_the_callers_time_and_the_policys(monkeypatch):
    waits: List[float] = []
    monkeypatch.setattr(sr, "_join_until", lambda parts, deadline: waits.append(round(deadline - time.monotonic(), 1)))
    worker = Unkillable()
    assert sr.drain_pool(FakePool([worker]), 0.0) == "escalated"
    assert waits == [0.0, 0.0, 5.0], "drain, after terminate, after kill (policy: 5 s)"
    waits.clear()
    assert sr.drain_pool(FakePool([Unkillable()]), 9.0) == "escalated" and waits == [9.0, 9.0, 9.0]
    waits.clear()
    assert sr.drain_pool(FakePool([]), 0.0) == "graceful" and waits == [0.0, 5.0], "nothing stuck: no terminate wait"


class Unkillable:
    """A worker that ignores terminate (SIGTERM blocked) and dies only when killed."""

    def __init__(self) -> None:
        self.calls: List[str] = []
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    def join(self, timeout: Any = None) -> None:
        self.calls.append("join")

    def terminate(self) -> None:
        self.calls.append("terminate")

    def kill(self) -> None:
        self.calls.append("kill")
        self.alive = False


class FakePool:
    def __init__(self, procs: List[Any], error: Any = None) -> None:
        self._processes = dict(enumerate(procs))
        self._executor_manager_thread = None
        self.shut: List[Any] = []
        self.error = error

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        self.shut.append((wait, cancel_futures))
        self._processes = None
        if self.error is not None:
            raise self.error


def test_terminate_comes_before_kill_and_kill_only_for_what_terminate_left():
    hard, soft = Unkillable(), Unkillable()
    soft.terminate = lambda: (soft.calls.append("terminate"), setattr(soft, "alive", False))
    pool = FakePool([hard, soft])
    assert sr.drain_pool(pool, 0.0) == "escalated"
    assert pool.shut == [(False, False)], "never a blocking shutdown, and queued work is kept by default"
    assert [c for c in hard.calls if c != "join"] == ["terminate", "kill"]
    assert [c for c in soft.calls if c != "join"] == ["terminate"]
    assert not hard.alive and not soft.alive


def test_a_pool_whose_shutdown_raises_still_has_its_workers_ended():
    worker = Unkillable()
    pool = FakePool([worker], error=RuntimeError("already broken"))
    assert sr.drain_pool(pool, 0.0, drop_queued=True) == "escalated"
    assert pool.shut == [(False, True)] and not worker.alive


def test_a_worker_reaped_by_someone_else_is_not_read_as_alive():
    """The pool's manager thread reaps its workers too. Whoever loses that
    race gets None from ``is_alive()``'s own reap: the sentinel says it ended."""
    proc = multiprocessing.get_context("spawn").Process(target=pow, args=(2, 2))
    proc.start()
    proc.join(30)

    class Raced:
        sentinel = proc.sentinel

        def is_alive(self) -> bool:
            return True                             # what the losing reader concluded

        def join(self, timeout: Any = None) -> None:
            return None
    assert sr._alive(Raced()) is False
    assert sr.drain_pool(FakePool([Raced()]), 0.0) == "graceful"


def test_a_running_worker_is_alive_by_its_sentinel():
    proc = multiprocessing.get_context("spawn").Process(target=time.sleep, args=(30,))
    proc.start()
    try:
        assert sr._alive(proc) is True
    finally:
        proc.kill()
        proc.join(10)
    assert sr._alive(proc) is False


def test_a_worker_handle_that_throws_is_not_running():
    class Torn:
        def is_alive(self) -> bool:
            raise ValueError("process object is closed")

        def join(self, timeout: Any = None) -> None:
            raise ValueError("process object is closed")
    assert sr.drain_pool(FakePool([Torn()]), 0.0) == "graceful"
    assert sr.drain_pool(FakePool([]), 0.0) == "graceful"


# ------------------------------------------------------------------ the bounded stop of a thread pool
def test_a_thread_pool_finishes_its_work_and_its_threads_end():
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="drained")
    done: List[int] = []
    for n in range(4):
        pool.submit(lambda n=n: (time.sleep(0.05), done.append(n)))
    threads = list(pool._threads)
    assert sr.drain_threads(pool, 10.0) == "graceful"
    assert sorted(done) == [0, 1, 2, 3] and not any(t.is_alive() for t in threads)
    with pytest.raises(RuntimeError):
        pool.submit(print)


def test_a_thread_that_will_not_end_is_said_and_the_wait_is_bounded(caplog):
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wedged")
    release = threading.Event()
    pool.submit(release.wait, 30)
    time.sleep(0.05)
    began = time.monotonic()
    with caplog.at_level(logging.WARNING, logger=sr.logger.name):
        assert sr.drain_threads(pool, 0.2) == "stuck"
    waited = time.monotonic() - began
    release.set()
    assert 0.15 <= waited < 5
    said = [r.getMessage() for r in caplog.records if "still run" in r.getMessage()]
    assert len(said) == 1 and "wedged_0" in said[0] and "1 thread(s)" in said[0]


def test_a_pool_that_never_ran_anything_drains_at_once():
    assert sr.drain_threads(ThreadPoolExecutor(max_workers=1), 0.0) == "graceful"


# ------------------------------------------------------------------ a blocking stop, waited for from the loop
def _who(*told: Any) -> Any:
    return threading.current_thread(), told


async def _with_a_full_default_pool(act: Any) -> Any:
    """Run *act* while the loop's default pool has one thread and that thread is taken."""
    loop, gate, taken = asyncio.get_running_loop(), threading.Event(), threading.Event()
    full = ThreadPoolExecutor(max_workers=1, thread_name_prefix="default-full")
    loop.set_default_executor(full)
    loop.run_in_executor(None, lambda: (taken.set(), gate.wait(60)))
    try:
        assert await off(taken.wait, 30), "the default pool's one thread is taken"
        return await act()
    finally:
        gate.set()


async def off(work: Any, *args: Any, within: float = 30.0) -> Any:
    try:
        return await asyncio.wait_for(sr.off_loop(work, *args), within)
    except asyncio.TimeoutError:
        raise AssertionError("the wait did not end: it is queued behind something") from None


def test_the_work_runs_on_a_thread_of_its_own_and_its_answer_comes_back():
    async def go() -> None:
        thread, told = await off(_who, 1, "two")
        assert told == (1, "two")
        assert thread is not threading.main_thread() and thread.name == "shared-stop-_who" and thread.daemon
        assert not thread.is_alive(), "ended when the wait returned"
    run(go())


def test_the_loop_is_woken_when_the_work_ends():
    """The loop is asleep until its next timer (30 s away) when the answer comes: the answer wakes it."""
    async def go() -> None:
        began = time.monotonic()
        assert await off(lambda: time.sleep(0.5) or "done", within=30) == "done"
        assert time.monotonic() - began < 10, "the answer waited for the loop's next timer"
    run(go())


def test_work_with_no_name_still_gets_a_named_thread():
    class Nameless:
        def __call__(self) -> str:
            return threading.current_thread().name
    assert run(off(Nameless())) == "shared-stop-work"


def test_it_does_not_wait_behind_the_loops_default_pool():
    """What ``asyncio.to_thread`` would do: queue behind the one busy thread."""
    async def go() -> None:
        thread, _ = await _with_a_full_default_pool(lambda: off(_who, within=10))
        assert not thread.name.startswith("default-full")
    run(go())


def test_what_the_work_raises_is_raised_to_the_one_who_waits():
    seen: List[threading.Thread] = []

    def fails() -> None:
        seen.append(threading.current_thread())
        raise KeyError("lost")

    async def go() -> None:
        with pytest.raises(KeyError, match="lost"):
            await off(fails)
        assert seen and not seen[0].is_alive()
    run(go())


def test_an_exit_asked_for_on_the_thread_ends_the_wait_and_not_the_loop():
    """Raised as itself, asyncio stops the loop for it; swallowed, the wait never ends."""
    def leaves() -> None:
        raise SystemExit(3)

    async def go() -> str:
        with pytest.raises(RuntimeError, match=r"the work ended with SystemExit\(3\)") as got:
            await off(leaves)
        assert isinstance(got.value.__cause__, SystemExit) and got.value.__cause__.code == 3
        return "the loop goes on"
    try:
        said = run(go())
    except SystemExit:
        said = "the loop was ended"
    assert said == "the loop goes on"


def test_the_thread_is_joined_before_the_wait_returns(monkeypatch):
    """A thread that is slow to end after it has told the loop: still ended when the wait returns."""
    joined: List[str] = []

    class Lingers(threading.Thread):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.told = threading.Event()

        def run(self) -> None:
            super().run()
            self.told.wait(5)

        def join(self, timeout: Any = None) -> None:
            joined.append(self.name)
            self.told.set()
            super().join(timeout)
    monkeypatch.setattr(sr.threading, "Thread", Lingers)

    async def go() -> None:
        thread, _ = await off(_who)
        assert joined == ["shared-stop-_who"] and not thread.is_alive()
    run(go())


def test_a_wait_that_is_dropped_unfinished_does_not_wait_for_the_work():
    began, gate, ended = threading.Event(), threading.Event(), threading.Event()

    def slow() -> None:
        began.set()
        gate.wait(10)
        ended.set()

    async def go() -> None:
        waiting = sr.off_loop(slow)
        waiting.send(None)                          # runs to its wait
        assert await off(began.wait, 30)
        at = time.monotonic()
        waiting.close()
        assert time.monotonic() - at < 2 and not ended.is_set(), "closing it never blocks the loop on the work"
        gate.set()
        assert await off(ended.wait, 30)
    run(go())


def test_a_wait_that_is_cancelled_stops_waiting_and_the_work_ends_on_its_own():
    began, gate, ended, wrong = threading.Event(), threading.Event(), threading.Event(), []

    def slow() -> str:
        began.set()
        gate.wait(10)
        ended.set()
        return "late"

    async def go() -> None:
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: wrong.append(context))
        waiting = asyncio.ensure_future(sr.off_loop(slow))
        assert await off(began.wait, 30)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(waiting, 5)
        assert not ended.is_set(), "nobody waited for the work"
        gate.set()
        assert await off(ended.wait, 30)
        await asyncio.sleep(0.05)                   # the late answer reaches the loop, and is dropped there
    run(go())
    assert wrong == [], "a late answer for nobody is not an error"


def test_an_answer_that_comes_after_the_loop_closed_is_dropped_on_the_thread():
    gate, threads, raised = threading.Event(), [], []
    hook = threading.excepthook
    threading.excepthook = lambda args: raised.append(args.exc_value)
    try:
        async def go() -> None:
            waiting = asyncio.ensure_future(sr.off_loop(lambda: (threads.append(threading.current_thread()), gate.wait(30))))
            while not threads:
                await asyncio.sleep(0.01)
            waiting.cancel()
        run(go())                                   # the loop is closed; the work still runs
        gate.set()
        threads[0].join(30)
        assert not threads[0].is_alive() and raised == []
    finally:
        threading.excepthook = hook


def test_settling_hands_over_a_result_or_an_error_and_never_twice():
    async def go() -> None:
        loop = asyncio.get_running_loop()
        good, bad, gone = loop.create_future(), loop.create_future(), loop.create_future()
        sr._settle(good, 5, None)
        sr._settle(good, 6, None)
        sr._settle(bad, None, ValueError("no"))
        gone.cancel()
        sr._settle(gone, 7, None)
        sr._settle(gone, None, ValueError("late"))
        assert good.result() == 5 and gone.cancelled()
        with pytest.raises(ValueError, match="no"):
            bad.result()
    run(go())
