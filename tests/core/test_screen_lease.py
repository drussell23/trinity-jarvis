"""One actor at a time on the user's screen (2026-11-14 07:43: two vision
agents typed and clicked into one Chrome window for seven seconds)."""
from __future__ import annotations

import asyncio

from backend.core import screen_lease as sl


def test_a_second_actor_waits_for_the_first_and_both_finish():
    sl.reset_for_tests()
    log = []

    async def actor(name, hold):
        async with sl.acting(name):
            log.append(("start", name, sl.holder()))
            await asyncio.sleep(hold)
            log.append(("end", name))

    async def scenario():
        first = asyncio.ensure_future(actor("hands", 0.05))
        await asyncio.sleep(0)
        second = asyncio.ensure_future(actor("vision", 0.0))
        await asyncio.gather(first, second)
    asyncio.run(scenario())
    assert log == [("start", "hands", "hands"), ("end", "hands"), ("start", "vision", "vision"), ("end", "vision")]


def test_a_waiter_that_is_cancelled_leaves_the_lease_free():
    sl.reset_for_tests()

    async def scenario():
        release = asyncio.Event()

        async def holder_task():
            async with sl.acting("hands"):
                await release.wait()
        held = asyncio.ensure_future(holder_task())
        await asyncio.sleep(0)
        waiter = asyncio.ensure_future(sl.acting("vision").__aenter__())
        await asyncio.sleep(0)
        waiter.cancel()                                     # a step's timeout, a "stop"
        release.set()
        await held
        async with sl.acting("next"):                       # free at once
            return sl.holder()
    assert asyncio.run(scenario()) == "next"
    assert asyncio.run(asyncio.sleep(0, result=sl.holder())) is None
