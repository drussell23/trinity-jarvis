"""A command's progress over the websocket: its stages, one at a time while it runs.

After the visual monitor agent (Ferrari PR2-8) there is no stage that reports
itself here: a watch answers at once (ghost_watch.begin). What is sent is the
ordinary stages, each marked synthetic, until the command ends.
"""
from __future__ import annotations

import asyncio
import math

import pytest

STAGES = [{"stage": "analyzing", "message": "a"}, {"stage": "processing", "message": "b"},
          {"stage": "generating", "message": "c"}]


class Socket:
    def __init__(self, cancelled=None, after=None, fail_at=None):
        self.sent, self.cancelled, self.after, self.fail_at = [], cancelled, after, fail_at

    async def send_json(self, data):
        if self.fail_at is not None and len(self.sent) == self.fail_at:
            raise ConnectionResetError("gone")
        self.sent.append(data)
        if self.after is not None and len(self.sent) >= self.after:
            self.cancelled.set()


def _run(stages, *, after, interval=0.001, fail_at=None, timeout=12.5):
    from backend.api import unified_websocket as uw

    async def go():
        cancelled = asyncio.Event()
        ws = Socket(cancelled, after, fail_at)
        n = await asyncio.wait_for(uw.send_progress(ws, stages, cancelled, timeout_seconds=timeout,
                                                    interval_s=interval), 5)
        return ws, n
    return asyncio.run(go())


def test_the_stages_go_out_in_order_and_the_last_is_repeated_never_passed():
    ws, n = _run(STAGES, after=5)
    assert n == 5 == len(ws.sent)
    assert [m["stage"] for m in ws.sent] == ["analyzing", "processing", "generating", "generating", "generating"]
    assert [m["stage_index"] for m in ws.sent] == [0, 1, 2, 2, 2]
    first = ws.sent[0]
    assert first["type"] == "processing_progress" and first["message"] == "a" and first["total_stages"] == 3
    assert first["timeout_seconds"] == 12.5 and first["is_fallback"] is True and first["timestamp"] > 0


def test_a_command_that_already_ended_sends_nothing():
    from backend.api import unified_websocket as uw

    async def go():
        cancelled = asyncio.Event()
        cancelled.set()
        ws = Socket()
        return ws, await uw.send_progress(ws, STAGES, cancelled, timeout_seconds=1)
    ws, n = asyncio.run(go())
    assert n == 0 and ws.sent == []


def test_no_stages_send_nothing():
    ws, n = _run([], after=1)
    assert n == 0 and ws.sent == []


def test_a_send_that_fails_ends_it_without_raising():
    ws, n = _run(STAGES, after=10, fail_at=2)
    assert n == 2 and len(ws.sent) == 2


def test_the_next_stage_waits_for_the_interval_and_ending_the_command_cuts_the_wait_short():
    from backend.api import unified_websocket as uw

    async def go():
        cancelled = asyncio.Event()
        ws = Socket()
        task = asyncio.ensure_future(uw.send_progress(ws, STAGES, cancelled, timeout_seconds=1, interval_s=30))
        await asyncio.sleep(0.05)
        assert len(ws.sent) == 1                      # the first at once, the next not for 30 s
        cancelled.set()
        return await asyncio.wait_for(task, 2)
    assert asyncio.run(go()) == 1


@pytest.mark.parametrize("env, expect", [("0.5", 0.5), ("junk", 2.0), ("0", 2.0), ("-1", 2.0), ("nan", 2.0),
                                         ("inf", 2.0), (None, 2.0)])
def test_the_interval_comes_from_the_environment_and_a_bad_one_is_the_default(monkeypatch, env, expect):
    from backend.api import unified_websocket as uw
    if env is None:
        monkeypatch.delenv("WS_PROGRESS_INTERVAL_S", raising=False)
    else:
        monkeypatch.setenv("WS_PROGRESS_INTERVAL_S", env)
    waited = []
    real = asyncio.wait_for

    async def wait_for(aw, timeout):
        waited.append(timeout)
        return await real(aw, 0.001)
    monkeypatch.setattr(uw.asyncio, "wait_for", wait_for)

    async def go():
        cancelled = asyncio.Event()
        ws = Socket(cancelled, after=2)
        await uw.send_progress(ws, STAGES, cancelled, timeout_seconds=1)
    asyncio.run(go())
    assert waited and all(w == expect for w in waited) and not any(math.isnan(w) for w in waited)


def test_an_explicit_bad_interval_is_the_default_too(monkeypatch):
    from backend.api import unified_websocket as uw
    waited = []
    real = asyncio.wait_for

    async def wait_for(aw, timeout):
        waited.append(timeout)
        return await real(aw, 0.001)
    monkeypatch.setattr(uw.asyncio, "wait_for", wait_for)
    for bad in ("x", 0, -2):
        async def go():
            cancelled = asyncio.Event()
            ws = Socket(cancelled, after=2)
            await uw.send_progress(ws, STAGES, cancelled, timeout_seconds=1, interval_s=bad)
        asyncio.run(go())
    assert waited and set(waited) == {2.0}
