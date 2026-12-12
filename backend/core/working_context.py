"""
working_context - the one context a command's brains and senses share.

WHY
---
Each part of JARVIS that reasons about a command was given its own view of
the user. The fast brain and the deep brain read the turn's notes
(``voice_two_brain.VoiceTurn.notes``), whose memory part was recalled by the
turn itself. Sight (``vision.lean_loop``) was handed a goal -- a sentence the
deep brain wrote -- and nothing else: asked "which of these is my flight",
it could not know the user has one to Madrid on Friday. A command on any
other path recalled nothing at all.

WHAT
----
One :class:`WorkingContext` per command, opened where every command runs
(``UnifiedCommandProcessor.process_command``) and carried by the task's own
context, so whatever the command starts -- a brain, a step, a look at the
screen, a task left running on JARVIS's display -- reads the SAME thing:

* :meth:`WorkingContext.memory_notes` -- what memory gives this command:
  what stands about the user, then what earlier conversations bear on the
  request (``voice_memory.context_parts``).
* :meth:`WorkingContext.about_user` -- the standing part alone, for a sense
  that needs to know whose screen it is looking at, not the whole history.

Memory is asked ONCE per command, the first time anything asks, and every
reader waits on that one answer: nothing is recalled twice, and a command
that never asks costs nothing. The answer is bounded by memory's own budget
(``JARVIS_MEMORY_RECALL_TIMEOUT_S``) and never raises: a sense that cannot
be told about the user works as it did before.

What the senses WRITE goes where it always went -- the store, through its
one scrubber (turns, activities, the ways that worked, found facts) -- and is
what the next command's context is read from.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional, Tuple

logger = logging.getLogger(__name__)


class WorkingContext:
    """What one command's brains and senses know together."""

    def __init__(self, request: str, *, before: Optional[float] = None) -> None:
        #: What the user said.
        self.request = str(request or "")
        #: When the conversation in front of the brains began: memory gives
        #: only what is older (the rest is already being read).
        self.before = before
        self._parts: Optional["asyncio.Future[Tuple[str, str]]"] = None

    async def _read(self) -> Tuple[str, str]:
        try:
            from backend.core.voice_memory import get_voice_memory
            return await get_voice_memory().context_parts(self.request, before=self.before)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- a command never fails on its memory
            logger.debug("[WorkingContext] memory not read: %r", exc)
            return "", ""

    async def _memory(self) -> Tuple[str, str]:
        """``(about the user, what bears on the request)`` -- asked of
        memory once; every reader waits on the same answer. A reader that is
        cancelled does not take the answer from the others."""
        if self._parts is None or (self._parts.done() and self._parts.cancelled()):
            self._parts = asyncio.ensure_future(self._read())
        return await asyncio.shield(self._parts)

    async def memory_notes(self) -> str:
        """Everything memory gives this command, as the brains read it."""
        return "\n\n".join(part for part in await self._memory() if part)

    async def about_user(self) -> str:
        """What stands about the user, alone ("" when nothing does)."""
        return (await self._memory())[0]


_current: ContextVar[Optional[WorkingContext]] = ContextVar("jarvis_working_context", default=None)


@contextmanager
def scope(request: str, *, before: Optional[float] = None) -> Iterator[WorkingContext]:
    """Run the enclosed command with one working context. Opening it reads
    nothing: memory is asked when the first reader asks."""
    context = WorkingContext(request, before=before)
    token = _current.set(context)
    try:
        yield context
    finally:
        _current.reset(token)


def current() -> Optional[WorkingContext]:
    """The command's working context, or None outside a command."""
    return _current.get()


async def memory_notes(request: str = "", *, before: Optional[float] = None) -> str:
    """What memory gives the command in this context -- or, outside one (a
    turn run on its own), what it gives *request*. Never raises."""
    context = _current.get() or WorkingContext(request, before=before)
    return await context.memory_notes()


async def memory_parts(request: str = "", *, before: Optional[float] = None) -> Tuple[str, str]:
    """:func:`memory_notes` as its two parts, ``(what stands about the user,
    what bears on this request)``: the first changes only when a fact does
    (a prompt keeps it ahead of what changes every turn,
    ``core.prompt_layout``), the second with every request. Never raises."""
    context = _current.get() or WorkingContext(request, before=before)
    return await context._memory()


async def about_user() -> str:
    """What stands about the user, for a sense at work inside a command;
    "" outside one (nothing is recalled for work nobody asked for)."""
    context = _current.get()
    return await context.about_user() if context is not None else ""


__all__ = ["WorkingContext", "about_user", "current", "memory_notes", "memory_parts", "scope"]
