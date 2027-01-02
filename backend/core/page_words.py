"""page_words -- the words of the page the user gave leave to read, sealed, or why they stay here.

One read of one browser window (``ghost_hands.page_reader``), judged on this Mac before any word of
it may be sent. It is refused whole unless the browser is confirmed clean (``sending_rule``), the
window was the same page before and after within ``max_bracket_ms``, the keyboard was not in secure
entry, the screen was not locked, no password field was seen anywhere in the window, and the page is
one the command's permission covers (``site_permission``) and the protected list does not name.

A frame inside the page is judged by its own address: one of another site is left out. What is let
through is ``ScreenText``: untrusted, never obeyed, never remembered; no word of it can give a
permission or answer a confirmation. No picture is taken.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, List, Mapping, Optional, Tuple

from backend.core import site_origin, site_permission
from backend.core.egress_verdict import CLEAN, Verdict, from_wire, unknown
from backend.core.screen_text import Egress, ScreenText

logger = logging.getLogger(__name__)


def _known(mark: Any) -> bool:
    return isinstance(mark, Mapping) and all(mark.get(k) is not None for k in ("window_id", "document", "title"))


def same_page(said: Mapping[str, Any], max_bracket_ms: float) -> Verdict:
    """Whether one unlocked page, and nothing typed in secret, stood there for the whole reading."""
    before, after, took = said.get("before"), said.get("after"), said.get("elapsed_ms")
    if not _known(before) or before != after:
        return unknown("page_changed")
    if before["locked"] is not False:
        return unknown("screen_locked")
    if before["secure_input"] is not False:
        return unknown("secure_input")
    return CLEAN if isinstance(took, (int, float)) and 0 <= took <= max_bracket_ms else unknown("read_took_too_long")


def _browser(pid: int) -> Tuple[Any, Any, Verdict]:
    """The app, the rule, and whether it is a browser confirmed clean. Blocking."""
    from backend.vision import sending_rule, window_facts
    rule = sending_rule.rule()
    app = window_facts.this_mac().apps(frozenset({pid}))[pid]
    said = sending_rule.app_verdict(app, rule)
    return app, rule, said if said != CLEAN or app.kind is sending_rule.Kind.BROWSER else unknown("not_a_browser")


def _text(said: Mapping[str, Any], app: Any, rule: Any) -> List[str]:
    """The lines of the page and of its frames that are the permitted site's."""
    from backend.vision import sending_rule
    lines: List[str] = []
    for page in said["pages"]:
        address = page["address"]
        if site_permission.covers(address) == CLEAN and sending_rule.page_verdict(app, [address], rule) == CLEAN:
            lines.extend(page["text"])
    return lines


def judged(said: Mapping[str, Any], app_pid: int, app: Any, rule: Any, max_bracket_ms: float
           ) -> Tuple[Verdict, Optional[ScreenText]]:
    """What one reading comes to: CLEAN and its words, or why they stay and None."""
    from backend.vision import sending_rule
    if said.get("ok") is not True:
        return unknown("page_unread"), None
    fields = from_wire(said.get("fields"), unread="fields_unread")
    for one in (same_page(said, max_bracket_ms), fields):
        if one != CLEAN:
            return one, None
    pages = said["pages"]
    shown = [said["before"]["document"], pages[0]["address"] if pages else None]
    for one in (sending_rule.page_verdict(app, shown, rule), site_permission.covers(shown[1]),
                site_permission.bound(app_pid, said["before"]["window_id"]), site_permission.verdict(shown[0])):
        if one != CLEAN:
            return one, None
    lines = _text(said, app, rule)
    return (CLEAN, ScreenText("\n".join(lines), Egress.MAY_SEND)) if lines else (unknown("page_has_no_words"), None)


async def read(pid: int, *, window_id: Optional[int] = None, worker: Any = None) -> Tuple[Verdict, Optional[ScreenText]]:
    """The words of the page the browser *pid* shows, for the command in this context. Never raises:
    what is not known is said, and nothing is read without a permission."""
    if not site_permission.held():
        return unknown("no_site_permission"), None
    try:
        app, rule, by_app = await asyncio.to_thread(_browser, pid)
        if by_app != CLEAN:
            return by_app, None
        given = await asyncio.to_thread(site_origin.declared)
        if worker is None:
            from backend.ghost_hands.silent_actuator import SilentActuator
            worker = SilentActuator.get_instance()
        said = await worker.request({"cmd": "page_read", "pid": pid, "window_id": window_id,
                                     "limits": dict(given["page_read"])})
        return judged(said, pid, app, rule, float(given["max_bracket_ms"]))
    except Exception as exc:  # noqa: BLE001 -- not known: the words stay. Never the exception's text
        logger.warning("[PageWords] a page stays on this Mac: %s", type(exc).__name__)
        return unknown("page_unread"), None


__all__ = ["judged", "read", "same_page"]
