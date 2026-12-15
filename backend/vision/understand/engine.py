"""engine -- sight's understand stage: each kept frame of one window, asked about where it changed.

A kept frame (the change notice's, with its changed regions and pixels per point) is:

1. timed by :mod:`settle` -- at once after a quiet spell, coalesced while the window keeps moving;
2. spaced by :mod:`spend` -- never closer than the damped PI controller's gap, so spend holds
   to its hourly budget;
3. cut by :mod:`crops` -- the changed regions only, at points unless pixels are needed;
4. cleared by the screen gate (``frame_gate.evaluate_frame_egress``, caller ``sight_understand``,
   the strict profile) with the window's facts (:class:`WindowTarget`) -- a crop the gate refuses
   never leaves, and the refusal is counted and said;
5. asked by :mod:`hedge` -- the primary (Claude Haiku, ``screen_observation``), the second
   (DoubleWord) too when the primary fails or passes its own tail latency -- inside
   :mod:`latest`'s one slot, so a newer change preempts a look still in flight.

Continuous cloud sight of the operator's screen is held shut until the operator has verified
the providers' data terms: ``sight.continuous_egress_terms_verified`` must be ``true`` (operator
lock, fourth round, decision 4). Only a target that is JARVIS's own picture (the benchmark's test
window, ``own_pictures``) is understood without it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, List, Mapping, Optional, Sequence, Tuple

from . import crops, hedge, lanes, latest, policy, settle, spend

logger = logging.getLogger(__name__)

CALLER = "sight_understand"           # who this is to the screen gate (frame_gate's callers)
JOB = "sight_understand"              # the spend ledger's and claude_lane's name for its calls
PART = "look"
TERMS_KEY = "continuous_egress_terms_verified"


class TermsNotVerified(RuntimeError):
    """The operator has not verified the providers' data terms: continuous cloud sight is shut."""


def terms_verified(top: Optional[Mapping[str, Any]] = None) -> bool:
    """``sight.continuous_egress_terms_verified`` is exactly ``true`` (anything else: shut)."""
    if top is None:
        from backend.core import policy_file
        top = policy_file.section(policy.SECTION) or {}
    return top.get(TERMS_KEY) is True


@dataclass(frozen=True)
class Look:
    """How a look is asked (``sight.understand.look``)."""
    role: str
    instruction: str
    question: str
    max_tokens: int
    answer_timeout_s: float
    first_token_timeout_s: float
    primary: Mapping[str, Any]
    second: Mapping[str, Any]


def look(given: Optional[Mapping[str, Any]] = None) -> Look:
    found = policy.raw(PART) if given is None else given
    numbers = policy.numbers(PART, ("answer_timeout_s", "first_token_timeout_s"), ("max_tokens",), given=found)
    words = {k: found.get(k) for k in ("role", "instruction", "question")}
    paths = {k: found.get(k) for k in ("primary", "second")}
    if not all(isinstance(v, str) and v.strip() for v in words.values()):
        raise policy.refuse(PART, "role, instruction and question are words")
    if not all(isinstance(p, Mapping) and p.get("via") in VIA and p.get("job") for p in paths.values()):
        raise policy.refuse(PART, f"primary and second each name a job and a via ({', '.join(VIA)})")
    if min(numbers.values()) <= 0:
        raise policy.refuse(PART, "max_tokens and the timeouts above 0")
    return Look(**words, **numbers, **paths)          # type: ignore[arg-type]


@dataclass(frozen=True)
class Understanding:
    """One answer about one kept frame."""
    text: str
    frame_number: int
    at: float                               # the clock's time it was heard
    regions_pt: Tuple[Tuple[float, float, float, float], ...]
    lane: str                               # "primary" | "second"
    model: str
    usd: Optional[float]
    asked_at: float = 0.0                   # the clock's time the look began
    answer: Optional[lanes.Answer] = None   # the answer whole: its stages and usage


# ------------------------------------------------------------------ the providers
async def _claude(path: Mapping[str, Any], asked: lanes.Asked, answer: lanes.Answer, started_ns: int,
                  bounds: Look, job: str) -> None:
    await lanes.claude(job, str(path["job"]), asked, answer, started_ns)


async def _doubleword(path: Mapping[str, Any], asked: lanes.Asked, answer: lanes.Answer, started_ns: int,
                      bounds: Look, job: str) -> None:
    from backend.core import voice_brain_lane as lane

    model = lane.job_spec(str(path["job"]))["model"]
    await lanes.doubleword(job, model, str(path.get("effort") or ""), asked, answer, started_ns,
                           bounds.first_token_timeout_s)


VIA = {"claude": _claude, "doubleword": _doubleword}


async def ask_path(path: Mapping[str, Any], asked: lanes.Asked, bounds: Look, job: str = JOB) -> lanes.Answer:
    """*asked* put to one path, spent under ledger job *job*; every way it can end is the
    answer's outcome (never raised)."""
    from backend.core import voice_brain_lane as lane

    answer, started_ns = lanes.Answer(), time.monotonic_ns()
    try:
        await asyncio.wait_for(VIA[str(path["via"])](path, asked, answer, started_ns, bounds, job),
                               bounds.answer_timeout_s)
    except asyncio.TimeoutError:
        answer.outcome = "timeout"
    except Exception as exc:  # noqa: BLE001 -- classified: the answer says what its path did
        fault = lane.classify(exc)
        answer.outcome, answer.detail = fault.kind, str(fault.detail)[:240]
    answer.stages["total_ms"] = lanes.ms_since(started_ns)
    return answer


# ------------------------------------------------------------------ the window's facts
class WindowTarget:
    """The window a stream shows: the facts the screen gate checks a crop of it against."""

    own_pictures = False

    def __init__(self, pid: int, window_id: Optional[int], bundle_id: str, ax_timeout_s: float) -> None:
        self.pid, self.window_id, self.bundle_id = int(pid), window_id, str(bundle_id)
        self._ax_timeout_s = float(ax_timeout_s)

    async def facts(self, images: Sequence[bytes], mark_before: Tuple[int, int],
                    mark_after: Callable[[], Optional[Tuple[int, int]]]) -> Any:
        from backend.core.async_offload import call_off_loop
        from backend.core.frame_gate import FrameFacts
        from backend.vision import ghost_observation

        view = await ghost_observation.read_ax_view(self.pid, self.window_id, self._ax_timeout_s)
        secure = await call_off_loop(ghost_observation.read_secure_input)
        return FrameFacts(images=list(images), ax_view=view, secure_input=secure, bundle_id=self.bundle_id,
                          mark_before=mark_before, mark_after=mark_after())


# ------------------------------------------------------------------ the stage
@dataclass(frozen=True)
class Bounds:
    settle: settle.Settings
    spend: spend.Settings
    hedge: hedge.Settings
    crops: crops.Settings
    look: Look


def bounds() -> Bounds:
    """Every bound of the stage from the policy; ``ValueError`` naming the first missing."""
    return Bounds(settle.settings(), spend.settings(), hedge.settings(), crops.settings(policy.raw(crops.PART)),
                  look())


class Understand:
    """One window's understand stage. :meth:`attach` it to the window's ``FramePipeline``;
    :meth:`on` to hear each :class:`Understanding`; :meth:`close` to stop (a look in flight is
    cancelled). *job*: the spend ledger's name for its calls (the benchmark's own, in a run)."""

    def __init__(self, target: Any, limits: Optional[Bounds] = None, *, clock: Callable[[], float] = time.monotonic,
                 ask: Optional[Callable[..., Any]] = None, job: str = JOB,
                 spent: Optional[Callable[[], Awaitable[float]]] = None) -> None:
        if not getattr(target, "own_pictures", False) and not terms_verified():
            raise TermsNotVerified(f"{policy.SECTION}.{TERMS_KEY} is not true: the providers' data terms "
                                   "are not verified, so the screen is not sent to them")
        self._b = limits if limits is not None else bounds()
        self._target, self._clock, self._ask, self._job = target, clock, ask or ask_path, job
        self._spent = spent or self._ledger_total
        self._since_wall = time.time()      # the ledger's holds are stamped in wall time
        self._settle = settle.Settle(self._b.settle)
        self._spend = spend.SpendControl(self._b.spend, clock())
        self._hedge = hedge.Hedge(self._b.hedge, clock)
        self._slot = latest.LatestWins()
        self._listeners: List[Callable[[Understanding], Any]] = []
        self._pipeline: Any = None
        self._wanted: Any = None
        self._timer: Optional[asyncio.TimerHandle] = None
        self._tasks: "set[asyncio.Task[None]]" = set()
        self._last_launch = float("-inf")
        self._closed = False
        self._quiet: Optional[asyncio.Event] = None       # set while nothing is wanted or asked
        self.last: Optional[Understanding] = None
        self.counts = {"frames": 0, "looks": 0, "superseded": 0, "refused": 0, "unanswered": 0}
        from backend.core.leases import register_sight_work
        register_sight_work(self)            # "stop looking" halts it: the look in flight and what waits

    def on(self, listener: Callable[[Understanding], Any]) -> None:
        self._listeners.append(listener)

    def attach(self, pipeline: Any) -> None:
        """Hear every frame *pipeline* keeps."""
        self._pipeline = pipeline
        pipeline.subscribe(self._kept)

    async def _kept(self, _data: Any, number: int, _timestamp: float) -> None:
        frame = getattr(self._pipeline, "latest_frame", None)
        if frame is not None and frame.frame_number == number:
            self.seen(frame)

    def seen(self, frame: Any) -> None:
        """A kept frame (``FrameData`` with its regions) of the window."""
        if self._closed or not frame.regions:
            return
        self.counts["frames"] += 1
        self._wanted = frame
        if self._quiet is not None:
            self._quiet.clear()
        self._settle.observe(self._clock())
        self._pump()

    def _pump(self) -> None:
        """Ask about the frame wanted now, or arm the one timer for when it may be."""
        if self._closed or self._wanted is None:
            return
        now = self._clock()
        held = self._settle.due_at()
        ready = max(now if held is None else held, self._last_launch + self._spend.gap_s(now))
        if ready > now:
            self._arm(ready - now)
            return
        frame, self._wanted = self._wanted, None
        self._settle.asked()
        self._last_launch = now
        task = asyncio.ensure_future(self._look(frame, now))
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: "asyncio.Task[None]") -> None:
        self._tasks.discard(task)
        self._said_quiet()

    def _said_quiet(self) -> None:
        if self._quiet is not None and not self._tasks and (self._wanted is None or self._closed):
            self._quiet.set()

    async def drained(self, timeout_s: float) -> bool:
        """Whether every change seen has been asked about and answered (or given up) within
        *timeout_s*: the stage's own word, never a guess at how long a look takes."""
        if self._quiet is None:
            self._quiet = asyncio.Event()
        if self._wanted is not None and not self._closed:
            self._quiet.clear()
        self._said_quiet()
        try:
            await asyncio.wait_for(self._quiet.wait(), timeout_s)
        except asyncio.TimeoutError:
            return False
        return True

    def _arm(self, delay_s: float) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = asyncio.get_event_loop().call_later(delay_s, self._pump)

    async def _look(self, frame: Any, asked_at: float) -> None:
        try:
            heard = await self._slot.ask(lambda: self._asked(frame))
        except latest.Superseded:
            self.counts["superseded"] += 1
            return
        except Exception:  # noqa: BLE001 -- a look that could not be made is said, never raised into the loop
            logger.warning("[Understand] a look could not be made", exc_info=True)
            self.counts["unanswered"] += 1
            return
        finally:
            await asyncio.shield(self._read_spend())   # however the look ended, what it cost is read
        if heard is not None:
            self._heard(frame, asked_at, *heard)

    async def _ledger_total(self) -> float:
        from backend.core import spend_ledger
        return await spend_ledger.job_spend(self._job, self._since_wall)

    async def _read_spend(self) -> None:
        """The ledger's total for the stage's job, given to the controller (unreadable: full pressure)."""
        try:
            total = await self._spent()
        except Exception:  # noqa: BLE001 -- unknown spend is spend the controller must assume
            logger.warning("[Understand] the spend ledger could not be read: looks spaced at most", exc_info=True)
            self._spend.unreadable(self._clock())
            return
        self._spend.observe(total, self._clock())

    async def _asked(self, frame: Any) -> Optional[Tuple[lanes.Answer, str, Tuple[crops.Crop, ...]]]:
        """The look itself (inside the slot): cut, cleared, hedged. None when nothing may leave."""
        from backend.core.async_offload import call_off_loop

        cut = tuple(await call_off_loop(crops.cut, frame.data, frame.regions, frame.scale_factor, self._b.crops))
        if not cut or not await self._cleared(frame, cut):
            return None
        self.counts["looks"] += 1
        asked = self._question(cut)
        b = self._b.look
        answer, lane = await self._hedge.ask(lambda: self._ask(b.primary, asked, b, self._job),
                                             lambda: self._ask(b.second, asked, b, self._job))
        return answer, lane, cut

    async def _cleared(self, frame: Any, cut: Sequence[crops.Crop]) -> bool:
        """Whether the screen gate lets these crops of *frame* leave (the strict profile)."""
        from backend.core.frame_gate import evaluate_frame_egress

        before = (self._epoch(), int(frame.frame_number))
        facts = await self._target.facts([c.jpeg for c in cut], before, self._mark_now)
        verdict = evaluate_frame_egress(CALLER, facts)
        if not verdict.allowed:
            self.counts["refused"] += 1
            logger.info("[Understand] crops of frame %d withheld: %s", frame.frame_number, verdict.reason.value)
        return bool(verdict.allowed)

    def _epoch(self) -> int:
        return int(getattr(self._pipeline, "stream_epoch", 0) or 0)

    def _mark_now(self) -> Optional[Tuple[int, int]]:
        frame = getattr(self._pipeline, "latest_frame", None)
        return None if frame is None else (self._epoch(), int(frame.frame_number))

    def _question(self, cut: Sequence[crops.Crop]) -> lanes.Asked:
        """Prefix order for the cache: instruction, then the running context, then the pictures."""
        b = self._b.look
        where = "; ".join(f"picture {i + 1}: x {c.box_pt[0]:.0f}-{c.box_pt[2]:.0f}, y {c.box_pt[1]:.0f}-"
                          f"{c.box_pt[3]:.0f} (points)" for i, c in enumerate(cut))
        before = f"Understood before: {self.last.text}\n" if self.last is not None else ""
        return lanes.Asked(b.role, b.instruction, b.question, tuple(c.jpeg for c in cut), b.max_tokens,
                           context=f"{before}Where the pictures are on the window: {where}")

    def _heard(self, frame: Any, asked_at: float, answer: lanes.Answer, lane: str, cut: Sequence[crops.Crop]) -> None:
        now = self._clock()
        if not hedge.good(answer):
            self.counts["unanswered"] += 1
            logger.info("[Understand] frame %d not understood: %s", frame.frame_number, answer.outcome)
            return
        self.last = Understanding(answer.text.strip(), int(frame.frame_number), now, tuple(c.box_pt for c in cut),
                                  lane, answer.model, answer.usd, asked_at, answer)
        for listener in list(self._listeners):
            try:
                listener(self.last)
            except Exception:  # noqa: BLE001 -- one listener never stops the others
                logger.warning("[Understand] a listener failed", exc_info=True)

    def halt(self) -> None:
        """Stop at once, from any callback: nothing more is asked, the look in flight is cancelled."""
        self._closed = True
        self._wanted = None
        if self._timer is not None:
            self._timer.cancel()
        for task in list(self._tasks):
            task.cancel()

    async def close(self) -> None:
        self.halt()
        await self._slot.close()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._said_quiet()


__all__ = ["CALLER", "JOB", "Bounds", "Look", "TermsNotVerified", "Understand", "Understanding", "WindowTarget",
           "ask_path", "bounds", "look", "terms_verified"]
