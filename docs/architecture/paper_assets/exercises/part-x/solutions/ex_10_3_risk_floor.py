"""Reference solution for Exercise 10.3 — the risk-tier floor: quiet hours in a time zone, strictest-wins, and Invariant I2 (§60).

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
    return (s or "").strip().lower()


def parse_quiet_hours(raw: Optional[str]) -> Optional[Tuple[int, int]]:
    if not raw:
        return None
    parts = raw.strip().split("-", 1)
    if len(parts) != 2:
        return None
    try:
        start, end = int(parts[0].strip()), int(parts[1].strip())
    except ValueError:
        return None
    if not (0 <= start < 24 and 0 <= end < 24):
        return None
    return start, end


def resolve_tz(name: Optional[str]) -> tzinfo:
    raw = (name or "").strip()
    if not raw or raw.upper() == "UTC":
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(raw)
    except Exception:  # unknown zone, bad key, no tz database: UTC, never an error
        return timezone.utc


def quiet_hours_active(env: Mapping[str, str], now: datetime) -> bool:
    parsed = parse_quiet_hours((env.get(ENV_QUIET_HOURS) or "").strip())
    if parsed is None:
        return False
    start, end = parsed
    tz = resolve_tz(env.get(ENV_QUIET_HOURS_TZ))
    aware = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
    hour = aware.astimezone(tz).hour       # wall-clock hour where the operator sleeps
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def env_floor(env: Mapping[str, str], session: Optional[str] = None) -> Optional[str]:
    raw = norm_tier(env.get(ENV_MIN_TIER))
    s = norm_tier(session)
    # The session floor is one more candidate, never an override: it wins only by being stricter.
    if s and s in TIER_ORDER and (not raw or TIER_ORDER[s] > TIER_ORDER.get(raw, -1)):
        raw = s
    if not raw or raw not in TIER_ORDER:
        return None
    return raw


def vision_floor(env: Mapping[str, str]) -> str:
    raw = norm_tier(env.get(ENV_VISION_FLOOR))
    if not raw or raw not in TIER_ORDER:
        return VISION_HARD_FLOOR
    if TIER_ORDER[raw] < TIER_ORDER[VISION_HARD_FLOOR]:
        raise RiskFloorConfigError(f"{ENV_VISION_FLOOR}={raw!r} is below {VISION_HARD_FLOOR!r} (I2)")
    return raw


def recommended_floor(env: Mapping[str, str], now: datetime, *, signal_source: str = "",
                      session: Optional[str] = None,
                      extra: Sequence[Callable[[], Optional[str]]] = ()) -> Optional[str]:
    candidates = []
    explicit = env_floor(env, session)
    if explicit is not None:
        candidates.append(explicit)
    if (env.get(ENV_PARANOIA) or "0").strip().lower() in TRUTHY:
        candidates.append("notify_apply")
    if quiet_hours_active(env, now):
        candidates.append("notify_apply")
    if norm_tier(signal_source) == VISION_SOURCE:
        candidates.append(vision_floor(env))
    for helper in extra:
        got = helper()
        if got is not None:
            candidates.append(got)
    if not candidates:
        return None
    return max(candidates, key=lambda t: TIER_ORDER.get(t, 0))   # max keeps the first of equals


def apply_floor_to_name(tier_name: str, env: Mapping[str, str], now: datetime, *,
                        signal_source: str = "", session: Optional[str] = None,
                        extra: Sequence[Callable[[], Optional[str]]] = ()) -> Tuple[str, Optional[str]]:
    raw_in = norm_tier(tier_name)
    if raw_in not in TIER_ORDER:
        return tier_name, None
    try:
        floor = recommended_floor(env, now, signal_source=signal_source, session=session, extra=extra)
    except RiskFloorConfigError:
        raise                              # a refusal is the floor working, not a fault
    except Exception:
        floor = env_floor(env, session)    # fail closed -- but only to the explicit floor
    if floor is None or TIER_ORDER[floor] <= TIER_ORDER[raw_in]:
        return tier_name, None
    return floor, floor
