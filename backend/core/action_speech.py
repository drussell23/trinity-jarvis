"""
action_speech - nothing is said about an action before its gates have decided it.

WHY
---
2026-11-16 08:20, "move the TextEdit window to your display and make a new
TextEdit": JARVIS said "Moving TextEdit to my display and making a new
document. Moving TextEdit to Space 7 and opening a new document in the
background. TextEdit is on your screen. Shall I move it to my display while
I work in it?" -- two lines saying it was doing what it then asked about. A
minute later: "Holding off, nothing's moving. Moving the Untitled TextEdit
window over to my virtual display now. I need your go-ahead before I move
TextEdit." The lines came from three places, all spoken BEFORE the step's
gates decided it: the hand-over's "say" (spoken as the fast brain wrote it),
and the progress narrator voicing the planning brain's thinking -- while the
plan audit, the voice gate and the window's consent were still to come.

WHAT
----
One :class:`ActionSpeech` per spoken turn (bound with :func:`bound`; every
step the turn runs shares it, through the context it runs in). A line about
what is ABOUT to be done is given to :meth:`ahead`:

* while the gates have not decided (PENDING) it is held;
* :meth:`cleared` -- every gate passed and the action is about to happen (a
  plan that only reads; a step that only reads; a step whose own handler
  passed its own consent) -- the held lines are said, and later ones at once;
* :meth:`withhold` -- JARVIS must ask, or will not do it (an approval, a
  consent question, a refusal, a failure) -- the held lines are dropped: what
  is said is the question or the outcome, never a claim it contradicts;
* :meth:`happened` -- a step that acts finished before anything cleared it:
  the held lines are stale ("moving it now" after it moved) and dropped; the
  facts are said by the progress line and the summary.

Each step that acts re-arms the gate (:meth:`arm`): its own consent may yet
ask, so nothing is narrated as starting until it has passed. The narrator
(``voice_two_brain._Narrator``) narrates a step's start and the planning
brain's thinking only while the gate is CLEARED.

ONE RELEASE FOR EVERY STEP THAT ACTS: ITS FIRST ACT
----------------------------------------------------
Only one handler ever said its own checks had passed (``ghost_task``, after
the window's consent). Every other step that acts stayed PENDING until it
finished, and its line was then dropped as "already done": 2026-11-23 09:57,
"Opening TextEdit and typing that." was held for thirteen silent seconds and
never said.

A step's own checks -- the lock, secure input, a budget, its own approval --
all stand BEFORE its first act. So the places an act leaves from say so
(:func:`acting`): the hands' actuator when a command that acts is ACCEPTED
(``silent_actuator``), and an open that went through (``desktop_open``). An
act that was accepted cleared every check before it; one that was refused
says nothing, so a refused step is never announced. No handler has to
remember to call anything, and none can call it early.

SILENCE IS NOT LEFT TO RUN
--------------------------
Once a step is acting, a watchdog of the turn (:meth:`ActionSpeech.watch`)
says one short line if JARVIS's voice has been quiet for
:func:`quiet_after_s` -- measured from when its last line ENDED
(``turn_trace.sound``), so it never talks over a line being said and never
fires straight after one. It says nothing while the gate has not cleared (a
step still deciding, asking or refused is not "working on it"), and it is
cancelled when the step ends, fails or is stopped.

Every function here NEVER raises; outside a turn (no gate bound) each is a
no-op, so a caller never needs to know whether it runs in one.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from contextlib import contextmanager
from typing import Any, Awaitable, Callable, Iterator, List, Optional

logger = logging.getLogger(__name__)

PENDING = "pending"
CLEARED = "cleared"
WITHHELD = "withheld"
#: The watchdog's line in the turn's trace (``turn_trace.feedback``'s stage):
#: said while a step was running, so it is no part of what the reply promises.
WORKING = "working"

Say = Callable[[str], Awaitable[Any]]


def quiet_after_s() -> float:
    """How long a step that is acting may leave JARVIS silent before one
    line says it is still at it (``JARVIS_PROGRESS_CUE_AFTER_S``; 0: never)."""
    try:
        return max(0.0, float(os.environ.get("JARVIS_PROGRESS_CUE_AFTER_S", "") or 1.8))
    except ValueError:
        return 1.8


def progress_cue() -> str:
    """What is said (``JARVIS_PROGRESS_CUE``)."""
    return (os.environ.get("JARVIS_PROGRESS_CUE") or "").strip() or "Still working on that."


class ActionSpeech:
    """One turn's lines about its actions, and the gates' decision on them."""

    def __init__(self, say: Say) -> None:
        self._say = say
        self.state = PENDING
        self._held: List[str] = []
        #: What was dropped, and why (for the turn's trace and the tests).
        self.dropped: List[str] = []
        #: The watchdog of the step now acting, and the lines it has said.
        self._watching: Optional["asyncio.Task[None]"] = None
        self._wake: Optional[asyncio.Event] = None
        self.cues: List[str] = []
        #: Held lines being said after a first act (kept until they are).
        self._saying: set = set()

    async def ahead(self, text: str) -> None:
        """A line about what is about to be done: said now when the gates
        have cleared it, else held (PENDING) or dropped (WITHHELD)."""
        text = (text or "").strip()
        if not text:
            return
        if self.state == CLEARED:
            await self._announce(text)
        elif self.state == PENDING:
            self._held.append(text)
        else:
            self._drop([text], "withheld")

    async def cleared(self) -> None:
        """Every gate passed: the action is about to happen -- the held lines are said."""
        self.state = CLEARED
        self._changed()
        held, self._held = self._held, []
        for text in held:
            await self._announce(text)

    def withhold(self, why: str) -> None:
        """JARVIS asks, or will not do it: the held lines are dropped."""
        self.state = WITHHELD
        self._changed()
        self._drop(self._held, why)
        self._held = []

    def happened(self) -> None:
        """A step acted before anything cleared it: the held lines are stale."""
        self._drop(self._held, "already done")
        self._held = []
        self.state = CLEARED
        self._changed()

    def arm(self) -> None:
        """A step that acts is next: until it passes its gates, nothing about
        it is said (a line already held stays held)."""
        self.state = PENDING
        self._changed()

    def acted(self) -> Optional["asyncio.Task[None]"]:
        """An act of the running step was ACCEPTED -- so every check that
        stood before it has passed: the gate is CLEARED now, and the held
        lines are said in the background (the task, or None when there were
        none). The act's own caller never waits for the voice: a line may
        have to queue behind a reply still being spoken. Nothing when the
        gate has already decided (cleared, or withheld: a step JARVIS is
        asking about is not announced because some part of it ran)."""
        if self.state != PENDING:
            return None
        self.state = CLEARED
        self._changed()
        held, self._held = self._held, []
        if not held:
            return None

        async def say_them() -> None:
            for text in held:
                await self._announce(text)
        try:
            task = asyncio.ensure_future(say_them())
        except RuntimeError:                              # no running loop: nothing can be said from here
            self._drop(held, "no voice")
            return None
        self._saying.add(task)
        task.add_done_callback(self._saying.discard)
        return task

    async def acting(self) -> None:
        """:meth:`acted`, waiting until the held lines have been handed to
        the voice (for a caller that is not the act itself)."""
        task = self.acted()
        if task is not None:
            await task

    # -- silence -----------------------------------------------------------------------------
    def _changed(self) -> None:
        wake, self._wake = self._wake, None
        if wake is not None:
            wake.set()

    def watch(self, cue: Optional[str] = None) -> None:
        """A step that acts has begun: from now, one line (*cue*, default
        :func:`progress_cue`) if it leaves JARVIS silent for
        :func:`quiet_after_s` while the gate is CLEARED. One watchdog a
        turn; a new step's replaces the last. NEVER raises."""
        self.unwatch()
        if quiet_after_s() <= 0:
            return
        try:
            self._watching = asyncio.ensure_future(self._silence(cue or progress_cue()))
        except RuntimeError:                              # no running loop: nothing to watch from
            self._watching = None

    def unwatch(self) -> None:
        """The step ended (done, failed, stopped): nothing more is said for it."""
        watching, self._watching = self._watching, None
        if watching is not None and not watching.done() and watching is not asyncio.current_task():
            watching.cancel()

    async def _silence(self, cue: str) -> None:
        from backend.core import turn_trace

        loop = asyncio.get_running_loop()
        began = loop.time()
        try:
            while True:
                after = quiet_after_s()
                how, quiet = turn_trace.sound()
                if how == turn_trace.UNTRACED:
                    how, quiet = turn_trace.QUIET, loop.time() - began      # no trace: quiet since the step began
                due = how == turn_trace.QUIET and quiet >= after
                if due and self.state == CLEARED:
                    from backend.core.command_cancel import interrupted
                    if not interrupted():                 # stopped by the user: a late cue would be a stale one
                        await self._say_cue(cue)
                    return                                # one cue a step: the next sound is the outcome
                if self._wake is None:
                    self._wake = asyncio.Event()
                # Woken by the gate deciding or by the voice starting or
                # ending a line; else when the quiet would have lasted long
                # enough. Not approved yet and already quiet: only a change wakes it.
                remaining = None if how != turn_trace.QUIET or due else after - quiet
                waits = [asyncio.ensure_future(self._wake.wait()),
                         asyncio.ensure_future(turn_trace.sound_changes(remaining))]
                try:
                    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for w in waits:
                        if not w.done():
                            w.cancel()
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 -- a cue is never a reason to fail
            logger.debug("[ActionSpeech] silence watchdog failed", exc_info=True)

    async def _say_cue(self, cue: str) -> None:
        from backend.core import turn_trace
        self.cues.append(cue)
        turn_trace.feedback(stage=WORKING, text=cue, said=True)
        await self._speak(cue)

    async def _announce(self, text: str) -> None:
        """Say a line about what is about to be done -- unless the turn has
        only just acknowledged the request (``progress_feedback``: "On it."
        is not followed at once by "Opening TextEdit."). The watchdog's own
        line does not come this way: it already waits out the same quiet."""
        from backend.core import progress_feedback
        may, why = progress_feedback.may_announce()
        if may:
            await self._speak(text)
        else:
            self._drop([text], f"just acknowledged: {why}")

    def _drop(self, lines: List[str], why: str) -> None:
        if lines:
            self.dropped.extend(lines)
            logger.info("[ActionSpeech] not said (%s): %s", why, " | ".join(lines))

    async def _speak(self, text: str) -> None:
        try:
            await self._say(text)
        except Exception:  # noqa: BLE001 -- a line that cannot be said is never a reason to fail
            logger.debug("[ActionSpeech] line not said", exc_info=True)


_CURRENT: "contextvars.ContextVar[Optional[ActionSpeech]]" = contextvars.ContextVar(
    "jarvis_action_speech", default=None)


@contextmanager
def bound(gate: ActionSpeech) -> Iterator[ActionSpeech]:
    """*gate* is the turn's for everything run inside the block; when the
    block ends -- returned, failed, or stopped by the user -- its watchdog
    ends with it."""
    token = _CURRENT.set(gate)
    try:
        yield gate
    finally:
        gate.unwatch()
        _CURRENT.reset(token)


def current() -> Optional[ActionSpeech]:
    return _CURRENT.get()


def state() -> str:
    """The turn's gate state; CLEARED outside a turn (nothing to gate)."""
    gate = _CURRENT.get()
    return gate.state if gate is not None else CLEARED


async def cleared() -> None:
    gate = _CURRENT.get()
    if gate is not None:
        await gate.cleared()


def withhold(why: str) -> None:
    gate = _CURRENT.get()
    if gate is not None:
        gate.withhold(why)


def happened() -> None:
    gate = _CURRENT.get()
    if gate is not None:
        gate.happened()


def arm() -> None:
    gate = _CURRENT.get()
    if gate is not None:
        gate.arm()


async def acting() -> None:
    """An act of the running step was accepted (see the module docstring):
    called where acts leave from, never by a handler. NEVER raises."""
    gate = _CURRENT.get()
    if gate is not None:
        try:
            gate.acted()                                  # never waited for: the act's result goes back at once
        except Exception:  # noqa: BLE001 -- saying a line is never a reason an act fails
            logger.debug("[ActionSpeech] release on first act failed", exc_info=True)


def watch(cue: Optional[str] = None) -> None:
    gate = _CURRENT.get()
    if gate is not None:
        gate.watch(cue)


def unwatch() -> None:
    gate = _CURRENT.get()
    if gate is not None:
        gate.unwatch()


__all__ = ["CLEARED", "PENDING", "WITHHELD", "ActionSpeech", "acting", "arm", "bound", "cleared", "current",
           "happened", "progress_cue", "quiet_after_s", "state", "unwatch", "watch", "withhold", "WORKING"]
