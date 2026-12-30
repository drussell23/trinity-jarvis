"""attribution -- a run's memory, a turn at a time: what a turn leaves behind, and what holds it.

Two readers. :func:`steady_state` is in EVERY report: the kernel's footprint at the end of each turn
once the boot is over, fitted against the turn's number -- MB a turn, held to the policy's bound
(``measured_run.memory``), so a leak cannot come back unseen. The rest reads the rows a run made for
attribution keeps (``memory-attribution.jsonl``, ``backend/core/memory_attribution``): each block the
guide marked with its own figure, split into Python's part and the rest; each stage a turn's record
names with what the turns that ran it left; what survived each look, by type, and who holds it; the
containers that kept growing look after look; the memory regions that grew where the rest was the
larger part; and, where the tracer was let on for a few turns, the stacks whose allocations were
still alive when it ended.

Pure: rows in, numbers and text out.
"""
from __future__ import annotations

import bisect
import re
from collections import Counter, defaultdict
from statistics import median
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from backend.core.sovereign_observer import report as observer

from . import figures

Row = Mapping[str, Any]
TURN, DEEP, TRACE, ERROR, KERNEL, PHASE = "turn", "deep", "trace", "error", "kernel", "phase "
FOOTPRINT = "footprint_mb"
_LENGTH = re.compile(r"\[\d+\]")


def _rounded(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, 1) + 0.0


# -- every run: what a turn leaves behind ----------------------------------------------------------

def steady_state(samples: Sequence[Row], whens: Sequence[float], began: float, bounds: Mapping[str, float]) -> Dict[str, Any]:
    """MB the kernel keeps a turn once settled: its footprint just before the next turn began, fitted
    against the turn's number. *whens*: when each turn began. ``mb_per_turn`` is None under ``min_turns``."""
    kernel = sorted((s["t"], figures.sizes(s)[KERNEL]) for s in samples if KERNEL in figures.sizes(s))
    stamps = [t for t, _ in kernel]
    turns = sorted(w for w in whens if w >= began + bounds["after_boot_s"])
    points: List[Tuple[float, float]] = []
    for index, when in enumerate(turns):
        last = bisect.bisect_left(stamps, turns[index + 1]) if index + 1 < len(turns) else len(stamps)
        if last and stamps[last - 1] >= when:
            points.append((float(index), kernel[last - 1][1]))
    enough = len(points) >= bounds["min_turns"]
    found = _rounded(figures.slope(points)) if enough else None
    return {"turns": len(points), "mb_per_turn": found, "limit": bounds["max_mb_per_turn_steady_state"],
            "needed": int(bounds["min_turns"]), "over": found is not None and found > bounds["max_mb_per_turn_steady_state"]}


def said_steady(found: Row) -> str:
    head = "  what a turn leaves behind (kernel, once settled): "
    if found["mb_per_turn"] is None:
        return f"{head}not said: only {found['turns']} turns after the boot ({found['needed']} needed)\n"
    return (f"{head}{found['mb_per_turn']:.1f} MB a turn over {found['turns']} turns (limit {found['limit']})"
            + ("  ** OVER **" if found["over"] else "") + "\n")


# -- a run made for attribution ----------------------------------------------------------------------

def _of(rows: Sequence[Row], kind: str) -> List[Row]:
    return [row for row in rows if row.get("kind") == kind]


def _per_turn(turns: Sequence[Row], key: str) -> Optional[float]:
    return _rounded(figures.slope([(float(t["n"]), t[key]) for t in turns if t.get(key) is not None]))


def _kept(looks: Sequence[Row], key: str) -> Optional[float]:
    """*key* added up over *looks*; None when none of them says."""
    found = [look[key] for look in looks if look.get(key) is not None]
    return _rounded(sum(found)) if found else None


def blocks(rows: Sequence[Row]) -> List[Dict[str, Any]]:
    """Each block the guide marked, between its look and the next: how long, how many turns, what it
    left held (after a collection), how much of that is Python's (the survivors' own bytes, over the
    looks that closed inside it) and how much is not, and MB a turn."""
    marks = [row for row in _of(rows, DEEP) if str(row.get("why", "")).startswith(PHASE)]
    out = []
    for here, after in zip(marks, marks[1:]):
        turns = [t for t in _of(rows, TURN) if t["phase"] == here["phase"]]
        looks = [look for look in _of(rows, DEEP) if here["t"] < look["t"] <= after["t"]]
        minutes = (after["t"] - here["t"]) / 60.0
        held = after["after"][FOOTPRINT] - here["after"][FOOTPRINT]
        out.append({"block": here["phase"], "turns": len(turns), "minutes": round(minutes, 1), "held_mb": _rounded(held),
                    "python_mb": _kept(looks, "python_mb"), "native_mb": _kept(looks, "native_mb"),
                    "mb_per_turn": _per_turn(turns, FOOTPRINT),
                    "mb_per_minute": _rounded(held / minutes) if minutes > 0 else None})
    return out


def _changes(rows: Sequence[Row]) -> List[Tuple[Set[str], float]]:
    """Each turn after the first: the stages it ran, and the footprint's change since the turn before."""
    turns = _of(rows, TURN)
    return [(set(turn["stages"]), turn[FOOTPRINT] - before[FOOTPRINT]) for before, turn in zip(turns, turns[1:])
            if None not in (turn.get(FOOTPRINT), before.get(FOOTPRINT))]


def _middle(changes: Sequence[float]) -> Optional[float]:
    return _rounded(median(changes)) if changes else None


def by_stage(rows: Sequence[Row], top: int) -> List[Dict[str, Any]]:
    """What a turn leaves, by the stages it ran: for each stage a turn's record names, the median
    change over the turns that ran it, beside the turns that did not. Nothing here lists kinds of
    turn: the stages are the turns' own, and the one that matters is the one with the widest gap."""
    changes = _changes(rows)
    out = []
    for stage in sorted({stage for stages, _ in changes for stage in stages}):
        ran = [change for stages, change in changes if stage in stages]
        rest = [change for stages, change in changes if stage not in stages]
        out.append({"stage": stage, "turns": len(ran), "mb_per_turn": _middle(ran), "without": _middle(rest),
                    "all_mb": _rounded(sum(ran))})
    return sorted(out, key=_gap)[:top]


def _gap(row: Row) -> float:
    """Widest gap first; a stage every turn ran has no other turns to stand beside, and is told last."""
    return float("inf") if row["without"] is None else row["without"] - row["mb_per_turn"]


def _added(rows: Sequence[Row], key: str, top: int) -> List[Tuple[str, int]]:
    """The counts each look keeps under *key*, added up by name: the *top* largest."""
    total: Counter = Counter()
    for row in _of(rows, DEEP):
        total.update(row.get(key) or {})
    return total.most_common(top)


def survivors(rows: Sequence[Row], top: int) -> List[Dict[str, Any]]:
    """The objects alive at a look that were not alive at the look before, by type, added up."""
    return [{"type": name, "survived": count} for name, count in _added(rows, "types", top)]


def grown_types(rows: Sequence[Row], top: int) -> List[Dict[str, Any]]:
    """The types whose count rose between looks, added up: what the leak is made of (a count does
    not depend on where an object lives, so this holds where an address was used twice)."""
    total: Counter = Counter()
    for row in _of(rows, DEEP):
        total.update((row.get("grown") or {}).get("types") or {})
    return [{"type": name, "grew": count} for name, count in total.most_common(top)]


def growing(rows: Sequence[Row], top: int) -> List[Dict[str, Any]]:
    """The containers that grew at one settled look after another (nothing traced), by who holds them:
    the most looks in a row any look found, and what they gained in all -- the longest run first."""
    total: Dict[str, List[float]] = defaultdict(lambda: [0, 0, 0.0])
    for row in _of(rows, DEEP):
        for one in row.get("growing") or ():
            kept = total[_LENGTH.sub("[...]", one["held by"])]
            kept[0], kept[1], kept[2] = max(kept[0], one["looks"]), kept[1] + one["grew"], kept[2] + one["mb"]
    ranked = sorted(total.items(), key=lambda item: (-item[1][0], -item[1][2]))[:top]
    return [{"looks": looks, "grew": grew, "about_mb": _rounded(mb), "held by": path} for path, (looks, grew, mb) in ranked]


def holders(rows: Sequence[Row], top: int) -> List[Dict[str, Any]]:
    """Who held what survived, what grew and the largest new buffers, added up over the looks (a
    container's length left out, so one holder that grew is one line)."""
    total: Counter = Counter()
    for row in _of(rows, DEEP):
        for path, seen in (row.get("retainers") or {}).items():
            total[_LENGTH.sub("[...]", path)] += seen
    return [{"seen": seen, "held by": path} for path, seen in total.most_common(top)]


def stacks(rows: Sequence[Row], top: int) -> List[Dict[str, Any]]:
    """Where what was still alive at the end of a traced window was allocated: MB by stack, added up."""
    total: Dict[str, float] = defaultdict(float)
    for row in _of(rows, DEEP):
        for one in row.get("stacks") or ():
            total[one["stack"]] += one["mb"]
    ranked = sorted(total.items(), key=lambda item: -item[1])[:top]
    return [{"mb": _rounded(mb), "allocated at": stack} for stack, mb in ranked]


def natives(rows: Sequence[Row]) -> List[Dict[str, Any]]:
    """The native buffers Python objects own at the last look, beside the first."""
    looks = _of(rows, DEEP)
    first, last = (looks[0].get("native") or {}, looks[-1].get("native") or {}) if looks else ({}, {})
    out = [{"kind": kind, "count": now["count"], "mb": now["mb"],
            "grew_mb": _rounded(now["mb"] - first.get(kind, {}).get("mb", 0.0))} for kind, now in last.items()]
    return sorted(out, key=lambda row: -row["grew_mb"])


def regions(rows: Sequence[Row], top: int) -> List[Dict[str, Any]]:
    """Memory by who asked the OS for it, where it grew: written MB and regions more, added up over
    the looks whose block kept mostly what is not Python's (the others do not write it)."""
    total: Dict[str, List[float]] = defaultdict(lambda: [0.0, 0])
    for row in _of(rows, DEEP):
        for name, one in (row.get("regions") or {}).items():
            total[name][0] += one["mb"]
            total[name][1] += one["count"]
    ranked = sorted(total.items(), key=lambda item: -item[1][0])[:top]
    return [{"region": name, "grew_mb": _rounded(mb), "more_regions": count} for name, (mb, count) in ranked]


def windows(rows: Sequence[Row]) -> List[Dict[str, Any]]:
    """Each time the tracer was let on, as it ended: for how many turns, whether the breaker ended it,
    and three times kept apart -- the event loop's longest absence, the worker's work with the tracer
    on, and the worker's work on the closing look after the tracer was stopped."""
    return [{"phase": row["phase"], "turns": row["turns"], "frames": row["frame_depth"], "ended": row["state"],
             "stall_ms": row["stall_ms"], "overhead_ms": row["overhead_ms"], "post_ms": row["post_ms"], "why": row["why"]}
            for row in _of(rows, TRACE) if row["state"] != "opened"]


def refusals(rows: Sequence[Row]) -> List[Dict[str, Any]]:
    """Why the tracer stayed off after the looks that could have let it on, the most often first."""
    found = Counter(row["tier_b"] for row in _of(rows, DEEP) if row.get("tier_b"))
    return [{"looks": seen, "the tracer stayed off because": why} for why, seen in found.most_common()]


def collections(rows: Sequence[Row]) -> Dict[str, Any]:
    """What the looks' collections freed (garbage, not a leak), and what the instrument cost."""
    looks = _of(rows, DEEP)
    freed = [max(0.0, look["before"][FOOTPRINT] - look["after"][FOOTPRINT]) for look in looks
             if None not in (look["before"].get(FOOTPRINT), look["after"].get(FOOTPRINT))]
    return {"looks": len(looks), "freed_mb": _rounded(sum(freed)), "largest_mb": _rounded(max(freed, default=0.0)),
            "cost_s": round(sum(look["cost_ms"] for look in looks) / 1000.0, 1),
            "traced_turns": sum(1 for turn in _of(rows, TURN) if turn.get("traced")), "errors": len(_of(rows, ERROR))}


def _table(title: str, rows: Sequence[Row], names: Sequence[str]) -> str:
    return observer.table(title, names, [["-" if row.get(name) is None else row[name] for name in names] for row in rows])


def _footer(rows: Sequence[Row]) -> str:
    found, failed = collections(rows), _of(rows, ERROR)
    lines = [f"  collections freed {found['freed_mb']} MB of garbage over {found['looks']} looks "
             f"(the largest {found['largest_mb']} MB): that much was never a leak",
             f"  the instrument: {found['cost_s']} s of looks; {found['traced_turns']} of "
             f"{len(_of(rows, TURN))} turns ran with the tracer on"]
    lines += [f"  {len(failed)} look(s) failed: {failed[-1].get('why')}"] if failed else []
    return "\n".join(lines) + "\n"


def text(rows: Sequence[Row], policy: Mapping[str, Any]) -> str:
    """The attribution of a run that recorded it; '' for a run that did not."""
    if not _of(rows, TURN) and not _of(rows, DEEP):
        return ""
    top_types, top_stacks = int(policy["top_types"]), int(policy["top_stacks"])
    return "".join([
        _table("What each block left behind (MB; held = after a collection; python = the bytes of what survived;\n"
               "native = the rest of what was held; a turn = least squares over its turns)",
               blocks(rows), ("block", "turns", "minutes", "held_mb", "python_mb", "native_mb", "mb_per_turn", "mb_per_minute")),
        _table("What a turn leaves, by the stages it ran (MB, median change from the turn before; without = the other turns)",
               by_stage(rows, top_types), ("stage", "turns", "mb_per_turn", "without", "all_mb")),
        _table("What survived a look: objects alive that were not at the look before", survivors(rows, top_types),
               ("type", "survived")),
        _table("Types that grew between looks (objects)", grown_types(rows, top_types), ("type", "grew")),
        _table("Who holds them, the containers that grew (+n) and the largest new buffers", holders(rows, top_types),
               ("seen", "held by")),
        _table("Containers that kept growing, one settled look after another (nothing traced; about_mb = what their\n"
               "new entries weigh, estimated from the newest ones)", growing(rows, top_types),
               ("looks", "grew", "about_mb", "held by")),
        _table("Native buffers Python objects own (last look)", natives(rows), ("kind", "count", "mb", "grew_mb")),
        _table("Memory regions that grew where most of what a block kept is not Python's (MB written)",
               regions(rows, top_types), ("region", "grew_mb", "more_regions")),
        _table("The tracer's windows (tier B; stall_ms = the event loop's longest absence, overhead_ms = the worker's\n"
               "work with the tracer on, post_ms = its work after the tracer was stopped, off the loop)", windows(rows),
               ("phase", "turns", "frames", "ended", "stall_ms", "overhead_ms", "post_ms", "why")),
        _table("Why the tracer stayed off", refusals(rows), ("looks", "the tracer stayed off because")),
        _table("Where what was still alive at a window's end was allocated (traced windows only, MB)", stacks(rows, top_stacks),
               ("mb", "allocated at")), _footer(rows)])
