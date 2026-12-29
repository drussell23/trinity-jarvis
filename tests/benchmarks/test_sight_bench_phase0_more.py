"""Sight Phase 0, the probes added on 2026-12-29: the whole desktop, a pool of observers, and memory.
No test here captures the screen, listens to an app or starts one: what the probes read is stood in
for. The one real process is this interpreter, playing a helper."""
from __future__ import annotations

import ast
import asyncio
import copy
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import guards, scenes, settings, testwindow
from scripts.benchmarks.sight.phase0 import (axfacts, axread, charges, desktop, footprints, helper, layouts, memory,
                                             observers)
from scripts.benchmarks.sight.phase0 import run as phase0_run
from scripts.benchmarks.sight.settings import Refused

PHASE0 = Path(helper.__file__).parent
ARGS = SimpleNamespace(app=None, theme=None, private_window=None)
MB = 1024 * 1024


class Rows:
    def __init__(self):
        self.found = []

    def sample(self, what, **fields):
        self.found.append({"what": what, "outcome": "ok", **fields})

    def of(self, what):
        return [row for row in self.found if row["what"] == what]


def without(monkeypatch, *path):
    """The real policy with ``sight_bench.<path>`` taken out of it."""
    cut = copy.deepcopy(settings.section())
    holder = cut
    for step in path[:-1]:
        holder = holder[step]
    del holder[path[-1]]
    monkeypatch.setattr(settings, "section", lambda: cut)


def with_value(monkeypatch, value, *path):
    changed = copy.deepcopy(settings.section())
    holder = changed
    for step in path[:-1]:
        holder = holder[step]
    holder[path[-1]] = value
    monkeypatch.setattr(settings, "section", lambda: changed)


class Window:
    """The test window, stood in for."""

    __test__ = False
    ready = {"window_id": 31, "pid": 99, "pixels": [1920, 1200], "scale": 2.0}

    def __init__(self, steps, *, seconds, theme_name):
        self.steps, self.seconds, self.played = steps, seconds, 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def play(self):
        self.played += 1


def usage(cpu_ms=0.0, mb=0.0, wakeups=0):
    return SimpleNamespace(cpu_ns=cpu_ms * 1e6, footprint=int(mb * MB), wakeups=wakeups)


# ------------------------------------------------------------------ what a probe may look at
def test_only_the_desktop_probe_looks_past_the_test_window_and_only_when_told():
    assert phase0_run.target(desktop, True) == "display"
    with pytest.raises(Refused, match="--allow-full-display"):
        phase0_run.target(desktop, False)
    assert phase0_run.target(memory, False) == "window" and phase0_run.target(observers, False) == "nothing"
    for other in (memory, layouts, observers):
        with pytest.raises(Refused, match="desktop probe"):
            phase0_run.target(other, True)


def test_the_policy_has_the_last_word_on_the_whole_display(monkeypatch):
    with_value(monkeypatch, [0, 1, 2], "full_display", "levels")
    with pytest.raises(Refused, match="allow-full-display is for levels"):
        phase0_run.target(desktop, True)


def test_the_command_refuses_the_desktop_probe_before_anything_starts(capsys):
    started = []
    args = cli._arguments(["phase0", "desktop", "--condition", "quiet"])
    code = phase0_run.main(args, lambda *a: started.append(a) or 0, lambda *a: {}, cli.EXIT_REFUSED)
    assert code == cli.EXIT_REFUSED and not started and "--allow-full-display" in capsys.readouterr().err


def test_the_command_says_in_the_header_what_was_looked_at(monkeypatch):
    monkeypatch.setattr(phase0_run, "_plan", lambda module, args: ("os", ["case"], 7))
    said = {}

    def measured(level, condition, header, body):
        said.update(header("recorder"))
        return 0
    args = cli._arguments(["phase0", "desktop", "--condition", "quiet", "--allow-full-display"])
    assert phase0_run.main(args, measured, lambda module, target, *more: {"target": target}, 9) == 0
    assert said == {"target": "display", "probe": "desktop"}


# ------------------------------------------------------------------ what a helper is asked, and may do
def _asked_in(function_source):
    return set(re.findall(r'asked\.(?:text|number|list)\("([a-z_]+)"\)', function_source))


def _given(flags):
    return {flag[2:] for flag in flags[0::2]}


def test_a_helper_asks_for_nothing_the_harness_does_not_give(monkeypatch):
    monkeypatch.setattr(desktop, "allowed_apps", lambda: ["com.example.a"])
    window, source = SimpleNamespace(ready={"window_id": 31}), layouts.SOURCE.read_text()
    everything, hold_only, display_only = _asked_in(source), {"hold"}, {"filter", "apps"}
    crop = layouts.Case("probe", {"via": "probe", "mode": "surface_crop", "scale": 1.0, "surface_scale": 2.0},
                        "video", "video", "dark")
    assert everything - hold_only - display_only <= _given(layouts.arguments(crop, window, {}))
    whole = next(case for case in desktop.plan(ARGS) if case.spec["via"] == "probe")
    assert everything - hold_only <= _given(layouts.arguments(whole, window, desktop.looked(whole)))
    kept = next(case for case in memory.plan(ARGS) if case.part == "surface")
    shared = {"mode", "look_at", "window_id", "bundle_id", "scale", "fps", "queue_depth", "hold"}
    assert _given(helper.flags({**kept.asked, "window_id": 31})) == shared <= everything
    text = memory.SOURCE.read_text()
    parts = {"vision": _asked_in(text[text.index("func readText"):text.index("func codec")]),
             "encoder": _asked_in(text[text.index("func session"):text.index("@main")])}
    for case in memory.plan(ARGS):
        if case.part != "surface":
            assert parts[case.part] | {"mode"} == _given(helper.flags(case.asked)), case.name


def test_a_window_is_looked_at_unless_the_display_is_asked_for():
    window = SimpleNamespace(ready={"window_id": 31})
    case = layouts.Case("probe", {"via": "probe", "mode": "ring", "scale": 1.0}, "still", "static", "dark")
    given = layouts.arguments(case, window, {})
    assert given[given.index("--look_at") + 1] == "window" and given[given.index("--surface_scale") + 1] == "1.0"
    whole = layouts.arguments(case, window, {"look_at": "display"})
    assert whole.count("--look_at") == 1 and whole[whole.index("--look_at") + 1] == "display"


def test_the_helpers_write_no_file_and_read_text_as_production_does():
    leaving = re.compile(r"write\(to|FileManager|FileHandle|CGImageDestination|URLSession|NSPasteboard|createFile|fopen")
    for source in sorted(PHASE0.glob("*.swift")):
        assert not leaving.search(source.read_text()), source.name
    from backend.vision import ocr_adapter
    import inspect
    assert "setUsesLanguageCorrection_(False)" in inspect.getsource(ocr_adapter._text_request)
    assert "usesLanguageCorrection = false" in memory.SOURCE.read_text()


def test_nothing_names_the_switch_that_makes_an_app_build_its_tree():
    """AXManualAccessibility / AXEnhancedUserInterface: in no string any probe uses (documentation says why)."""
    switch = re.compile("AXManualAccessibility|AXEnhancedUserInterface")
    for path in sorted(PHASE0.glob("*.py")):
        tree = ast.parse(path.read_text())
        docs = {id(node.body[0].value) for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body and isinstance(node.body[0], ast.Expr)}
        used = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docs]
        assert not [text for text in used if switch.search(text)], path.name
    assert not any(switch.search(source.read_text()) for source in PHASE0.glob("*.swift"))
    assert not switch.search(json.dumps(settings.section()["phase0"]))


# ------------------------------------------------------------------ a helper at work (this interpreter plays it)
PLAYED = """
import json, sys
for name in sys.argv[1:]:
    print(json.dumps({"stage": name, "ledger": {}, "found": {}}), flush=True)
    if not sys.stdin.readline(): break
"""


def _played(*argv, script=PLAYED, answer_s=20.0):
    return helper.Helper(Path(sys.executable), ["-c", script, *argv], answer_s)


def test_a_staged_helper_stays_at_each_stage_until_the_next_is_asked_for():
    async def go():
        async with _played("base", "held", "released", "never") as at_work:
            proc = at_work._proc
            seen = [said["stage"] async for said in at_work.stages()]
        return seen, proc.returncode
    assert asyncio.run(go()) == (["base", "held", "released"], 0)


@pytest.mark.parametrize("script, why", [
    ('print(\'{"refused": "no such window"}\', flush=True); input()', "refused: no such window"),
    ("pass", "ended without a word"), ("input()", "said nothing for 1 s")])
def test_a_helper_that_does_not_come_up_is_a_refusal_and_is_not_left_running(script, why, monkeypatch):
    made = []
    real = asyncio.create_subprocess_exec

    async def noted(*argv, **more):
        made.append(await real(*argv, **more))
        return made[-1]
    monkeypatch.setattr(asyncio, "create_subprocess_exec", noted)

    async def go():
        async with _played(script=script, answer_s=1.0 if "input()" == script else 20.0):
            pass
    with pytest.raises(Refused, match=why):
        asyncio.run(go())
    assert len(made) == 1 and made[0].returncode is not None


def test_a_helper_is_built_with_what_the_helpers_share_and_named_by_both(monkeypatch, tmp_path):
    from scripts.benchmarks.sight import rows
    asked = []

    class Done:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def compiled(*argv, **more):
        asked.append(argv)
        return Done()
    monkeypatch.setattr(rows, "folder", lambda: tmp_path)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", compiled)
    first = asyncio.run(helper.built(memory.SOURCE))
    assert str(memory.SOURCE) in asked[0] and str(helper.COMMON) in asked[0] and first.name.startswith("memory_probe-")
    changed = tmp_path / "probe_common.swift"
    changed.write_text("// another")
    monkeypatch.setattr(helper, "COMMON", changed)
    assert asyncio.run(helper.built(memory.SOURCE)) != first
    first.write_text("built")
    monkeypatch.setattr(helper, "COMMON", PHASE0 / "probe_common.swift")
    assert asyncio.run(helper.built(memory.SOURCE)) == first and len(asked) == 2      # not compiled again


# ------------------------------------------------------------------ the scene, and what is held
def test_a_scene_of_several_paces_is_played_at_the_rate_captured():
    """``video`` names two paces: as it is, no scene can be built from it, and the video case refused."""
    case = layouts.Case("ring_points", {"via": "production"}, "video", "video", "dark")
    with pytest.raises(Refused, match="missing or malformed"):
        scenes.build("video", testwindow.layout(), settings.scene("video"), 7)
    scene = layouts.scene_of(case)
    assert scene["frames_per_s"] == settings.get("phase0", "layouts", "fps")
    assert len(scenes.build("video", testwindow.layout(), scene, 7)) == scene["seconds"] * scene["frames_per_s"]
    still = layouts.Case("ring_points", {"via": "production"}, "still", "static", "dark")
    assert layouts.scene_of(still) == settings.scene("static")


@pytest.mark.parametrize("looked, window_id", [({}, 31), ({"look_at": "display"}, 0)])
def test_the_production_stream_is_given_the_window_or_the_display(monkeypatch, looked, window_id):
    given = []

    async def production(case, window, os_reader, window_id):
        given.append(window_id)
        return {"cpu_ms_per_s.capture": 10.0}
    monkeypatch.setattr(testwindow, "TestWindow", Window)
    monkeypatch.setattr(layouts, "_production", production)
    case = layouts.Case("ring_points", {"via": "production", "scale": 1.0}, "video", "video", "dark")
    row = asyncio.run(layouts.measured(case, 7, None, Path("x"), looked))
    assert given == [window_id] and row["metrics"]["cpu_pct.capture"] == 1.0
    assert row["seconds"] == settings.scene("video")["seconds"] and row["sizes"]["window_scale"] == 2.0


# ------------------------------------------------------------------ desktop
def test_the_desktop_is_planned_over_every_layout_scene_and_repeat():
    planned, policy = desktop.plan(ARGS), settings.section()["phase0"]
    kinds, known = policy["layouts"]["scenes"], policy["desktop"]["layouts"]
    assert len(planned) == len(kinds) * len(known) * policy["desktop"]["repeats"]
    once = planned[:len(kinds) * len(known)]
    assert {(case.layout, case.kind) for case in once} == {(name, kind) for name in known for kind in kinds}
    assert planned[len(once):2 * len(once)] == once                  # all of it, then all of it again
    assert planned[0].named()["filter"] == "allowlist" and desktop.describe(planned)[0]["scene"] == "static"
    whole, allowed = (known[name] for name in desktop.compared())
    assert {key for key in whole if whole[key] != allowed[key]} == {"filter"}      # the filter, and nothing else


@pytest.mark.parametrize("compare", [["whole_desktop"], ["whole_desktop", "nobody"], ["a", "b", "c"]])
def test_a_comparison_that_cannot_be_made_is_refused_when_planned(monkeypatch, compare):
    with_value(monkeypatch, compare, "phase0", "desktop", "compare")
    with pytest.raises(Refused, match="phase0.desktop.compare"):
        desktop.plan(ARGS)


def test_todays_filter_is_the_capture_scopes_own_less_what_is_protected(monkeypatch):
    from backend.vision import capture_scope
    monkeypatch.setattr(capture_scope, "allow_list", lambda: frozenset({"com.example.notes", "com.example.vault"}))
    monkeypatch.setattr(capture_scope.protected_apps, "is_protected_app", lambda name: name == "com.example.vault")
    shown = desktop.allowed_apps()
    assert shown == sorted(["com.example.notes", *(name.lower() for name in testwindow.granted())])
    case = next(case for case in desktop.plan(ARGS) if case.spec["filter"] == "whole_desktop")
    assert desktop.looked(case) == {"look_at": "display", "filter": "whole_desktop", "apps": ",".join(shown)}

    def unsettled(granted):
        raise capture_scope.ScopeUnsettled("no mode")
    monkeypatch.setattr(capture_scope, "may_be_seen", unsettled)
    with pytest.raises(Refused, match="no mode"):
        desktop.allowed_apps()


def test_how_often_and_how_much_a_frame_changed():
    found = desktop.changes({"ring_copied": 40, "ring_delivered": 90, "changes_said": 30, "changed_shares": 7.5}, 20.0)
    assert found == {"changes_per_s": 2.0, "changed_share": 0.25}
    assert desktop.changes({"ring_delivered": 90}, 30.0) == {"changes_per_s": 3.0}         # production: no share said
    assert desktop.changes({"ring_copied": 0, "ring_delivered": 5, "changes_said": 0}, 10.0) == {"changes_per_s": 0.0}


def test_the_price_is_the_median_of_one_less_that_of_the_other_where_both_were_read():
    whole = [{"cpu_pct.capture": 9.0, "changes_per_s": 5.0}, {"cpu_pct.capture": 4.0}, {"cpu_pct.capture": 5.0}]
    allowed = [{"cpu_pct.capture": 1.0}, {"cpu_pct.capture": 3.0}, {"cpu_pct.capture": 2.0}]
    assert desktop.extra(whole, allowed) == {"extra.cpu_pct.capture": 3.0}
    assert desktop.extra([], allowed) == {}


def test_a_desktop_run_writes_a_row_a_case_and_the_price_a_scene(monkeypatch):
    checked, looked = [], []

    async def measured(case, seed, os_reader, binary, what):
        looked.append((case.spec["filter"], what["filter"], what["look_at"]))
        cpu = 5.0 if case.layout == "whole_desktop" else 2.0
        return {"metrics": {"cpu_pct.capture": cpu, "ring_copied": 40}, "seconds": 20.0, "sizes": {}}

    async def built(source):
        return Path("helper")
    monkeypatch.setattr(layouts, "measured", measured)
    monkeypatch.setattr(desktop, "built", built)
    monkeypatch.setattr(guards, "check_ready", lambda reader: checked.append(reader))
    monkeypatch.setattr(desktop, "allowed_apps", lambda: ["com.example.a"])
    run, cases = Rows(), desktop.plan(ARGS)
    asyncio.run(desktop.run_cases(run, cases, seed=7, os_reader="os"))
    assert len(run.of("desktop")) == len(cases) == len(checked)
    assert all(asked == given and where == "display" for asked, given, where in looked)
    assert run.of("desktop")[0]["metrics"]["changes_per_s"] == 2.0
    price = run.of("desktop_cost")
    assert [row["case"]["kind"] for row in price] == ["still", "video"]
    assert all(row["metrics"] == {"extra.cpu_pct.capture": 3.0, "extra.changes_per_s": 0.0} for row in price)


# ------------------------------------------------------------------ whose memory grew
def test_growth_is_the_most_between_the_first_stage_and_the_last_and_what_is_kept_is_the_last():
    stages = [{"helper": 10.0, "server": 100.0, "locked": 5.0}, {"helper": 50.0, "server": 100.0, "locked": None},
              {"helper": 30.0, "server": 160.0, "locked": 6.0}, {"helper": 90.0, "server": 120.0, "locked": 7.0}]
    assert charges.grew(stages) == {"helper": 40.0, "server": 60.0}          # the last stage is not growth in use
    assert charges.kept(stages) == {"helper": 80.0, "server": 20.0}
    assert charges.grew(stages[:2]) == {} and charges.readable([]) == [] and charges.kept([]) == {}


def test_who_pays_is_who_grows_by_a_surface_for_each_one_more_held():
    by_count = {1: {"helper": 20.0, "server": 80.0, "gone": 1.0}, 6: {"helper": 20.5, "server": 130.0}}
    each = charges.per_surface(by_count, 10.0)
    assert each == {"helper": 0.01, "server": 1.0}                           # what the stream itself cost cancels out
    assert charges.charged(each, 0.5) == ["server"] and charges.charged({"a": 0.5, "b": 0.49}, 0.5) == ["a"]
    assert charges.per_surface({3: {"helper": 1.0}}, 10.0) == {} and charges.per_surface(by_count, 0.0) == {}
    assert charges.of_pool(by_count, 100.0) == {"helper": 0.205, "server": 1.3} and charges.of_pool(by_count, 0.0) == {}


def test_a_process_of_another_user_is_read_by_top_and_one_that_cannot_be_read_says_so():
    reader = SimpleNamespace(usage=lambda pid: {1: usage(mb=10), 2: usage(mb=5)}.get(pid),
                             all_pids=lambda: [1, 2, 3, 4], exe_path=lambda pid: "/usr/libexec/" + "aabc"[pid - 1])
    assert footprints.pids_of(reader, ["a", "b", "z"]) == {"a": [1, 2], "b": [3], "z": []}
    found = footprints.held(reader, {"a": [1, 2], "b": [3], "c": [4], "z": []}, {3: 700.0})
    assert found == {"a": (15.0, 2), "b": (700.0, 1), "c": (None, 1), "z": (0.0, 0)}


def test_top_is_read_once_and_bounded(monkeypatch):
    asked, killed = [], []

    class Top:
        slow = False

        async def communicate(self):
            if self.slow:
                await asyncio.Event().wait()
            return b"PID MEM CMPRS COMMAND\n  88  512M+ 10M  WindowServer\n", b""

        def kill(self):
            killed.append(True)

        async def wait(self):
            return 0

    async def started(*argv, **more):
        asked.append(argv)
        return Top()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", started)
    assert asyncio.run(footprints.by_top(5.0)) == {88: 512.0} and asked[0][:3] == ("/usr/bin/top", "-l", "1")
    Top.slow = True
    assert asyncio.run(footprints.by_top(0.01)) == {} and killed == [True]


# ------------------------------------------------------------------ memory
def test_memory_plans_each_part_from_the_policy():
    planned, policy = memory.plan(ARGS), settings.section()["phase0"]["memory"]
    of = {part: [case for case in planned if case.part == part] for part in ("vision", "encoder", "surface")}
    assert len(of["vision"]) == len(policy["vision"]["pictures_px"]) * len(policy["vision"]["levels"])
    assert {case.asked["codec"] for case in of["encoder"]} == set(policy["encoder"]["codecs"].values())
    assert [case.asked["hold"] for case in of["surface"]] == policy["surface"]["hold"]
    both = next(case for case in of["vision"] if case.name == "crop_both")
    assert both.asked["levels"] == "fast,accurate" and (both.asked["width"], both.asked["height"]) == (800, 200)
    assert memory.describe(planned)[0]["part"] == "vision"
    assert all(case.asked["look_at"] == "window" for case in of["surface"])        # never the display


@pytest.mark.parametrize("hold", [[6], [2, 2], [1, 8], [1, 9]])
def test_counts_of_held_surfaces_that_say_nothing_or_stop_the_stream_are_refused(monkeypatch, hold):
    with_value(monkeypatch, hold, "phase0", "memory", "surface", "hold")
    with pytest.raises(Refused, match="surface.hold"):
        memory.plan(ARGS)


def test_a_picture_size_is_a_width_and_a_height(monkeypatch):
    with_value(monkeypatch, [1280], "phase0", "memory", "encoder", "picture_px")
    with pytest.raises(Refused, match="encoder.picture_px"):
        memory.plan(ARGS)


class Staged:
    """A helper that has been through *stages*: (name, found)."""

    pid = 4242

    def __init__(self, *stages):
        self._stages = stages

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def stages(self):
        for name, found in self._stages:
            yield {"stage": name, "ledger": {"neural_nofootprint": 3 * MB}, "found": found}


def _readings(monkeypatch, *sizes):
    asked, left = [], iter(sizes)

    async def read(os_reader, own, names, timeout_s):
        asked.append((dict(own), tuple(names)))
        return {name: footprints.Held(mb, 1) for name, mb in next(left).items()}
    monkeypatch.setattr(footprints, "read", read)
    return asked


def test_a_run_writes_what_every_process_held_at_each_stage_then_what_it_grew_by(monkeypatch):
    asked = _readings(monkeypatch, {"helper": 20.0, "service": 0.0, "shut": None}, {"helper": 30.0, "service": 44.0, "shut": None},
                      {"helper": 21.0, "service": 40.0, "shut": None})
    strip = {"pictures": 12, "strip_bytes": 9 * MB}
    monkeypatch.setattr(memory, "Helper", lambda *a: Staged(("base", {}), ("strip_full", strip), ("released", strip)))
    case, run = next(case for case in memory.plan(ARGS) if case.part == "encoder"), Rows()
    asyncio.run(memory._alone(run, case, "os", Path("x")))
    assert asked[0] == ({"helper": 4242}, settings.names("phase0", "memory", "watch", "encoder"))
    stages = run.of("memory_stage")
    assert [row["case"]["stage"] for row in stages] == ["base", "strip_full", "released"]
    assert stages[1]["metrics"] == {"footprint_mb.helper": 30.0, "footprint_mb.service": 44.0, "processes.helper": 1,
                                    "processes.service": 1, "processes.shut": 1, "ledger_mb.neural_nofootprint": 3.0}
    assert stages[1]["unreadable"] == ["shut"]
    grew = run.of("memory_grew")[0]
    assert grew["metrics"] == {"grew_mb.helper": 10.0, "grew_mb.service": 44.0, "kept_mb.helper": 1.0,
                               "kept_mb.service": 40.0, "strip_mb": 9.0, "bar_strip_mb": 8.0, "bar_strip": "over"}
    assert grew["outcome"] == "ok"


@pytest.mark.parametrize("found, outcome", [({"lines": 0}, "nothing_done"), ({"pictures": 0, "strip_bytes": 0}, "nothing_done"),
                                            ({"lines": 9}, "ok")])
def test_a_run_whose_work_gave_nothing_says_so(found, outcome):
    stages = [{"stage": name, "found": what, "held": {"helper": 1.0}}
              for name, what in (("base", {}), ("fast_first", found), ("released", {"surfaces": 0}))]
    run = Rows()
    memory._grew_row(run, memory.Case("vision", "crop_fast", {}), stages)
    assert run.found[0]["outcome"] == outcome
    assert ("strip_mb" in run.found[0]["metrics"]) == ("strip_bytes" in found)


def test_a_held_surface_needs_the_scene_playing_and_only_after_the_first_reading(monkeypatch):
    windows, seen = [], []

    class Playing(Window):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            windows.append(self)

    class Watched(Staged):
        async def stages(self):
            async for said in super().stages():
                yield said
                await asyncio.sleep(0)
                seen.append((said["stage"], windows[0].played))
    given = []
    monkeypatch.setattr(testwindow, "TestWindow", Playing)
    monkeypatch.setattr(memory, "Helper", lambda binary, asked, s: given.append(asked) or Watched(
        ("base", {}), ("holding", {"surfaces": 6, "surface_bytes": 9 * MB}), ("released", {"surfaces": 0, "surface_bytes": 0})))
    _readings(monkeypatch, {"helper": 5.0}, {"helper": 59.0}, {"helper": 5.0})
    case, run = [case for case in memory.plan(ARGS) if case.part == "surface"][-1], Rows()
    grew, size = asyncio.run(memory._held(run, case, 7, "os", Path("x")))
    assert grew == {"helper": 54.0} and size == 9 * MB and run.of("memory_grew")[0]["outcome"] == "ok"
    assert seen == [("base", 1), ("holding", 1), ("released", 1)]
    assert len(windows[0].steps) == windows[0].seconds * case.asked["fps"]
    assert given[0][given[0].index("--window_id") + 1] == "31"


@pytest.mark.parametrize("one, six, outcome, who", [
    ({"helper": 11.0, "WindowServer": 2.0}, {"helper": 61.0, "WindowServer": 2.0}, "ok", ["helper"]),
    ({"helper": 1.0, "WindowServer": 82.0}, {"helper": 1.0, "WindowServer": 82.0}, "whole_pool", ["WindowServer"]),
    ({"helper": 1.0, "WindowServer": 2.0}, {"helper": 1.0, "WindowServer": 2.0}, "nobody_seen_to_grow", [])])
def test_who_the_shared_pictures_are_charged_to_is_said_or_said_unknown(one, six, outcome, who):
    run = Rows()
    memory._charged_row(run, {1: one, 6: six}, 10.0)
    row = run.found[0]
    assert row["outcome"] == outcome and row["charged_to"] == who and row["metrics"]["surface_mb"] == 10.0
    pool_mb = 10.0 * settings.get("phase0", "memory", "surface", "queue_depth")
    assert row["metrics"]["share_of_pool.WindowServer"] == round(six["WindowServer"] / pool_mb, 3)


def test_a_memory_run_holds_surfaces_with_the_capturing_helper_and_judges_them_together(monkeypatch):
    alone, held, checked = [], [], []

    async def built(source):
        return source.stem

    async def ran(run, case, os_reader, binary):
        alone.append((case.part, binary))

    async def kept(run, case, seed, os_reader, binary):
        held.append(binary)
        return {"helper": 10.0 * case.asked["hold"]}, 10 * MB
    monkeypatch.setattr(memory, "built", built)
    monkeypatch.setattr(memory, "_alone", ran)
    monkeypatch.setattr(memory, "_held", kept)
    monkeypatch.setattr(guards, "check_ready", lambda reader: checked.append(reader))
    run, cases = Rows(), memory.plan(ARGS)
    asyncio.run(memory.run_cases(run, cases, seed=7, os_reader="os"))
    assert {binary for _part, binary in alone} == {"memory_probe"} and set(held) == {"capture_probe"}
    assert len(checked) == len(cases) == len(alone) + len(held)
    assert run.of("surface_charged")[0]["charged_to"] == ["helper"]
    assert run.of("surface_charged")[0]["metrics"]["share_of_each.helper"] == 1.0


# ------------------------------------------------------------------ observers
APPS = tuple(axread.App(f"com.example.app{n}", 100 + n) for n in range(6))


def test_pools_are_planned_from_none_to_the_most_there_are(monkeypatch):
    monkeypatch.setattr(axread, "on_screen", lambda: list(APPS))
    with_value(monkeypatch, [0, 4, 12, 1, 8], "phase0", "observers", "pool_sizes")
    planned = observers.plan(ARGS)
    assert [(case.window, case.pool) for case in planned] == [
        ("quiet", 0), ("quiet", 1), ("quiet", 4), ("quiet", 6), ("used", 6), ("lag", 6)]    # 8 and 12: the six there are
    assert observers.describe(planned)[0] == {"window": "quiet", "pool": 0, "apps": [app.bundle for app in APPS]}
    monkeypatch.setattr(axread, "on_screen", lambda: [])
    with pytest.raises(Refused, match="no regular app"):
        observers.plan(ARGS)


def test_a_pool_keeps_what_was_heard_and_which_focus_changes_were_its_own(monkeypatch):
    focused = iter([None, ("a", 100), ("a", 100), ("b", 101), None, ("b", 101), ("c", 105), ("a", 100)])
    monkeypatch.setattr(axread, "focused_anywhere", lambda: next(focused))
    monkeypatch.setattr(axread, "same", lambda one, other: one == other)
    monkeypatch.setattr(axread, "pid_of", lambda element: element[1])
    pool = observers.Pool(observers.Case("lag", 2, APPS))
    for _ in range(8):
        pool.tick()
    assert len(pool.seen_ns) == 2 and pool.outside == 1              # to b, back to a; c is not in the pool
    heard = pool.hears(APPS[0])
    heard("AXFocusedWindowChanged", 5)
    heard("AXTitleChanged", 6)
    assert pool.told_ns == [5] and pool.at_ns == [5, 6]
    assert pool.heard == {("com.example.app0", "AXFocusedWindowChanged"): 1, ("com.example.app0", "AXTitleChanged"): 1}


def _reader(*readings):
    """A usage reader: the first asking of a pid gives the first reading, and so on."""
    asked = {}

    def read(pid):
        asked[pid] = asked.get(pid, -1) + 1
        return readings[asked[pid]](pid)
    return SimpleNamespace(usage=read)


def test_what_a_window_cost_is_this_process_apart_from_the_apps(monkeypatch):
    import os
    clock = iter([100.0, 110.0])
    monkeypatch.setattr(observers, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    own = os.getpid()
    before = {own: usage(0, 50, 0), 100: usage(0, 10, 0), 101: usage(0, 20, 5)}
    after = {own: usage(500, 52, 30), 100: usage(200, 11, 10), 101: usage(100, 20, 15), 102: usage(1, 1, 1)}
    spent = observers.Spent(_reader(before.get, after.get), observers.Case("quiet", 0, APPS[:3])).metrics()
    assert spent == {"seconds": 10.0, "apps_read": 2, "cpu_pct.own": 5.0, "wakeups_per_s.own": 3.0, "footprint_mb.own": 52.0,
                     "grew_mb.own": 2.0, "cpu_pct.apps": 3.0, "wakeups_per_s.apps": 2.0, "footprint_mb.apps": 31.0,
                     "grew_mb.apps": 1.0}


def _attached(monkeypatch, *, fails_at=None):
    did = []

    def attach(pid, names, heard):
        if pid == fails_at:
            raise RuntimeError("gone")
        did.append(("attach", pid))
        return axread.Observed("observer", "element", tuple(names), 1.5, None)
    monkeypatch.setattr(axread, "attach", attach)
    monkeypatch.setattr(axread, "detach", lambda one: did.append("detach"))
    monkeypatch.setattr(axread, "turn", lambda seconds, every, tick: did.append((seconds, every, tick is not None)))
    return did


def test_a_window_attaches_the_pool_waits_and_lets_every_one_go(monkeypatch):
    reader, policy = SimpleNamespace(usage=lambda pid: usage()), settings.section()["phase0"]
    did = _attached(monkeypatch)
    pool, observed, spent = observers._watched(observers.Case("quiet", 2, APPS), reader)
    assert did == [("attach", 100), ("attach", 101), (policy["observers"]["quiet_s"], policy["observers"]["wait_s"], False),
                   "detach", "detach"] and len(observed) == 2 and spent["apps_read"] == len(APPS)
    did.clear()
    observers._watched(observers.Case("lag", 1, APPS), reader)
    assert did[1] == (policy["observers"]["lag_s"], policy["ax"]["poll_s"], True)      # only here is anything asked
    did = _attached(monkeypatch, fails_at=102)
    with pytest.raises(RuntimeError):
        observers._watched(observers.Case("quiet", 3, APPS), reader)
    assert did == [("attach", 100), ("attach", 101), "detach", "detach"]


def test_an_observers_run_writes_ids_counts_and_times_only(monkeypatch):
    title, names = "Bank of Example - Statement", settings.names("phase0", "ax", "notifications")
    monkeypatch.setattr(axread, "text", lambda *a: pytest.fail("a text was read"))
    checked = []
    monkeypatch.setattr(axread, "ready", lambda: checked.append("ready"))
    monkeypatch.setattr(guards, "check_alone", checked.append)

    def watched(case, reader):
        pool = observers.Pool(case)
        pool.hears(case.apps[0])("AXFocusedWindowChanged", 103_000_000)
        pool._last, pool.seen_ns = title, [100_000_000]
        one = [axread.Observed("o", title, names, 2.0, None), axread.Observed("o", title, names[:1], 4.0, None),
               axread.Observed(None, title, (), 1.0, None)]
        return pool, one[:case.pool], {"seconds": 10.0}
    monkeypatch.setattr(observers, "_watched", watched)
    cases, run = [observers.Case("quiet", 0, APPS), observers.Case("used", 3, APPS), observers.Case("lag", 3, APPS)], Rows()
    asyncio.run(observers.run_cases(run, cases, seed=7, os_reader="os"))
    assert "Bank" not in json.dumps(run.found) and checked == ["os", "ready"] * len(cases)
    used = [row for row in run.of("observer_attach") if row["case"]["window"] == "used"]
    assert [row["outcome"] for row in used] == ["ok", "partly", "not_attached"]
    assert used[1]["metrics"] == {"attach_ms": 4.0, "taken": 1, "not_taken": len(names) - 1}
    none, cost, _lag = (row["metrics"] for row in run.of("observer_cost"))
    assert (cost["attached"], cost["attach_all_ms"], cost["attach_most_ms"], cost["heard_per_s"], cost["busiest"]) == (2, 7.0, 4.0, 0.1, 1)
    assert none["attach_most_ms"] == 0.0 and none["attached"] == 0
    lag = run.of("observer_lag")
    assert len(lag) == 1 and lag[0]["metrics"]["lag_ms.p50"] == 3.0 and lag[0]["outcome"] == "ok"
    assert run.of("observer_heard")[0]["metrics"] == {"heard": 1}


def test_a_lag_window_says_whether_nothing_changed_or_nothing_was_heard():
    run, case = Rows(), observers.Case("lag", 1, APPS)
    pool = observers.Pool(case)
    observers._lag_row(run, case, pool)
    pool.seen_ns = [1]
    observers._lag_row(run, case, pool)
    assert [row["outcome"] for row in run.found] == ["no_change_seen", "none_heard"]


def test_the_busiest_stretch():
    assert axfacts.busiest([], 10) == 0 and axfacts.busiest([5], 10) == 1
    assert axfacts.busiest([0, 9, 10, 11, 40], 10) == 3                      # 9, 10, 11: 0 is a whole stretch from 10
    assert axfacts.busiest([11, 0, 10], 10) == 2 and axfacts.busiest([0, 10], 10) == 1


# ------------------------------------------------------------------ Accessibility, stood in for
class AX:
    """ApplicationServices for one observer: which names are refused, what was called."""

    AXObserverCreate = object()

    def __init__(self, err=0, refused=()):
        self.calls, self._refused = [], refused
        self.AXObserverCreate = lambda pid, said, _: (err, None if err else f"observer{pid}")

    def AXUIElementCreateApplication(self, pid):
        return f"app{pid}"

    def AXObserverAddNotification(self, observer, element, name, refcon):
        self.calls.append(("add", observer, element, name))
        return -25207 if name in self._refused else 0

    def AXObserverRemoveNotification(self, observer, element, name):
        self.calls.append(("remove", observer, element, name))

    def AXObserverGetRunLoopSource(self, observer):
        return f"source of {observer}"


@pytest.fixture
def loop(monkeypatch):
    """Quartz's run loop and objc's callback mark, stood in for."""
    state = SimpleNamespace(sources=[], ran=[], answer="timed out")
    quartz = SimpleNamespace(
        CFRunLoopGetCurrent=lambda: "loop", kCFRunLoopDefaultMode="mode", kCFRunLoopRunFinished="finished",
        CFRunLoopAddSource=lambda _loop, source, mode: state.sources.append(source),
        CFRunLoopRemoveSource=lambda _loop, source, mode: state.sources.remove(source),
        CFRunLoopRunInMode=lambda mode, wait, once: state.ran.append(wait) or state.answer)
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    monkeypatch.setitem(sys.modules, "objc", SimpleNamespace(callbackFor=lambda _: lambda function: function))
    return state


def test_an_app_is_heard_through_what_it_lets_be_asked_for_and_let_go_whole(monkeypatch, loop):
    fake, heard = AX(refused=("B",)), []
    monkeypatch.setattr(axread, "_ax", lambda: fake)
    one = axread.attach(7, ["A", "B", "C"], lambda name, at_ns: heard.append((name, at_ns > 0)))
    assert one.names == ("A", "C") and loop.sources == ["source of observer7"] and one.took_ms >= 0
    one.said("observer7", "element", "A", None)
    assert heard == [("A", True)]
    axread.detach(one)
    assert loop.sources == [] and [call[3] for call in fake.calls if call[0] == "remove"] == ["A", "C"]


def test_an_app_that_cannot_be_observed_is_no_error_in_a_pool_and_a_refusal_alone(monkeypatch, loop):
    monkeypatch.setattr(axread, "_ax", lambda: AX(err=-25204))
    one = axread.attach(7, ["A"], lambda *a: None)
    assert one.observer is None and one.names == () and loop.sources == []
    axread.detach(one)                                               # nothing to let go of
    with pytest.raises(Refused, match="pid 7"):
        axread.watch(7, ["A"], 1.0, 0.1, lambda *a: None, lambda: None)


def _time(monkeypatch, step):
    now, slept = [0.0], []

    def monotonic():
        now[0] += step
        return now[0]
    monkeypatch.setattr(axread, "time", SimpleNamespace(monotonic=monotonic, sleep=slept.append, monotonic_ns=lambda: 1,
                                                        perf_counter_ns=lambda: 0))
    return slept


def test_a_turn_ticks_until_its_time_is_up_and_waits_when_nobody_is_attached(monkeypatch, loop):
    slept, ticks = _time(monkeypatch, 0.25), []
    axread.turn(2.0, 0.5, lambda: ticks.append(1))
    assert len(ticks) == len(loop.ran) == 4 and max(loop.ran) == 0.5 and slept == [] and loop.ran[-1] < 0.5
    loop.ran.clear()
    loop.answer = "finished"                                         # no source: the run loop comes straight back
    axread.turn(2.0, 0.5, None)
    assert slept == loop.ran and len(slept) == 4


def test_watching_one_app_lets_it_go_whatever_happens(monkeypatch, loop):
    monkeypatch.setattr(axread, "_ax", lambda: AX())
    _time(monkeypatch, 0.25)
    assert axread.watch(7, ["A"], 1.0, 0.5, lambda *a: None, lambda: None) == ["A"] and loop.sources == []

    def broken():
        raise RuntimeError("tick")
    with pytest.raises(RuntimeError):
        axread.watch(7, ["A"], 1.0, 0.5, lambda *a: None, broken)
    assert loop.sources == []


def test_the_apps_on_screen_are_the_regular_ones_with_a_window_front_first(monkeypatch):
    def window(pid, layer=0):
        return {"pid": pid, "layer": layer, "kCGWindowName": "Bank of Example"}

    class App:
        known = {1: ("com.example.one", 0, False), 2: ("com.example.menu", 1, False), 3: ("com.example.hidden", 0, True),
                 4: (None, 0, False)}

        def __init__(self, pid):
            self.bundle, self.policy, self.hidden = self.known[pid]

        @classmethod
        def runningApplicationWithProcessIdentifier_(cls, pid):
            return cls(pid) if pid in cls.known else None

        def bundleIdentifier(self):
            return self.bundle

        def activationPolicy(self):
            return self.policy

        def isHidden(self):
            return self.hidden
    listed = [window(9), window(4), window(1), window(2), window(3), window(1), window(1, layer=25)]
    asked = []
    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace(
        kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=16, kCGNullWindowID=0,
        kCGWindowOwnerPID="pid", kCGWindowLayer="layer", CGWindowListCopyWindowInfo=lambda how, of: asked.append(how) or listed))
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSApplicationActivationPolicyRegular=0, NSRunningApplication=App))
    assert axread.on_screen() == [("unnamed", 4), ("com.example.one", 1)] and asked == [17]
    listed[:] = [window(1, layer=25)]
    assert axread.on_screen() == []                                  # a menu bar item is not a window


def test_whose_the_keyboard_is(monkeypatch):
    given = {"system": ("field", 0.1, 0)}
    monkeypatch.setattr(axread, "_ax", lambda: SimpleNamespace(AXUIElementCreateSystemWide=lambda: "system",
                                                               AXUIElementGetPid=lambda element, _: (0, 77) if element == "field" else (-1, 5)))
    monkeypatch.setattr(axread, "value", lambda element, name: given[element] if name == "AXFocusedUIElement" else None)
    assert axread.focused_anywhere() == "field" and axread.pid_of("field") == 77 and axread.pid_of("gone") == 0


# ------------------------------------------------------------------ nothing a probe uses is decided in its code
@pytest.mark.parametrize("path", [
    ("desktop", "layouts"), ("desktop", "compare"), ("desktop", "repeats"), ("observers", "pool_sizes"),
    ("memory", "text_px"), ("memory", "vision", "repeats"), ("memory", "vision", "pictures_px"), ("memory", "vision", "levels"),
    ("memory", "encoder", "picture_px"), ("memory", "encoder", "codecs"), ("memory", "encoder", "frames"),
    ("memory", "encoder", "fps"), ("memory", "encoder", "quality"), ("memory", "encoder", "key_every"),
    ("memory", "surface", "hold"), ("memory", "surface", "queue_depth"), ("memory", "surface", "scale"),
    ("memory", "surface", "fps"), ("memory", "watch", "vision"), ("memory", "watch", "encoder"), ("memory", "watch", "surface")],
    ids=".".join)
def test_a_value_missing_from_the_policy_refuses_the_plan_and_is_named(monkeypatch, path):
    monkeypatch.setattr(axread, "on_screen", lambda: list(APPS))
    without(monkeypatch, "phase0", *path)
    with pytest.raises(Refused, match=re.escape("sight_bench.phase0." + ".".join(path)) + " is not declared"):
        {"desktop": desktop, "observers": observers, "memory": memory}[path[0]].plan(ARGS)


@pytest.mark.parametrize("path, use", [
    (("observers", "quiet_s"), lambda: observers._say(observers.Case("quiet", 0, APPS))),
    (("observers", "used_s"), lambda: observers._say(observers.Case("used", 0, APPS))),
    (("observers", "lag_s"), lambda: observers._say(observers.Case("lag", 0, APPS))),
    (("observers", "wait_s"), lambda: observers._watched(observers.Case("quiet", 0, ()), SimpleNamespace(usage=lambda pid: usage()))),
    (("observers", "lag_on"), lambda: observers.Pool(observers.Case("lag", 0, APPS))),
    (("observers", "burst_s"), lambda: observers._cost_row(Rows(), observers.Case("quiet", 0, ()),
                                                           SimpleNamespace(at_ns=[]), [], {"seconds": 1.0})),
    (("memory", "encoder", "bar_strip_mb"), lambda: memory._strip([{"found": {"strip_bytes": 1}}])),
    (("memory", "surface", "charged_share"), lambda: memory._charged_row(Rows(), {1: {}, 2: {}}, 1.0)),
    (("memory", "stage_timeout_s"), lambda: asyncio.run(memory._alone(Rows(), memory.Case("vision", "x", {}), None, "x"))),
    (("memory", "top_timeout_s"), lambda: asyncio.run(memory._staged(Rows(), memory.Case("vision", "x", {}), Staged(("base", {})), None))),
], ids=lambda found: ".".join(found) if isinstance(found, tuple) else "")
def test_a_value_missing_where_it_is_used_is_a_refusal_that_names_it(monkeypatch, path, use):
    without(monkeypatch, "phase0", *path)
    with pytest.raises(Refused, match=re.escape("sight_bench.phase0." + ".".join(path)) + " is not declared"):
        use()
