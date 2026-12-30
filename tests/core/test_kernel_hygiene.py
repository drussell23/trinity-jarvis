"""K8: kernel hygiene (reports/2026-12-03-memory-sovereign-design.md §12).

* the signal task is held and supervised, not a bare ``loop.create_task``
  whose only reference is the loop's weak set;
* the dashboard log handler sits on the root logger once (it was also on
  "unified_supervisor", which propagates to root, so it filtered each of
  those records twice) and leaves when its dashboard stops;
* the 60 s cost-optimizer loop that did nothing is gone;
* the pressure loop says a failed pass and keeps going (it had no ``try``:
  its first error ended it).
"""
from __future__ import annotations

import asyncio
import logging
import signal

import pytest

import unified_supervisor as us


@pytest.fixture
def handler():
    h = us.get_dashboard_log_handler()
    root = logging.getLogger()
    yield h
    h.set_dashboard(None)
    root.removeHandler(h)


class Board:
    def __init__(self):
        self.lines = []

    def add_log(self, msg, level):
        self.lines.append((msg, level))


def test_a_signal_is_handled_on_a_supervised_task(monkeypatch):
    made, handled = [], []
    real = us.create_safe_task

    def create_safe_task(coro, name=None, **kw):
        made.append(name)
        return real(coro, name=name, **kw)

    monkeypatch.setattr(us, "create_safe_task", create_safe_task)
    sh = object.__new__(us.UnifiedSignalHandler)

    async def handle(sig):
        handled.append(sig)

    sh._handle_signal = handle

    async def go():
        sh._loop = asyncio.get_running_loop()
        sh._schedule_signal_handling(signal.SIGTERM)
        for _ in range(5):
            await asyncio.sleep(0)

    asyncio.run(go())
    assert made == ["signal-SIGTERM"] and handled == [signal.SIGTERM]


def test_a_stopped_dashboard_takes_its_log_handler_off_the_root(handler):
    board = object.__new__(us.LiveProgressDashboard)
    board._running, board._task, board.enabled = True, None, False
    handler.set_dashboard(board)
    logging.getLogger().addHandler(handler)
    board.stop()
    assert handler not in logging.getLogger().handlers and handler._dashboard is None


def test_another_dashboard_stopping_leaves_the_handler_alone(handler):
    mine, other = Board(), Board()
    handler.set_dashboard(mine)
    logging.getLogger().addHandler(handler)
    us.detach_dashboard_log_handler(other)
    assert handler in logging.getLogger().handlers and handler._dashboard is mine


def test_the_filter_matches_without_regard_to_case(handler):
    board = Board()
    handler.set_dashboard(board)
    for text in ("PHASE 3 begins", "trinity ready", "nothing to see"):
        handler.emit(logging.LogRecord("x", logging.INFO, __file__, 1, text, None, None))
    assert [m for m, _ in board.lines] == ["PHASE 3 begins", "trinity ready"]


def test_the_handler_is_attached_to_the_root_logger_only_once():
    import inspect
    src = inspect.getsource(us)
    assert src.count("addHandler(log_handler)") == 1
    assert 'getLogger("unified_supervisor").addHandler' not in src


def test_the_empty_cost_optimizer_loop_is_gone():
    assert not any(hasattr(v, "_cost_optimizer_loop") for v in vars(us).values() if isinstance(v, type))


def test_the_pressure_loop_says_a_failed_pass_and_keeps_going(monkeypatch, caplog):
    from backend.core import recurring_failure as rf
    rf.reset_for_tests()
    monkeypatch.setattr(rf, "bounds", lambda: None)             # no policy: said, no backoff
    monkeypatch.setenv("JARVIS_PRESSURE_SAMPLE_INTERVAL_S", "0")
    caplog.set_level(logging.WARNING, logger=rf.logger.name)
    passes = []

    class Emitter:
        async def tick(self):
            passes.append(1)
            if len(passes) == 1:
                raise ValueError("bad sample")

    kernel = object.__new__(us.JarvisSystemKernel)              # no __init__: it is the whole kernel
    kernel._reanimation_emitter, kernel._background_tasks = Emitter(), []

    async def go():
        kernel._start_reanimation_emitter()
        for _ in range(200):
            if len(passes) >= 3:
                break
            await asyncio.sleep(0)
        kernel._background_tasks[0].cancel()
        return await asyncio.gather(*kernel._background_tasks, return_exceptions=True)

    ended = asyncio.run(go())
    rf.reset_for_tests()
    said = [r.getMessage() for r in caplog.records if r.name == rf.logger.name]
    assert len(passes) >= 3 and isinstance(ended[0], asyncio.CancelledError)
    assert len(said) == 1 and said[0].startswith("[RecurringFailure] unified_supervisor.py in ")
    assert said[0].endswith("_pressure_loop failed (1 in a row): ValueError: bad sample")
