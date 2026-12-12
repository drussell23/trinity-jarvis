"""
The spoken door: "evolve...", "update your code..." -> a request to O+V.

This module used to hold the Coding Council's HTTP triggers, a WebSocket
broadcaster, a Trinity command handler and the voice handler -- each of which
could start the council's own engine. What is left is the one thing that was
never the engine: recognising that a sentence asks for a change to JARVIS's
own code, making sure the speaker means it, and handing the sentence to the
governed pipeline (``coding_council.request_evolution``).

What the door decides, and what it does not
-------------------------------------------
* It decides whether the sentence is such a request (:class:`CommandClassifier`).
* It asks for the speaker to be verified, then for the request to be
  confirmed by its code ("confirm 1a2b3c4d") -- always. A spoken phrase
  ("just do it", "without approval") used to switch the confirmation off;
  no phrase does.
* It does NOT decide whether the change is approved, planned, sandboxed or
  applied. Those were flags on the old request (``require_approval``,
  ``require_sandbox``, ``require_planning``) that its engine did not check;
  they are O+V's decisions, made by its risk tiers and gates.
"""
from __future__ import annotations

import logging
import os
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class EvolutionIntent(Enum):
    """What kind of change a sentence asks for. A LABEL, read back to the
    speaker in the confirmation; it routes nothing."""
    CODE_EVOLUTION = "code_evolution"
    BUG_FIX = "bug_fix"
    FEATURE_ADD = "feature_add"
    REFACTOR = "refactor"
    OPTIMIZE = "optimize"
    SECURITY_FIX = "security_fix"
    TEST_ADD = "test_add"
    DOC_UPDATE = "doc_update"
    DEPENDENCY_UPDATE = "dependency_update"


class CommandClassifier:
    """Is this sentence a request to change JARVIS's own code, and of what kind?"""

    INTENT_PATTERNS: Dict[EvolutionIntent, List[str]] = {
        EvolutionIntent.BUG_FIX: [
            r"\bfix\b", r"\bbug\b", r"\berror\b", r"\bcrash\b",
            r"\bbroken\b", r"\bfailing\b", r"\bwrong\b", r"\bissue\b",
        ],
        EvolutionIntent.FEATURE_ADD: [
            r"\badd\b", r"\bcreate\b", r"\bimplement\b", r"\bnew\b",
            r"\bfeature\b", r"\bsupport\b", r"\benable\b", r"\bintroduce\b",
        ],
        EvolutionIntent.REFACTOR: [
            r"\brefactor\b", r"\breorganize\b", r"\brestructure\b",
            r"\bclean\s*up\b", r"\bsimplify\b", r"\bextract\b",
        ],
        EvolutionIntent.OPTIMIZE: [
            r"\boptimize\b", r"\bperformance\b", r"\bfaster\b", r"\bspeed\b",
            r"\befficient\b", r"\bimprove\b", r"\benhance\b",
        ],
        EvolutionIntent.SECURITY_FIX: [
            r"\bsecurity\b", r"\bvulnerability\b", r"\bcve\b", r"\bexploit\b",
            r"\binjection\b", r"\bxss\b", r"\bauth\b",
        ],
        EvolutionIntent.TEST_ADD: [
            r"\btest\b", r"\bunit\s*test\b", r"\bcoverage\b", r"\bspec\b",
        ],
        EvolutionIntent.DOC_UPDATE: [
            r"\bdoc\b", r"\bdocument\b", r"\breadme\b", r"\bcomment\b",
        ],
        EvolutionIntent.DEPENDENCY_UPDATE: [
            r"\bdependenc\b", r"\bupgrade\b", r"\bpackage\b", r"\bversion\b",
        ],
    }

    EVOLUTION_TRIGGERS = [
        r"\bevolve\b",
        r"\bself[- ]?evolve\b",
        r"\bself[- ]?improve\b",
        r"\bupdate\s+(the\s+)?code\b",
        r"\bmodify\s+(the\s+)?code\b",
        r"\bchange\s+(the\s+)?code\b",
        r"\bimprove\s+(the\s+)?system\b",
        r"\bupgrade\s+(the\s+)?system\b",
        r"\bupdate\s+yourself\b",
        r"\bmodify\s+yourself\b",
        r"\bfix\s+yourself\b",
        r"\benhance\s+(the\s+)?capabilities\b",
        r"\bcode\s+evolution\b",
    ]

    @classmethod
    def is_evolution_command(cls, text: str) -> bool:
        lowered = (text or "").lower()
        return any(re.search(pattern, lowered) for pattern in cls.EVOLUTION_TRIGGERS)

    @classmethod
    def classify_intent(cls, text: str) -> EvolutionIntent:
        lowered = (text or "").lower()
        scores = {
            intent: sum(len(re.findall(pattern, lowered)) for pattern in patterns)
            for intent, patterns in cls.INTENT_PATTERNS.items()
        }
        best = max(scores, key=lambda intent: scores[intent])
        return best if scores[best] else EvolutionIntent.CODE_EVOLUTION


def _number(name: str, default: float, floor: float) -> float:
    try:
        return max(floor, float((os.environ.get(name) or "").strip() or default))
    except ValueError:
        return default


def confirmation_ttl_s() -> float:
    """How long a spoken request waits for its confirmation
    (``JARVIS_EVOLUTION_CONFIRM_TTL_S``)."""
    return _number("JARVIS_EVOLUTION_CONFIRM_TTL_S", 120.0, 5.0)


def confirmation_capacity() -> int:
    """How many spoken requests may wait for confirmation at once
    (``JARVIS_EVOLUTION_CONFIRM_MAX``); the oldest gives way."""
    return int(_number("JARVIS_EVOLUTION_CONFIRM_MAX", 8, 1))


@dataclass(frozen=True)
class _Pending:
    text: str
    intent: EvolutionIntent
    asked_at: float


class VoiceEvolutionHandler:
    """A spoken request: recognised, verified, confirmed, handed over."""

    def __init__(self) -> None:
        self._pending: "OrderedDict[str, _Pending]" = OrderedDict()

    def _expire(self) -> None:
        deadline = time.monotonic() - confirmation_ttl_s()
        for code in [c for c, p in self._pending.items() if p.asked_at < deadline]:
            del self._pending[code]
        while len(self._pending) > confirmation_capacity():
            self._pending.popitem(last=False)

    async def process_voice_command(self, command_text: str, speaker_verified: bool = False) -> Dict[str, Any]:
        """A sentence. Nothing is handed over here: a request is only ever
        recorded as waiting for its confirmation."""
        if not CommandClassifier.is_evolution_command(command_text):
            return {"is_evolution": False, "handled": False}
        if not speaker_verified:
            return {
                "is_evolution": True,
                "handled": True,
                "action": "require_verification",
                "message": "Voice verification required for code evolution. Please verify your identity.",
            }
        intent = CommandClassifier.classify_intent(command_text)
        code = uuid.uuid4().hex[:8]
        self._pending[code] = _Pending(command_text, intent, time.monotonic())
        self._expire()
        return {
            "is_evolution": True,
            "handled": True,
            "action": "require_confirmation",
            "confirmation_id": code,
            "message": f"I understood: {intent.value.replace('_', ' ')} - \"{command_text}\". "
                       f"Say 'confirm {code}' to hand it to the governed pipeline.",
        }

    async def confirm_evolution(self, confirmation_id: str) -> Dict[str, Any]:
        """The confirmation: the request goes to O+V, once."""
        self._expire()
        pending = self._pending.pop(confirmation_id, None)
        if pending is None:
            return {
                "is_evolution": True,
                "handled": True,
                "success": False,
                "action": "unknown_confirmation",
                "error": f"No pending request with ID {confirmation_id}",
                "message": "I have no request waiting under that code; it may have expired. Nothing was changed.",
            }
        from . import request_evolution_async

        receipt = await request_evolution_async(pending.text, origin="voice", request_id=f"voice-{confirmation_id}")
        return {
            "is_evolution": True,
            "handled": True,
            "success": receipt.accepted,
            "action": receipt.state,
            "reference": receipt.reference,
            "ov": receipt.ov,
            "message": receipt.spoken(),
        }


_voice_handler: Optional[VoiceEvolutionHandler] = None


def get_voice_evolution_handler() -> VoiceEvolutionHandler:
    global _voice_handler
    if _voice_handler is None:
        _voice_handler = VoiceEvolutionHandler()
    return _voice_handler


__all__ = [
    "CommandClassifier",
    "EvolutionIntent",
    "VoiceEvolutionHandler",
    "confirmation_capacity",
    "confirmation_ttl_s",
    "get_voice_evolution_handler",
]
