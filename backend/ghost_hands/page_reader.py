"""page_reader -- the text of the page one browser window shows, and proof of which page it was.

The window is marked, read, and marked again (:func:`mark`: which window, the address and title it
shows, whether the keyboard is in secure entry, whether the screen is locked). A browser says a new
tab's address a moment AFTER it shows the tab, so the second mark waits ``settle_ms`` once the
reading is over: a tab changed during the reading has then said so. Equal marks mean one page.

The text comes frame by frame, each with the frame's own address: what an embedded frame says is
not the page's. What stands in the window but in no page (the tab strip, with the titles of the
user's other tabs) is not given, nor is what is typed into a field. Read-only: nothing is set on
any app. Whether any of it may leave the Mac is not decided here (``backend.core.page_words``).
"""
from __future__ import annotations

import hashlib
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from backend.core.egress_verdict import to_wire
from backend.ghost_hands import window_privacy

TEXT = "AXStaticText"


def mark(window: Any, window_id: Optional[int], ask: window_privacy.Ask, secure_input: Any) -> Dict[str, Any]:
    """What must be the same before and after. The title only as a digest: it is the page's words."""
    _said, address = ask(window, "AXDocument")
    _said, title = ask(window, "AXTitle")
    return {"window_id": window_id, "document": str(address) if address else None,
            "title": None if title is None else hashlib.sha256(str(title).encode("utf-8", "replace")).hexdigest(),
            "secure_input": secure_input.enabled, "locked": secure_input.screen_locked}


def _text(found: List[Tuple[Tuple[int, ...], int, str]], pages: List[Optional[str]], max_chars: int
          ) -> List[Dict[str, Any]]:
    """The text of each page in the order it is read, at most *max_chars* in all."""
    out: List[Dict[str, Any]] = [{"address": address, "text": []} for address in pages]
    left = max_chars
    for _path, page, words in sorted(found):
        if left <= 0:
            break
        out[page]["text"].append(words[:left])
        left -= len(words)
    return out


def read(window: Any, window_id: Optional[int], ask: window_privacy.Ask, secure_input: Callable[[], Any], *,
         max_elements: int, budget_s: float, settle_ms: float, max_chars: int,
         clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
    """``{"before", "after", "elapsed_ms", "fields", "pages": [{"address", "text"}, ...]}``."""
    found: List[Tuple[Tuple[int, ...], int, str]] = []

    def hear(element: Any, role: Any, page: Optional[int], path: Tuple[int, ...]) -> None:
        if role == TEXT and page is not None:
            words = str(ask(element, "AXValue")[1] or "").strip()
            if words:
                found.append((path, page, words))
    began = clock()
    before = mark(window, window_id, ask, secure_input())
    seen = window_privacy.read(window, ask, holds_back=True, max_elements=max_elements, ends=began + budget_s,
                               clock=clock, hear=hear)
    sleep(settle_ms / 1000.0)
    after = mark(window, window_id, ask, secure_input())
    return {"before": before, "after": after, "elapsed_ms": (clock() - began) * 1000.0,
            "fields": to_wire(seen["fields"]), "pages": _text(found, seen["pages"], max_chars)}


def of(pid: int, limits: Mapping[str, Any], window_id: Optional[int] = None) -> Dict[str, Any]:
    """:func:`read` for the window *window_id* of the app *pid* (none given: the one a person works in)."""
    from backend.core import secure_input
    from backend.ghost_hands.ax_windows import describe_window, window_by_id
    window = window_by_id(pid, window_id, strict=window_id is not None)
    if window is None:
        return {"ok": False, "error": "it has no such window"}
    known = describe_window(pid, window).get("window_id")
    return {"ok": True, **read(window, known, window_privacy.asker(), secure_input.read, **limits)}


__all__ = ["mark", "of", "read"]
