"""
ov_standby - when O+V would go on standby, read from the memory recording. It stops and starts nothing.

Standby (Memory Sovereign A7; reports/2026-12-26-ov-standby-spec.md) will save O+V's place and end it when
memory is critical. Before it may act (``ov_sibling.standby.mode``) it is watched, in two halves:

* **The kernel marks** (:func:`mark`) what O+V was granted and whether it worked, each time that changes, in the
  memory recorder's own capture (``sovereign_observer``): one file, one clock. The recorder already reads what
  every process is charged, and what is resident, several times a minute.
* **The report replays** a capture under the policy of today (:func:`replay`)::

      python -m backend.core.ov_standby CAPTURE...

  At ``enter_at_tier`` O+V would have drained to its next quiet moment and ended, and come back once what it
  was charged, with ``footprint.headroom``, fitted above the tier's exit band. How often is counted with and
  without ``resume.cooldown_s``, to show what the cooldown is worth. Holding more than it was granted is
  counted apart: whether that should act too is the operator's decision (D1: CRITICAL only).

With no work, it also says how long O+V idled and what closing it after each of ``idle_tried_s`` would have
freed (step 9 of the memory plan). Acting on that is a later decision: an O+V that is closed also hears no
sense.

An estimate: O+V was running all along, so its going is simulated by adding what it was charged to the headroom.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import sys
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

logger = logging.getLogger(__name__)

OFF, OBSERVE = "off", "observe"
GRANTED, WORKING = "granted", "working"
CRITICAL_MEMORY = "memory"
#: O+V's marks among the capture's markers (the others are the kernel's boot stages).
_PREFIX = "ov"


class Rules(NamedTuple):
    """What the replay goes by (``ov_sibling``)."""
    mode: str
    enter_at: str
    roles: Tuple[str, ...]           # the recorder's roles that are O+V (a role's children are "role/name")
    headroom: float
    cooldown_s: float
    idle_tried_s: Tuple[float, ...]  # seconds without work after which the replay closes it


def rules(section: Dict[str, Any]) -> Rules:
    """*section* (``ov_sibling``) checked; RAISES ValueError naming the key that does not hold."""
    standby = section["standby"]
    mode, enter_at, roles = (standby.get(key) for key in ("mode", "enter_at_tier", "counted_roles"))
    mode = OFF if mode is False else mode                    # YAML reads a bare "off" as false
    if mode not in (OFF, OBSERVE):
        raise ValueError(f"standby.mode is {OFF} or {OBSERVE}")
    if not isinstance(enter_at, str) or not enter_at:
        raise ValueError("standby.enter_at_tier names a memory tier")
    if not isinstance(roles, list) or not roles or not all(isinstance(r, str) and r for r in roles):
        raise ValueError("standby.counted_roles is a list of the recorder's roles")
    return Rules(mode, enter_at, tuple(roles), float(section["footprint"]["headroom"]),
                 float(section["resume"]["cooldown_s"]), _idle_tried(standby.get("idle_tried_s")))


def _idle_tried(value: Any) -> Tuple[float, ...]:
    if not isinstance(value, list) or not value or not all(
            isinstance(s, (int, float)) and not isinstance(s, bool) and s > 0 for s in value):
        raise ValueError("standby.idle_tried_s is a list of seconds above 0")
    return tuple(float(s) for s in value)


# -- the marks ----------------------------------------------------------------------------------------------

def stage(kind: str, value: Any) -> str:
    """The marker that says *kind* is now *value* (a whole number)."""
    return f"{_PREFIX}:{kind}:{int(value)}"


def fact(name: str) -> Optional[Tuple[str, float]]:
    """``(kind, value)`` of a marker :func:`stage` made; None for any other."""
    parts = str(name).split(":")
    if len(parts) != 3 or parts[0] != _PREFIX or not parts[2].isdigit():
        return None
    return parts[1], float(parts[2])


def mark(kind: str, value: Any) -> None:
    """Say in the memory recording that *kind* is now *value*, while the policy watches. NEVER raises."""
    try:
        from backend.core import policy_file
        from backend.core.sovereign_observer import launch
        if rules(policy_file.section("ov_sibling")).mode == OBSERVE:
            launch.mark(stage(kind, value))
    except Exception:  # noqa: BLE001 -- a mark not made never reaches O+V
        logger.debug("[OvStandby] %s not marked", kind, exc_info=True)


# -- the replay -----------------------------------------------------------------------------------------------

class Reading(NamedTuple):
    at_ns: int
    headroom_mb: float
    tier: str
    critical: bool                   # at ``enter_at`` or past it
    charged_mb: float                # what the system charges all of O+V (0: it was not running)
    resident_mb: float
    granted_mb: Optional[float]      # None: not marked (an older recording)
    working: Optional[bool]          # None: not marked yet


class Cycle(NamedTuple):
    why: str
    at_ns: int
    charged_mb: float
    safe_after_s: Optional[float]    # until it no longer worked; None: never in this recording
    back_after_s: Optional[float]    # until it would have fitted again; None: never in this recording


class Over(NamedTuple):
    at_ns: int
    lasted_s: float
    most_over_mb: float


class Idle(NamedTuple):
    """One stretch in which O+V ran and no job worked."""
    at_ns: int
    lasted_s: float
    charged: Tuple[Tuple[float, float, float], ...]    # (seconds into it, for how long, MB charged)


class Away(NamedTuple):
    """What closing O+V after ``after_s`` without work would have come to."""
    after_s: float
    times: int
    away_s: float
    freed_mb: float                  # on average, while away


class Swapping(NamedTuple):
    """One swapping alarm (``sovereign_observer.swap_watch``), with what O+V was charged when it came on."""
    at_ns: int
    lasted_s: Optional[float]        # None: to the recording's end
    charged_mb: float


class Replay(NamedTuple):
    readings: List[Reading]
    cycles: List[Cycle]
    cycles_with_cooldown: int
    over: List[Over]
    idle: Optional[List[Idle]]       # None: whether it worked was never marked
    away: List[Away]                 # one for each of ``idle_tried_s``
    swapping: Optional[List[Swapping]] = None      # None: the policy does not watch for it


def _held(procs: Iterable[Dict[str, Any]], roles: Tuple[str, ...]) -> Tuple[float, float]:
    """What the processes of *roles*, and those they started, are charged and have resident (MB)."""
    ours = [p for p in procs if str(p.get("role")).split("/")[0] in roles]
    return sum(p["footprint_mb"] for p in ours), sum(p["resident_mb"] for p in ours)


def _readings(rows: List[Dict[str, Any]], found: Rules, state: Any) -> List[Reading]:
    from backend.core.sovereign_observer.verdict import TierGate
    gate, levels = TierGate(state), [t.name for t in state.tiers]
    enter, said, out = levels.index(found.enter_at) + 1, {}, []                 # type: ignore[var-annotated]
    timed = [(row.get("at_mono_ns", row.get("mono_ns")), row) for row in rows if row["kind"] in ("marker", "sample")]
    for at, row in sorted(timed, key=lambda pair: pair[0]):
        if row["kind"] == "marker":
            said.update([known for known in (fact(row["stage"]),) if known])
            continue
        system = row.get("system") or {}
        if "procs" not in row or any(term not in system for term in state.headroom_terms):
            continue
        headroom = sum(system[term] for term in state.headroom_terms)
        tier = gate.observe(headroom, at)
        out.append(Reading(at, headroom, tier, gate.level >= enter, *_held(row["procs"], found.roles),
                           said.get(GRANTED), None if WORKING not in said else bool(said[WORKING])))
    return out


def _cycle(readings: List[Reading], i: int, needed_mb: float) -> Cycle:
    """O+V drains at reading *i*, and is back at the first reading that has *needed_mb* without it."""
    start = readings[i]
    safe = next((r for r in readings[i:] if not r.working), None)
    back = safe and next((r for r in readings[i:] if r.at_ns >= safe.at_ns
                          and r.headroom_mb + r.charged_mb >= needed_mb), None)
    after = [None if r is None else (r.at_ns - start.at_ns) / 1e9 for r in (safe, back)]
    return Cycle(CRITICAL_MEMORY, start.at_ns, start.charged_mb, *after)


def _cycles(readings: List[Reading], found: Rules, exit_mb: float) -> List[Cycle]:
    """One cycle for each time memory turned critical with O+V running."""
    out, taken = [], False
    for i, reading in enumerate(readings):
        if reading.critical and reading.charged_mb and not taken:
            out.append(_cycle(readings, i, reading.charged_mb * found.headroom + exit_mb))
        taken = reading.critical and (taken or bool(reading.charged_mb))
    return out


def _with_cooldown(cycles: List[Cycle], cooldown_s: float) -> int:
    """How many are left when O+V stays away at least *cooldown_s* each time."""
    count, until = 0, float("-inf")
    for cycle in cycles:
        if cycle.at_ns >= until:
            count, until = count + 1, cycle.at_ns + cooldown_s * 1e9
    return count


def _over(readings: List[Reading]) -> List[Over]:
    """Each stretch in which O+V held more than it was granted."""
    out, began, most = [], None, 0.0                                            # type: ignore[var-annotated]
    for reading in readings:
        over = reading.charged_mb - reading.granted_mb if reading.granted_mb is not None else 0.0
        if over > 0:
            began, most = reading.at_ns if began is None else began, max(most, over)
        elif began is not None:
            out.append(Over(began, (reading.at_ns - began) / 1e9, most))
            began, most = None, 0.0
    if began is not None:
        out.append(Over(began, (readings[-1].at_ns - began) / 1e9, most))
    return out


def _idle(readings: List[Reading]) -> Optional[List[Idle]]:
    """Each stretch without work; what was never marked is not called idle."""
    if not any(r.charged_mb and r.working is not None for r in readings):
        return None
    out, spans = [], []                                                          # type: ignore[var-annotated]
    for reading, after in zip(readings, [*readings[1:], None]):
        if not reading.charged_mb or reading.working is not False:
            continue
        until = after.at_ns if after else reading.at_ns
        spans.append((reading.at_ns, until, reading.charged_mb))
        if after is None or not after.charged_mb or after.working is not False:
            began = spans[0][0]
            out.append(Idle(began, (until - began) / 1e9,
                            tuple(((at - began) / 1e9, (to - at) / 1e9, mb) for at, to, mb in spans)))
            spans = []
    return out


def _away(idle: List[Idle], after_s: float) -> Away:
    """O+V closed *after_s* into each of *idle*, and back when work came."""
    gone = [(max(0.0, min(lasted, into + lasted - after_s)), mb) for one in idle for into, lasted, mb in one.charged]
    away_s = sum(lasted for lasted, _ in gone)
    return Away(after_s, sum(1 for one in idle if one.lasted_s > after_s), away_s,
                sum(lasted * mb for lasted, mb in gone) / away_s if away_s else 0.0)


def _swapping(rows: List[Dict[str, Any]], found: Rules, section: Any) -> Optional[List[Swapping]]:
    """When the swapping alarm would have been on, by *section* and this machine's page size."""
    from backend.core.sovereign_observer import swap_watch
    watched = swap_watch.parse(section)
    if watched is None:
        return None
    watch, out = swap_watch.SwapWatch(watched), []                               # type: ignore[var-annotated]
    for row in sorted((r for r in rows if r["kind"] == "sample" and "system" in r), key=lambda r: r["mono_ns"]):
        changed = watch.observe(row["system"], row["mono_ns"] / 1e9)
        if changed and changed["on"]:
            out.append(Swapping(row["mono_ns"], None, _held(row.get("procs") or (), found.roles)[0]))
        elif changed:
            out[-1] = out[-1]._replace(lasted_s=changed["lasted_s"])
    return out


def replay(rows: List[Dict[str, Any]], found: Rules, state: Dict[str, Any], *, calm_interval_s: float) -> Replay:
    """*rows* (``report.load``) under *found* and the tiers of *state* (``memory_sovereign.state``)."""
    from backend.core.sovereign_observer.verdict import parse
    parsed = parse(state, calm_interval_s)
    readings = _readings(rows, found, parsed)
    exit_mb = next(t.exit_above_mb for t in parsed.tiers if t.name == found.enter_at)
    cycles = _cycles(readings, found, exit_mb)
    idle = _idle(readings)
    return Replay(readings, cycles, _with_cooldown(cycles, found.cooldown_s), _over(readings),
                  idle, [_away(idle, after_s) for after_s in found.idle_tried_s] if idle is not None else [],
                  _swapping(rows, found, state.get("swapping")))


# -- the report ----------------------------------------------------------------------------------------------

def _after(seconds: Optional[float]) -> str:
    return "never in this recording" if seconds is None else f"after {seconds:.0f} s"


def _say_idle(result: Replay) -> List[str]:
    if result.idle is None:
        return ["  whether it worked was not recorded"]
    minutes = [one.lasted_s / 60 for one in result.idle]
    return [f"  idle (no job working): {len(minutes)} time(s), {sum(minutes):.1f} min in all, the longest "
            f"{max(minutes, default=0):.1f} min"] + [
        f"    closed after {a.after_s:.0f} s without work: {a.times} time(s), {a.away_s / 60:.1f} min away, "
        f"{a.freed_mb:.0f} MB freed on average" for a in result.away]


def say(result: Replay, name: str, found: Rules) -> str:
    """*result* as plain text."""
    ran = [r for r in result.readings if r.charged_mb]
    if not ran:
        return f"{name}: O+V did not run\n"
    top = max(ran, key=lambda r: r.charged_mb)
    grants = [r.granted_mb for r in ran if r.granted_mb is not None]
    began = result.readings[0].at_ns
    lines = [f"{name}: O+V ran in {len(ran)} of {len(result.readings)} readings",
             f"  most charged {top.charged_mb:.0f} MB (resident {top.resident_mb:.0f} MB then)",
             f"  most granted {max(grants):.0f} MB; over its grant: {len(result.over)} time(s), "
             f"{sum(o.lasted_s for o in result.over):.0f} s in all, by up to "
             f"{max((o.most_over_mb for o in result.over), default=0):.0f} MB"
             if grants else "  its grant was not recorded",
             f"  would have gone on standby {len(result.cycles)} time(s) at {found.enter_at} "
             f"({result.cycles_with_cooldown} with the {found.cooldown_s:.0f} s cooldown); an estimate:"]
    lines += [f"    at {(c.at_ns - began) / 6e10:.1f} min, freeing {c.charged_mb:.0f} MB: safe to stop "
              f"{_after(c.safe_after_s)}, back {_after(c.back_after_s)}" for c in result.cycles]
    lines += _say_idle(result)
    if result.swapping is not None:
        lines.append(f"  swapping alarm: {len(result.swapping)} time(s), "
                     f"{sum(1 for s in result.swapping if s.charged_mb)} with O+V running")
    return "\n".join(lines) + "\n"


def main(argv: List[str]) -> int:
    if not argv:
        print("usage: python -m backend.core.ov_standby CAPTURE...", file=sys.stderr)
        return 2
    from backend.core import policy_file
    from backend.core.sovereign_observer.report import load
    found, memory = rules(policy_file.section("ov_sibling")), policy_file.section("memory_sovereign")
    for path in argv:
        print(say(replay(load(path), found, memory["state"], calm_interval_s=memory["observer"]["calm_interval_s"]),
                  path, found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
