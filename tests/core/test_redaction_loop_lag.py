"""Seconds: the loop while a reader scrubs, and the redactor on a text twice as long.

Timing tests -- kept out of mutation runs, and generous: they hold the two
things a count cannot (``test_redaction_linear_work`` counts work;
``test_settled_reader_off_loop`` counts threads).
"""
from __future__ import annotations

import asyncio
import time

from backend.core import settled_reader as sr
from backend.core.redaction import egress_redactor as er
from backend.core.redaction import spoken_secrets as ss

TURN = ("User: can you remind me what the plan was for the trip next week, the flight is at nine and my code for "
        "the lobby is 4 8 1 5.\n  JARVIS did: looked up the calendar\n  JARVIS: Your flight leaves at nine in the "
        "morning and I noted the lobby detail. ")
KNOWN = frozenset({"4815", "blue harbor"})


def best(fn, *args) -> float:
    took = []
    for _ in range(3):
        start = time.perf_counter()
        fn(*args)
        took.append(time.perf_counter() - start)
    return min(took)


def test_twice_the_text_takes_about_twice_as_long():
    once, twice = TURN * 100, TURN * 200
    for read in (lambda t: ss.spans(t, KNOWN), lambda t: er.redact_text(t, spoken=True, known=KNOWN)):
        assert best(read, twice) <= 3.0 * best(read, once)


def test_a_number_as_long_as_the_text_takes_about_twice_as_long():
    digits = "4 8 1 5 1 6 2 3 4 2 one two three four five six seven eight nine "
    once, twice = digits * 200, digits * 400                  # main: 0.18 s, then 1.6 s -- nine times
    assert best(ss.spans, twice, KNOWN) <= 3.0 * best(ss.spans, once, KNOWN)


def test_the_loop_keeps_turning_while_a_reader_scrubs():
    """A heartbeat on the loop, beside a payload far larger than a batch may
    be -- scrubbed where main scrubbed it (on the loop), then where a reader
    does now. On the loop, the loop does not turn once until the scrub is
    over; off it, it turns all the while. (Turns are counted, not the longest
    gap timed: one hiccup of a loaded machine does not decide it.)"""
    payload = TURN * 400                                      # ~98 000 characters, sixteen batches' worth

    async def turns_during(scrub):
        turns = 0
        stop = False

        async def heartbeat():
            nonlocal turns
            while not stop:
                await asyncio.sleep(0.002)
                turns += 1

        beat = asyncio.ensure_future(heartbeat())
        await asyncio.sleep(0.05)
        before = turns
        start = time.perf_counter()
        clean, _report = await scrub()
        during, took = turns - before, time.perf_counter() - start
        stop = True
        await beat
        return during, took, clean

    async def on_the_loop():
        return er.redact_text(payload, spoken=True, known=KNOWN)

    async def off_the_loop():
        return await sr.off_loop(er.redact_text, payload, spoken=True, known=KNOWN)

    held, _took, _clean = asyncio.run(turns_during(on_the_loop))
    free, took, clean = asyncio.run(turns_during(off_the_loop))
    assert "4 8 1 5" not in clean and took > 0.1              # the scrub was real work...
    assert held == 0                                          # ...that stops a loop it runs on...
    assert free >= 10                                         # ...and not the loop of a reader
