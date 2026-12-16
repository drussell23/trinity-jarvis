"""The benchmark's clock rules (operator lock 4): the delivery bound comes from the display's live refresh.

Nothing is captured and no window is opened: the numbers are stand-ins, the
limits are the real policy's.
"""
from __future__ import annotations

import types

import pytest

from scripts.benchmarks.sight import clock, level0, rows, settings, testwindow
from scripts.benchmarks.sight.settings import Refused

MS = 1_000_000


def test_the_refresh_is_what_the_display_said_and_the_policys_only_when_it_said_nothing():
    assert clock.refresh_hz(120.0) == 120.0 and clock.refresh_hz(60) == 60.0
    from backend.vision import capture_rate
    fallback = capture_rate.envelope().fallback_refresh_hz
    assert [clock.refresh_hz(said) for said in (0, 0.0, None, -60, True, "120")] == [fallback] * 6


def test_one_refresh_is_the_period_of_the_rate():
    assert clock.period_ns(120.0) == 8_333_333 and clock.period_ns(60.0) == 16_666_666


@pytest.mark.parametrize("hz", [60.0, 120.0])
def test_the_bound_follows_the_displays_refresh_and_the_policys_two_limits(hz):
    period = clock.period_ns(hz)
    least, most = clock.bounds_ns(period)
    assert least == -int(settings.number("clock", "max_compositor_lead_frames") * period) < 0
    assert most == int(settings.number("clock", "max_delivery_lag_ns")) > 0
    assert clock.bounds_ns(period * 2)[0] == pytest.approx(least * 2, abs=2)      # a slower display: a longer lead


def test_a_frame_is_inside_the_bound_at_its_edges_and_outside_one_ns_past_them():
    bounds = (-20 * MS, 100 * MS)
    assert [clock.delivered(lead, bounds) for lead in (-20 * MS, 0, 100 * MS)] == [clock.OK] * 3
    assert clock.delivered(-20 * MS - 1, bounds) == clock.EARLY == "early_beyond_bound"
    assert clock.delivered(100 * MS + 1, bounds) == clock.LATE == "late_beyond_bound"
    assert clock.delivered(None, bounds) == clock.OK            # it did not say when it is displayed: not judged


def test_the_lead_is_signed_and_unknown_when_either_time_is():
    assert clock.lead_ns(5 * MS, 9 * MS) == -4 * MS and clock.lead_ns(30 * MS, 20 * MS) == 10 * MS
    assert clock.lead_ns(5 * MS, 0) is None and clock.lead_ns(0, 9 * MS) is None


def test_glass_to_a_stage_is_never_negative_and_only_for_stages_that_happened():
    assert clock.glass(100 * MS, notice=130 * MS, read=0, understand=90 * MS) == {
        "glass_to_notice_ns": 30 * MS, "glass_to_understand_ns": 0}
    assert clock.glass(0, notice=130 * MS) == {}


@pytest.mark.parametrize("missing", ["max_compositor_lead_frames", "max_delivery_lag_ns"])
def test_a_limit_the_policy_does_not_declare_refuses_the_run(missing, monkeypatch):
    real = settings.section
    monkeypatch.setattr(settings, "section", lambda: {
        **real(), "clock": {key: value for key, value in real()["clock"].items() if key != missing}})
    with pytest.raises(Refused, match=f"sight_bench.clock.{missing}"):
        clock.bounds_ns(8 * MS)


def test_the_rate_envelope_is_the_policys_and_its_target_is_never_above_the_displays_refresh(monkeypatch):
    from backend.core import policy_file
    declared = policy_file.section("vision_loop")["capture"]["envelope"]
    assert declared["skip_idle_frames"] is True
    assert clock.envelope(240.0) == {"active_target_fps": float(declared["active_target_fps"]),
                                     "active_floor_fps": float(declared["active_floor_fps"])}
    assert clock.envelope(48.0)["active_target_fps"] == 48.0
    assert clock.envelope(24.0) == {"active_target_fps": 24.0, "active_floor_fps": 24.0}
    assert clock.refresh_hz(0) == float(declared["fallback_refresh_hz"])
    assert declared["active_floor_fps"] <= declared["active_target_fps"]
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: {"capture": {}} if name == "vision_loop" else real(name))
    with pytest.raises(Refused, match="vision_loop.capture.envelope is not declared"):
        clock.envelope(60.0)


def test_a_frames_row_carries_the_signed_lead_and_says_when_it_was_outside_the_bound(tmp_path):
    run = rows.Run.open(level=0, condition="quiet", commit="", into=tmp_path)
    case = level0.Case("typing", 30, False, "dark", {})
    frames = [{"counter": 1, "capture_ns": 5 * MS, "display_time_ns": 9 * MS, "changed": True},
              {"counter": 2, "capture_ns": 9 * MS, "display_time_ns": 50 * MS, "changed": True},
              {"counter": 3, "capture_ns": 400 * MS, "display_time_ns": 200 * MS, "changed": True},
              {"counter": 4, "capture_ns": 500 * MS, "display_time_ns": 0, "changed": True}]
    assert level0._frame_rows(run, case, frames, (-20 * MS, 100 * MS)) == 2
    found = rows.load(run.path)
    assert [row["outcome"] for row in found] == ["ok", "early_beyond_bound", "late_beyond_bound", "ok"]
    assert [row["metrics"].get("compositor_lead_ns") for row in found] == [-4 * MS, -41 * MS, 200 * MS, None]
    assert found[0]["metrics"]["display_to_ring_ms"] == -4.0 and found[3]["metrics"] == {}


def test_a_benchmark_stream_is_granted_the_test_windows_own_app_and_nothing_else():
    assert testwindow.granted() == [settings.get("window", "bundle_id")]


def test_the_capture_stream_is_made_with_that_grant(monkeypatch):
    from backend.vision import capture_scope
    seen = {}

    def scoped_stream(extension, window_id, config, granted=()):
        seen.update(window_id=window_id, granted=list(granted))
        raise capture_scope.ScopeUnsettled("scripted: stop here")
    monkeypatch.setattr(capture_scope, "scoped_stream", scoped_stream)
    monkeypatch.setattr(level0, "_stream_config", lambda *a, **k: types.SimpleNamespace(shm_name="/x"))
    with pytest.raises(Refused, match="scripted"):
        level0._start(object(), 41, level0.Case("typing", 30, False, "dark", {}))
    assert seen == {"window_id": 41, "granted": testwindow.granted()}


# ------------------------------------------------------------------ what the test window asks its display
class Screen:
    def __init__(self, number, most):
        self.number, self.most = number, most

    def deviceDescription(self):
        return {"NSScreenNumber": self.number} if self.number is not None else {}

    def maximumFramesPerSecond(self):
        return self.most


@pytest.mark.parametrize("active, most, said", [(120.0, 120, 120.0), (60.0, 120, 60.0), (0.0, 60, 60.0), (0.0, 0, 0.0)])
def test_the_window_says_its_displays_active_refresh_and_else_the_most_its_screen_can_show(active, most, said,
                                                                                         monkeypatch, native_window):
    window = native_window
    asked = []
    monkeypatch.setattr(window.Quartz, "CGDisplayCopyDisplayMode", lambda number: asked.append(number) or "mode")
    monkeypatch.setattr(window.Quartz, "CGDisplayModeGetRefreshRate", lambda mode: active)
    assert window.refresh_hz(types.SimpleNamespace(screen=lambda: Screen(7, most))) == said and asked == [7]


def test_a_screen_that_cannot_be_asked_for_its_mode_says_the_most_it_can_show_and_no_screen_says_nothing(
        monkeypatch, native_window):
    window = native_window
    assert window.refresh_hz(types.SimpleNamespace(screen=lambda: Screen(None, 75))) == 75.0
    no_screen = types.SimpleNamespace(NSScreen=types.SimpleNamespace(mainScreen=lambda: None))
    monkeypatch.setattr(window, "AppKit", no_screen)
    assert window.refresh_hz(types.SimpleNamespace(screen=lambda: None)) == 0.0
