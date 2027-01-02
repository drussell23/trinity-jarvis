"""The view-model cockpit on the full-screen surface: the model draws the rows
around the input (spec section 5), where the split-plane toolbar draws them all
below it."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.battle_test import bipartite_layout as bl
from backend.core.ouroboros.cli import ov
from backend.core.ouroboros.ui import cockpit_mode, cockpit_screen
from backend.core.ouroboros.ui.cockpit_render import live_parts, render_live
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, HintFacts, Pulse, Snake, fold, with_status

GOLDEN = Path(__file__).parent / "golden" / "cockpit_session.jsonl"


def session():
    events = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
    vm = fold(CockpitViewModel(repo_root="/repo/jarvis", home="/home/example"), events)
    return with_status(vm, mode="explore", resting_mode="safe_auto", pulse=Pulse(load=1.0), snake=Snake(head=10, prey=20))


def screen_of(vm=None, rows=40):
    screen = cockpit_screen.Screen(lambda line: None, lambda: 100, rows=lambda: rows, clock=lambda: 1100.0)
    if vm is not None:
        screen.show(vm)
    return screen


def cockpit(screen, **facts):
    known = dict(cockpit_screen=screen, _heartbeat_arrived=1.0, _heartbeat_age=lambda: 0.1, _terminal_size=lambda: (100, 40),
                 _status_rows=lambda: ["  as last reported"], _flash_line=lambda: None, acoustic_badge=lambda: "",
                 shield=SimpleNamespace(badge=lambda: ""), advisor=None)
    return SimpleNamespace(**{**known, **facts})


def words(rows):
    return [re.sub(r"\x1b\[[0-9;]*m", "", str(row)) for row in rows]


# -- the parts ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rows", [None, 12, 40])
def test_the_parts_are_the_live_region(rows):
    above, own, below = live_parts(session(), 100, rows=rows, now=1100.0)
    assert above + own + below == render_live(session(), 100, rows=rows, now=1100.0)
    assert above + below == render_live(session(), 100, rows=rows, now=1100.0, prompt=False)
    assert own[0][0][0] == "prompt" and below and above


def test_the_region_keeps_to_its_share_with_the_frame_counted_in():
    vm = session()
    least = len(render_live(vm, 100, rows=0, now=1100.0))                   # the frame alone: never cut
    for rows in range(1, 60):
        assert sum(map(len, live_parts(vm, 100, rows=rows, now=1100.0))) <= max(least, int(rows * vm.max_live_ratio))


@pytest.mark.parametrize("rows", [12, 40])
def test_a_screen_splits_its_region_around_the_prompt(rows):
    assert screen_of().around_prompt() is None
    screen = screen_of(session(), rows)
    above, below = screen.around_prompt()
    assert above + below == screen.toolbar().split("\n")
    assert "[rule]" in above[-1] and "explore" in below[0]


def test_the_split_draws_this_terminals_own_facts():
    screen = cockpit_screen.Screen(lambda line: None, lambda: 100, clock=lambda: 1100.0,
                                   local=lambda vm: dataclasses.replace(vm, mode="mine"))
    screen.show(session())
    assert "mine" in screen.around_prompt()[1][0]


# -- the rows ov gives the layout ------------------------------------------------------------------------


def test_the_model_draws_above_and_below():
    v2 = ov._v2_rows(cockpit(screen_of(session())), None)
    above, below = words(v2.above()), words(v2.below())
    assert any("cache the Calendar layout" in line for line in above) and "─" in above[-1] and "explore" in below[0]
    assert not any("[" in line and "]" in line and "rule" in line for line in above + below)     # no literal markup


def test_the_away_hint_is_on_the_full_screen():
    vm = with_status(session(), hints=HintFacts(away_landed=2, away_needs_you=1))
    assert "while you were away: 2 landed" in words(ov._v2_rows(cockpit(screen_of(vm)), None).below())[0]


@pytest.mark.parametrize("screen, facts", [
    (screen_of(), {"_heartbeat_arrived": 0.0, "_heartbeat_age": lambda: None}),
    (screen_of(session()), {"_heartbeat_age": lambda: None})], ids=["no model yet", "contact lost"])
def test_what_is_not_known_is_not_drawn_as_live(screen, facts):
    v2 = ov._v2_rows(cockpit(screen, **facts), None)
    assert words(v2.above()) == ["─" * 100] and v2.below() == ["  as last reported"]


def test_a_model_without_a_heartbeat_yet_is_drawn():
    ui = cockpit(screen_of(session()), _heartbeat_arrived=0.0, _heartbeat_age=lambda: None)
    assert any("cache the Calendar layout" in line for line in words(ov._v2_rows(ui, None).above()))


def test_what_only_this_terminal_knows_is_under_the_hint():
    ui = cockpit(screen_of(session()), _flash_line=lambda: "  copied", acoustic_badge=lambda: "mic: reverb",
                 shield=SimpleNamespace(badge=lambda: "1 pending"), advisor=SimpleNamespace(render=lambda: "slow link"))
    audio = {"latch": SimpleNamespace(is_open=True), "mode": SimpleNamespace(hint="space to stop")}
    quiet, noted = words(ov._v2_rows(cockpit(screen_of(session())), None).below()), words(ov._v2_rows(ui, audio).below())
    assert noted[:len(quiet)] == quiet and noted[len(quiet)] == "  copied" and len(noted) == len(quiet) + 2
    assert all(part in noted[-1] for part in ("mic open", "space to stop", "mic: reverb", "1 pending", "slow link"))


@pytest.mark.parametrize("audio", [None, {}, {"latch": None, "mode": None},
                                   {"latch": SimpleNamespace(is_open=False), "mode": SimpleNamespace(hint="space")}])
def test_a_closed_microphone_says_nothing(audio):
    ui = cockpit(screen_of(session()))
    assert ov._v2_rows(ui, audio).below() == ov._v2_rows(ui, None).below()


def test_a_fault_leaves_a_rule_and_the_input():
    v2 = ov._v2_rows(cockpit(SimpleNamespace(around_prompt=lambda: 1 / 0)), None)
    assert v2.above() == ["─" * 80] and v2.below() == []


def test_the_legacy_cockpit_has_none():
    assert ov._v2_rows(cockpit(None), None) is None


# -- the layout -----------------------------------------------------------------------------------------------


def placed(**given):
    known = dict(prompt="prompt", rule=lambda n: f"rule{n}", status_row="pulse", palette="list", completing=lambda: False,
                 live_above=None, live_below=None)
    return bl._around_prompt(**{**known, **given})


def test_the_model_replaces_the_pulse_and_the_top_rule(monkeypatch):
    monkeypatch.setattr(bl, "build_dynamic_rows", lambda rows: rows())
    assert placed(live_above=lambda: "above", live_below=lambda: "below") == ["above", "prompt", "rule1", "list", "below"]
    assert placed(live_above=lambda: "above", palette=None) == ["above", "prompt", "rule1", ()]
    monkeypatch.setattr(bl, "build_dynamic_rows", lambda rows: None)
    assert placed(live_above=lambda: "above") == ["rule0", "prompt", "rule1", "list"]


def test_without_a_model_the_rows_are_where_they_were(monkeypatch):
    monkeypatch.delenv("JARVIS_BIPARTITE_TOOLBAR_BELOW", raising=False)
    assert placed() == ["pulse", "rule0", "prompt", "rule1", "list"]
    assert placed(status_row=None, palette=None) == ["rule0", "prompt", "rule1"]
    monkeypatch.setenv("JARVIS_BIPARTITE_TOOLBAR_BELOW", "1")
    assert placed(palette=None) == ["rule0", "prompt", "rule1", "pulse"]


def test_a_pulse_beneath_steps_aside_for_the_command_list(monkeypatch):
    from prompt_toolkit.layout import Window
    monkeypatch.setenv("JARVIS_BIPARTITE_TOOLBAR_BELOW", "1")
    completing = [True]
    last = placed(status_row=Window(), completing=lambda: completing[0])[-1]
    assert not last.filter()
    completing[0] = False
    assert last.filter()


def drawn(**given):
    """The words of one real frame of the full-screen application."""
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.input import DummyInput
    from prompt_toolkit.output import DummyOutput

    class Terminal(DummyOutput):
        def get_size(self):
            return Size(rows=40, columns=100)

    async def once():                             # the input loads its history on a loop
        with create_app_session(input=DummyInput(), output=Terminal()):
            mux = bl.BipartiteLayout(width=100, height=30)
            app = bl.build_bipartite_application(mux, on_accept=lambda text: None, **given)
            app.renderer.render(app, app.layout)
            return app.renderer.last_rendered_screen
    frame = asyncio.run(once())
    return ["".join(frame.data_buffer[y][x].char for x in range(100)).rstrip() for y in range(40)]


def test_a_real_frame_has_the_model_around_the_input():
    v2 = ov._v2_rows(cockpit(screen_of(session())), None)
    lines = drawn(live_above=v2.above, live_below=v2.below)
    ops, hint = [next(n for n, line in enumerate(lines) if word in line) for word in ("cache the Calendar layout", "explore")]
    rules = [n for n, line in enumerate(lines) if line.count("─") > 50]
    assert ops < rules[0] < rules[1] < hint and len(rules) == 2       # tasks, snake rule, input, rule, hint
    assert lines[rules[0]] == words(v2.above())[-1].rstrip()


def test_the_repl_hands_the_rows_on(monkeypatch):
    given = {}

    async def ran():
        return None
    monkeypatch.setattr(bl, "build_bipartite_application",
                        lambda mux, **kwargs: given.update(kwargs) or SimpleNamespace(run_async=ran))
    above, below = (lambda: ["a"]), (lambda: ["b"])
    asyncio.run(bl.run_bipartite_repl(on_accept=lambda text: None, live_above=above, live_below=below))
    assert given["live_above"] is above and given["live_below"] is below


def loop_rows(monkeypatch, v2, scope="false"):
    """What the attach loop hands the layout."""
    given = {}

    async def repl(**kwargs):
        given.update(kwargs)
    monkeypatch.setattr(bl, "run_bipartite_repl", repl)
    from backend.core.ouroboros.ui import ptt_router
    monkeypatch.setattr(ptt_router, "resolve_ptt_mode", lambda: (ptt_router.PTTMode.TOGGLE, "", {}))    # no probe
    monkeypatch.setenv("JARVIS_AUDIO_SCOPE_ENABLED", scope)
    ui = ov.AttachUI()
    ui.cockpit_screen = screen_of(session()) if v2 else None
    client = SimpleNamespace(connected=True, send_input=lambda *a, **k: None)
    asyncio.run(ov._bipartite_attach_loop(client, None, ui))
    return given


@pytest.mark.parametrize("v2", [True, False])
def test_the_attach_loop_gives_one_set_of_rows(monkeypatch, v2):
    given = loop_rows(monkeypatch, v2)
    legacy = [given[name] is not None for name in ("toolbar", "agent_rows", "serpent_active", "status_rows")]
    model = [given[name] is not None for name in ("live_above", "live_below")]
    assert all(model) is v2 and any(model) is v2 and all(legacy) is not v2 and any(legacy) is not v2
    for name in ("search_rows", "pending_rows", "forensic_rows", "queue_rows", "panic_rows"):
        assert given[name] is not None                                # what waits on a person is drawn in both


def test_the_model_is_drawn_once_a_frame(monkeypatch):
    from prompt_toolkit.application import current
    asked, app = [], SimpleNamespace(render_counter=1)
    monkeypatch.setattr(current, "get_app_or_none", lambda: app)
    screen = SimpleNamespace(around_prompt=lambda: asked.append(1) or (["above"], [f"hint {len(asked)}"]))
    v2 = ov._v2_rows(cockpit(screen), None)
    assert [v2.above(), v2.below(), v2.below()] == [["above"], ["hint 1"], ["hint 1"]]
    app.render_counter = 2
    assert v2.below() == ["hint 2"]


@pytest.mark.parametrize("v2", [True, False])
def test_the_scope_is_drawn_once(monkeypatch, v2):
    """In v2 the model's frame draws it, so the header does not."""
    from backend.core.ouroboros.ui import audio_pump, crest_animator
    drew = []
    monkeypatch.setattr(ov, "_scope_markup", lambda view, width: drew.append(width) or "wave")
    monkeypatch.setattr(crest_animator, "render_cockpit_header",
                        lambda mini, lines, width, **kwargs: kwargs["right_gutter"]() or "")
    monkeypatch.setattr(audio_pump, "AudioLevelPump", lambda **kwargs: SimpleNamespace(
        scope=SimpleNamespace(width=20), publish_mic_state=lambda *a, **k: None))
    async def quiet(*args):
        return None
    monkeypatch.setattr(ov, "_keep_rms_stream", quiet)                      # never this Mac's own stream
    given = loop_rows(monkeypatch, v2, scope="true")
    assert given["header"]() == ("" if v2 else "wave") and bool(drew) is not v2
