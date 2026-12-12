"""Standing approvals: "yes, and don't ask again for this kind this session".

Claude Code's permission prompt offers a second yes -- *Yes, and don't ask
again for <this kind of thing>* -- because an operator who has just looked at
one change of a kind and approved it should not have to approve the next
eleven identical asks one at a time. This is that, for O+V's Iron Gate.

What a grant is, exactly
------------------------
* A KIND is the gate's own reason: the risk tier the op settled at and the
  reason code that put it there (``APPROVAL_REQUIRED`` / ``core_path_
  modification``). Nothing else -- not the file, not the sensor -- so a grant
  covers precisely the class of change the operator saw and named.
* A grant is made only AT a gate, by the operator answering it. There is no
  verb that grants a kind the operator has not been shown.
* It lives for this daemon session (``JARVIS_STANDING_APPROVAL_TTL_S`` can
  bound it further, ``..._MAX_USES`` can cap how many gates it answers) and
  is gone on restart. ``/approvals`` lists them; ``/approvals revoke`` ends
  one or all.
* A gate with no stated reason is never grantable: "every change with no
  reason" is not a kind, it is a blank cheque.
* ``JARVIS_STANDING_APPROVAL_DENY`` names reason codes that must be asked
  every time, whatever the operator answered before.

Every gate a grant answers is said in the transcript, so nothing is approved
silently. BLOCKED never reaches a gate (the risk engine forbids it outright),
so no grant can reach a forbidden change.

Pure state, thread-safe. NEVER raises.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

logger = logging.getLogger("Ouroboros.StandingApprovals")

ENABLED_ENV = "JARVIS_STANDING_APPROVALS_ENABLED"
WORDS_ENV = "JARVIS_STANDING_APPROVAL_WORDS"
TTL_ENV = "JARVIS_STANDING_APPROVAL_TTL_S"
MAX_USES_ENV = "JARVIS_STANDING_APPROVAL_MAX_USES"
DENY_ENV = "JARVIS_STANDING_APPROVAL_DENY"

#: The answer words that mean "yes, and for this kind from now on". The
#: cockpit's choice key sends the first; an operator may type any of them.
_DEFAULT_WORDS = "always,a"


def _truthy(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "no", "off")


def enabled() -> bool:
    """``JARVIS_STANDING_APPROVALS_ENABLED`` (default on)."""
    return _truthy(ENABLED_ENV, "1")


def _csv(name: str, default: str = "") -> Tuple[str, ...]:
    raw = os.environ.get(name, default)
    return tuple(w.strip().lower() for w in raw.split(",") if w.strip())


def answer_words() -> Tuple[str, ...]:
    """``JARVIS_STANDING_APPROVAL_WORDS``: the words that grant (first is
    what the cockpit's key sends)."""
    words = _csv(WORDS_ENV, _DEFAULT_WORDS)
    # Set but empty is not "no words" -- the key would send nothing it reads.
    return words or tuple(w for w in _DEFAULT_WORDS.split(","))


def _number(name: str) -> float:
    try:
        return max(0.0, float(os.environ.get(name, "") or 0))
    except ValueError:
        return 0.0


def is_standing_answer(text: Any) -> bool:
    """Is this line, as a whole, the "yes, and don't ask again" answer?
    One bare word, edge punctuation tolerated -- the same shape rule the
    bridge applies to every verdict. NEVER raises."""
    try:
        words = str(text or "").split()
        if len(words) != 1 or not enabled():
            return False
        return words[0].strip(".,!;:'\"").lower() in answer_words()
    except Exception:  # noqa: BLE001
        return False


@dataclass
class Grant:
    tier: str
    kind: str
    op_id: str                     # the gate whose answer made it
    by: str = "operator"
    granted_at: float = field(default_factory=time.time)
    granted_mono: float = field(default_factory=time.monotonic)
    uses: int = 0

    def expired(self, now_mono: float) -> bool:
        ttl = _number(TTL_ENV)
        if ttl and now_mono - self.granted_mono >= ttl:
            return True
        cap = int(_number(MAX_USES_ENV))
        return bool(cap) and self.uses >= cap

    def describe(self) -> dict:
        return {"tier": self.tier, "kind": self.kind, "op_id": self.op_id,
                "by": self.by, "uses": self.uses,
                "granted": time.strftime("%H:%M", time.localtime(self.granted_at))}


def kind_code(reason: Any) -> str:
    """The KIND a gate reason names: its code, without the detail a gate
    may append after ``:`` (``similarity_escalation: <what matched>``) --
    the detail differs per op, the kind is what recurs."""
    return str(reason or "").split(":", 1)[0].strip().lower()


def _key(tier: Any, kind: Any) -> Tuple[str, str]:
    return (str(tier or "").strip().upper(), kind_code(kind))


class StandingApprovals:
    """The session's grants, keyed by (tier, reason code)."""

    def __init__(self) -> None:
        self._grants: dict = {}
        self._lock = threading.Lock()

    def grantable(self, tier: Any, kind: Any) -> bool:
        """May a gate of this kind offer the standing yes?"""
        t, k = _key(tier, kind)
        return enabled() and bool(t) and bool(k) and k not in _csv(DENY_ENV)

    def grant(self, tier: Any, kind: Any, *, op_id: str = "", by: str = "operator") -> Optional[Grant]:
        """Record the operator's standing yes. None when the kind is not
        grantable (no reason, denied, or the feature is off)."""
        if not self.grantable(tier, kind):
            return None
        t, k = _key(tier, kind)
        g = Grant(tier=t, kind=k, op_id=str(op_id or ""), by=str(by or "operator"))
        with self._lock:
            self._grants[(t, k)] = g
        logger.warning("[StandingApprovals] granted %s/%s at gate %s by %s", t, k, op_id, by)
        return g

    def holds(self, tier: Any, kind: Any) -> bool:
        """Is there a live grant for this kind? Does not count a use."""
        key = _key(tier, kind)
        with self._lock:
            g = self._grants.get(key)
            return g is not None and not g.expired(time.monotonic())

    def covering(self, tier: Any, kind: Any) -> Optional[Grant]:
        """The grant that answers a gate of this kind, counting the use; None
        when there is none (or it expired, which also forgets it)."""
        if not self.grantable(tier, kind):
            return None
        key = _key(tier, kind)
        now = time.monotonic()
        with self._lock:
            g = self._grants.get(key)
            if g is None:
                return None
            if g.expired(now):
                self._grants.pop(key, None)
                return None
            g.uses += 1
            return g

    def revoke(self, kind: str = "") -> int:
        """End one kind's grant (any tier), or every grant for ``""``/``all``.
        Returns how many ended."""
        want = str(kind or "").strip().lower()
        if want not in ("", "all"):
            want = kind_code(want)
        with self._lock:
            doomed = [k for k in self._grants if want in ("", "all") or k[1] == want]
            for k in doomed:
                self._grants.pop(k, None)
        if doomed:
            logger.warning("[StandingApprovals] revoked %s", ", ".join(f"{t}/{k}" for t, k in doomed))
        return len(doomed)

    def grants(self) -> List[Grant]:
        now = time.monotonic()
        with self._lock:
            for k in [k for k, g in self._grants.items() if g.expired(now)]:
                self._grants.pop(k, None)
            return list(self._grants.values())


def slot_kind(tier: Any, kind: Any) -> str:
    """The kind as the prompt bridge labels an open gate, so a grant can
    reach the gates of its kind already waiting (``resolve_kind``)."""
    t, k = _key(tier, kind)
    return f"{t}/{k}" if t and k else ""


_DEFAULT: Optional[StandingApprovals] = None
_DEFAULT_LOCK = threading.Lock()


def get_standing_approvals() -> StandingApprovals:
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = StandingApprovals()
        return _DEFAULT


def reset_for_tests() -> None:
    global _DEFAULT
    with _DEFAULT_LOCK:
        _DEFAULT = None


__all__ = [
    "DENY_ENV", "ENABLED_ENV", "Grant", "MAX_USES_ENV", "StandingApprovals",
    "TTL_ENV", "WORDS_ENV", "answer_words", "enabled", "get_standing_approvals",
    "is_standing_answer", "kind_code", "reset_for_tests", "slot_kind",
]
