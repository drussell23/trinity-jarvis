"""ax_resolve -- which control a changed place on the screen belongs to.

Accessibility is asked what is at a few points of the place (the centre first),
and from there upwards until something holds all of it. The desktop's tree is
never walked: a question costs at most ``max_climb`` steps from each point, and
all of them together ``budget_ms``. An app that takes longer is *slow*, and its
places are read another way.

A password field is never read: when one is met on the way -- at any point, at
any height -- the answer is ``withheld`` and carries neither its label nor its
value. That no field was *met* does not say the window has none: whether its
text may be read at all is the password check's to say (``ax_watch``).

macOS is behind :class:`Tree` (``ax_tree``); nothing here imports it.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence, Tuple

SECURE = "AXSecureTextField"
WINDOW = "AXWindow"

#: x, y, width, height, in global points.
Rect = Tuple[float, float, float, float]


class Tree(Protocol):
    """One app's elements, as Accessibility gives them. Any answer may be None."""

    def at(self, x: float, y: float) -> Any: ...
    def parent(self, element: Any) -> Any: ...
    def frame(self, element: Any) -> Optional[Rect]: ...
    def role(self, element: Any) -> Tuple[Optional[str], Optional[str]]: ...      # role, subrole
    def words(self, element: Any) -> Tuple[Optional[str], Optional[str]]: ...     # label, value


@dataclass(frozen=True)
class Limits:
    points: Tuple[Tuple[float, float], ...]            # parts of the place's width and height
    max_climb: int
    budget_ms: float
    max_value_chars: int

    @classmethod
    def of(cls, given: Mapping[str, Any]) -> "Limits":
        """The policy's; ValueError naming what is missing or unusable."""
        points = given.get("probe_points")
        if not isinstance(points, Sequence) or isinstance(points, str) or not points:
            raise ValueError("probe_points is missing or unusable")
        return cls(tuple(_point(p) for p in points), int(number(given, "max_climb")),
                   number(given, "resolve_budget_ms"), int(number(given, "max_value_chars")))


def number(given: Mapping[str, Any], name: str) -> float:
    value = given.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value < float("inf"):
        raise ValueError(f"{name} is missing or unusable")
    return float(value)


def _point(given: Any) -> Tuple[float, float]:
    try:
        x, y = (float(v) for v in given)
    except (TypeError, ValueError):
        raise ValueError("probe_points is missing or unusable") from None
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise ValueError("probe_points is missing or unusable")
    return x, y


class Answer(str, Enum):
    ELEMENT = "element"
    WINDOW = "window"              # nothing finer than the window holds it
    WITHHELD = "withheld"          # a password field is there
    SLOW = "slow"                  # no answer in time


@dataclass(frozen=True)
class Found:
    answer: Answer
    role: str = ""
    frame: Optional[Rect] = None
    label: str = ""
    value: str = ""


class NoAnswer(Exception):
    """The app did not answer in time."""


def holds(outer: Optional[Rect], inner: Rect) -> bool:
    return outer is not None and outer[0] <= inner[0] and outer[1] <= inner[1] \
        and outer[0] + outer[2] >= inner[0] + inner[2] and outer[1] + outer[3] >= inner[1] + inner[3]


class Resolver:
    def __init__(self, tree: Tree, limits: Limits, clock: Callable[[], float]) -> None:
        self._tree, self._limits, self._clock = tree, limits, clock

    def resolve(self, place: Rect) -> Found:
        """The smallest control that holds *place*."""
        self._until = self._clock() + self._limits.budget_ms / 1000
        best: Optional[Tuple[float, Found]] = None
        try:
            for x, y in self._limits.points:
                found = self._from(self._tree.at(place[0] + x * place[2], place[1] + y * place[3]), place)
                if found.answer is Answer.WITHHELD:
                    return found
                if found.frame is not None and (best is None or found.frame[2] * found.frame[3] < best[0]):
                    best = (found.frame[2] * found.frame[3], found)
        except NoAnswer:
            return Found(Answer.SLOW)
        return best[1] if best is not None else Found(Answer.WINDOW)

    def describe(self, element: Any) -> Found:
        """*element* itself, for one that said it changed. Within a password field, at any height
        that is climbed, nothing of it is told."""
        self._until = self._clock() + self._limits.budget_ms / 1000
        try:
            above, role = element, self._tree.role(element)[0]
            for _step in range(self._limits.max_climb):
                self._in_time()
                if above is None:
                    break
                if SECURE in self._tree.role(above):
                    return Found(Answer.WITHHELD)
                above = self._tree.parent(above)
            frame = self._tree.frame(element)
            if role in (None, WINDOW) or frame is None:
                return Found(Answer.WINDOW)
            return self._said(element, str(role), frame)
        except NoAnswer:
            return Found(Answer.SLOW)

    def _in_time(self) -> None:
        if self._clock() >= self._until:
            raise NoAnswer

    def _from(self, element: Any, place: Rect) -> Found:
        """Up from *element* to the first that holds *place*."""
        for _step in range(self._limits.max_climb):
            self._in_time()
            if element is None:
                break
            role, subrole = self._tree.role(element)
            if SECURE in (role, subrole):
                return Found(Answer.WITHHELD)
            if role in (None, WINDOW):
                break
            frame = self._tree.frame(element)
            if holds(frame, place):
                return self._said(element, str(role), frame)
            element = self._tree.parent(element)
        self._in_time()
        return Found(Answer.WINDOW)

    def _said(self, element: Any, role: str, frame: Optional[Rect]) -> Found:
        label, value = self._tree.words(element)
        self._in_time()
        most = self._limits.max_value_chars
        return Found(Answer.ELEMENT, role, frame, (label or "")[:most], (value or "")[:most])


__all__ = ["Answer", "Found", "Limits", "NoAnswer", "Resolver", "SECURE", "Tree", "WINDOW", "holds", "number"]
