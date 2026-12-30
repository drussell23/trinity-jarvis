"""desktop -- what seeing the WHOLE desktop costs, beside today's allow-list filter.

Tier 1 sees every app (spec W1). A frame is no bigger for it; what can grow
is how often a frame changes and how much of it, and what the capture
source spends composing it. Each case is one of the policy's
(``sight_bench.phase0.desktop.layouts``), the same screen each time:

    today's filter, the production stream     what live sight does now
    today's filter, the helper                the same filter, held the Tier 1 way
    the whole desktop, the helper             nothing left out, held the same way

The last two differ in the filter alone, so their difference is the price;
production has no whole-desktop mode yet, which is why the helper stands in.
The machinery, rates, scenes and bars are ``layouts``' own. The test window
plays the scene (still / video); every other window is as the operator left
it, so the figures are for THAT desktop: say in the condition what was open.

``desktop``       a row per case and repeat, as a ``layout`` row, and: changed frames a
                  second, and the share of a frame the source called changed.
``desktop_cost``  per scene, the whole desktop less today's filter (medians over the repeats).

THE WHOLE DISPLAY IS CAPTURED: only with ``--allow-full-display``. No pixel
is written, sent or read as text; the helper keeps counts.
"""
from __future__ import annotations

import collections
import dataclasses
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .. import guards, rows, settings, testwindow
from ..settings import Refused
from . import layouts, textscore
from .helper import built

CAPTURES = True
FULL_DISPLAY = True
#: What the two filters are compared on: a row's metric names.
COMPARED = ("cpu_pct.capture", "footprint_mb.capture", "changes_per_s", "changed_share")
Found = Dict[Tuple[str, str], List[Mapping[str, Any]]]     # (layout, kind) -> each repeat's metrics


@dataclasses.dataclass(frozen=True)
class Case(layouts.Case):
    def named(self) -> Dict[str, Any]:
        return {**super().named(), "filter": str(self.spec["filter"])}


def plan(args: Any) -> List[Case]:
    """Every layout over every scene, then all of it again: what drifts meanwhile falls on both filters."""
    look = testwindow.theme(args.theme or settings.names("window", "themes")[0])
    known: Mapping[str, Mapping[str, Any]] = settings.get("phase0", "desktop", "layouts")
    compared()                                           # a comparison that cannot be made is refused now
    kinds: Mapping[str, str] = settings.get("phase0", "layouts", "scenes")
    once = [Case(str(name), dict(spec), str(kind), str(scene), look)
            for kind, scene in kinds.items() for name, spec in known.items()]
    return once * int(settings.number("phase0", "desktop", "repeats"))


def compared() -> Tuple[str, str]:
    """The layouts whose difference is the price: (the whole desktop's, today's filter's)."""
    names = settings.names("phase0", "desktop", "compare")
    known = settings.get("phase0", "desktop", "layouts")
    if len(names) != 2 or any(name not in known for name in names):
        raise Refused(f"sight_bench.phase0.desktop.compare must be two of its layouts, not {list(names)}")
    return names[0], names[1]


describe = layouts.describe


def allowed_apps() -> List[str]:
    """What today's filter shows, by the capture scope's own rule: its list and the test window, less
    what is protected."""
    from backend.vision import capture_scope

    try:
        names = capture_scope.may_be_seen(testwindow.granted())
    except capture_scope.ScopeUnsettled as exc:
        raise Refused(f"the capture scope could not be decided: {exc}") from exc
    return sorted(name for name in names if capture_scope.permitted(name, names))


def looked(case: Case) -> Dict[str, Any]:
    return {"look_at": "display", "filter": case.spec["filter"], "apps": ",".join(allowed_apps())}


def changes(metrics: Mapping[str, Any], seconds: float) -> Dict[str, Any]:
    """Changed frames a second, and the mean share of a frame that changed where the source said.
    (The production ring is sent changed frames only: ``skip_idle_frames``.)"""
    count = metrics.get("ring_copied", metrics.get("ring_delivered", 0))
    out: Dict[str, Any] = {"changes_per_s": round(count / seconds, 2)}
    if metrics.get("changes_said"):
        out["changed_share"] = round(metrics["changed_shares"] / metrics["changes_said"], 4)
    return out


def extra(whole: Sequence[Mapping[str, Any]], allowed: Sequence[Mapping[str, Any]]) -> Dict[str, float]:
    """Per metric read on both sides: the median of *whole*'s repeats less that of *allowed*'s."""
    out: Dict[str, float] = {}
    for name in COMPARED:
        more, less = ([row[name] for row in side if name in row] for side in (whole, allowed))
        if more and less:
            out[f"extra.{name}"] = round(textscore.quantile(more, 0.5) - textscore.quantile(less, 0.5), 4)
    return out


def _cost_rows(run: rows.Run, found: Found) -> None:
    whole, allowed = compared()
    for kind, scene in settings.get("phase0", "layouts", "scenes").items():
        metrics = extra(found[whole, kind], found[allowed, kind])
        run.sample("desktop_cost", scenario=scene, case={"kind": kind, "whole": whole, "allowed": allowed},
                   metrics=metrics, outcome="ok" if metrics else "not_read")


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    binary = await built(layouts.SOURCE)
    found: Found = collections.defaultdict(list)
    for case in cases:
        guards.check_ready(os_reader)
        row = await layouts.measured(case, seed, os_reader, binary, looked(case))
        row["metrics"].update(changes(row["metrics"], row["seconds"]))
        run.sample("desktop", scenario=case.scene, case=case.named(), **row)
        found[case.layout, case.kind].append(row["metrics"])
    _cost_rows(run, found)


__all__: List[str] = ["CAPTURES", "COMPARED", "Case", "FULL_DISPLAY", "allowed_apps", "changes", "compared", "describe",
                      "extra", "looked", "plan", "run_cases"]
