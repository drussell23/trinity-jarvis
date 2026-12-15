"""level2 -- read: how long does reading the text on screen take, and how much of it comes out right?

A scene with known text is played in the test window and captured, once with
the ring at the size live sight uses (points) and once at the display's
pixels. For some of its steps the settled picture is kept, with the boxes
the window measured for each text it drew. Each picture is then read:

``way``     ``live``             what a live session does: the picture encoded as PNG, then
                                 decoded and recognised in process (``ghost_observation`` ->
                                 ``ocr_adapter.recognize_image_bytes``);
            ``memory``           the same recogniser on the pixels as they are in the ring:
                                 nothing encoded, nothing decoded;
            ``helper_script``    a PNG file on disk read by the Swift helper, interpreted;
            ``helper_compiled``  the same helper, compiled (``apple_ocr``'s two shapes).
``level``   the recogniser's ``fast`` and ``accurate`` (the helper has only ``accurate``).
``region``  the whole ``window``; the region that ``changed`` since the step before, widened
            to the whole of every text it touches (a change inside a line is read as that
            line); and a small ``crop`` around one text.

One ``read`` row per reading: each stage's time, the picture's size, and the
words of the scene that lie in the region against the words read (recall and
precision; a word counts when it is read exactly). The first reading of a
way pays for loading it: it is a ``read_cold`` row, kept out of the others.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import os
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from . import guards, level0, level1, rows, scenes, settings, testwindow
from .settings import Refused

Box = Tuple[int, int, int, int]
LEVEL_ENV = "JARVIS_VISION_OCR_LEVEL"            # ocr_adapter reads it at each recognition
HELPER_LEVEL = "accurate"                        # the Swift helper's only level (apple_ocr._SWIFT_OCR)


@dataclass(frozen=True)
class Case:
    scene: str
    scale: float
    theme: str
    scene_settings: Mapping[str, Any]

    def named(self) -> Dict[str, Any]:
        return {"scale": self.scale, "theme": self.theme}


@dataclass(frozen=True)
class Picture:
    """One step's settled frame (BGRA, as the ring holds it), the texts in it (boxes in ITS
    pixels) and the region that differs from the step before (None for the first)."""
    step: int
    label: str
    pixels: np.ndarray
    texts: Tuple[Tuple[str, Box], ...]
    changed: Optional[Box]


def plan(scene_names: Optional[Sequence[str]], theme: str) -> List[Case]:
    names = list(scene_names or settings.names("read", "scenes"))
    look = testwindow.theme(theme)
    return [Case(name, float(scale), look, settings.scene(name))
            for name in names for scale in settings.numbers("read", "scales")]


# ------------------------------------------------------------------ the pictures of a scene
class Keeper:
    """Keeps the newest frame of each wake of the ring, with when it was captured (the last few)."""

    def __init__(self, reader: Any, most: int) -> None:
        self._reader, self._after = reader, int(reader.counter())
        self.kept: "collections.deque[Tuple[int, np.ndarray]]" = collections.deque(maxlen=most)
        self._fd = int(reader.wake_fd())

    def start(self) -> None:
        asyncio.get_running_loop().add_reader(self._fd, self._woken)

    def stop(self) -> None:
        asyncio.get_running_loop().remove_reader(self._fd)
        self._take()

    def _woken(self) -> None:
        self._reader.ack_wake()
        self._take()

    def _take(self) -> None:
        got = self._reader.read_latest(self._after, False)
        if got is not None:
            frame, info = got
            self._after = int(info["counter"])
            self.kept.append((int(info["capture_ns"]), frame))


def settled(drawn: Sequence[Mapping[str, Any]], kept: Sequence[Tuple[int, np.ndarray]]) -> List[Optional[np.ndarray]]:
    """Per step: the LAST frame captured after it was drawn and before the next step was (the
    picture once it stopped changing); None when the ring kept none."""
    out: List[Optional[np.ndarray]] = []
    for index, step in enumerate(drawn):
        until = drawn[index + 1]["t_ns"] if index + 1 < len(drawn) else None
        frames = [frame for at, frame in kept if at >= step["t_ns"] and (until is None or at < until)]
        out.append(frames[-1] if frames else None)
    return out


def chosen(count: int, most: int) -> List[int]:
    """Which steps are read: the first and the last, and the ones spread evenly between."""
    if count <= most:
        return list(range(count))
    return sorted({round(n * (count - 1) / (most - 1)) for n in range(most)}) if most > 1 else [0]


def scaled_texts(boxes: Sequence[Mapping[str, Any]], factor: float) -> Tuple[Tuple[str, Box], ...]:
    """The window's texts with their boxes in a frame's pixels (*factor*: frame pixels per window pixel)."""
    return tuple((str(b["text"]), (int(b["x"] * factor), int(b["y"] * factor),
                                   int(-(-b["w"] * factor // 1)), int(-(-b["h"] * factor // 1)))) for b in boxes)


def pictures(drawn: Sequence[Mapping[str, Any]], frames: Sequence[Optional[np.ndarray]],
             window_width_px: float, most: int, noise: int = 0) -> List[Picture]:
    """The steps that are read. A step's changed region: where it differs from the step before
    by more than *noise* levels (level1: what the capture source's noise is)."""
    out: List[Picture] = []
    for index in chosen(len(drawn), most):
        frame = frames[index]
        if frame is None:
            continue
        before = frames[index - 1] if index else None
        same_shape = before is not None and before.shape == frame.shape
        changed = level1.diff_box(before, frame, noise) if same_shape else None
        texts = scaled_texts(drawn[index]["boxes"], frame.shape[1] / window_width_px)
        out.append(Picture(int(drawn[index]["drawn"]), str(drawn[index]["label"]), frame, texts, changed))
    return out


# ------------------------------------------------------------------ the regions of a picture
def clamp(box: Box, width: int, height: int) -> Box:
    x, y = max(0, min(box[0], width - 1)), max(0, min(box[1], height - 1))
    return x, y, max(1, min(box[2], width - x)), max(1, min(box[3], height - y))


def union(boxes: Sequence[Box]) -> Box:
    left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
    return left, top, max(b[0] + b[2] for b in boxes) - left, max(b[1] + b[3] for b in boxes) - top


def touches(one: Box, other: Box) -> bool:
    return (one[0] < other[0] + other[2] and other[0] < one[0] + one[2]
            and one[1] < other[1] + other[3] and other[1] < one[1] + one[3])


def regions(picture: Picture, per_pt: float) -> Dict[str, Box]:
    """The whole window; where the picture has a changed region: it, widened to the whole of
    every text it touches, padded; and a crop of the policy's size around the widest text of
    the picture that fits in one (none fits: no crop)."""
    height, width = picture.pixels.shape[:2]
    out: Dict[str, Box] = {"window": (0, 0, width, height)}
    pad = int(settings.number("read", "pad_pt") * per_pt)
    if picture.changed is not None:
        touched = [box for _text, box in picture.texts if touches(box, picture.changed)]
        x, y, w, h = union([picture.changed] + touched)
        out["changed"] = clamp((x - pad, y - pad, w + 2 * pad, h + 2 * pad), width, height)
    crop_w, crop_h = (int(side * per_pt) for side in settings.numbers("read", "crop_pt"))
    fits = [box for _text, box in picture.texts if box[2] + 2 * pad <= crop_w and box[3] + 2 * pad <= crop_h]
    if fits:
        x, y, w, h = max(fits, key=lambda box: box[2])
        out["crop"] = clamp((x - pad, y + h // 2 - crop_h // 2, crop_w, crop_h), width, height)
    return out


def texts_within(texts: Sequence[Tuple[str, Box]], region: Box) -> List[Tuple[str, Box]]:
    """Every text whose box lies wholly inside *region*."""
    left, top, right, bottom = region[0], region[1], region[0] + region[2], region[1] + region[3]
    return [(text, (x, y, w, h)) for text, (x, y, w, h) in texts
            if left <= x and top <= y and x + w <= right and y + h <= bottom]


def words_within(texts: Sequence[Tuple[str, Box]], region: Box) -> List[str]:
    """The words of every text whose box lies wholly inside *region*."""
    return [word for text, _box in texts_within(texts, region) for word in text.split()]


def accuracy(expected: Sequence[str], read: Sequence[str]) -> Dict[str, Any]:
    """Recall and precision of the words read against the words expected (exact words, counted)."""
    hit = sum((collections.Counter(expected) & collections.Counter(read)).values())
    out: Dict[str, Any] = {"words_expected": len(expected), "words_read": len(read)}
    if expected:
        out["word_recall"] = round(hit / len(expected), 4)
    if read:
        out["word_precision"] = round(hit / len(read), 4)
    return out


# ------------------------------------------------------------------ the ways of reading
@contextlib.contextmanager
def recognition_level(name: str) -> Iterator[None]:
    before = os.environ.get(LEVEL_ENV)
    os.environ[LEVEL_ENV] = name
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(LEVEL_ENV, None)
        else:
            os.environ[LEVEL_ENV] = before


def _ms(started: int) -> float:
    return round((time.perf_counter_ns() - started) / 1e6, 3)


def _rgb(bgra: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(bgra[:, :, 2::-1])


def cgimage(bgra: np.ndarray) -> Any:
    """The pixels as a ``CGImage``, as they are (BGRA, 8 bits each): nothing is encoded or converted."""
    import Quartz

    height, width = bgra.shape[:2]
    data = np.ascontiguousarray(bgra).tobytes()
    provider = Quartz.CGDataProviderCreateWithData(None, data, len(data), None)
    info = Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaNoneSkipFirst
    return Quartz.CGImageCreate(width, height, 8, 32, width * 4, Quartz.CGColorSpaceCreateDeviceRGB(), info,
                                provider, None, False, Quartz.kCGRenderingIntentDefault)


def _read_encoded(rgb: np.ndarray, started: int) -> Tuple[str, Dict[str, Any]]:
    """As the live observer reads a frame: encoded as a PNG, then recognised from those bytes."""
    from backend.vision import ghost_observation, ocr_adapter

    png = ghost_observation._encode_png(rgb)
    encoded, started = _ms(started), time.perf_counter_ns()
    text = ocr_adapter.recognize_image_bytes(png)
    return text, {"encode_ms": encoded, "recognize_ms": _ms(started), "encoded_bytes": len(png)}


def read_live(bgra: np.ndarray) -> Tuple[str, Dict[str, Any]]:
    started = time.perf_counter_ns()
    return _read_encoded(_rgb(bgra), started)


def read_handed(rgb: np.ndarray) -> Tuple[str, Dict[str, Any]]:
    """The live way, of a frame as the production pipeline hands it over (RGB already)."""
    return _read_encoded(rgb, time.perf_counter_ns())


def read_memory(bgra: np.ndarray) -> Tuple[str, Dict[str, Any]]:
    from backend.vision import ocr_adapter

    started = time.perf_counter_ns()
    image = cgimage(bgra)
    wrapped, started = _ms(started), time.perf_counter_ns()
    text = ocr_adapter.recognize_cgimage(image)
    return text, {"wrap_ms": wrapped, "recognize_ms": _ms(started)}


async def read_helper(bgra: np.ndarray) -> Tuple[str, Dict[str, Any]]:
    """The Swift helper on a PNG file (private, beside the run's rows, removed at once)."""
    from backend.vision import apple_ocr, ghost_observation

    started = time.perf_counter_ns()
    png = await asyncio.to_thread(ghost_observation._encode_png, _rgb(bgra))
    encoded, started = _ms(started), time.perf_counter_ns()
    handle, path = tempfile.mkstemp(suffix=".png", dir=str(rows.folder()))
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(png)
        written, started = _ms(started), time.perf_counter_ns()
        lines = await apple_ocr.apple_ocr_read_async(path, min_confidence=0.0,
                                                     timeout_s=settings.number("read", "helper_timeout_s"))
    finally:
        os.unlink(path)
    text = "\n".join(str(line.get("text", "")) for line in lines)
    return text, {"encode_ms": encoded, "write_ms": written, "helper_ms": _ms(started), "encoded_bytes": len(png)}


async def compiled_helper() -> None:
    """From here on ``apple_ocr`` uses the compiled helper; :class:`Refused` when it cannot be compiled."""
    from backend.vision.vision_reflex import VisionReflexCompiler

    if not await VisionReflexCompiler.get_instance().ensure_ocr_binary():
        raise Refused("the Swift OCR helper could not be compiled (swiftc): helper_compiled cannot be measured")


WAYS: Dict[str, Callable[[np.ndarray], Any]] = {"live": read_live, "handed": read_handed, "memory": read_memory,
                                                "helper_script": read_helper, "helper_compiled": read_helper}


async def read(way: str, level: str, bgra: np.ndarray) -> Tuple[str, Dict[str, Any]]:
    """One reading: the text, and each stage's time. In-process ways run off the loop, as live."""
    reader = WAYS[way]
    started = time.perf_counter_ns()
    with recognition_level(level):
        if asyncio.iscoroutinefunction(reader):
            text, stages = await reader(bgra)
        else:
            text, stages = await asyncio.to_thread(reader, bgra)
    return text, {**stages, "total_ms": _ms(started)}


def levels_of(way: str) -> List[str]:
    wanted = settings.names("read", "levels")
    return [HELPER_LEVEL] if way.startswith("helper") else wanted


def repeats_of(way: str) -> int:
    return int(settings.number("read", "helper_repeats" if way.startswith("helper") else "repeats"))


# ------------------------------------------------------------------ a case
async def _capture(case: Case, seed: int, target: str,
                   most: Optional[int] = None) -> Tuple[List[Picture], Dict[str, Any]]:
    """The scene played and captured at the case's scale: its pictures (*most* of them: the
    policy's for a reading, unless the caller says), and the frame's size."""
    ext = await level0.extension()
    seconds = float(case.scene_settings["seconds"])
    steps = scenes.build(case.scene, testwindow.layout(), case.scene_settings, seed)
    rate = int(max(settings.numbers("capture", "fps")))
    async with testwindow.TestWindow(steps, seconds=seconds, theme_name=case.theme) as window:
        window_id = int(window.ready["window_id"]) if target == "window" else 0
        stream, reader = await asyncio.to_thread(
            level0._start, ext, window_id, level0.Case(case.scene, rate, False, case.theme, {}), case.scale)
        try:
            keeper = Keeper(reader, int(settings.number("read", "keep_frames")))
            keeper.start()
            drawn = await window.play()
            keeper.stop()
            size = {"ring_pixels": [int(reader.width), int(reader.height)], "window_pixels": window.ready["pixels"]}
        finally:
            await asyncio.to_thread(stream.stop)
    found = pictures(drawn, settled(drawn, list(keeper.kept)), float(window.ready["pixels"][0]),
                     most or int(settings.number("read", "pictures")), int(settings.number("noise_levels")))
    return found, {**size, "per_pt": size["ring_pixels"][0] / testwindow.layout().width_pt, "steps": len(drawn)}


async def _read_rows(run: rows.Run, case: Case, way: str, level: str, picture: Picture, name: str, box: Box,
                     cold: bool) -> None:
    x, y, w, h = box
    pixels = np.ascontiguousarray(picture.pixels[y:y + h, x:x + w])
    expected = words_within(picture.texts, box)
    for n in range(repeats_of(way)):
        text, stages = await read(way, level, pixels)
        encoded = stages.pop("encoded_bytes", None)
        sizes = {"pixels": [w, h], "bytes": int(pixels.nbytes), **({"encoded_bytes": encoded} if encoded else {})}
        run.sample("read_cold" if cold and n == 0 else "read", scenario=case.scene,
                   case={**case.named(), "way": way, "level": level, "region": name},
                   metrics={**stages, **accuracy(expected, text.split())}, sizes=sizes,
                   outcome="ok" if text else "nothing_read", step=picture.step, label=picture.label)


async def _read_way(run: rows.Run, way: str, case: Case, found: Sequence[Picture], per_pt: float, cold: set) -> None:
    wanted = settings.names("read", "regions")
    for level in levels_of(way):
        for picture in found:
            for name, box in regions(picture, per_pt).items():
                if name in wanted:
                    await _read_rows(run, case, way, level, picture, name, box, (way, level) not in cold)
                    cold.add((way, level))


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, target: str, os_reader: Any) -> None:
    """Every scene captured at every scale first, then read one WAY at a time over all of them:
    the helper is compiled once, after every interpreted reading of the run is done. Before each
    capture and each way: the run must still be alone."""
    from . import observe

    captured = []
    for case in cases:
        guards.check_ready(os_reader)
        observe.mark(f"capture.{case.scene}.x{case.scale:g}")
        found, size = await _capture(case, seed, target)
        run.sample("pictures", scenario=case.scene, case=case.named(), sizes=size,
                   metrics={"pictures": len(found), "steps": size["steps"]}, outcome="ok" if found else "no_picture")
        captured.append((case, found, size["per_pt"]))
    cold: set = set()
    for way in settings.names("read", "ways"):
        guards.check_ready(os_reader)
        observe.mark(f"read.{way}")
        if way == "helper_compiled":
            await compiled_helper()
        for case, found, per_pt in captured:
            await _read_way(run, way, case, found, per_pt, cold)


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{"scene": case.scene, **case.named(), "seconds": case.scene_settings.get("seconds")} for case in cases]


__all__ = ["Case", "Keeper", "Picture", "accuracy", "chosen", "describe", "pictures", "plan", "read", "regions",
           "run_cases", "scaled_texts", "settled", "texts_within", "words_within"]
