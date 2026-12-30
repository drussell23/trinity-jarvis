"""charges -- whose memory grew, worked out from each process's footprint at each stage. Pure arithmetic."""
from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Sequence

Held = Mapping[str, Optional[float]]                  # process -> MB; None: it could not be read


def readable(stages: Sequence[Held]) -> List[str]:
    """The processes read at every one of *stages*."""
    return [name for name in (stages[0] if stages else ()) if all(held.get(name) is not None for held in stages)]


def grew(stages: Sequence[Held]) -> Dict[str, float]:
    """Per process read throughout: the most it held after the first stage and before the last, less the first."""
    return {name: round(max(held[name] for held in stages[1:-1]) - stages[0][name], 2)       # type: ignore[operator,type-var]
            for name in readable(stages)} if len(stages) > 2 else {}


def kept(stages: Sequence[Held]) -> Dict[str, float]:
    """Per process read throughout: what it held at the last stage, less the first (not given back)."""
    return {name: round(stages[-1][name] - stages[0][name], 2) for name in readable(stages)}  # type: ignore[operator]


def per_surface(by_count: Mapping[int, Mapping[str, float]], surface_mb: float) -> Dict[str, float]:
    """How much of ONE more held surface each process grew by (1: all of it is charged there), from its
    growth with the fewest and the most held. What a stream costs whatever is held cancels out."""
    fewest, most = min(by_count), max(by_count)
    if fewest == most or surface_mb <= 0:
        return {}
    added = (most - fewest) * surface_mb
    return {name: round((by_count[most][name] - by_count[fewest][name]) / added, 3)
            for name in by_count[most] if name in by_count[fewest]}


def of_pool(by_count: Mapping[int, Mapping[str, float]], pool_mb: float) -> Dict[str, float]:
    """Each process's growth with the most held, as a share of the stream's whole pool: a pool made at
    once grows its owner the same however few are held, and ``per_surface`` cannot see it."""
    return {name: round(more / pool_mb, 3) for name, more in by_count[max(by_count)].items()} if pool_mb > 0 else {}


def charged(shares: Mapping[str, float], at_least: float) -> List[str]:
    return sorted(name for name, share in shares.items() if share >= at_least)


__all__ = ["Held", "charged", "grew", "kept", "of_pool", "per_surface", "readable"]
