"""Sight Phase 0: the arithmetic every probe rests on, what a row may say of a page, and the
guards on the probes that must take no picture and set nothing. No test here captures the
screen, reads another app or starts one: the probes' readers are stand-ins."""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import scenes, settings
from scripts.benchmarks.sight.phase0 import ax, axfacts, axread, browser, geometry, pagefacts, textscore
from scripts.benchmarks.sight.phase0 import run as phase0_run
from scripts.benchmarks.sight.settings import Refused

PHASE0 = Path(geometry.__file__).parent
NO_PICTURE = ("ax.py", "browser.py", "axread.py", "axfacts.py", "pagefacts.py")


# ------------------------------------------------------------------ one rectangle, every space
@pytest.mark.parametrize("ring, buffer", [((960, 600), (960, 600)), ((960, 600), (1920, 1200)),
                                          ((1920, 1200), (1920, 1200))])
def test_a_box_comes_back_where_it_started_at_one_and_two_pixels_a_point(ring, buffer):
    capture = geometry.Capture((240.0, 150.0), (960.0, 600.0), buffer, ring)
    box = (300.0, 200.0, 111.5, 17.25)
    assert geometry.corner_errors(box, geometry.round_trip(capture, box))["max"] < 1e-9
    assert capture.per_point == (ring[0] / 960.0, ring[1] / 600.0)
    assert capture.reduction == (buffer[0] / ring[0], buffer[1] / ring[1])


def test_each_space_measures_from_its_own_corner():
    capture = geometry.Capture((100.0, 50.0), (400.0, 200.0), (800, 400), (800, 400))
    top_strip_pt = (100.0, 50.0, 400.0, 20.0)                        # the window's top 20 points
    ring = geometry.points_to_ring(capture, top_strip_pt)
    assert ring == (0.0, 0.0, 800.0, 40.0)                           # two pixels a point, from the top-left
    assert geometry.ring_to_unit(capture, ring) == (0.0, 0.9, 1.0, 0.1)      # the recogniser's: from the BOTTOM
    assert geometry.unit_to_ring(capture, (0.0, 0.9, 1.0, 0.1)) == pytest.approx(ring)
    assert geometry.buffer_to_ring(geometry.Capture((0, 0), (400, 200), (800, 400), (400, 200)),
                                   (200.0, 100.0, 40.0, 20.0)) == (100.0, 50.0, 20.0, 10.0)


def test_a_corner_error_is_said_per_corner_and_the_largest():
    found = geometry.corner_errors((10.0, 10.0, 100.0, 20.0), (12.0, 10.0, 100.0, 25.0))
    assert found == {"top_left": 2.0, "top_right": 2.0, "bottom_left": 5.0, "bottom_right": 5.0, "max": 5.0}


@pytest.mark.parametrize("said_factor, agrees_at", [(1.0, 1.0), (0.5, 2.0), (2.0, 0.5)])
def test_the_factor_that_makes_what_was_said_agree_is_the_defect_as_a_number(said_factor, agrees_at):
    truth, ring = (400.0, 300.0, 200.0, 40.0), (960.0, 600.0)
    said = [geometry.scaled(truth, said_factor, said_factor)]
    found = geometry.agreeing_factor(truth, said, ring, [0.5, 1.0, 2.0])
    assert found == {"factor": agrees_at, "covered": 1.0, "beyond_px": 0.0}


def test_what_was_said_is_judged_by_how_much_of_the_truth_it_holds_and_how_far_out_it_reaches():
    truth = (100.0, 100.0, 100.0, 100.0)
    assert geometry.covered(truth, [(100.0, 100.0, 50.0, 100.0)]) == 0.5
    assert geometry.covered(truth, []) == 0.0 and geometry.covered(truth, [(0.0, 0.0, 10.0, 10.0)]) == 0.0
    assert geometry.covered(truth, [(100.0, 100.0, 10.0, 10.0), (190.0, 190.0, 10.0, 10.0)]) == 1.0   # their union
    assert geometry.beyond([(900.0, 500.0, 100.0, 100.0)], (960.0, 600.0)) == 40.0
    assert geometry.beyond([(0.0, 0.0, 960.0, 600.0)], (960.0, 600.0)) == 0.0
    assert geometry.beyond([(-3.0, 0.0, 10.0, 10.0)], (960.0, 600.0)) == 3.0


# ------------------------------------------------------------------ how wrong, how long
def test_error_rates_count_substitutions_insertions_and_deletions():
    assert textscore.edit_distance("kitten", "sitting") == 3
    assert textscore.rates("open the report now", "open the report now") == {
        "words_expected": 4, "words_read": 4, "chars_expected": 19, "chars_read": 19, "wer": 0.0, "cer": 0.0}
    assert textscore.rates("open the report now", "open teh report")["wer"] == 0.5        # one wrong, one missing
    assert textscore.rates("a b", "a b c d e")["wer"] == 1.5                                # a rate can pass 1
    assert textscore.rates("value_1 = 10", "value_l = 10")["cer"] == round(1 / 12, 4)
    assert "wer" not in textscore.rates("", "anything") and textscore.rates("x", "")["wer"] == 1.0
    assert textscore.rates("a   b\n c", "a b c")["cer"] == 0.0                              # white space squeezed


def test_a_quantile_is_the_nearest_rank_and_none_is_made_up():
    values = [float(n) for n in range(100, 0, -1)]
    assert [textscore.quantile(values, q) for q in (0.5, 0.95, 0.99, 1.0)] == [50.0, 95.0, 99.0, 100.0]
    assert textscore.quantile([7.0], 0.99) == 7.0 and textscore.quantile([1.0, 2.0], 0.5) == 1.0
    with pytest.raises(ValueError):
        textscore.quantile([], 0.5)
    assert textscore.spread([3.0, 1.0, 2.0], [0.5, 0.95]) == {"n": 3, "p50": 2.0, "p95": 3.0, "max": 3.0}
    assert textscore.spread([], [0.5]) == {"n": 0}
    assert textscore.within(30.0, 30.0) == "within" and textscore.within(30.01, 30.0) == "over"
    assert textscore.named("ms", {"p50": 1.0}) == {"ms.p50": 1.0}


# ------------------------------------------------------------------ what may be written of a page
ADDRESS = "https://bank.example/accounts/12345?session=abc"


def test_a_row_holds_a_state_a_listed_scheme_and_a_digest_never_the_address():
    said = pagefacts.described(ADDRESS, b"k" * 32, ["https", "http"])
    assert set(said) == {"state", "scheme", "same_as"} and said["state"] == "url" and said["scheme"] == "https"
    assert not any(part in json.dumps(said) for part in ("bank", "example", "accounts", "12345", "session"))
    assert pagefacts.described(ADDRESS, b"k" * 32, ["https"])["same_as"] == said["same_as"]         # the same page
    assert pagefacts.described(ADDRESS + "x", b"k" * 32, ["https"])["same_as"] != said["same_as"]   # another
    assert pagefacts.described(ADDRESS, b"j" * 32, ["https"])["same_as"] != said["same_as"]         # another run's key
    assert pagefacts.described("gopher://old.example/", b"k", ["https"])["scheme"] == "other"
    assert pagefacts.described("  ", b"k", ["https"]) == {"state": "blank"}
    assert pagefacts.described(None, b"k", ["https"]) == {"state": "unreadable"}


def test_a_mark_is_only_whether_and_a_verdict_needs_both_kinds_of_window():
    marks = pagefacts.marks({"AXTitle": "Bank of Example - Private Browsing", "AXIdentifier": None},
                            {"private": "(?i)private", "incognito": "(?i)incognito"})
    assert marks == {"AXTitle.private": True, "AXTitle.incognito": False,
                     "AXIdentifier.private": False, "AXIdentifier.incognito": False}
    private, ordinary = {"private": True, "marks": marks}, {"private": False, "marks": {k: False for k in marks}}
    assert pagefacts.told_apart([private]) == {"judged": False, "private_samples": 1, "ordinary_samples": 0}
    assert pagefacts.told_apart([private, ordinary])["telling_marks"] == ["AXTitle.private"]
    both_set = {"private": False, "marks": marks}                    # an ordinary page titled "... Private ..."
    assert pagefacts.told_apart([private, both_set]) == {"judged": True, "private_samples": 1, "ordinary_samples": 1,
                                                         "telling_marks": [], "detectable": False}


# ------------------------------------------------------------------ what Accessibility readings show
def test_hit_test_points_are_inside_the_window_never_on_its_edge():
    points = axfacts.grid((100.0, 50.0, 400.0, 200.0), 3, 2)
    assert points == [(200.0, 50.0 + 200 / 3), (300.0, 50.0 + 200 / 3), (400.0, 50.0 + 200 / 3),
                      (200.0, 50.0 + 400 / 3), (300.0, 50.0 + 400 / 3), (400.0, 50.0 + 400 / 3)]
    assert all(100.0 < x < 500.0 and 50.0 < y < 250.0 for x, y in points)


def test_a_notification_answers_one_change_and_a_change_with_none_near_is_counted():
    ms = 1_000_000
    lags, unheard = axfacts.lags_ms([100 * ms, 200 * ms, 900 * ms], [103 * ms, 198 * ms], within_ns=50 * ms)
    assert lags == [3.0, -2.0] and unheard == 1                     # after, before, and one never told
    lags, unheard = axfacts.lags_ms([100 * ms, 101 * ms], [102 * ms], within_ns=50 * ms)
    assert lags == [2.0] and unheard == 1                           # one notification is not two
    assert axfacts.lags_ms([], [5 * ms], 50 * ms) == ([], 0)
    assert axfacts.is_secret("AXSecureTextField", ["AXSecureTextField"]) is True
    assert axfacts.is_secret(None, ["AXSecureTextField"]) is False and axfacts.is_secret("AXSearchField", ["AXSecureTextField"]) is False


class Rows:
    def __init__(self):
        self.found = []

    def sample(self, what, **fields):
        self.found.append({"what": what, **fields})

    def of(self, what):
        return [row for row in self.found if row["what"] == what]


def _browser_stand_in(monkeypatch, documents):
    """Accessibility for one browser window whose address is, tick after tick, *documents*."""
    said = iter(documents)
    title = "Bank of Example - Private Browsing"

    def value(element, name):
        if name == "AXFocusedWindow":
            return "window", 0.2, 0
        if name == "AXDocument":
            return next(said), 0.5, 0
        return (ADDRESS if name == "AXURL" else None), 0.7, 0
    monkeypatch.setattr(axread, "application", lambda pid: "app")
    monkeypatch.setattr(axread, "value", value)
    monkeypatch.setattr(axread, "below", lambda element, role, depth, budget: "web" if role == "AXWebArea" else None)
    monkeypatch.setattr(axread, "text", lambda element, name: "AXWebArea" if name == "AXRole"
                        else title if name == "AXTitle" else None)


def test_a_watched_page_is_followed_without_its_address_or_title_reaching_a_row(monkeypatch):
    other = "https://mail.example/inbox"
    _browser_stand_in(monkeypatch, [ADDRESS, ADDRESS, "", None, other, other])
    case = browser.Case("safari", "com.apple.Safari", 4242, True)
    page = browser.Page(case, b"k" * 32)
    for _ in range(6):
        page.tick()
    page.heard("AXTitleChanged", 1)
    assert page.states["AXDocument.url"] == 4 and page.states["AXDocument.blank"] == 1
    assert page.states["AXDocument.unreadable"] == 1 and page.states["AXURL.url"] == 6
    assert len(page.changes_ns) == 1 and len(page.blank_ms) == 1     # one change of page, one stretch with none
    rows = Rows()
    browser._rows(rows, case, page, asked=["AXTitleChanged"])
    written = json.dumps(rows.found)
    assert not any(part in written for part in ("bank", "mail.example", "inbox", "12345", "Bank of Example"))
    private = rows.of("browser_private")[0]
    assert private["private"] is True and private["marks"]["AXTitle.private"] is True and private["outcome"] == "ok"
    heard = {row["case"]["notification"]: row["outcome"] for row in rows.of("browser_notify")}
    assert heard["AXTitleChanged"] == "ok" and heard["AXLoadComplete"] == "not_offered"
    verdict = browser.private_verdict(rows.found + [{"what": "browser_private", "scenario": "safari", "private": False,
                                                    "marks": {name: False for name in private["marks"]}}])
    assert verdict["safari"]["detectable"] is True and verdict["safari"]["telling_marks"] == ["AXTitle.private"]


def test_a_focus_change_is_seen_once_and_a_focus_notification_reads_the_mask(monkeypatch):
    focused = iter(["field-a", "field-a", "field-b", "field-b"])
    monkeypatch.setattr(axread, "application", lambda pid: "app")
    monkeypatch.setattr(axread, "value", lambda element, name: (next(focused, "field-b"), 0.3, 0))
    monkeypatch.setattr(axread, "same", lambda one, other: one == other)
    monkeypatch.setattr(axread, "text", lambda element, name: {"AXRole": "AXTextField",
                                                               "AXSubrole": "AXSecureTextField"}[name])
    heard = ax.Heard(ax.Case("com.apple.Terminal", 77))
    for _ in range(4):
        heard.tick()
    assert len(heard.seen_ns) == 1                                   # the first asking is not a change
    heard.heard("AXValueChanged", 5)
    assert heard.mask_ms == [] and heard.secrets == 0               # not a focus notification: nothing is read
    heard.heard("AXFocusedUIElementChanged", 9)
    assert len(heard.mask_ms) == 1 and heard.secrets == 1 and heard.roles == {"AXTextField/AXSecureTextField": 1}


# ------------------------------------------------------------------ the probes that take no picture, and set nothing
def _tree(name: str) -> ast.AST:
    return ast.parse((PHASE0 / name).read_text())


def _imported(tree: ast.AST) -> set:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(f"{node.module or ''}.{alias.name}".strip(".") for alias in node.names)
    return names


@pytest.mark.parametrize("name", NO_PICTURE)
def test_a_probe_that_takes_no_picture_names_no_capture_code(name):
    capture = re.compile(r"level\d|testwindow|coords|layouts|ocr|vision|capture|ScreenCaptureKit|CoreImage|IOSurface")
    assert not [found for found in _imported(_tree(name)) if capture.search(found)]
    attributes = {node.attr for node in ast.walk(_tree(name)) if isinstance(node, ast.Attribute)}
    assert not {found for found in attributes if "CreateImage" in found or "Screenshot" in found}


def test_no_probe_sets_presses_or_starts_anything_through_accessibility():
    """Reads only: ``AXManualAccessibility`` cannot be set where nothing is ever set."""
    forbidden = re.compile(r"SetAttributeValue|PerformAction|launchApplication|openApplication|CGEventPost")
    for path in sorted(PHASE0.glob("*.py")):
        calls = {node.attr for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, ast.Attribute)}
        assert not [name for name in calls if forbidden.search(name)], path.name
        assert "subprocess" not in _imported(ast.parse(path.read_text())), path.name


# ------------------------------------------------------------------ the policy, and the command
def test_every_probe_plans_from_the_policy_alone():
    from scripts.benchmarks.sight.phase0 import coords, layouts, ocr

    args = SimpleNamespace(app=None, theme=None, private_window=None)
    themes, scales = settings.names("window", "themes"), settings.numbers("read", "scales")
    apps = settings.get("phase0", "ocr", "apps")
    assert len(ocr.plan(args)) == sum(len(app["sizes_pt"]) for app in apps.values()) * len(themes) * len(scales)
    assert {case.app for case in ocr.plan(SimpleNamespace(app=["finder"]))} == {"finder"}
    planned = layouts.plan(args)
    assert len(planned) == len(settings.get("phase0", "layouts", "layouts")) * len(settings.get("phase0", "layouts", "scenes"))
    assert {case.spec["via"] for case in planned} == {layouts.PRODUCTION, layouts.PROBE}
    assert len(coords.plan(args)) == (len(settings.names("phase0", "coords", "scenes"))
                                      * len(settings.numbers("phase0", "coords", "ring_scales")))
    assert set(settings.names("phase0", "ax", "mask_on")) <= set(settings.names("phase0", "ax", "notifications"))


def test_a_value_the_policy_does_not_declare_is_a_refusal_that_names_it(monkeypatch):
    from scripts.benchmarks.sight.phase0 import layouts

    real = settings.section()
    cut = {**real, "phase0": {**real["phase0"], "layouts": {k: v for k, v in real["phase0"]["layouts"].items() if k != "bars"}}}
    monkeypatch.setattr(settings, "section", lambda: cut)
    case = layouts.Case("ring_points", {"via": "production"}, "still", "static", "dark")
    with pytest.raises(Refused, match=r"sight_bench\.phase0\.layouts\.bars is not declared"):
        layouts._judged(case, {"cpu_ms_per_s.capture": 5.0})


def test_a_layout_is_held_against_its_own_kinds_bar():
    from scripts.benchmarks.sight.phase0 import layouts, ocr

    bars = settings.get("phase0", "layouts", "bars")
    still = layouts.Case("ring_points", {"via": "production"}, "still", "static", "dark")
    found = layouts._judged(still, {"cpu_ms_per_s.capture": bars["still_cpu_pct"] * 10, "footprint_mb.capture": bars["footprint_mb"] + 1})
    assert found["cpu_pct.capture"] == bars["still_cpu_pct"] and found["bar_cpu"] == "within" and found["bar_footprint"] == "over"
    assert layouts._judged(still, {"cost.capture": "unreadable"}) == {}        # not read: nothing is claimed
    limit = settings.get("phase0", "ocr", "bars")["fast_p95_ms"]
    assert ocr._bar("fast", "crop", limit + 0.1) == {"bar_p95_ms": float(limit), "bar": "over"}
    assert ocr._bar("fast", "window", 1.0) == {}                               # no bar is set for a whole window


def test_the_helper_is_asked_only_for_what_the_harness_gives_it():
    from scripts.benchmarks.sight.phase0 import layouts

    window = SimpleNamespace(ready={"window_id": 31})
    case = layouts.Case("probe", {"via": "probe", "mode": "surface_crop", "scale": 1.0, "surface_scale": 2.0},
                        "video", "video", "dark")
    given = set(layouts._arguments(case, window)[0::2])
    asked = {f"--{name}" for name in re.findall(r'asked\.(?:text|number)\("([a-z_]+)"\)', layouts.SOURCE.read_text())}
    assert asked and asked <= given


def test_the_fixture_scene_sets_one_page_in_the_font_and_size_asked_the_same_for_a_seed():
    layout = scenes.Layout(960.0, 600.0, (11.0, 12.0, 13.0))
    asked = {"seconds": 2, "font": "Menlo-Regular", "size_pt": 12, "lines": "code"}
    steps = scenes.build("fixture", layout, asked, 7)
    assert len(steps) == 1 and {(item.font, item.size_pt) for item in steps[0].items} == {("Menlo-Regular", 12.0)}
    assert steps == scenes.build("fixture", layout, asked, 7) and steps != scenes.build("fixture", layout, asked, 8)
    assert len(steps[0].items) == layout.lines(12.0)
    names = scenes.build("fixture", layout, {**asked, "font": "ui", "lines": "names"}, 7)[0].items
    assert all(item.text.startswith("Report ") for item in names)
    with pytest.raises(Refused, match="missing or malformed"):
        scenes.build("fixture", layout, {"seconds": 2, "font": "ui", "size_pt": 12, "lines": "poems"}, 7)


def test_the_command_takes_a_probe_and_refuses_before_anything_starts(monkeypatch, capsys):
    args = cli._arguments(["phase0", "browser", "--condition", "quiet", "--private-window", "yes", "--app", "safari"])
    assert (args.command, args.probe, args.private_window, args.app) == ("phase0", "browser", "yes", ["safari"])
    started = []
    args = cli._arguments(["phase0", "ax", "--condition", "while-cooking"])
    code = phase0_run.main(args, lambda *a: started.append(a) or 0, lambda *a: {}, cli.EXIT_REFUSED)
    assert code == cli.EXIT_REFUSED and started == [] and "--condition is one of" in capsys.readouterr().err
    assert set(phase0_run.PROBES) == {path.stem for path in PHASE0.glob("*.py")
                                      if "def run_cases" in path.read_text()}


def test_the_recogniser_says_where_each_line_is_top_line_first():
    """The probes' own reading: lines in order, each with its bottom-left unit box. Drawn in memory:
    no screen is captured."""
    np = pytest.importorskip("numpy")
    from backend.vision import ocr_adapter
    if not ocr_adapter._load_vision_framework():
        pytest.skip("the Vision framework is not on this machine")
    from PIL import Image, ImageDraw, ImageFont

    from scripts.benchmarks.sight.phase0 import vision
    image = Image.new("RGB", (640, 200), "white")
    font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 40)
    ImageDraw.Draw(image).text((20, 20), "Build step 7 ready", fill="black", font=font)
    ImageDraw.Draw(image).text((20, 120), "Second line here", fill="black", font=font)
    rgb = np.asarray(image)
    bgra = np.dstack([rgb[:, :, ::-1], np.full(rgb.shape[:2], 255, dtype=np.uint8)])
    lines, took = vision.read(vision.request("accurate"), bgra)
    assert vision.said(lines) == "Build step 7 ready Second line here" and took > 0
    capture = geometry.Capture((0.0, 0.0), (640.0, 200.0), (640, 200), (640, 200))
    top, second = (geometry.unit_to_ring(capture, line.box) for line in lines)
    assert top[1] < second[1] and 0 <= top[1] < 100 <= second[1] < 200        # the unit box turned the right way up
    assert vision.nearest(10.0, {"cpu": 40.0, "gpu": 12.0}, 0.15) == "gpu" and vision.nearest(10.0, {}, 0.15) == ""
    assert vision.nearest(38.0, {"cpu": 38.3, "gpu": 39.5, "neural_engine": 38.0}, 0.15) == vision.INDISTINCT
    assert vision.nearest(10.0, {"cpu": 13.4, "gpu": 12.0}, 0.15) == vision.INDISTINCT      # 1.4 apart: not over 1.5
    assert vision.nearest(10.0, {"cpu": 13.6, "gpu": 12.0}, 0.15) == "gpu" and vision.nearest(10.0, {"cpu": 99.0}, 0.15) == "cpu"


# ------------------------------------------------------------------ the edges of the arithmetic
def test_a_boxs_corners_and_the_box_around_several_are_where_they_are():
    assert geometry.corners((10.0, 20.0, 30.0, 40.0)) == {
        "top_left": (10.0, 20.0), "top_right": (40.0, 20.0), "bottom_left": (10.0, 60.0), "bottom_right": (40.0, 60.0)}
    assert geometry.union([(10.0, 20.0, 30.0, 40.0), (50.0, 5.0, 10.0, 10.0)]) == (10.0, 5.0, 50.0, 55.0)
    assert geometry.union([]) is None


def test_a_box_that_only_partly_overlaps_covers_only_that_part_in_each_direction():
    truth = (100.0, 100.0, 100.0, 100.0)
    assert geometry.covered(truth, [(150.0, 150.0, 100.0, 100.0)]) == 0.25      # down and to the right
    assert geometry.covered(truth, [(50.0, 50.0, 100.0, 100.0)]) == 0.25        # up and to the left
    assert geometry.covered((5.0, 5.0, 0.0, 0.0), [(0.0, 0.0, 10.0, 10.0)]) == 0.0     # nothing to cover
    assert geometry.beyond([(0.0, 590.0, 10.0, 30.0)], (960.0, 600.0)) == 20.0  # past the bottom only
    assert geometry.beyond([(0.0, -4.0, 10.0, 10.0)], (960.0, 600.0)) == 4.0    # past the top only


def test_when_several_factors_agree_equally_the_one_that_changes_nothing_is_named():
    found = geometry.agreeing_factor((0.0, 0.0, 10.0, 10.0), [(0.0, 0.0, 100.0, 100.0)], (960.0, 600.0), [0.5, 1.0, 2.0])
    assert found == {"factor": 1.0, "covered": 1.0, "beyond_px": 0.0}


def test_the_edges_of_a_quantile_and_of_a_pairing():
    assert textscore.quantile([1.0, 2.0], 1.5) == 2.0                           # never past the largest
    ms = 1_000_000
    assert axfacts.lags_ms([200 * ms], [150 * ms, 198 * ms], within_ns=60 * ms) == ([-2.0], 0)   # the nearest, not the first
    assert axfacts.lags_ms([100 * ms], [150 * ms], within_ns=50 * ms) == ([50.0], 0)             # exactly within counts
    assert axfacts.lags_ms([100 * ms], [151 * ms], within_ns=50 * ms) == ([], 1)
