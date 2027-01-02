"""system_layers -- what a window's level on the screen says about sending it (operator lock, 2026-12-29).

macOS stacks windows in levels: the wallpaper's far below, the apps', the menu bar above them. Which
levels are the system's, who must own them and what that means is the policy's
(``vision_egress.system_layers``); levels are named there as macOS names them, never by number. An
owner is the name in a signature Apple itself made, so no app can pass for the system. A level the
policy does not name is unknown, and a window on it is not sent.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Tuple

from backend.core.egress_verdict import CLEAN, Verdict, sensitive, unknown

#: What a level's rule may say: judged like any app's window, sent as it is, or kept home.
JUDGE, SEND, KEEP_HOME = "judge", "send", "keep_home"


class Unreadable(ValueError):
    """The policy's levels cannot be read: nothing may be sent."""


@dataclass(frozen=True)
class Layer:
    name: str
    then: str
    at: Tuple[int, ...] = ()
    below: Optional[int] = None
    owners: Tuple[str, ...] = ()                      # as Apple signed them, lowercased patterns

    def holds(self, level: int) -> bool:
        return level in self.at or (self.below is not None and level < self.below)


def _names(value: Any, where: str) -> Tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
        raise Unreadable(f"{where} is not a list of names")
    return tuple(v.strip() for v in value)


def _layer(name: str, said: Any, level_of: Callable[[str], int]) -> Layer:
    where = f"vision_egress.system_layers.{name}"
    if not isinstance(said, Mapping) or said.get("then") not in (JUDGE, SEND, KEEP_HOME) or ("at" in said) == ("below" in said):
        raise Unreadable(f"{where} needs then ({JUDGE}, {SEND} or {KEEP_HOME}) and one of at, below")
    if said["then"] == SEND and "owners" not in said:
        raise Unreadable(f"{where} is sent unjudged, so it must name its owners")
    owners = tuple(o.lower() for o in _names(said["owners"], f"{where}.owners")) if "owners" in said else ()
    try:
        if "at" in said:
            return Layer(name, said["then"], at=tuple(level_of(n) for n in _names(said["at"], f"{where}.at")), owners=owners)
        return Layer(name, said["then"], below=level_of(_names([said["below"]], f"{where}.below")[0]), owners=owners)
    except (AttributeError, KeyError) as exc:
        raise Unreadable(f"{where} names a level macOS does not have ({type(exc).__name__})") from None


def level_named(name: str) -> int:
    """The window server's level for *name* (``desktop_icon`` -> ``kCGDesktopIconWindowLevelKey``)."""
    import Quartz
    key = "kCG" + "".join(part.capitalize() for part in name.split("_")) + "WindowLevelKey"
    return int(Quartz.CGWindowLevelForKey(getattr(Quartz, key)))


def declared(level_of: Callable[[str], int] = level_named) -> Tuple[Layer, ...]:
    """The policy's levels, in its order. Raises :class:`Unreadable`."""
    from backend.core import policy_file
    try:
        said = policy_file.section("vision_egress").get("system_layers")
    except Exception as exc:  # noqa: BLE001 -- no policy: no level is known
        raise Unreadable(f"vision_egress.system_layers cannot be read ({type(exc).__name__})") from None
    if not isinstance(said, Mapping) or not said:
        raise Unreadable("vision_egress.system_layers is not in the policy")
    return tuple(_layer(str(name), rule, level_of) for name, rule in said.items())


def _owned(layer: Layer, apple_signed: Optional[str]) -> bool:
    name = (apple_signed or "").lower()
    return not layer.owners or bool(name) and any(fnmatch.fnmatchcase(name, o) for o in layer.owners)


def judge(level: Optional[int], apple_signed: Optional[str], layers: Tuple[Layer, ...]) -> Optional[Verdict]:
    """What the level alone settles, or None: the window is then judged like any app's.
    *apple_signed*: the owner's name in a signature Apple made; None: not Apple's, or not read."""
    layer = next((one for one in layers if level is not None and one.holds(level)), None)
    if layer is None:
        return unknown("unrecognized_layer")
    if not _owned(layer, apple_signed):
        return unknown("unverified_layer_owner")
    return {JUDGE: None, SEND: CLEAN, KEEP_HOME: sensitive("system_layer")}[layer.then]


__all__ = ["JUDGE", "KEEP_HOME", "Layer", "SEND", "Unreadable", "declared", "judge", "level_named"]
