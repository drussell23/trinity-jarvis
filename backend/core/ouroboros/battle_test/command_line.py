"""command_line - what a line typed into O+V is: a command only when it starts with "/".

The cockpit took bare words as commands (audit 2026-12-01): ``stop`` shut
O+V down for every cockpit, ``undo`` reverted its last commit, "remember to
rerun the tests" became a stored preference, "plan out the auth refactor"
printed a usage error -- a sentence a person typed was read as an order it
never was, with nothing said. Each verb had grown a bare alias, in two
dispatchers (the harness and the in-process REPL), so no one place decided.

This module is that one place: a line is a COMMAND only when it starts with
:data:`PREFIX`; anything else is plain text -- a turn of a ``/session``, the
chat bridge, a gate answer -- and never runs a verb. A plain line whose
first word names a verb is not run either: the person is told the command
form instead (:func:`said_instead`). Commands that cannot be taken back ask
to be typed again (:class:`Confirmations`, ``cockpit_commands`` in the
policy).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

PREFIX = "/"
SECTION = "cockpit_commands"


def is_command(line: object) -> bool:
    """Is *line* a command (it starts with :data:`PREFIX`)?"""
    return str(line or "").lstrip().startswith(PREFIX)


def verb_of(line: object) -> str:
    """The verb a line names, lower case and with :data:`PREFIX` -- the
    first word of a command, or the command form of a plain line's first
    word ("stop now" -> "/stop"); "" for an empty line."""
    words = str(line or "").strip().split()
    if not words:
        return ""
    first = words[0].lower()
    return first if first.startswith(PREFIX) else PREFIX + first


def said_instead(line: object, known: Callable[[str], bool]) -> str:
    """What to tell a person whose PLAIN line begins with a verb's name
    (*known* answers whether a command form is a verb): the command form to
    type; "" when its first word names no verb (nothing to say -- it is just
    text) or it is a command already."""
    if is_command(line):
        return ""
    verb = verb_of(line)
    try:
        return f"'{verb[1:]}' was not run: commands start with {PREFIX}. Type {verb} to run it." \
            if verb and known(verb) else ""
    except Exception:  # noqa: BLE001
        return ""


def rule() -> str:
    """This module's rule in the words every hint states it: the cockpit's
    greeting, its prompt hints and the organism's own greeting read it here,
    so none of them can describe a cockpit that takes bare words as commands
    (they all did, after #71222 made it untrue)."""
    return f"commands start with {PREFIX}, anything else is just talk"


def policy() -> Optional[Dict[str, Any]]:
    """``cockpit_commands``: ``confirm`` (the commands that are typed twice)
    and ``confirm_within_s``; None when it does not hold (then every such
    command is asked twice with no window: it is never run, said)."""
    try:
        from backend.core import policy_file
        found = policy_file.section(SECTION)
        confirm = found["confirm"]
        within = float(found["confirm_within_s"])
        if not isinstance(confirm, list) or not all(isinstance(c, str) and is_command(c) for c in confirm) \
                or within <= 0:
            raise ValueError("confirm is a list of /commands, confirm_within_s above zero")
        return {"confirm": frozenset(c.strip().lower() for c in confirm), "confirm_within_s": within}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[CommandLine] %s does not hold (%s): commands that ask twice are not run", SECTION, exc)
        return None


class Confirmations:
    """A command that cannot be taken back runs only when the SAME person
    types the SAME line again within the window (module docstring)."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._asked: Dict[Tuple[str, str], float] = {}

    def needs(self, line: str, found: Optional[Dict[str, Any]]) -> bool:
        """Does *line*'s verb ask to be typed twice? With no policy every
        command it would have named is held (it cannot be confirmed)."""
        return found is None or verb_of(line) in found["confirm"]

    def confirmed(self, line: str, who: str, found: Optional[Dict[str, Any]]) -> bool:
        """True when *who* typed this exact *line* within the window and now
        again (the second typing runs it, and the request is spent); else the
        request is noted and False. With no policy: False, always."""
        if found is None:
            return False
        key, now = (str(who or ""), " ".join(str(line).split()).lower()), self._clock()
        self._asked = {k: at for k, at in self._asked.items() if now - at <= found["confirm_within_s"]}
        if key in self._asked:
            del self._asked[key]
            return True
        self._asked[key] = now
        return False


__all__ = ["Confirmations", "PREFIX", "SECTION", "is_command", "policy", "rule", "said_instead", "verb_of"]
