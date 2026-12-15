"""The sight benchmark's core: settings, rows, summary, guards, scenes, the command line.

Nothing here captures a screen, opens a window or calls a model.
"""
from __future__ import annotations

import json
import os
import stat
from collections import namedtuple

import pytest

from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import guards, host, rows, scenes, settings, summary, testwindow
from scripts.benchmarks.sight.settings import Refused

Info = namedtuple("Info", "pid ppid started_us comm")


@pytest.fixture
def policy(monkeypatch):
    """The policy's sight_bench section, changeable for one test."""
    real = settings.section()

    def change(**changed):
        monkeypatch.setattr(settings, "section", lambda: {**real, **changed})
    return change


# ------------------------------------------------------------------ settings
def test_the_real_policy_declares_everything_the_benchmark_reads():
    assert settings.numbers("capture", "fps") == (15.0, 30.0, 60.0)
    assert settings.flags("capture", "skip_idle_frames") == (True, False)
    assert set(settings.scene_names()) == set(scenes.SCENES)
    assert settings.names("window", "themes") == ("dark", "light")
    assert settings.numbers("window", "font_pt") == (11.0, 12.0, 13.0)       # the operator's 11-13 pt lock
    assert settings.names("conditions") == ("quiet", "working")
    assert str(settings.get("baseline"))


def test_a_missing_section_or_value_is_a_refusal_that_names_it(policy, monkeypatch):
    policy(capture={})
    with pytest.raises(Refused, match=r"sight_bench\.capture\.fps is not declared"):
        settings.numbers("capture", "fps")
    monkeypatch.setattr("backend.core.policy_file.section", lambda name: {})
    monkeypatch.undo()


def test_no_section_at_all_refuses(monkeypatch):
    monkeypatch.setattr("backend.core.policy_file.section", lambda name: {})
    with pytest.raises(Refused, match="sight_bench is missing"):
        settings.section()


@pytest.mark.parametrize("bad", [0, -1, True, "30", [30, 0], []])
def test_numbers_must_be_positive_numbers(policy, bad):
    policy(capture={"fps": bad})
    with pytest.raises(Refused, match="positive"):
        settings.numbers("capture", "fps")


def test_a_true_is_not_a_number_and_a_number_is_not_a_flag(policy):
    policy(seed=True, capture={"skip_idle_frames": [1, 0]})
    with pytest.raises(Refused):
        settings.number("seed")
    with pytest.raises(Refused, match="true/false"):
        settings.flags("capture", "skip_idle_frames")


def test_an_unknown_scene_is_refused_naming_the_known_ones():
    with pytest.raises(Refused, match="no scene 'nope'.*static"):
        settings.scene("nope")


# ------------------------------------------------------------------ rows
def test_a_run_is_a_new_private_file_whose_rows_carry_the_run(tmp_path):
    run = rows.Run.open(level=0, condition="quiet", commit="abc", into=tmp_path)
    run.row("run", machine={"model": "x"})
    run.sample("frame", scenario="typing", case={"fps": 30}, metrics={"display_to_ring_ms": -1.5},
               stages={"display_ns": 2, "capture_ns": 1})
    run.end("ok")
    assert stat.S_IMODE(os.stat(run.path).st_mode) == 0o600
    found = rows.load(run.path)
    assert [row["kind"] for row in found] == ["run", "sample", "end"]
    assert all((row["schema"], row["run"], row["commit"], row["level"], row["condition"])
               == ("sight_bench.v1", run.run_id, "abc", 0, "quiet") for row in found)
    sample = found[1]
    assert sample["what"] == "frame" and sample["provider_path"] == "" and sample["cost_usd"] is None
    assert sample["outcome"] == "ok" and sample["metrics"] == {"display_to_ring_ms": -1.5}
    assert found[0]["t_ns"] <= found[1]["t_ns"] <= found[2]["t_ns"]


def test_a_run_never_writes_into_a_file_that_exists(tmp_path):
    first = rows.Run(tmp_path / "r.jsonl", run_id="r", commit="", level=0, condition="quiet")
    first.end("ok")
    with pytest.raises(FileExistsError):
        rows.Run(tmp_path / "r.jsonl", run_id="r", commit="", level=0, condition="quiet")


def test_no_row_after_the_end_and_no_unknown_kind_or_outcome(tmp_path):
    run = rows.Run.open(level=0, condition="quiet", commit="", into=tmp_path)
    with pytest.raises(ValueError, match="one of"):
        run.row("note")
    with pytest.raises(ValueError, match="ends as one of"):
        run.end("fine")
    run.end("capped", "the run's cap")
    run.end("ok")                                        # said once: the second changes nothing
    with pytest.raises(ValueError, match="has ended"):
        run.sample("frame")
    assert rows.load(run.path)[-1]["outcome"] == "capped"


def test_a_file_of_another_schema_is_not_read_as_a_run(tmp_path):
    other = tmp_path / "other.jsonl"
    other.write_text(json.dumps({"schema": "sovereign_sample.v1", "kind": "sample"}) + "\n")
    with pytest.raises(ValueError, match=r"other\.jsonl:1 is not a sight_bench\.v1 row"):
        rows.load(other)


# ------------------------------------------------------------------ summary
def _run_of(tmp_path, values, **more):
    run = rows.Run.open(level=0, condition="quiet", commit="", into=tmp_path)
    for value in values:
        run.sample("frame", scenario="typing", case={"fps": 30}, metrics={"ms": value}, **more)
    return run


def test_a_summary_is_quantiles_per_case_and_metric(tmp_path):
    run = _run_of(tmp_path, range(1, 101))
    run.sample("frame", scenario="typing", case={"fps": 60}, metrics={"ms": 7.0}, outcome="not_captured")
    run.end("ok")
    by_case = {line[2]: line for line in summary.lines(rows.load(run.path))}
    assert by_case['{"fps":30}'][5:10] == ["ms", 100, 50.0, 95.0, 99.0]
    assert by_case['{"fps":60}'][5:10] == ["ms", 1, 7.0, 7.0, 7.0] and by_case['{"fps":60}'][10] == "not_captured=1"


def test_a_summary_says_how_the_run_ended_and_what_it_spent(tmp_path):
    run = _run_of(tmp_path, [1.0, 2.0], cost_usd=0.25)
    run.end("capped", "its cap is $1.50")
    said = summary.text(rows.load(run.path), "r")
    assert "ended capped (its cap is $1.50)" in said and "$0.5000 spent" in said


def test_a_run_cut_short_is_said_to_be(tmp_path):
    run = _run_of(tmp_path, [1.0])
    assert "no end row" in summary.text(rows.load(run.path))


def test_words_in_metrics_are_kept_in_the_row_but_not_averaged(tmp_path):
    run = _run_of(tmp_path, [1.0])
    run.sample("capture", scenario="typing", metrics={"cost.WindowServer": "unreadable", "fps": 30})
    assert [line[5] for line in summary.lines(rows.load(run.path)) if line[4] == "capture"] == ["fps"]


# ------------------------------------------------------------------ guards
class Machine:
    """A process table: pid -> (parent, command line)."""

    def __init__(self, table):
        self.table = table

    def all_pids(self):
        return list(self.table)

    def argv(self, pid):
        return self.table[pid][1].split()

    def info(self, pid):
        return Info(pid, self.table[pid][0], 0, "") if pid in self.table else None


def test_a_comparison_engine_or_a_live_jarvis_is_named_with_its_pid():
    machine = Machine({1: (0, "launchd"), 10: (1, "python -m scripts.benchmarks.sight level0"),
                       20: (1, "/venv/bin/python -m cmp.engine --jobs scratch/jobs.json"),
                       30: (1, "python3 unified_supervisor.py"), 40: (1, "Finder")})
    assert guards.running_beside(machine, me=10) == [("comparison_engine", 20), ("live_jarvis", 30)]
    with pytest.raises(Refused, match=r"comparison_engine \(pid 20\), live_jarvis \(pid 30\)"):
        guards.check_alone(machine)


def test_the_run_itself_and_the_shells_above_it_are_never_what_it_refuses():
    machine = Machine({1: (0, "launchd"), 5: (1, "zsh -c python -m cmp.engine; python -m scripts.benchmarks.sight"),
                       10: (5, "python -m scripts.benchmarks.sight level0 # after -m cmp.engine")})
    assert guards.running_beside(machine, me=10) == []


def test_alone_passes_and_an_os_that_cannot_be_asked_refuses():
    guards.check_alone(Machine({1: (0, "launchd"), os.getpid(): (1, "python -m scripts.benchmarks.sight")}))
    with pytest.raises(Refused, match="cannot be told"):
        guards.check_alone(None)


SHOWING = {"locked": False, "asleep": False}


def test_a_screen_that_is_showing_passes():
    guards.check_showing(SHOWING)


@pytest.mark.parametrize("screen, said", [
    ({"locked": True, "asleep": False}, "the screen is locked:"),
    ({"locked": False, "asleep": True}, "the screen is asleep:"),
    ({"locked": True, "asleep": True}, "the screen is locked and asleep:"),
])
def test_a_locked_or_sleeping_screen_is_refused_by_name(screen, said):
    with pytest.raises(Refused, match=said):
        guards.check_showing(screen)


@pytest.mark.parametrize("screen, said", [
    ({"locked": None, "asleep": False}, "is locked cannot be told"),
    ({"locked": False, "asleep": None}, "is asleep cannot be told"),
    ({}, "is locked or asleep cannot be told"),
    ({"locked": None, "asleep": True}, "is locked cannot be told"),         # unknown is said before what is known
])
def test_a_screen_that_cannot_be_asked_is_refused_not_assumed_showing(screen, said):
    with pytest.raises(Refused, match=said):
        guards.check_showing(screen)


def test_a_run_is_ready_only_alone_and_with_the_screen_showing(monkeypatch):
    alone = Machine({1: (0, "launchd"), os.getpid(): (1, "python -m scripts.benchmarks.sight")})
    beside = Machine({1: (0, "launchd"), 20: (1, "python -m cmp.engine --jobs jobs.json")})
    monkeypatch.setattr(host, "screen", lambda: dict(SHOWING))
    guards.check_ready(alone)
    with pytest.raises(Refused, match="not beside comparison_engine"):
        guards.check_ready(beside)
    monkeypatch.setattr(host, "screen", lambda: {"locked": True, "asleep": True})
    with pytest.raises(Refused, match="the screen is locked and asleep"):
        guards.check_ready(alone)
    with pytest.raises(Refused, match="not beside comparison_engine"):       # what is beside it is said first
        guards.check_ready(beside)


@pytest.mark.parametrize("session, asleep, expected", [
    ({"CGSSessionScreenIsLocked": True}, 0, {"locked": True, "asleep": False}),
    ({"kCGSSessionOnConsoleKey": True}, 0, {"locked": False, "asleep": False}),   # the key is absent when unlocked
    ({}, 1, {"locked": False, "asleep": True}),
    (None, 1, {"locked": None, "asleep": True}),                                   # no window session to ask
])
def test_the_screen_is_read_from_the_session_and_the_main_display(session, asleep, expected, monkeypatch):
    import sys
    import types

    quartz = types.SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: session, CGMainDisplayID=lambda: 7,
                                   CGDisplayIsAsleep=lambda display: asleep if display == 7 else 1 - asleep)
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    monkeypatch.setattr(host.sys, "platform", "darwin")
    assert host.screen() == expected


def test_an_os_whose_screen_cannot_be_asked_says_so(monkeypatch):
    monkeypatch.setattr(host.sys, "platform", "linux")
    assert host.screen() == {"locked": None, "asleep": None}
    with pytest.raises(Refused, match="cannot be told"):
        guards.check_showing(host.screen())


def test_the_header_says_whether_the_screen_was_showing(monkeypatch):
    monkeypatch.setattr(host, "os_reader", lambda: None)
    monkeypatch.setattr(host, "screen", lambda: dict(SHOWING))
    assert host.header({}, top_apps=3)["screen"] == SHOWING


def test_a_module_named_like_the_engine_is_not_the_engine():
    machine = Machine({1: (0, "launchd"), 20: (1, "python -m cmp.engine_report"), 21: (1, "vim cmp/engine.py")})
    assert guards.running_beside(machine, me=1) == []


def test_a_run_looks_at_its_own_window_unless_the_operator_allows_the_display():
    assert [guards.check_target(level, False) for level in (0, 1, 2, 3)] == ["window"] * 4
    assert [guards.check_target(level, True) for level in (0, 1, 2)] == ["display"] * 3


def test_a_level_three_run_never_looks_at_the_whole_display(policy):
    with pytest.raises(Refused, match="level 3 run's pictures leave the machine"):
        guards.check_target(3, True)
    assert 3 not in settings.whole_numbers("full_display", "levels")     # the operator's lock, in the real policy


# ------------------------------------------------------------------ scenes
LAYOUT = scenes.Layout(960.0, 600.0, (11.0, 12.0, 13.0))


def test_every_scene_is_the_same_for_the_same_seed_and_in_time_order():
    for name in scenes.SCENES:
        base = settings.scene(name)
        scene = {**base, "frames_per_s": 30} if "frames_per_s" in base else base
        once, again = scenes.build(name, LAYOUT, scene, 7), scenes.build(name, LAYOUT, scene, 7)
        assert once == again and once[0].at_s == 0.0
        assert all(a.at_s <= b.at_s for a, b in zip(once, once[1:]))
        assert once[-1].at_s <= float(scene["seconds"])


def test_another_seed_moves_the_dialogs_moment_and_its_text():
    one, two = (scenes.build("dialog", LAYOUT, {"seconds": 30}, seed) for seed in (1, 2))
    assert [step.label for step in one] == ["base", "dialog 1", "dialog 2"]
    assert one[1].at_s != two[1].at_s and one[1].items != two[1].items
    assert one[1].dialog and {item.role for item in one[1].items} >= {"dialog", "button"}


def test_typing_grows_one_character_at_a_time_at_its_pace():
    steps = scenes.build("typing", LAYOUT, {"seconds": 2, "characters_per_s": 8}, 1)[1:]     # after the empty line
    typed = [step.items[-1].text for step in steps]
    assert len(steps) == 16 and [len(text) for text in typed] == list(range(1, 17))
    assert all(later.startswith(earlier) for earlier, later in zip(typed, typed[1:]))
    assert steps[1].at_s - steps[0].at_s == pytest.approx(1 / 8)


def test_a_burst_is_its_changes_inside_its_window_each_with_its_own_text():
    steps = scenes.build("burst", LAYOUT, {"seconds": 10, "changes": 10, "within_s": 1.0}, 3)[1:]
    assert len(steps) == 10 and steps[-1].at_s - steps[0].at_s < 1.0
    assert len({step.items[0].text for step in steps}) == 10


def test_video_changes_every_frame_and_a_scene_fits_the_window():
    frames = scenes.build("video", LAYOUT, {"seconds": 1, "frames_per_s": 60}, 1)
    assert len(frames) == 60 and len({(f.bar, f.items[0].text) for f in frames}) == 60
    for step in scenes.build("static", LAYOUT, {"seconds": 1}, 1) + scenes.build("scroll", LAYOUT,
                                                                             {"seconds": 1, "lines_per_s": 12}, 1):
        assert all(0 <= item.y_pt and item.y_pt + item.size_pt <= LAYOUT.height_pt for item in step.items)
    assert {item.size_pt for item in scenes.build("static", LAYOUT, {"seconds": 1}, 1)[0].items} == {11.0, 12.0, 13.0}


def test_a_scene_crosses_to_the_windows_process_unchanged():
    steps = scenes.build("dialog", LAYOUT, {"seconds": 30}, 5) + scenes.build("video", LAYOUT,
                                                                           {"seconds": 1, "frames_per_s": 30}, 5)
    assert scenes.from_dicts(json.loads(json.dumps([step.as_dict() for step in steps]))) == steps


def test_an_unknown_or_malformed_scene_is_refused():
    with pytest.raises(Refused, match="no scene 'film'"):
        scenes.build("film", LAYOUT, {}, 1)
    with pytest.raises(Refused, match=r"sight_bench\.scenes\.typing is missing or malformed"):
        scenes.build("typing", LAYOUT, {"seconds": 2}, 1)


# ------------------------------------------------------------------ the test window's identity
def test_the_window_runs_as_an_app_the_capture_scope_can_name(tmp_path):
    import plistlib
    import sys
    executable = testwindow.app_bundle(tmp_path)
    info = plistlib.loads((executable.parent.parent / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == settings.get("window", "bundle_id") and info["LSUIElement"] is True
    assert info["CFBundleExecutable"] == executable.name and os.readlink(executable) == sys.executable
    os.unlink(executable)
    os.symlink("/usr/bin/false", executable)             # a bundle left by another interpreter
    assert os.readlink(testwindow.app_bundle(tmp_path)) == sys.executable


def test_the_windows_app_is_not_one_the_scope_protects():
    from backend.core import protected_apps
    assert not protected_apps.is_protected_app(str(settings.get("window", "bundle_id")))


def test_the_window_is_in_a_benchmark_streams_scope_by_its_grant_and_in_no_other_streams():
    """The policy's allow list is the operator's and need not name the benchmark: its own
    stream is granted its own window, and a stream without that grant does not see it."""
    from backend.vision import capture_scope
    window = (str(settings.get("window", "bundle_id")), 77)
    others = [("com.example.unnamed", 78)]
    granted = capture_scope.may_be_seen(testwindow.granted())
    assert capture_scope.allowed([window, *others], granted) == frozenset({window})
    if window[0] not in capture_scope.allow_list():
        assert window not in capture_scope.allowed([window, *others], capture_scope.may_be_seen())


def test_a_theme_the_policy_does_not_have_is_refused():
    assert testwindow.theme("dark") == "dark"
    with pytest.raises(Refused, match="no theme 'sepia'"):
        testwindow.theme("sepia")


# ------------------------------------------------------------------ the header
def test_the_header_names_apps_by_name_and_size_only():
    Usage = namedtuple("Usage", "footprint")

    class Reader:
        def all_pids(self):
            return [1, 2, 3]

        def usage(self, pid):
            return None if pid == 3 else Usage(pid * 100 * 1024 * 1024)

        def exe_path(self, pid):
            return {1: "/Applications/Safari.app/Contents/MacOS/Safari", 2: "/usr/bin/some-tool"}[pid]
    assert host.apps(Reader(), 5) == [{"name": "some-tool", "footprint_mb": 200.0},
                                      {"name": "Safari", "footprint_mb": 100.0}]
    assert host.apps(Reader(), 1) == [{"name": "some-tool", "footprint_mb": 200.0}]
    assert host.apps(None, 5) == []


# ------------------------------------------------------------------ the command line
def test_a_run_beside_an_engine_is_refused_before_any_file_is_made(monkeypatch, tmp_path, capsys):
    def beside(reader):
        raise Refused("not beside comparison_engine (pid 20)")
    monkeypatch.setattr(guards, "check_ready", beside)
    monkeypatch.setattr(rows, "folder", lambda: tmp_path)
    assert cli.main(["level0", "--condition", "quiet"]) == cli.EXIT_REFUSED
    assert "refused: not beside comparison_engine (pid 20)" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_a_capture_extension_that_cannot_be_made_current_is_refused_before_any_file_is_made(
        monkeypatch, tmp_path, capsys):
    from backend.vision import capture_extension

    async def stale():
        raise capture_extension.Unavailable("rebuilt after JARVIS loaded it: restart JARVIS", terminal=True)
    monkeypatch.setattr(guards, "check_ready", lambda reader: None)
    monkeypatch.setattr(guards, "check_target", lambda level, full: "window")
    monkeypatch.setattr(capture_extension, "ensure_loaded", stale)
    monkeypatch.setattr(rows, "folder", lambda: tmp_path)
    assert cli.main(["level0", "--condition", "quiet"]) == cli.EXIT_REFUSED
    assert "refused: rebuilt after JARVIS loaded it: restart JARVIS" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_a_condition_the_policy_does_not_have_is_refused(capsys):
    assert cli.main(["level0", "--condition", "busy"]) == cli.EXIT_REFUSED
    assert "--condition is one of quiet, working" in capsys.readouterr().err


# ------------------------------------------------------------------ the memory recorder beside a run
def test_the_runs_recorder_is_the_policys_with_the_benchmarks_role_folder_and_lock(tmp_path, monkeypatch):
    import re

    from backend.core.sovereign_observer import launch
    from scripts.benchmarks.sight import observe
    monkeypatch.setattr(rows, "folder", lambda: tmp_path)
    made, kernel = observe.recorder_settings(), launch.configured()
    assert made.roles == {**kernel.roles, observe.ROLE: settings.get("observer", "role")}
    assert made.out_dir == str(tmp_path / "observer") and made.lock_path != kernel.lock_path
    assert dataclasses_equal_but(made, kernel, {"roles", "out_dir", "lock_path"})
    role = re.compile(made.roles[observe.ROLE])
    assert role.search("/venv/bin/python -m scripts.benchmarks.sight level0 --condition quiet")
    assert role.search("/cache/SightBenchWindow.app/Contents/MacOS/sight-bench-window -m scripts.benchmarks.sight.window")
    assert not role.search("python3 unified_supervisor.py")


def dataclasses_equal_but(one, other, names) -> bool:
    import dataclasses
    return all(getattr(one, f.name) == getattr(other, f.name) for f in dataclasses.fields(one) if f.name not in names)


def test_a_recorder_that_cannot_be_set_up_does_not_stop_the_run(monkeypatch):
    from scripts.benchmarks.sight import observe

    def broken():
        raise ValueError("memory_sovereign.observer is missing")
    monkeypatch.setattr(observe, "recorder_settings", broken)
    assert "the run is not recorded" in observe.start()
    assert observe.mark("static.fps30.skip") is False and observe.stop() == "no observer"


def test_the_test_window_opts_out_of_app_nap_for_its_whole_life(monkeypatch, native_window):
    """A background window app may be napped: its step timers coalesced and held back,
    so steps would draw late. The window begins a latency-critical, user-initiated
    activity before anything else."""
    window = native_window
    asked = []

    class Info:
        def beginActivityWithOptions_reason_(self, options, reason):
            asked.append((options, reason))
            return "token"

    real = window.Foundation
    stand_in = type("Foundation", (), {"NSActivityUserInitiated": real.NSActivityUserInitiated,
                                       "NSActivityLatencyCritical": real.NSActivityLatencyCritical,
                                       "NSProcessInfo": type("NSProcessInfo", (), {"processInfo": staticmethod(Info)})})
    monkeypatch.setattr(window, "Foundation", stand_in)
    assert window.kept_awake() == "token"
    (options, reason), = asked
    wanted = real.NSActivityUserInitiated | real.NSActivityLatencyCritical
    assert options & wanted == wanted and reason


def _video_steps():
    return scenes.build("video", testwindow.layout(), {"seconds": 1, "frames_per_s": 60}, 1)


def test_every_font_a_scene_uses_is_made_once_before_the_window_shows(monkeypatch, native_window):
    """AppKit now and then answered nil for a system font asked on every step (2026-12-13:
    the window ended with SIGTRAP in drawRect_, or its step timer died and "done" never
    came). Fonts are made once, up front; drawing only looks them up."""
    window = native_window
    made = []
    monkeypatch.setattr(window, "_FONTS", {})
    monkeypatch.setattr(window, "_make_font", lambda font, size: made.append((font, size)) or f"{font}@{size}")
    steps = _video_steps() + scenes.build("dialog", testwindow.layout(), {"seconds": 5}, 1)
    window.load_fonts(steps)
    wanted = {(item.font, float(item.size_pt)) for step in steps for item in step.items}
    assert sorted(made) == sorted(wanted)                # each once, however many steps use it
    window.load_fonts(steps)
    assert len(made) == len(wanted)                      # a second load makes nothing new
    for step in steps:
        for item in step.items:
            assert window.font_of(item) == f"{item.font}@{float(item.size_pt)}"


def test_a_font_the_system_cannot_make_is_refused_by_name(monkeypatch, native_window):
    window = native_window
    monkeypatch.setattr(window, "_FONTS", {})
    monkeypatch.setattr(window, "_make_font", lambda font, size: None)
    with pytest.raises(RuntimeError, match=r"no code font at \d+(\.\d+)? pt"):
        window.load_fonts(_video_steps())


def test_drawing_never_asks_appkit_for_a_font(monkeypatch, native_window):
    """A font not made up front is a fault (KeyError), never a fresh AppKit call."""
    window = native_window
    monkeypatch.setattr(window, "_FONTS", {})
    monkeypatch.setattr(window, "_make_font", lambda font, size: pytest.fail("a font was made while drawing"))
    with pytest.raises(KeyError):
        window.font_of(_video_steps()[0].items[0])


def test_a_missing_package_skips_only_when_it_is_not_this_checkouts_own(tmp_path, monkeypatch):
    """A framework this Python lacks is a skip that names it; a missing part of this
    checkout is a fault, raised."""
    from tests.benchmarks.conftest import import_or_skip_foreign
    (tmp_path / "needs_a_framework.py").write_text("import NoSuchFrameworkKit\n")
    (tmp_path / "needs_our_own.py").write_text("import scripts.benchmarks.sight.no_such_part\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(pytest.skip.Exception, match="NoSuchFrameworkKit"):
        import_or_skip_foreign("needs_a_framework")
    try:                                   # a skip here would skip this test, not fail it
        import_or_skip_foreign("needs_our_own")
    except pytest.skip.Exception:
        pytest.fail("a missing part of this checkout was skipped, not raised")
    except ModuleNotFoundError as missing:
        assert missing.name == "scripts.benchmarks.sight.no_such_part"
    else:
        pytest.fail("a missing part of this checkout imported")
    assert import_or_skip_foreign("json").__name__ == "json"


def test_this_checkouts_own_is_a_folder_or_a_file_at_its_top(tmp_path, monkeypatch):
    from tests.benchmarks import conftest
    (tmp_path / "a_package").mkdir()
    (tmp_path / "a_script.py").write_text("")
    monkeypatch.setattr(conftest, "ROOT", tmp_path)
    assert conftest._ours("a_package.part") and conftest._ours("a_script")
    assert not conftest._ours("Quartz") and not conftest._ours("a_script_not.part")
