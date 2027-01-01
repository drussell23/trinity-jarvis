"""Bounding text without breaking it.

A tool result handed to the cockpit was sliced at a character budget, so its
last line ended mid-word (``functio``), every count a summary derived from it
(``12 symbols``) counted the slice rather than the result, and ``/expand``
could only ever restore the slice. A bound belongs at a LINE boundary, and it
must say what it left out.

One function, used wherever a result is bounded for display or parking.
NEVER raises.
"""
from __future__ import annotations

import os
import re
from typing import Tuple

_ENV_BODY_MAX = "JARVIS_TOOL_RENDER_BODY_MAX_CHARS"
_DEFAULT_BODY_MAX = 65536


def body_max_chars() -> int:
    """How much of one tool result the cockpit keeps (display + /expand)."""
    try:
        value = int(os.environ.get(_ENV_BODY_MAX, "") or _DEFAULT_BODY_MAX)
    except ValueError:
        return _DEFAULT_BODY_MAX
    return value if value > 0 else _DEFAULT_BODY_MAX


def clip_lines(text: str, max_chars: int) -> Tuple[str, int]:
    """``(bounded, omitted_chars)``: *text* cut at the last line boundary
    that fits, plus one marker line naming what was left out. A single line
    longer than the budget is cut at its last word boundary instead. Text
    that fits is returned unchanged with ``0``."""
    try:
        text = text or ""
        if max_chars <= 0 or len(text) <= max_chars:
            return text, 0
        head = text[:max_chars]
        cut = head.rfind("\n")
        if cut <= 0:
            space = head.rfind(" ")
            cut = space if space > max_chars // 2 else max_chars
        kept = text[:cut].rstrip("\n")
        omitted = len(text) - len(kept)
        lines_left = text[cut:].count("\n")
        what = f"{lines_left} more line{'s' if lines_left != 1 else ''}" if lines_left else "more"
        return f"{kept}\n… {what} ({omitted:,} chars) not kept", omitted
    except Exception:  # noqa: BLE001
        return (text or "")[: max(0, max_chars)], 0


#: The marker :func:`clip_lines` appends, as a pattern, so a renderer can tell
#: it from content. A diff renderer that could not numbered it as code.
CLIP_MARKER_RE = re.compile(r"^… (?:\d+ more lines?|more) \([\d,]+ chars\) not kept$")


def is_clip_marker(line: str) -> bool:
    """Whether *line* is the marker :func:`clip_lines` wrote. NEVER raises."""
    try:
        return bool(CLIP_MARKER_RE.match(str(line).strip()))
    except Exception:  # noqa: BLE001
        return False


def clip_words(text: object, limit: int) -> str:
    """Prose cut to ``limit`` at a WORD boundary with the theme's ellipsis.
    A cut mid-word ("graduati...") reads as a defect; a cut at a word with a
    real ellipsis reads as a summary (OV_DESIGN_LANGUAGE §3). Whitespace is
    collapsed either way. NEVER raises."""
    try:
        s = " ".join(str(text or "").split())
        if limit <= 0 or len(s) <= limit:
            return s
        try:
            from backend.core.ouroboros.ui.theme import mark
            ell = mark("ellipsis") or "..."
        except Exception:  # noqa: BLE001
            ell = "..."
        room = max(1, limit - len(ell))
        cut = s[:room]
        space = cut.rfind(" ")
        if space >= room // 2:
            cut = cut[:space]
        return cut.rstrip(" ,;:.") + ell
    except Exception:  # noqa: BLE001
        return str(text or "")[: max(0, limit)]


#: Build and packing marks at the end of a model id: they say how it was packed, not which model it is.
_BUILD_MARK = re.compile(r"-(?:(?:nv)?fp\d+|dottxt|instruct)$", re.IGNORECASE)


def trim_model_id(model: object) -> str:
    """A model id as a person reads it: ``Qwen/Qwen3.5-397B-A17B-FP8-dottxt``
    -> ``Qwen3.5-397B-A17B``. Purely subtractive, never a table of names."""
    text = str(model or "").strip().rsplit("/", 1)[-1]
    while _BUILD_MARK.search(text):
        text = _BUILD_MARK.sub("", text)
    return text


__all__ = ["trim_model_id", "CLIP_MARKER_RE", "body_max_chars", "clip_lines", "clip_words", "is_clip_marker"]
