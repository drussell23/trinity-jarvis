"""
recipient_resolution - who a message is for, settled before anyone is asked.

WHY
---
2026-11-17, 08:25: the user said "messages Brenden, saying thank you"; speech
recognition heard "messages branded". The planner wrote "send thank you to
Brandon", the approval asked about "Brandon", the user approved -- and the
hands, in Messages, picked "Brandon Chavira" and sent it. Nothing had ever
asked the user's address book who "Brandon" was, nothing compared it with
the word the user actually said, and nothing tied the approval to a person:
the name was a string the model wrote, carried to the end.

WHAT
----
:func:`resolve` answers, for the recipient a plan names and the words the
user said, one of:

* ``RESOLVED`` -- exactly one person in Contacts whose name the user SAID (a
  first, last or full name among their words, however split: ``name_key``).
  The message is bound to that person (id, full name, handles).
* ``AMBIGUOUS`` -- not that. The nearest people -- by sound (Double
  Metaphone, the encoder the voice commands already use) or spelling
  (rapidfuzz) to the word the user said and to the name the plan wrote -- are
  offered, and the user is asked which. A name the user did not say is never
  taken for one they did ("branded" is not Brandon, nor Brenden, until the
  user says so), even when only one person is near.
* ``UNKNOWN`` -- nobody near: the user is asked to say the name.
* ``UNAVAILABLE`` -- Contacts could not be read: nothing is sent on a guess.

Which apps address people from Contacts (``JARVIS_CONTACT_ADDRESSED_APPS``):
a message in another app keeps its name as written (its approval says it).

Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

RESOLVED = "resolved"
AMBIGUOUS = "ambiguous"
UNKNOWN = "unknown"
UNAVAILABLE = "unavailable"

_HANDLE = re.compile(r"^\+?[\d\s().-]{6,}$|^[^@\s]+@[^@\s]+\.[^@\s]+$")


def phone_digits_min() -> int:
    """The fewest digits a phone number is compared on
    (``JARVIS_RECIPIENT_PHONE_DIGITS_MIN``): a national number is the same
    as its international form ("(555) 000-0002" is "+1 555 000 0002")."""
    return int(_number("JARVIS_RECIPIENT_PHONE_DIGITS_MIN", 7, 4, 15))


def same_handle(a: str, b: str) -> bool:
    """Are *a* and *b* one address: an email however cased, or a phone
    number however written (spacing, punctuation, with or without its
    country code)."""
    a, b = (a or "").strip().casefold(), (b or "").strip().casefold()
    if not a or not b:
        return False
    if "@" in a or "@" in b:
        return a == b
    da, db = re.sub(r"\D", "", a), re.sub(r"\D", "", b)
    if not _HANDLE.match(a) or not _HANDLE.match(b) or min(len(da), len(db)) < phone_digits_min():
        return False
    return da.endswith(db) or db.endswith(da)


def _number(name: str, default: float, low: float, high: float) -> float:
    try:
        return min(high, max(low, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def similarity_floor() -> float:
    """How alike in spelling (0..1) a name must be to a word the user said to
    be offered (``JARVIS_RECIPIENT_SIMILARITY_MIN``); a name that SOUNDS the
    same is offered whatever its spelling."""
    return _number("JARVIS_RECIPIENT_SIMILARITY_MIN", 0.7, 0.0, 1.0)


def suggestions_offered() -> int:
    """How many people a question names at most (``JARVIS_RECIPIENT_SUGGESTIONS``)."""
    return int(_number("JARVIS_RECIPIENT_SUGGESTIONS", 3, 1, 10))


def contact_addressed_apps() -> Tuple[str, ...]:
    """Apps whose recipients are people in Contacts, and whose window is
    named after the open conversation (``JARVIS_CONTACT_ADDRESSED_APPS``,
    comma-separated; Messages: its window bears the conversation's name --
    measured 2026-11-17)."""
    raw = os.environ.get("JARVIS_CONTACT_ADDRESSED_APPS")
    names = raw.split(",") if raw is not None else ["Messages"]
    return tuple(n.strip() for n in names if n.strip())


def addresses_contacts(app: str) -> bool:
    from backend.core.action_contract import names_match

    return bool(app) and any(names_match(app, known) for known in contact_addressed_apps())


#: How a contact-addressed app opens the conversation with one handle
#: (``JARVIS_CONVERSATION_URLS``: a JSON object, app -> template with
#: ``{handle}``). Messages: ``imessage://<handle>`` -- measured 2026-11-18:
#: ``open -g`` of it switched the open conversation in 0.39 s, the user's
#: front app and Space unchanged.
_CONVERSATION_URLS = {"Messages": "imessage://{handle}"}


def conversation_urls() -> dict:
    raw = (os.environ.get("JARVIS_CONVERSATION_URLS") or "").strip()
    if not raw:
        return dict(_CONVERSATION_URLS)
    try:
        import json
        given = json.loads(raw)
        if isinstance(given, dict):
            return {str(k): str(v) for k, v in given.items() if "{handle}" in str(v)}
    except ValueError:
        pass
    logger.warning("[Recipient] JARVIS_CONVERSATION_URLS is not a JSON object of templates with {handle}; "
                   "using the defaults")
    return dict(_CONVERSATION_URLS)


def conversation_url(app: str, handle: str) -> str:
    """The address that opens *app*'s conversation with *handle* ('' when the
    app has none, or the handle is not a phone number or an email): a phone
    number as ``+`` and digits, an email as written."""
    from urllib.parse import quote

    from backend.core.action_contract import names_match

    handle = (handle or "").strip()
    if not _HANDLE.match(handle):
        return ""
    if "@" not in handle:
        handle = ("+" if handle.startswith("+") else "") + re.sub(r"\D", "", handle)
    template = next((t for name, t in conversation_urls().items() if names_match(app, name)), "")
    return template.replace("{handle}", quote(handle, safe="+@")) if template else ""


@dataclass(frozen=True)
class Resolution:
    state: str
    #: The person the message is bound to (RESOLVED).
    person: Optional[object] = None
    #: The people offered (AMBIGUOUS), nearest first.
    candidates: Tuple[object, ...] = ()
    #: What the user said that was taken for the name ("" when unknown).
    heard: str = ""
    #: The question for the user when it is not RESOLVED.
    question: str = ""


def _words(text: str) -> List[str]:
    from backend.core.outbound_message import plain

    return plain(text).split()


def _alike(a: str, b: str) -> float:
    """How alike two single words are (``spoken_names.alike``: the one rule
    every name an action acts on is compared by)."""
    from backend.core.spoken_names import alike

    return alike(a, b)


def _name_tokens(person: object) -> List[str]:
    return _words(getattr(person, "name", ""))


def _said(person: object, said: Sequence[str], words: str) -> bool:
    """Did the user's words name *person*: its full name, or one of its
    names as a word of theirs -- however speech split it ("mary ann" is
    "Maryann": the same name key, ``action_contract.name_key``)."""
    from backend.core.action_contract import mentions, name_key

    if mentions(words, getattr(person, "name", "")):
        return True
    spoken = {name_key(" ".join(said[i:j])) for i in range(len(said)) for j in (i + 1, i + 2, i + 3)
              if j <= len(said)}
    return any(name_key(token) in spoken for token in _name_tokens(person))


def _spoken_forms(recipient: str, said: Sequence[str]) -> List[str]:
    """The words of the user that the plan's recipient was read from: the
    recipient's own words when the user said them, and every word of the
    user's that is like one of them ("branded" for "Brandon")."""
    planned = _words(recipient)
    forms = [w for w in planned if w in said]
    floor = similarity_floor()
    forms += [w for w in said if w not in forms and any(_alike(w, p) >= floor for p in planned)]
    return forms


def resolve_in(people: Optional[Iterable[object]], recipient: str, words: str) -> Resolution:
    """:func:`resolve` against a directory already read (None: unreadable).
    Pure: no I/O."""
    recipient = (recipient or "").strip()
    if people is None:
        return Resolution(UNAVAILABLE, question=(f"I couldn't read your contacts to check who {recipient or 'it'} "
                                                 "is, so I didn't send it."))
    people = list(people)
    said = _words(words)
    if _HANDLE.match(recipient):
        owner = [p for p in people if any(same_handle(recipient, h) for h in getattr(p, "handles", ()))]
        if len(owner) == 1:
            return Resolution(RESOLVED, person=owner[0], heard=recipient)
    named = [p for p in people if _said(p, said, words)]
    if len(named) > 1:
        # Several people have a name the user said ("Sam"): the one whose
        # EVERY name they said ("Sam Lee") is meant; the plan's reading never
        # decides -- only the user's words do.
        whole = [p for p in named if set(_name_tokens(p)) <= set(said)]
        if len(whole) == 1:
            named = whole
    if len(named) == 1:
        return Resolution(RESOLVED, person=named[0], heard=getattr(named[0], "name", ""))
    forms = _spoken_forms(recipient, said)
    heard = " ".join(w for w in forms if w not in _words(recipient)) or " ".join(forms) or recipient
    if len(named) > 1:
        offered = sorted(named, key=lambda p: getattr(p, "name", ""))[:suggestions_offered()]
        return Resolution(AMBIGUOUS, candidates=tuple(offered), heard=heard,
                          question=_question(heard, offered, len(named), shared=True))
    floor = similarity_floor()
    scored: List[Tuple[float, str, object]] = []
    for person in people:
        tokens = _name_tokens(person)
        best = max((_alike(form, token) for form in forms + _words(recipient) for token in tokens), default=0.0)
        if best >= floor:
            scored.append((best, getattr(person, "name", ""), person))
    scored.sort(key=lambda item: (-item[0], item[1]))
    if not scored:
        return Resolution(UNKNOWN, heard=heard,
                          question=(f"I couldn't find {heard or 'that person'} in your contacts. "
                                    "Who should I send it to? Say their full name."))
    offered = [person for _, _, person in scored[:suggestions_offered()]]
    return Resolution(AMBIGUOUS, candidates=tuple(offered), heard=heard,
                      question=_question(heard, offered, len(scored)))


def _question(heard: str, offered: Sequence[object], total: int, *, shared: bool = False) -> str:
    names = [getattr(p, "name", "") for p in offered]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" or {names[-1]}"
    more = f" (and {total - len(names)} more)" if total > len(names) else ""
    why = (f'more than one person in your contacts is called "{heard}"' if shared else
           f'I heard "{heard}", and that isn\'t clearly anyone in your contacts')
    return f"I didn't send it: {why}. Did you mean {listed}{more}? Say their full name."


async def _directory() -> Optional[Iterable[object]]:
    """Everyone in Contacts (``contact_resolver.ContactResolver.people``;
    None: unread) -- the one place resolution reads the address book."""
    from backend.system.contact_resolver import get_contact_resolver

    return await get_contact_resolver().people()


async def resolve(recipient: str, words: Optional[str] = None) -> Resolution:
    """Who *recipient* (as a plan names it) is, from the user's own *words*
    (the command's, by default) and their Contacts (module notes). NEVER
    raises."""
    try:
        if words is None:
            from backend.core.command_identity import command_words
            words = command_words.get() or ""
        result = resolve_in(await _directory(), recipient, words)
    except Exception as exc:  # noqa: BLE001 -- unresolved is asked, never sent
        logger.warning("[Recipient] %r not resolved: %s", recipient, exc)
        result = Resolution(UNAVAILABLE, question=f"I couldn't check who {recipient or 'it'} is, so I didn't send it.")
    logger.info("[Recipient] %r from %r -> %s%s", recipient, (words or "")[:80], result.state,
                f" {getattr(result.person, 'name', '')}" if result.person else
                f" ({len(result.candidates)} offered)" if result.candidates else "")
    return result


__all__ = ["AMBIGUOUS", "RESOLVED", "Resolution", "UNAVAILABLE", "UNKNOWN", "addresses_contacts",
           "contact_addressed_apps", "conversation_url", "conversation_urls", "phone_digits_min", "resolve", "resolve_in", "same_handle", "similarity_floor",
           "suggestions_offered"]
