"""A log record costs its emitter an enqueue; one thread does the writing.

2026-11-13 03:26: the event loop froze 0.61 s inside logger.info, waiting
for the handler lock while another thread's record was written to a slow
stdout pipe (tee, a terminal, a swapping Mac).
"""
from __future__ import annotations

import io
import json
import logging
import sys
import threading
import time
from typing import List

import pytest

from backend.core.log_queue import QueuedSinks, queue_capacity


class Sink(logging.Handler):
    """A sink that records what reached it, optionally slowly or held."""

    def __init__(self, delay: float = 0.0) -> None:
        super().__init__()
        self.delay = delay
        self.hold = threading.Event()
        self.hold.set()
        self.lines: List[str] = []
        self.records: List[logging.LogRecord] = []

    def emit(self, record):
        self.hold.wait()
        if self.delay:
            time.sleep(self.delay)
        self.records.append(record)
        self.lines.append(self.format(record))


def logger_with(handler) -> logging.Logger:
    log = logging.getLogger(f"test.log_queue.{id(handler)}")
    log.handlers, log.propagate, log.level = [handler], False, logging.DEBUG
    return log


def test_an_emitter_never_waits_for_a_slow_write():
    sink = Sink(delay=0.2)
    queued = QueuedSinks(sink, capacity=0)
    log = logger_with(queued)
    started = time.monotonic()
    for n in range(10):
        log.info("line %d", n)
    assert time.monotonic() - started < 0.1                 # ten records, none waited on a 0.2 s write
    queued.close()                                          # drains
    assert sink.lines == [f"line {n}" for n in range(10)]


def test_the_listener_is_a_daemon_and_close_is_idempotent():
    sink = Sink()
    queued = QueuedSinks(sink)
    assert queued.listener._thread.daemon is True
    queued.close()
    queued.close()


def test_a_traceback_and_a_records_own_attributes_reach_the_sink():
    seen = []

    class Keep(logging.Filter):
        def filter(self, record):
            seen.append(getattr(record, "console_tone", None))
            return True

    sink = Sink()
    sink.addFilter(Keep())
    queued = QueuedSinks(sink)
    log = logger_with(queued)
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("it failed", extra={"console_tone": "warn"})
    queued.close()
    assert "it failed" in sink.lines[0] and "ValueError: boom" in sink.lines[0]
    assert seen == ["warn"]


def test_an_output_that_stops_draining_costs_records_never_the_emitter_and_says_so():
    sink = Sink()
    sink.hold.clear()                                       # the output stops draining
    queued = QueuedSinks(sink, capacity=3)
    log = logger_with(queued)
    started = time.monotonic()
    for n in range(20):
        log.warning("w%d", n)
    assert time.monotonic() - started < 0.2                 # never blocked
    assert queued.dropped >= 15
    sink.hold.set()
    time.sleep(0.2)
    log.warning("after")
    queued.close()
    notices = [l for l in sink.lines if "were not written" in l]
    assert notices and "in-memory log ring still has them" in notices[0]
    assert sink.lines[-1] == "after"
    assert queued.status()["dropped"] == queued.dropped


def test_capacity_is_configuration(monkeypatch):
    monkeypatch.setenv("JARVIS_LOG_QUEUE_MAX", "123")
    assert queue_capacity() == 123
    monkeypatch.setenv("JARVIS_LOG_QUEUE_MAX", "0")
    assert queue_capacity() == 0
    monkeypatch.setenv("JARVIS_LOG_QUEUE_MAX", "lots")
    assert queue_capacity() == 50_000


@pytest.fixture
def root_restored():
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    yield root
    for h in list(root.handlers):
        if h not in before:
            root.removeHandler(h)
            h.close()
    root.handlers, root.level = before, level


def test_the_kernels_console_logging_writes_through_one_queue(monkeypatch, root_restored):
    from backend.core import supervisor_ipc

    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)                 # not a terminal: the JSON lines
    supervisor_ipc.configure_context_logging()
    supervisor_ipc.configure_context_logging()              # again: replaced, not doubled
    queued = [h for h in root_restored.handlers if isinstance(h, QueuedSinks)]
    assert len(queued) == 1
    assert not any(type(h) is logging.StreamHandler for h in root_restored.handlers)   # only behind the queue
    logging.getLogger("test.kernel").info("hello from the loop")
    queued[0].close()
    lines = [json.loads(l) for l in out.getvalue().splitlines() if "hello from the loop" in l]
    assert len(lines) == 1 and lines[0]["logger"] == "test.kernel" and lines[0]["level"] == "INFO"


def test_the_engines_rotating_log_is_the_same_pipeline(tmp_path):
    from backend.core.ouroboros.governance.headless_telemetry import NonBlockingQueueHandler, build_nonblocking_handler

    handler = build_nonblocking_handler(tmp_path / "debug.log", logging.Formatter("%(message)s"), logging.INFO)
    assert isinstance(handler, NonBlockingQueueHandler) and isinstance(handler, QueuedSinks)
    assert handler.baseFilename.endswith("debug.log")
    log = logger_with(handler)
    log.info("engine line")
    handler.close()
    assert (tmp_path / "debug.log").read_text().strip() == "engine line"


async def test_spatial_routing_says_whether_it_waited_for_a_thread_or_scored_slowly(monkeypatch, tmp_path):
    from backend.core import turn_trace as tt
    from backend.core.spatial import router

    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "t.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    tt.reset_for_tests()

    def score(text):                        # what scores the words (the router's gate), slow, and unable to say
        time.sleep(0.05)
        return None

    monkeypatch.setattr(router._gate, "score", score)
    async with tt.turn("cmd-spatial"):
        decision = await router.decide("what time is it")
    assert decision.route.value == "not_spatial"
    for _ in range(100):
        if (tmp_path / "t.jsonl").exists():
            break
        import asyncio
        await asyncio.sleep(0.02)
    (record,) = [json.loads(l) for l in (tmp_path / "t.jsonl").read_text().splitlines()]
    (embed,) = [s for s in record["spans"] if s["name"] == "spatial.embed"]
    assert float(embed["attrs"]["scoring_ms"]) >= 45 and float(embed["attrs"]["waited_for_thread_ms"]) >= 0
    tt.reset_for_tests()


def test_flush_means_written_and_is_bounded():
    sink = Sink(delay=0.05)
    queued = QueuedSinks(sink, capacity=0)
    log = logger_with(queued)
    for n in range(5):
        log.info("f%d", n)
    assert queued.flush() is True and sink.lines == [f"f{n}" for n in range(5)]
    sink.hold.clear()
    log.info("held")
    assert queued.flush(timeout=0.2) is False                # bounded: never waits forever
    sink.hold.set()
    queued.close()


def test_flush_all_reaches_every_queue_on_the_root_logger(root_restored):
    sink = Sink(delay=0.05)
    queued = QueuedSinks(sink)
    root_restored.addHandler(queued)
    logging.getLogger("test.flush_all").warning("through the root")
    from backend.core.log_queue import flush_all
    assert flush_all() is True and sink.lines[-1] == "through the root"


def test_a_record_after_close_is_written_not_lost():
    sink = Sink()
    queued = QueuedSinks(sink)
    log = logger_with(queued)
    queued.close()
    log.error("said at the very end")
    assert sink.lines == ["said at the very end"]
