"""command_plane - one owner per command, whichever surface it was typed on.

The organism had two command tables (audit 2026-12-01): the harness's
(``harness._handle_repl_command`` -- what an attached ``ov`` cockpit reaches)
and the in-process REPL's (``SerpentREPL._dispatch_repl_command`` -- the
organism's own terminal). Seven verbs lived in both, each answered by a
different implementation depending on where it was typed:

* ``/risk`` from a cockpit reached a harness branch that was a bare ``pass``:
  the risk floor GATE reads could not be set from there, and nothing said so;
* ``/budget`` at the organism's terminal changed the ceiling SHOWN but not the
  one the cost tracker enforces;
* ``/plan approve <op>`` from a cockpit met the harness's own ``/plan``
  grammar (a usage error), and ``/plan on`` at the terminal met the plan-
  approval grammar ("unknown subcommand");
* ``/memory topics`` existed only at the terminal.

This module is the one table. A verb is :meth:`CommandRegistry.register`-ed
once, by its one owner; a second owner is refused at once
(:class:`DuplicateCommandOwnerError`), not discovered later as drift. Every
entrance asks the registry FIRST, with a :class:`CommandEnvelope` saying what
was typed and where; the answer is a :class:`CommandResult`. A registered
verb's owner prints through the organism's one output seam
(``harness._repl_print``), which renders on its terminal and mirrors to every
attached cockpit, so the same command says the same thing everywhere.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import contextvars
import inspect
import itertools
import logging
import threading
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Optional, Tuple

from backend.core.ouroboros.battle_test import command_line
from backend.core import ref_prefixes

logger = logging.getLogger(__name__)

#: Where a line was typed: the organism's own terminal, or an attached cockpit.
LOCAL, ATTACHED = "local", "attached"
ORIGINS: FrozenSet[str] = frozenset({LOCAL, ATTACHED})


class DuplicateCommandOwnerError(RuntimeError):
    """A verb was registered by a second owner: two answers to one command."""


@dataclass(frozen=True)
class CommandEnvelope:
    """One typed command: the line as typed, where it came from, and (for a
    cockpit) which attach session -- the answer goes back to that one."""

    line: str
    origin: str = LOCAL
    session: Optional[str] = None

    @property
    def verb(self) -> str:
        """The command form of the first word ("/risk"), lower case."""
        return command_line.verb_of(self.line)

    @property
    def args(self) -> str:
        """Everything after the verb, stripped."""
        parts = self.line.strip().split(None, 1)
        return parts[1] if len(parts) > 1 else ""                  # split on the stripped line: already bare


@dataclass(frozen=True)
class CommandResult:
    """What became of an envelope. ``handled``: a registered owner took it
    (else the entrance goes on to its other verbs). ``ok``: it ran to the
    end; ``error`` says why not."""

    handled: bool
    ok: bool = True
    error: str = ""


NOT_MINE = CommandResult(handled=False, ok=False)

#: An owner: called with the envelope; may be a coroutine function.
Handler = Callable[[CommandEnvelope], Any]


@dataclass(frozen=True)
class _Owned:
    handler: Handler
    owner: str


class CommandRegistry:
    """Verb -> its one owner (module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owned: Dict[str, _Owned] = {}

    def register(self, verb: str, handler: Handler, *, owner: str) -> None:
        """Make *owner* the one answer to *verb* ("/risk"). A verb already
        owned -- by anyone, the same owner included -- is refused: a second
        registration is a second answer."""
        name = str(verb or "").strip().lower()
        if not command_line.is_command(name) or len(name.split()) != 1 or name == command_line.PREFIX:
            raise ValueError(f"not a verb: {verb!r}")
        if not callable(handler):
            raise TypeError(f"{name}: the handler is not callable")
        with self._lock:
            held = self._owned.get(name)
            if held is not None:
                raise DuplicateCommandOwnerError(f"{name} is owned by {held.owner}; {owner} may not answer it too")
            self._owned[name] = _Owned(handler, str(owner))

    def owner_of(self, verb: str) -> Optional[str]:
        with self._lock:
            held = self._owned.get(str(verb or "").strip().lower())
        return held.owner if held is not None else None

    def verbs(self) -> FrozenSet[str]:
        with self._lock:
            return frozenset(self._owned)

    async def dispatch(self, envelope: CommandEnvelope) -> CommandResult:
        """Run *envelope* by its verb's owner. Not a registered verb (or not a
        command at all): :data:`NOT_MINE`, and the entrance goes on. A failing
        owner is said (logged) and reported, never raised; a cancellation
        propagates."""
        if not command_line.is_command(envelope.line):
            return NOT_MINE
        with self._lock:
            held = self._owned.get(envelope.verb)
        if held is None:
            return NOT_MINE
        try:
            outcome = held.handler(envelope)
            if inspect.isawaitable(outcome):
                await outcome
            return CommandResult(handled=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[CommandPlane] %s (%s) failed: %s", envelope.verb, held.owner, exc, exc_info=True)
            return CommandResult(handled=True, ok=False, error=f"{type(exc).__name__}: {exc}")


# -- lanes: how a command runs -----------------------------------------------------------------------
#
# Every typed line ran in its turn, and ``/ask`` waits on a provider for up to
# 30 s inside its turn: nothing typed after it ran until it ended -- ``/cancel``
# included (audit 2026-12-01). A command's LANE now says how it runs:
#
# * CONTROL (``control_fast``): the moment it is typed, never behind anything;
# * BACKGROUND (``background_cancellable``): as its own task (:class:`BackgroundCommands`),
#   so nothing waits behind it, stopped by ``/cancel`` (the cancellation reaches the
#   provider call it awaits, which ends that stream);
# * SERIAL: everything else, in its turn, as before (``/pause`` then ``/status`` stay ordered).

SECTION = "command_plane"
CONTROL, BACKGROUND, SERIAL = "control_fast", "background_cancellable", "serial"
_said_missing = False


def policy() -> Optional[Dict[str, Any]]:
    """``command_plane``: ``lanes`` {control_fast, background_cancellable}: lists of
    commands; ``background.max_per_session`` >= 1. None when it does not hold --
    then every command is SERIAL, as before lanes, and that is said once."""
    global _said_missing
    try:
        from backend.core import policy_file
        found = policy_file.section(SECTION)
        lanes = found["lanes"]
        out: Dict[str, FrozenSet[str]] = {}
        for lane in (CONTROL, BACKGROUND):
            verbs = lanes[lane]
            if not isinstance(verbs, list) or not all(isinstance(v, str) and command_line.is_command(v)
                                                       for v in verbs):
                raise ValueError(f"lanes.{lane} is a list of /commands")
            out[lane] = frozenset(v.strip().lower() for v in verbs)
        if out[CONTROL] & out[BACKGROUND]:
            raise ValueError(f"in both lanes: {sorted(out[CONTROL] & out[BACKGROUND])}")
        cap = found["background"]["max_per_session"]
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise ValueError("background.max_per_session is a whole number from 1")
        return {"lanes": out, "max_per_session": cap}
    except Exception as exc:  # noqa: BLE001
        if not _said_missing:
            _said_missing = True
            logger.warning("[CommandPlane] %s does not hold (%s): every command runs in its turn", SECTION, exc)
        return None


def lane_of(line: object, found: Optional[Dict[str, Any]] = None) -> str:
    """The lane *line*'s command runs in (a plain line, or no policy: SERIAL)."""
    if not command_line.is_command(line):
        return SERIAL
    found = policy() if found is None else found
    if found is None:
        return SERIAL
    verb = command_line.verb_of(line)
    for lane in (CONTROL, BACKGROUND):
        if verb in found["lanes"][lane]:
            return lane
    return SERIAL


#: Set inside a background command's own task: the line it runs is already in
#: its lane, so the entrance it passes through runs it inline, not again.
_IN_BACKGROUND: contextvars.ContextVar = contextvars.ContextVar("command_plane_in_background", default=None)


def in_background() -> bool:
    return _IN_BACKGROUND.get() is not None


@dataclass(frozen=True)
class Running:
    task_id: str
    session: Optional[str]
    line: str


class BackgroundCommands:
    """The background lane's running commands, by the surface that typed them
    (an attach session, or None for the organism's own terminal)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._running: Dict[str, Tuple[Running, "asyncio.Future[Any]"]] = {}

    def start(self, session: Optional[str], line: str, run: Callable[[], Awaitable[Any]], *,
              limit: int) -> Tuple[Optional[str], str]:
        """Start *run* as its own task. ``(task_id, "")``, or ``(None, why)``
        when this surface already runs *limit* of them. On the event loop."""
        with self._lock:
            mine = [r for r, _ in self._running.values() if r.session == session]
            if len(mine) >= limit:
                return None, (f"{len(mine)} background commands are already running here "
                              f"({', '.join(r.task_id for r in mine)}): /cancel one, or wait")
            task_id = f"{ref_prefixes.BACKGROUND_COMMAND}{next(self._ids)}"
            record = Running(task_id, session, line)

        async def body() -> None:
            token = _IN_BACKGROUND.set(task_id)
            try:
                await run()
            except asyncio.CancelledError:
                pass                                  # stopped by /cancel: said by the canceller
            except Exception:  # noqa: BLE001
                logger.warning("[CommandPlane] background %s (%s) failed", task_id, line, exc_info=True)
            finally:
                _IN_BACKGROUND.reset(token)
                with self._lock:
                    self._running.pop(task_id, None)
        task = asyncio.ensure_future(body())
        with self._lock:
            self._running[task_id] = (record, task)
        return task_id, ""

    def running(self, session: Optional[str]) -> List[Running]:
        with self._lock:
            return [r for r, _ in self._running.values() if r.session == session]

    def cancel(self, session: Optional[str], task_id: str = "") -> List[Running]:
        """Stop this surface's background commands (or just *task_id*, if it is
        this surface's): what was stopped. Another surface's are not touched."""
        with self._lock:
            chosen = [(r, t) for r, t in self._running.values()
                      if r.session == session and (not task_id or r.task_id == task_id)]
            for record, _ in chosen:
                # Stopped now: no longer running, though its task still unwinds --
                # a second /cancel must not report it again, nor the cap count it.
                self._running.pop(record.task_id, None)
        for _, task in chosen:
            task.cancel()
        return [r for r, _ in chosen]


_BACKGROUND = BackgroundCommands()


def background() -> BackgroundCommands:
    """The organism's background lane (one per process)."""
    return _BACKGROUND


_ACTIVE: Optional[CommandRegistry] = None
_ACTIVE_LOCK = threading.Lock()


def install(registry: CommandRegistry) -> None:
    """The organism's registry, for every entrance in this process."""
    global _ACTIVE
    with _ACTIVE_LOCK:
        _ACTIVE = registry


def active() -> Optional[CommandRegistry]:
    """The organism's registry; None before the organism made one."""
    with _ACTIVE_LOCK:
        return _ACTIVE


def reset_for_tests() -> None:
    global _ACTIVE, _BACKGROUND, _said_missing
    with _ACTIVE_LOCK:
        _ACTIVE = None
    _BACKGROUND = BackgroundCommands()
    _said_missing = False


__all__ = ["ATTACHED", "BACKGROUND", "BackgroundCommands", "CONTROL", "CommandEnvelope", "CommandRegistry",
           "CommandResult", "DuplicateCommandOwnerError", "LOCAL", "NOT_MINE", "ORIGINS", "Running", "SERIAL",
           "SECTION", "active", "background", "in_background", "install", "lane_of", "policy", "reset_for_tests"]
