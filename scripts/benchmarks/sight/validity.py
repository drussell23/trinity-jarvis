"""Whether a run measured what it says it measured.

A run used to end ``ok`` whenever nothing raised, so a run that measured nothing said so
too. 2026-12-14: the end-to-end run 20261214T054015Z drew 14 changes, the window server
delivered none of them (the test window was on a Space not showing), and the run ended
``ok``; level 3 runs ended ``ok`` with a brain ``unreachable``. Two checks now:

* **before** (:func:`preflight`): every brain path the run will ask can be asked here --
  the job's model named, its lane switched on, its key held, its price known (the same
  checks the paid seam makes, read without spending), the Mind answering. One that
  cannot refuses the run before anything starts, naming it (leave it out with ``--path``).
* **after** (:func:`evaluate_run_validity`): the rows read back. The first of these
  decides the run's end:

  ``invalid_env``        a path could not be asked after all (``ask.UNUSABLE``, ``unreachable``)
  ``invalid_blackout``   a change drawn on screen the window server did not deliver within
                         ``sight_bench.max_unexplained_gap_s`` -- the capture saw nothing,
                         whatever the motion gate would have kept
  ``invalid_incomplete`` a planned scene has no row
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, List, Mapping, Optional, Sequence, Set

from . import ask, rows, settings
from .settings import Refused

#: Outcomes of a sample that say a brain path could not be asked here.
UNASKABLE = frozenset(ask.UNUSABLE) | {"unreachable"}
INVALID = ("invalid_env", "invalid_blackout", "invalid_incomplete")


@dataclass(frozen=True)
class Verdict:
    name: str
    why: str


# -- before -----------------------------------------------------------------------------------

def planned_paths(cases: Iterable[Any]) -> List[str]:
    """Every brain path *cases* will ask, in first-asked order (level 3: ``paths``; end to end:
    ``cascade``; the local levels ask none)."""
    seen: List[str] = []
    for case in cases:
        for name in tuple(getattr(case, "paths", ())) + tuple(getattr(case, "cascade", ())):
            if name not in seen:
                seen.append(name)
    return seen


def _paid_path_blocked(path: Mapping[str, Any]) -> str:
    """Why the paid *path* (its policy entry) cannot be asked here; "" when it can."""
    from backend.core import paid_prices, voice_brain_lane as lane
    from backend.core.ouroboros.governance import paid_lanes

    if path.get("job"):                                  # its model named by the job (assistant_models)
        try:
            spec = lane.job_spec(str(path["job"]))
        except lane.BrainFault as fault:
            return f"{fault.kind}: {fault.detail}"
        provider, model = str(spec["provider"]), str(spec["model"])
    else:                                                # the lane's own provider, its model named here
        provider, model = lane.LANE, str(path.get("model") or "")
    for verdict in (paid_lanes.allowed_verdict(provider), paid_lanes.configured_verdict(provider)):
        if not verdict.allowed:
            return f"{provider}: {verdict.reason}"
    if paid_prices.price_of(provider, model) is None:
        return f"{provider}/{model} has no price in paid_model_prices"
    return ""


async def path_blocked(path_name: str) -> str:
    """Why *path_name* cannot be asked here; "" when it can. Nothing is spent or started."""
    from . import level3

    path = level3.path(path_name)
    if path["via"] == "mind":
        return await ask.mind_reachable()
    return _paid_path_blocked(path)


async def preflight(cases: Iterable[Any]) -> None:
    """:class:`Refused` naming every planned path that cannot be asked here."""
    blocked = [(name, await path_blocked(name)) for name in planned_paths(cases)]
    said = [f"{name} ({why})" for name, why in blocked if why]
    if said:
        raise Refused("a brain path this run would ask cannot be asked here: " + "; ".join(said)
                      + " -- fix it, or leave it out with --path")


# -- after ------------------------------------------------------------------------------------

def _unaskable(samples: Sequence[Mapping[str, Any]]) -> Optional[Verdict]:
    found = sorted({f"{row.get('provider_path') or (row.get('case') or {}).get('path') or '?'}: {row['outcome']}"
                    for row in samples if row.get("outcome") in UNASKABLE})
    return Verdict("invalid_env", "a path could not be asked: " + ", ".join(found)) if found else None


def undelivered_s(row: Mapping[str, Any]) -> Optional[float]:
    """How long the step of a ``noticed`` *row* went without the window server delivering a
    frame: to the first one after it, or to when the row was written when none came. None
    when the row does not say (a run before ``delivered_ns`` was recorded)."""
    stages = row.get("stages") or {}
    if "delivered_ns" not in stages or "drawn_ns" not in stages:
        return None
    until = int(stages["delivered_ns"]) or int(row.get("t_ns") or 0)
    return max(0.0, (until - int(stages["drawn_ns"])) / 1e9)


def _blackout(samples: Sequence[Mapping[str, Any]]) -> Optional[Verdict]:
    limit = settings.number("max_unexplained_gap_s")
    gaps = [(gap, row) for row in samples if row.get("what") == "noticed"
            for gap in [undelivered_s(row)] if gap is not None and gap > limit]
    if not gaps:
        return None
    gap, row = max(gaps, key=lambda pair: pair[0])
    return Verdict("invalid_blackout", f"{len(gaps)} change(s) drawn the window server did not deliver within "
                                       f"{limit:g} s (longest {gap:.1f} s, {row.get('scenario')} "
                                       f"{row.get('label') or ''}): was the test window on the screen showing?")


def _incomplete(header: Mapping[str, Any], samples: Sequence[Mapping[str, Any]]) -> Optional[Verdict]:
    planned: Set[str] = {str(case["scene"]) for case in header.get("cases") or ()
                         if isinstance(case, Mapping) and case.get("scene")}
    missing = sorted(planned - {str(row.get("scenario")) for row in samples})
    return Verdict("invalid_incomplete", "no row for scene(s): " + ", ".join(missing)) if missing else None


def evaluate_run_validity(found: Sequence[Mapping[str, Any]]) -> Optional[Verdict]:
    """The run's rows (:func:`rows.load`) judged: the first way it is invalid, or None."""
    header = next(iter(rows.of_kind(found, "run")), {})
    samples = rows.of_kind(found, "sample")
    for verdict in (_unaskable(samples), _blackout(samples), _incomplete(header, samples)):
        if verdict is not None:
            return verdict
    return None


__all__ = ["INVALID", "UNASKABLE", "Verdict", "evaluate_run_validity", "path_blocked", "planned_paths",
           "preflight", "undelivered_s"]
