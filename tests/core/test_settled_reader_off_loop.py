"""A reader's own work on text never runs on the event loop, and never two at once.

2026-12-03, ``loop-stalls.log`` capture 17: the kernel's loop thread was in
``settled_reader.run -> memory_extraction.step -> scrubbed -> voice_memory.scrub
-> egress_redactor.redact_text -> spoken_secrets._cues`` while the loop stood
still (9.45 s by the sentinel). Three captures of that session have the same
stack. The loop is the voice's: a pass takes the secrets out of its payload,
and checks what a brain answered, on a worker -- one at a time, by policy.

These hold WHERE the work runs and HOW MANY run, by thread and by count; how
long the loop is held is measured in ``test_redaction_loop_lag``.
"""
from __future__ import annotations

import asyncio
import contextvars
import gc
import threading
import time
from typing import Any, List

import pytest

from backend.core import memory_extraction as mx
from backend.core import policy_file
from backend.core import promise_audit as pa
from backend.core import settled_reader as sr
from backend.core import voice_memory as vm
from tests.core import test_memory_extraction as tmx
from tests.core import test_promise_audit as tpa

store, path = tmx.store, tmx.path                       # the real memory, in a temporary folder


def go(coro):
    return asyncio.run(coro)


def policy_says(monkeypatch, value: Any) -> None:
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {"off_loop_max_concurrent": value} if name == "settled_readers" else real(name))


class Gate:
    """Work that waits to be let go, and counts how many of it run at once."""

    def __init__(self) -> None:
        self.guard = threading.Lock()
        self.running = self.most = self.started = 0
        self.entered = threading.Semaphore(0)
        self.let_go = threading.Event()
        self.threads: List[int] = []

    def work(self, answer: Any = None) -> Any:
        with self.guard:
            self.running += 1
            self.started += 1
            self.most = max(self.most, self.running)
            self.threads.append(threading.get_ident())
        self.entered.release()
        self.let_go.wait(10)
        with self.guard:
            self.running -= 1
        return answer

    async def until_entered(self, n: int = 1) -> None:
        for _ in range(n):
            assert await asyncio.to_thread(self.entered.acquire, True, 10)

    async def quiet(self) -> None:
        """Long enough for anything that COULD start to have started."""
        for _ in range(20):
            await asyncio.sleep(0.01)


# --------------------------------------------------------------------------- where a pass's work runs
def test_extraction_scrubs_and_checks_off_the_loop(store, path, monkeypatch):
    seen: List[bool] = []
    real = vm.scrub

    async def run():
        memory = store()
        await tmx.keep(memory, "I just moved to Lisbon", command_id="c1", at=tmx.T0)
        loop_thread = threading.get_ident()

        def watched(text, known=frozenset()):
            if stepping:
                seen.append(threading.get_ident() == loop_thread)
            return real(text, known)

        monkeypatch.setattr(vm, "scrub", watched)
        stepping.append(True)
        ex = tmx.extractor(memory, tmx.Brain(tmx.json.dumps({"facts": [tmx.LISBON]})), tmx.Clock(tmx.T0 + 100))
        what = await ex.step()
        stepping.clear()
        facts = await memory.active_facts(10, now=tmx.T0 + 200)
        await memory.close()
        return what, facts

    stepping: List[bool] = []
    what, facts = go(run())
    assert what[0] == "extracted" and [f["value"] for f in facts] == ["Lisbon"]
    # The payload was scrubbed (one message at least) and the candidate was
    # checked for a secret (its value and its sentence): none of it on the loop.
    assert len(seen) >= 3 and not any(seen)


def test_what_the_brain_is_asked_is_what_the_scrubber_let_through(store, path, monkeypatch):
    """Moved to a worker, the last check is still THE last thing done to what
    leaves: the brain is sent what the scrubber returned, written for the
    moment the pass began."""
    real = vm.scrub

    def stricter(text, known=frozenset()):
        clean, found = real(text, known)
        return clean.replace("Lisbon", "[taken out]"), found + clean.count("Lisbon")

    async def run():
        memory = store()
        await tmx.keep(memory, "I just moved to Lisbon", command_id="c1", at=tmx.T0)   # kept before the scrubber knew
        monkeypatch.setattr(vm, "scrub", stricter)
        brain = tmx.Brain('{"facts": []}')
        what = await tmx.extractor(memory, brain, tmx.Clock(tmx.T0 + 100)).step()
        await memory.close()
        return what, brain.asked

    what, asked = go(run())
    assert what[0] == "extracted" and len(asked) == 1
    sent = asked[0][1]["content"]
    assert "[taken out]" in sent and "Lisbon" not in sent
    assert sent.splitlines()[0] == "Now: " + time.strftime("%Y-%m-%d %H:%M", time.localtime(tmx.T0 + 100))


def test_the_promise_audit_scrubs_off_the_loop(tmp_path, monkeypatch):
    seen: List[bool] = []
    real = vm.scrub

    async def run():
        loop_thread = threading.get_ident()
        monkeypatch.setattr(vm, "scrub", lambda text, known=frozenset(): (
            seen.append(threading.get_ident() == loop_thread), real(text, known))[1])
        ex = tpa.auditor(tmp_path, tpa.Memory(tpa.live_turns()), tpa.Brain({"promises": []}), monkeypatch)
        return await ex.step()

    assert go(run())[0] == "audited"
    assert seen and not any(seen)


def test_what_the_work_answers_and_raises_reaches_the_pass():
    class Broke(RuntimeError):
        pass

    def breaks():
        raise Broke("unreadable")

    async def run():
        assert await sr.off_loop(lambda a, b=0: a + b, 2, b=3) == 5
        with pytest.raises(Broke):
            await sr.off_loop(breaks)
        return await sr.off_loop(threading.get_ident), threading.get_ident()   # and its place was given back

    worker, loop_thread = go(run())
    assert worker != loop_thread


def test_the_work_sees_the_callers_context():
    turn: contextvars.ContextVar[str] = contextvars.ContextVar("turn", default="none")

    async def run():
        turn.set("this turn")
        return await sr.off_loop(turn.get)

    assert go(run()) == "this turn"


def test_a_reader_reaches_the_same_seam():
    async def run():
        reader = sr.SettledReader(memory=object())
        return await reader.off_loop(threading.get_ident), threading.get_ident()

    worker, loop_thread = go(run())
    assert worker != loop_thread


# --------------------------------------------------------------------------- how many at once
def test_one_at_a_time_by_the_policy_as_shipped():
    assert policy_file.section("settled_readers")["off_loop_max_concurrent"] == 1 == sr.off_loop_most()
    gate = Gate()

    async def run():
        calls = [asyncio.ensure_future(sr.off_loop(gate.work, n)) for n in range(4)]
        await gate.until_entered()
        await gate.quiet()
        waiting = gate.started
        gate.let_go.set()
        return waiting, await asyncio.gather(*calls)

    waiting, answers = go(run())
    assert waiting == 1 and gate.most == 1 and gate.started == 4 and answers == [0, 1, 2, 3]


@pytest.mark.parametrize("most", [2, 3])
def test_as_many_as_the_policy_says_and_no_more(monkeypatch, most):
    policy_says(monkeypatch, most)
    gate = Gate()

    async def run():
        calls = [asyncio.ensure_future(sr.off_loop(gate.work)) for _ in range(most + 2)]
        await gate.until_entered(most)
        await gate.quiet()
        waiting = gate.started
        gate.let_go.set()
        await asyncio.gather(*calls)
        return waiting

    assert go(run()) == most and gate.most == most and gate.started == most + 2


@pytest.mark.parametrize("said", [None, 0, -1, True, "3", 2.0, [2]])
def test_a_policy_that_says_nothing_usable_is_one_at_a_time(monkeypatch, said):
    policy_says(monkeypatch, said)
    assert sr.off_loop_most() == 1 and type(sr.off_loop_most()) is int


def test_a_policy_that_cannot_be_read_is_one_at_a_time(monkeypatch):
    def unreadable(_name):
        raise OSError("the policy file is gone")

    monkeypatch.setattr(policy_file, "section", unreadable)
    assert sr.off_loop_most() == 1
    gate = Gate()
    gate.let_go.set()
    assert go(sr.off_loop(gate.work, "done")) == "done"


def test_the_policy_itself_is_read_off_the_loop(monkeypatch):
    """A first read of the policy parses the file: not on the loop either."""
    real, readers = policy_file.section, []

    def watched(name):
        if name == "settled_readers":
            readers.append(threading.get_ident())
        return real(name)

    async def run():
        monkeypatch.setattr(policy_file, "section", watched)
        await sr.off_loop(lambda: None)
        return threading.get_ident()

    loop_thread = go(run())
    assert readers and loop_thread not in readers


def test_keywords_reach_the_work():
    assert go(sr.off_loop(lambda *a, **k: (a, k), 1, two=2)) == ((1,), {"two": 2})


def test_a_change_of_policy_is_followed(monkeypatch):
    gate = Gate()

    async def run():
        policy_says(monkeypatch, 1)
        first = asyncio.ensure_future(sr.off_loop(gate.work))
        await gate.until_entered()
        policy_says(monkeypatch, 2)
        more = [asyncio.ensure_future(sr.off_loop(gate.work)) for _ in range(3)]
        await gate.until_entered(2)
        await gate.quiet()
        waiting = gate.started
        gate.let_go.set()
        await asyncio.gather(first, *more)
        return waiting

    # What the old bound admitted finishes under it; the new one holds the rest to two.
    assert go(run()) == 3 and gate.started == 4


def test_a_pass_that_stops_waiting_does_not_free_its_place_while_its_work_runs():
    gate = Gate()

    async def run():
        first = asyncio.ensure_future(sr.off_loop(gate.work))
        await gate.until_entered()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.ensure_future(sr.off_loop(gate.work, "second"))
        await gate.quiet()
        beside = gate.started                            # the first thread is still reading
        gate.let_go.set()
        return beside, await second

    beside, answer = go(run())
    assert beside == 1 and gate.most == 1 and answer == "second"


def test_work_that_breaks_after_its_pass_left_is_not_a_fault_of_the_loop():
    gate = Gate()
    faults: List[Any] = []

    def breaks_late():
        gate.work()
        raise ValueError("nobody is waiting for this")

    async def run():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: faults.append(context))
        call = asyncio.ensure_future(sr.off_loop(breaks_late))
        await gate.until_entered()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        del call
        gate.let_go.set()
        assert await sr.off_loop(lambda: "next") == "next"   # served once the broken work has ended
        gc.collect()
        await asyncio.sleep(0)

    go(run())
    gc.collect()
    assert faults == []


def test_work_that_breaks_gives_its_place_back():
    def breaks():
        raise ValueError("no")

    async def run():
        for _ in range(3):
            with pytest.raises(ValueError):
                await sr.off_loop(breaks)
        return await asyncio.wait_for(sr.off_loop(lambda: "still served"), 10)

    assert go(run()) == "still served"


def test_each_loop_has_its_own_turnstile():
    """A reader on a second loop (a test's, a restarted kernel's) is not
    held by a place taken on the first."""
    gate = Gate()

    async def held():
        call = asyncio.ensure_future(sr.off_loop(gate.work))
        await gate.until_entered()
        other = await asyncio.to_thread(lambda: asyncio.run(sr.off_loop(lambda: "other loop")))
        gate.let_go.set()
        await call
        return other

    assert go(held()) == "other loop"
