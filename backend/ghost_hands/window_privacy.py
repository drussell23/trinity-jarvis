"""window_privacy -- what windows show that decides whether a picture of them may leave this Mac.

Two facts of each, read through Accessibility in the hands' worker: the address of every page in
it, and a verdict on password fields (``egress_verdict``). Only an element's kind, a page's address
and its children are asked for: never a title, a label, a value or a text. Nothing is set on any app.

"No password field" is said only of a window read whole. Cut short, an element that did not answer,
or content the app keeps back, is unknown, and says which. Two kinds of app keep it back: one that
builds its pages only for a client that sets ``AXManualAccessibility`` (the operator's lock is that
it is never set here), and a browser that shows no page at all (Chrome, live 2026-12-29).

Some windows have no accessibility window of their own: in full screen macOS draws an app's toolbar
in one the app does not list. What is in it cannot be told, and that is said.

Apps are read side by side, one thread each, so a slow one costs its own windows only.
"""
from __future__ import annotations

import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Deque, Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.core.egress_verdict import CLEAN, sensitive, to_wire, unknown

#: ``(answered, value)`` for one attribute of one element; an attribute it does not have: (True, None).
Ask = Callable[[Any, str], Tuple[bool, Any]]
#: Told each element read: it, its role, the page it is in (None: in none) and its place in the window.
Hear = Callable[[Any, Any, Optional[int], Tuple[int, ...]], None]

SECURE = "AXSecureTextField"
PAGE = "AXWebArea"
#: The error codes that mean "it has no such attribute" or "no value": answers, not failures.
_NONE = (-25205, -25212)


def asker() -> Ask:
    import ApplicationServices as AS

    def ask(element: Any, name: str) -> Tuple[bool, Any]:
        err, value = AS.AXUIElementCopyAttributeValue(element, name, None)
        return (True, value) if not err else (err in _NONE, None)
    return ask


def _inside(element: Any, ask: Ask) -> Tuple[bool, List[Any]]:
    """What is in *element*: a list's rows that show, where it says which, else its children."""
    for name in ("AXVisibleRows", "AXChildren"):
        answered, found = ask(element, name)
        if not answered:
            return False, []
        if found is not None:
            return True, list(found)
    return True, []


def _address(page: Any, ask: Ask) -> Optional[str]:
    _answered, url = ask(page, "AXURL")
    try:
        return str(url.absoluteString())
    except Exception:  # noqa: BLE001 -- none, or not an address
        return None


def read(window: Any, ask: Ask, *, holds_back: bool, max_elements: int, ends: float,
         clock: Callable[[], float] = time.monotonic, hear: Optional[Hear] = None) -> Dict[str, Any]:
    """``{"pages": [address or None, ...], "fields": Verdict}`` for *window*, until *ends*. *hear* is
    told each element, its role, which of the pages it is in and where in the window it stands."""
    pages: List[Optional[str]] = []
    queue: Deque[Tuple[Any, Optional[int], Tuple[int, ...]]] = deque([(window, None, ())])
    seen, doubt = 0, ""
    while queue:
        if seen >= max_elements or clock() >= ends:
            doubt = "read_cut_short"
            break
        (element, page, path), seen = queue.popleft(), seen + 1
        _said, role = ask(element, "AXRole")          # not answered: None, as for one without a role
        said_kind, kind = ask(element, "AXSubrole")
        if kind == SECURE:
            return {"pages": pages, "fields": sensitive("password_field")}
        if role == PAGE:
            page, _ = len(pages), pages.append(_address(element, ask))
        if hear is not None:
            hear(element, role, page, path)
        said_inside, inside = _inside(element, ask)
        doubt = doubt if role is not None and said_kind and said_inside else "element_silent"
        queue.extend((one, page, (*path, at)) for at, one in enumerate(inside))
    if not doubt and holds_back and not pages:
        doubt = "page_kept_back"
    return {"pages": pages, "fields": unknown(doubt) if doubt else CLEAN}


def _of_app(pid: int, wanted: Sequence[Mapping[str, Any]], max_elements: int, budget_s: float) -> List[Dict[str, Any]]:
    """:func:`read` for windows of one app, by the window server's ids, all within *budget_s*."""
    import ApplicationServices as AS

    from backend.ghost_hands.ax_windows import window_by_id

    ends, app = time.monotonic() + budget_s, AS.AXUIElementCreateApplication(pid)
    err, settable = AS.AXUIElementIsAttributeSettable(app, "AXManualAccessibility", None)
    builds_on_request = bool(settable) or err not in (0, *_NONE)
    found = []
    for one in wanted:
        window = window_by_id(pid, one["window_id"], strict=True)
        found.append({"pages": [], "fields": unknown("no_accessibility_window")} if window is None else
                     read(window, asker(), holds_back=builds_on_request or one["browser"] is not False,
                          max_elements=max_elements, ends=ends))
    return found


def _said(one: Mapping[str, Any], found: Mapping[str, Any]) -> Dict[str, Any]:
    return {"window_id": one["window_id"], "pages": found["pages"], "fields": to_wire(found["fields"])}


def of(wanted: Sequence[Mapping[str, Any]], *, max_elements: int, app_budget_s: float, side_by_side: int
       ) -> List[Dict[str, Any]]:
    """What each of *wanted* (``{"pid", "window_id", "browser"}``) shows, in no particular order, as
    it is sent to the kernel. An app that cannot be read costs its own windows only."""
    by_app: Dict[int, List[Mapping[str, Any]]] = {}
    for one in wanted:
        by_app.setdefault(int(one["pid"]), []).append(one)
    if not by_app:
        return []
    out: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(side_by_side, len(by_app)), thread_name_prefix="window-privacy") as pool:
        asked = {pool.submit(_of_app, pid, ones, max_elements, app_budget_s): ones for pid, ones in by_app.items()}
        for job, ones in asked.items():
            try:
                answers = job.result()
            except Exception:  # noqa: BLE001 -- said of its windows: they stay home
                answers = [{"pages": [], "fields": unknown("app_unreadable")}] * len(ones)
            out.extend(_said(one, found) for one, found in zip(ones, answers))
    return out


__all__ = ["Ask", "asker", "of", "read"]
