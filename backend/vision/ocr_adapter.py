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

import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger("Ouroboros.OCRAdapter")

# Lazy-loaded framework handles. Cached after first successful load so
# every subsequent call is a dict lookup, not a module-system walk.
_VISION_AVAILABLE: Optional[bool] = None
_vision_modules: Dict[str, Any] = {}


def _load_vision_framework() -> bool:
    """Import and cache the PyObjC Vision / Quartz / Foundation bindings.

    Returns ``True`` on success, ``False`` on any ImportError (framework
    not installed, running on Linux, etc.). First-call side effect
    populates ``_vision_modules``; subsequent calls short-circuit.
    """
    global _VISION_AVAILABLE
    if _VISION_AVAILABLE is not None:
        return _VISION_AVAILABLE
    try:
        from Foundation import NSURL, NSData
        from Quartz import (
            CGImageSourceCreateWithData,
            CGImageSourceCreateWithURL,
            CGImageSourceCreateImageAtIndex,
        )
        from Vision import (
            VNImageRequestHandler,
            VNRecognizeTextRequest,
            VNRequestTextRecognitionLevelFast,
            VNRequestTextRecognitionLevelAccurate,
        )
        _vision_modules.update({
            "NSURL": NSURL,
            "NSData": NSData,
            "CGImageSourceCreateWithData": CGImageSourceCreateWithData,
            "CGImageSourceCreateWithURL": CGImageSourceCreateWithURL,
            "CGImageSourceCreateImageAtIndex": CGImageSourceCreateImageAtIndex,
            "VNImageRequestHandler": VNImageRequestHandler,
            "VNRecognizeTextRequest": VNRecognizeTextRequest,
            "VNRequestTextRecognitionLevelFast": VNRequestTextRecognitionLevelFast,
            "VNRequestTextRecognitionLevelAccurate": VNRequestTextRecognitionLevelAccurate,
        })
        _VISION_AVAILABLE = True
    except ImportError as exc:
        logger.debug(
            "[OCRAdapter] macOS Vision framework unavailable "
            "(install pyobjc-framework-Vision): %s",
            exc,
        )
        _VISION_AVAILABLE = False
    return _VISION_AVAILABLE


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
        logger.debug("[OCRAdapter] recognize_text failed on %s: %s", frame_path, exc)
        return ""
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
        logger.debug("[OCRAdapter] recognize_image_bytes failed: %s", exc)
        return ""
    return _recognize_source(source)


def _recognize_source(source: object) -> str:
    """OCR of an image source's first picture: the one recognizer both entry points share."""
    mods = _vision_modules
    try:
        if source is None:
            return ""
        image = mods["CGImageSourceCreateImageAtIndex"](source, 0, None)
        if image is None:
            return ""

        request = mods["VNRecognizeTextRequest"].alloc().init()
        # Recognition level: Accurate by default (~700ms/frame warm) vs Fast
        # (~100ms/frame). Accurate is required for sparse-text screens
        # (e.g., a traceback in the top-left of an otherwise-black terminal
        # window) — empirically Fast mode silently drops such regions. The
        # caller runs OCR off the event loop, so the extra latency never
        # blocks it (§3 Disciplined Concurrency).
        # Env tunable for offline/batch use cases: JARVIS_VISION_OCR_LEVEL=fast
        _level_name = os.environ.get("JARVIS_VISION_OCR_LEVEL", "accurate").strip().lower()
        _level_key = (
            "VNRequestTextRecognitionLevelFast"
            if _level_name == "fast"
            else "VNRequestTextRecognitionLevelAccurate"
        )
        request.setRecognitionLevel_(mods[_level_key])
        request.setUsesLanguageCorrection_(False)

        handler = mods["VNImageRequestHandler"].alloc().initWithCGImage_options_(
            image, {},
        )
        # performRequests_error_ may return (bool, NSError) tuple in
        # some PyObjC versions and bool-only in others. Wrap so both
        # shapes are tolerated.
        try:
            handler.performRequests_error_([request], None)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[OCRAdapter] performRequests raised: %s", exc)
            return ""

        results = request.results() or []
        lines = []
        for observation in results:
            candidates = observation.topCandidates_(1)
            if candidates and len(candidates) > 0:
                text = candidates[0].string()
                if text:
                    lines.append(str(text))
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[OCRAdapter] recognition failed: %s", exc)
        return ""
