"""browser -- what Accessibility says about a browser's page, and how fast. No pixel is taken.

Browsers stay off the capture allow list until a page that must not be seen
can be kept out of every frame (Privacy Layer 1b): Accessibility says which
page a window shows, and the capture filter leaves that window out. This
probe measures what that rests on, for each browser the policy names that
is running (none is started), as the operator changes tabs and loads pages:

``browser_read``        reading the focused window's ``AXDocument`` and its web area's ``AXURL``:
                        p50, p95, max, and how often each gave an address, a blank or nothing.
``browser_blank``       how long an address stayed blank or unreadable before one came (a page
                        loading, a tab changing): the window Layer 1b must keep closed.
``browser_notify``      which notifications the browser lets a client ask for, and how many came.
``browser_change_lag``  an address change SEEN by asking against a notification HEARD.
``browser_private``     which of the policy's marks were set on the window (``--private-window``
                        says whether it was a private one): two runs, one of each kind, show
                        whether a private window can be told (``phase0 private-verdict``).

It starts no capture and imports none. An address and a title are read to be
classified and are never written: a row holds a state, a scheme the policy
lists, and a keyed digest that only says "the same as before" (:mod:`pagefacts`).
"""
from __future__ import annotations

import asyncio
import collections
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .. import guards, rows, settings
from ..settings import Refused
from . import axfacts, axread, pagefacts, textscore

CAPTURES = False
READS = ("AXDocument", "AXURL")                      # the window's, and its web area's


@dataclass(frozen=True)
class Case:
    name: str                        # the policy's name for the browser
    app: str                         # its bundle id
    pid: int
    private: Optional[bool]          # what the operator said the window is (None: not said)


def _named() -> Dict[str, str]:
    found = settings.get("phase0", "browser", "apps")
    if not isinstance(found, dict) or not found:
        raise Refused("sight_bench.phase0.browser.apps must map a name to a bundle id")
    return {str(name): str(bundle) for name, bundle in found.items()}


def plan(args: Any) -> List[Case]:
    wanted = {name: bundle for name, bundle in _named().items() if not args.app or name in args.app}
    running = axread.running(list(wanted.values()))
    if not running:
        raise Refused(f"none of {', '.join(sorted(wanted)) or 'the browsers asked for'} is running: open one "
                      f"yourself (the probe starts none)")
    private = {"yes": True, "no": False}.get(args.private_window or "")
    return [Case(name, bundle, running[bundle], private) for name, bundle in sorted(wanted.items())
            if bundle in running]


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{"browser": case.name, "app": case.app, "private": case.private} for case in cases]


def _number(*path: str) -> float:
    return settings.number("phase0", "browser", *path)


def _address(found: Any) -> Optional[str]:
    if found is None:
        return None
    return str(found.absoluteString() if hasattr(found, "absoluteString") else found)


class Page:
    """What one browser's focused window said while it was watched."""

    def __init__(self, case: Case, secret: bytes) -> None:
        self.app, self._secret = axread.application(case.pid), secret
        self.ms: Dict[str, List[float]] = {name: [] for name in READS}
        self.states: collections.Counter = collections.Counter()
        self.notes: Dict[str, List[int]] = {}
        self.changes_ns: List[int] = []
        self.blank_ms: List[float] = []
        self.marks: List[Dict[str, bool]] = []
        self._web: Any = None
        self._same: Dict[str, str] = {}
        self._blank_since: Optional[int] = None
        self._ticks = 0
        self._schemes = settings.names("phase0", "browser", "schemes")

    def heard(self, name: str, at_ns: int) -> None:
        self.notes.setdefault(name, []).append(at_ns)

    def tick(self) -> None:
        self._ticks += 1
        window = axread.value(self.app, "AXFocusedWindow")[0]
        if window is None:
            self.states["no_window"] += 1
            return
        self._read("AXDocument", window)
        self._read("AXURL", self._web_area(window))
        if (self._ticks - 1) % int(_number("mark_every_ticks")) == 0:
            self.marks.append(_marks(window))

    def _web_area(self, window: Any) -> Any:
        if self._web is None or axread.text(self._web, "AXRole") != "AXWebArea":
            self._web = axread.below(window, "AXWebArea", int(_number("web_area_depth")),
                                     [int(_number("web_area_nodes"))])
        return self._web

    def _read(self, name: str, element: Any) -> None:
        if element is None:
            self.states[f"{name}.no_element"] += 1
            return
        found, ms, _err = axread.value(element, name)
        said = pagefacts.described(_address(found), self._secret, self._schemes)
        self.ms[name].append(ms)
        self.states[f"{name}.{said['state']}"] += 1
        if name == READS[0]:
            self._followed(said, time.monotonic_ns())

    def _followed(self, said: Mapping[str, Any], now: int) -> None:
        """The window's address over time: when it changed, and how long it was not there."""
        if said["state"] != pagefacts.URL:
            self._blank_since = self._blank_since or now
            return
        if self._blank_since is not None:
            self.blank_ms.append(round((now - self._blank_since) / 1e6, 3))
            self._blank_since = None
        if self._same and said["same_as"] != self._same.get("at"):
            self.changes_ns.append(now)
        self._same["at"] = said["same_as"]


def _marks(window: Any) -> Dict[str, bool]:
    """Which of the policy's patterns match which attributes of the window and of what its
    toolbar holds. Only whether: the text is not kept."""
    budget = [int(_number("mark_nodes"))]
    toolbar = axread.below(window, "AXToolbar", int(_number("mark_depth")), budget)
    held = [window] + list((axread.value(toolbar, "AXChildren")[0] or ())[:budget[0]] if toolbar is not None else ())
    values = {name: "\n".join(filter(None, (axread.text(one, name) for one in held)))
              for name in settings.names("phase0", "browser", "mark_attributes")}
    return pagefacts.marks(values, settings.patterns("phase0", "browser", "private_marks"))


def _watched(case: Case) -> Any:
    page = Page(case, os.urandom(32))                  # the digest's key: made here, written nowhere
    names = settings.names("phase0", "browser", "notifications")
    asked = axread.watch(case.pid, names, _number("watch_s"), _number("poll_s"), page.heard, page.tick)
    return page, asked


def _rows(run: rows.Run, case: Case, page: Page, asked: Sequence[str]) -> None:
    quantiles, named = settings.numbers("phase0", "quantiles"), {"browser": case.name}
    for name in READS:
        states = {key.split(".", 1)[1]: count for key, count in page.states.items() if key.startswith(name + ".")}
        run.sample("browser_read", scenario=case.name, case={**named, "read": name},
                   metrics={**textscore.named("ms", textscore.spread(page.ms[name], quantiles)), **states},
                   outcome="ok" if page.ms[name] else "nothing_read")
    run.sample("browser_blank", scenario=case.name, case=named,
               metrics={**textscore.named("blank_ms", textscore.spread(page.blank_ms, quantiles)),
                        "no_window": page.states["no_window"], "resolution_ms": round(_number("poll_s") * 1e3, 3)})
    for name in settings.names("phase0", "browser", "notifications"):
        count = len(page.notes.get(name, ()))
        run.sample("browser_notify", scenario=case.name, case={**named, "notification": name},
                   metrics={"heard": count}, outcome="not_offered" if name not in asked else "ok" if count else "silent")
    told = sorted(at for at_list in page.notes.values() for at in at_list)
    lags, unheard = axfacts.lags_ms(page.changes_ns, told, int(_number("pair_within_s") * 1e9))
    run.sample("browser_change_lag", scenario=case.name, case=named,
               metrics={**textscore.named("lag_ms", textscore.spread(lags, quantiles)),
                        "changes_seen": len(page.changes_ns), "changes_unheard": unheard},
               outcome="ok" if lags else "no_change_seen")
    run.sample("browser_private", scenario=case.name, case=named, private=case.private,
               marks={name: all(found.get(name) for found in page.marks) for name in (page.marks[0] if page.marks else {})},
               outcome="ok" if case.private is not None and page.marks else "not_said")


def _say(case: Case) -> None:
    kind = {True: "a PRIVATE window", False: "an ordinary window", None: "any window"}[case.private]
    print(f"[sight_bench] watching {case.name} for {_number('watch_s'):g} s with {kind} in front: change tabs "
          f"quickly, load a page, go back. No picture is taken and no address or title is written.", file=sys.stderr)


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    for case in cases:
        guards.check_alone(os_reader)
        axread.ready()
        _say(case)
        page, asked = await asyncio.to_thread(_watched, case)
        _rows(run, case, page, asked)


def private_verdict(found: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Per browser, over the ``browser_private`` rows of several runs: can a private window be told?"""
    by_browser: Dict[str, List[Mapping[str, Any]]] = {}
    for row in found:
        if row.get("what") == "browser_private" and row.get("private") is not None:
            by_browser.setdefault(str(row.get("scenario")), []).append({"private": row["private"], "marks": row["marks"]})
    return {name: pagefacts.told_apart(samples) for name, samples in sorted(by_browser.items())}


__all__: List[str] = ["CAPTURES", "Case", "Page", "READS", "describe", "plan", "private_verdict", "run_cases"]
