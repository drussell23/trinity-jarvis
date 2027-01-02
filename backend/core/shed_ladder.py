"""shed_ladder -- what JARVIS would let go of when memory runs short, in order. Watched, not acted on.

The table is ``memory_sovereign.ladder`` in the policy: one row a part, with its tier (1 goes first), the rung of the
one memory verdict it goes at, and how. Several parts already let go by a line of their own; a row names that line
(``at_from``) instead of repeating it. Nothing here stops, starts or asks anything::

    python -m backend.core.shed_ladder CAPTURE...

replays memory recordings (``sovereign_observer``) under the policy of today: when each row would have been on, and
what its processes were charged at that moment. An estimate: the recording was made with everything still held, so a
row stays on longer here than it would in life, and a machine that swaps would stop sooner. What is held INSIDE a program that goes on running is not in a
recording, and is said to be unknown, never nothing.

Tier 0 (``protected_zones.yaml``, zone ``tier0``) is never let go: a table that would end one of its processes, or
that does not say where each of its components runs, is refused whole.
"""
from __future__ import annotations

import math
import sys
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from backend.core import sovereign_state
from backend.core.sovereign_observer import report, swap_watch

KEY, ZONE = "ladder", "tier0"
END, RELEASE, WAIT = "end", "release", "wait"
#: How a row lets go: its process ends; something inside one is dropped; work not yet begun waits.
HOWS = (END, RELEASE, WAIT)
TIERS = (1, 2, 3)

Record = Dict[str, Any]


class Step(NamedTuple):
    name: str
    tier: int
    how: str
    at: str
    rung: int
    swapping_after_s: Optional[float]   # also once the machine has swapped this long, until the alarm clears
    roles: Tuple[str, ...]           # the recorder's roles that end, or that hold what is released


class Went(NamedTuple):
    """One stretch in which a step would have been on."""
    step: str
    after_s: float                   # into the recording
    lasted_s: float
    charged_mb: Optional[float]      # its processes then; None: it ends none, or one could not be read


# -- the table ------------------------------------------------------------------------------------------------

def _names(value: Any, where: str) -> Tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{where} is not a list of the recorder's roles")
    return tuple(value)


def _tier_at(row: Mapping[str, Any], policy: Mapping[str, Any], where: str) -> str:
    """The verdict's tier the row goes at: its own ``at``, or the line of the policy ``at_from`` names."""
    if ("at" in row) == ("at_from" in row):
        raise ValueError(f"{where} needs one of at and at_from")
    found: Any = row.get("at")
    if "at_from" in row:
        found = policy
        for key in str(row["at_from"]).split("."):
            found = found.get(key) if isinstance(found, Mapping) else None
    if not isinstance(found, str):
        raise ValueError(f"{where}: {row.get('at_from', 'at')} names no tier")
    return found


def _step(name: str, row: Any, policy: Mapping[str, Any], state: sovereign_state.Settings) -> Step:
    where = f"{sovereign_state.SECTION}.{KEY}.steps.{name}"
    if not isinstance(row, Mapping) or set(row) - {"tier", "how", "at", "at_from", "swapping_after_s", "roles"}:
        raise ValueError(f"{where} is not a row, or has a key no row has")
    tier, how, after = row.get("tier"), row.get("how"), row.get("swapping_after_s")
    if isinstance(tier, bool) or tier not in TIERS or how not in HOWS:
        raise ValueError(f"{where}: tier is one of {TIERS}, how one of {HOWS}")
    if after is not None and (isinstance(after, bool) or not isinstance(after, (int, float)) or after < 0):
        raise ValueError(f"{where}: swapping_after_s is a number of seconds, or left out")
    at, roles = _tier_at(row, policy, where), _names(row.get("roles"), f"{where}.roles")
    rung = sovereign_state.rung(state, at)
    if not rung or not roles:
        raise ValueError(f"{where} needs a role, and a tier above the calm one")
    return Step(name, tier, how, at, rung, after, roles)


def _protected(section: Mapping[str, Any], components: Sequence[str]) -> Tuple[str, ...]:
    """The roles that hold a Tier 0 component; RAISES unless the table places every one of them, and no other."""
    where = f"{sovereign_state.SECTION}.{KEY}.tier0_roles"
    placed = section.get("tier0_roles")
    if not components or not isinstance(placed, Mapping) or set(placed) != set(components):
        raise ValueError(f"{where} does not place exactly the components of the {ZONE} zone")
    return tuple(role for name, roles in placed.items() for role in _names(roles, f"{where}.{name}"))


def _waits(step: Step) -> float:
    return math.inf if step.swapping_after_s is None else step.swapping_after_s


def parse(policy: Mapping[str, Any], components: Sequence[str], state: sovereign_state.Settings) -> List[Step]:
    """The table of *policy* (the whole policy), first to go first. RAISES ValueError saying what does not hold."""
    section = (policy.get(sovereign_state.SECTION) or {}).get(KEY)
    rows = section.get("steps") if isinstance(section, Mapping) else None
    if not isinstance(rows, Mapping) or not rows:
        raise ValueError(f"{sovereign_state.SECTION}.{KEY}.steps is missing from the policy")
    kept = _protected(section, components)
    steps = sorted((_step(str(name), row, policy, state) for name, row in rows.items()), key=lambda s: s.tier)
    for step in steps:
        if step.name in components or step.how == END and set(step.roles) & set(kept):
            raise ValueError(f"{step.name} is {ZONE}: it is never let go")
    if [s.rung for s in steps] != sorted(s.rung for s in steps):
        raise ValueError("a step goes before one of a lower tier")
    if any(a.tier < b.tier and _waits(a) > _waits(b) for a in steps for b in steps):
        raise ValueError("a step goes before one of a lower tier when the machine swaps")
    return steps


def configured() -> List[Step]:
    """The policy's table, held against the operator's ``tier0`` zone."""
    from backend.core import policy_file
    from backend.core.ouroboros.governance import protected_zones

    found = protected_zones.manifest()
    named = [name for zone in found.zones if zone.name == ZONE for name in zone.components]
    return parse(policy_file.sections(), named, sovereign_state.settings())


# -- the replay -------------------------------------------------------------------------------------------------

def _sizes(sample: Record, step: Step) -> List[Optional[float]]:
    """What each process of *step*'s roles, and each they started, is charged (MB); empty when none runs."""
    return [p.get("footprint_mb") for p in sample["procs"] if str(p["role"]).split("/")[0] in step.roles]


def _charged(sizes: Sequence[Optional[float]], step: Step) -> Optional[float]:
    return None if step.how != END or None in sizes else float(sum(filter(None, sizes)))


def _judged(rows: Iterable[Record], state: sovereign_state.Settings, swapping: Optional[swap_watch.Rules],
            ) -> Iterable[Tuple[float, Record, int, float]]:
    """(seconds on the machine's clock, sample, rung of the verdict, the longest the machine has swapped under the
    alarm that is on now, -1 when none is) for each whole sample."""
    gate, watch, swapped = sovereign_state.TierGate(state), swapping and swap_watch.SwapWatch(swapping), -1.0
    for sample in sorted(report.samples(rows), key=lambda s: s["mono_ns"]):
        system = sample.get("system") or {}
        if "procs" not in sample or any(term not in system for term in state.headroom_terms):
            continue
        gate.observe(sum(system[term] for term in state.headroom_terms), sample["mono_ns"])
        changed = watch.observe(system, sample["mono_ns"] / 1e9) if watch else None
        hot = watch.hot_s() if watch else None
        if changed and not changed["on"]:
            swapped = -1.0
        elif hot is not None:
            swapped = max(swapped, hot)
        yield sample["mono_ns"] / 1e9, sample, gate.level, swapped


def replay(rows: Iterable[Record], steps: Sequence[Step], state: sovereign_state.Settings,
           swapping: Optional[swap_watch.Rules]) -> Tuple[float, List[Went]]:
    """(seconds recorded, every stretch each step would have been on, in the order they began)."""
    began: Dict[str, Tuple[float, Optional[float]]] = {}
    out: List[Went] = []
    first = now = None                                                           # type: Optional[float]

    def over(name: str) -> None:
        since, charged = began.pop(name)
        out.append(Went(name, since - first, now - since, charged))              # type: ignore[operator]

    for now, sample, rung, swapped in _judged(rows, state, swapping):
        first = now if first is None else first
        for step in steps:
            sizes = _sizes(sample, step)
            on = bool(sizes) and (rung >= step.rung or swapped >= _waits(step))
            if on and step.name not in began:
                began[step.name] = now, _charged(sizes, step)
            elif not on and step.name in began:
                over(step.name)
    for name in list(began):
        over(name)
    return (now - first if first is not None else 0.0), sorted(out, key=lambda w: w.after_s)


# -- the report ------------------------------------------------------------------------------------------------

def _line(step: Step, went: Sequence[Went], recorded_s: float) -> Tuple[Any, ...]:
    mine = [w for w in went if w.step == step.name]
    on, held = sum(w.lasted_s for w in mine), [w.charged_mb for w in mine if w.charged_mb is not None]
    mb = [report.quantile(held, 0.5), max(held, default=None)] if step.how == END else ["unknown"] * 2
    after = step.swapping_after_s
    at = step.at + ("" if after is None else f" or swapping {after:g} s" if after else " or swapping")
    return (step.tier, step.name, step.how, at, len(mine),
            round(on / 60, 1), f"{100 * on / recorded_s:.0f} %" if recorded_s else None, *mb)


def text(title: str, steps: Sequence[Step], found: Sequence[Tuple[float, List[Went]]]) -> str:
    """One table over all of *found* (:func:`replay`'s answers)."""
    recorded, went = sum(s for s, _ in found), [w for _, some in found for w in some]
    return report.table(f"{title}: {recorded / 60:.0f} minutes recorded",
                        ("tier", "part", "how", "at", "times", "min on", "of it", "MB median", "MB most"),
                        [_line(step, went, recorded) for step in steps])


def main(argv: Sequence[str]) -> int:
    """0 whatever it finds (it only looks); 2 when it could not look."""
    from backend.core import policy_file
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        steps, state = configured(), sovereign_state.settings()
        swapping = swap_watch.parse(policy_file.section(sovereign_state.SECTION)["state"].get("swapping"))
        found = [replay(report.load(path), steps, state, swapping) for path in argv]
    except (OSError, ValueError) as exc:
        print(f"shed_ladder: {exc}", file=sys.stderr)
        return 2
    for path, one in zip(argv, found):
        print(text(path, steps, [one]))
    if len(found) > 1:
        print(text(f"All {len(found)} recordings", steps, found))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
