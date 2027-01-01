"""engine -- sight's understand stage: each kept frame of one window, asked about where it changed.

A kept frame (the change notice's, with its changed regions and pixels per point) is:

1. timed by :mod:`settle` -- at once after a quiet spell, coalesced while the window keeps moving;
2. spaced by :mod:`spend` -- never closer than the damped PI controller's gap, so spend holds
   to its hourly budget;
3. cut by :mod:`crops` -- the changed regions only, at points unless pixels are needed;
4. cleared by the screen gate (``frame_gate.evaluate_frame_egress``, caller ``sight_understand``,
   the strict profile), the picture bracketed by two readings of the window's security state
   (:mod:`bracket`) -- a crop the gate refuses never leaves, and the refusal is counted under its
   reason; only a changed security state is tried again, on the newest frame, a bounded number of
   times (``flow.max_toctou_retries``);
5. asked by :mod:`hedge` -- the primary (Claude Haiku, ``screen_observation``), the second
   (DoubleWord) too when the primary fails or passes its own tail latency.

At most ``flow.max_in_flight`` looks are in flight. A change seen meanwhile waits in one overwrite
slot (:mod:`flow`) and is never the reason a look in flight is cancelled; an answer about an older
picture than one already heard is dropped, never said.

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
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple, Union

from backend.vision import outgoing_picture

from . import bracket, crops, flow, hedge, lanes, policy, settle, spend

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
    epoch: int = 0                          # the stream epoch the picture came from


# ------------------------------------------------------------------ the providers
#: A question in either shape a path is asked: sight's own, or a whole conversation (vision_brain).
Question = Union[lanes.Asked, lanes.Conversation]


class Bounded(Protocol):
    """What a path is bounded by: its whole answer and its first token (``Look``, ``vision_brain.Brain``)."""
    answer_timeout_s: float
    first_token_timeout_s: float


async def _claude(path: Mapping[str, Any], asked: Question, answer: lanes.Answer, started_ns: int,
                  bounds: Bounded, job: str) -> None:
    await lanes.claude(job, str(path["job"]), asked, answer, started_ns)


async def _doubleword(path: Mapping[str, Any], asked: Question, answer: lanes.Answer, started_ns: int,
                      bounds: Bounded, job: str) -> None:
    from backend.core import voice_brain_lane as lane

    model = lane.job_spec(str(path["job"]))["model"]
    await lanes.doubleword(job, model, str(path.get("effort") or ""), asked, answer, started_ns,
                           bounds.first_token_timeout_s)


VIA = {"claude": _claude, "doubleword": _doubleword}


async def ask_path(path: Mapping[str, Any], asked: Question, bounds: Bounded, job: str = JOB) -> lanes.Answer:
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

    async def picture(self, stream: Any) -> outgoing_picture.Painted:
        """What *stream* shows now, painted. Raises ``NoPicture``."""
        return await outgoing_picture.of(stream)

    async def read(self) -> Any:
        """One reading of the window: its controls, secure entry, its app (``FrameFacts`` without
        pictures or marks; :mod:`bracket` adds them)."""
        from backend.core.async_offload import call_off_loop
        from backend.core.frame_gate import FrameFacts
        from backend.vision import ghost_observation

        view = await ghost_observation.read_ax_view(self.pid, self.window_id, self._ax_timeout_s)
        secure = await call_off_loop(ghost_observation.read_secure_input)
        return FrameFacts(ax_view=view, secure_input=secure, bundle_id=self.bundle_id)


# ------------------------------------------------------------------ the stage
@dataclass(frozen=True)
class Bounds:
    settle: settle.Settings
    spend: spend.Settings
    hedge: hedge.Settings
    crops: crops.Settings
    look: Look
    flow: flow.Settings


def bounds() -> Bounds:
    """Every bound of the stage from the policy; ``ValueError`` naming the first missing."""
    return Bounds(settle.settings(), spend.settings(), hedge.settings(), crops.settings(policy.raw(crops.PART)),
                  look(), flow.settings())


def fresh_counts() -> dict:
    """What a stage counts. ``refused_<reason>`` keys join as the gate gives reasons."""
    return {"frames": 0, "looks": 0, "cancelled": 0, "refused": 0, "unanswered": 0, "stale": 0,
            "toctou_retries": 0, "coalesced": 0}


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
        self._settle, self._hedge = settle.Settle(self._b.settle), hedge.Hedge(self._b.hedge, clock)
        self._spend = spend.SpendControl(self._b.spend, clock())
        self._pending = flow.Pending(self._b.crops.max_crops)
        self._listeners: List[Callable[[Understanding], Any]] = []
        self._pipeline: Any = None
        self._timer: Optional[asyncio.TimerHandle] = None
        self._flying: Dict["asyncio.Task[None]", int] = {}     # each look in flight, and its stream epoch
        self._last_launch = float("-inf")
        self._asked_through: Tuple[int, int] = (-1, -1)          # the newest (epoch, frame) a look has taken
        self._heard_through: Tuple[int, int] = (-1, -1)          # ... and the newest one heard about
        self._closed = False
        self._quiet: Optional[asyncio.Event] = None       # set while nothing is wanted or asked
        self.last: Optional[Understanding] = None
        self.counts = fresh_counts()
        from backend.core.leases import register_sight_work
        register_sight_work(self)            # "stop looking" halts it: the looks in flight and what waits

    def on(self, listener: Callable[[Understanding], Any]) -> None:
        self._listeners.append(listener)

    def attach(self, pipeline: Any) -> None:
        """Hear every frame *pipeline* keeps."""
        self._pipeline = pipeline
        pipeline.subscribe(self._kept)

    async def _kept(self, _data: Any, number: int, _timestamp: float) -> None:
        frame = self._newest()
        if frame is not None and frame.frame_number == number:
            self.seen(frame)

    def seen(self, frame: Any) -> None:
        """A kept frame (``FrameData`` with its regions) of the window: it waits in the slot,
        taking the place of any change waiting there."""
        epoch = self._epoch()
        if self._closed or not frame.regions or (epoch, int(frame.frame_number)) <= self._asked_through:
            return
        self.counts["frames"] += 1
        self._cancel_other_streams(epoch)
        self._pending.put(frame)
        self.counts["coalesced"] = self._pending.coalesced
        if self._quiet is not None:
            self._quiet.clear()
        self._settle.observe(self._clock())
        self._pump()

    def _cancel_other_streams(self, epoch: int) -> None:
        """A look of an earlier stream epoch (the stream restarted) is cancelled: what it shows
        can no longer be stood behind. A newer change of the same stream never cancels one."""
        for task, began in list(self._flying.items()):
            if began != epoch and not task.done():
                task.cancel()
                self.counts["cancelled"] += 1

    def _pump(self) -> None:
        """Start a look on the waiting change, or arm the one timer for when one may start."""
        if self._closed or self._pending.empty or len(self._flying) >= self._b.flow.max_in_flight:
            return
        now = self._clock()
        held = self._settle.due_at()
        ready = max(now if held is None else held, self._last_launch + self._spend.gap_s(now))
        if ready > now:
            self._arm(ready - now)
            return
        taken = self._pending.take()
        self._settle.asked()
        self._last_launch = now
        task = asyncio.ensure_future(self._look(taken, now))
        self._flying[task] = self._epoch()
        task.add_done_callback(self._finished)

    def _finished(self, task: "asyncio.Task[None]") -> None:
        self._flying.pop(task, None)
        self._said_quiet()
        self._pump()                         # a change waiting starts now, if it may

    def _said_quiet(self) -> None:
        if self._quiet is not None and not self._flying and (self._pending.empty or self._closed):
            self._quiet.set()

    async def drained(self, timeout_s: float) -> bool:
        """Whether every change seen has been asked about and answered (or given up) within
        *timeout_s*: the stage's own word, never a guess at how long a look takes."""
        if self._quiet is None:
            self._quiet = asyncio.Event()
        if not self._pending.empty and not self._closed:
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

    async def _look(self, taken: flow.Taken, asked_at: float) -> None:
        try:
            heard = await self._asked(taken)
        except Exception:  # noqa: BLE001 -- a look that could not be made is said, never raised into the loop
            logger.warning("[Understand] a look could not be made", exc_info=True)
            self.counts["unanswered"] += 1
            return
        finally:
            await asyncio.shield(self._read_spend())   # however the look ended, what it cost is read
        if heard is not None:
            self._heard(asked_at, *heard)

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

    async def _asked(self, taken: flow.Taken) -> Optional[Tuple[lanes.Answer, str, flow.Taken, Tuple[crops.Crop, ...]]]:
        """The look itself: cleared, then hedged. None when nothing may leave."""
        cleared = await self._clear(taken)
        if cleared is None:
            return None
        picture, cut = cleared
        self.counts["looks"] += 1
        asked = self._question(cut)
        b = self._b.look
        answer, lane = await self._hedge.ask(lambda: self._ask(b.primary, asked, b, self._job),
                                             lambda: self._ask(b.second, asked, b, self._job))
        return answer, lane, picture, cut

    async def _clear(self, taken: flow.Taken) -> Optional[Tuple[flow.Taken, Tuple[crops.Crop, ...]]]:
        """The newest picture and its crops the screen gate lets leave; None when none may. Only a
        security state that changed while the crops were checked is tried again, on the newest
        frame and at most ``max_toctou_retries`` times; any other refusal is final at once."""
        from backend.core.frame_gate import Reason

        tries = self._b.flow.max_toctou_retries
        for attempt in range(tries + 1):
            picture, cut, verdict = await self._attempt(taken)
            if verdict is None:
                return None                              # no crop: nothing to send
            if verdict.allowed:
                return picture, cut
            if verdict.reason is not Reason.TOCTOU or attempt == tries:
                break
            self.counts["toctou_retries"] += 1
            taken = picture
        self._refused(picture.frame, verdict.reason.value)
        return None

    async def _attempt(self, taken: flow.Taken) -> Tuple[flow.Taken, Tuple[crops.Crop, ...], Any]:
        """One try: the window read, the newest picture taken and cut, the window read again, the
        gate asked with the two readings' marks (:mod:`bracket`). No verdict when nothing is cut."""
        from backend.core.async_offload import call_off_loop
        from backend.core.frame_gate import evaluate_frame_egress

        epoch, first = self._epoch(), await self._target.read()
        picture = self._picture(taken)
        frame = picture.frame
        try:
            painted = await self._target.picture(self._pipeline)
        except outgoing_picture.NoPicture as exc:
            self._refused(frame, exc.reason)
            return picture, (), None
        cut = tuple(await call_off_loop(crops.cut, painted, picture.regions, frame.scale_factor, self._b.crops))
        if not cut:
            return picture, cut, None
        second = await self._target.read()
        after = bracket.mark(self._epoch(), second) if self._newest() is not None else None
        facts = bracket.for_gate(second, [c.jpeg for c in cut], bracket.mark(epoch, first), after,
                                 [crops.on_screen(c) for c in cut])
        return picture, cut, evaluate_frame_egress(CALLER, facts)

    def _picture(self, taken: flow.Taken) -> flow.Taken:
        """The newest kept frame, with every region changed since the last look took the slot
        (what waits there joins this look). Without a pipeline: *taken*, which the gate refuses."""
        newest = self._newest()
        if newest is None:
            return taken
        waiting = self._pending.frame
        also = self._pending.take() if waiting is not None and waiting.frame_number <= newest.frame_number else None
        if also is not None:
            self._settle.asked()             # what was held is in this look: nothing is held now
        epoch = self._epoch()
        self._asked_through = max(self._asked_through, (epoch, int(newest.frame_number)))
        return flow.joined(taken, newest, also, epoch)

    def _refused(self, frame: Any, reason: str) -> None:
        self.counts["refused"] += 1
        self.counts[f"refused_{reason}"] = self.counts.get(f"refused_{reason}", 0) + 1
        logger.info("[Understand] crops of frame %d withheld: %s", frame.frame_number, reason)

    def _epoch(self) -> int:
        return int(getattr(self._pipeline, "stream_epoch", 0) or 0)

    def _newest(self) -> Any:
        return getattr(self._pipeline, "latest_frame", None)

    def _question(self, cut: Sequence[crops.Crop]) -> lanes.Asked:
        """Prefix order for the cache: instruction, then the running context, then the pictures."""
        b = self._b.look
        where = "; ".join(f"picture {i + 1}: x {c.box_pt[0]:.0f}-{c.box_pt[2]:.0f}, y {c.box_pt[1]:.0f}-"
                          f"{c.box_pt[3]:.0f} (points)" for i, c in enumerate(cut))
        before = f"Understood before: {self.last.text}\n" if self.last is not None else ""
        return lanes.Asked(b.role, b.instruction, b.question, tuple(c.jpeg for c in cut), b.max_tokens,
                           context=f"{before}Where the pictures are on the window: {where}")

    def _heard(self, asked_at: float, answer: lanes.Answer, lane: str, picture: flow.Taken,
               cut: Sequence[crops.Crop]) -> None:
        now, frame, epoch = self._clock(), picture.frame, picture.epoch
        if not hedge.good(answer):
            self.counts["unanswered"] += 1
            logger.info("[Understand] frame %d not understood: %s", frame.frame_number, answer.outcome)
            return
        order = (epoch, int(frame.frame_number))
        if order <= self._heard_through:
            self.counts["stale"] += 1        # a newer picture was understood first: this one is not said
            return
        self._heard_through = order
        self.last = Understanding(answer.text.strip(), int(frame.frame_number), now, tuple(c.box_pt for c in cut),
                                  lane, answer.model, answer.usd, asked_at, answer, epoch)
        self._tell(self.last)

    def _tell(self, understood: Understanding) -> None:
        for listener in list(self._listeners):
            try:
                listener(understood)
            except Exception:  # noqa: BLE001 -- one listener never stops the others
                logger.warning("[Understand] a listener failed", exc_info=True)

    def halt(self) -> None:
        """Stop at once, from any callback: nothing more is asked, the looks in flight are cancelled."""
        self._closed = True
        self._pending.clear()
        if self._timer is not None:
            self._timer.cancel()
        for task in list(self._flying):
            task.cancel()

    async def close(self) -> None:
        self.halt()
        await asyncio.gather(*self._flying, return_exceptions=True)
        self._said_quiet()


__all__ = ["CALLER", "JOB", "Bounds", "Look", "TermsNotVerified", "Understand", "Understanding", "WindowTarget",
           "ask_path", "bounds", "fresh_counts", "look", "terms_verified"]
