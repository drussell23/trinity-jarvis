"""
progress_feedback - what a turn lets the user hear before its answer, decided in one place.

WHY
---
Three things can tell a user that JARVIS is at it before the answer comes,
and until now each decided for itself: the acknowledgement that waits to
have earned its say (``micro_ack`` on ``turn_kind``: silent, 2026-11-23 --
nothing told before the first token is 95% right about which requests take
a while), the step's own "about to" line (``action_speech``, said once its
gates clear), and the watchdog's "Still working on that." Two more are
certain where prediction is not: a hedge that FIRED is a model measurably
slow to start, and a fast brain whose first event is a tool call HAS been
given work. Five voices and no one to say "one of you".

WHAT
----
One :class:`Feedback` per spoken turn (bound with :func:`bound` where the
turn's words are accepted; everything the turn runs finds it through the
context). It owns a ladder:

* STAGE 0, heard -- a short non-verbal pulse the moment the turn is
  accepted (``progress_feedback.earcon``; played by the audio daemon
  through the one mouth, so the echo canceller knows it). Not played once
  anything of the turn has been said or is being said.
* THE ONE ACKNOWLEDGEMENT -- at most one spoken cue a turn, whoever asks
  first: ``anticipated`` (``micro_ack``, when it has earned it), ``hedge``
  ("One second." -- a second request was just made, so the model IS slow),
  or ``work`` ("On it." -- the fast brain's first substantive event was a
  tool call, so there IS work). Refused once any line of the turn has been
  sent, while one is sounding, or after a stop. The check and the claim are
  one step with no wait between them: two askers cannot both win.
* THE STEP'S OWN LINE -- :func:`may_announce` is asked by ``action_speech``
  before a held "about to" line: not while the acknowledgement is still
  being said, nor within the quiet JARVIS allows itself after a line
  (``action_speech.quiet_after_s`` -- the same measure the watchdog waits
  out). So "On it." is never followed at once by "Opening TextEdit.": the
  later line is dropped, and one that comes after a real silence is said.
* The watchdog needs nothing new: it already waits for that same quiet,
  measured from when the last line ENDED -- and the acknowledgement is a
  line like any other to it.

Every cue asked for is written into the turn's trace (``feedback``: its
stage, whether it was said, and why not). Timing comes from the trace's
own evidence of the voice (``turn_trace.sound`` / ``lines_sent``); nothing
here sleeps or counts time itself.

Every function NEVER raises; outside a turn each is a no-op.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

HEARD, ANTICIPATED, HEDGE, WORK = "heard", "anticipated", "hedge", "work"
#: A cue's request id is this and its turn's id: the daemon's report of what
#: became of it (``cue_played`` / ``cue_dropped``) finds the turn by it.
CUE_PREFIX = "cue-"

Say = Callable[[str], Awaitable[Any]]
#: Plays the non-verbal cue *kind* for a turn: ``(kind, request_id) -> taken``.
CuePlayer = Callable[[str, str], Awaitable[bool]]


@dataclass(frozen=True)
class Policy:
    earcon: bool = False
    hedge_cue: str = ""
    work_cue: str = ""


def policy() -> Policy:
    """``progress_feedback`` from the policy file; ``JARVIS_PROGRESS_EARCON_ENABLED``
    overrides the earcon's switch. Unreadable: nothing is played or said."""
    try:
        from backend.core import policy_file
        raw = policy_file.section("progress_feedback")
        earcon = dict(raw.get("earcon") or {})
        return Policy(earcon=policy_file.switch(os.environ.get("JARVIS_PROGRESS_EARCON_ENABLED"),
                                                earcon.get("enabled", False)),
                      hedge_cue=" ".join(str(raw.get("hedge_cue") or "").split()),
                      work_cue=" ".join(str(raw.get("work_cue") or "").split()))
    except Exception:  # noqa: BLE001
        logger.debug("[Feedback] policy not read: no cues", exc_info=True)
        return Policy()


_PLAYER: Optional[CuePlayer] = None


def cue_player(player: Optional[CuePlayer]) -> None:
    """Who plays non-verbal cues here (the audio daemon's link; None: nobody)."""
    global _PLAYER
    _PLAYER = player


async def _spoken(text: str) -> Any:
    from backend.core import turn_epoch
    from backend.core.command_identity import command_request_id
    command = command_request_id.get() or ""
    if turn_epoch.stale(command):
        # "One second." for a turn the user has already moved on from.
        logger.info("[Feedback] %s: %r not said -- a newer turn has begun", command, text)
        return False
    from backend.core.supervisor.unified_voice_orchestrator import safe_say, spoken_form
    return await safe_say(spoken_form(text), source="voice_feedback", skip_dedup=True)


class Feedback:
    """One turn's ladder (see the module docstring)."""

    def __init__(self, say: Optional[Say] = None) -> None:
        self._say: Say = say or _spoken
        #: The stage that took the turn's one acknowledgement ("" while none has).
        self.acknowledged = ""
        #: How many lines the turn had sent once the acknowledgement was handed
        #: over, and when that was (for a turn with no trace of its voice).
        self._lines_after: Optional[int] = None
        self._handed_at = 0.0
        self._work_seen = False
        #: Every cue asked for: {"stage", "text", "said", "why"}.
        self.log: List[Dict[str, Any]] = []

    def voice(self, say: Say) -> None:
        """The turn's own immediate voice, once the turn has one."""
        self._say = say

    def _note(self, stage: str, text: str, said: bool, why: str = "") -> None:
        entry = {"stage": stage, "text": text, "said": said, **({"why": why} if why else {})}
        self.log.append(entry)
        try:
            from backend.core import turn_trace
            turn_trace.feedback(**entry)
        except Exception:  # noqa: BLE001
            logger.debug("[Feedback] cue not traced", exc_info=True)
        (logger.info if said else logger.debug)("[Feedback] %s %r: %s", stage, text,
                                                "said" if said else f"not said ({why})")

    @staticmethod
    def _voice_now() -> str:
        """Why nothing may be added to what the turn's voice is doing ("": it may)."""
        from backend.core import turn_trace
        from backend.core.command_cancel import interrupted
        if interrupted():
            return "the command was stopped"
        if turn_trace.lines_sent() > 0:
            return "the turn has already spoken"
        if turn_trace.sound()[0] == turn_trace.SOUNDING:
            return "a line is being said"
        return ""

    async def heard(self, request_id: str = "") -> bool:
        """STAGE 0: the turn was accepted. True when the pulse was handed to
        the audio daemon."""
        try:
            if not policy().earcon:
                return False
            why = self._voice_now() or ("" if _PLAYER is not None else "no audio daemon to play it")
            if why:
                self._note(HEARD, "", False, why)
                return False
            taken = bool(await _PLAYER(HEARD, request_id))          # type: ignore[misc]
            if not taken:
                self._note(HEARD, "", False, "the audio daemon did not take it")
            # Taken: what became of it is the daemon's to say (played, or
            # dropped and why), and the voice loop writes that into the trace.
            return taken
        except Exception:  # noqa: BLE001 -- a cue is never a reason a turn fails
            logger.debug("[Feedback] earcon not played", exc_info=True)
            return False

    async def acknowledge(self, stage: str, text: str) -> bool:
        """The turn's one spoken acknowledgement, for whoever asks first.
        True when *text* was handed to the voice."""
        try:
            text = " ".join(str(text or "").split())
            why = ("nothing to say" if not text else
                   f"already acknowledged ({self.acknowledged})" if self.acknowledged else self._voice_now())
            if why:
                self._note(stage, text, False, why)
                return False
            self.acknowledged = stage                    # claimed here: no wait since the check
            self._note(stage, text, True)
            await self._say(text)
            from backend.core import turn_trace
            self._lines_after = turn_trace.lines_sent()
            self._handed_at = time.monotonic()
            return True
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[Feedback] acknowledgement not said", exc_info=True)
            return False

    def work_seen(self) -> bool:
        """The first time the turn's fast brain is seen to dispatch a tool: True once."""
        first, self._work_seen = not self._work_seen, True
        return first

    @property
    def worked(self) -> bool:
        """Has the turn's fast brain been seen to dispatch a tool? (Read only:
        :meth:`work_seen` is what notes it.)"""
        return self._work_seen

    def may_announce(self) -> Tuple[bool, str]:
        """May a step's "about to" line be said now? Not straight after the
        acknowledgement: while it is being said, or within the quiet JARVIS
        allows itself after a line -- unless something else was said since."""
        try:
            if not self.acknowledged or self._lines_after is None:
                return True, ""
            from backend.core import turn_trace
            from backend.core.action_speech import quiet_after_s
            if turn_trace.lines_sent() != self._lines_after:
                return True, ""                          # another line came between: not back to back
            how, quiet = turn_trace.sound()
            if how == turn_trace.UNTRACED:
                # No trace of this turn's voice (a turn outside the voice
                # loop): quiet since the acknowledgement was handed over.
                how, quiet = turn_trace.QUIET, time.monotonic() - self._handed_at
            if how == turn_trace.SOUNDING:
                return False, "the acknowledgement is still being said"
            if how == turn_trace.QUIET and quiet < quiet_after_s():
                return False, f"acknowledged {quiet:.1f}s ago"
            return True, ""
        except Exception:  # noqa: BLE001 -- when in doubt the step's own line is said
            return True, ""


_bound: "contextvars.ContextVar[Optional[Feedback]]" = contextvars.ContextVar("progress_feedback", default=None)


def current() -> Optional[Feedback]:
    return _bound.get()


@contextmanager
def bound(feedback: Optional[Feedback] = None) -> Iterator[Feedback]:
    """*feedback* (a new one when none is given) for everything run inside:
    the turn's one ladder. A ladder already bound is kept -- a turn has one."""
    have = _bound.get()
    if have is not None:
        yield have
        return
    mine = feedback or Feedback()
    token = _bound.set(mine)
    try:
        yield mine
    finally:
        _bound.reset(token)


def _later(stage: str, text: str) -> None:
    feedback = _bound.get()
    if feedback is None or not text:
        return
    try:
        task = asyncio.ensure_future(feedback.acknowledge(stage, text))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
    except RuntimeError:                                  # no running loop: nothing can be said from here
        pass


def hedge_fired() -> None:
    """A second request was just made for a call that was slow to start:
    the model IS slow. Said without waiting for (the caller is the race)."""
    try:
        _later(HEDGE, policy().hedge_cue)
    except Exception:  # noqa: BLE001
        logger.debug("[Feedback] hedge cue not asked for", exc_info=True)


def work_confirmed() -> None:
    """The fast brain's first substantive event was a tool call: there IS
    work. Asked for once a turn, however many fragments follow."""
    try:
        feedback = _bound.get()
        if feedback is not None and feedback.work_seen():
            _later(WORK, policy().work_cue)
    except Exception:  # noqa: BLE001
        logger.debug("[Feedback] work cue not asked for", exc_info=True)


def may_announce() -> Tuple[bool, str]:
    feedback = _bound.get()
    return feedback.may_announce() if feedback is not None else (True, "")


__all__ = ["ANTICIPATED", "CUE_PREFIX", "Feedback", "HEARD", "HEDGE", "WORK", "bound", "cue_player", "current", "hedge_fired",
           "may_announce", "policy", "work_confirmed"]
