"""JARVIS's title: centred, in colour, and moving.

The user (2026-11-16): "i also want the JARVIS title to be centered ... while
also adding animation to it as well that can change colors".
"""
from __future__ import annotations

import os
import time

import pytest

from backend.core import console_view as cv
from backend.core import title_art as ta
from backend.core.boot_timeline import BootTimeline
from backend.core.supervisor import elite_dashboard as ed


def _render(renderable, width: int = 160) -> str:
    import io
    from rich.console import Console
    out = io.StringIO()
    Console(file=out, width=width, force_terminal=True, color_system="truecolor").print(renderable)
    return out.getvalue()


def _plain(text: str) -> str:
    import re
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


# -- the colours ---------------------------------------------------------------------------
def test_the_wave_is_a_closed_ring_that_travels_with_time():
    colours = ta.palette()
    assert ta.colour_at(0.0) == colours[0] and ta.colour_at(1.0) == colours[0]          # no seam where it comes round
    assert ta.colour_at(1 / len(colours)) == colours[1]
    between = ta.colour_at(0.5 / len(colours))
    assert between not in colours and all(min(a, b) <= c <= max(a, b)
                                          for a, b, c in zip(colours[0], colours[1], between))
    # A point changes colour as the phase grows; the wave moves left to right.
    assert ta.colour_at(0.25, 0.0) != ta.colour_at(0.25, 0.3)
    assert ta.colour_at(0.25 + 0.1, 0.1) == ta.colour_at(0.25, 0.0)


def test_the_pace_and_the_palette_are_the_users_and_it_can_be_still(monkeypatch):
    clock = [0.0]
    monkeypatch.setenv("JARVIS_TITLE_ANIMATION_PERIOD_S", "4")
    assert ta.phase_now(lambda: clock[0]) == 0.0
    clock[0] = 1.0
    assert ta.phase_now(lambda: clock[0]) == pytest.approx(0.25)
    clock[0] = 5.0
    assert ta.phase_now(lambda: clock[0]) == pytest.approx(0.25)                         # it comes round
    monkeypatch.setenv("JARVIS_TITLE_ANIMATION", "false")
    assert ta.phase_now(lambda: clock[0]) == 0.0 and not ta.animated()
    monkeypatch.setenv("JARVIS_TITLE_PALETTE", "#ff0000, 00ff00")
    assert ta.palette() == ((255, 0, 0), (0, 255, 0))
    monkeypatch.setenv("JARVIS_TITLE_PALETTE", "red,green")                               # not hex: the default stands
    assert ta.palette() == ta._DEFAULT_PALETTE
    monkeypatch.setenv("JARVIS_TITLE_PALETTE", "#123456")
    assert ta.colour_at(0.7, 0.4) == (0x12, 0x34, 0x56)                                   # one colour: no wave


def test_a_row_is_painted_cell_by_cell_in_colours_every_terminal_draws():
    row = "██  ██"
    painted = ta.paint(row, 6)
    assert _plain(painted) == row and painted.endswith("\033[0m")
    assert "38;5;" in painted and "38;2;" not in painted          # 256 colours: Terminal.app misreads 24-bit
    assert ta.paint("      ", 6) == "      "                      # nothing to colour: nothing sent
    assert ta.ansi256((0, 0, 0)) == 16 and ta.ansi256((255, 255, 255)) == 231 and ta.ansi256((0, 229, 255)) == 45
    wide = ta.paint("█" * 40, 40)
    assert len(set(__import__("re").findall(r"38;5;(\d+)m", wide))) > 3    # a gradient, not one colour


# -- the still title, in the opening box --------------------------------------------------
def test_the_opening_boxs_mark_is_in_the_titles_colours_and_still_a_closed_box():
    text = "⚡ JARVIS  ·  Unified System Kernel v9 ⚡\n\n🔑 keys: v view"
    coloured = cv._boxed(text, "masthead", columns=120).splitlines()[1:]
    mark_rows = coloured[1:1 + len(cv.MARK)]
    assert all("38;5;" in row for row in mark_rows)
    assert [_plain(row).strip()[2:-2].strip() for row in mark_rows] == [m.strip() for m in cv.MARK]
    plain = [_plain(row) for row in coloured]
    assert all(cv._cells(row) == cv._cells(plain[0]) for row in plain)                    # colour changes no width
    assert "38;5;" not in cv._boxed(text, "masthead", color=False, columns=120)


# -- the moving title, in the status region -----------------------------------------------
def _booting(tmp_path) -> ed.DashboardState:
    tl = BootTimeline(origin=time.time() - 5, store=tmp_path / "t.json")
    tl.phase_started("backend", tl._origin + 1)
    return ed.DashboardState(timeline=tl)


def _sized(monkeypatch, columns: int, lines: int) -> None:
    from backend.core import session_log
    monkeypatch.setattr(session_log, "terminal_size", lambda: os.terminal_size((columns, lines)))


def test_while_booting_the_mark_is_large_centred_and_moving(tmp_path, monkeypatch):
    _sized(monkeypatch, 160, 50)
    state = _booting(tmp_path)
    monkeypatch.setattr(ta, "phase_now", lambda clock=None: 0.0)
    first = _render(ed._build_status_region(state))
    rows = [_plain(row) for row in first.splitlines()]
    for mark_row in cv.MARK:
        row = next(r for r in rows if mark_row.strip() in r)
        left, right = len(row) - len(row.lstrip()), 160 - len(row.rstrip())
        assert left > 20 and abs((left - (len(mark_row) - len(mark_row.lstrip()))) - right) <= len(mark_row)
    assert "🚀 Booting" in "\n".join(rows)
    monkeypatch.setattr(ta, "phase_now", lambda clock=None: 0.4)
    later = _render(ed._build_status_region(state))

    def mark_rows(frame: str):
        return [row for row in frame.splitlines() if any(m.strip() in _plain(row) for m in cv.MARK)]
    assert [_plain(r) for r in mark_rows(later)] == [_plain(r) for r in mark_rows(first)]  # the same mark...
    assert mark_rows(later) != mark_rows(first) and len(mark_rows(first)) == len(cv.MARK)  # ...in other colours


def test_once_online_or_with_no_room_the_title_is_one_moving_line(tmp_path, monkeypatch):
    state = _booting(tmp_path)
    one_line = "J A R V I S"
    _sized(monkeypatch, 160, 20)                                                          # a short window
    short = _plain(_render(ed._build_status_region(state)))
    assert one_line in short and cv.MARK[0].strip() not in short
    _sized(monkeypatch, 30, 50)                                                           # a narrow one
    assert cv.MARK[0].strip() not in _plain(_render(ed._build_status_region(state), width=30))
    _sized(monkeypatch, 0, 0)                                                             # a size nobody could read
    assert one_line in _plain(_render(ed._build_status_region(state)))
    _sized(monkeypatch, 160, 50)
    state.timeline.phase_ended("backend", state.timeline._origin + 3)
    state.timeline.completed(state.timeline._origin + 4)
    online = _render(ed._build_status_region(state))
    assert one_line in _plain(online) and cv.MARK[0].strip() not in _plain(online)
    title_row = next(row for row in online.splitlines() if "J" in _plain(row) and "V" in _plain(row))
    centre = _plain(title_row).index("J A R V I S") + len(one_line) / 2
    assert abs(centre - 80) <= 2                                                          # centred on the terminal
    assert len(set(__import__("re").findall(r"38;5;(\d+)m", title_row))) > 2                # letters in different colours


def test_a_still_title_does_not_move(tmp_path, monkeypatch):
    _sized(monkeypatch, 160, 50)
    monkeypatch.setenv("JARVIS_TITLE_ANIMATION", "false")
    state = _booting(tmp_path)
    clock = [10.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    first = _render(ed._title_rows(5, True)[0])
    clock[0] = 13.7
    assert _render(ed._title_rows(5, True)[0]) == first
