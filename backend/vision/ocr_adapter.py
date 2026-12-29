"""macOS Vision framework OCR adapter.

Offloads text recognition to Apple's native Vision API, which runs
hardware-accelerated on the Apple Neural Engine (M-series) or Metal
(Intel). Zero third-party runtime dependencies — uses PyObjC which is
already a transitive requirement via the Quartz bindings the vision
code uses.

Its production caller is the ghost-display observer
(``backend.vision.ghost_observation._ocr`` -> :func:`recognize_image_bytes`),
which runs it off the event loop (``call_off_loop``) on a window the
screen gate (``frame_gate``) has already passed, and redacts the text
it returns. :func:`recognize_text` (a file path) has no production
caller. The VisionSensor this module was written for was retired on
2026-11-29.

Recognition level: Accurate by default (about 700 ms a frame warm on
Apple Silicon, against about 100 ms for Fast; the first call pays a
one-time framework-initialization cost). ``JARVIS_VISION_OCR_LEVEL=fast``
selects Fast.

**Authority invariant**: this module is a pure function surface. It
takes an encoded picture (bytes, or a file path), returns a string. No
side effects, no state mutation, no INFO-level logging. Its caller owns
the gate, the redaction and what is kept.

**Fail-closed contract**: returns ``""`` on any failure path (missing
file, unreadable image, Vision framework absent, Vision request error,
any exception). The observer treats empty OCR output as a look that
read nothing.

Install requirement: ``pyobjc-framework-Vision`` (pulled by
``pyobjc-framework-CoreML`` as transitive). If missing, the adapter
returns empty strings.
"""
from __future__ import annotations

import importlib
import logging
import os
from typing import Any, Dict, Optional, Set, Tuple

logger = logging.getLogger("Ouroboros.OCRAdapter")

# Lazy-loaded framework handles. Cached after first successful load so
# every subsequent call is a dict lookup, not a module-system walk.
_VISION_AVAILABLE: Optional[bool] = None
_vision_modules: Dict[str, Any] = {}


#: The PyObjC names the recogniser uses, by the framework each comes from.
_NAMES: Dict[str, Tuple[str, ...]] = {
    "Foundation": ("NSURL", "NSData", "NSDictionary"),
    "Quartz": ("CGImageSourceCreateWithData", "CGImageSourceCreateWithURL", "CGImageSourceCreateImageAtIndex"),
    "Vision": ("VNImageRequestHandler", "VNRecognizeTextRequest", "VNRequestTextRecognitionLevelFast",
               "VNRequestTextRecognitionLevelAccurate"),
}
#: The failures already said as a warning: (where, the exception's type).
_reported: Set[Tuple[str, str]] = set()


def _bindings() -> Dict[str, Any]:
    """Every name in ``_NAMES``, from its framework (ImportError where one is not installed)."""
    return {name: getattr(importlib.import_module(framework), name)
            for framework, names in _NAMES.items() for name in names}


def _load_vision_framework() -> bool:
    """Import and cache the PyObjC Vision / Quartz / Foundation bindings.

    Returns ``True`` on success, ``False`` where a framework or one of its names is missing
    (not installed, running on Linux, etc.). First-call side effect populates
    ``_vision_modules``; subsequent calls short-circuit.
    """
    global _VISION_AVAILABLE
    if _VISION_AVAILABLE is not None:
        return _VISION_AVAILABLE
    try:
        _vision_modules.update(_bindings())
        _VISION_AVAILABLE = True
    except (ImportError, AttributeError) as exc:
        logger.debug("[OCRAdapter] macOS Vision framework unavailable "
                     "(install pyobjc-framework-Vision): %s", exc)
        _VISION_AVAILABLE = False
    return _VISION_AVAILABLE


def _failed(where: str, exc: BaseException) -> str:
    """Say that *where* failed, and answer with no text (this layer never raises).

    The first failure of each kind is a warning and the same kind again is a debug line. Every
    failure used to be a debug line, so a recogniser that failed on every picture -- and so read
    nothing at all -- said nothing anyone saw (found 2026-12-28)."""
    kind = (where, type(exc).__name__)
    level = logging.DEBUG if kind in _reported else logging.WARNING
    _reported.add(kind)
    logger.log(level, "[OCRAdapter] %s failed: %s: %s", where, type(exc).__name__, exc)
    return ""


def recognize_text(frame_path: str) -> str:
    """Run macOS Vision OCR on ``frame_path``. Return recognized text.

    Empty string on any failure path. Never raises — the VisionSensor
    treats ``ocr_fn`` as a pure ``Callable[[str], str]`` and wraps its
    own exception handler, but we fail closed at this layer too so
    Vision-framework oddities (entitlement prompts, resource exhaustion,
    malformed JPEGs) don't propagate up as scan-loop exceptions.

    Text output is line-joined from all ``VNRecognizedTextObservation``
    instances in top-to-bottom source order, taking the top candidate
    for each observation. Language correction is disabled — matches the
    Tier 1 regex pattern set (``traceback`` / ``panic`` / ``segfault`` /
    ``modal-error`` / ``linter-red``) which needs raw verbatim text,
    not autocorrected English.
    """
    if not os.path.exists(frame_path):
        return ""
    if not _load_vision_framework():
        return ""
    try:
        source = _vision_modules["CGImageSourceCreateWithURL"](_vision_modules["NSURL"].fileURLWithPath_(frame_path), None)
    except Exception as exc:  # noqa: BLE001
        return _failed("opening the picture's file", exc)
    return _recognize_source(source)


def recognize_image_bytes(data: bytes) -> str:
    """The same OCR as :func:`recognize_text`, on an encoded picture held in
    memory (PNG or JPEG bytes): nothing is written to disk to read it. Empty
    string on any failure path; never raises."""
    if not data or not _load_vision_framework():
        return ""
    try:
        blob = _vision_modules["NSData"].dataWithBytes_length_(bytes(data), len(data))
        source = _vision_modules["CGImageSourceCreateWithData"](blob, None)
    except Exception as exc:  # noqa: BLE001
        return _failed("opening the picture's bytes", exc)
    return _recognize_source(source)


def _recognize_source(source: object) -> str:
    """OCR of an image source's first picture: the one recognizer both entry points share."""
    try:
        if source is None:
            return ""
        image = _vision_modules["CGImageSourceCreateImageAtIndex"](source, 0, None)
    except Exception as exc:  # noqa: BLE001
        return _failed("decoding the picture", exc)
    return recognize_cgimage(image)


def _text_request() -> Any:
    """A text request at the level asked for. Accurate by default (~700ms/frame warm) against
    Fast (~100ms/frame): Accurate is required for sparse-text screens (a traceback in the
    top-left of an otherwise-black terminal window) -- empirically Fast silently drops such
    regions. The caller runs OCR off the event loop, so the extra latency never blocks it
    (§3 Disciplined Concurrency). ``JARVIS_VISION_OCR_LEVEL=fast`` selects Fast."""
    mods = _vision_modules
    request = mods["VNRecognizeTextRequest"].alloc().init()
    fast = os.environ.get("JARVIS_VISION_OCR_LEVEL", "accurate").strip().lower() == "fast"
    request.setRecognitionLevel_(mods["VNRequestTextRecognitionLevelFast" if fast
                                      else "VNRequestTextRecognitionLevelAccurate"])
    request.setUsesLanguageCorrection_(False)
    return request


def recognize_cgimage(image: object) -> str:
    """The same OCR on a picture that is already decoded (a ``CGImage``): what a reader of
    pixels held in memory hands over, with no encoding in between. Empty string on any
    failure path; never raises."""
    if image is None or not _load_vision_framework():
        return ""
    try:
        request = _text_request()
        # The options are the framework's own empty dictionary, never a Python dict: on macOS
        # 27.3.1 with PyObjC 12.2.1 a Python dict here makes every request raise "key does not
        # exist" (measured 2026-12-28), and the header does not allow nil.
        options = _vision_modules["NSDictionary"].dictionary()
        handler = _vision_modules["VNImageRequestHandler"].alloc().initWithCGImage_options_(image, options)
        # (performRequests_error_ returns (bool, NSError) in some PyObjC versions and a bool
        # in others: its results are read from the request either way.)
        handler.performRequests_error_([request], None)
        lines = []
        for observation in request.results() or []:
            candidates = observation.topCandidates_(1)
            text = candidates[0].string() if candidates and len(candidates) > 0 else None
            if text:
                lines.append(str(text))
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001
        return _failed("recognition", exc)
