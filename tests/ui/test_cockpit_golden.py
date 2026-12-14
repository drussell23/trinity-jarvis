"""Golden screens: a recorded session rendered at 60, 80, 120 and 200
columns (cockpit spec §12 golden tests, slice 2), and the one-source facts
behind fixes 1-3.

To rewrite the golden files after a deliberate change to the grid, run with
``JARVIS_COCKPIT_GOLDEN_WRITE=1`` and read the diff before committing it.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from backend.core.ouroboros.governance.cost_governor import CostGovernor, CostGovernorConfig
from backend.core.ouroboros.ui import cockpit_sources
from backend.core.ouroboros.ui.cockpit_render import (
    BLOCK_GLYPH, cells, plain, render, render_live, render_transcript,
)
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, Spend, echo, fold, with_status

HERE = Path(__file__).parent / "golden"
NOW = 1072.0
SPEND = Spend(total_usd=0.031, by_op={"op-0082": 0.014, "op-0083": 0.003, "op-0085": 0.014})
WIDTHS = (60, 80, 120, 200)
ROOT, HOME = "/repo/jarvis", "/home/example"
_MODES = ("promote", "safe_auto", "notify_apply", "approval_required", "explore", "watch",
          "plan", "analyze", "apply", "auto")


def _events():
    return [json.loads(line) for line in (HERE / "cockpit_session.jsonl").read_text().splitlines() if line]


def _session():
    vm = fold(CockpitViewModel(repo_root=ROOT, home=HOME), _events())
    vm = echo(vm, "why did o-83 fail? the log is /repo/jarvis/.jarvis/logs/o-83.log")
    return with_status(vm, mode="explore", resting_mode="safe_auto", backlog=4, spend=SPEND,
                       tokens={"op-0082": 8400})


def _screen(width, rows=None, **status):
    return [plain(line) for line in render(with_status(_session(), **status), width, rows=rows, now=NOW)]


def _transcript(width):
    return [plain(line) for line in render_transcript(_session(), width)]


def _live(width, **status):
    return [plain(line) for line in render_live(with_status(_session(), **status), width, now=NOW)]


_VARIANTS = {"": {}, "_expanded": {"expanded": True}, "_rows24": {"rows": 24}}


@pytest.mark.parametrize("variant", sorted(_VARIANTS))
@pytest.mark.parametrize("width", WIDTHS)
def test_the_session_matches_its_golden_screen(width, variant):
    options = dict(_VARIANTS[variant])
    rows = options.pop("rows", None)
    got = "\n".join(_screen(width, rows=rows, **options)) + "\n"
    path = HERE / f"cockpit_session_{width}{variant}.txt"
    if os.environ.get("JARVIS_COCKPIT_GOLDEN_WRITE") == "1":
        path.write_text(got, encoding="utf-8")
    assert got == path.read_text(encoding="utf-8")


@pytest.mark.parametrize("width", WIDTHS)
def test_every_line_holds_to_the_grid(width):
    screen = _screen(width)
    # Text columns: 2 (a block's text), 5 (a result under ⎿), 7 (a Task's
    # argument wrapped inside its parentheses).
    for row in _transcript(width) + _live(width)[:-5]:
        assert cells(row) <= width
        if row.startswith(BLOCK_GLYPH):
            assert row[1] == " " and row[2] != " "
        elif row.startswith("  ⎿  "):
            assert row[5] != " "
        elif row and not row.startswith(("> ", "✻ ")):
            assert len(row) - len(row.lstrip(" ")) in (2, 5, 7), row
    assert not re.search(r"\b\d{1,2}:\d{2}(:\d{2})?\b", "\n".join(screen))
    assert not any("[" in row for row in screen)


@pytest.mark.parametrize("width", WIDTHS)
def test_no_path_under_the_repo_or_home_is_shown_absolute(width):
    text = "\n".join(_screen(width))
    assert ROOT not in text and HOME not in text


@pytest.mark.parametrize("width", WIDTHS)
def test_input_is_echoed_exactly_once(width):
    assert sum(row.startswith("> why did o-83") for row in _screen(width)) == 1


@pytest.mark.parametrize("width", WIDTHS)
def test_one_mode_name_once(width):
    """Fix 1: the screen names one mode, once, from one vocabulary."""
    words = re.findall(r"[a-z_]+", "\n".join(_screen(width)))
    named = [w for w in words if w in _MODES]
    assert named == ["explore"]
    assert "mode:" not in "\n".join(_screen(width))


@pytest.mark.parametrize("width", WIDTHS)
def test_the_live_region_is_two_rules_with_the_snake_on_top(width):
    top, prompt, bottom, hint = _screen(width)[-4:]
    assert _screen(width)[-5].startswith("✻ ")
    assert cells(top) == width and "◉" in top and set(top) <= {"─", "◉", "●", "+"}
    assert prompt == "> " and bottom == "─" * width
    assert hint.startswith("  explore · shift+tab to cycle")


@pytest.mark.parametrize("width", WIDTHS)
def test_a_running_op_is_never_counted_as_none(width):
    """Fix 3: o-82 and o-84 are running; o-83 failed."""
    vm = _session()
    assert [op.ref for op in vm.live_ops] == ["o-82", "o-84"]
    hint = _screen(width)[-1]
    assert "0 ops" not in hint
    assert re.search(r"  2 ops( · 4 in backlog)?$", hint)
    if width >= 120:
        assert hint.endswith("2 ops · 4 in backlog")


# -- fix 2: one spend source, finished ops included --------------------------


def _governor():
    return CostGovernor(CostGovernorConfig(enabled=True))


def test_spend_equals_the_governor_while_ops_are_open():
    gov = _governor()
    tally = cockpit_sources.SpendTally(gov)
    gov.start("op-1", "standard", "simple")
    gov.charge("op-1", 0.10, "claude", "GENERATE")
    gov.start("op-2", "standard", "simple")
    gov.charge("op-2", 0.15, "claude", "PLAN")
    spend = tally.spend()
    assert spend.total_usd == pytest.approx(gov.session_total_cumulative_usd()) == pytest.approx(0.25)
    assert spend.by_op == pytest.approx({"op-1": 0.10, "op-2": 0.15})


def test_spend_keeps_what_a_finished_op_spent():
    """The governor forgets a finished op; the cockpit must not."""
    gov = _governor()
    tally = cockpit_sources.SpendTally(gov)
    assert tally.attach()
    try:
        gov.start("op-1", "standard", "simple")
        gov.charge("op-1", 0.25, "claude", "GENERATE")
        gov.finish("op-1")
        assert gov.session_total_cumulative_usd() == 0.0
        assert tally.spend().total_usd == pytest.approx(0.25)
    finally:
        tally.detach()


def test_an_op_finishing_between_the_reads_is_counted_once():
    gov = _governor()
    tally = cockpit_sources.SpendTally(gov)
    gov.start("op-1", "standard", "simple")
    gov.charge("op-1", 0.25, "claude", "GENERATE")
    tally.on_finished("op-1", {"cumulative_usd": 0.25})
    assert tally.spend().total_usd == pytest.approx(0.25)


def test_a_detached_tally_hears_no_more_finishes():
    gov = _governor()
    tally = cockpit_sources.SpendTally(gov)
    tally.attach()
    tally.detach()
    gov.start("op-1", "standard", "simple")
    gov.charge("op-1", 0.25, "claude")
    gov.finish("op-1")
    assert tally.spend().total_usd == 0.0


def test_a_broken_governor_or_summary_reads_as_unknown_never_raises():
    assert cockpit_sources.SpendTally(object()).spend() is None
    tally = cockpit_sources.SpendTally(_governor())
    tally.on_finished("op-1", None)  # type: ignore[arg-type]
    tally.on_finished("op-2", {"cumulative_usd": "nan?"})
    tally.on_finished("op-3", {"cumulative_usd": -1})
    assert tally.spend().by_op == {"op-2": 0.0, "op-3": 0.0}


# -- fix 1: one mode source --------------------------------------------------


def test_the_mode_is_the_ladders_effective_rung(monkeypatch):
    from backend.core.ouroboros.governance import proactive_mode
    proactive_mode.reset_controller()
    try:
        controller = proactive_mode.get_controller()
        controller.request("cockpit-test", "explore")
        assert cockpit_sources.current_mode() == controller.effective().name == "explore"
        assert cockpit_sources.resting_mode() == proactive_mode.position(None).name
    finally:
        proactive_mode.reset_controller()


def test_an_unreadable_ladder_reads_as_unknown(monkeypatch):
    from backend.core.ouroboros.governance import proactive_mode

    def boom():
        raise RuntimeError("no ladder")

    monkeypatch.setattr(proactive_mode, "get_controller", boom)
    monkeypatch.setattr(proactive_mode, "position", lambda _n: boom())
    assert cockpit_sources.current_mode() is None and cockpit_sources.resting_mode() is None
