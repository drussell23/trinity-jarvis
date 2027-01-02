"""observers -- what hearing EVERY app costs, up to a pool of so many.

Tier 1 hears window and focus changes from each regular app with a window on
screen, up to a limit (spec 13.2). One observer is known to work; what a
pool of them costs, and whether the news still comes in time, is not. The
apps are those running (none is started), front to back as their windows
lie, which is the nearest thing to "most recently focused" a newcomer can
ask for. A pool of 0 is the same wait with nobody observed: the baseline.

Three kinds of window, one case each:

``quiet``   per pool size: nothing touched. What a standing pool costs.
``used``    the largest pool, while the operator uses the Mac as usual: what it costs to be told.
``lag``     the largest pool, while the operator moves between apps and fields: a focus change
            SEEN by asking (every ``ax.poll_s``) against the notification of it HEARD. Kept
            apart from ``used`` because the asking costs something itself.

``observer_attach``  per app: how long attaching took, and how many notifications it took.
``observer_cost``    this process's CPU, wake-ups and footprint; the same of the apps observed or
                     not, always the same apps, so what being observed costs THEM shows between sizes;
                     notifications a second and the most in ``burst_s``.
``observer_heard``   per app and notification: how many.
``observer_lag``     the lag, the changes nothing was heard of, and those of apps outside the pool.

An app is written by its bundle id. No title, text or address is read, let alone written, and
nothing is set: an Electron app is observed as it answers a client that asks for nothing.
"""
from __future__ import annotations

import asyncio
import collections
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .. import guards, rows, settings
from ..settings import Refused
from . import axfacts, axread, textscore

CAPTURES = False
QUIET, USED, LAG = "quiet", "used", "lag"
_MB = 1024 * 1024
ASKED = {QUIET: "do not touch the Mac", USED: "use the Mac as you do, in several apps",
         LAG: "move between apps, windows and fields"}


@dataclass(frozen=True)
class Case:
    window: str
    pool: int                        # how many of *apps* are observed, from the front
    apps: Tuple[axread.App, ...]     # every app there is to observe, front first

    def named(self) -> Dict[str, Any]:
        return {"window": self.window, "pool": self.pool}


def _number(*path: str) -> float:
    return settings.number("phase0", "observers", *path)


def plan(args: Any) -> List[Case]:
    found = tuple(axread.on_screen())
    if not found:
        raise Refused("no regular app has a window on screen: open the ones you use (the probe starts none)")
    sizes = sorted({min(size, len(found)) for size in settings.whole_numbers("phase0", "observers", "pool_sizes")})
    return [Case(QUIET, size, found) for size in sizes] + [Case(kind, sizes[-1], found) for kind in (USED, LAG)]


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{**case.named(), "apps": [app.bundle for app in case.apps]} for case in cases]


# ------------------------------------------------------------------ what is heard, and seen by asking
class Pool:
    """What the observed apps said, and the focus changes asking showed."""

    def __init__(self, case: Case) -> None:
        self._pids = {app.pid for app in case.apps[:case.pool]}
        self._lag_on = set(settings.names("phase0", "observers", "lag_on"))
        self.heard: "collections.Counter[Tuple[str, str]]" = collections.Counter()
        self.at_ns: List[int] = []                       # every notification
        self.told_ns: List[int] = []                     # those a focus change is told by
        self.seen_ns: List[int] = []                     # focus changes, seen in an observed app
        self.outside = 0                                 # and in any other
        self._last: Any = None

    def hears(self, app: axread.App) -> Any:
        def heard(name: str, at_ns: int) -> None:
            self.heard[app.bundle, name] += 1
            self.at_ns.append(at_ns)
            if name in self._lag_on:
                self.told_ns.append(at_ns)
        return heard

    def tick(self) -> None:
        """Ask what has the keyboard, whoever's it is. Nothing given is not a change."""
        focused = axread.focused_anywhere()
        if focused is None:
            return
        if self._last is not None and not axread.same(focused, self._last):
            if axread.pid_of(focused) in self._pids:
                self.seen_ns.append(time.monotonic_ns())
            else:
                self.outside += 1
        self._last = focused


# ------------------------------------------------------------------ one window
class Spent:
    """CPU, wake-ups and footprint of this process and of the apps, between two readings."""

    def __init__(self, os_reader: Any, case: Case) -> None:
        self._reader, self._apps = os_reader, [app.pid for app in case.apps]
        self._began, self._before = time.monotonic(), self._read()

    def _read(self) -> Dict[int, Any]:
        return {pid: self._reader.usage(pid) for pid in (os.getpid(), *self._apps)}

    def metrics(self) -> Dict[str, Any]:
        elapsed, after = max(1e-9, time.monotonic() - self._began), self._read()
        both = {pid: (was, after[pid]) for pid, was in self._before.items() if was is not None and after[pid] is not None}
        own, apps = both.pop(os.getpid(), None), list(both.values())
        out: Dict[str, Any] = {"seconds": round(elapsed, 2), "apps_read": len(apps)}
        for who, pairs in (("own", [own] if own else []), ("apps", apps)):
            if pairs:
                out[f"cpu_pct.{who}"] = round(sum(now.cpu_ns - was.cpu_ns for was, now in pairs) / 1e7 / elapsed, 3)
                out[f"wakeups_per_s.{who}"] = round(sum(now.wakeups - was.wakeups for was, now in pairs) / elapsed, 1)
                out[f"footprint_mb.{who}"] = round(sum(now.footprint for _was, now in pairs) / _MB, 1)
                out[f"grew_mb.{who}"] = round(sum(now.footprint - was.footprint for was, now in pairs) / _MB, 2)
        return out


def _watched(case: Case, os_reader: Any) -> Tuple[Pool, List[axread.Observed], Dict[str, Any]]:
    """Attach, wait out the window, let go -- all on one thread: an observer speaks to the thread that made it."""
    pool, names = Pool(case), settings.names("phase0", "ax", "notifications")
    observed: List[axread.Observed] = []
    lag = case.window == LAG
    try:
        for app in case.apps[:case.pool]:
            observed.append(axread.attach(app.pid, names, pool.hears(app)))
        spent = Spent(os_reader, case)
        axread.turn(_number(f"{case.window}_s"), settings.number("phase0", "ax", "poll_s") if lag else _number("wait_s"),
                    pool.tick if lag else None)
        return pool, observed, spent.metrics()
    finally:
        for one in observed:
            axread.detach(one)


# ------------------------------------------------------------------ rows
def _attach_rows(run: rows.Run, case: Case, observed: Sequence[axread.Observed]) -> None:
    offered = len(settings.names("phase0", "ax", "notifications"))
    for app, one in zip(case.apps, observed):
        taken = len(one.names)
        run.sample("observer_attach", scenario=app.bundle, case={**case.named(), "app": app.bundle},
                   metrics={"attach_ms": one.took_ms, "taken": taken, "not_taken": offered - taken},
                   outcome="not_attached" if one.observer is None else "ok" if taken == offered else "partly")


def _cost_row(run: rows.Run, case: Case, pool: Pool, observed: Sequence[axread.Observed], spent: Mapping[str, Any]) -> None:
    took = [one.took_ms for one in observed]
    run.sample("observer_cost", scenario=case.window, case=case.named(),
               metrics={**spent, "attached": sum(one.observer is not None for one in observed),
                        "attach_all_ms": round(sum(took), 3), "attach_most_ms": max(took, default=0.0),
                        "heard_per_s": round(len(pool.at_ns) / spent["seconds"], 2),
                        "busiest": axfacts.busiest(pool.at_ns, int(_number("burst_s") * 1e9))})


def _heard_rows(run: rows.Run, case: Case, pool: Pool) -> None:
    for (app, name), count in sorted(pool.heard.items()):
        run.sample("observer_heard", scenario=app, case={**case.named(), "app": app, "notification": name},
                   metrics={"heard": count})


def _lag_row(run: rows.Run, case: Case, pool: Pool) -> None:
    lags, unheard = axfacts.lags_ms(pool.seen_ns, pool.told_ns, int(settings.number("phase0", "ax", "pair_within_s") * 1e9))
    run.sample("observer_lag", scenario=case.window, case=case.named(),
               metrics={**textscore.named("lag_ms", textscore.spread(lags, settings.numbers("phase0", "quantiles"))),
                        "changes_seen": len(pool.seen_ns), "changes_unheard": unheard, "changes_outside_pool": pool.outside,
                        "resolution_ms": round(settings.number("phase0", "ax", "poll_s") * 1e3, 3)},
               outcome="ok" if lags else "no_change_seen" if not pool.seen_ns else "none_heard")


def _say(case: Case) -> None:
    print(f"[sight_bench] {case.window}, {case.pool} app(s) observed, {_number(f'{case.window}_s'):g} s: "
          f"{ASKED[case.window]}. Nothing is typed or clicked for you.", file=sys.stderr)


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    for case in cases:
        guards.check_alone(os_reader)
        axread.ready()
        _say(case)
        pool, observed, spent = await asyncio.to_thread(_watched, case, os_reader)
        _attach_rows(run, case, observed)
        _cost_row(run, case, pool, observed, spent)
        _heard_rows(run, case, pool)
        if case.window == LAG:
            _lag_row(run, case, pool)


__all__: List[str] = ["CAPTURES", "Case", "LAG", "Pool", "QUIET", "Spent", "USED", "describe", "plan", "run_cases"]
