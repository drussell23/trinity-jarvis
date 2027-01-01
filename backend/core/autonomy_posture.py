"""autonomy_posture - how an O+V runs: each setting declared once, resolved by one function.

An O+V's run is shaped by a handful of independent settings: does it find its
own work, does it stop when idle, how much may a session spend, where does
its code graph live, are unrollbackable leftovers quarantined. They used to
be reachable only as one bundle -- ``--production-soak``, five behaviours
behind one switch, its numbers typed into the daemon's entry script -- so a
caller that needed one of them took all five (the kernel's own O+V would
have got the soak's $25 ceiling and its out-of-process graph to get "do not
stop when idle").

Here each setting is one KEY (:data:`FIELDS`: its name, its kind, and the
one switch the daemon reads it from), and a posture is a set of keys
declared in the policy file:

* ``autonomy_presets.<name>``  a named posture (``production_soak`` IS one:
  the same keys, no code of its own);
* ``ov_sibling.autonomy``      the posture of the O+V JARVIS starts.

ONE function validates a declaration (:func:`resolve`) and ONE table turns
it into what the daemon reads (:func:`environment`), so a preset and an
explicit declaration can never drift. They are applied one of two ways,
because the two callers stand in different places:

* :func:`impose` -- the kernel, starting ITS OWN O+V: every declared key is
  set, whatever the kernel's shell happened to hold (a key that is not
  declared is left alone: the session's derived cost ceiling stays);
* :func:`offer`  -- the daemon, asked for a preset on its command line: a
  key is set only where the operator set nothing (flag or environment).

The Sentinel is two switches with a rule of their own -- an operator's
exported refusal wins -- so it goes through the one place that arms it
(``ouroboros.cli.ov``), not through the table.

:func:`current` reads a posture back from a process's environment, for the
parts of the daemon that act on a key (the code graph's lifecycle, the
quarantine's circuit breaker).

No value lives in this module: an absent key is absent, never defaulted.
Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, MutableMapping, Optional, Sequence, Tuple

BOOL, SECONDS, USD, COUNT = "bool", "seconds", "usd", "count"
EAGER, ON_DEMAND = "eager", "on_demand"
#: O+V's own pressure levels, mildest first (``governance.memory_pressure_gate.PressureLevel``).
PRESSURE = ("ok", "warn", "high", "critical")
#: The risk floors ``governance.risk_tier_floor`` reads (``blocked`` is no resting floor).
FLOORS = ("safe_auto", "notify_apply", "approval_required")
#: The proactive ladder's rungs a posture may start an unfamiliar checkout at
#: (``governance.proactive_mode.LADDER``, without ``promote``: that one is
#: unlocked by workspace promotion, never by a posture).
RUNGS = ("safe_auto", "notify_apply", "approval_required", "explore", "watch")
SENTINEL = "sentinel"
_TRUE, _FALSE = ("1", "true", "yes", "on"), ("0", "false", "no", "off")
#: Where the keys only the policy should set are declared (autonomy stage 1).
DEFAULTS = "autonomy_defaults"
logger = logging.getLogger(__name__)
_warned: set = set()


@dataclass(frozen=True)
class Field:
    """One setting: its key in the policy, what it holds, and the switch the
    daemon reads (``env``); for a session limit, the parsed argument and the
    flag an operator may have passed instead."""

    key: str
    kind: Any                       # BOOL | SECONDS | USD | COUNT | a tuple of allowed words
    env: str = ""
    arg: str = ""
    flag: str = ""
    cockpit_env: str = ""           # a second place the cockpit's daemon is handed this limit
    policy_only: bool = False       # its switch belongs to the policy: one set elsewhere is deprecated


FIELDS: Tuple[Field, ...] = (
    Field(SENTINEL, BOOL),
    Field("idle_stop_s", SECONDS, "OUROBOROS_BATTLE_IDLE_TIMEOUT", "idle_timeout", "--idle-timeout"),
    Field("wall_clock_cap_s", SECONDS, "OUROBOROS_BATTLE_MAX_WALL_SECONDS", "max_wall_seconds", "--max-wall-seconds"),
    Field("session_cost_cap_usd", USD, "OUROBOROS_BATTLE_COST_CAP", "cost_cap", "--cost-cap", "JARVIS_COCKPIT_COST_CAP"),
    Field("oracle_isolation", BOOL, "JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED"),
    Field("boot_recovery_quarantine", BOOL, "JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED"),
    Field("oracle_lifecycle", (EAGER, ON_DEMAND), "JARVIS_ORACLE_LIFECYCLE"),
    Field("oracle_idle_evict_s", SECONDS, "JARVIS_ORACLE_IDLE_EVICT_S"),
    Field("oracle_evict_at_pressure", PRESSURE, "JARVIS_ORACLE_EVICT_AT_PRESSURE"),
    Field("oracle_refuse_at_pressure", PRESSURE, "JARVIS_ORACLE_REFUSE_AT_PRESSURE"),
    Field("quarantine_max_per_window", COUNT, "JARVIS_QUARANTINE_MAX_PER_WINDOW"),
    Field("quarantine_window_s", SECONDS, "JARVIS_QUARANTINE_WINDOW_S"),
    Field("proactive_mode", BOOL, "JARVIS_PROACTIVE_MODE_ENABLED", policy_only=True),
    Field("resting_floor", FLOORS, "JARVIS_MIN_RISK_TIER", policy_only=True),
    Field("first_contact_rung", RUNGS, "JARVIS_PROACTIVE_MODE_FIRST_CONTACT", policy_only=True),
    Field("opportunity_miner", BOOL, "JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED", policy_only=True),
    Field("runtime_health", BOOL, "JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED", policy_only=True),
    Field("signed_goals", BOOL, "JARVIS_DELEGATED_PROVENANCE_ENABLED", policy_only=True),
    Field("idle_cascade", BOOL, "JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED", policy_only=True),
)
_BY_KEY: Dict[str, Field] = {f.key: f for f in FIELDS}


def _value(field: Field, raw: Any) -> Any:
    """*raw* as *field* holds it, or ``ValueError``."""
    kind = field.kind
    if kind == BOOL:
        if not isinstance(raw, bool):
            raise ValueError(f"{field.key} is true or false")
        return raw
    if isinstance(kind, tuple):
        if raw not in kind:
            raise ValueError(f"{field.key} is one of {', '.join(kind)}")
        return raw
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{field.key} is a number")
    if kind == COUNT:
        if int(raw) != raw or raw < 1:
            raise ValueError(f"{field.key} is a whole number of at least 1")
        return int(raw)
    if raw < 0 or (kind == USD and raw == 0):
        raise ValueError(f"{field.key} is {'above zero' if kind == USD else 'zero or more'}")
    return float(raw)


def resolve(declared: Any) -> Dict[str, Any]:
    """A declaration, checked whole: every key is one of :data:`FIELDS` and
    holds what its kind allows. Keys that are not declared are absent from
    the result. Raises ``ValueError`` (a posture that does not hold is not
    half applied)."""
    if not isinstance(declared, Mapping):
        raise ValueError("a posture is a mapping of settings")
    out: Dict[str, Any] = {}
    for key, raw in declared.items():
        field = _BY_KEY.get(str(key))
        if field is None:
            raise ValueError(f"{key!r} is not a setting ({', '.join(sorted(_BY_KEY))})")
        out[field.key] = _value(field, raw)
    return out


def named(address: str) -> Dict[str, Any]:
    """The posture at *address* in the policy file (``section.key``, such as
    ``autonomy_presets.production_soak``), resolved. Raises ``ValueError``
    when it is not there or does not hold; the policy's own read error when
    the file cannot be read."""
    from backend.core import policy_file
    section, _, key = str(address).partition(".")
    found = (policy_file.section(section) or {}).get(key) if key else None
    if found is None:
        raise ValueError(f"no posture is declared at {address!r}")
    return resolve(found)


def _said(field: Field, value: Any) -> str:
    if field.kind == BOOL:
        return "true" if value else "false"
    if field.kind in (SECONDS, USD):
        return f"{float(value):g}"
    return str(value)


def environment(posture: Mapping[str, Any]) -> Dict[str, str]:
    """What the daemon reads for each declared key of *posture* (the
    Sentinel is not here: module docstring)."""
    return {_BY_KEY[key].env: _said(_BY_KEY[key], value) for key, value in posture.items() if _BY_KEY[key].env}


def _deprecated(field: Field, held: str, outcome: str) -> None:
    """Say once per process that *field*'s switch was set outside the policy."""
    if field.key in _warned:
        return
    _warned.add(field.key)
    logger.warning("[AutonomyPosture] %s=%s is set in the environment (or .env), which is deprecated: "
                   "brain_selection_policy.yaml %s.%s is its one source -- %s. Remove the line.",
                   field.env, held, DEFAULTS, field.key, outcome)


def _sentinel(posture: Mapping[str, Any], env: MutableMapping[str, str]) -> Optional[bool]:
    if SENTINEL not in posture:
        return None
    from backend.core.ouroboros.cli import ov
    return bool(ov.arm_sentinel(env) if posture[SENTINEL] else ov.disarm_sentinel(env))


def impose(posture: Mapping[str, Any], env: MutableMapping[str, str]) -> Dict[str, Any]:
    """Set every declared key on *env*, whatever it held (module docstring).
    Returns the posture as it now stands (the Sentinel as its arming left it:
    an exported refusal wins)."""
    said = environment(posture)
    for key in posture:
        field = _BY_KEY[key]
        held = str(env.get(field.env, "") or "").strip() if field.policy_only else ""
        if held and held.lower() != said[field.env].lower():
            _deprecated(field, held, f"the policy's {said[field.env]} is used")
    env.update(said)
    stands = dict(posture)
    armed = _sentinel(posture, env)
    if armed is not None:
        stands[SENTINEL] = armed
    return stands


def _operator_set(field: Field, argv: Sequence[str], env: Mapping[str, str], cockpit_boot: bool,
                  filled: Mapping[str, str]) -> bool:
    """Whether the operator set *field*: by flag, or in a switch -- unless
    what the switch holds is what the production envelope filled it with
    (a default the envelope chose, not the operator)."""
    names = [field.env] + ([field.cockpit_env] if cockpit_boot and field.cockpit_env else [])
    held = {n: str(env.get(n, "") or "").strip() for n in names if n}
    spoken = [n for n, value in held.items() if value and value != str(filled.get(n, "")).strip()]
    return (bool(field.flag) and field.flag in set(argv)) or bool(spoken)


def offer(posture: Mapping[str, Any], args: Any, argv: Sequence[str], env: MutableMapping[str, str], *,
          cockpit_boot: bool = False, filled: Optional[Mapping[str, str]] = None) -> List[str]:
    """Set each declared key only where the operator set nothing -- not on
    the command line, not in the switch the daemon reads (module docstring).
    *filled*: the switches the production envelope set and the values it
    set them to; a switch still holding its envelope value is not the
    operator's, so the posture is offered over it. A session limit is set on
    the parsed *args*; the rest on *env*. Returns the keys that were set."""
    taken: List[str] = []
    for key, value in posture.items():
        field = _BY_KEY[key]
        if key == SENTINEL:
            if _sentinel(posture, env) is not None:
                taken.append(key)
            continue
        if _operator_set(field, argv, env, cockpit_boot, filled or {}):
            if field.policy_only:
                _deprecated(field, str(env.get(field.env, "")).strip(), "it still wins for now")
            continue
        if field.arg:
            setattr(args, field.arg, value)
        else:
            env[field.env] = _said(field, value)
        taken.append(key)
    return taken


def current(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """The posture *env* (this process's, by default) holds, read back
    through the same table. A switch that is unset, or holds something its
    kind does not allow, is absent: nothing is assumed for it."""
    held = os.environ if env is None else env
    out: Dict[str, Any] = {}
    for field in FIELDS:
        raw = str(held.get(field.env, "") or "").strip() if field.env else ""
        if not raw:
            continue
        try:
            if field.kind == BOOL:
                if raw.lower() not in _TRUE + _FALSE:
                    continue
                out[field.key] = raw.lower() in _TRUE
            elif isinstance(field.kind, tuple):
                out[field.key] = _value(field, raw)
            else:
                number = float(raw)
                out[field.key] = _value(field, int(number) if field.kind == COUNT and number == int(number) else number)
        except ValueError:
            continue
    return out


__all__ = ["BOOL", "COUNT", "EAGER", "DEFAULTS", "FIELDS", "FLOORS", "Field", "ON_DEMAND", "PRESSURE", "RUNGS", "SECONDS", "SENTINEL", "USD", "current",
           "environment", "impose", "named", "offer", "resolve"]
