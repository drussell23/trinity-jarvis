"""One key for what used to be typed, connected to the first-person layout.

Ctrl+E opens the newest summary the cockpit showed (again: the one before);
the op selector's Enter moves the transcript's focus to that op and Esc hands
it back -- each through the verb a typed command uses (`/expand`, `/follow`),
so a key is never a second path.
"""
from __future__ import annotations

import inspect

import pytest

from backend.core.ouroboros.battle_test import expand_cursor as ec


@pytest.fixture(autouse=True)
def _fresh():
    ec.reset_for_tests()
    yield
    ec.reset_for_tests()


def test_the_cursor_learns_refs_as_they_are_shown_and_walks_back():
    c = ec.ExpandCursor()
    c.note("[dim]  ⎿  Read 404 lines · /expand t-1[/dim]")
    c.note("● Done. x.py is verified · 2 steps · /expand o-3")
    c.note("no ref here")
    assert [c.step(), c.step(), c.step()] == ["o-3", "t-1", "t-1"]
    c.note("  ⎿  Found 6 matches · /expand t-9")           # a new ref: back to the newest
    assert c.step() == "t-9"


def test_a_ref_shown_again_moves_to_the_front_once():
    c = ec.ExpandCursor()
    for line in ("/expand t-1", "/expand t-2", "/expand t-1"):
        c.note(line)
    assert len(c) == 2 and c.step() == "t-1"


def test_unknown_prefixes_are_not_refs():
    c = ec.ExpandCursor()
    c.note("/expand zz-4 and /expand t-")
    assert c.step() == ""


def test_the_cursor_is_bounded(monkeypatch):
    monkeypatch.setenv(ec.MEMORY_ENV, "8")
    c = ec.ExpandCursor()
    for i in range(20):
        c.note(f"/expand t-{i}")
    assert len(c) == 8


def test_every_transcript_line_feeds_the_cursor():
    from backend.core.ouroboros.cli import ov
    src = inspect.getsource(ov._render_markup_frame)
    assert "get_expand_cursor().note(safe)" in src


def test_ctrl_e_sends_the_typed_verb_and_only_on_an_empty_prompt():
    from backend.core.ouroboros.cli import ov
    src = inspect.getsource(ov)
    body = src.split("def _expand_latest(event: Any) -> None:", 1)[1][:1600]
    assert 'client.send_input(f"/expand {ref}")' in body
    assert '"transcript:expandLatest", ("ctrl+e",)' in body
    assert "filter=Condition(lambda: not _buffer_text())" in body


def test_the_selector_steers_the_transcript_through_follow():
    from backend.core.ouroboros.cli import ov
    src = inspect.getsource(ov)
    assert 'client.send_input(f"/follow {lane}")' in src
    assert 'client.send_input("/follow auto")' in src
    assert "/lens" not in src                     # not a verb; /follow is


def test_follow_reaches_the_claude_transports_focus():
    """`/follow` is SerpentREPL's verb; it must steer the DEFAULT renderer's
    focus (ui/op_focus), not only the legacy SerpentFlow lens."""
    from backend.core.ouroboros.battle_test.serpent_flow import SerpentFlow
    from backend.core.ouroboros.ui import op_focus
    focus = op_focus.OpFocus(is_operators=lambda _op: False, mode=op_focus.AUTO)
    op_focus.set_active(focus)
    focus.open("op-01aaa")
    focus.open("op-01bbb")
    flow = SerpentFlow(session_id="t", branch_name="b")
    assert flow.set_lens("op-01bbb") == "following op-01bbb"
    assert focus.current() == "op-01bbb"
    flow.set_lens("auto")
    assert focus.current() == "op-01aaa"
