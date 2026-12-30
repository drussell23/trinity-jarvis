"""
command_cancel - stopping a command its user talked over.

When the user interrupts JARVIS, the page stops the voice at once
(``frontend/src/utils/bargeIn``). Until now that was all that stopped: the
model kept writing the reply, the reply kept being voiced into a page that
had silenced it, and an agent kept working on a request the user had just
spoken over. This is the one authority that stops the COMMAND, keyed by the
id the command already carries (``backend.core.command_identity``).

Two kinds of work, stopped two ways:

* **Work with no effect on the world** -- the composer's stream from the
  model, the sentences voiced from it, the intent classification, checking
  who is speaking -- is *raced* (:func:`race`): it runs as a task the
  cancellation cancels at once, so the provider's HTTP stream is closed
  where it was waiting and nothing more is written or said.
* **Work that changes something** -- an agent sending a message, an app being
  opened -- is never aborted mid-flight: half a side effect is worse than a
  whole one. It is asked to stop at its next *safe point*
  (:func:`checkpoint`, between steps of the task orchestrator), what had
  already run is reported, and nothing after it starts.

A cancellation can arrive before its command does (the page reports every
command it silenced, and one may still be queued behind another on its
socket), more than once, after the command ended, or for an id nobody knows.
Each is answered honestly (:class:`CancelOutcome`) and none can stop another
command: the key is the command's own id, so a new command racing the
cancellation of the one it interrupted is never touched by it. How long an id
keeps its meaning is the window the processor's dedupe already uses
(``command_identity.request_id_window``).

``asyncio.CancelledError`` keeps its meaning throughout: a shutdown that
cancels the command's task propagates as before, and a stop is reported as
:class:`CommandInterrupted` -- an ``Exception``, so it can never be mistaken
for the event loop tearing a task down.

Why not ``backend/audio/barge_in_controller``'s cancel event: it is one event
per controller, set from the audio thread, reset per response and polled by
the host's own conversation loop, with no command identity on that path. It
answers "is JARVIS's voice being talked over right now" for the speakers of
the machine it runs on; this answers "stop THAT command" for any transport.
The host path can adopt a :class:`CancelToken` as its event (``cancelled`` /
``race``), not the other way round.
"""
from __future__ import annotations

import asyncio
import enum
import logging
import time
from dataclasses import dataclass
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Iterator, List, Optional, Set, Tuple, TypeVar

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


class CommandInterrupted(Exception):
    """The command was stopped by its user (not by the event loop)."""

    def __init__(self, reason: str = "") -> None:
        super().__init__(reason or "interrupted")
        self.reason = reason or "interrupted"


class CancelOutcome(str, enum.Enum):
    """What asking to stop a command did."""

    STOPPING = "stopping"   # it was running, and is now stopping
    ALREADY = "already"     # it had already been asked
    FINISHED = "finished"   # it had already ended: nothing left to stop
    PENDING = "pending"     # not seen yet: it stops the moment it starts
    INVALID = "invalid"     # no id given


def _discard(awaitable: Any) -> None:
    """Close a coroutine that will never be awaited (no "never awaited" warning)."""
    close = getattr(awaitable, "close", None)
    if asyncio.iscoroutine(awaitable) and callable(close):
        close()


class CancelToken:
    """The stop signal of one command."""

    def __init__(self, request_id: str) -> None:
        self.request_id = request_id
        self._cancelled = False
        self._reason = ""
        self.cancelled_at: Optional[float] = None
        self._abortable: Set["asyncio.Future[Any]"] = set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def reason(self) -> str:
        return self._reason

    def cancel(self, reason: str = "") -> bool:
        """Stop the command: abort its raced work now; its next safe point
        raises. False when it had already been stopped."""
        if self._cancelled:
            return False
        self._cancelled = True
        self._reason = reason or "interrupted"
        self.cancelled_at = time.monotonic()
        for task in list(self._abortable):
            task.cancel()
        return True

    def checkpoint(self) -> None:
        """A safe point: raise :class:`CommandInterrupted` if stopped."""
        if self._cancelled:
            raise CommandInterrupted(self._reason)

    async def race(self, awaitable: Awaitable[_T]) -> _T:
        """Run *awaitable* (work with no side effect) until it finishes or the
        command is stopped -- then it is cancelled where it waits and
        :class:`CommandInterrupted` is raised. A cancellation of the caller
        itself (shutdown) cancels the work and propagates unchanged."""
        if self._cancelled:
            _discard(awaitable)
            raise CommandInterrupted(self._reason)
        task = asyncio.ensure_future(awaitable)
        self._abortable.add(task)
        try:
            # wait(), not await task: the caller being cancelled must not be
            # confused with the work being cancelled by this token.
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.cancel()
            raise
        finally:
            self._abortable.discard(task)
        if task.cancelled():
            if self._cancelled:
                raise CommandInterrupted(self._reason)
            raise asyncio.CancelledError()
        error = task.exception()
        if error is not None:
            if self._cancelled:
                # The work failed BECAUSE it was cut off (a stream reporting
                # its closed connection): the stop is what happened.
                raise CommandInterrupted(self._reason) from error
            raise error
        return task.result()


class CancellationRegistry:
    """Every command that can be stopped, by its id. Bounded and expiring by
    the window a command id keeps its meaning (``request_id_window``)."""

    def __init__(self, window: Optional[Tuple[float, int]] = None) -> None:
        self._fixed_window = window
        self._running: Dict[str, CancelToken] = {}
        self._holders: Dict[str, int] = {}
        self._ended: "OrderedDict[str, float]" = OrderedDict()
        self._pending: "OrderedDict[str, Tuple[str, float]]" = OrderedDict()

    def _window(self) -> Tuple[float, int]:
        if self._fixed_window is not None:
            return self._fixed_window
        from backend.core.command_identity import request_id_window
        return request_id_window()

    def _prune(self) -> Tuple[float, int]:
        ttl, most = self._window()
        now = time.monotonic()
        for book in (self._ended, self._pending):
            while book:
                oldest = next(iter(book))
                stamp = book[oldest] if book is self._ended else book[oldest][1]
                if now - stamp <= ttl and len(book) <= most:
                    break
                del book[oldest]
        return ttl, most

    def begin(self, request_id: str) -> CancelToken:
        """The token of the command *request_id*, now running (stopped
        already when its cancellation arrived first)."""
        self._prune()
        token = self._running.get(request_id)
        if token is None:
            token = CancelToken(request_id)
            self._running[request_id] = token
            self._ended.pop(request_id, None)
            early = self._pending.pop(request_id, None)
            if early is not None:
                token.cancel(early[0])
                logger.info("[CommandCancel] %s was stopped before it started (%s)",
                            request_id, token.reason)
        self._holders[request_id] = self._holders.get(request_id, 0) + 1
        return token

    def is_running(self, token: CancelToken) -> bool:
        """Whether the command of *token* is still being carried out."""
        return self._running.get(token.request_id) is token

    def end(self, token: CancelToken) -> None:
        """The command of *token* has ended."""
        request_id = token.request_id
        if self._running.get(request_id) is not token:
            return
        left = self._holders.get(request_id, 1) - 1
        if left > 0:
            self._holders[request_id] = left
            return
        self._holders.pop(request_id, None)
        del self._running[request_id]
        self._ended[request_id] = time.monotonic()
        self._prune()

    def cancel(self, request_id: Optional[str], reason: str = "") -> CancelOutcome:
        """Ask the command *request_id* to stop."""
        if not request_id:
            return CancelOutcome.INVALID
        self._prune()
        token = self._running.get(request_id)
        if token is not None:
            outcome = CancelOutcome.STOPPING if token.cancel(reason) else CancelOutcome.ALREADY
        elif request_id in self._ended:
            outcome = CancelOutcome.FINISHED
        elif request_id in self._pending:
            outcome = CancelOutcome.ALREADY
        else:
            self._pending[request_id] = (reason or "interrupted", time.monotonic())
            self._prune()
            outcome = CancelOutcome.PENDING
        logger.info("[CommandCancel] %s -> %s (%s)", request_id, outcome.value, reason or "-")
        return outcome

    def stats(self) -> Dict[str, Any]:
        self._prune()
        return {"running": len(self._running), "ended": len(self._ended),
                "pending": len(self._pending)}


_REGISTRY: Optional[CancellationRegistry] = None


def get_cancellation_registry() -> CancellationRegistry:
    """The process-wide registry."""
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = CancellationRegistry()
    return _REGISTRY


def reset_cancellation_registry() -> None:
    """Testing seam."""
    global _REGISTRY
    _REGISTRY = None


#: The stop signal of the command being processed in this context, or None.
command_cancel: ContextVar[Optional[CancelToken]] = ContextVar("jarvis_command_cancel", default=None)


@contextmanager
def cancel_scope(request_id: Optional[str]) -> Iterator[Optional[CancelToken]]:
    """Run the enclosed processing as the stoppable command *request_id*
    (None: a command with no id, which nothing can address)."""
    token = get_cancellation_registry().begin(request_id) if request_id else None
    reset = command_cancel.set(token)
    try:
        yield token
    finally:
        command_cancel.reset(reset)
        if token is not None:
            get_cancellation_registry().end(token)


def current_cancel() -> Optional[CancelToken]:
    """The stop signal of the command in this context, or None."""
    return command_cancel.get()


def interrupted() -> bool:
    """Has the command in this context been stopped?"""
    token = command_cancel.get()
    return token is not None and token.cancelled


def checkpoint() -> None:
    """A safe point of the command in this context (see :meth:`CancelToken.checkpoint`)."""
    token = command_cancel.get()
    if token is not None:
        token.checkpoint()


async def race(awaitable: Awaitable[_T]) -> _T:
    """*awaitable*, stopped with the command in this context (see
    :meth:`CancelToken.race`); awaited plainly outside a command."""
    token = command_cancel.get()
    if token is None:
        return await awaitable
    return await token.race(awaitable)


async def race_iter(stream: AsyncIterator[_T]) -> AsyncIterator[_T]:
    """*stream*'s items, each wait for the next one raced with the command in
    this context (:func:`race`): a stop cuts the wait off where it is --
    inside the provider's read -- and raises :class:`CommandInterrupted`;
    a safe point precedes every item. The caller closes *stream* (it may
    still own it after this generator ends)."""
    token = command_cancel.get()
    source = stream.__aiter__()
    while True:
        if token is not None:
            token.checkpoint()
        pending = source.__anext__()
        try:
            item = await (token.race(pending) if token is not None else pending)
        except StopAsyncIteration:
            return
        yield item


def cancel_command(request_id: Optional[str], reason: str = "") -> CancelOutcome:
    """Ask the command *request_id* to stop (the process-wide registry)."""
    return get_cancellation_registry().cancel(request_id, reason)


#: Why a command stopped when its page reported the user talking over it.
REASON_BARGE_IN = "barge_in"
#: Why a reply was cut when the voice playing it went away (the audio daemon
#: or the link to it dropped; a line it was given was never played).
REASON_VOICE_LOST = "voice_lost"


@dataclass(frozen=True)
class Heard:
    """What the user HEARD of a stopped command's reply, word-precise -- the
    part that becomes the turn record (the rest was never said to them)."""

    text: str
    word_index: Optional[int] = None
    source: str = ""
    at: float = 0.0
    #: What had been handed to the voice and was NOT heard: the rest of the
    #: line it was cut in, then every line queued behind it.
    unsaid: str = ""
    #: The same, from the start of the line it was cut in -- what a speaker
    #: going on says (a line is taken up at its beginning, not mid-word).
    resay: str = ""
    #: Why the reply was cut: the user talked over it (``REASON_BARGE_IN``),
    #: or its voice went away (``REASON_VOICE_LOST``).
    reason: str = REASON_BARGE_IN


class HeardLedger:
    """Heard text by command id, kept for the window a command id keeps its
    meaning (``request_id_window``) -- long enough for the stopped command to
    read it as it unwinds, never longer."""

    def __init__(self, window: Optional[Tuple[float, int]] = None) -> None:
        self._fixed_window = window
        self._book: "OrderedDict[str, Heard]" = OrderedDict()

    def _window(self) -> Tuple[float, int]:
        if self._fixed_window is not None:
            return self._fixed_window
        from backend.core.command_identity import request_id_window
        return request_id_window()

    def _prune(self) -> None:
        ttl, most = self._window()
        now = time.monotonic()
        while self._book:
            oldest = next(iter(self._book))
            if now - self._book[oldest].at <= ttl and len(self._book) <= most:
                break
            del self._book[oldest]

    def note(self, request_id: str, text: str, *, word_index: Optional[int] = None, source: str = "",
             unsaid: str = "", resay: str = "", reason: str = REASON_BARGE_IN) -> Optional[Heard]:
        if not request_id:
            return None
        self._book.pop(request_id, None)
        record = Heard(str(text or ""), word_index, source, time.monotonic(),
                       str(unsaid or ""), str(resay or ""), str(reason or REASON_BARGE_IN))
        self._book[request_id] = record
        self._prune()
        return record

    def get(self, request_id: Optional[str]) -> Optional[Heard]:
        if not request_id:
            return None
        self._prune()
        return self._book.get(request_id)

    def forget(self, request_id: str) -> None:
        self._book.pop(request_id, None)


_HEARD = HeardLedger()

#: Told how a command's voice ended: ``listener(request_id, heard)`` -- *heard*
#: the record of a reply that was cut, None for one said to its end. Held
#: weakly: whoever keeps a command's exchange (the command processor) hears
#: it for as long as it lives, and is never kept alive by listening.
_VOICE_END: List[Any] = []


def on_voice_end(listener: Callable[[str, Optional[Heard]], None]) -> None:
    """Call *listener(request_id, heard)* each time a voice reports how a
    command's reply ended. A bound method is held weakly."""
    import weakref

    ref = weakref.WeakMethod(listener) if hasattr(listener, "__self__") else (lambda: listener)
    _VOICE_END.append(ref)


def _voice_ended(request_id: str, heard: Optional[Heard]) -> None:
    for ref in list(_VOICE_END):
        listener = ref()
        if listener is None:
            _VOICE_END.remove(ref)
            continue
        try:
            listener(request_id, heard)
        except Exception:  # noqa: BLE001 -- a voice's report never fails on who keeps it
            logger.debug("[cancel] a voice-end listener failed", exc_info=True)


def note_heard(request_id: Optional[str], text: str, *, word_index: Optional[int] = None,
               source: str = "", unsaid: str = "", resay: str = "", reason: str = REASON_BARGE_IN) -> None:
    """Record what the user heard of command *request_id*'s reply (a client
    that plays JARVIS's voice and tracked it word by word reports it) -- and,
    when the client knows it, what it had been given to say and did not
    (*unsaid*; *resay*: the same from the start of the line it was cut in).
    *reason*: why it was cut. Whoever keeps the exchange is told
    (:func:`on_voice_end`): the kept reply becomes what was heard."""
    if request_id:
        record = _HEARD.note(str(request_id), text, word_index=word_index, source=source, unsaid=unsaid,
                             resay=resay, reason=reason)
        if record is not None:
            _voice_ended(str(request_id), record)


def note_said(request_id: Optional[str]) -> None:
    """The voice said every line of command *request_id* to its end: its
    kept reply stands as written (:func:`on_voice_end` listeners are told)."""
    if request_id:
        _voice_ended(str(request_id), None)


def heard_record(request_id: Optional[str] = None) -> Optional[Heard]:
    """The whole record of what was heard of *request_id* (default: the
    command in this context) -- its text, and what was left unsaid -- or None
    when its voice reported nothing."""
    if request_id is None:
        from backend.core.command_identity import command_request_id
        request_id = command_request_id.get()
    return _HEARD.get(request_id)


def heard_text(request_id: Optional[str] = None, fallback: str = "") -> str:
    """What was heard of the command *request_id* (default: the command in
    this context) -- word-precise when its voice reported it, else *fallback*
    (what was handed to the voice, sentence by sentence)."""
    if request_id is None:
        from backend.core.command_identity import command_request_id
        request_id = command_request_id.get()
    h = _HEARD.get(request_id)
    return " ".join(h.text.split()) if h is not None else fallback


def forget_heard(request_id: Optional[str]) -> None:
    """Drop what was recorded as heard of *request_id*: a speaker about to
    say a line that supersedes it (a voice approval saying its code again)
    starts from nothing heard, so a barge-in on an EARLIER line is not read
    as what the user heard of this one."""
    if request_id:
        _HEARD.forget(str(request_id))


def reset_heard_ledger() -> None:
    """Testing seam."""
    global _HEARD
    _HEARD = HeardLedger()


def cancel_report(body: Any) -> Dict[str, Any]:
    """Stop the commands a page reports it silenced because its user talked
    over them (``POST /audio/barge-in``: ``{"requestIds": [...]}``). One
    outcome per distinct id, in the order given; an id that is not text is
    invalid.

    The body may also say what was HEARD of each (``"heard": {id:
    {"heard_text": str, "word_index": int}}``), which becomes the stopped
    command's turn record instead of every sentence it handed to the voice."""
    ids = body.get("requestIds") if isinstance(body, dict) else None
    if not isinstance(ids, list):
        return {"error": "invalid_request", "message": 'Body must be {"requestIds": [...]}.'}
    heard = body.get("heard") if isinstance(body.get("heard"), dict) else {}
    outcomes: Dict[str, str] = {}
    for raw in ids:
        key = str(raw) if isinstance(raw, (str, int)) and not isinstance(raw, bool) else ""
        if key not in outcomes:
            h = heard.get(key)
            if key and isinstance(h, dict) and isinstance(h.get("heard_text"), str):
                wi = h.get("word_index")
                note_heard(key, h["heard_text"], word_index=wi if isinstance(wi, int) else None,
                           source="barge_in_report")
            outcomes[key] = cancel_command(key, REASON_BARGE_IN).value
    return {"outcomes": outcomes}


__all__ = ["REASON_BARGE_IN", "REASON_VOICE_LOST", "CancelOutcome", "CancelToken", "CancellationRegistry", "CommandInterrupted",
           "Heard", "HeardLedger", "forget_heard", "heard_record", "heard_text", "note_heard", "note_said", "on_voice_end",
           "reset_heard_ledger",
           "cancel_command", "cancel_report", "cancel_scope", "checkpoint", "command_cancel", "current_cancel",
           "get_cancellation_registry", "interrupted", "race", "race_iter",
           "reset_cancellation_registry"]
