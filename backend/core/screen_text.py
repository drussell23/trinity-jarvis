"""screen_text -- text read off the screen, sealed, with two labels on it.

Text from the operator's screen is two things at once: not to be OBEYED (anyone can put words on a
screen) and, from a protected window, not to LEAVE this Mac. :class:`ScreenText` carries both:

* ``trust``: always ``UNTRUSTED_SCREEN``. Nothing makes screen text trusted.
* ``egress``: ``local_only`` or ``may_send``. Said nowhere, it is ``local_only``.

It is deliberately NOT a string (operator lock, 2026-12-29): Python drops a label when text is
sliced, joined or formatted, so ``str()``, formatting, JSON and pickling raise, and its ``repr``
says the labels only. A new caller that forgets this module fails; it does not leak.

The gates: :func:`for_prompt` (every paid request, ``voice_brain_lane.outbound``) opens what may be
sent, fenced as data, and refuses a whole request that holds anything else; the conversation memory
(``voice_memory.record_turn``) keeps no turn that holds one; a log line cannot be made from one.
:func:`_opened` is the only way to the words: ``tests/core/test_screen_text.py`` pins who calls it
and who says ``may_send``. No error here ever repeats the text.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import hashlib
from enum import Enum
from typing import Any, FrozenSet, Iterable, NoReturn


class Trust(str, Enum):
    UNTRUSTED_SCREEN = "untrusted_screen"


class Egress(str, Enum):
    LOCAL_ONLY = "local_only"
    MAY_SEND = "may_send"


class Refusal(str, Enum):
    """Why screen text was refused: closed, and never the text."""
    LOCAL_ONLY = "local_only_screen_text"
    MISPLACED = "screen_text_outside_words"
    NOT_A_STRING = "screen_text_is_not_a_string"


class ScreenTextRefused(TypeError):
    """Screen text was about to go where it may not (:attr:`reason`)."""

    def __init__(self, reason: Refusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


class ScreenText:
    """Words read off the screen, sealed. Immutable; equal only to itself (comparing would tell)."""

    __slots__ = ("__words", "egress")
    egress: Egress

    def __init__(self, words: str, egress: Egress = Egress.LOCAL_ONLY) -> None:
        if type(words) is not str:
            raise TypeError(f"screen text is made from a str, not {type(words).__name__}")
        object.__setattr__(self, "_ScreenText__words", words)
        object.__setattr__(self, "egress", Egress.MAY_SEND if egress is Egress.MAY_SEND else Egress.LOCAL_ONLY)

    @property
    def trust(self) -> Trust:
        return Trust.UNTRUSTED_SCREEN

    def __repr__(self) -> str:
        return f"<ScreenText {self.trust.value} {self.egress.value}>"

    def _refuse(self, *_: Any) -> NoReturn:
        raise ScreenTextRefused(Refusal.NOT_A_STRING)

    __str__ = __reduce_ex__ = _refuse                  # formatting and JSON go through str()

    def __setattr__(self, *_: Any) -> NoReturn:
        raise AttributeError("screen text and its labels do not change")

    __delattr__ = __setattr__

    def __init_subclass__(cls, **_: Any) -> NoReturn:
        raise TypeError("ScreenText has no subclasses: one could undo the seal")


def derived(words: str, sources: Iterable[Any]) -> ScreenText:
    """*words* made from *sources* (a summary, a line picked out), under the strictest label among
    them. A source without a label, or no source at all, makes it ``local_only``."""
    labels = [source.egress if isinstance(source, ScreenText) else Egress.LOCAL_ONLY for source in sources]
    sendable = bool(labels) and all(label is Egress.MAY_SEND for label in labels)
    return ScreenText(words, Egress.MAY_SEND if sendable else Egress.LOCAL_ONLY)


def carries(node: Any) -> bool:
    """Whether *node* (plain data) holds screen text anywhere, a mapping's keys included."""
    if isinstance(node, ScreenText):
        return True
    if isinstance(node, dict):
        return any(carries(key) or carries(value) for key, value in node.items())
    return isinstance(node, (list, tuple, set, frozenset)) and any(carries(item) for item in node)


def _opened(sealed: ScreenText) -> str:
    """The words. For the callers the test names, and no other."""
    return sealed._ScreenText__words  # type: ignore[attr-defined]


def _fenced(sealed: ScreenText) -> str:
    """Sendable words as a prompt carries them: data between marks named by the words' own digest,
    which text on a screen cannot hold and so cannot close. The same words give the same marks, so
    a provider's cached prompt prefix still matches."""
    if sealed.egress is not Egress.MAY_SEND:
        raise ScreenTextRefused(Refusal.LOCAL_ONLY)
    words = _opened(sealed)
    mark = f"{sealed.trust.value}_{hashlib.sha256(words.encode('utf-8', 'surrogatepass')).hexdigest()[:12]}"
    return f"<{mark}>\n{words}\n</{mark}>"


def for_prompt(node: Any, structural: FrozenSet[str] = frozenset()) -> Any:
    """*node* (a request's plain data) with its sendable screen text opened as fenced data. RAISES
    :class:`ScreenTextRefused` when any of it is ``local_only`` -- the request fails whole, nothing
    is quietly taken out -- or stands under one of the *structural* keys (or is a key), which the
    redactor does not read. Data without screen text comes back as it is."""
    if isinstance(node, ScreenText):
        return _fenced(node)
    if not carries(node):
        return node
    if isinstance(node, dict):
        if any(carries(key) or (key in structural and carries(value)) for key, value in node.items()):
            raise ScreenTextRefused(Refusal.MISPLACED)
        return {key: for_prompt(value, structural) for key, value in node.items()}
    return [for_prompt(item, structural) for item in node]


__all__ = ["Egress", "Refusal", "ScreenText", "ScreenTextRefused", "Trust", "carries", "derived", "for_prompt"]
