"""Which cockpit draws: ``legacy``, ``shadow`` or ``v2`` (operator lock 2026-12-08).

The view-model cockpit (``cockpit_view_model`` + ``cockpit_render``) replaces
the line/markup cockpit slice by slice, strangler-fig style, behind one switch:

* ``legacy``: nothing of the new cockpit is built;
* ``shadow``: the daemon builds the view model live from the real sources and
  renders it off-screen, checking it against what the legacy surface shows
  (``cockpit_live``); the operator sees the legacy cockpit;
* ``v2``: the view model is what the operator sees.

The switch is ``cockpit.mode`` in ``brain_selection_policy.yaml``; ``ov
--cockpit=<mode>`` overrides it for one run (:data:`ENV` carries the choice
to the daemon ``ov`` starts). A ``cockpit`` section that does not hold makes
the cockpit ``legacy`` whatever was asked -- the new cockpit has no numbers to
run on -- and says so once.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

LEGACY, SHADOW, V2 = "legacy", "shadow", "v2"
MODES: Tuple[str, ...] = (LEGACY, SHADOW, V2)

#: The one run's override, written by ``ov --cockpit=<mode>`` and inherited by
#: the daemon it starts.
ENV = "JARVIS_COCKPIT_MODE"
FLAG = "--cockpit"


@dataclass(frozen=True)
class Motion:
    """The snake's semantic state and limits (spec §15 feature 1, §17 L3).
    ``senses`` is the declared sense ids in body order -- THE list,
    ``senses.declared`` through ``sense_registry``, never a copy here:
    segment *n* lights for ``sense_lit_s`` after an event whose speaker is
    sense *n*. The load is the live op count over ``full_load_ops``."""

    reduced: bool
    senses: Tuple[str, ...]
    lit_s: float
    full_load_ops: int
    snake: Any                      # cockpit_snake.SnakeSettings


@dataclass(frozen=True)
class CockpitPolicy:
    mode: str
    max_hz: float
    poll_min_s: float
    poll_max_s: float
    snapshot_entries: int
    turn_commit_s: float
    shadow_width: int
    spend_tolerance_usd: float
    max_live_ratio: float           # the live region's share of the terminal's rows (spec §17 L5)
    motion: Motion
    away_min_s: float               # a shorter absence is a dropped connection
    away_hint_s: float              # how long the hint line says what happened


def _positive(value: Any, *, whole: bool = False) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{value!r} is not a number")
    if value <= 0 or (whole and int(value) != value):
        raise ValueError(f"{value!r} is not a positive {'whole ' if whole else ''}number")
    return int(value) if whole else float(value)


def _share(value: Any) -> float:
    """A share of the whole: above 0, at most 1."""
    share = _positive(value)
    if share > 1:
        raise ValueError(f"{value!r} is more than the whole (1)")
    return share


def _motion(section: Mapping[str, Any]) -> Motion:
    from backend.core.ouroboros.governance import sense_registry
    from backend.core.ouroboros.ui.cockpit_snake import SnakeSettings
    if "senses" in section:
        raise ValueError("motion.senses is a second list of the senses: they are senses.declared alone")
    senses = sense_registry.declared_ids()
    if not isinstance(section["reduced_motion"], bool):
        raise TypeError("reduced_motion is not true or false")
    low, high = _positive(section["snake_min_cells_s"]), _positive(section["snake_max_cells_s"])
    if high < low:
        raise ValueError("snake_max_cells_s is below snake_min_cells_s")
    snake = SnakeSettings(max_hz=_positive(section["snake_max_hz"]), min_cells_s=low, max_cells_s=high,
                          segments=len(senses))
    return Motion(reduced=section["reduced_motion"], senses=senses,
                  lit_s=_positive(section["sense_lit_s"]), full_load_ops=_positive(section["full_load_ops"], whole=True),
                  snake=snake)


def _read(section: Mapping[str, Any]) -> CockpitPolicy:
    mode = str(section["mode"]).strip().lower()
    if mode not in MODES:
        raise ValueError(f"mode {mode!r} is not one of {MODES}")
    low, high = _positive(section["status_poll_min_s"]), _positive(section["status_poll_max_s"])
    if high < low:
        raise ValueError("status_poll_max_s is below status_poll_min_s")
    tolerance = section["parity_spend_usd"]
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or tolerance < 0:
        raise ValueError("parity_spend_usd is not a non-negative number")
    return CockpitPolicy(mode=mode, max_hz=_positive(section["max_hz"]), poll_min_s=low, poll_max_s=high,
                         snapshot_entries=_positive(section["snapshot_entries"], whole=True),
                         turn_commit_s=_positive(section["turn_commit_s"]),
                         shadow_width=_positive(section["shadow_width"], whole=True),
                         spend_tolerance_usd=float(tolerance),
                         max_live_ratio=_share(section["max_live_region_ratio"]), motion=_motion(section["motion"]),
                         away_min_s=_positive(section["away"]["min_s"]), away_hint_s=_positive(section["away"]["hint_s"]))


def parse(section: Any) -> Optional[CockpitPolicy]:
    """The policy's ``cockpit`` section, validated; None when it does not hold."""
    try:
        return _read(section)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        say_once("policy", "[cockpit] policy cockpit does not hold (%s): the cockpit is legacy", exc)
        return None


_said: set = set()
_said_lock = threading.Lock()


def say_once(key: str, message: str, *args: Any) -> None:
    """Warn *message* the first time *key* is said in this process."""
    with _said_lock:
        if key in _said:
            return
        _said.add(key)
    logger.warning(message, *args)


def policy() -> Optional[CockpitPolicy]:
    """The live ``cockpit`` policy, or None (said once). NEVER raises."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section("cockpit"))
    except Exception as exc:  # noqa: BLE001 -- no policy file is no new cockpit
        say_once("policy", "[cockpit] policy unreadable (%s): the cockpit is legacy", exc)
        return None


def requested(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The mode this run asked for (``ov --cockpit``), or None. A value that
    is not a mode is ignored and said once."""
    raw = str((os.environ if environ is None else environ).get(ENV, "") or "").strip().lower()
    if not raw:
        return None
    if raw not in MODES:
        say_once(f"env:{raw}", "[cockpit] %s=%r is not one of %s: ignored", ENV, raw, MODES)
        return None
    return raw


def resolve(environ: Optional[Mapping[str, str]] = None,
            found: Optional[CockpitPolicy] = None) -> Tuple[str, Optional[CockpitPolicy]]:
    """The mode to run and the policy it runs on. The run's request wins over
    the policy's mode; with no policy the cockpit is legacy whatever was asked."""
    found = policy() if found is None else found
    if found is None:
        return LEGACY, None
    return requested(environ) or found.mode, found


def take_flag(tokens: Sequence[str]) -> Tuple[Optional[str], List[str], str]:
    """``--cockpit=<mode>`` / ``--cockpit <mode>`` taken out of *tokens*:
    (mode or None, the other tokens, an error to refuse with or "")."""
    rest: List[str] = []
    found: Optional[str] = None
    items = list(tokens)
    i = 0
    while i < len(items):
        token = items[i]
        if token == FLAG or token.startswith(FLAG + "="):
            value = token.split("=", 1)[1] if "=" in token else (items[i + 1] if i + 1 < len(items) else "")
            i += 1 if "=" in token else 2
            found = value.strip().lower()
            if found not in MODES:
                return None, rest + items[i:], f"{FLAG} takes one of {', '.join(MODES)}, not {value!r}"
            continue
        rest.append(token)
        i += 1
    return found, rest, ""


def reset_for_tests() -> None:
    with _said_lock:
        _said.clear()


__all__ = ["CockpitPolicy", "Motion", "ENV", "FLAG", "LEGACY", "MODES", "SHADOW", "V2", "parse", "policy",
           "requested", "reset_for_tests", "resolve", "say_once", "take_flag"]
