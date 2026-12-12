"""A sense sensor wakes when its ledger file changes; its interval is the backstop.

There is no channel from the runtime to O+V: the runtime appends to its
ledgers, and the file itself is the signal (``core.file_watch``). Real files,
a real kqueue.
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any, List, Optional

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss

pytestmark = pytest.mark.skipif(not hasattr(__import__("select"), "kqueue"), reason="needs kqueue")


class Watched(ss.Sense):
    name, source = "watched", "watched_sense"

    def __init__(self, paths: Any, *, interval: float = 30.0) -> None:
        self.paths, self.interval, self.passes = paths, interval, 0

    def policy(self):
        return {"enabled": True, "poll_interval_s": self.interval, "max_proposals": 1}

    def read(self):
        self.passes += 1
        return []

    def clusters(self, records, found):
        return []

    def watch(self):
        if isinstance(self.paths, Exception):
            raise self.paths
        return self.paths


@pytest.fixture(autouse=True)
def settle(monkeypatch):
    held = {"mode": "observe", "settle_s": 0}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(held) if n == "senses" else real(n, *a, **k))
    return held


def sensor(sense: ss.Sense) -> ss.SenseSensor:
    return ss.SenseSensor(sense, router=None, repo="jarvis", project_root=None)


async def after(delay: float, write) -> None:
    await asyncio.sleep(delay)
    write()


def timed(coro_fn):
    async def go():
        began = time.monotonic()
        result = await coro_fn()
        return result, time.monotonic() - began
    return asyncio.run(go())


# -- the wait ---------------------------------------------------------------------------------------------

def test_a_change_to_the_ledger_starts_the_next_pass_long_before_the_interval(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("one\n")

    async def go():
        s = sensor(Watched([ledger]))
        writer = asyncio.ensure_future(after(0.2, lambda: ledger.open("a").write("two\n")))
        woke = await s._until_next_pass(30.0)
        await writer
        return woke
    woke, took = timed(go)
    assert woke == "change" and took < 5


def test_a_ledger_that_does_not_exist_yet_wakes_the_sense_when_it_appears(tmp_path):
    ledger = tmp_path / "later" / "ledger.jsonl"

    def create():
        ledger.parent.mkdir()
        ledger.write_text("first\n")

    async def go():
        writer = asyncio.ensure_future(after(0.2, create))
        woke = await sensor(Watched([ledger]))._until_next_pass(30.0)
        await writer
        return woke
    woke, took = timed(go)
    assert woke == "change" and took < 5


def test_with_no_change_the_interval_is_the_backstop(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("one\n")
    woke, took = timed(lambda: sensor(Watched([ledger]))._until_next_pass(0.3))
    assert woke == "interval" and 0.25 <= took < 3


@pytest.mark.parametrize("paths", [[], OSError("ledger path unavailable")])
def test_a_sense_that_names_no_file_or_cannot_waits_the_interval(paths):
    woke, took = timed(lambda: sensor(Watched(paths))._until_next_pass(0.2))
    assert woke == "interval" and took >= 0.18


def test_where_files_cannot_be_watched_the_interval_is_all_there_is(tmp_path, monkeypatch):
    from backend.core import file_watch
    monkeypatch.setattr(file_watch, "available", lambda: False)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("x")
    woke, _took = timed(lambda: sensor(Watched([ledger]))._until_next_pass(0.2))
    assert woke == "interval"


# -- settling: a conversation's records are one pass ----------------------------------------------------------

def test_a_burst_of_writes_is_read_once_after_the_ledger_goes_quiet(tmp_path, settle):
    settle["settle_s"] = 0.4
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    last_write: List[float] = []

    async def burst():
        for _ in range(5):
            await asyncio.sleep(0.15)
            ledger.open("a").write("record\n")
            last_write[:] = [time.monotonic()]

    async def go():
        writer = asyncio.ensure_future(burst())
        woke = await sensor(Watched([ledger]))._until_next_pass(30.0)
        ended = time.monotonic()
        await writer
        return woke, ended
    (woke, ended), took = timed(go)
    assert woke == "change" and ended - last_write[0] >= 0.35       # quiet for the settle time after the LAST write
    assert took < 10


def test_settling_never_waits_past_the_backstop(tmp_path, settle):
    settle["settle_s"] = 5.0
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    stop: List[bool] = []

    async def forever():
        while not stop:
            await asyncio.sleep(0.05)
            ledger.open("a").write("record\n")

    async def go():
        writer = asyncio.ensure_future(forever())
        woke = await sensor(Watched([ledger]))._until_next_pass(1.0)
        stop.append(True)
        await writer
        return woke
    woke, took = timed(go)
    assert woke == "change" and took < 3.5                         # a ledger that never goes quiet is still read


@pytest.mark.parametrize("declared, is_s", [(20, 20.0), ("1.5", 1.5), (0, 0.0), (-3, 0.0), (None, 0.0), ("soon", 0.0)])
def test_the_settle_time_is_the_policys_and_anything_else_is_none(settle, declared, is_s):
    settle["settle_s"] = declared
    assert ss.settle_s() == is_s


def test_an_unreadable_policy_means_no_settling(monkeypatch):
    def unreadable(name, *a, **k):
        raise OSError("x")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert ss.settle_s() == 0.0


# -- the loop -----------------------------------------------------------------------------------------------

def test_the_loop_reads_again_when_its_ledger_changes_not_an_hour_later(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("one\n")
    sense = Watched([ledger], interval=3600.0)

    async def go():
        s = sensor(sense)
        await s.start()
        for _ in range(200):
            if sense.passes >= 1:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)                                    # it is now waiting on the ledger
        ledger.open("a").write("two\n")
        for _ in range(500):
            if sense.passes >= 2:
                break
            await asyncio.sleep(0.01)
        woken, status = s.woken_by, s.status()["woken_by"]
        await s.stop()
        return sense.passes, woken, status
    passes, woken, status = asyncio.run(go())
    assert passes >= 2 and woken == "change" == status


def test_stopping_a_sensor_that_waits_on_its_ledger_leaves_nothing_watching(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("one\n")
    sense = Watched([ledger], interval=3600.0)

    async def go():
        loop = asyncio.get_running_loop()
        s = sensor(sense)
        await s.start()
        while sense.passes < 1:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        await s.stop()
        ledger.open("a").write("after the stop\n")
        await asyncio.sleep(0.2)
        return sense.passes, s.woken_by
    assert asyncio.run(go()) == (1, "")


def test_a_new_sensor_has_been_woken_by_nothing():
    s = sensor(Watched([]))
    assert s.woken_by == "" and s.status()["woken_by"] == "" and ss.Sense().watch() == ()


# -- the two senses name their ledgers ------------------------------------------------------------------------

def test_the_hearing_and_body_senses_watch_the_ledgers_they_read(tmp_path, monkeypatch):
    from backend.core import turn_trace
    from backend.core.ouroboros.governance.intake.sensors.body_sense import BodySense
    from backend.core.ouroboros.governance.intake.sensors.mishearing_sensor import HearingSense
    from backend.voice import hearing_outcomes
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "t.jsonl"))
    from backend.core import stall_ledger
    from backend.voice import asr_bias_calibration
    # The turn trace, and the loop stalls kept beside it (Item 3).
    assert list(BodySense().watch()) == [turn_trace.trace_path(), stall_ledger.ledger_path()]
    assert turn_trace.trace_path() == tmp_path / "t.jsonl"
    # The hearing outcomes, and the bias calibration's drift records (a stale calibration is a finding too).
    assert list(HearingSense().watch()) == [hearing_outcomes.ledger_path(), asr_bias_calibration.drift_path()]


# -- nothing is left open (what mutation testing showed was unpinned) -------------------------------------------

@pytest.mark.parametrize("write", [True, False])
def test_each_wait_closes_its_watch_and_takes_its_reader_off_the_loop(tmp_path, monkeypatch, write):
    from backend.core import file_watch
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("one\n")
    made: List[Any] = []
    real = file_watch.FileWatch

    def recording(paths):
        made.append(real(paths))
        return made[-1]
    monkeypatch.setattr(file_watch, "FileWatch", recording)

    async def go():
        loop = asyncio.get_running_loop()
        removed: List[int] = []
        real_remove = loop.remove_reader
        monkeypatch.setattr(loop, "remove_reader", lambda fd: removed.append(fd) or real_remove(fd))
        if write:
            asyncio.ensure_future(after(0.1, lambda: ledger.open("a").write("two\n")))
        await sensor(Watched([ledger]))._until_next_pass(0.4)
        return removed
    removed = asyncio.run(go())
    [watch] = made
    assert watch._closed is True and len(removed) == 1
