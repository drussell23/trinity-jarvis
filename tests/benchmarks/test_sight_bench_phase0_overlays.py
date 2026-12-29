"""Sight Phase 0, the ``overlays`` probe: who owns a banner, a password prompt, an autofill popover.
No test here reads the real window list, opens a prompt or waits for anybody: all of it is stood in for."""
from __future__ import annotations

import asyncio
import copy
import json
import re
import sys
from types import SimpleNamespace

import pytest

from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import guards, settings
from scripts.benchmarks.sight.phase0 import overlays, windowlist
from scripts.benchmarks.sight.phase0 import run as phase0_run
from scripts.benchmarks.sight.settings import Refused

ARGS = SimpleNamespace(app=None, theme=None, private_window=None)
SECRET = "Your sign-in code is 123456"


class Rows:
    def __init__(self):
        self.found = []

    def sample(self, what, **fields):
        self.found.append({"what": what, "outcome": "ok", **fields})

    def of(self, what):
        return [row for row in self.found if row["what"] == what]


def window(number, pid=50, layer=0, size=(100.0, 50.0)):
    return windowlist.Window(number, pid, layer, size)


def without(monkeypatch, *path):
    cut = copy.deepcopy(settings.section())
    holder = cut
    for step in path[:-1]:
        holder = holder[step]
    del holder[path[-1]]
    monkeypatch.setattr(settings, "section", lambda: cut)


# ------------------------------------------------------------------ reading the list
class Listed(dict):
    """A window as the system lists it. Its name may not be asked for."""

    def __getitem__(self, key):
        assert "Name" not in str(key), key
        return super().__getitem__(key)

    def get(self, key, default=None):
        assert "Name" not in str(key), key
        return super().get(key, default)


@pytest.fixture
def quartz(monkeypatch):
    listed, asked = [], []
    names = ("Number", "OwnerPID", "Layer", "Bounds", "Alpha", "Name", "OwnerName")
    fake = SimpleNamespace(
        **{f"kCGWindow{name}": f"kCGWindow{name}" for name in names}, kCGWindowListOptionOnScreenOnly=1, kCGNullWindowID=0,
        CGWindowListCopyWindowInfo=lambda how, of: asked.append((how, of)) or listed, CGMainDisplayID=lambda: 1,
        CGDisplayBounds=lambda _: SimpleNamespace(size=SimpleNamespace(width=1000.0, height=500.0)))
    monkeypatch.setitem(sys.modules, "Quartz", fake)
    return SimpleNamespace(listed=listed, asked=asked)


def _listed(number, **more):
    return Listed({"kCGWindowNumber": number, "kCGWindowOwnerPID": 50, "kCGWindowLayer": 25, "kCGWindowName": SECRET,
                   "kCGWindowBounds": {"X": 1.0, "Y": 2.0, "Width": 300.0, "Height": 80.0}, "kCGWindowAlpha": 1.0, **more})


def test_the_list_is_read_for_owner_layer_and_size_and_never_a_name(quartz):
    quartz.listed[:] = [_listed(7), _listed(8, kCGWindowAlpha=0.0), _listed(9, kCGWindowAlpha=0.2)]
    assert windowlist.shown() == {7: (7, 50, 25, (300.0, 80.0)), 9: (9, 50, 25, (300.0, 80.0))}     # 8 cannot be seen
    assert quartz.asked == [(1, 0)] and windowlist.display_area() == 500000.0


def test_an_owner_is_named_by_its_executable_its_bundle_and_its_policy(monkeypatch):
    apps = {50: ("com.example.banner", 1), 51: (None, 2), 52: ("com.example.new", 9)}

    def running(pid):
        if pid not in apps:
            return None
        bundle, policy = apps[pid]
        return SimpleNamespace(bundleIdentifier=lambda: bundle, activationPolicy=lambda: policy)
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(
        NSRunningApplication=SimpleNamespace(runningApplicationWithProcessIdentifier_=running)))
    reader = SimpleNamespace(exe_path=lambda pid: "" if pid == 54 else f"/System/Library/Some.app/Contents/MacOS/Owner{pid}")
    assert windowlist.owner(reader, 50) == ("Owner50", "com.example.banner", "accessory")
    assert windowlist.owner(reader, 51) == ("Owner51", "", "prohibited")
    assert windowlist.owner(reader, 52) == ("Owner52", "com.example.new", "9")
    assert windowlist.owner(reader, 53) == ("Owner53", "", "not_an_app") and windowlist.owner(reader, 54).process == "unknown"


# ------------------------------------------------------------------ what came up
def _seen(*looks, reader=None):
    """An Appeared told of each of *looks* (ms, windows); the first is what was up before."""
    owners = []

    def owner(_reader, pid):
        owners.append(pid)
        return windowlist.Owner(f"owner{pid}", "", "accessory")
    seen = overlays.Appeared(reader, {one.number: one for one in looks[0][1]}, looks[0][0] * 1_000_000, owner)
    for at, windows in looks[1:]:
        seen.look({one.number: one for one in windows}, at * 1_000_000)
    return seen, owners


def test_only_what_came_up_while_watching_is_kept_with_how_long_it_stayed():
    seen, owners = _seen((0, [window(1)]), (10, [window(1), window(2, pid=60)]), (20, [window(1), window(2, pid=60)]),
                         (30, [window(1)]), (40, [window(1), window(3, pid=61)]))
    assert [(one.window.number, one.up_ms, one.still_up, one.how) for one in seen.found] == [
        (2, 10.0, False, "appeared"), (3, 0.0, True, "appeared")]
    assert owners == [60, 61]                                        # asked once, the moment it is seen: it may not last
    assert seen.longest_gap_ms == 10.0


def test_a_window_that_was_up_and_changed_its_size_is_one_too_and_one_that_moved_is_not():
    """A banner may be drawn in a window its owner keeps up all the time."""
    seen, owners = _seen((0, [window(1), window(2)]), (10, [window(1, size=(300.0, 50.0)), window(2)]),
                         (20, [window(1), window(2)]), (45, [window(1), window(2)]))
    assert [(one.window.number, one.how, one.window.size, one.up_ms) for one in seen.found] == [
        (1, "resized", (300.0, 50.0), 0.0)] and owners == [50]
    assert seen.longest_gap_ms == 25.0 and not seen.found[0].still_up


def test_a_window_gone_and_back_is_seen_twice():
    seen, _owners = _seen((0, []), (10, [window(4)]), (20, []), (30, [window(4)]), (50, [window(4)]))
    assert [(one.up_ms, one.still_up) for one in seen.found] == [(0.0, False), (20.0, True)]
    seen, _owners = _seen((0, [window(1)]), (10, []), (80, [window(1)]), (90, [window(1)]))
    assert [(one.window.number, one.how) for one in seen.found] == [(1, "appeared")]        # up before, and brought back
    assert seen.longest_gap_ms == 70.0                               # the longest, not the last


def test_a_new_window_that_grows_as_it_opens_is_one_window_at_its_largest():
    seen, _owners = _seen((0, []), (10, [window(4, size=(10.0, 5.0))]), (20, [window(4, size=(100.0, 50.0))]),
                          (30, [window(4, size=(50.0, 5.0))]))
    assert [(one.window.size, one.up_ms, one.how) for one in seen.found] == [((100.0, 50.0), 20.0, "appeared")]


@pytest.mark.parametrize("share, name", [(0.0, "small"), (0.05, "small"), (0.051, "medium"), (0.4, "medium"),
                                         (0.41, "large"), (3.0, "large")])
def test_a_size_is_a_class_by_its_share_of_the_display(share, name):
    classes = {"large": 1.0, "small": 0.05, "medium": 0.4}           # in any order; past the last is the last
    assert overlays.size_class((share * 1000, 10.0), 10000.0, classes) == name


# ------------------------------------------------------------------ the watch, and the operator
def test_a_watch_looks_until_its_time_is_up(monkeypatch):
    now, slept, lists = [0.0], [], iter([{1: window(1)}, *[{1: window(1), 2: window(2)}] * 20])

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds
    monkeypatch.setattr(overlays, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep,
                                                          monotonic_ns=lambda: int(now[0] * 1e9)))
    monkeypatch.setattr(windowlist, "shown", lambda: next(lists))
    monkeypatch.setattr(windowlist, "owner", lambda reader, pid: windowlist.Owner("x", "", "accessory"))
    monkeypatch.setattr(settings, "number", lambda *path: {"watch_s": 1.0, "poll_s": 0.25}[path[-1]])
    seen = overlays.watched("os")
    assert slept == [0.25] * 4 and [one.window.number for one in seen.found] == [2] and seen.found[0].up_ms == 750.0


@pytest.mark.parametrize("typed, ready", [("", True), ("s", False), (" S ", False), ("skip", False), ("yes", True), (None, False)])
def test_the_operator_starts_a_kind_or_skips_it(monkeypatch, capsys, typed, ready):
    def answered():
        if typed is None:
            raise EOFError
        return typed
    monkeypatch.setattr("builtins.input", answered)
    case = overlays.Case("autofill_popover", "Click into a sign-in field.")
    assert overlays.ready(case) is ready
    said = capsys.readouterr().err
    assert "Click into a sign-in field." in said and "Enter" in said and "skip" in said and "autofill_popover" in said


def _run(monkeypatch, cases, skipped=(), found=()):
    checked = []
    monkeypatch.setattr(guards, "check_ready", checked.append)
    monkeypatch.setattr(overlays, "ready", lambda case: case.kind not in skipped)
    monkeypatch.setattr(windowlist, "display_area", lambda: 100000.0)
    monkeypatch.setattr(overlays, "watched", lambda reader: SimpleNamespace(found=list(found), longest_gap_ms=61.0))
    run = Rows()
    asyncio.run(overlays.run_cases(run, cases, seed=7, os_reader="os"))
    return run, checked


def test_a_row_says_whose_window_it_was_and_nothing_it_said(monkeypatch):
    up = overlays.Up(window(9, pid=60, layer=1000, size=(50.0, 100.0)), windowlist.Owner("SomeAgent", "com.example.agent", "accessory"),
                     "appeared", 0, 1_500_000_000, True)
    run, checked = _run(monkeypatch, [overlays.Case("password_prompt", "x")], found=[up])
    row = run.of("overlay_window")[0]
    assert row["case"] == {"kind": "password_prompt", "process": "SomeAgent", "bundle": "com.example.agent", "policy": "accessory",
                           "layer": 1000, "size": "small", "how": "appeared"}
    assert row["metrics"] == {"up_ms": 1500.0, "still_up": 1} and row["scenario"] == "password_prompt"
    kind = run.of("overlay_kind")[0]
    assert kind["outcome"] == "ok" and kind["metrics"] == {"windows": 1, "longest_gap_ms": 61.0,
                                                           "poll_ms": settings.number("phase0", "overlays", "poll_s") * 1e3}
    assert checked == ["os"]


def test_a_kind_skipped_or_with_nothing_seen_says_so_and_the_next_goes_on(monkeypatch):
    cases = overlays.plan_kinds()
    run, checked = _run(monkeypatch, cases, skipped={cases[0].kind})
    assert [row["outcome"] for row in run.of("overlay_kind")] == ["skipped"] + ["nothing_appeared"] * (len(cases) - 1)
    assert not run.of("overlay_window") and len(checked) == len(cases)
    assert run.of("overlay_kind")[0]["metrics"] == {}


# ------------------------------------------------------------------ the plan and the command
def test_the_kinds_are_the_policys_and_need_somebody_at_the_terminal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    planned = overlays.plan(ARGS)
    kinds = settings.section()["phase0"]["overlays"]["kinds"]
    assert {case.kind: case.step for case in planned} == kinds and len(planned) >= 3
    assert overlays.describe(planned) == [{"kind": kind} for kind in kinds]
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    with pytest.raises(Refused, match="terminal"):
        overlays.plan(ARGS)


@pytest.mark.parametrize("name", ["kinds", "watch_s", "poll_s", "size_classes"])
def test_a_value_missing_from_the_policy_is_refused_before_the_operator_is_asked_for_anything(monkeypatch, name):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    without(monkeypatch, "phase0", "overlays", name)
    with pytest.raises(Refused, match=re.escape(f"sight_bench.phase0.overlays.{name} is not declared")):
        overlays.plan(ARGS)


@pytest.mark.parametrize("classes", [{}, {"small": "tiny"}, {"small": 0}, ["small"]])
def test_size_classes_that_cannot_be_used_are_refused(monkeypatch, classes):
    changed = copy.deepcopy(settings.section())
    changed["phase0"]["overlays"]["size_classes"] = classes
    monkeypatch.setattr(settings, "section", lambda: changed)
    with pytest.raises(Refused, match="size_classes"):
        overlays.size_classes()


def test_the_command_knows_the_probe_and_it_looks_at_nothing():
    assert cli._arguments(["phase0", "overlays", "--condition", "quiet"]).probe == "overlays"
    assert phase0_run.target(overlays, False) == "nothing" and SECRET not in json.dumps(settings.section()["phase0"])
