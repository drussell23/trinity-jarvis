"""ax -- how long Accessibility takes to say what has the keyboard, per allowed app.

Tier 1 never reads text from a field Accessibility calls a secret one. The
reader of pixels and the reader of Accessibility are two processes, so the
question is how long the pixels must wait for the mask: from a focus change
to the notification of it, and from the notification to knowing the newly
focused field's subrole. Both are measured for each allowed app that is
running (none is started), as the operator uses it:

``ax_read``       asking, with nothing happening: the focused element, its subrole, the
                  element at each of a grid of points of the focused window (a hit test:
                  nothing moves), and that element's subrole -- p50, p95, max.
``ax_notify``     which notifications the app lets a client ask for, and how many came.
``ax_focus_lag``  a focus change SEEN by asking every ``poll_s`` against the notification of
                  it HEARD: how much later the notification came (negative: sooner). The
                  resolution is the polling interval; changes no notification was near are counted.
``ax_mask``       from a focus notification to the new field's subrole being known, and the
                  roles met (their names only; a field's contents are never read).

``AXManualAccessibility`` is never set: an Electron app is measured as it answers a client
that asks for nothing.
"""
from __future__ import annotations

import asyncio
import collections
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Sequence

from .. import guards, rows, settings
from ..settings import Refused
from . import axfacts, axread, textscore

CAPTURES = False


@dataclass(frozen=True)
class Case:
    app: str                         # a bundle id
    pid: int


def apps() -> List[str]:
    """The apps a stream may show (the capture scope's own list) and the ones the policy adds for this probe."""
    from backend.core import policy_file

    scope = ((policy_file.section("vision_loop").get("capture") or {}).get("scope") or {})
    allowed = [str(name) for name in scope.get("allowed_apps") or ()]
    return list(dict.fromkeys(allowed + list(settings.names("phase0", "ax", "also"))))


def plan(args: Any) -> List[Case]:
    found = axread.running(apps())
    if not found:
        raise Refused(f"none of {', '.join(apps())} is running: open the ones to measure (the probe starts none)")
    return [Case(app, pid) for app, pid in sorted(found.items())]


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    measured = {case.app for case in cases}
    return [{"app": app, "running": app in measured} for app in apps()]


def _number(*path: str) -> float:
    return settings.number("phase0", "ax", *path)


def _quantiles() -> Sequence[float]:
    return settings.numbers("phase0", "quantiles")


# ------------------------------------------------------------------ asking, with nothing happening
def _asked_once(app: Any, points: Sequence[Any], took: Dict[str, List[float]], failed: collections.Counter) -> None:
    focused, ms, err = axread.value(app, "AXFocusedUIElement")
    _note(took, failed, "focused_element", ms, err)
    if focused is not None:
        _note(took, failed, "focused_subrole", *axread.value(focused, "AXSubrole")[1:])
    for x, y in points:
        hit, ms, err = axread.at(app, x, y)
        _note(took, failed, "hit_test", ms, err)
        if hit is not None:
            _note(took, failed, "hit_subrole", *axread.value(hit, "AXSubrole")[1:])


def _note(took: Dict[str, List[float]], failed: collections.Counter, what: str, ms: float, err: int) -> None:
    took.setdefault(what, []).append(ms)
    failed[what] += 1 if err else 0


async def _reads(run: rows.Run, case: Case) -> None:
    app = axread.application(case.pid)
    frame = axread.frame(axread.focused_window(case.pid))
    columns, lines = (int(n) for n in settings.numbers("phase0", "ax", "hit_test_grid"))
    points = axfacts.grid(frame, columns, lines) if frame else []
    took: Dict[str, List[float]] = {}
    failed: collections.Counter = collections.Counter()
    for _ in range(int(_number("read_repeats"))):
        await asyncio.to_thread(_asked_once, app, points, took, failed)
        await asyncio.sleep(_number("read_interval_s"))
    for what, ms in sorted(took.items()):
        run.sample("ax_read", scenario=case.app, case={"app": case.app, "read": what},
                   metrics={**textscore.named("ms", textscore.spread(ms, _quantiles())), "errors": failed[what]},
                   outcome="ok" if failed[what] < len(ms) else "nothing_read", window=bool(frame))


# ------------------------------------------------------------------ as the operator uses the app
class Heard:
    """What one app said while it was watched, and what asking it showed."""

    def __init__(self, case: Case) -> None:
        self.app = axread.application(case.pid)
        self.notes: Dict[str, List[int]] = {}
        self.mask_ms: List[float] = []
        self.seen_ns: List[int] = []
        self.roles: collections.Counter = collections.Counter()
        self.secrets = 0
        self._last: Any = self                           # nothing asked yet (never an element)
        self._mask_on = set(settings.names("phase0", "ax", "mask_on"))
        self._secret = settings.names("phase0", "ax", "secret_subroles")

    def heard(self, name: str, at_ns: int) -> None:
        self.notes.setdefault(name, []).append(at_ns)
        if name in self._mask_on:
            started = time.perf_counter_ns()
            focused = axread.value(self.app, "AXFocusedUIElement")[0]
            subrole = axread.text(focused, "AXSubrole")
            self.mask_ms.append(round((time.perf_counter_ns() - started) / 1e6, 3))
            self.roles[f"{axread.text(focused, 'AXRole') or 'none'}/{subrole or '-'}"] += 1
            self.secrets += axfacts.is_secret(subrole, self._secret)

    def tick(self) -> None:
        focused = axread.value(self.app, "AXFocusedUIElement")[0]
        if self._last is not self and not axread.same(focused, self._last):
            self.seen_ns.append(time.monotonic_ns())
        self._last = focused


def _watched(case: Case) -> Any:
    heard = Heard(case)
    names = settings.names("phase0", "ax", "notifications")
    asked = axread.watch(case.pid, names, _number("watch_s"), _number("poll_s"), heard.heard, heard.tick)
    return heard, asked


def _notify_rows(run: rows.Run, case: Case, heard: Heard, asked: Sequence[str]) -> None:
    for name in settings.names("phase0", "ax", "notifications"):
        count = len(heard.notes.get(name, ()))
        outcome = "not_offered" if name not in asked else "ok" if count else "silent"
        run.sample("ax_notify", scenario=case.app, case={"app": case.app, "notification": name},
                   metrics={"heard": count}, outcome=outcome)


def _lag_rows(run: rows.Run, case: Case, heard: Heard) -> None:
    told = sorted(at for name in settings.names("phase0", "ax", "mask_on") for at in heard.notes.get(name, ()))
    lags, unheard = axfacts.lags_ms(heard.seen_ns, told, int(_number("pair_within_s") * 1e9))
    run.sample("ax_focus_lag", scenario=case.app, case={"app": case.app},
               metrics={**textscore.named("lag_ms", textscore.spread(lags, _quantiles())),
                        "changes_seen": len(heard.seen_ns), "changes_unheard": unheard,
                        "resolution_ms": round(_number("poll_s") * 1e3, 3)},
               outcome="ok" if lags else "no_change_seen")
    run.sample("ax_mask", scenario=case.app, case={"app": case.app},
               metrics={**textscore.named("mask_ms", textscore.spread(heard.mask_ms, _quantiles())),
                        "secret_fields": heard.secrets}, outcome="ok" if heard.mask_ms else "no_focus_notification",
               roles=dict(heard.roles))


def _say(case: Case) -> None:
    print(f"[sight_bench] watching {case.app} for {_number('watch_s'):g} s: use it as you do -- change windows, "
          f"click into fields, open a password prompt if it has one. Nothing is typed or clicked for you.",
          file=sys.stderr)


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    for case in cases:
        guards.check_alone(os_reader)
        axread.ready()
        await _reads(run, case)
        _say(case)
        heard, asked = await asyncio.to_thread(_watched, case)
        _notify_rows(run, case, heard, asked)
        _lag_rows(run, case, heard)


__all__: List[str] = ["CAPTURES", "Case", "Heard", "apps", "describe", "plan", "run_cases"]
