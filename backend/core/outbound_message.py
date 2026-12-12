"""
outbound_message - every message JARVIS sends to another person, signed.

WHY
---
2026-11-14 00:57, "message Zach on WhatsApp saying testing jarvis": the
message reached Zach as "testing jarvis" -- nothing told him JARVIS had sent
it. The signature existed (``JARVIS_MSG_SIGNATURE``), but only one old HUD
entry applied it, by finding "saying ..." in a goal's text with a regex; the
voice path, the one in use, never did.

WHAT
----
The one place a message to another person is shaped before it leaves:

* :func:`signature` -- ``JARVIS_MSG_SIGNATURE`` from the environment (the
  operator's ``.env``); no signature text lives in code. Unset or empty, a
  message is REFUSED (:class:`UnsignedMessage`) rather than sent unsigned.
* :func:`sign` -- the text with the signature after it, once (signing a
  signed text changes nothing).
* :func:`signed_goal` -- a planned step that sends a message, rewritten so
  whatever carries it out (the hands, or work by sight) writes the signed
  text: the message where the step quotes it, else said at the end.
* :func:`allowing` / :func:`as_sent` -- the messages the command in this
  context may send (audited, approved where they had to be:
  ``backend.core.intent_audit`` via the task orchestrator); text the hands
  are about to type that IS one of them goes out signed, however the brain
  wrote it -- the last point before the keystrokes reach the app.
* :func:`claim` / :func:`mark_typed` -- each of those messages is typed ONCE.
  2026-11-14 07:07, "send messages to Zach on WhatsApp saying texting": the
  hands typed "texting" and pressed Return three times in four turns -- the
  window they read after each send did not yet show it, and nothing knew a
  send had already happened. A message is typed at most once per command; a
  second attempt is refused before any keystroke, said as "already sent".
  A type that did not happen (the app refused it) does not count.
"""
from __future__ import annotations

import os
import re
import unicodedata
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterator, List, Optional, Sequence, Set, Tuple

SIGNATURE_ENV = "JARVIS_MSG_SIGNATURE"


class UnsignedMessage(RuntimeError):
    """A message cannot be signed: no signature is configured."""


class AlreadySent(RuntimeError):
    """The message was already typed once for this command: never twice."""


@dataclass(frozen=True)
class Outbound:
    """A message to another person: what, to whom, through which app."""

    text: str
    recipient: str = ""
    app: str = ""
    #: The person in Contacts the message is bound to (``recipient_resolution``):
    #: its id, and the handles it is addressed to. Empty: not bound (an app
    #: whose recipients are not people in Contacts).
    contact_id: str = ""
    handles: Tuple[str, ...] = ()

    def bound_to(self, person: Any) -> "Outbound":
        """This message, addressed to *person* (a ``contact_resolver.Person``):
        its full name, its id, its handles."""
        return replace(self, recipient=str(getattr(person, "name", "") or self.recipient),
                       contact_id=str(getattr(person, "id", "") or ""),
                       handles=tuple(getattr(person, "handles", ()) or ()))

    def preview(self) -> str:
        """What the user is asked to approve, and what is reported: the exact
        text that would leave. Never raises -- with no signature configured
        it says the message will not be sent."""
        where = f" in {self.app}" if self.app else ""
        to = f" to {self.recipient}" if self.recipient else ""
        try:
            return f'Send "{sign(self.text)}"{to}{where}'
        except UnsignedMessage as exc:
            return f'Send "{self.text}"{to}{where} -- it will not be sent: {exc}'


def signature() -> str:
    """The signature every message ends with ("" when none is configured)."""
    return (os.environ.get(SIGNATURE_ENV) or "").strip()


def plain(text: str) -> str:
    """Text compared as a person reads it: case folded, punctuation, symbols
    and invisible marks dropped, spaces collapsed."""
    kept = "".join(c if unicodedata.category(c)[0] in "LN" else " " for c in str(text or "").casefold())
    return " ".join(kept.split())


def is_signed(text: str) -> bool:
    mark = signature()
    return bool(mark) and str(text or "").rstrip().endswith(mark)


def sign(text: str) -> str:
    """*text* with the signature after it, once. UnsignedMessage when no
    signature is configured -- nothing goes out unsigned."""
    mark = signature()
    if not mark:
        raise UnsignedMessage(f"{SIGNATURE_ENV} is not set, so JARVIS does not send messages")
    body = str(text or "").rstrip()
    return body if body.endswith(mark) else f"{body} {mark}"


def signed_goal(goal: str, message: Outbound) -> str:
    """*goal* (a planned step that sends *message*) rewritten to send the
    signed text: where the goal quotes the message, the quote is replaced;
    otherwise the exact text to send is said at the end."""
    signed = sign(message.text)
    if signature() in goal:
        return goal
    body = message.text.strip()
    for quote_open, quote_close in (('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’")):
        quoted = f"{quote_open}{body}{quote_close}"
        if quoted in goal:
            return goal.replace(quoted, f"{quote_open}{signed}{quote_close}", 1)
    found = re.search(re.escape(body), goal, re.IGNORECASE) if body else None
    if found:
        return goal[:found.start()] + signed + goal[found.end():]
    return f'{goal.rstrip()} The message text, exactly: "{signed}"'


#: The messages the command in this context may send, approved where they
#: had to be. Set by the task orchestrator once its plan is audited.
_ALLOWED: ContextVar[Tuple[Outbound, ...]] = ContextVar("jarvis_outbound_allowed", default=())
#: The messages typed already, per COMMAND (its request id): a planner that
#: tries again runs a new plan under the same command, and a message sent in
#: the first is not sent by the second. Bounded to the commands still within
#: the window a command id keeps its meaning (``command_identity``).
_TYPED: "OrderedDict[str, Set[Tuple[str, str, str]]]" = OrderedDict()


def _typed_memory() -> int:
    try:
        return max(1, int(os.environ.get("JARVIS_OUTBOUND_TYPED_MEMORY", "") or 256))
    except ValueError:
        return 256


def _identity(message: Outbound) -> Tuple[str, str, str]:
    # A bound message is the same message only to the same PERSON.
    return plain(message.text), message.contact_id or plain(message.recipient), plain(message.app)


def _typed() -> Optional[Set[Tuple[str, str, str]]]:
    """What this command typed already (None outside a command)."""
    from backend.core.command_identity import command_request_id

    rid = command_request_id.get()
    if not rid:
        return None
    if rid not in _TYPED:
        _TYPED[rid] = set()
        while len(_TYPED) > _typed_memory():
            _TYPED.popitem(last=False)
    return _TYPED[rid]


@contextmanager
def allowing(messages: Sequence[Outbound]) -> Iterator[None]:
    """Run the enclosed steps with *messages* as the ones they may send --
    each at most once for the command."""
    token = _ALLOWED.set(tuple(messages))
    try:
        yield
    finally:
        _ALLOWED.reset(token)


def allowed() -> Tuple[Outbound, ...]:
    return _ALLOWED.get()


def _matches(text: str) -> List[int]:
    """Every allowed message *text* is (however written, signed or not): the
    same words may be approved for more than one person."""
    wanted = plain(text)
    if not wanted:
        return []
    return [index for index, message in enumerate(allowed())
            if plain(message.text) and wanted in (plain(message.text), plain(sign(message.text)))]


def _match(text: str) -> Optional[int]:
    """Which allowed message *text* is (the first, when several are)."""
    found = _matches(text)
    return found[0] if found else None


def as_sent(text: str) -> str:
    """The text the hands type, as it may leave: a message this command may
    send goes out signed (however the brain wrote it -- with or without the
    signature, in any case or punctuation); any other text is unchanged."""
    index = _match(text)
    return text if index is None else sign(allowed()[index].text)


def claim(text: str, fits: Optional[Callable[[Outbound], bool]] = None) -> Tuple[str, Optional[Outbound]]:
    """:func:`as_sent`, and which allowed message it is (None: not one).
    When the same words were approved for several people: one not typed yet,
    and of those the one *fits* accepts (the person whose conversation is
    open). AlreadySent when every one was typed already for this command."""
    found = _matches(text)
    if not found:
        return text, None
    typed = _typed()
    messages = [allowed()[i] for i in found]
    fresh = [m for m in messages if typed is None or _identity(m) not in typed] or messages
    message = next((m for m in fresh if fits is not None and fits(m)), fresh[0])
    if typed is not None and _identity(message) in typed:
        raise AlreadySent(f'"{message.text}" was already typed and sent'
                          + (f" to {message.recipient}" if message.recipient else "")
                          + " -- a message is sent once; look at the conversation instead")
    return sign(message.text), message


def pending() -> Tuple[Outbound, ...]:
    """The messages this command may send that are not typed yet."""
    typed = _typed()
    return tuple(m for m in allowed() if typed is None or _identity(m) not in typed)


def mark_typed(message: Optional[Outbound]) -> None:
    """*message* was typed into the app (successfully) for this command."""
    typed = _typed()
    if message is not None and typed is not None:
        typed.add(_identity(message))


def reset_for_tests() -> None:
    _TYPED.clear()


__all__ = ["AlreadySent", "Outbound", "SIGNATURE_ENV", "UnsignedMessage", "allowed", "allowing", "as_sent",
           "claim", "is_signed", "mark_typed", "pending", "plain", "reset_for_tests", "sign", "signature", "signed_goal"]
