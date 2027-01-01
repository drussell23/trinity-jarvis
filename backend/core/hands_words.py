"""hands_words -- whether the words of an app's window may go to the model that plans its next step.

The hands (``app_hands``) read a window's controls on this Mac and have a model choose what to do
with them. Operator rule W2(a) holds for those words as for pictures: only an app confirmed clean
(``sending_rule.words_verdict``) has them sent. A browser is not: which page it shows is not proved,
and no reading of a page's address is trusted alone (operator, 2026-12-29).

One exception, for one command: an app that addresses people from Contacts, while this command
carries a message the user approved for it. Sending that message is reading that window.

What stays possible in any app, for no model is asked: pressing the one control whose whole name
was given (:func:`named`).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Mapping, Optional

from backend.core.egress_verdict import CLEAN, Verdict, unknown

logger = logging.getLogger(__name__)


def _for_a_message(app: str) -> bool:
    """Whether this command may send a message in *app*, which reaches people from Contacts."""
    from backend.core import outbound_message, recipient_resolution
    from backend.core.action_contract import names_match
    return recipient_resolution.addresses_contacts(app) and any(
        not message.app or names_match(message.app, app) for message in outbound_message.allowed())


async def verdict(app: str, pid: Any) -> Verdict:
    """Whether the words of *app*'s windows may leave this Mac now. Never raises: not known is said."""
    if not isinstance(pid, int):
        return unknown("app_unnamed")
    try:
        from backend.vision import window_facts
        said = (await asyncio.to_thread(window_facts.words_verdicts, frozenset({pid})))[pid]
        return CLEAN if said != CLEAN and _for_a_message(app) else said
    except Exception as exc:  # noqa: BLE001 -- not known: they stay
        logger.warning("[HandsWords] an app's words stay on this Mac: %s", type(exc).__name__)
        return unknown("app_unread")


def _plain(name: Any) -> str:
    return " ".join(str(name or "").split()).casefold()


def named(view: Mapping[str, Any], name: str) -> Optional[Dict[str, Any]]:
    """The ONE enabled, pressable control of *view* whose whole name is *name*. None when there is
    none, or several: nothing is pressed on a guess."""
    wanted = _plain(name)
    found = [e for e in view.get("elements") or () if wanted and _plain(e.get("label")) == wanted
             and "press" in (e.get("can") or ()) and e.get("enabled") is not False]
    return dict(found[0]) if len(found) == 1 else None


__all__ = ["named", "verdict"]
