"""
command_answer - the words a command is answered with, once the Mind has
decided it is answered from knowledge (``IntentClassifier.classify_async``:
QUERY), or no route acted on it.

The Mind's one classification decides what a command does; nothing here
classifies it again. An answer only says something: it never dispatches an
action, so a second model's guess at intent can no longer act beside the Mind
(the answerer it replaces -- ``jarvis_prime_client.classify_and_complete`` --
labelled every answer, and its label was dispatched).

Which brains answer, and in what order, is the policy's
(``brain_selection_policy.yaml`` ``command_answer.lanes``), tried in turn until
one answers:

    prime_router  J-Prime when its endpoint answers (the MindGatewayPort seam),
                  else the Claude job the router holds through the paid-call
                  seam (``voice_brain_lane.claude_request``)
    doubleword    the fast voice brain's lane (``voice_brain_lane.complete``):
                  its own paid-lane decision, breaker and budget

What the user is doing (focused app, screen, speaker, the last turns) travels
in the system turn as grounding; the user turn is the user's words alone.
Missing or malformed policy: no lane is tried, and the reason is logged.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

SECTION = "command_answer"
#: Who asked, in the DoubleWord lane's ledger and breaker accounts.
CALLER_ID = "command_answer"
#: Turns of conversation carried in the grounding, newest last.
_HISTORY_TURNS = 3


@dataclass(frozen=True)
class Answer:
    """What a lane answered: the words, and which brain said them. When no
    lane answered, ``answered`` is False and ``text`` tells the user why."""

    text: str
    source: str
    answered: bool = True


class PolicyUnreadable(ValueError):
    """The ``command_answer`` section cannot be used as written."""


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------

def policy() -> Tuple[Tuple[str, ...], int]:
    """``(lanes, max_tokens)`` as the policy names them. Raises
    :class:`PolicyUnreadable` when the section is missing or malformed."""
    from backend.core import policy_file

    try:
        raw = policy_file.section(SECTION)
    except Exception as exc:  # noqa: BLE001 -- unreadable file: said by the caller
        raise PolicyUnreadable(f"{SECTION}: policy unreadable ({exc})") from None
    lanes = raw.get("lanes") if isinstance(raw, dict) else None
    if not isinstance(lanes, list) or not lanes or any(lane not in LANES for lane in lanes):
        raise PolicyUnreadable(f"{SECTION}.lanes lists one or more of {', '.join(sorted(LANES))}")
    max_tokens = raw.get("max_tokens")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
        raise PolicyUnreadable(f"{SECTION}.max_tokens is a whole number above 0")
    return tuple(lanes), max_tokens


# ---------------------------------------------------------------------------
# Grounding
# ---------------------------------------------------------------------------

def _screen_part(screen: Any) -> str:
    """The screen state as one line part, or ""."""
    if not isinstance(screen, Mapping):
        return ""
    parts = [f"{label}: {screen[key]}" for key, label in
             (("focused_app", "focused"), ("focused_window", "window"), ("active_space", "space"))
             if screen.get(key)]
    if screen.get("locked") is True:
        parts.append("locked")
    return f"Screen: {', '.join(parts)}" if parts else ""


def _history_part(history: Any) -> str:
    """The last turns of the conversation as one line part, or ""."""
    if not isinstance(history, list):
        return ""
    turns = [f"{h.get('role', 'user')}: {h.get('content', '')}"
             for h in history[-_HISTORY_TURNS:] if isinstance(h, Mapping)]
    return f"Recent conversation: {'; '.join(turns)}" if turns else ""


def grounding_note(context: Optional[Mapping[str, Any]]) -> str:
    """What is known of the user's situation, for the system turn: used when
    the request depends on it, never commented on otherwise. "" when none."""
    if not context:
        return ""
    parts = [f"{label}: {context[key]}" for key, label in
             (("active_app", "Active app"), ("speaker", "Speaker")) if context.get(key)]
    parts += [_history_part(context.get("recent_history")), _screen_part(context.get("screen_state"))]
    parts += [f"{label}: {context[key]}" for key, label in
              (("user_focus", "User focus"), ("proactive_space", "Workspace")) if context.get(key)]
    parts = [p for p in parts if p]
    if not parts:
        return ""
    return ("Background about the user's situation. Use it when the request depends on it; "
            "never comment on it otherwise.\n- " + "\n- ".join(parts))


def system_prompt(context: Optional[Mapping[str, Any]]) -> str:
    """Who JARVIS is, and the grounding when there is any."""
    from backend.core.prime_router import DEFAULT_SYSTEM

    return "\n\n".join(p for p in (DEFAULT_SYSTEM, grounding_note(context)) if p)


# ---------------------------------------------------------------------------
# Lanes
# ---------------------------------------------------------------------------

def _remaining(deadline: Optional[float]) -> Optional[float]:
    return None if deadline is None else deadline - time.monotonic()


async def _via_prime_router(text: str, system: str, max_tokens: int, deadline: Optional[float]) -> Answer:
    from backend.core.prime_router import get_prime_router, require_generation

    router = await get_prime_router()
    response = await router.generate(prompt=text, system_prompt=system, max_tokens=max_tokens,
                                     deadline=deadline)
    return Answer(require_generation(response).strip(), str(getattr(response, "source", "") or "prime_router"))


async def _via_doubleword(text: str, system: str, max_tokens: int, deadline: Optional[float]) -> Answer:
    from backend.core import voice_brain_lane as lane

    messages: List[Dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": text}]
    words = await asyncio.wait_for(
        lane.complete(lane.FAST, messages, caller_id=CALLER_ID, max_tokens=max_tokens),
        timeout=_remaining(deadline))
    return Answer(words, lane.LANE)


Lane = Callable[[str, str, int, Optional[float]], Awaitable[Answer]]
LANES: Dict[str, Lane] = {"prime_router": _via_prime_router, "doubleword": _via_doubleword}


async def _try(name: str, text: str, system: str, max_tokens: int,
               deadline: Optional[float]) -> Tuple[Optional[Answer], str]:
    """One lane's answer, or None and why it gave none."""
    left = _remaining(deadline)
    if left is not None and left <= 0:
        return None, f"{name}: the command's time was spent"
    try:
        found = await LANES[name](text, system, max_tokens, deadline)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- the next lane is asked
        return None, f"{name}: {type(exc).__name__}: {str(exc)[:200]}"
    if not found.text:
        return None, f"{name}: an empty answer"
    return found, ""


def _unanswered(why: str) -> Answer:
    from backend.core.prime_router import unanswered_reply

    logger.warning("[CommandAnswer] unanswered: %s", why)
    return Answer(unanswered_reply(why), "unanswered", answered=False)


async def answer(text: str, *, context: Optional[Mapping[str, Any]] = None,
                 deadline: Optional[float] = None) -> Answer:
    """The first answer the policy's lanes give, in order; when none does
    (or the policy cannot be read), an unanswered :class:`Answer` saying why.
    NEVER raises, except a cancellation."""
    try:
        lanes, max_tokens = policy()
    except PolicyUnreadable as exc:
        return _unanswered(str(exc))
    system = system_prompt(context)
    why: List[str] = []
    for name in lanes:
        found, reason = await _try(name, text, system, max_tokens, deadline)
        if found is not None:
            return found
        logger.info("[CommandAnswer] %s", reason)
        why.append(reason)
    return _unanswered("; ".join(why))


__all__ = ["Answer", "CALLER_ID", "LANES", "PolicyUnreadable", "SECTION", "answer", "grounding_note", "policy",
           "system_prompt"]
