"""level3 -- understand: how long until a model has answered about what is on screen, how right
is it, and what does it cost?

Only pictures of the benchmark's own test window are ever sent: a level 3 run has no other
target, whatever flag it is given (operator lock, 2026-12-11).

A scene with known text in known places is played and captured (at points and at the
display's pixels). For some of its steps the settled picture is cut into ``shapes`` -- the
whole window at several sizes, the region that changed, the changed region with the text this
Mac read from it -- and each is put to each ``path`` (``ask``: the Mind as live, DoubleWord
direct, Claude direct) with each ``question``:

``look``    the model writes out the text; judged by the scene's own words (recall, precision);
``locate``  the model says where one text is; judged by the distance to that text's box.

One ``understand`` row per ask: time to first token (streamed paths), total time, the tokens
the provider billed, dollars, ``cache_state`` (cold | warm, from the provider's own report),
and the judgement. Then one case is asked with more and more requests in flight at once.

Every call is held against the run's cap and the baseline's before it leaves (``budget``):
the run ends ``capped`` rather than pass either.
"""
from __future__ import annotations

import asyncio
import math
import random
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from . import ask, budget, guards, level2, rows, settings, testwindow
from .settings import Refused

Box = Tuple[int, int, int, int]
REGIONS = ("window", "changed")
ROLES = ("look", "locate")


@dataclass(frozen=True)
class Case:
    scene: str
    scale: float
    theme: str
    scene_settings: Mapping[str, Any]
    paths: Tuple[str, ...]
    shapes: Tuple[str, ...]
    questions: Tuple[str, ...]

    def named(self) -> Dict[str, Any]:
        return {"scale": self.scale, "theme": self.theme}

    def captured_as(self) -> level2.Case:
        return level2.Case(self.scene, self.scale, self.theme, self.scene_settings)


@dataclass(frozen=True)
class Shape:
    name: str
    region: str
    longest_px: int                  # 0: as captured
    with_text: bool


@dataclass(frozen=True)
class Shown:
    """One region of one picture as a model is shown it."""
    shape: Shape
    step: int
    label: str
    box: Box                         # in the picture's pixels
    jpeg: bytes
    sent: Tuple[int, int]            # the JPEG's (width, height)
    texts: Tuple[Tuple[str, Box], ...]   # the scene's texts wholly inside, boxes in the REGION's pixels
    read: str                        # the text this Mac read from it ("" unless the shape carries it)
    stages: Mapping[str, float]


# ------------------------------------------------------------------ the plan
def _chosen(what: str, declared: Mapping[str, Any], only: Optional[Sequence[str]]) -> Tuple[str, ...]:
    unknown = [name for name in (only or ()) if name not in declared]
    if unknown:
        raise Refused(f"{settings.SECTION}.understand.{what} has no {', '.join(unknown)} "
                      f"(it has: {', '.join(declared)})")
    return tuple(name for name in declared if not only or name in only)


def shape(name: str) -> Shape:
    spec = settings.get("understand", "shapes", name)
    if spec.get("region") not in REGIONS:
        raise Refused(f"{settings.SECTION}.understand.shapes.{name}.region is one of {REGIONS}, "
                      f"not {spec.get('region')!r}")
    return Shape(name, str(spec["region"]), int(spec.get("longest_px") or 0), bool(spec.get("with_text")))


def path(name: str) -> Mapping[str, Any]:
    spec = settings.get("understand", "paths", name)
    if spec.get("via") not in ask.VIA:
        raise Refused(f"{settings.SECTION}.understand.paths.{name}.via is one of {tuple(ask.VIA)}, "
                      f"not {spec.get('via')!r}")
    return spec


def question(name: str) -> Mapping[str, Any]:
    spec = settings.get("understand", "questions", name)
    if spec.get("role") not in ROLES or not spec.get("ask") or not spec.get("max_tokens"):
        raise Refused(f"{settings.SECTION}.understand.questions.{name} needs a role of {ROLES}, an ask and max_tokens")
    return spec


def plan(scene_names: Optional[Sequence[str]], theme: str, paths: Optional[Sequence[str]] = None,
         shapes: Optional[Sequence[str]] = None, questions: Optional[Sequence[str]] = None) -> List[Case]:
    """Each scene at each scale, with the paths, shapes and questions asked of it (all the
    policy's unless some are named). Everything named is checked here, before anything starts."""
    wanted = (_chosen("paths", settings.get("understand", "paths"), paths),
              _chosen("shapes", settings.get("understand", "shapes"), shapes),
              _chosen("questions", settings.get("understand", "questions"), questions))
    for check, names in zip((path, shape, question), wanted):
        for name in names:
            check(name)
    look = testwindow.theme(theme)
    return [Case(name, float(scale), look, settings.scene(name), *wanted)
            for name in (scene_names or settings.names("understand", "scenes"))
            for scale in settings.numbers("understand", "scales")]


def questions_of(case: Case, path_name: str) -> List[str]:
    """The case's questions that the path answers (a path may name the only ones it is for)."""
    own = path(path_name).get("questions")
    return [name for name in case.questions if not own or name in own]


# ------------------------------------------------------------------ what a model is shown
def _encoded(bgra: np.ndarray, longest: int) -> Tuple[bytes, Tuple[int, int]]:
    from backend.vision.local_vision_client import to_jpeg

    jpeg, sent = to_jpeg(np.ascontiguousarray(bgra[:, :, 2::-1]), longest)
    return jpeg, (int(sent[0]), int(sent[1]))


async def shown(picture: level2.Picture, form: Shape, per_pt: float) -> Optional[Shown]:
    """*picture*'s region for *form*, encoded as it is sent; None when the picture has no such region."""
    box = level2.regions(picture, per_pt).get(form.region)
    if box is None:
        return None
    x, y, w, h = box
    bgra = np.ascontiguousarray(picture.pixels[y:y + h, x:x + w])
    started = time.monotonic_ns()
    jpeg, sent = await asyncio.to_thread(_encoded, bgra, form.longest_px or max(w, h))
    stages = {"encode_ms": round((time.monotonic_ns() - started) / 1e6, 3)}
    read = ""
    if form.with_text:
        read, reading = await level2.read("memory", str(settings.get("understand", "text_level")), bgra)
        stages["read_ms"] = reading["total_ms"]
    inside = tuple((text, (tx - x, ty - y, tw, th))
                   for text, (tx, ty, tw, th) in level2.texts_within(picture.texts, box))
    return Shown(form, picture.step, picture.label, box, jpeg, sent, inside, read.strip(), stages)


async def all_shown(found: Sequence[level2.Picture], names: Sequence[str], per_pt: float) -> List[Shown]:
    """Every shape of every picture -- once: a shape that would send the same region at the
    same size as one already made for that picture (a window no larger than two limits) is left out."""
    out: List[Shown] = []
    for picture in found:
        sent = set()
        for name in names:
            one = await shown(picture, shape(name), per_pt)
            key = (one.box, one.sent, bool(one.read)) if one is not None else None
            if one is not None and key not in sent:
                sent.add(key)
                out.append(one)
    return out


def goal(view: Shown, seed: int) -> Optional[Tuple[str, Box]]:
    """The text a ``locate`` question asks for: one of the region's texts that appears in it
    once, chosen by the seed; None when it has none."""
    counts: Dict[str, int] = {}
    for text, _box in view.texts:
        counts[text] = counts.get(text, 0) + 1
    unique = sorted(item for item in view.texts if counts[item[0]] == 1)
    return random.Random(f"{seed}:{view.step}:{view.box}").choice(unique) if unique else None


def asked(name: str, view: Shown, wanted: Optional[Tuple[str, Box]]) -> ask.Asked:
    spec = question(name)
    words = str(spec["ask"]).replace("{text}", wanted[0] if wanted else "")
    if view.read:
        words += "\n\n" + str(settings.get("understand", "with_text")).replace("{text}", view.read)
    return ask.Asked(str(spec["role"]), str(settings.get("understand", "instruction")).strip(), words, view.jpeg,
                     int(spec["max_tokens"]))


# ------------------------------------------------------------------ the judgement
def judge_look(view: Shown, answer: ask.Answer) -> Dict[str, Any]:
    expected = [word for text, _box in view.texts for word in text.split()]
    return level2.accuracy(expected, answer.text.split())


def judge_locate(view: Shown, wanted: Tuple[str, Box], answer: ask.Answer, grid: Optional[int],
                 per_pt: float) -> Dict[str, Any]:
    """Where the model put the text, against its box: in the region's pixels and in points."""
    from backend.core.llm_json import parse_json_object
    from backend.vision.local_vision_client import position_of, to_pixels

    where = position_of(parse_json_object(answer.text))
    if where is None:
        return {"located": 0}
    px, py = to_pixels(where[0], where[1], grid=grid, sent=view.sent, target=(view.box[2], view.box[3]))
    x, y, w, h = wanted[1]
    off = math.hypot(px - (x + w / 2.0), py - (y + h / 2.0))
    return {"located": 1, "inside": int(x <= px < x + w and y <= py < y + h), "distance_px": round(off, 1),
            "distance_pt": round(off / per_pt, 1)}


def judged(name: str, view: Shown, wanted: Optional[Tuple[str, Box]], answer: ask.Answer,
           spec: Mapping[str, Any], per_pt: float) -> Dict[str, Any]:
    if answer.outcome != "ok":
        return {}
    if question(name)["role"] == "locate" and wanted is not None:
        grid = answer.grid or (int(spec["grid"]) if spec.get("grid") else None)
        return judge_locate(view, wanted, answer, grid, per_pt)
    return judge_look(view, answer)


# ------------------------------------------------------------------ a run
def _row(run: rows.Run, case: Case, path_name: str, name: str, view: Shown, answer: ask.Answer,
         judgement: Mapping[str, Any], in_flight: int = 1) -> None:
    more = {key: value for key, value in (("cache_state", answer.cache_state), ("model", answer.model),
                                          ("why", answer.detail), ("finish", answer.finish)) if value}
    run.sample("understand", scenario=case.scene, provider_path=str(path(path_name)["via"]),
               case={**case.named(), "path": path_name, "shape": view.shape.name, "question": name,
                     "in_flight": in_flight},
               metrics={**view.stages, **answer.stages, **{f"tokens_{k}": v for k, v in answer.usage.items()},
                        **judgement, **({"cut_short": int(answer.cut_short)} if answer.finish else {})},
               sizes={"pixels": [view.box[2], view.box[3]], "sent": list(view.sent), "encoded_bytes": len(view.jpeg)},
               outcome=answer.outcome, cost_usd=answer.usd, step=view.step, label=view.label, **more)


Captured = Tuple[Case, List[Shown], float]            # a case, what a model is shown of it, its pixels per point


async def _captured(run: rows.Run, cases: Sequence[Case], seed: int, os_reader: Any) -> List[Captured]:
    """Every case's scene played and captured, and what a model would be shown of it."""
    from . import observe

    out = []
    for case in cases:
        guards.check_ready(os_reader)
        observe.mark(f"capture.{case.scene}.x{case.scale:g}")
        found, size = await level2._capture(case.captured_as(), seed, "window",
                                            int(settings.number("understand", "pictures")))
        if abs(size["per_pt"] - case.scale) > 0.01:
            raise Refused(f"the stream is {size['ring_pixels']} pixels, not the test window's at x{case.scale:g}: "
                          f"only the test window's pictures are ever sent")
        views = await all_shown(found, case.shapes, size["per_pt"])
        run.sample("pictures", scenario=case.scene, case=case.named(), sizes=size,
                   metrics={"pictures": len(found), "shown": len(views)}, outcome="ok" if views else "no_picture")
        out.append((case, views, size["per_pt"]))
    return out


async def _ask_case(run: rows.Run, case: Case, path_name: str, views: Sequence[Shown], per_pt: float,
                    seed: int) -> bool:
    """Every question of the case put to the path; False as soon as the path says it cannot be
    asked at all (``ask.UNUSABLE``): that row is written and nothing more is asked of it."""
    spec = path(path_name)
    for view in views:
        for name in questions_of(case, path_name):
            wanted = goal(view, seed) if question(name)["role"] == "locate" else None
            if question(name)["role"] == "locate" and wanted is None:
                continue                                 # nothing in the region to ask the place of
            for _n in range(int(settings.number("understand", "repeats"))):
                answer = await ask.ask(path_name, spec, asked(name, view, wanted))
                _row(run, case, path_name, name, view, answer, judged(name, view, wanted, answer, spec, per_pt))
                if answer.outcome in ask.UNUSABLE:
                    return False
    return True


async def _ask_path(run: rows.Run, path_name: str, captured: Sequence[Captured], seed: int) -> bool:
    """The path asked about every case; False when it could not be asked (it is then left)."""
    if path(path_name)["via"] == "mind":
        why = await ask.mind_reachable()
        if why:
            run.sample("understand", provider_path="mind", case={"path": path_name}, outcome="unreachable", why=why)
            return False
    for case, views, per_pt in captured:
        if path_name in case.paths and not await _ask_case(run, case, path_name, views, per_pt, seed):
            return False
    return True


async def _in_flight(run: rows.Run, captured: Sequence[Captured], usable: Sequence[str]) -> None:
    """The policy's one load case, asked with 1, 2, 4 ... requests in flight at once (when its
    path is one of the *usable* ones). A request that does not fit a cap is never sent; those
    that were are recorded before the run ends capped."""
    load = settings.get("understand", "load")
    found = [(case, view, per_pt) for case, views, per_pt in captured for view in views
             if view.shape.name == load["shape"] and load["path"] in case.paths and load["question"] in case.questions]
    if not found or load["path"] not in usable:
        return
    case, view, per_pt = found[-1]
    spec, name = path(str(load["path"])), str(load["question"])
    for count in settings.numbers("understand", "load", "in_flight"):
        question_asked = asked(name, view, None)
        answers = await asyncio.gather(*(ask.ask(str(load["path"]), spec, question_asked) for _ in range(int(count))),
                                       return_exceptions=True)
        for answer in answers:
            if isinstance(answer, ask.Answer):
                _row(run, case, str(load["path"]), name, view, answer,
                     judged(name, view, None, answer, spec, per_pt), in_flight=int(count))
        for failed in answers:
            if isinstance(failed, BaseException):
                raise failed


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, target: str, os_reader: Any) -> None:
    """Every scene captured first, then asked about one path at a time, then the load case.
    All of it inside the run's spending frame."""
    from backend.core.env_bootstrap import load_env_once

    from . import observe

    if target != "window":
        raise Refused("a level 3 run sends pictures to a model: only the test window's, never the display's")
    load_env_once()                                      # the lanes' switches and keys, as a live session reads them
    usable: List[str] = []
    try:
        with budget.run_scope(run.run_id):
            captured = await _captured(run, cases, seed, os_reader)
            declared = settings.get("understand", "paths")
            for path_name in (name for name in declared if any(name in case.paths for case in cases)):
                guards.check_ready(os_reader)
                observe.mark(f"understand.{path_name}")
                if await _ask_path(run, path_name, captured, seed):
                    usable.append(path_name)
            guards.check_ready(os_reader)
            observe.mark("understand.in_flight")
            await _in_flight(run, captured, usable)
    finally:
        await ask.close()


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{"scene": case.scene, **case.named(), "paths": list(case.paths), "shapes": list(case.shapes),
             "questions": list(case.questions)} for case in cases]


__all__ = ["Case", "Shape", "Shown", "all_shown", "asked", "describe", "goal", "judge_locate", "judge_look", "judged",
           "path", "plan", "question", "questions_of", "run_cases", "shape", "shown"]
