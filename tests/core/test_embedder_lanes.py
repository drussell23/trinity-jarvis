"""Voice goes next; background work waits, yields, and is never lost."""
from __future__ import annotations

import asyncio
import threading
import types

import pytest

from backend.core.embedder import lanes as ln, policy as ep

pytestmark = pytest.mark.asyncio


class Stop:
    def __init__(self):
        self.asked = threading.Event()

    def ask(self):
        self.asked.set()


class Engine:
    """One 'token' per character. A text starting with '!' runs until it is let go or told to stop."""

    def __init__(self):
        self.ran, self.started, self.go, self.clock = [], threading.Event(), threading.Event(), 0.0
        self.let = threading.Event()
        self.stops, self.s_per_token = [], 0.001

    def encode(self, text):
        if text == "unreadable":
            raise ValueError("not a text")
        return types.SimpleNamespace(text=text, tokens=len(text))

    def stopper(self):
        self.stops.append(Stop())
        return self.stops[-1]

    def run(self, batch, stop):
        texts = [e.text for e in batch]
        self.ran.append(texts)
        if any(t.startswith("?") for t in texts):
            raise RuntimeError("the model broke")
        if any(t.startswith("!") for t in texts):
            self.started.set()
            while not self.go.wait(0.002):
                if stop.asked.is_set():
                    raise ln.Interrupted()
        if any(t.startswith("#") for t in texts):  # too far along to be stopped
            self.started.set()
            self.let.wait(10)
        self.clock += self.s_per_token * sum(e.tokens for e in batch)
        return [f"v:{t}" for t in texts]


@pytest.fixture
async def make():
    made = []

    def build(**changed):
        how = dict(background_slice_ms=10, terminate_over_ms=1e9, max_terminations=2, max_batch_size=4,
                   max_batch_tokens=100)
        engine = Engine()
        lanes = ln.Lanes(engine, ln.Limits(**{**how, **changed}), clock=lambda: engine.clock)
        made.append((engine, lanes))
        return engine, lanes

    yield build
    for engine, lanes in made:
        engine.go.set()
        engine.let.set()
        await lanes.close()


async def _started(engine):
    assert await asyncio.to_thread(engine.started.wait, 5)


async def _settle(lanes, waiting):
    async def enough():
        while lanes.waiting < waiting:
            await asyncio.sleep(0)
    await asyncio.wait_for(enough(), 5)


async def test_a_text_gets_its_own_vector(make):
    _, lanes = make()
    assert await asyncio.gather(*(lanes.submit(t, "background") for t in ("a", "b", "c"))) == ["v:a", "v:b", "v:c"]


async def test_voice_is_taken_before_background_that_came_first(make):
    engine, lanes = make()
    held = asyncio.ensure_future(lanes.submit("!", "background"))
    await _started(engine)
    rest = [asyncio.ensure_future(lanes.submit(t, "background")) for t in ("b1", "b2")]
    await _settle(lanes, 2)
    voice = asyncio.ensure_future(lanes.submit("voice", "interactive"))
    await _settle(lanes, 3)
    engine.go.set()
    await asyncio.gather(held, voice, *rest)
    assert engine.ran[1] == ["voice"]


async def test_the_same_text_asked_twice_is_computed_once(make):
    engine, lanes = make()
    assert await asyncio.gather(*(lanes.submit("same", "interactive") for _ in range(5))) == ["v:same"] * 5
    assert engine.ran == [["same"]]


async def test_voice_asking_for_a_waiting_background_text_moves_it_up(make):
    engine, lanes = make()
    held = asyncio.ensure_future(lanes.submit("!", "background"))
    await _started(engine)
    first = [asyncio.ensure_future(lanes.submit(t, "background")) for t in ("b1", "wanted")]
    await _settle(lanes, 2)
    voice = asyncio.ensure_future(lanes.submit("wanted", "interactive"))
    for _ in range(50):
        await asyncio.sleep(0.001)
    engine.go.set()
    assert await voice == "v:wanted"
    await asyncio.gather(held, *first)
    assert engine.ran[1:] == [["wanted"], ["b1"]]


async def test_background_is_cut_by_size_and_tokens(make):
    engine, lanes = make(background_slice_ms=1e9, max_batch_size=2)
    held = asyncio.ensure_future(lanes.submit("!", "background"))
    await _started(engine)
    rest = [asyncio.ensure_future(lanes.submit(t, "background")) for t in ("aa", "bb", "cc", "d" * 60, "e" * 60)]
    await _settle(lanes, 5)
    engine.go.set()
    await asyncio.gather(held, *rest)
    assert engine.ran[1:] == [["aa", "bb"], ["cc"], ["d" * 60], ["e" * 60]]


async def test_a_slice_is_sized_by_the_speed_that_was_measured(make):
    engine, lanes = make(background_slice_ms=10, max_batch_size=50)
    await lanes.submit("x" * 40, "background")  # 1 ms a token: 10 tokens fit in 10 ms
    engine.started.clear()
    held = asyncio.ensure_future(lanes.submit("!", "background"))
    await _started(engine)
    rest = [asyncio.ensure_future(lanes.submit(f"{i:04d}", "background")) for i in range(5)]
    await _settle(lanes, 5)
    engine.go.set()
    await asyncio.gather(held, *rest)
    assert [len(batch) for batch in engine.ran[2:]] == [2, 2, 1]


async def test_a_text_longer_than_a_slice_still_runs_alone(make):
    engine, lanes = make(background_slice_ms=0.001)
    await lanes.submit("warm", "background")
    assert await lanes.submit("x" * 90, "background") == "v:" + "x" * 90


async def test_long_background_work_is_ended_for_voice_and_done_again(make):
    engine, lanes = make(terminate_over_ms=0)
    await lanes.submit("warm", "background")
    long = asyncio.ensure_future(lanes.submit("!" + "x" * 50, "background"))
    await _started(engine)
    assert await lanes.submit("voice", "interactive") == "v:voice"
    engine.go.set()
    assert await long == "v:!" + "x" * 50
    assert engine.ran[1:] == [["!" + "x" * 50], ["voice"], ["!" + "x" * 50]]


async def test_a_short_slice_is_left_to_finish(make):
    engine, lanes = make(terminate_over_ms=1e9)
    await lanes.submit("warm", "background")
    held = asyncio.ensure_future(lanes.submit("!abc", "background"))
    await _started(engine)
    voice = asyncio.ensure_future(lanes.submit("voice", "interactive"))
    await _settle(lanes, 1)
    assert not engine.stops[-1].asked.is_set()
    engine.go.set()
    await asyncio.gather(held, voice)
    assert engine.ran[1:] == [["!abc"], ["voice"]]


async def test_work_ended_too_often_is_let_finish(make):
    engine, lanes = make(terminate_over_ms=0, max_terminations=2)
    await lanes.submit("warm", "background")
    long = asyncio.ensure_future(lanes.submit("!long", "background"))
    for i in range(2):
        await _started(engine)
        engine.started.clear()
        assert await lanes.submit(f"voice{i}", "interactive") == f"v:voice{i}"
    await _started(engine)
    last = asyncio.ensure_future(lanes.submit("voice-last", "interactive"))
    await _settle(lanes, 1)
    assert not engine.stops[-1].asked.is_set()
    engine.go.set()
    assert await long == "v:!long" and await last == "v:voice-last"
    assert engine.ran.count(["!long"]) == 3


@pytest.mark.parametrize("length", [10, 50])  # 10 and 50 ms of work at the measured speed
async def test_with_the_shipped_numbers_voice_does_not_wait_for_background(make, length):
    shipped = ep.current()
    engine, lanes = make(terminate_over_ms=shipped.terminate_over_ms, max_terminations=shipped.max_terminations)
    await lanes.submit("warm", "background")
    text = "!" + "x" * (length - 1)
    long = asyncio.ensure_future(lanes.submit(text, "background"))
    for i in range(20):  # a conversation's worth of requests, each while the text runs
        await _started(engine)
        engine.started.clear()
        assert await asyncio.wait_for(lanes.submit(f"voice{i}", "interactive"), 5) == f"v:voice{i}"
    engine.go.set()
    assert await asyncio.wait_for(long, 5) == f"v:{text}"


async def test_voice_is_never_ended_for_voice(make):
    engine, lanes = make(terminate_over_ms=0)
    await lanes.submit("warm", "background")
    first = asyncio.ensure_future(lanes.submit("!one", "interactive"))
    await _started(engine)
    second = asyncio.ensure_future(lanes.submit("two", "interactive"))
    await _settle(lanes, 1)
    assert not engine.stops[-1].asked.is_set()
    engine.go.set()
    await asyncio.gather(first, second)
    assert engine.ran[1:] == [["!one"], ["two"]]


async def test_a_caller_that_left_takes_its_waiting_work_along(make):
    engine, lanes = make()
    held = asyncio.ensure_future(lanes.submit("!", "background"))
    await _started(engine)
    gone, kept = (asyncio.ensure_future(lanes.submit(t, "background")) for t in ("gone", "kept"))
    await _settle(lanes, 2)
    gone.cancel()
    engine.go.set()
    assert await kept == "v:kept"
    await held
    assert ["gone"] not in engine.ran and ["gone", "kept"] not in engine.ran


async def test_one_of_two_callers_leaving_does_not_take_the_others_work(make):
    engine, lanes = make()
    held = asyncio.ensure_future(lanes.submit("!", "background"))
    await _started(engine)
    gone, kept = (asyncio.ensure_future(lanes.submit("same", "background")) for _ in range(2))
    await _settle(lanes, 1)
    await asyncio.sleep(0.05)
    gone.cancel()
    engine.go.set()
    assert await asyncio.wait_for(kept, 5) == "v:same"
    await held


async def test_a_failure_reaches_its_callers_and_the_next_text_works(make):
    _, lanes = make()
    with pytest.raises(RuntimeError, match="broke"):
        await lanes.submit("?", "background")
    assert await lanes.submit("fine", "background") == "v:fine"


async def test_closing_answers_everyone_and_takes_no_more(make):
    engine, lanes = make()
    running = asyncio.ensure_future(lanes.submit("!", "background"))
    await _started(engine)
    waiting = asyncio.ensure_future(lanes.submit("later", "background"))
    await _settle(lanes, 1)
    await asyncio.wait_for(lanes.close(), 5)
    for asked in (running, waiting):
        with pytest.raises(ln.Closed):
            await asked
    with pytest.raises(ln.Closed):
        await lanes.submit("more", "interactive")


async def test_a_lane_nobody_declared_is_refused(make):
    _, lanes = make()
    with pytest.raises(ValueError):
        await lanes.submit("a", "urgent")


async def _asked(make, *, over, known=True, elapsed_s=0.0, second=("voice", "interactive")):
    """Was a running 51-token background text (51 ms at the measured speed) told to end?"""
    engine, lanes = make(terminate_over_ms=over)
    if known:
        await lanes.submit("warm", "background")
    long = asyncio.ensure_future(lanes.submit("!" + "x" * 50, "background"))
    await _started(engine)
    stop = engine.stops[-1]
    engine.clock += elapsed_s
    other = asyncio.ensure_future(lanes.submit(*second))
    await _settle(lanes, 1)
    asked = stop.asked.is_set()
    engine.go.set()
    await asyncio.gather(long, other)
    return asked


async def test_what_is_nearly_done_is_left_to_finish(make):
    assert not await _asked(make, over=25, elapsed_s=0.040)


async def test_nothing_is_ended_before_a_speed_was_measured(make):
    assert not await _asked(make, over=0, known=False)


async def test_background_never_ends_background(make):
    assert not await _asked(make, over=0, second=("more", "background"))


async def test_a_waiting_text_that_voice_asks_for_ends_long_work_too(make):
    engine, lanes = make(terminate_over_ms=0)
    await lanes.submit("warm", "background")
    long = asyncio.ensure_future(lanes.submit("!" + "x" * 50, "background"))
    await _started(engine)
    first = asyncio.ensure_future(lanes.submit("wanted", "background"))
    await _settle(lanes, 1)
    assert await asyncio.wait_for(lanes.submit("wanted", "interactive"), 5) == "v:wanted"
    assert not long.done()
    engine.go.set()
    await asyncio.gather(long, first)


async def test_the_first_slice_is_one_text_because_the_speed_is_unknown(make):
    engine, lanes = make()
    held = asyncio.ensure_future(lanes.submit("!", "interactive"))
    await _started(engine)
    rest = [asyncio.ensure_future(lanes.submit(t, "background")) for t in ("a", "b", "c")]
    await _settle(lanes, 3)
    engine.go.set()
    await asyncio.gather(held, *rest)
    assert engine.ran[1:] == [["a"], ["b", "c"]]


async def test_a_text_that_cannot_be_read_is_its_callers_to_hear(make):
    _, lanes = make()
    with pytest.raises(ValueError, match="not a text"):
        await asyncio.wait_for(lanes.submit("unreadable", "background"), 5)
    assert await lanes.submit("fine", "background") == "v:fine"


async def test_closing_leaves_no_thread(make):
    _, lanes = make()
    await lanes.submit("a", "background")
    await lanes.close()
    for _ in range(500):
        if not [t for t in threading.enumerate() if t.name.startswith("embedder-")]:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("a worker thread is still there")


async def test_the_speed_follows_the_last_slices_and_not_only_the_last(make):
    engine, lanes = make(background_slice_ms=10, max_batch_size=50)
    for speed in (0.001, 0.004):  # then 2.5 ms a token: four tokens fit in 10 ms
        engine.s_per_token = speed
        await lanes.submit(f"at {speed}", "background")
    held = asyncio.ensure_future(lanes.submit("!", "interactive"))
    await _started(engine)
    rest = [asyncio.ensure_future(lanes.submit(t, "background")) for t in "abcdef"]
    await _settle(lanes, 6)
    engine.go.set()
    await asyncio.gather(held, *rest)
    assert [len(batch) for batch in engine.ran[3:]][0] == 4


async def test_ended_work_goes_on_before_what_came_after_it(make):
    engine, lanes = make(terminate_over_ms=0)
    await lanes.submit("warm", "background")
    long = asyncio.ensure_future(lanes.submit("!" + "x" * 50, "background"))
    await _started(engine)
    later = asyncio.ensure_future(lanes.submit("later", "background"))
    await _settle(lanes, 1)
    voice = asyncio.ensure_future(lanes.submit("voice", "interactive"))
    await asyncio.wait_for(voice, 5)
    engine.go.set()
    await asyncio.gather(long, later)
    assert engine.ran[2:] == [["voice"], ["!" + "x" * 50], ["later"]]


async def test_an_answered_text_is_not_kept(make):
    engine, lanes = make()
    for _ in range(2):
        assert await lanes.submit("again", "background") == "v:again"
    assert engine.ran == [["again"], ["again"]]


async def test_an_ended_batch_goes_on_in_its_own_order(make):
    engine, lanes = make(terminate_over_ms=0)
    await lanes.submit("warm", "background")
    held = asyncio.ensure_future(lanes.submit("#", "interactive"))
    await _started(engine)
    pair = [asyncio.ensure_future(lanes.submit(t, "background")) for t in ("!a", "!b")]
    await _settle(lanes, 2)
    engine.started.clear()
    engine.let.set()
    await held
    await _started(engine)
    assert await lanes.submit("voice", "interactive") == "v:voice"
    engine.go.set()
    await asyncio.gather(*pair)
    assert engine.ran[2:] == [["!a", "!b"], ["voice"], ["!a", "!b"]]


async def test_closing_while_a_run_finishes_anyway_is_quiet(make):
    engine, lanes = make()
    running = asyncio.ensure_future(lanes.submit("#", "background"))
    await _started(engine)
    closing = asyncio.ensure_future(lanes.close())
    with pytest.raises(ln.Closed):
        await running
    engine.let.set()
    await asyncio.wait_for(closing, 5)


async def test_a_run_that_was_being_ended_when_closing_began_is_answered_with_closed(make):
    engine, lanes = make()
    held = asyncio.ensure_future(lanes.submit("!", "background"))
    await _started(engine)
    engine.stops[-1].ask()              # voice wanted its turn just before
    await lanes.close(finish=True)
    with pytest.raises(ln.Closed):
        await asyncio.wait_for(held, 5)
