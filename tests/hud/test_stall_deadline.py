"""The stall witness never stops the process it watches.

2026-11-16 to 2026-11-23 the event loop set a deadline with
``faulthandler.dump_traceback_later`` so a stall inside native code was dumped
while it lasted. CPython's timed dump reads other threads' frames without the
interpreter lock and can spin for ever; arming and cancelling both wait for it
WITH the lock. On 2026-11-23 that froze JARVIS twice -- 06:58 during boot (the
loop made the call) and 09:57 in the middle of a spoken command (a thread of
its own made the call, and held the lock every other thread needed).

So: no timed dump in anything the kernel runs, and every dump this sampler
takes is taken from Python, holding the lock.
"""
from __future__ import annotations

import ast
import threading
import time
from pathlib import Path
from typing import List, Set

import pytest

from backend.hud import loop_sentinel as ls
from backend.hud import stall_sampler as ss

REPO = Path(__file__).resolve().parents[2]
_TIMED = {"dump_traceback_later", "cancel_dump_traceback_later"}
#: The battle-test harness's own watchdog still re-arms a timed dump on its
#: loop at every tick: the same hazard, in the harness's process (the ``ov``
#: command), not the kernel's. Listed so that it is fixed on purpose -- when
#: it no longer calls them this test says to take it off the list.
_STILL_TIMED = {"backend/core/ouroboros/battle_test/loop_watchdog.py"}


def _calls_a_timed_dump(source: str) -> bool:
    """Does this source NAME a timed dump in code (not in a comment or a docstring)?"""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in _TIMED:
            return True
        if isinstance(node, ast.Name) and node.id in _TIMED:
            return True
        if isinstance(node, ast.ImportFrom) and any(a.name in _TIMED for a in node.names):
            return True
    return False


def _files_that_set_a_timed_dump() -> Set[str]:
    found: Set[str] = set()
    for path in [REPO / "unified_supervisor.py", *sorted((REPO / "backend").rglob("*.py"))]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "dump_traceback_later" in text and _calls_a_timed_dump(text):
            found.add(path.relative_to(REPO).as_posix())
    return found


def test_the_reader_tells_code_from_words():
    assert _calls_a_timed_dump("import faulthandler\nfaulthandler.dump_traceback_later(1)\n")
    assert _calls_a_timed_dump("import faulthandler as f\nf.cancel_dump_traceback_later()\n")
    assert _calls_a_timed_dump("from faulthandler import dump_traceback_later\n")
    assert _calls_a_timed_dump("from faulthandler import dump_traceback_later as later\nlater(1)\n")
    assert not _calls_a_timed_dump('"""never faulthandler.dump_traceback_later"""\n# cancel_dump_traceback_later\n')
    assert not _calls_a_timed_dump("import faulthandler\nfaulthandler.dump_traceback(all_threads=True)\n")


def test_nothing_the_kernel_runs_sets_a_timed_dump():
    found = _files_that_set_a_timed_dump()
    assert found - _STILL_TIMED == set(), (
        "a timed faulthandler dump can stop every Python thread in the process "
        f"(backend/hud/stall_sampler.py, 'NO TIMED DUMP'): {sorted(found - _STILL_TIMED)}")
    assert _STILL_TIMED - found == set(), (
        f"no longer sets a timed dump -- take it off _STILL_TIMED: {sorted(_STILL_TIMED - found)}")


@pytest.fixture
def faulthandler_calls(monkeypatch) -> List[str]:
    """Every timed-dump call made while the test runs (none may be)."""
    import faulthandler

    calls: List[str] = []
    monkeypatch.setattr(faulthandler, "dump_traceback_later", lambda *a, **k: calls.append("arm"))
    monkeypatch.setattr(faulthandler, "cancel_dump_traceback_later", lambda *a, **k: calls.append("cancel"))
    return calls


@pytest.fixture
def dump_file(tmp_path, monkeypatch):
    path = tmp_path / "loop-stalls.log"
    monkeypatch.setenv(ss.ENV_DUMP_PATH, str(path))
    monkeypatch.setenv(ss.ENV_ENABLED, "true")
    monkeypatch.setenv(ss.ENV_TRIGGER_S, "0.25")
    return path


def _until(condition, seconds: float = 10.0) -> bool:
    waited = threading.Event()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        waited.wait(0.02)
    return bool(condition())


def test_a_wedged_loop_is_dumped_from_python_holding_the_lock(dump_file, monkeypatch, faulthandler_calls):
    """The dump is a Python call on the sampler's own thread: whoever runs
    Python holds the interpreter lock, so no frame changes under the dump."""
    from backend.core.ouroboros.battle_test import oob_diagnostics as oob

    real, took = oob.dump_all_threads, []

    def dump(file=None):
        took.append(threading.current_thread().name)
        return real(file=file)

    monkeypatch.setattr(oob, "dump_all_threads", dump)
    sampler = ss.StallSampler()
    monkeypatch.setattr(sampler, "_heartbeat", lambda: time.monotonic() - 5.0)      # the loop's tick: 5 s stale
    try:
        assert sampler.start() is True
        assert _until(lambda: bool(took) and dump_file.exists() and "most recent call first" in dump_file.read_text())
    finally:
        sampler.stop()
    assert took == ["loop-stall-sampler"]                  # one stall, one dump (the gap), on its own thread
    text = dump_file.read_text()
    assert "STALL DUMP 1/" in text and "loop wedged" in text
    assert "test_a_wedged_loop_is_dumped_from_python_holding_the_lock" in text       # this thread's frames, named
    assert faulthandler_calls == []


def test_a_loop_that_keeps_its_tick_writes_nothing(dump_file, monkeypatch, faulthandler_calls):
    sampler = ss.StallSampler()
    monkeypatch.setattr(sampler, "_heartbeat", time.monotonic)                        # ticking now, always
    try:
        assert sampler.start() is True
        ticks = threading.Event()
        ticks.wait(0.5)                                    # several of the sampler's own rounds
    finally:
        sampler.stop()
    assert not dump_file.exists() and sampler.stats()["dumps"] == 0
    assert faulthandler_calls == []


def test_the_sentinels_tick_asks_nothing_of_faulthandler(faulthandler_calls, monkeypatch):
    """The loop only writes the time of its tick: one float, read by the sampler."""
    import asyncio

    monkeypatch.setenv("JARVIS_LOOP_SENTINEL_ENABLED", "true")
    monkeypatch.setenv("JARVIS_LOOP_SENTINEL_INTERVAL_S", "0.05")
    sentinel = ls.LoopSentinel()

    async def few_ticks() -> float:
        task = asyncio.ensure_future(sentinel._watch())
        try:
            end = time.monotonic() + 5.0
            first = None
            while time.monotonic() < end:
                tick = float(getattr(sentinel, "_last_tick", 0.0))
                if tick and first is None:
                    first = tick
                if first is not None and tick > first:
                    return tick
                await asyncio.sleep(0.01)
            return 0.0
        finally:
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 -- cancelled, as asked
                pass

    assert asyncio.run(few_ticks()) > 0.0                  # it ticked, more than once
    assert faulthandler_calls == []
    assert not hasattr(ss.StallSampler, "rearm") and not hasattr(ss, "DeadlineDump")
