"""core.leases: a resource runs only while a reader holds it (Memory Sovereign A1).

Adversarial: concurrent first leases, a slow start of one key beside
another, a lease taken during the linger, a task that ends every way a task
ends, a failed resource (retryable and refused), a stop that fails, a stop
racing the next start, and shutdown with leases still held.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List

import pytest

from backend.core import leases as lm


class Res:
    def __init__(self, key: Any, n: int) -> None:
        self.key, self.n = key, n
        self.failed = False
        self.terminal = False
        self.stopped = 0


class World:
    """A registry over :class:`Res`, recording every start and stop."""

    def __init__(self, linger: Any = 60.0) -> None:
        self.starts: List[Any] = []
        self.stops: List[Res] = []
        self.changed = 0
        self.linger = linger
        self.start_gate: Dict[Any, asyncio.Event] = {}
        self.stop_gate: Any = None
        self.start_error: Any = None
        self.stop_error: Any = None
        self.stopped = None
        self.leases = lm.Leases("Test", start=self.start, stop=self.stop, linger_s=self.linger_s,
                                failed=lambda r: r.failed,
                                refuse=lambda r: RuntimeError(f"refused {r.key}") if r.terminal else None,
                                changed=self.tell)

    def tell(self) -> None:
        self.changed += 1

    def linger_s(self, key: Any) -> float:
        if isinstance(self.linger, Exception):
            raise self.linger
        return self.linger

    async def start(self, key: Any, *args: Any) -> Res:
        self.starts.append((key, args))
        gate = self.start_gate.get(key)
        if gate is not None:
            await gate.wait()
        if self.start_error is not None:
            raise self.start_error
        return Res(key, len(self.starts))

    async def stop(self, res: Res) -> None:
        if self.stop_gate is not None:
            await self.stop_gate.wait()
        res.stopped += 1
        self.stops.append(res)
        if self.stopped is not None:
            self.stopped.set()
        if self.stop_error is not None:
            raise self.stop_error


def run(coro: Any) -> Any:
    return asyncio.run(coro)


async def stopped_within(world: World, budget_s: float = 2.0) -> None:
    await asyncio.wait_for(world.stopped.wait(), budget_s)


# ------------------------------------------------------------------ sharing
def test_concurrent_first_leases_share_one_start():
    async def go():
        w = World()
        w.start_gate["a"] = asyncio.Event()
        holders = [asyncio.ensure_future(w.leases.acquire("a")) for _ in range(5)]
        await asyncio.sleep(0)
        w.start_gate["a"].set()
        got = await asyncio.gather(*holders)
        return w, got
    w, got = run(go())
    assert len(w.starts) == 1
    assert len({id(lease.resource) for lease in got}) == 1


def test_a_slow_start_of_one_key_never_holds_another():
    async def go():
        w = World()
        w.start_gate["slow"] = asyncio.Event()
        slow = asyncio.ensure_future(w.leases.acquire("slow"))
        await asyncio.sleep(0)
        fast = await asyncio.wait_for(w.leases.acquire("fast"), 1.0)      # not behind "slow"
        assert not slow.done()
        w.start_gate["slow"].set()
        await slow
        return fast.resource.key
    assert run(go()) == "fast"


def test_readers_are_counted_per_key_and_the_start_args_reach_the_start():
    async def go():
        w = World()
        async with w.leases.hold("a", 1, 2) as first:
            async with w.leases.hold("a", 9) as second:
                assert first is second
                assert w.leases.readers() == {"a": 2}
            assert w.leases.readers() == {"a": 1}
        return w
    w = run(go())
    assert w.starts == [("a", (1, 2))]                        # the second reader started nothing


# ------------------------------------------------------------------ linger
def test_the_last_release_stops_the_resource_after_its_linger():
    async def go():
        w = World(linger=0.01)
        w.stopped = asyncio.Event()
        async with w.leases.hold("a") as res:
            pass
        assert w.stops == [] and "a" in w.leases.held               # lingering, not stopped at once
        await stopped_within(w)
        return w, res
    w, res = run(go())
    assert w.stops == [res] and res.stopped == 1 and w.leases.held == {}


def test_linger_zero_stops_with_the_last_reader():
    async def go():
        w = World(linger=0.0)
        w.stopped = asyncio.Event()
        async with w.leases.hold("a"):
            pass
        await stopped_within(w)
        return w
    assert len(run(go()).stops) == 1


def test_a_lease_taken_during_the_linger_keeps_the_same_resource():
    async def go():
        w = World(linger=60.0)
        async with w.leases.hold("a") as first:
            pass
        async with w.leases.hold("a") as again:
            pass
        task = [e.linger for e in w.leases._entries.values()]
        await w.leases.stop_all()
        return w, first, again, task
    w, first, again, task = run(go())
    assert first is again and len(w.starts) == 1
    assert len(w.stops) == 1                                   # only stop_all stopped it


def test_the_linger_is_read_at_release_time():
    async def go():
        w = World(linger=60.0)
        w.stopped = asyncio.Event()
        async with w.leases.hold("a"):
            w.linger = 0.0                                      # the policy changed meanwhile
        await stopped_within(w)
        return w
    assert len(run(go()).stops) == 1


def test_an_undeclared_linger_is_said_and_stops_with_the_last_reader(caplog):
    async def go():
        w = World(linger=ValueError("linger not declared"))
        w.stopped = asyncio.Event()
        async with w.leases.hold("a"):
            pass
        await stopped_within(w)
        return w
    with caplog.at_level(logging.WARNING, logger="backend.core.leases"):
        w = run(go())
    assert len(w.stops) == 1
    assert "linger not declared" in caplog.text


def test_a_negative_linger_is_none():
    async def go():
        w = World(linger=-5.0)
        w.stopped = asyncio.Event()
        async with w.leases.hold("a"):
            pass
        await stopped_within(w)
        return w
    assert len(run(go()).stops) == 1


def test_a_stop_and_the_next_start_of_a_key_never_overlap():
    async def go():
        w = World(linger=0.0)
        w.stop_gate = asyncio.Event()
        async with w.leases.hold("a"):
            pass
        for _ in range(5):
            await asyncio.sleep(0)                               # the linger's stop is now under way
        again = asyncio.ensure_future(w.leases.acquire("a"))
        for _ in range(5):
            await asyncio.sleep(0)
        started_while_stopping = len(w.starts)
        w.stop_gate.set()
        lease = await asyncio.wait_for(again, 1.0)
        return w, started_while_stopping, lease
    w, during, lease = run(go())
    assert during == 1                                          # the next start waited for the stop
    assert len(w.starts) == 2 and lease.resource.n == 2
    assert w.stops[0].n == 1                                    # the old one stopped before the new one started


# ------------------------------------------------------------------ task-tied leases
@pytest.mark.parametrize("ending", ["returns", "raises", "cancelled"])
def test_a_task_tied_lease_is_released_when_its_task_ends(ending):
    async def go():
        w = World(linger=0.0)
        w.stopped = asyncio.Event()
        took = asyncio.Event()

        async def task_body():
            await w.leases.acquire("a")
            took.set()
            if ending == "raises":
                raise RuntimeError("the task failed")
            if ending == "cancelled":
                await asyncio.Event().wait()
        task = asyncio.ensure_future(task_body())
        await took.wait()
        assert w.leases.readers() == {"a": 1}
        if ending == "cancelled":
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await stopped_within(w)
        return w
    w = run(go())
    assert len(w.stops) == 1 and w.leases.held == {} and w.leases._tied == {}


def test_a_task_holds_a_key_once_however_often_it_asks():
    async def go():
        w = World()

        async def body():
            first = await w.leases.acquire("a")
            second = await w.leases.acquire("a")
            return first, second, w.leases.readers()
        first, second, readers = await asyncio.ensure_future(body())
        await w.leases.stop_all()
        return first, second, readers, w
    first, second, readers, w = run(go())
    assert first is second and readers == {"a": 1} and len(w.starts) == 1


def test_two_tasks_are_two_readers():
    async def go():
        w = World()
        both = asyncio.Event()
        count = []

        async def body():
            await w.leases.acquire("a")
            count.append(1)
            if len(count) == 2:
                both.set()
            await both.wait()
            return w.leases.readers()
        got = await asyncio.gather(body(), body())
        await w.leases.stop_all()
        return got
    assert run(go())[0] == {"a": 2}


def test_an_explicit_release_unties_the_task_and_is_harmless_twice():
    async def go():
        w = World(linger=60.0)

        async def body():
            lease = await w.leases.acquire("a")
            lease.release()
            lease.release()
            assert lease.released
            return lease
        lease = await asyncio.ensure_future(body())
        await asyncio.sleep(0)
        readers = w.leases.readers()
        await w.leases.stop_all()
        return lease, readers, w
    lease, readers, w = run(go())
    assert readers == {"a": 0} and w.leases._tied == {}          # never below zero, never twice


def test_a_task_whose_resource_failed_gets_a_new_one():
    async def go():
        w = World(linger=60.0)

        async def body():
            first = await w.leases.acquire("a")
            first.resource.failed = True
            second = await w.leases.acquire("a")
            return first, second
        first, second = await asyncio.ensure_future(body())
        await w.leases.stop_all()
        return first, second, w
    first, second, w = run(go())
    assert first is not second and second.resource.n == 2 and first.released
    assert first.resource.stopped == 1


def test_a_task_whose_resource_was_stopped_gets_a_new_one():
    async def go():
        w = World(linger=60.0)

        async def body():
            first = await w.leases.acquire("a")
            await w.leases.stop_all()
            second = await w.leases.acquire("a")
            return first, second
        first, second = await asyncio.ensure_future(body())
        await w.leases.stop_all()
        return first, second
    first, second = run(go())
    assert first is not second and second.resource.n == 2


# ------------------------------------------------------------------ failure
def test_a_failed_resource_is_replaced_by_the_next_lease_and_stopped():
    async def go():
        w = World(linger=60.0)
        async with w.leases.hold("a") as old:
            old.failed = True
        async with w.leases.hold("a") as new:
            pass
        await w.leases.stop_all()
        return w, old, new
    w, old, new = run(go())
    assert old is not new and old.stopped == 1 and new.stopped == 1
    assert w.changed == 4                                         # registered, dropped, registered, stopped


def test_a_refused_resource_is_said_and_never_started_again():
    async def go():
        w = World(linger=60.0)
        async with w.leases.hold("a") as res:
            res.failed = res.terminal = True
        with pytest.raises(RuntimeError, match="refused a"):
            await w.leases.acquire("a")
        held = dict(w.leases.held)
        await w.leases.stop_all()
        return w, held
    w, held = run(go())
    assert len(w.starts) == 1 and "a" in held


def test_a_start_that_fails_registers_nothing_and_the_next_lease_tries_again():
    async def go():
        w = World()
        w.start_error = RuntimeError("no screen")
        with pytest.raises(RuntimeError, match="no screen"):
            await w.leases.acquire("a")
        assert w.leases.held == {} and w.changed == 0
        w.start_error = None
        async with w.leases.hold("a") as res:
            pass
        await w.leases.stop_all()
        return w, res
    w, res = run(go())
    assert len(w.starts) == 2 and res.n == 2


def test_a_stop_that_fails_is_said_and_leaves_nothing_registered(caplog):
    async def go():
        w = World(linger=0.0)
        w.stopped = asyncio.Event()
        w.stop_error = RuntimeError("stuck")
        async with w.leases.hold("a"):
            pass
        await stopped_within(w)
        await asyncio.sleep(0)
        return w
    with caplog.at_level(logging.WARNING, logger="backend.core.leases"):
        w = run(go())
    assert w.leases.held == {} and "stopping a failed" in caplog.text


def test_a_hold_whose_body_raises_still_releases():
    async def go():
        w = World(linger=0.0)
        w.stopped = asyncio.Event()
        with pytest.raises(KeyError):
            async with w.leases.hold("a"):
                raise KeyError("x")
        await stopped_within(w)
        return w
    assert len(run(go()).stops) == 1


# ------------------------------------------------------------------ shutdown
def test_stop_all_stops_held_and_lingering_resources_and_late_releases_are_harmless():
    async def go():
        w = World(linger=60.0)
        async with w.leases.hold("lingering"):
            pass
        held = await w.leases.acquire("held")
        await w.leases.stop_all()
        assert w.leases.held == {}
        held.release()                                          # after shutdown: nothing to do
        await asyncio.sleep(0)
        return w
    w = run(go())
    assert sorted(r.key for r in w.stops) == ["held", "lingering"]
    assert all(r.stopped == 1 for r in w.stops)


def test_stop_every_stops_every_registry_in_the_process():
    async def go():
        one, two = World(linger=60.0), World(linger=60.0)
        async with one.leases.hold("a"), two.leases.hold("b"):
            pass
        await lm.stop_every()
        return one, two
    one, two = run(go())
    assert len(one.stops) == 1 and len(two.stops) == 1


def test_changed_is_told_after_the_registry_changed():
    seen = []

    async def go():
        w = World(linger=60.0)
        w.leases.changed = lambda: seen.append(dict(w.leases.held))
        async with w.leases.hold("a"):
            pass
        await w.leases.stop_all()
    run(go())
    assert [list(s) for s in seen] == [["a"], []]


def test_reset_for_tests_forgets_everything():
    async def go():
        w = World(linger=60.0)
        async with w.leases.hold("a"):
            pass
        w.leases.reset_for_tests()
        return w
    w = run(go())
    assert w.leases.held == {} and w.leases.readers() == {} and w.leases._tasks == set()


# ------------------------------------------------------------------ another loop, another thread
class ThreadLoop:
    """A second event loop on its own thread (as the HUD's dispatch loop is)."""

    def __init__(self) -> None:
        import threading
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="other-loop", daemon=True)
        self.thread.start()

    async def run(self, coro: Any) -> Any:
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self.loop))

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


def _threaded_world(linger: float = 0.0) -> World:
    import threading
    w = World(linger=linger)
    w.threads = []
    start, stop = w.start, w.stop

    async def start_noting(key, *args):
        w.threads.append(("start", threading.current_thread().name))
        return await start(key, *args)

    async def stop_noting(res):
        w.threads.append(("stop", threading.current_thread().name))
        await stop(res)
    w.leases.start, w.leases.stop = start_noting, stop_noting
    return w


def test_a_lease_from_another_loop_is_started_counted_and_stopped_on_the_home_loop():
    other = ThreadLoop()

    async def go():
        import threading
        w = _threaded_world(linger=0.0)
        w.stopped = asyncio.Event()
        async with w.leases.hold("home"):                     # this loop becomes home
            pass
        await stopped_within(w)
        w.stopped.clear()

        async def from_there():
            lease = await w.leases.acquire("there")
            readers = dict(w.leases.readers())
            lease.release()                                     # released from the other thread
            return readers
        readers = await other.run(from_there())
        await stopped_within(w)
        return w, readers, threading.current_thread().name
    try:
        w, readers, home = run(go())
    finally:
        other.close()
    assert readers == {"there": 1}
    assert {name for _, name in w.threads} == {home}           # every start and stop on the home thread
    assert [kind for kind, _ in w.threads] == ["start", "stop", "start", "stop"]


def test_a_task_on_another_loop_releases_its_lease_when_it_ends():
    other = ThreadLoop()

    async def go():
        w = _threaded_world(linger=0.0)
        w.stopped = asyncio.Event()
        async with w.leases.hold("warm"):
            pass
        await stopped_within(w)
        w.stopped.clear()

        async def task_there():
            await w.leases.acquire("there")                     # tied to the other loop's task
        await other.run(task_there())
        await stopped_within(w)
        return w
    try:
        w = run(go())
    finally:
        other.close()
    assert w.leases.held == {} and w.leases._tied == {}


def _noting_starts(w: World, key: Any) -> asyncio.Event:
    """An event set when *key*'s start begins."""
    started, real = asyncio.Event(), w.leases.start

    async def start_then_note(k, *args):
        if k == key:
            started.set()
        return await real(k, *args)
    w.leases.start = start_then_note
    return started


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0.005)


def test_a_caller_on_another_loop_cancelled_during_the_start_leaks_no_reader():
    other = ThreadLoop()

    async def go():
        w = _threaded_world(linger=60.0)
        async with w.leases.hold("warm"):
            pass
        w.start_gate["slow"] = asyncio.Event()
        started = _noting_starts(w, "slow")

        async def there():
            task = asyncio.ensure_future(w.leases.acquire("slow"))
            await asyncio.sleep(0)
            return task
        task = await other.run(there())
        await started.wait()
        other.loop.call_soon_threadsafe(task.cancel)
        await _settle()
        w.start_gate["slow"].set()                              # the start would finish after the caller left
        await _settle()
        readers = w.leases.readers()
        await w.leases.stop_all()
        return readers
    try:
        readers = run(go())
    finally:
        other.close()
    assert readers.get("slow", 0) == 0                          # never held by a caller that left


async def _cancel_after_counted(w: World, other: ThreadLoop, task: Any) -> None:
    """The slow start finishes and its reader is counted while the caller's
    loop is busy; the caller's cancel then lands before it resumes."""
    import threading
    blocked = threading.Event()
    other.loop.call_soon_threadsafe(blocked.wait)
    w.start_gate["slow"].set()
    while w.leases.readers().get("slow") != 1:
        await asyncio.sleep(0.005)
    other.loop.call_soon_threadsafe(task.cancel)
    blocked.set()
    await _settle()


def test_a_caller_cancelled_just_after_its_start_finished_lets_its_reader_go_on_the_home_loop():
    """The start finished on the home loop and its reader was counted, but
    the caller (on another loop) is cancelled before it resumes: the reader
    is let go, and its linger runs on the home loop, never the caller's."""
    other = ThreadLoop()

    async def go():
        w = _threaded_world(linger=60.0)
        async with w.leases.hold("warm"):
            pass
        w.start_gate["slow"] = asyncio.Event()
        started = _noting_starts(w, "slow")

        async def there():
            task = asyncio.ensure_future(w.leases.acquire("slow"))
            await asyncio.sleep(0)
            return task
        task = await other.run(there())
        await started.wait()
        await _cancel_after_counted(w, other, task)
        entry = w.leases._entries["slow"]
        found = (w.leases.readers()["slow"], entry.linger is not None and entry.linger.get_loop())
        await w.leases.stop_all()
        return found, asyncio.get_running_loop()
    try:
        (readers, linger_loop), home = run(go())
    finally:
        other.close()
    assert readers == 0 and linger_loop is home


def test_a_released_lease_is_not_kept_alive_by_the_task_that_took_it():
    """A long-lived task that takes and lets go of a key many times keeps
    none of its old leases (no done-callback piles up on the task)."""
    import gc
    import weakref

    async def go():
        w = World(linger=60.0)
        refs = []
        for _ in range(5):
            lease = await w.leases.acquire("a")
            refs.append(weakref.ref(lease))
            lease.release()
            del lease
        gc.collect()
        alive = [r for r in refs if r() is not None]
        await w.leases.stop_all()
        return alive
    assert run(go()) == []


def test_a_linger_cut_short_by_a_lease_never_stops_the_resource_on_its_old_schedule():
    """Released at 0, taken again at 0.3 s, released at 0.4 s, linger 0.6 s:
    it runs until 1.0 s, not until the first linger's 0.6 s."""
    async def go():
        w = World(linger=0.6)
        w.stopped = asyncio.Event()
        async with w.leases.hold("a"):
            pass
        await asyncio.sleep(0.3)
        async with w.leases.hold("a"):
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.4)                                # 0.8 s: past the old schedule
        early = list(w.stops)
        await stopped_within(w)
        return early, w
    early, w = run(go())
    assert early == [] and len(w.stops) == 1 and len(w.starts) == 1


def test_a_reader_counted_for_a_caller_that_already_left_is_let_go():
    import concurrent.futures
    undone = []
    produced = concurrent.futures.Future()
    produced.set_result("entry")
    lm._undo_if_produced(produced, undone.append)
    failed = concurrent.futures.Future()
    failed.set_exception(RuntimeError("no start"))
    lm._undo_if_produced(failed, undone.append)
    cancelled = concurrent.futures.Future()
    cancelled.cancel()
    lm._undo_if_produced(cancelled, undone.append)
    assert undone == ["entry"]


def test_a_home_loop_that_is_closed_is_given_up():
    w = World(linger=60.0)

    async def first():
        async with w.leases.hold("a"):
            pass
    run(first())                                                # that loop is now closed
    w.leases.reset_for_tests()

    async def second():
        async with w.leases.hold("b") as res:
            pass
        await w.leases.stop_all()
        return res
    assert run(second()).key == "b"


def test_stop_every_from_another_loop_stops_on_the_home_loop():
    other = ThreadLoop()

    async def go():
        import threading
        w = _threaded_world(linger=60.0)
        async with w.leases.hold("a"):
            pass
        await other.run(w.leases.stop_all())
        return w, threading.current_thread().name
    try:
        w, home = run(go())
    finally:
        other.close()
    assert [t for t in w.threads if t[0] == "stop"] == [("stop", home)]


# ------------------------------------------------------------------ an owner's lease (take)
def test_an_owners_lease_outlives_the_task_that_took_it():
    """A service's start() runs in a task that ends long before its stop()."""
    async def go():
        w = World(linger=0.0)
        lease = await asyncio.ensure_future(w.leases.take("a"))     # that task is done now
        await asyncio.sleep(0.01)
        running = (dict(w.leases.readers()), list(w.stops))
        w.stopped = asyncio.Event()
        lease.release()
        await stopped_within(w)
        return running, w
    (readers, stops), w = run(go())
    assert readers == {"a": 1} and stops == []
    assert len(w.stops) == 1


def test_each_take_is_one_reader_and_one_task_may_hold_several():
    async def go():
        w = World(linger=0.0)
        first, second = await w.leases.take("a"), await w.leases.take("a")
        both = w.leases.readers()["a"]
        first.release()
        await asyncio.sleep(0.01)
        one = (w.leases.readers().get("a"), len(w.stops))
        w.stopped = asyncio.Event()
        second.release()
        await stopped_within(w)
        return first is second, both, one, w
    same, both, one, w = run(go())
    assert same is False and both == 2
    assert one == (1, 0) and len(w.starts) == 1 and len(w.stops) == 1


def test_a_double_release_of_one_owner_never_takes_a_siblings_reader():
    """Two services hold the key; one stops twice (its stop() and a finally)."""
    async def go():
        w = World(linger=0.0)
        mine, theirs = await w.leases.take("a"), await w.leases.take("a")
        mine.release()
        mine.release()
        mine.release()
        await asyncio.sleep(0.02)
        return w.leases.readers(), list(w.stops), mine.released, theirs.released
    readers, stops, mine_released, theirs_released = run(go())
    assert readers == {"a": 1} and stops == []
    assert mine_released is True and theirs_released is False


def test_a_take_during_the_teardown_waits_for_it_and_starts_a_new_resource():
    async def go():
        w = World(linger=0.0)
        w.stop_gate = asyncio.Event()
        (await w.leases.take("a")).release()
        await asyncio.sleep(0.01)                       # the stop is under way, held at its gate
        again = asyncio.ensure_future(w.leases.take("a"))
        await asyncio.sleep(0.01)
        during = (again.done(), len(w.starts), len(w.stops))
        w.stop_gate.set()
        lease = await asyncio.wait_for(again, 2.0)
        return during, lease, w
    during, lease, w = run(go())
    assert during == (False, 1, 0), "the next start waited for the stop"
    assert len(w.starts) == 2 and len(w.stops) == 1
    assert lease.resource is not w.stops[0] and lease.resource.stopped == 0


def test_an_owners_lease_survives_its_loop_and_the_next_loop_starts_fresh():
    """Sequential tests each run their own loop: nothing is carried to a closed one."""
    w = World(linger=0.0)

    async def one_loop():
        w.stopped = asyncio.Event()
        lease = await w.leases.take("a")
        lease.release()
        await stopped_within(w)
        return lease.resource
    first, second = run(one_loop()), run(one_loop())
    assert first is not second and len(w.starts) == 2 and len(w.stops) == 2


# ------------------------------------------------------------------ give_back: the stop is over when it returns
def test_give_back_of_the_last_hold_has_stopped_the_resource_when_it_returns():
    async def go():
        w = World(linger=0.0)
        lease = await w.leases.take("a")
        await w.leases.give_back(lease)
        return len(w.stops), w.leases.readers(), dict(w.leases.held), lease.released
    assert run(go()) == (1, {}, {}, True)


def test_give_back_beside_another_holder_stops_nothing():
    async def go():
        w = World(linger=0.0)
        mine, theirs = await w.leases.take("a"), await w.leases.take("a")
        await w.leases.give_back(mine)
        await w.leases.give_back(mine)              # the same hold again: not a second reader
        await asyncio.sleep(0.02)
        return len(w.stops), w.leases.readers(), theirs.released
    assert run(go()) == (0, {"a": 1}, False)


def test_give_back_leaves_a_lingering_key_to_its_linger():
    async def go():
        w = World(linger=60.0)
        await w.leases.give_back(await w.leases.take("a"))
        again = await w.leases.take("a")
        return len(w.stops), len(w.starts), w.leases.readers(), again.resource.n
    assert run(go()) == (0, 1, {"a": 1}, 1)


def test_give_back_waits_for_a_stop_already_under_way():
    """Two holders let go at once: both return only when the ONE stop is over."""
    async def go():
        w = World(linger=0.0)
        w.stop_gate = asyncio.Event()
        first, second = await w.leases.take("a"), await w.leases.take("a")
        first.release()
        both = asyncio.gather(w.leases.give_back(second), w.leases.give_back(first))
        await asyncio.sleep(0.02)
        before = (both.done(), len(w.stops))
        w.stop_gate.set()
        await asyncio.wait_for(both, 2.0)
        return before, len(w.stops)
    assert run(go()) == ((False, 0), 1)


def test_give_back_from_another_loop_stops_on_the_home_loop():
    w = World(linger=0.0)
    where: Dict[str, Any] = {}

    async def stop(res: Res) -> None:
        where["stop"] = asyncio.get_running_loop()
        w.stops.append(res)
    w.leases.stop = stop

    async def home():
        lease = await w.leases.take("a")
        loop = asyncio.get_running_loop()
        other = await loop.run_in_executor(None, lambda: asyncio.run(w.leases.give_back(lease)))
        return loop, other
    loop, _ = run(home())
    assert where["stop"] is loop and len(w.stops) == 1


# ------------------------------------------------------------------ detach: the next start does not wait for the stop
class Slot:
    """A resource whose running instance lives in a slot (a worker pool)."""

    def __init__(self) -> None:
        self.live: Any = None
        self.made = 0
        self.drained: List[Any] = []
        self.gate: Any = None
        self.detach_error: Any = None
        self.leases = lm.Leases("Slot", start=self.start, stop=self.drain, linger_s=lambda key: 0.0,
                                detach=self.detach)

    async def start(self, key: Any) -> str:
        return "marker"

    def use(self) -> int:
        if self.live is None:
            self.made += 1
            self.live = self.made
        return self.live

    def detach(self, marker: str) -> Any:
        assert marker == "marker"
        if self.detach_error is not None:
            raise self.detach_error
        live, self.live = self.live, None
        return live

    async def drain(self, detached: Any) -> None:
        if self.gate is not None:
            await self.gate.wait()
        self.drained.append(detached)


def test_a_detached_resource_is_out_of_its_slot_before_its_stop_and_the_next_user_gets_a_new_one():
    async def go():
        s = Slot()
        s.gate = asyncio.Event()
        lease = await s.leases.take("k")
        first = s.use()
        giving = asyncio.ensure_future(s.leases.give_back(lease))
        await asyncio.sleep(0.02)                   # the drain is under way, held at its gate
        mid = (giving.done(), s.live, list(s.drained))
        taken = await asyncio.wait_for(s.leases.take("k"), 1.0)      # does NOT wait for the drain
        second = s.use()
        during = (giving.done(), taken.resource, s.leases.readers())
        s.gate.set()
        await asyncio.wait_for(giving, 2.0)
        return first, second, mid, during, s.drained, s.live
    first, second, mid, during, drained, live = run(go())
    assert mid == (False, None, []), "detached at once, drained later"
    assert during == (False, "marker", {"k": 1}), "a new hold while the old instance still drains"
    assert (first, second) == (1, 2) and drained == [1], "the stop was given what was detached"
    assert live == 2, "the drain of the old instance never touched the new one"


def test_without_detach_the_next_take_waits_for_the_stop():
    async def go():
        w = World(linger=0.0)
        w.stop_gate = asyncio.Event()
        giving = asyncio.ensure_future(w.leases.give_back(await w.leases.take("a")))
        await asyncio.sleep(0.02)
        taking = asyncio.ensure_future(w.leases.take("a"))
        await asyncio.sleep(0.02)
        waited = taking.done()
        w.stop_gate.set()
        await asyncio.wait_for(asyncio.gather(giving, taking), 2.0)
        return waited, len(w.starts), len(w.stops)
    assert run(go()) == (False, 2, 1)


def test_a_detach_that_fails_is_said_and_nothing_is_stopped_or_left_registered(caplog):
    async def go():
        s = Slot()
        s.detach_error = RuntimeError("no slot")
        await s.leases.give_back(await s.leases.take("k"))
        return s.drained, s.leases.readers(), dict(s.leases.held)
    with caplog.at_level(logging.WARNING, logger=lm.logger.name):
        assert run(go()) == ([], {}, {})
    assert any("detaching k failed" in r.getMessage() for r in caplog.records)


def test_detach_is_used_by_the_linger_by_stop_all_and_for_a_failed_resource():
    async def lingered():
        s = Slot()
        lease = await s.leases.take("k")
        s.use()
        lease.release()                             # the plain release: its zero linger stops it
        for _ in range(20):
            await asyncio.sleep(0)
        return s.drained, s.live

    async def stopped():
        s = Slot()
        await s.leases.take("k")
        s.use()
        await s.leases.stop_all()
        return s.drained, s.live

    async def failed():
        s = Slot()
        broken: List[bool] = []
        s.leases.failed = lambda marker: bool(broken)
        await s.leases.take("k")
        s.use()
        broken.append(True)
        s.leases.failed = lambda marker: bool(broken) and not s.drained
        await s.leases.take("k")
        return s.drained, s.live
    assert run(lingered()) == ([1], None)
    assert run(stopped()) == ([1], None)
    assert run(failed()) == ([1], None)
