"""ExecutorRegistry's health thread: one generation while an executor is registered, none otherwise.

Adversarial: the last executor leaving and the next arriving at once, from
many threads; the join of a retired thread while that thread wants the
registry's lock; a shutdown; an executor that was collected, not shut down.
"""
from __future__ import annotations

import threading
import time
from typing import Any, List

import pytest

from backend.core import thread_manager as tm

NAME = "ExecutorRegistry-HealthCheck"


class Pool:
    """Something the registry can hold a weak reference to."""


def health_threads() -> List[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == NAME and t.is_alive()]


def make(monkeypatch: pytest.MonkeyPatch, interval: str = "30") -> tm.ExecutorRegistry:
    """A registry of this test's own: not the process's, no signal handler, no exit hook."""
    from backend.core.ouroboros.governance import exit_guard
    monkeypatch.setattr(tm.ExecutorRegistry, "_instance", None)
    monkeypatch.setattr(tm.ExecutorRegistry, "_register_signal_handlers", lambda self: None)
    monkeypatch.setattr(exit_guard, "guarded_atexit_register", lambda fn: None)
    monkeypatch.setenv("EXECUTOR_HEALTH_CHECK_INTERVAL", interval)
    return tm.ExecutorRegistry()


@pytest.fixture
def registry(monkeypatch):
    before = set(health_threads())
    reg = make(monkeypatch)
    yield reg
    for executor_id in list(reg._executors):
        reg.unregister(executor_id)
    assert set(health_threads()) <= before, "the test's registry left a health thread"


def test_no_thread_until_an_executor_is_registered_and_none_after_the_last_left(registry):
    assert registry._health_check_thread is None and registry._health_generation == 0
    a, b = Pool(), Pool()
    one = registry.register(a, "a", 1)
    thread = registry._health_check_thread
    assert thread is not None and thread.is_alive() and thread.daemon and registry._health_generation == 1
    two = registry.register(b, "b", 1)
    assert registry._health_check_thread is thread and registry._health_generation == 1, "one generation"
    registry.unregister(one)
    assert thread.is_alive() and registry._health_stop is not None, "an executor is still watched"
    registry.unregister(two)
    assert not thread.is_alive(), "joined by the unregister itself: no sleep, no poll"
    assert registry._health_check_thread is None and registry._health_stop is None


def test_the_next_executor_starts_a_new_generation(registry):
    first = Pool()
    registry.unregister(registry.register(first, "first", 1))
    second = Pool()
    registry.register(second, "second", 1)
    assert registry._health_generation == 2 and registry._health_check_thread.is_alive()


def test_asked_to_start_with_nothing_to_watch_it_starts_nothing(registry):
    registry._start_health_monitoring()
    assert registry._health_check_thread is None and registry._health_stop is None and registry._health_generation == 0


def test_a_generation_is_retired_only_by_its_own_idle_check(registry):
    """A retired generation's thread may still be finishing a check when the next one runs: it must not end it."""
    pool = Pool()
    registry.register(pool, "p", 1)
    thread, stop = registry._health_check_thread, registry._health_stop
    with registry._lock:
        registry._executors.clear()                         # as a check that dropped a collected executor leaves it
    registry._health_idle(threading.Event())                # another generation's event: not this one's business
    assert registry._health_stop is stop and registry._health_check_thread is thread and not stop.is_set()
    registry._health_idle(stop)                             # its own: retired
    assert registry._health_stop is None and stop.is_set()
    thread.join(5)
    assert not thread.is_alive()


def test_an_unknown_id_retires_nothing(registry):
    pool = Pool()
    registry.register(pool, "p", 1)
    thread = registry._health_check_thread
    assert registry.unregister(12345) is None
    assert thread.is_alive() and registry._health_check_thread is thread


def test_the_join_never_holds_the_registry_lock(registry):
    """The health thread takes the lock itself: a join under it could not return."""
    held: List[bool] = []
    join = registry._join_health

    def watched(thread: Any) -> None:
        probe = threading.Thread(target=lambda: held.append(not registry._lock.acquire(blocking=False)
                                                            or registry._lock.release() is not None))
        probe.start()
        probe.join()
        join(thread)
    registry._join_health = watched
    pool = Pool()
    registry.unregister(registry.register(pool, "p", 1))
    assert held == [False], "another thread could take the lock while the join waited"


def test_a_health_thread_that_wants_the_lock_while_it_is_retired_does_not_deadlock(monkeypatch):
    """The monitor is inside a check, about to take the lock, when the last executor leaves."""
    reg = make(monkeypatch, interval="0.01")
    in_check, go_on = threading.Event(), threading.Event()
    check = reg._perform_health_check

    def slow_check() -> None:
        in_check.set()
        go_on.wait(5)
        check()                                     # takes the registry's lock
    reg._perform_health_check = slow_check
    pool = Pool()
    executor_id = reg.register(pool, "p", 1)
    thread = reg._health_check_thread
    assert in_check.wait(5)
    done = threading.Event()
    leaver = threading.Thread(target=lambda: (reg.unregister(executor_id), done.set()))
    leaver.start()
    go_on.set()
    assert done.wait(5), "the unregister returned"
    leaver.join(5)
    thread.join(5)
    assert not thread.is_alive() and reg._health_check_thread is None


def test_the_join_is_bounded_and_never_of_the_thread_itself(monkeypatch):
    monkeypatch.setenv("EXECUTOR_FORCE_TIMEOUT", "0.05")
    reg = make(monkeypatch)
    stuck = threading.Event()
    thread = threading.Thread(target=lambda: stuck.wait(10), daemon=True)
    thread.start()
    began = time.monotonic()
    reg._join_health(thread)                        # a thread that will not end: the wait is the force timeout
    waited = time.monotonic() - began
    stuck.set()
    assert 0.04 <= waited < 2.0 and reg._config.force_timeout == 0.05
    reg._join_health(threading.current_thread())    # itself: returns, where a real join would raise
    reg._join_health(None)


def test_shutdown_retires_the_generation_and_registering_after_it_starts_none(registry):
    pool = Pool()
    registry.register(pool, "p", 1)
    thread = registry._health_check_thread
    registry._begin_shutdown()
    assert not thread.is_alive() and registry._shutdown_initiated and registry._global_shutdown_event.is_set()
    later = Pool()
    registry.register(later, "later", 1)
    assert registry._health_check_thread is None, "a registry that is shutting down watches nothing"


def test_a_collected_executor_ends_the_generation_at_its_next_check(monkeypatch):
    reg = make(monkeypatch, interval="0.01")
    pool = Pool()
    reg.register(pool, "p", 1)
    thread = reg._health_check_thread
    del pool                                        # collected without a shutdown: nobody unregisters it
    thread.join(5)
    assert not thread.is_alive() and reg._executors == {} and reg._health_check_thread is None


def test_a_shutdown_flagged_by_a_signal_ends_the_generation_at_its_next_check(monkeypatch):
    reg = make(monkeypatch, interval="0.01")
    pool = Pool()
    reg.register(pool, "p", 1)
    thread = reg._health_check_thread
    reg._global_shutdown_event.set()                # all the handler may do
    thread.join(5)
    assert not thread.is_alive() and reg._health_stop is None
    assert pool is not None


def test_no_interval_means_no_thread(monkeypatch):
    reg = make(monkeypatch, interval="0")
    pool = Pool()
    reg.register(pool, "p", 1)
    assert reg._health_check_thread is None and reg._health_generation == 0


class Churn:
    """Threads that register and unregister as fast as they can, and one that watches the registry."""

    def __init__(self, reg: tm.ExecutorRegistry, rounds: int, before: set) -> None:
        self.reg, self.rounds, self.before = reg, rounds, before
        self.most_monitors, self.torn, self.errors = 0, 0, []
        self.done = threading.Event()

    def watch(self) -> None:
        reg = self.reg
        while not self.done.is_set():
            with reg._lock:
                mine = [t for t in health_threads() if t not in self.before and t is reg._health_check_thread]
                self.most_monitors = max(self.most_monitors, len(mine))
                self.torn += (reg._health_stop is None) != (reg._health_check_thread is None)

    def churn(self) -> None:
        try:
            for _ in range(self.rounds):
                pool = Pool()
                self.reg.unregister(self.reg.register(pool, "p", 1))
        except BaseException as exc:  # noqa: BLE001
            self.errors.append(exc)

    def run(self, workers: int) -> List[threading.Thread]:
        """Every churning thread, after at most a minute each: one still alive never returned."""
        watcher = threading.Thread(target=self.watch, daemon=True)
        threads = [threading.Thread(target=self.churn, daemon=True) for _ in range(workers)]
        for t in [watcher, *threads]:
            t.start()
        for t in threads:
            t.join(60)
        self.done.set()
        watcher.join(5)
        return threads


def test_one_to_zero_to_one_from_many_threads_never_deadlocks_or_doubles(monkeypatch):
    """Eight threads register and unregister as fast as they can; a ninth counts live monitors."""
    reg = make(monkeypatch)
    before = set(health_threads())
    rounds, workers = 300, 8
    churn = Churn(reg, rounds, before)
    threads = churn.run(workers)
    assert not any(t.is_alive() for t in threads), "a register or an unregister never returned"
    assert churn.errors == [] and churn.most_monitors <= 1 and churn.torn == 0
    assert reg._executors == {} and reg._health_check_thread is None and reg._health_stop is None
    assert reg._total_executors_created == rounds * workers
    deadline = time.monotonic() + 5
    while set(health_threads()) - before and time.monotonic() < deadline:
        for t in set(health_threads()) - before:
            t.join(0.1)
    assert set(health_threads()) <= before, "every retired generation ended"
