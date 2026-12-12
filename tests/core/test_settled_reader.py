"""The one scheduling every reader of settled conversations shares.

``memory_extraction`` (facts) and ``promise_audit`` (what JARVIS said it
would go on doing) read the same conversations the same way: told when a
turn is kept and when the voice surface changes; a timer, never a fixed
sleep; out of the way of a voice session; calls bounded by the hour; a
standing fault backed off. These test that scheduling on a reader of its own.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.core import settled_reader as sr
from backend.core import voice_activity

T0 = 1_796_000_000.0


def go(coro):
    return asyncio.run(coro)


class Reader(sr.SettledReader):
    CALLER = "toy"

    def __init__(self, steps=(), **kw):
        kw.setdefault("memory", type("M", (), {"subscribe": lambda self, fn: None})())
        kw.setdefault("idle", lambda: None)
        kw.setdefault("jitter", lambda: 0.0)
        super().__init__(**kw)
        self.steps, self.stepped, self.backoffs = list(steps), [], []

    def calls_per_hour(self) -> int:
        return 2

    def retry_first_s(self) -> float:
        return 0.01

    def retry_most_s(self) -> float:
        return 0.04

    def max_tokens_out(self) -> int:
        return 77

    def quiet_s(self) -> float:
        return 3.0

    def _backoff(self, tries, *, first, most):
        self.backoffs.append(tries)
        return super()._backoff(tries, first=first, most=most)

    async def step(self) -> Tuple[str, Optional[float]]:
        self.stepped.append(time.monotonic())
        what = self.steps.pop(0) if self.steps else ("idle", None)
        if isinstance(what, BaseException):
            raise what
        return what() if callable(what) else what


# ------------------------------------------------------------------ settings
@pytest.mark.parametrize("raw, default, expect", [
    (None, True, True), ("", True, True), (None, False, False), ("0", True, False), ("false", True, False),
    ("No", True, False), (" OFF ", True, False), ("yes", False, True), ("1", False, True)])
def test_a_switch_is_off_only_when_it_says_so(monkeypatch, raw, default, expect):
    if raw is None:
        monkeypatch.delenv("SR_TEST", raising=False)
    else:
        monkeypatch.setenv("SR_TEST", raw)
    assert sr.env_switch("SR_TEST", default) is expect


def test_a_number_is_clamped_and_a_bad_one_is_the_default(monkeypatch):
    monkeypatch.setenv("SR_NUM", "x")
    assert sr.env_number("SR_NUM", 5, 1, 9) == 5
    for raw, want in (("0", 1), ("99", 9), ("4.5", 4.5)):
        monkeypatch.setenv("SR_NUM", raw)
        assert sr.env_number("SR_NUM", 5, 1, 9) == want


# ------------------------------------------------------------------ the process's collaborators
def test_without_its_own_the_reader_asks_the_processes(monkeypatch):
    from backend.core import deferred_bootstrap, voice_brain_lane, voice_memory

    memory = object()
    monkeypatch.setattr(voice_memory, "get_voice_memory", lambda: memory)
    monkeypatch.setattr(deferred_bootstrap, "voice_idle", lambda: "speaking")
    asked: List[Any] = []

    async def background_text(messages, caller_id, max_tokens):
        asked.append((messages, caller_id, max_tokens))
        return "answer", "local"
    monkeypatch.setattr(voice_brain_lane, "background_text", background_text)
    reader = Reader(memory=None, idle=None)
    reader._memory, reader._idle = None, None
    assert reader.memory() is memory and reader.busy() == "speaking"
    assert go(reader._ask([{"role": "user"}])) == ("answer", "local")
    assert asked == [([{"role": "user"}], "toy", 77)]


def test_a_fresh_or_ended_reader_is_told_nothing_and_never_raises():
    reader = Reader()
    reader.nudge()
    reader._on_voice(voice_activity.IDLE)
    loop = asyncio.new_event_loop()
    loop.close()
    reader._loop, reader._wake, reader._voice_began = loop, asyncio.Event(), asyncio.Event()
    reader.nudge()
    reader._on_voice("speaking")
    assert reader.status() == {"running": False, "passes": {}, "last": {}, "calls_this_hour": 0}


def test_a_voice_session_is_marked_and_its_end_looks_again():
    async def run():
        reader = Reader()
        reader._loop, reader._wake, reader._voice_began = asyncio.get_running_loop(), asyncio.Event(), asyncio.Event()
        reader._on_voice(voice_activity.SPEAKING)
        await asyncio.sleep(0)
        during = (reader._voice_began.is_set(), reader._wake.is_set())
        reader._on_voice(voice_activity.IDLE)
        await asyncio.sleep(0)
        return during, (reader._voice_began.is_set(), reader._wake.is_set())
    assert go(run()) == ((True, False), (False, True))


# ------------------------------------------------------------------ a pass's own tools
def test_the_hour_bounds_the_calls_from_the_first_of_them():
    reader = Reader()
    reader._calls.extend([T0 - 4000, T0 - 100, T0 - 50])
    assert reader._over_budget(T0) == T0 - 100 + 3600.0 and list(reader._calls) == [T0 - 100, T0 - 50]
    reader._calls.clear()
    reader.calls_per_hour = lambda: 0
    assert reader._over_budget(T0) == T0 + 3600.0


def test_a_voice_session_holds_a_pass_back_longer_each_time_and_lets_go():
    who = ["speaking"]
    reader = Reader(idle=lambda: who[0])
    assert reader.held_back(T0) == ("busy", T0 + 1.0) and reader.last == {"busy": "speaking"}
    assert reader.held_back(T0) == ("busy", T0 + 2.0)
    assert reader.held_back(T0) == ("busy", T0 + 3.0)                         # never past quiet_s
    who[0] = None
    assert reader.held_back(T0) is None
    who[0] = "listening"
    assert reader.held_back(T0) == ("busy", T0 + 1.0)                         # counted again from the start


def test_a_standing_fault_is_no_attempt_and_waits_longer_each_time():
    reader = Reader(clock=lambda: T0 + 5)
    reader._calls.extend([T0, T0])
    fault = type("F", (), {"kind": "lane_off"})()
    assert reader.standing_fault(fault, at=T0) == ("lane_unavailable", T0 + 0.01)
    assert reader.last == {"standing": "lane_off"} and len(reader._calls) == 1
    assert reader.standing_fault("plain") == ("lane_unavailable", T0 + 5 + 0.02)
    assert reader.last == {"standing": "plain"}
    reader.answered()
    assert reader._standing == 0


def test_a_call_is_counted_when_it_is_made():
    async def brain(messages, caller_id, max_tokens):
        return "x", "local"
    reader = Reader(brain=brain, clock=lambda: T0 + 9)
    go(reader.ask_unless_voice([]))
    go(reader.ask_unless_voice([], at=T0))
    assert list(reader._calls) == [T0 + 9, T0]


def test_an_answer_leaves_nothing_waiting_and_a_voice_session_ends_the_call_first():
    ended: List[str] = []

    async def slow(messages, caller_id, max_tokens):
        try:
            await asyncio.sleep(30)
        finally:
            ended.append("call")
        return "x", "local"

    async def quick(messages, caller_id, max_tokens):
        return "y", "local"

    async def run():
        reader = Reader(brain=quick)
        reader._voice_began = asyncio.Event()
        answer = await reader.ask_unless_voice([])
        await asyncio.sleep(0)
        left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        reader._brain = slow
        asyncio.get_running_loop().call_later(0.05, reader._voice_began.set)
        try:
            await reader.ask_unless_voice([])
        except sr.VoiceBegan:
            stopped = list(ended)
        return answer, left, stopped, len(reader._calls)
    answer, left, stopped, counted = go(run())
    assert answer == ("y", "local") and left == []                            # the watch on the voice ended
    assert stopped == ["call"] and counted == 1                               # ended before it was said, not counted


def test_a_wait_doubles_is_bounded_and_spread_by_a_quarter():
    reader = Reader(jitter=lambda: 1.0)
    assert sr.SettledReader._backoff(reader, 1, first=2.0, most=100.0) == 2.5
    assert sr.SettledReader._backoff(reader, 3, first=2.0, most=100.0) == 10.0
    assert sr.SettledReader._backoff(reader, 9, first=2.0, most=4.0) == 5.0


# ------------------------------------------------------------------ the loop
def test_the_loop_waits_for_the_time_named_then_only_to_be_told(caplog):
    caplog.set_level(logging.WARNING, logger=sr.__name__)

    async def run():
        start = time.monotonic()
        reader = Reader(steps=[lambda: ("soon", time.time() + 0.3)], clock=time.time)
        reader.start()
        await asyncio.sleep(0.6)
        passes = dict(reader.passes)
        await reader.close()
        return reader.stepped, start, passes, reader._unsubscribe
    stepped, start, passes, unsubscribed = go(run())
    assert len(stepped) == 2 and stepped[1] - start >= 0.3                    # waited for the time it named
    assert passes == {"soon": 1, "idle": 1} and unsubscribed == []


def test_a_nudge_cuts_the_wait_short_and_its_timer_does_not_wake_it_again():
    async def run():
        reader = Reader(steps=[lambda: ("soon", time.time() + 0.25)], clock=time.time)
        reader.start()
        await asyncio.sleep(0.05)
        reader.nudge()
        await asyncio.sleep(0.5)
        count = len(reader.stepped)
        await reader.close()
        return count
    assert go(run()) == 2                                                     # the start, the nudge; not the timer


def test_a_pass_that_breaks_is_tried_again_later_each_time_and_said(caplog):
    caplog.set_level(logging.WARNING, logger=sr.__name__)

    async def run():
        reader = Reader(steps=[RuntimeError("a"), RuntimeError("b"), ("ok", time.time()), RuntimeError("c")],
                        clock=time.time)
        reader.start()
        await asyncio.sleep(0.4)
        await reader.close()
        return reader.backoffs, dict(reader.passes)
    backoffs, passes = go(run())
    assert backoffs[:3] == [1, 2, 1] and passes["error"] >= 3 and passes["ok"] == 1
    assert "[SettledReader] a pass failed; looking again in" in caplog.text


def test_the_voice_surface_tells_a_running_reader():
    async def run():
        reader = Reader(clock=time.time)
        reader.start()
        await asyncio.sleep(0.05)
        try:
            voice_activity.note(voice_activity.SPEAKING)
            await asyncio.sleep(0.05)
            began = reader._voice_began.is_set()
            voice_activity.note(voice_activity.IDLE)
            await asyncio.sleep(0.05)
            return began, len(reader.stepped)
        finally:
            voice_activity.note(voice_activity.IDLE)
            await reader.close()
    began, stepped = go(run())
    assert began and stepped == 2                                             # the start, then the voice's end


def test_closing_ends_the_task_at_once_and_a_reader_never_started_closes_too():
    async def run():
        reader = Reader(clock=time.time)
        await reader.close()
        reader.start()
        await asyncio.sleep(0.02)
        task = reader._task
        await reader.close()
        return task.done(), reader.status()["running"]
    assert go(run()) == (True, False)


# ------------------------------------------------------------------ the process's one reader
def test_the_process_reader_is_made_per_loop_told_and_closed(monkeypatch):
    made: List[Reader] = []

    def make():
        made.append(Reader(clock=time.time))
        return made[-1]
    process = sr.ProcessReader(make, lambda: True)
    go(process.close())                                                       # nothing to close
    process.wake()                                                            # no loop: nothing

    async def run():
        process.wake()
        await asyncio.sleep(0.02)
        process.wake()                                                        # running: told
        await asyncio.sleep(0.02)
        return len(made[0].stepped)
    assert go(run()) == 2
    first = process.reader

    async def again():
        process.wake()
        await asyncio.sleep(0.02)
        reader = process.reader
        await process.close()
        return reader
    assert go(again()) is not first and process.reader is None and len(made) == 2
    off = sr.ProcessReader(make, lambda: False)

    async def switched_off():
        off.wake()
    go(switched_off())
    assert off.reader is None and len(made) == 2


def test_what_the_module_offers_is_there():
    assert set(sr.__all__) == {"Brain", "ProcessReader", "SettledReader", "VoiceBegan", "env_number", "env_switch"}
    assert all(hasattr(sr, name) for name in sr.__all__)


def test_a_busy_wait_is_at_least_a_second_even_when_turns_settle_sooner():
    reader = Reader(idle=lambda: "speaking")
    reader.quiet_s = lambda: 0.2
    assert [reader.held_back(T0)[1] for _ in range(3)] == [T0 + 1.0] * 3


def test_closing_the_process_reader_ends_its_task():
    process = sr.ProcessReader(lambda: Reader(clock=time.time), lambda: True)

    async def run():
        process.wake()
        await asyncio.sleep(0.02)
        reader = process.reader
        await process.close()
        return reader.status()["running"], reader._task
    assert go(run()) == (False, None)
