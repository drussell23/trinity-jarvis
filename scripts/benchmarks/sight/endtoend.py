"""endtoend -- every level at once on a changing screen: is it noticed, read and understood,
how long does each take, and how far behind the screen is what the model has understood?

    python -m scripts.benchmarks.sight end-to-end --condition quiet [--scene burst] [--path dw_look ...]

Nothing in JARVIS looks at the screen continuously today: a look is taken when something
asks for one. So this run composes today's parts the one way they compose with nothing new:

NOTICE      the production ``FramePipeline`` on the test window (its motion gate, its hand-over);
one look    at a time, of the NEWEST frame handed over: a frame that arrives while a look is
            in flight is replaced by the next and never queued (the pipeline keeps no queue either);
READ        the frame's text, read on this computer the way the live observer reads a frame;
UNDERSTAND  the same frame put to the first path of the cascade, and to the next only when
            that one did not answer (``end_to_end.cascade``).

Reading and asking run side by side, unless the shape sends the text with the picture.
Only pictures of the benchmark's own test window are ever sent (there is no other target,
and a frame that is not the window's size ends the run), and every call is held against the
run's cap and the baseline's, as in level 3.

The first look of a run pays what a live session has already paid (the text recogniser
loads, the lane and the ledger open): its rows say ``cold`` and are summed apart.

What a run says. Per step of the scene (``understood``): how long until it was read and
understood, or that it never was (``superseded``: a later step was understood instead). Per
look (``look``): what it cost in time and money, and which path answered. And every
``freshness_every_s`` (``freshness``): the age of the newest frame the model has understood,
and for how long the screen has been showing something it has not.

``--design phase2b`` plays the same scenes with sight's understand stage
(``backend.vision.understand``) attached to the pipeline instead: changed-region crops, settled,
looks never cancelled for a newer change (the newest waits in one slot), Haiku first and
DoubleWord hedged, spend held by its controller, every crop through the screen gate. Its looks are
rows of the same kinds; nothing is read locally in this design (Phase 2c), so a look is placed on
the last step drawn before its frame was captured, and a ``stage`` row says what the stage counted
(frames, looks, changes coalesced, refused by the gate under each reason, tries again after the
window's security state changed, cancelled, unanswered, stale).

The ``end_to_end`` row's two measures of keeping up: ``behind_ms_max``, the longest the screen
showed something not understood (the peak age of what is known), beside ``look_ms_median``, what
one look takes; and ``final_change_lag_ms``, from the scene's last step being drawn until it was
understood (absent, with ``final_change_understood`` 0, when it never was).

Beside the times counted from the step being drawn, rows count from the glass (``clock``):
``glass_to_read_ns`` and ``glass_to_understand_ns`` from when the frame was displayed, never
negative; a look's ``compositor_lead_ns`` keeps the sign of the frame's arrival.
"""
from __future__ import annotations

import asyncio
import collections
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

from . import ask, budget, clock, guards, level1, level2, level3, rows, scenes, settings, testwindow
from .settings import Refused

Drawn = Sequence[Mapping[str, Any]]
#: How a run composes the parts: today's (one look at a time through the cascade) or Phase 2b's stage.
TODAY, PHASE2B = "today", "phase2b"
DESIGNS = (TODAY, PHASE2B)


@dataclass(frozen=True)
class Case:
    scene: str
    theme: str
    scene_settings: Mapping[str, Any]
    cascade: Tuple[str, ...]
    shape: str
    question: str
    design: str = TODAY

    def named(self) -> Dict[str, Any]:
        if self.design != TODAY:
            return {"theme": self.theme, "design": self.design}
        return {"theme": self.theme, "cascade": ">".join(self.cascade), "shape": self.shape,
                "question": self.question}


@dataclass
class Look:
    """One look: the frame it was of, what was read and asked, and when each thing happened
    (``time.monotonic_ns``; 0: it did not)."""
    index: int                                   # which of the pipeline's hand-overs the frame was
    handed_ns: int
    began_ns: int
    stages: Dict[str, float] = field(default_factory=dict)
    sizes: Dict[str, Any] = field(default_factory=dict)
    read: str = ""
    read_ns: int = 0
    tried: List[Tuple[str, ask.Answer]] = field(default_factory=list)
    answered_ns: int = 0                         # when a path's answer was whole
    done_ns: int = 0                             # when the look was over (read and asked)
    capture_ns: int = 0                          # said after the scene, from the gate's own record
    display_ns: int = 0                          # when the frame is on the glass (0: its source did not say)
    step: int = -1                               # which step of the scene the frame showed

    @property
    def answer(self) -> Optional[ask.Answer]:
        return self.tried[-1][1] if self.tried else None

    @property
    def understood(self) -> bool:
        return bool(self.answered_ns)

    @property
    def seen_ns(self) -> int:
        return self.capture_ns or self.handed_ns


@dataclass
class Played:
    """A scene played in front of the pipeline: what was drawn, handed over and looked at."""
    drawn: List[Dict[str, Any]]
    handed: List[Tuple[int, int]]                # (captured, handed) per frame a subscriber got
    looks: List[Look]
    until_ns: int                                # when the last look was over, or given up on
    failed: Optional[BaseException] = None       # what ended the looking, when something did
    cold: bool = False                           # its first look was the run's first
    shown: Dict[int, int] = field(default_factory=dict)   # when each frame is on the glass, by its capture time
    screen: List[int] = field(default_factory=list)       # every frame the window server delivered (level1.delivered)
    stage: Dict[str, int] = field(default_factory=dict)   # what the understand stage counted (phase2b)

    def named(self, case: Case, look: Optional[Look]) -> Dict[str, Any]:
        """What the case is called in a row about *look*: ``cold`` when it was the run's first."""
        first = self.cold and look is not None and bool(self.looks) and look is self.looks[0]
        return {**case.named(), "cold": 1} if first else case.named()


# ------------------------------------------------------------------ the plan
def plan(scene_names: Optional[Sequence[str]], theme: str, cascade: Optional[Sequence[str]] = None,
         design: str = TODAY) -> List[Case]:
    """Each scene with the cascade asked about it (the policy's unless one is named, in the
    order named), composed as *design* says. Everything is checked here, before anything starts."""
    if design not in DESIGNS:
        raise Refused(f"--design is one of {', '.join(DESIGNS)}, not {design!r}")
    if design == PHASE2B:
        from backend.vision.understand import engine
        engine.bounds()                                  # the stage's policy whole, or refused now
    paths = tuple(cascade or settings.names("end_to_end", "cascade"))
    form, name = str(settings.get("end_to_end", "shape")), str(settings.get("end_to_end", "question"))
    if level3.shape(form).region != "window":
        raise Refused(f"{settings.SECTION}.end_to_end.shape names a whole-window shape: the pipeline hands over "
                      f"whole frames with no word of what changed, and {form} is the "
                      f"{level3.shape(form).region} region")
    level3.question(name)
    for path_name in paths:
        own = level3.path(path_name).get("questions")
        if own and name not in own:
            raise Refused(f"the path {path_name} does not answer the question {name!r} (it answers: {', '.join(own)})")
    look = testwindow.theme(theme)
    return [Case(scene, look, settings.scene(scene), paths, form, name, design)
            for scene in (scene_names or settings.names("end_to_end", "scenes"))]


# ------------------------------------------------------------------ the newest frame, one look at a time
class Newest:
    """The newest frame the pipeline handed over, and only it: a frame not looked at before
    the next arrives is never looked at."""

    def __init__(self) -> None:
        self.handed_ns: List[int] = []
        self._frame: Optional[np.ndarray] = None
        self.arrived = asyncio.Event()
        self.idle = asyncio.Event()              # set while no frame waits and no look runs

    def take(self, frame: np.ndarray, _number: int = 0, _stamp: float = 0.0) -> None:
        self.handed_ns.append(time.monotonic_ns())
        self._frame = frame
        self.idle.clear()
        self.arrived.set()

    def forget(self) -> None:
        """What was handed over so far is not looked at (the window before its scene began)."""
        self.arrived.clear()

    async def next(self) -> Tuple[int, int, np.ndarray]:
        if not self.arrived.is_set():
            self.idle.set()
        await self.arrived.wait()
        self.arrived.clear()
        assert self._frame is not None
        return len(self.handed_ns) - 1, self.handed_ns[-1], self._frame


def own_window(frame: np.ndarray) -> float:
    """The frame's pixels per point -- or :class:`Refused`: it is not the test window's size
    at a scale the window is captured at, so it is not sent anywhere."""
    layout, slack = testwindow.layout(), settings.number("end_to_end", "size_slack")
    across, down = frame.shape[1] / layout.width_pt, frame.shape[0] / layout.height_pt
    for scale in settings.numbers("read", "scales"):
        if abs(across - scale) <= scale * slack and abs(down - scale) <= scale * slack:
            return across
    raise Refused(f"a frame of {frame.shape[1]} x {frame.shape[0]} pixels is not the test window's "
                  f"({layout.width_pt:g} x {layout.height_pt:g} pt): only the test window's pictures are ever sent")


async def _read(frame: np.ndarray, look: Look) -> None:
    look.read, stages = await level2.read("handed", str(settings.get("end_to_end", "read_level")), frame)
    look.read_ns = time.monotonic_ns()
    look.stages["read_ms"] = stages["total_ms"]


async def _encoded(case: Case, frame: np.ndarray, look: Look) -> level3.Shown:
    """The frame as a model is shown it (with the text read from it, when the shape carries it)."""
    from backend.vision.local_vision_client import to_jpeg

    form = level3.shape(case.shape)
    started = time.monotonic_ns()
    jpeg, sent = await asyncio.to_thread(to_jpeg, frame, form.longest_px or max(frame.shape[:2]))
    look.stages["encode_ms"] = round((time.monotonic_ns() - started) / 1e6, 3)
    look.sizes = {"pixels": [frame.shape[1], frame.shape[0]], "sent": [int(sent[0]), int(sent[1])],
                  "encoded_bytes": len(jpeg)}
    return level3.Shown(form, -1, "", (0, 0, frame.shape[1], frame.shape[0]), jpeg, (int(sent[0]), int(sent[1])),
                        (), look.read.strip() if form.with_text else "", {})


async def _asked(case: Case, frame: np.ndarray, look: Look, dead: Set[str]) -> None:
    """The frame put to the cascade: each path in turn until one answers. A path that says it
    cannot be asked at all (``ask.UNUSABLE``) is not asked again in this run."""
    question = level3.asked(case.question, await _encoded(case, frame, look), None)
    for name in case.cascade:
        if name in dead:
            continue
        answer = await ask.ask(name, level3.path(name), question)
        look.tried.append((name, answer))
        if answer.outcome == "ok":
            look.answered_ns = time.monotonic_ns()
            return
        if answer.outcome in ask.UNUSABLE:
            dead.add(name)


async def look_at(case: Case, frame: np.ndarray, look: Look, dead: Set[str]) -> None:
    """One look: read and asked side by side -- read first when the question carries the text."""
    reading = asyncio.ensure_future(_read(frame, look))
    try:
        if level3.shape(case.shape).with_text:
            await reading
        await _asked(case, frame, look, dead)
    finally:
        await reading
    look.done_ns = time.monotonic_ns()


async def looking(case: Case, newest: Newest, looks: List[Look], dead: Set[str]) -> None:
    """Look at the newest frame, then at the newest there is by then, for as long as it runs."""
    while True:
        index, handed_ns, frame = await newest.next()
        own_window(frame)
        look = Look(index, handed_ns, time.monotonic_ns())
        looks.append(look)
        await look_at(case, frame, look, dead)


# ------------------------------------------------------------------ a scene in front of the pipeline
async def _unreachable(run: rows.Run, case: Case) -> Set[str]:
    """The cascade's paths through a Mind that is not answering: said once, never asked."""
    dead: Set[str] = set()
    for name in case.cascade:
        why = await ask.mind_reachable() if level3.path(name)["via"] == "mind" else ""
        if why:
            run.sample("understand", scenario=case.scene, provider_path="mind", case={**case.named(), "path": name},
                       outcome="unreachable", why=why)
            dead.add(name)
    return dead


async def _until_over(window: Any, newest: Newest, looker: "asyncio.Future[None]") -> List[Dict[str, Any]]:
    """The scene played to its end and the look in flight given ``settle_s`` to finish -- or,
    when the looking ends first (a cap, a frame that is not the window's), the scene cut short."""
    playing = asyncio.ensure_future(window.play())
    idle = asyncio.ensure_future(newest.idle.wait())
    try:
        await asyncio.wait({playing, looker}, return_when=asyncio.FIRST_COMPLETED)
        if playing.done():
            await asyncio.wait({idle, looker}, timeout=settings.number("end_to_end", "settle_s"),
                               return_when=asyncio.FIRST_COMPLETED)
            return list(playing.result())
        return list(window.drawn)
    finally:
        for task in (playing, idle):
            task.cancel()
        await asyncio.gather(playing, idle, return_exceptions=True)


async def _watched(case: Case, window: Any, pipeline: Any, dead: Set[str]) -> Played:
    newest, looks, probe = Newest(), [], level1.GateProbe(pipeline)
    pipeline.subscribe(newest.take)
    await pipeline.start()
    looker: Optional["asyncio.Future[None]"] = None
    try:
        await level1._first_frame(pipeline, newest.arrived)
        newest.forget()
        looker = asyncio.ensure_future(looking(case, newest, looks, dead))
        drawn = await _until_over(window, newest, looker)
        failed = looker.exception() if looker.done() and not looker.cancelled() else None
    finally:
        if looker is not None:
            looker.cancel()
            await asyncio.gather(looker, return_exceptions=True)
        await pipeline.stop()
    return Played(drawn, level1.handed_frames(probe.takes, newest.handed_ns), looks, time.monotonic_ns(), failed,
                  shown=level1.displayed(probe.takes), screen=level1.delivered(probe.takes))


async def played(run: rows.Run, case: Case, seed: int) -> Played:
    """The case's scene played in front of the production pipeline, with one looker."""
    dead = await _unreachable(run, case)
    seconds = float(case.scene_settings["seconds"])
    steps = scenes.build(case.scene, testwindow.layout(), case.scene_settings, seed)
    async with testwindow.TestWindow(steps, seconds=seconds, theme_name=case.theme) as window:
        pipeline = level1.pipeline_on(int(window.ready["window_id"]))
        if not pipeline.targeted:
            raise Refused("the pipeline is not a stream of the test window alone: nothing it hands over is sent")
        if case.design == PHASE2B:
            return await _staged(window, pipeline)
        return await _watched(case, window, pipeline, dead)


# ------------------------------------------------------------------ Phase 2b: the understand stage
def stage_path(lane: str) -> str:
    """The benchmark path that is the stage's *lane* (``primary`` / ``second``): the one asking
    the same job the same way, so a look's row names a path as today's rows do ("" when none)."""
    from backend.vision.understand import engine

    spec = getattr(engine.look(), lane)
    for name, path in (settings.get("understand", "paths") or {}).items():
        if path.get("via") == spec.get("via") and path.get("job") == spec.get("job"):
            return str(name)
    return ""


def _staged_look(understood: Any, numbered: Mapping[int, int], newest: Newest) -> Look:
    """An understanding of the stage, as a look of today's rows."""
    index = numbered.get(int(understood.frame_number), -1)
    handed_ns = newest.handed_ns[index] if index >= 0 else 0
    heard_ns = int(understood.at * 1e9)
    return Look(index, handed_ns, int(understood.asked_at * 1e9), tried=[(stage_path(understood.lane),
                understood.answer)], answered_ns=heard_ns, done_ns=heard_ns)


class OwnWindowTarget:
    """The test window as the stage's target: JARVIS's own picture (``own_pictures``: the data-terms
    gate does not hold it), its facts gathered for the screen gate as for any window."""
    own_pictures = True

    def __init__(self, ready: Mapping[str, Any]) -> None:
        from backend.vision.understand import engine
        self._window = engine.WindowTarget(int(ready["pid"]), int(ready["window_id"]), str(ready.get("bundle_id") or ""),
                                           settings.number("end_to_end", "phase2b_ax_timeout_s"))

    async def read(self) -> Any:
        return await self._window.read()

    async def picture(self, stream: Any) -> Any:
        """The test window's own frame: JARVIS drew it, and nothing else is in a stream of one window.
        Anything that is not that window is no picture."""
        from backend.core.egress_verdict import CLEAN
        from backend.vision import outgoing_picture
        from backend.vision.capture_geometry import CaptureGeometry

        frame = stream.latest_frame
        try:
            scale = own_window(frame.data)
        except (AttributeError, Refused) as exc:         # (no frame, or not the test window)
            raise outgoing_picture.NoPicture("not_the_test_window") from exc
        height, width = frame.data.shape[:2]
        return outgoing_picture.Painted(frame.data, CaptureGeometry(0, (0.0, 0.0), (width / scale, height / scale),
                                                                    (width, height)), (), CLEAN)


async def _staged(window: Any, pipeline: Any) -> Played:
    """The scene played with the understand stage on the pipeline: every understanding a look."""
    from backend.vision.understand import engine

    newest, looks, numbered, probe = Newest(), [], {}, level1.GateProbe(pipeline)
    stage = engine.Understand(OwnWindowTarget(window.ready), job=ask.job(PHASE2B))
    refused: List[BaseException] = []

    def take(frame: np.ndarray, number: int = 0, stamp: float = 0.0) -> None:
        newest.take(frame, number, stamp)
        numbered[int(number)] = len(newest.handed_ns) - 1
        try:
            own_window(frame)
        except Refused as exc:                           # not the test window: nothing more is sent
            refused.append(exc)
            stage.halt()
    pipeline.subscribe(take)
    stage.on(lambda understood: looks.append(_staged_look(understood, numbered, newest)))
    await pipeline.start()
    try:
        await level1._first_frame(pipeline, newest.arrived)
        stage.attach(pipeline)                           # the window before its scene began is not asked about
        drawn = list(await window.play())
        await stage.drained(settings.number("end_to_end", "settle_s"))
    finally:
        await stage.close()
        await pipeline.stop()
    found = Played(drawn, level1.handed_frames(probe.takes, newest.handed_ns), looks, time.monotonic_ns(),
                   refused[0] if refused else None, shown=level1.displayed(probe.takes))
    found.stage = dict(stage.counts)
    return found


# ------------------------------------------------------------------ what happened, judged after the scene
def words_of(step: Mapping[str, Any]) -> List[str]:
    return [word for box in step.get("boxes") or [] for word in str(box["text"]).split()]


def shows(read: str, drawn: Drawn, seen_ns: int) -> int:
    """Which step a frame shows: of the steps drawn by the time it was captured, the one whose
    words its reading is closest to (the later of equals: with nothing read, the last drawn).
    -1: it was captured before the scene's first step. (A frame captured just after a step
    was drawn may still show the step before; the words on it say which.)"""
    said = collections.Counter(read.split())
    best, closest = -1, -1.0
    for index, step in enumerate(drawn):
        if int(step["t_ns"]) > seen_ns:
            break
        expected = collections.Counter(words_of(step))
        both = sum(expected.values()) + sum(said.values())
        close = 2.0 * sum((expected & said).values()) / both if both else 0.0
        if close >= closest:
            best, closest = index, close
    return best


def placed(found: Played) -> None:
    """Each look's frame: when it was captured (the gate's record), when it is on the glass, and
    which step it showed."""
    for look in found.looks:
        if look.index < len(found.handed):
            look.capture_ns = found.handed[look.index][0]
            look.display_ns = found.shown.get(look.capture_ns, 0)
        look.step = shows(look.read, found.drawn, look.seen_ns)


def _ms(later_ns: int, earlier_ns: int) -> float:
    return round((later_ns - earlier_ns) / 1e6, 3)


def _first_token_ns(look: Look) -> int:
    """When the answering path's first token came (0: the path does not stream)."""
    stages = look.answer.stages if look.answer is not None else {}
    if not look.answered_ns or "ttft_ms" not in stages or "total_ms" not in stages:
        return 0
    return look.answered_ns - int((stages["total_ms"] - stages["ttft_ms"]) * 1e6)


def step_outcome(index: int, looks: Sequence[Look]) -> Tuple[str, Optional[Look], Optional[Look]]:
    """How a step fared, the first look that read it and the first that understood it."""
    own = [look for look in looks if look.step == index]
    read = next((look for look in own if look.read_ns), None)
    got = next((look for look in own if look.understood), None)
    if got is not None:
        return "ok", read, got
    if any(look.understood and look.step > index for look in looks):
        return "superseded", read, None
    return ("not_understood" if own else "never_looked_at"), read, None


def _step_rows(run: rows.Run, case: Case, found: Played) -> None:
    for index, step in enumerate(found.drawn):
        outcome, read, got = step_outcome(index, found.looks)
        drawn_ns, metrics = int(step["t_ns"]), {}
        if read is not None:
            metrics["read_ms"] = _ms(read.read_ns, drawn_ns)
            metrics["read_recall"] = level2.accuracy(words_of(step), read.read.split()).get("word_recall", 0.0)
            metrics.update(clock.glass(read.display_ns, read=read.read_ns))
        if got is not None and got.answer is not None:
            metrics["understand_ms"] = _ms(got.answered_ns, drawn_ns)
            metrics.update(clock.glass(got.display_ns, understand=got.answered_ns))
            if _first_token_ns(got):
                metrics["first_token_ms"] = _ms(_first_token_ns(got), drawn_ns)
            metrics.update(level2.accuracy(words_of(step), got.answer.text.split()))
        run.sample("understood", scenario=case.scene, case=found.named(case, got or read), metrics=metrics,
                   outcome=outcome, step=int(step["drawn"]), label=step["label"])


def _look_row(run: rows.Run, case: Case, found: Played, look: Look) -> None:
    name, answer = look.tried[-1] if look.tried else ("", None)
    via = str(level3.path(name)["via"]) if name else ""
    metrics: Dict[str, Any] = {**look.stages, "frame_age_ms": _ms(look.began_ns, look.seen_ns),
                               "paths_tried": len(look.tried)}
    if look.done_ns:
        metrics["look_ms"] = _ms(look.done_ns, look.began_ns)
    if clock.lead_ns(look.capture_ns, look.display_ns) is not None:
        metrics["compositor_lead_ns"] = clock.lead_ns(look.capture_ns, look.display_ns)
    if answer is not None:
        metrics.update(answer.stages)
        metrics.update({f"tokens_{key}": value for key, value in answer.usage.items()})
        if answer.finish:
            metrics["cut_short"] = int(answer.cut_short)
    outcome = "unfinished" if not look.done_ns else answer.outcome if answer is not None else "not_asked"
    run.sample("look", scenario=case.scene, provider_path=via,
               case={**found.named(case, look), "answered_by": name if look.understood else ""}, metrics=metrics,
               sizes=look.sizes, outcome=outcome, cost_usd=sum(tried.usd or 0.0 for _name, tried in look.tried),
               step=look.step, tried=[f"{tried_name}:{tried.outcome}" for tried_name, tried in look.tried])


def fresh_at(drawn: Drawn, looks: Sequence[Look], at_ns: int) -> Dict[str, Any]:
    """At *at_ns*: how old the newest frame understood by then is, how many steps the screen
    is ahead of it, and for how long the screen has shown something not understood."""
    on_screen = max(index for index, step in enumerate(drawn) if int(step["t_ns"]) <= at_ns)
    known = [look for look in looks if look.understood and look.answered_ns <= at_ns]
    newest = max(known, key=lambda look: look.seen_ns, default=None)
    if newest is None:
        return {"outcome": "blind", "steps_behind": on_screen + 1, "behind_ms": _ms(at_ns, int(drawn[0]["t_ns"]))}
    ahead = max(0, on_screen - newest.step)
    missed_ns = int(drawn[newest.step + 1]["t_ns"]) if ahead else at_ns
    return {"outcome": "behind" if ahead else "fresh", "steps_behind": ahead, "behind_ms": _ms(at_ns, missed_ns),
            "age_ms": _ms(at_ns, newest.seen_ns)}


def freshness(drawn: Drawn, looks: Sequence[Look], until_ns: int, every_s: float) -> List[Dict[str, Any]]:
    """:func:`fresh_at`, every *every_s* from the scene's first step until *until_ns*."""
    out: List[Dict[str, Any]] = []
    if not drawn or every_s <= 0:
        return out
    began, every_ns = int(drawn[0]["t_ns"]), int(every_s * 1e9)
    for at_ns in range(began, max(began, until_ns) + 1, every_ns):
        out.append({"at_s": round((at_ns - began) / 1e9, 3), **fresh_at(drawn, looks, at_ns)})
    return out


def _freshness_rows(run: rows.Run, case: Case, found: Played) -> List[Dict[str, Any]]:
    samples = freshness(found.drawn, found.looks, found.until_ns, settings.number("end_to_end", "freshness_every_s"))
    for sample in samples:
        metrics = {key: value for key, value in sample.items() if key != "outcome"}
        run.sample("freshness", scenario=case.scene, case=case.named(), metrics=metrics, outcome=sample["outcome"])
    return samples


def record(run: rows.Run, case: Case, found: Played) -> None:
    """Every row of one case: noticed and understood per step, each look, freshness, the totals."""
    placed(found)
    level1._noticed_rows(run, case, found.drawn, found.handed, found.shown, found.screen)
    _step_rows(run, case, found)
    for look in found.looks:
        _look_row(run, case, found, look)
    samples = _freshness_rows(run, case, found)
    understood = sum(1 for index in range(len(found.drawn)) if step_outcome(index, found.looks)[0] == "ok")
    looks_understood = sum(1 for look in found.looks if look.understood)
    if found.stage:
        run.sample("stage", scenario=case.scene, case=case.named(), metrics=dict(found.stage), outcome="ok")
    run.sample("end_to_end", scenario=case.scene, case=case.named(), outcome="ok" if found.failed is None else "cut",
               metrics={"steps": len(found.drawn), "steps_understood": understood, "handed": len(found.handed),
                        "looks": len(found.looks), "looks_understood": looks_understood,
                        "behind_ms_max": max((sample["behind_ms"] for sample in samples), default=0.0),
                        **keeping_up(found.drawn, found.looks)})


def keeping_up(drawn: Drawn, looks: Sequence[Look]) -> Dict[str, Any]:
    """What one look takes (the median, of the looks understood), and how long after the scene's
    last step was drawn it was understood."""
    took = sorted(_ms(look.answered_ns, look.began_ns) for look in looks if look.understood and look.began_ns)
    out: Dict[str, Any] = {"final_change_understood": 0}
    if took:
        middle = len(took) // 2
        out["look_ms_median"] = took[middle] if len(took) % 2 else round((took[middle - 1] + took[middle]) / 2, 3)
    last = len(drawn) - 1
    heard = [look.answered_ns for look in looks if look.understood and look.step >= last >= 0]
    if heard:
        out.update(final_change_understood=1, final_change_lag_ms=_ms(min(heard), int(drawn[last]["t_ns"])))
    return out


# ------------------------------------------------------------------ a run
async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, target: str, os_reader: Any) -> None:
    """Each scene played, watched and looked at, inside the run's spending frame. What a scene
    showed is recorded before whatever ended its looking (a cap, a refusal) ends the run."""
    from backend.core.env_bootstrap import load_env_once

    from . import observe

    if target != "window":
        raise Refused("an end-to-end run sends pictures to a model: only the test window's, never the display's")
    load_env_once()                                      # the lanes' switches and keys, as a live session reads them
    try:
        with budget.run_scope(run.run_id):
            for index, case in enumerate(cases):
                guards.check_ready(os_reader)
                observe.mark(f"end_to_end.{case.scene}")
                found = await played(run, case, seed)
                found.cold = index == 0
                record(run, case, found)
                if found.failed is not None:
                    raise found.failed
    finally:
        await ask.close()


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{"scene": case.scene, **case.named()} for case in cases]


__all__ = ["DESIGNS", "PHASE2B", "TODAY", "Case", "Look", "Newest", "Played", "OwnWindowTarget", "describe", "fresh_at", "freshness", "look_at", "looking",
           "own_window", "placed", "plan", "played", "record", "run_cases", "shows", "stage_path", "step_outcome",
           "words_of"]
