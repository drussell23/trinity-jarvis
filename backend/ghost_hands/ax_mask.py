"""ax_mask -- the places on screen whose content is withheld, and why.

Built from the window server's list of *every* window on screen, so it does not
depend on which apps are listened to: a protected app's windows, the password
fields known of the others, and the whole of a window nothing is known of. While
the keyboard is in secure entry, or that cannot be told, everything is withheld.

Each set carries a number, raised when anything in it changed. A question names
the number it was asked under: when that is not the newest, the content is
withheld, for what is protected may have moved since. Not knowing is never "clean".
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Optional, Sequence, Tuple

from backend.ghost_hands.ax_resolve import Rect


class Why(str, Enum):
    """Never a title, an app's name or a text: it goes with the event."""
    SECURE_INPUT = "secure_input"
    PROTECTED_APP = "protected_app"
    PASSWORD_FIELD = "password_field"
    NOT_KNOWN = "not_known"
    OUT_OF_DATE = "out_of_date"


@dataclass(frozen=True)
class WindowShown:
    """*protected* None: its app cannot be told. *fields*: the frames of its password fields;
    None: not known, or one is there and its place is not."""
    window_id: int
    frame: Rect
    protected: Optional[bool]
    fields: Optional[Tuple[Rect, ...]]


Mask = Tuple[Rect, Why]


def touches(a: Rect, b: Rect) -> bool:
    """They overlap or share an edge: a caret drawn on a field's border is the field's."""
    return a[0] <= b[0] + b[2] and b[0] <= a[0] + a[2] and a[1] <= b[1] + b[3] and b[1] <= a[1] + a[3]


def of_window(window: WindowShown) -> Tuple[Mask, ...]:
    if window.protected is None:
        return ((window.frame, Why.NOT_KNOWN),)
    if window.protected:
        return ((window.frame, Why.PROTECTED_APP),)
    if window.fields is None:
        return ((window.frame, Why.NOT_KNOWN),)
    return tuple((field, Why.PASSWORD_FIELD) for field in window.fields)


class MaskSet:
    """Withholds everything until it is first told what is on screen."""

    def __init__(self) -> None:
        self._number, self._secure_input = 0, True
        self._windows: Tuple[WindowShown, ...] = ()
        self._masks: Tuple[Mask, ...] = ()

    @property
    def number(self) -> int:
        return self._number

    def now(self, windows: Sequence[WindowShown], secure_input: Optional[bool]) -> int:
        """What is on screen now; the set's number. *secure_input* None: it cannot be told."""
        shown, secure = tuple(windows), secure_input is not False
        if self._number == 0 or (shown, secure) != (self._windows, self._secure_input):
            self._number += 1
            self._windows, self._secure_input = shown, secure
            self._masks = tuple(mask for window in shown for mask in of_window(window))
        return self._number

    def withheld(self, place: Rect, number: int) -> Optional[Why]:
        """Why the content of *place* is withheld; None: it may be read on this Mac. *number*: the set's when
        the picture was taken."""
        if number != self._number or number == 0:
            return Why.OUT_OF_DATE
        if self._secure_input:
            return Why.SECURE_INPUT
        return next((why for frame, why in self._masks if touches(frame, place)), None)

    def wire(self) -> Mapping[str, object]:
        """For the sight helper: places and reasons only."""
        return {"number": self._number, "secure_input": self._secure_input,
                "places": [{"box": list(frame), "why": why.value} for frame, why in self._masks]}


__all__ = ["MaskSet", "WindowShown", "Why", "of_window", "touches"]
