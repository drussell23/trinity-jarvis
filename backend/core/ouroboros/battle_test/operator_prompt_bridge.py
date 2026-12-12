"""Operator Prompt Bridge — attached cockpits ANSWER the organism's questions.

The gap this closes (cockpit-completeness audit, 2026-07-23): interactive
gates (`Iron Gate [Y/n]`, endorse prompts) awaited ``prompt_async`` on the
DAEMON's local stdin only. An attached ``ov`` operator saw the mirrored
question but their typed reply routed to the REPL chat surface — the
pending prompt was unreachable. HITL must be an available override from
EVERY surface the operator actually watches.

Design — one single-slot pending-prompt registry, raced not replaced:

* A prompt site calls :meth:`OperatorPromptBridge.begin` to arm the slot
  and receives an ``asyncio.Future``; it races that future against its
  local ``prompt_async`` — FIRST answer wins, loser is cancelled. The
  local terminal loses nothing; the cockpit gains everything.
* The harness's attach-input handler calls :meth:`resolve` BEFORE the
  REPL dispatcher: while a prompt is pending, an operator line that IS a
  verdict answers it. With no pending prompt — or with a line that is not
  a verdict — ``resolve`` declines and the text flows to the REPL untouched.

  **This was originally "the next line, whatever it is."** That is a live
  hazard once the organism raises gates asynchronously, because the operator
  is typing a goal, not answering a question they may not have noticed:

    - ``go fix the flaky test``  → first token ``go`` → **APPROVED** an
      unrelated APPROVAL_REQUIRED op, and the goal never reached the REPL.
    - ``stop the doc_staleness storm`` → **REJECTED** one.
    - ``let's build the streaming next`` → not a verdict, yet still consumed:
      silently dropped on the floor while the gate re-armed.

  So a verdict must now be UNAMBIGUOUS: the whole line, one word, in the
  shared vocabulary. A sentence is a goal. See :func:`is_bare_verdict`.
* ONE SLOT PER OPEN GATE, keyed by its prompt id (2026-10-20). The registry
  was single-slot: a second ``begin`` cancelled the first, which "fell back
  to its local surface" -- and on a daemon with no terminal there is none,
  so the first gate's race ran out of surfaces and the gate APPROVED ITSELF
  as "every approval surface dead". Ops run concurrently; their gates now
  wait side by side, each answerable by its own id, none cancelling another.
* :meth:`resolve` answers the gate its ``prompt_id`` names and refuses any
  other. An answer that names no gate resolves only when exactly ONE is
  open: with two open, "y" means nothing in particular, and approving the
  wrong op is the worst outcome this file can have.

Zero authority (carries text, decides nothing); asyncio-native;
NEVER raises anywhere. Master: ``JARVIS_OPERATOR_PROMPT_BRIDGE_ENABLED``
(default on).
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("Ouroboros.OperatorPromptBridge")

_TRUTHY = ("1", "true", "yes", "on")


def strict_verdicts_enabled() -> bool:
    """Default ON. Off restores "any line answers", which is unsafe once
    gates arrive asynchronously — kept only as a rollback."""
    return os.environ.get(
        "JARVIS_PROMPT_BRIDGE_STRICT_VERDICTS", "1",
    ).strip().lower() in _TRUTHY


def is_bare_verdict(text: Any) -> Optional[bool]:
    """``True`` approve, ``False`` reject, ``None`` "not an answer".

    The VOCABULARY is `approval_narrator.interpret_answer` — one definition
    of what "yes" means, shared with the local terminal path. What is added
    here is strictness about SHAPE: the whole line must be a single word.

    That distinction is the entire safety property. `interpret_answer` reads
    the first token, which is right at an explicit ``[y/n]`` prompt where the
    operator is deliberately answering, and wrong for an unprompted line
    typed by someone composing a goal — where ``go fix the flaky test``
    would otherwise approve an op they never looked at.

    Imported lazily: governance already imports this module, so a top-level
    import would close the cycle. If that import fails, nothing is an answer
    (the gate stays open): there is no second vocabulary to fall back on.
    """
    try:
        raw = str(text if text is not None else "").strip()
        if not raw:
            return None
        if strict_verdicts_enabled() and len(raw.split()) != 1:
            # A sentence is a goal, not a verdict. Punctuation is tolerated
            # below ("y." / "no!") — an extra WORD is what disqualifies.
            return None
        token = raw.split()[0].strip(".,!;:'\"").lower()
        if not token:
            return None
        # The gate's own table (inline_approval, through interpret_answer).
        # A second copy kept here as a fallback is how the cockpit and the
        # gate came to disagree: with no table, nothing is an answer.
        from backend.core.ouroboros.governance.approval_narrator import (
            interpret_answer,
        )
        return interpret_answer(token)
    except Exception:  # noqa: BLE001
        return None


def is_answer(text: Any, *, addressed: bool = False) -> Optional[bool]:
    """``True`` / ``False`` / ``None`` for a line offered to a gate.

    UNADDRESSED -- a line typed with no gate in front of the operator -- must
    be a bare verdict (:func:`is_bare_verdict`): ``go fix the flaky test``
    is a goal. ADDRESSED -- typed at a gate the cockpit is showing, and
    tagged with that gate's id -- is an answer when it LEADS with a verdict,
    so ``n it loosens the gate`` reaches the gate with its reason, which is
    what the gate's own parser keeps. The standing "don't ask again" word
    only counts bare: a scope that wide is never inferred from a sentence.
    NEVER raises."""
    try:
        if not addressed:
            return is_bare_verdict(text)
        words = str(text if text is not None else "").split()
        if not words:
            return None
        verdict = is_bare_verdict(words[0])
        if verdict is None or len(words) == 1:
            return verdict
        from backend.core.ouroboros.governance.standing_approvals import (
            is_standing_answer,
        )
        return None if is_standing_answer(words[0]) else verdict
    except Exception:  # noqa: BLE001
        return None


def prompt_bridge_enabled() -> bool:
    """Master gate — default ON. Re-read at call time. NEVER raises."""
    return os.environ.get(
        "JARVIS_OPERATOR_PROMPT_BRIDGE_ENABLED", "1",
    ).strip().lower() in _TRUTHY


#: Set once at harness boot to the attach server's publishers. Injected
#: rather than imported because the server is an instance the harness owns —
#: the same reason `markup_mirror` and `set_operator_dispatcher` are wired
#: this way. Absent (unit tests, no cockpit), announcing is a silent no-op
#: and the bridge behaves exactly as it always has.
_ANNOUNCE: Optional[Any] = None
_ANNOUNCE_DONE: Optional[Any] = None


def set_prompt_publisher(
    announce: Optional[Any], resolved: Optional[Any] = None,
) -> None:
    """Install the cockpit announce sinks. ``None`` disarms them."""
    global _ANNOUNCE, _ANNOUNCE_DONE
    _ANNOUNCE, _ANNOUNCE_DONE = announce, resolved


def remote_answerers() -> int:
    """How many attached cockpits could answer a gate right now.

    Asked of the attach server the announce sink belongs to -- the instance
    a gate's question would actually reach -- rather than a module global
    that some mount paths clear while the live server keeps its clients.
    Falls back to ``cockpit_attach.attached_cockpits``. NEVER raises."""
    try:
        owner = getattr(_ANNOUNCE, "__self__", None)
        count = getattr(owner, "client_count", None) if owner is not None else None
        if isinstance(count, int):
            return count
    except Exception:  # noqa: BLE001
        pass
    try:
        from backend.core.ouroboros.battle_test.cockpit_attach import attached_cockpits
        return int(attached_cockpits())
    except Exception:  # noqa: BLE001
        return 0


def _announce(prompt_id: str, text: str, risk: str, timeout_s: float,
              choices: Tuple[Tuple[str, str], ...] = ()) -> None:
    fn = _ANNOUNCE
    if fn is None:
        return
    try:
        if choices:
            fn(prompt_id, text, risk=risk, timeout_s=timeout_s, choices=choices)
        else:
            fn(prompt_id, text, risk=risk, timeout_s=timeout_s)
    except Exception:  # noqa: BLE001 — a gate must never fail on telemetry
        logger.debug("[OperatorPromptBridge] announce degraded", exc_info=True)


def _announce_done(prompt_id: str) -> None:
    fn = _ANNOUNCE_DONE
    if fn is None or not prompt_id:
        return
    try:
        fn(prompt_id)
    except Exception:  # noqa: BLE001
        logger.debug("[OperatorPromptBridge] resolve-announce degraded",
                     exc_info=True)


class _Slot:
    __slots__ = ("prompt_id", "fut", "kind")

    def __init__(self, prompt_id: str, fut: asyncio.Future, kind: str) -> None:
        self.prompt_id, self.fut, self.kind = prompt_id, fut, kind


class OperatorPromptBridge:
    """One slot per open gate, keyed by prompt id (see module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: "Dict[str, _Slot]" = {}     # insertion order = arming order

    # -- prompt side ----------------------------------------------------

    def begin(
        self,
        prompt_id: str,
        *,
        text: str = "",
        risk: str = "",
        timeout_s: float = 0.0,
        kind: str = "",
        choices: Tuple[Tuple[str, str], ...] = (),
    ) -> Optional[asyncio.Future]:
        """Open the slot for ``prompt_id`` and return the answer future
        (resolved with the operator's raw text). Re-opening the SAME id (a
        gate re-arming after a line that was not a verdict) replaces that
        slot; another gate's slot is never touched. ``kind`` is what a
        standing approval matches (:meth:`resolve_kind`); ``choices`` the
        ``(answer, label)`` pairs a cockpit offers as keys. Returns None when
        the bridge is disabled or no running loop exists. NEVER raises."""
        if not prompt_bridge_enabled():
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        try:
            key = str(prompt_id)
            fut: asyncio.Future = loop.create_future()
            with self._lock:
                prev = self._slots.pop(key, None)
                self._slots[key] = _Slot(key, fut, str(kind or ""))
            if prev is not None and not prev.fut.done():
                prev.fut.cancel()
            # Announced HERE because opening the slot is exactly what makes a
            # gate answerable from a cockpit. Announcing at the call sites
            # instead would mean every future gate has to remember to, and
            # the one that forgets is invisible — the wired-but-inert defect
            # this codebase keeps finding.
            _announce(key, text, risk, float(timeout_s or 0.0), tuple(choices or ()))
            return fut
        except Exception:  # noqa: BLE001
            return None

    def end(self, fut: Optional[asyncio.Future]) -> None:
        """Close the slot holding ``fut`` (a re-armed id holds a newer one
        and keeps it). Always safe to call. NEVER raises."""
        try:
            closed = None
            with self._lock:
                for key, slot in list(self._slots.items()):
                    if slot.fut is fut:
                        closed = key
                        del self._slots[key]
                        break
            if fut is not None and not fut.done():
                fut.cancel()
            if closed:
                _announce_done(closed)
        except Exception:  # noqa: BLE001
            pass

    # -- input side (harness attach handler) ----------------------------

    def _open(self) -> "Tuple[_Slot, ...]":
        with self._lock:
            return tuple(s for s in self._slots.values() if not s.fut.done())

    @property
    def waiting(self) -> bool:
        try:
            return bool(self._open())
        except Exception:  # noqa: BLE001
            return False

    @property
    def pending_id(self) -> Optional[str]:
        """The most recently opened gate still waiting, or None."""
        try:
            open_now = self._open()
            return open_now[-1].prompt_id if open_now else None
        except Exception:  # noqa: BLE001
            return None

    def pending_ids(self) -> Tuple[str, ...]:
        """Every gate waiting, oldest first."""
        try:
            return tuple(s.prompt_id for s in self._open())
        except Exception:  # noqa: BLE001
            return ()

    def resolve(self, text: Any, prompt_id: Optional[str] = None) -> bool:
        """Offer one operator line to an open gate.

        True when the line was CONSUMED as the answer (caller must not route
        it to the REPL). False when nothing is open, when the line is not a
        verdict, when *prompt_id* names no open gate, or when it names none
        and more than one is open.

        Returning False for a non-verdict is the load-bearing part: the line
        then reaches the REPL, which is where the operator meant it to go.

        Thread-safe: marshals to the future's loop. NEVER raises.
        """
        try:
            answer = str(text if text is not None else "").strip()
            if strict_verdicts_enabled() and is_answer(
                    answer, addressed=prompt_id is not None) is None:
                # Not an answer — leave the gate armed and let the text pass
                # through to the REPL untouched.
                return False
            with self._lock:
                open_now = [s for s in self._slots.values() if not s.fut.done()]
                if prompt_id is not None:
                    slot = self._slots.get(str(prompt_id))
                    if slot is None or slot.fut.done():
                        logger.info(
                            "[OperatorPromptBridge] declined stale answer for %s "
                            "(open: %s)", prompt_id, [s.prompt_id for s in open_now],
                        )
                        return False
                elif len(open_now) == 1:
                    slot = open_now[0]
                else:
                    if open_now:
                        logger.info(
                            "[OperatorPromptBridge] declined an answer naming no "
                            "gate while %d are open", len(open_now),
                        )
                    return False
                self._slots.pop(slot.prompt_id, None)
            self._settle(slot, answer)
            logger.info("[OperatorPromptBridge] prompt %s answered via attach",
                        slot.prompt_id)
            return True
        except Exception:  # noqa: BLE001
            return False

    def resolve_kind(self, kind: str, text: str, *, besides: str = "") -> Tuple[str, ...]:
        """Answer every open gate of ``kind`` (but ``besides``) with ``text``
        -- a standing approval reaching the gates of its kind already waiting.
        Returns the prompt ids answered. NEVER raises."""
        try:
            want = str(kind or "")
            if not want:
                return ()
            with self._lock:
                hit = [s for s in self._slots.values()
                       if s.kind == want and s.prompt_id != besides and not s.fut.done()]
                for s in hit:
                    self._slots.pop(s.prompt_id, None)
            for s in hit:
                self._settle(s, text)
            return tuple(s.prompt_id for s in hit)
        except Exception:  # noqa: BLE001
            return ()

    @staticmethod
    def _settle(slot: "_Slot", answer: str) -> None:
        fut = slot.fut

        def _set() -> None:
            if not fut.done():
                fut.set_result(answer)

        loop = getattr(fut, "get_loop", lambda: None)()
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(_set)
        else:
            _set()
        _announce_done(slot.prompt_id)


_BRIDGE: Optional[OperatorPromptBridge] = None
_BRIDGE_LOCK = threading.Lock()


def get_operator_prompt_bridge() -> OperatorPromptBridge:
    global _BRIDGE
    with _BRIDGE_LOCK:
        if _BRIDGE is None:
            _BRIDGE = OperatorPromptBridge()
        return _BRIDGE


def reset_bridge_for_tests() -> None:
    global _BRIDGE
    with _BRIDGE_LOCK:
        _BRIDGE = None
