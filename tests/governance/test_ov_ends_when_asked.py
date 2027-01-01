"""O+V ends when it is asked to (2026-12-31, both stops of the 22:32 run).

* Each stop took the whole 60 s and ended in the watchdog's ``os._exit(75)``.
  The event server's stop waited for the cockpit's event stream, which
  nothing ended; aiohttp waits 60 s for an open request.
* The operation suspended at 22:46:41 went on: it routed, sat out its
  cooldown, and opened a paid call at 22:47:15.
"""
from __future__ import annotations

import asyncio
import time
import types
from unittest.mock import AsyncMock

import pytest

from backend.core.ouroboros.governance import cooperative_shutdown as coop
from backend.core.ouroboros.governance import foreground_cooldown, fsm_checkpoint
from backend.core.ouroboros.governance import ide_observability_stream as ios
from backend.core.ouroboros.governance import phase_dispatcher as pd
from backend.core.ouroboros.governance.op_context import OperationPhase as P


def test_a_shutdown_one_test_asked_for_does_not_reach_the_next():
    """Runs in any order: the shared fixture clears it after every test."""
    assert not coop.is_requested()
    coop.request("left behind")


test_nor_the_one_after_it = test_a_shutdown_one_test_asked_for_does_not_reach_the_next


# -- the event stream -----------------------------------------------------------------------------------

async def _serving(router: ios.IDEStreamRouter):
    from aiohttp import web
    app = web.Application()
    router.register_routes(app)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/observability/stream"


def test_the_server_stops_at_once_with_a_cockpit_still_listening():
    async def go():
        import aiohttp
        broker = ios.StreamEventBroker()
        runner, url = await _serving(ios.IDEStreamRouter(broker))
        async with aiohttp.ClientSession() as cockpit, cockpit.get(url) as stream:
            assert await stream.content.readline() == b": ok\n"
            assert broker.subscriber_count == 1
            broker.publish("task_started", "op-7")
            while b"op-7" not in await asyncio.wait_for(stream.content.readline(), timeout=5):
                pass                                                             # what happens still reaches it
            began = time.monotonic()
            await asyncio.wait_for(runner.cleanup(), timeout=10)
            took = time.monotonic() - began
            await asyncio.wait_for(stream.content.read(), timeout=5)            # the cockpit is told: its stream ends
        return took, broker.subscriber_count
    took, left = asyncio.run(go())
    assert took < 2 and left == 0


def test_an_ended_stream_says_what_it_had_and_then_ends():
    async def go(said: int, room: int):
        broker = ios.StreamEventBroker(queue_maxsize=room)
        sub = broker.subscribe()
        for n in range(said):
            broker.publish("task_started", f"op-{n}")
        broker.end(sub)
        return [e.op_id async for e in broker.stream_iter(sub, heartbeat_s=0)], broker.subscriber_count
    assert asyncio.run(go(2, 8)) == (["op-0", "op-1"], 0)
    ids, left = asyncio.run(asyncio.wait_for(go(2, 2), 5))                       # full: the end still gets in
    assert ids == ["op-1"] and left == 0


def test_a_listener_that_comes_while_the_server_stops_is_let_go_too():
    async def go():
        broker = ios.StreamEventBroker()
        router = ios.IDEStreamRouter(broker)
        await router._end_streams(None)
        resp = types.SimpleNamespace(write=AsyncMock())
        await asyncio.wait_for(router._send(resp, broker, broker.subscribe()), 5)
        return broker.subscriber_count, router._open
    assert asyncio.run(go()) == (0, {})


def test_only_the_routers_own_streams_are_ended():
    async def go():
        broker = ios.StreamEventBroker()
        other = broker.subscribe()                                               # someone in this process
        runner, url = await _serving(ios.IDEStreamRouter(broker))
        await runner.cleanup()
        return broker.subscriber_count, other.queue.empty()
    assert asyncio.run(go()) == (1, True)


# -- the operation --------------------------------------------------------------------------------------

class _Ctx:
    op_id = "op-1"
    phase = P.ROUTE
    terminal_reason_code = ""

    def advance(self, phase, **changes):
        ended = _Ctx()
        ended.phase = phase
        ended.__dict__.update(changes)
        return ended


def _orchestrator():
    return types.SimpleNamespace(_maybe_complete_mode_veto=AsyncMock(return_value=None), _record_ledger=AsyncMock())


@pytest.fixture
def saved(monkeypatch):
    kept = []
    monkeypatch.setattr(fsm_checkpoint, "capture_single_op",
                        lambda ctx, *, phase, reason: kept.append((ctx.op_id, phase, reason)) or "a/path")
    return kept


_BEFORE_APPLY = [p for p in P if p not in pd._TERMINAL_PHASES and p not in pd.DISPATCHER_INTERNAL_ONLY_PHASES]


@pytest.mark.parametrize("phase", _BEFORE_APPLY)
def test_no_phase_starts_once_the_shutdown_was_asked_for(phase, saved):
    orch = _orchestrator()
    coop.request("sigterm")
    ended = asyncio.run(pd._gate_before(orch, _Ctx(), phase, pd.PhaseContext()))
    assert ended.phase is P.CANCELLED and ended.terminal_reason_code == pd.SHUTDOWN_SUSPEND
    assert saved == [("op-1", phase.name, "sigterm")]
    orch._maybe_complete_mode_veto.assert_not_awaited()
    (ctx, _state, said), _ = orch._record_ledger.await_args
    assert ctx is ended and said == {"reason": pd.SHUTDOWN_SUSPEND, "before": phase.name, "saved": True}


@pytest.mark.parametrize("phase", [p for p in P if p not in _BEFORE_APPLY])
def test_what_was_applied_is_still_verified_and_an_ending_still_ends(phase, saved):
    coop.request("sigterm")
    assert asyncio.run(pd._gate_before(_orchestrator(), _Ctx(), phase, pd.PhaseContext())) is None
    assert saved == []


def test_with_no_shutdown_every_phase_goes_on(saved):
    for phase in P:
        assert asyncio.run(pd._gate_before(_orchestrator(), _Ctx(), phase, pd.PhaseContext())) is None
    assert saved == []


def test_an_operation_that_cannot_be_saved_still_stops(monkeypatch):
    def broken(*_args, **_kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(fsm_checkpoint, "capture_single_op", broken)
    orch = _orchestrator()
    orch._record_ledger = AsyncMock(side_effect=OSError("disk full"))
    coop.request("sigterm")
    assert asyncio.run(pd._gate_before(orch, _Ctx(), P.GENERATE, pd.PhaseContext())).phase is P.CANCELLED
    assert orch._record_ledger.await_args[0][2]["saved"] is False


def test_a_cooldown_ends_when_the_shutdown_is_asked_for():
    async def go():
        parked = asyncio.ensure_future(foreground_cooldown.sleep_cooldown(60, op_id="op-1"))
        await asyncio.sleep(0)
        coop.request("sigterm")
        began = time.monotonic()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(parked), 5)
        return time.monotonic() - began, len(asyncio.all_tasks()) - 1, parked.cancelled()
    took, left, ended = asyncio.run(go())
    assert took < 2 and left == 0 and ended


def test_a_cooldown_with_no_shutdown_sleeps_its_time_and_leaves_nothing_waiting():
    async def go():
        began = time.monotonic()
        assert await foreground_cooldown.sleep_cooldown(0.2, op_id="op-1") is True
        return time.monotonic() - began, len(asyncio.all_tasks()) - 1
    took, left = asyncio.run(go())
    assert took >= 0.19 and left == 0 and not coop._waiters


def test_a_cancelled_cooldown_is_cancelled_and_leaves_nothing_waiting():
    async def go():
        parked = asyncio.ensure_future(foreground_cooldown.sleep_cooldown(60, op_id="op-1"))
        await asyncio.sleep(0.01)
        parked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await parked
        return len(asyncio.all_tasks()) - 1
    assert asyncio.run(go()) == 0 and not coop._waiters
