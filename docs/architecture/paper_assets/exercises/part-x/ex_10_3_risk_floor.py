"""Exercise 10.3 — the risk-tier floor: quiet hours in a time zone, strictest-wins, and Invariant I2 (§60).

§60 says low-risk operations auto-apply because the gate has vetted them. The operator's way to raise
the tier without touching code is ``risk_tier_floor.py``
(``backend/core/ouroboros/governance/risk_tier_floor.py``): an absolute floor (``JARVIS_MIN_RISK_TIER``),
paranoia mode, a quiet-hours window interpreted in an IANA zone, and a hard floor for ops that came
from the VisionSensor. Only an ``approval_required`` floor takes the autonomy back: paranoia mode and
quiet hours give ``notify_apply``, and with no operator attached a yellow op still applies after the
``JARVIS_NOTIFY_APPLY_DELAY_S`` countdown (``phase_runners/gate_runner.py:1169``,
``review_coordinator.py:391-397``). Rebuild its pure core. The environment is passed in as a mapping and ``now``
is always given, so every function is deterministic.

Left out: the confidence, governance-boundary, convergence, rehearsal, recursion-depth, cross-repo
and trust floors (``:353-604``). They are modelled by ``extra``: zero-argument callables, each
returning a tier name or None, appended to the candidates after the vision floor, exactly where the
real ``recommended_floor`` appends them (``:658-697``). The adapted-tier ladder (``:123-167``) is off by
default and left out: the order is ``TIER_ORDER``.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-x -k ex_10_3
Use only the standard library.
"""
from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from typing import Callable, Mapping, Optional, Sequence, Tuple

ENV_MIN_TIER = "JARVIS_MIN_RISK_TIER"                    # :62
ENV_PARANOIA = "JARVIS_PARANOIA_MODE"                    # :63
ENV_QUIET_HOURS = "JARVIS_AUTO_APPLY_QUIET_HOURS"        # :64
ENV_QUIET_HOURS_TZ = "JARVIS_AUTO_APPLY_QUIET_HOURS_TZ"  # :65
ENV_VISION_FLOOR = "JARVIS_VISION_SENSOR_RISK_FLOOR"     # :66
VISION_SOURCE = "vision_sensor"                          # :73
VISION_HARD_FLOOR = "notify_apply"                       # :78
TRUTHY = frozenset({"1", "true", "yes", "on"})           # :80

#: Safer is higher (:106-120).
TIER_ORDER = {"safe_auto": 0, "notify_apply": 1, "approval_required": 2,
              "critical_elevation": 3, "blocked": 4}


class RiskFloorConfigError(ValueError):
    """The operator asked for a floor the lattice forbids (:83-100). Never swallowed."""


def norm_tier(s: Optional[str]) -> str:
    """``(s or "").strip().lower()`` (:170-171)."""
    raise NotImplementedError


def parse_quiet_hours(raw: Optional[str]) -> Optional[Tuple[int, int]]:
    """``"<start>-<end>"`` with integer hours in 0..23 (spaces around either number allowed, split at
    the FIRST ``-``) -> ``(start, end)``; anything else -> None. ``"22-7"`` -> ``(22, 7)``;
    ``"-1-5"``, ``"9"``, ``"9-24"``, ``"a-b"``, ``""`` -> None (:213-229)."""
    raise NotImplementedError


def resolve_tz(name: Optional[str]) -> tzinfo:
    """The zone ``ENV_QUIET_HOURS_TZ`` names (:232-264): unset, blank, or ``utc`` in any case ->
    ``timezone.utc``; otherwise ``zoneinfo.ZoneInfo(name.strip())``, falling back to ``timezone.utc``
    when the zone is unknown or cannot be built."""
    raise NotImplementedError


def quiet_hours_active(env: Mapping[str, str], now: datetime) -> bool:
    """True iff ``ENV_QUIET_HOURS`` parses and the hour of ``now`` in the resolved zone is inside it
    (:267-309). A naive ``now`` is UTC. ``start == end`` is the whole day; ``start < end`` is
    ``start <= h < end``; otherwise the window wraps midnight (``h >= start or h < end``)."""
    raise NotImplementedError


def env_floor(env: Mapping[str, str], session: Optional[str] = None) -> Optional[str]:
    """The explicit floor (:178-210). ``raw = norm_tier(env[ENV_MIN_TIER])``. The session floor
    (Shift+Tab), normalised, is used instead when it is a known tier and either ``raw`` is empty or
    the session ranks above ``raw`` (an unknown ``raw`` ranks -1). Then: empty -> None; unknown -> None;
    else the name."""
    raise NotImplementedError


def vision_floor(env: Mapping[str, str]) -> str:
    """Invariant I2 (:323-350): unset or unknown -> ``VISION_HARD_FLOOR``; a known tier ranking below it
    -> raise ``RiskFloorConfigError``; otherwise the (normalised) value."""
    raise NotImplementedError


def recommended_floor(env: Mapping[str, str], now: datetime, *, signal_source: str = "",
                      session: Optional[str] = None,
                      extra: Sequence[Callable[[], Optional[str]]] = ()) -> Optional[str]:
    """Strictest wins (:607-702). Candidates, in this order: ``env_floor``; ``notify_apply`` if
    ``ENV_PARANOIA`` is truthy (stripped, lower-cased); ``notify_apply`` if quiet hours are active;
    ``vision_floor(env)`` if ``norm_tier(signal_source) == VISION_SOURCE`` (may raise); each non-None
    result of ``extra``. No candidate -> None. Otherwise the FIRST candidate of highest rank, an
    unknown name ranking 0. An exception raised by an ``extra`` callable propagates."""
    raise NotImplementedError


def apply_floor_to_name(tier_name: str, env: Mapping[str, str], now: datetime, *,
                        signal_source: str = "", session: Optional[str] = None,
                        extra: Sequence[Callable[[], Optional[str]]] = ()) -> Tuple[str, Optional[str]]:
    """``(effective, applied)`` (:705-763). An input tier unknown after ``norm_tier`` passes through as
    ``(tier_name, None)``. Compute ``recommended_floor``: a ``RiskFloorConfigError`` propagates; any
    other exception is fail-closed by falling back to ``env_floor(env, session)``. No floor, or a floor
    not ranked strictly above the input -> ``(tier_name, None)`` (the input exactly as given);
    otherwise ``(floor, floor)``."""
    raise NotImplementedError
