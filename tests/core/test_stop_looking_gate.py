"""The operator's "stop looking": ``leases.revoke_all_sight_leases`` and ``capture_gate``.

Adversarial: a sight registry beside one that does not look, a start under way when sight is
revoked, a look in flight whose halt fails beside one that halts, work that is gone, a capture
asked while paused (never taken), and a resume. No sleeps: every wait is on an event.
"""
from __future__ import annotations

import asyncio
import gc
import logging
from typing import Any, Dict, List

import pytest

from backend.core import capture_gate
from backend.core import leases as lm


@pytest.fixture(autouse=True)
def fresh_gate():
    lm.SIGHT.reset_for_tests()
    capture_gate.reset_for_tests()
    yield
    lm.SIGHT.reset_for_tests()
    capture_gate.reset_for_tests()


class Stream:
    def __init__(self, key: Any) -> None:
        self.key, self.stopped = key, False


class World:
    def __init__(self, name: str, *, sight: bool) -> None:
        self.started: List[Any] = []
        self.streams: List[Stream] = []
        self.gate: Dict[Any, asyncio.Event] = {}
        self.reached: Dict[Any, asyncio.Event] = {}
        self.leases = lm.Leases(name, start=self.start, stop=self.stop, linger_s=lambda _k: 60.0, sight=sight)

    async def start(self, key: Any) -> Stream:
        self.started.append(key)
        if key in self.gate:
            self.reached.setdefault(key, asyncio.Event()).set()
            await self.gate[key].wait()
        self.streams.append(Stream(key))
        return self.streams[-1]

    async def stop(self, stream: Stream) -> None:
        stream.stopped = True


class Look:
    def __init__(self, fails: bool = False) -> None:
        self.halted, self.fails = 0, fails

    def halt(self) -> None:
        self.halted += 1
        if self.fails:
            raise RuntimeError("halt broke")


async def test_revoke_stops_every_sight_stream_and_nothing_else() -> None:
    eyes, other = World("Eyes", sight=True), World("Other", sight=False)
    seen = await eyes.leases.acquire("main")
    kept = await other.leases.acquire("pool")
    done = await lm.revoke_all_sight_leases("stop_looking")
    assert seen.resource.stopped and eyes.leases.held == {}
    assert not kept.resource.stopped and "pool" in other.leases.held
    assert "Eyes" in done.registries and "Other" not in done.registries
    assert done.stopped >= 1 and done.epoch == 1 and done.reason == "stop_looking" and done.failures == ()
    assert done.elapsed_ms >= 0.0


async def test_paused_sight_refuses_every_lease_until_resumed() -> None:
    eyes = World("Eyes", sight=True)
    await lm.revoke_all_sight_leases("stop_looking")
    with pytest.raises(lm.SightPaused):
        await eyes.leases.acquire("main")
    with pytest.raises(lm.SightPaused):
        async with eyes.leases.hold("main"):
            pass
    assert eyes.started == []                       # refused before anything started
    assert lm.resume_sight() is True and lm.resume_sight() is False
    lease = await eyes.leases.acquire("main")
    assert eyes.started == ["main"] and not lease.resource.stopped


async def test_a_registry_that_does_not_look_is_never_paused() -> None:
    other = World("Other", sight=False)
    await lm.revoke_all_sight_leases("stop_looking")
    lease = await other.leases.acquire("pool")
    assert other.started == ["pool"] and not lease.resource.stopped


async def test_a_start_under_way_when_sight_is_revoked_is_stopped_not_kept() -> None:
    eyes = World("Eyes", sight=True)
    eyes.gate["main"] = asyncio.Event()
    asking = asyncio.ensure_future(eyes.leases.acquire("main"))
    eyes.reached["main"] = eyes.reached.get("main") or asyncio.Event()
    await eyes.reached["main"].wait()
    await lm.revoke_all_sight_leases("stop_looking")
    eyes.gate["main"].set()
    with pytest.raises(lm.SightPaused):
        await asking
    assert eyes.leases.held == {} and [s.stopped for s in eyes.streams] == [True]


async def test_a_start_under_way_across_a_revoke_and_resume_is_still_stopped() -> None:
    """The epoch moved while it started: what it started belongs to the sight that was stopped."""
    eyes = World("Eyes", sight=True)
    eyes.gate["main"] = asyncio.Event()
    asking = asyncio.ensure_future(eyes.leases.acquire("main"))
    eyes.reached["main"] = eyes.reached.get("main") or asyncio.Event()
    await eyes.reached["main"].wait()
    await lm.revoke_all_sight_leases("stop_looking")
    lm.resume_sight()
    eyes.gate["main"].set()
    with pytest.raises(lm.SightPaused):
        await asking
    assert eyes.leases.held == {} and [s.stopped for s in eyes.streams] == [True]


async def test_every_look_in_flight_is_halted_even_when_one_halt_fails() -> None:
    first, broken, last = Look(), Look(fails=True), Look()
    for look in (first, broken, last):
        lm.register_sight_work(look)
    done = await lm.revoke_all_sight_leases("stop_looking")
    assert (first.halted, broken.halted, last.halted) == (1, 1, 1)
    assert done.halted == 2
    assert any("halt broke" in failure for failure in done.failures)


async def test_work_that_is_gone_is_not_halted() -> None:
    lm.register_sight_work(Look())
    gc.collect()
    done = await lm.revoke_all_sight_leases("stop_looking")
    assert done.halted == 0


async def test_each_revocation_moves_the_epoch_once() -> None:
    first = await lm.revoke_all_sight_leases("stop_looking")
    second = await lm.revoke_all_sight_leases("again")
    assert (first.epoch, second.epoch) == (1, 2) and lm.SIGHT.paused == "again"


async def test_a_registry_whose_stop_all_fails_is_said_and_the_rest_still_stop(monkeypatch) -> None:
    eyes, broken = World("Eyes", sight=True), World("Broken", sight=True)
    seen = await eyes.leases.acquire("main")
    await broken.leases.acquire("main")

    async def fails() -> None:
        raise RuntimeError("stop broke")
    monkeypatch.setattr(broken.leases, "stop_all", fails)
    done = await lm.revoke_all_sight_leases("stop_looking")
    assert seen.resource.stopped
    assert any(f.startswith("Broken: stop broke") for f in done.failures)


# -- the capture gate ----------------------------------------------------------------------------

def test_a_capture_is_taken_while_sight_runs() -> None:
    asked = []
    assert capture_gate.take(lambda *a, **k: asked.append((a, k)) or "picture", 1, region=2) == "picture"
    assert asked == [((1,), {"region": 2})]
    assert capture_gate.screencapture() == "screencapture"


async def test_a_capture_asked_while_paused_is_never_taken() -> None:
    await lm.revoke_all_sight_leases("stop_looking")
    asked = []
    with pytest.raises(capture_gate.CapturePaused):
        capture_gate.take(lambda: asked.append(1))
    with pytest.raises(lm.SightPaused):              # one kind of refusal for every reader
        capture_gate.screencapture()
    assert asked == []
    lm.resume_sight()
    assert capture_gate.screencapture() == "screencapture"


async def test_a_gated_function_is_refused_at_entry_sync_and_async() -> None:
    ran = []

    @capture_gate.gated
    def shot() -> str:
        ran.append("sync")
        return "s"

    @capture_gate.gated
    async def session() -> str:
        ran.append("async")
        return "a"

    assert shot() == "s" and await session() == "a"
    await lm.revoke_all_sight_leases("stop_looking")
    with pytest.raises(capture_gate.CapturePaused):
        shot()
    with pytest.raises(capture_gate.CapturePaused):
        await session()
    assert ran == ["sync", "async"]


async def test_a_refusal_is_said_once_per_site_per_revocation(caplog) -> None:
    caplog.set_level(logging.INFO, logger="backend.core.capture_gate")
    await lm.revoke_all_sight_leases("stop_looking")
    for _ in range(3):
        with pytest.raises(capture_gate.CapturePaused):
            capture_gate.screencapture()
    await lm.revoke_all_sight_leases("again")
    with pytest.raises(capture_gate.CapturePaused):
        capture_gate.screencapture()
    said = [r for r in caplog.records if "refused screencapture" in r.getMessage()]
    assert [("epoch 1" in r.getMessage(), "epoch 2" in r.getMessage()) for r in said] == [(True, False), (False, True)]


async def test_a_lease_still_held_is_not_handed_out_while_paused() -> None:
    """A stream whose stop failed is still held: paused sight must not hand it to another reader.
    (The task that holds it gets its own lease back: no new start, no new reader.)"""
    eyes = World("Eyes", sight=True)
    await eyes.leases.take("main")
    lm.SIGHT.latch("stop_looking")                 # paused, the held stream not stopped
    with pytest.raises(lm.SightPaused):
        await asyncio.ensure_future(eyes.leases.acquire("main"))
    assert eyes.started == ["main"]


def test_work_registered_for_the_revoke_is_not_kept_alive_by_it() -> None:
    gate = lm._SightGate()                         # as the process makes it, never reset
    look = Look()
    gate.register(look)
    del look
    gc.collect()
    assert gate.halt_all() == (0, ())


async def test_a_gated_coroutine_made_before_the_stop_is_refused_when_it_runs() -> None:
    ran: List[str] = []

    @capture_gate.gated
    async def capture_loop() -> None:
        ran.append("captured")
    assert asyncio.iscoroutinefunction(capture_loop)
    pending = capture_loop()                       # made while sight runs
    await lm.revoke_all_sight_leases("stop_looking")
    with pytest.raises(capture_gate.CapturePaused):
        await pending
    assert ran == []
