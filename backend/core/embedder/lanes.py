"""Who is computed next: voice first, background in slices that yield to it.

One model runs one batch at a time, on one worker thread. ``interactive`` texts
are always taken before ``background`` ones. Background work is cut into slices
of about ``background_slice_ms``, by the speed that was measured, so that voice
normally waits for a slice to end by itself and nothing is thrown away. Work
expected to run on for more than ``terminate_over_ms`` (one very long text) is
ended through the engine instead, and done again later; after
``max_terminations`` it is let finish.

What arrives while a batch runs makes up the next one. The same text asked for
twice is computed once. Everything here runs on one event loop.
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Set

INTERACTIVE, BACKGROUND = "interactive", "background"


class Closed(RuntimeError):
    """The lanes were closed before this text was computed."""


class Interrupted(Exception):
    """The engine ended a batch because it was asked to."""


class Encoded(Protocol):
    tokens: int


class Stopper(Protocol):
    def ask(self) -> None: ...


class Engine(Protocol):
    def encode(self, text: str) -> Encoded: ...
    def stopper(self) -> Stopper: ...
    def run(self, batch: Sequence[Encoded], stop: Stopper) -> Sequence[Any]: ...


@dataclass(frozen=True)
class Limits:
    background_slice_ms: float
    terminate_over_ms: float
    max_terminations: int
    max_batch_size: int
    max_batch_tokens: int


@dataclass(eq=False)
class _Job:
    text: str
    lane: str
    answer: "asyncio.Future[Any]"
    encoded: Any = None
    callers: int = 0
    ended: int = 0


@dataclass(eq=False)
class _Running:
    jobs: List[_Job]
    lane: str
    stop: Stopper
    since: float
    cost: int = field(default=0)


def _cost(jobs: Sequence[_Job]) -> int:
    """What a batch costs: every text is padded to the longest one."""
    return len(jobs) * max(j.encoded.tokens for j in jobs)


class Lanes:
    def __init__(self, engine: Engine, limits: Limits, *, clock: Callable[[], float] = time.perf_counter) -> None:
        self._engine, self._limits, self._clock = engine, limits, clock
        self._jobs: Dict[str, _Job] = {}
        self._queues: Dict[str, "OrderedDict[str, _Job]"] = {INTERACTIVE: OrderedDict(), BACKGROUND: OrderedDict()}
        self._arrived = asyncio.Event()
        self._running: Optional[_Running] = None
        self._ms_per_token: Optional[float] = None
        self._encoder = ThreadPoolExecutor(1, "embedder-encode")
        self._runner = ThreadPoolExecutor(1, "embedder-run")
        self._encoding: Set["asyncio.Task[None]"] = set()
        self._worker: Optional["asyncio.Task[None]"] = None
        self._closed = False

    @property
    def waiting(self) -> int:
        return sum(map(len, self._queues.values()))

    async def submit(self, text: str, lane: str) -> Any:
        """The vector of *text*. Closed, or the engine's own error, when there is none."""
        if lane not in self._queues:
            raise ValueError(f"no such lane: {lane!r}")
        if self._closed:
            raise Closed()
        job = self._jobs.get(text) or self._admit(text, lane)
        if lane == INTERACTIVE:
            self._move_up(job)
        job.callers += 1
        try:
            return await asyncio.shield(job.answer)
        finally:
            job.callers -= 1

    def _admit(self, text: str, lane: str) -> _Job:
        loop = asyncio.get_running_loop()
        job = self._jobs[text] = _Job(text, lane, loop.create_future())
        task = loop.create_task(self._encode(job))
        self._encoding.add(task)
        task.add_done_callback(self._encoding.discard)
        if self._worker is None:
            self._worker = loop.create_task(self._work())
        return job

    async def _encode(self, job: _Job) -> None:
        try:
            job.encoded = await asyncio.get_running_loop().run_in_executor(
                self._encoder, self._engine.encode, job.text)
        except Exception as exc:  # noqa: BLE001 -- the caller's to hear
            self._fail([job], exc)
            return
        self._queues[job.lane][job.text] = job
        self._announce(job.lane)

    def _move_up(self, job: _Job) -> None:
        job.lane = INTERACTIVE
        if self._queues[BACKGROUND].pop(job.text, None) is not None:
            self._queues[INTERACTIVE][job.text] = job
            self._announce(INTERACTIVE)

    def _announce(self, lane: str) -> None:
        self._arrived.set()
        now = self._running
        if lane == INTERACTIVE and now is not None and self._runs_on(now):
            now.stop.ask()

    def _runs_on(self, now: _Running) -> bool:
        """Is *now* background work that would keep voice waiting too long?"""
        if any(j.lane == INTERACTIVE or j.ended >= self._limits.max_terminations for j in now.jobs):
            return False
        left = now.cost * (self._ms_per_token or 0.0) - (self._clock() - now.since) * 1000
        return left > self._limits.terminate_over_ms

    async def _work(self) -> None:
        while not self._closed:
            lane = INTERACTIVE if self._queues[INTERACTIVE] else BACKGROUND
            jobs = self._take(lane)
            if jobs:
                await self._run(jobs, lane)
            elif not self.waiting:
                self._arrived.clear()
                await self._arrived.wait()

    def _take(self, lane: str) -> List[_Job]:
        queue, taken = self._queues[lane], []  # type: ignore[var-annotated]
        budget: float = self._limits.max_batch_tokens
        if lane == BACKGROUND:
            speed = self._ms_per_token
            budget = min(budget, self._limits.background_slice_ms / speed) if speed else 0
        while queue and len(taken) < self._limits.max_batch_size:
            job = next(iter(queue.values()))
            if job.callers and taken and _cost([*taken, job]) > budget:
                break
            del queue[job.text]
            if job.callers:
                taken.append(job)
            else:
                self._forget(job)
        return taken

    async def _run(self, jobs: List[_Job], lane: str) -> None:
        now = self._running = _Running(jobs, lane, self._engine.stopper(), self._clock(), _cost(jobs))
        try:
            found = await asyncio.get_running_loop().run_in_executor(
                self._runner, self._engine.run, [j.encoded for j in jobs], now.stop)
        except Interrupted:
            self._again(jobs)
        except Exception as exc:  # noqa: BLE001 -- the callers' to hear
            self._fail(jobs, exc)
        else:
            self._measured(now)
            self._answer(jobs, found)
        finally:
            self._running = None

    def _measured(self, now: _Running) -> None:
        if now.lane == BACKGROUND:  # voice texts are short: their cost says little about a slice's
            speed = (self._clock() - now.since) * 1000 / max(now.cost, 1)
            self._ms_per_token = speed if self._ms_per_token is None else (self._ms_per_token + speed) / 2

    def _again(self, jobs: List[_Job]) -> None:
        for job in reversed(jobs):
            job.ended += 1
            self._queues[job.lane][job.text] = job
            self._queues[job.lane].move_to_end(job.text, last=False)

    def _forget(self, job: _Job) -> None:
        self._jobs.pop(job.text, None)
        job.answer.cancel()

    def _answer(self, jobs: List[_Job], found: Sequence[Any]) -> None:
        for job, vector in zip(jobs, found):
            self._jobs.pop(job.text, None)
            if not job.answer.done():
                job.answer.set_result(vector)

    def _fail(self, jobs: Sequence[_Job], exc: BaseException) -> None:
        for job in jobs:
            self._jobs.pop(job.text, None)
            if not job.answer.done():
                job.answer.set_exception(exc)

    async def close(self, *, finish: bool = False) -> None:
        """Answer everyone with Closed and leave no thread. What runs is ended,
        or (*finish*) let finish and answered."""
        self._closed = True
        in_hand = self._running.jobs if finish and self._running is not None else []
        if self._running is not None and not finish:
            self._running.stop.ask()
        self._arrived.set()
        self._fail([j for j in self._jobs.values() if j not in in_hand], Closed())
        await asyncio.gather(*self._encoding, *([self._worker] if self._worker else []))
        self._fail(list(self._jobs.values()), Closed())     # was already being ended, for voice
        self._encoder.shutdown(wait=False)
        self._runner.shutdown(wait=False)
