"""The cockpit says what it is in plain words, and states the rule it enforces.

Two faults from the live session of 2026-12-02:

* the pinned truth rows reached the operator as ``[dim]health unfunded — …``:
  they were composed as markup strings for a strip that draws a ``str``
  byte-identical (``bipartite_layout.dynamic_row_lines``);
* every hint still said "verbs or plain words both work" after #71222 made a
  command start with ``/`` (``battle_test.command_line``).
"""
from __future__ import annotations

import re
from typing import Any, List

import pytest

from backend.core.ouroboros.battle_test import bipartite_layout as bl
from backend.core.ouroboros.battle_test import command_line as cl
from backend.core.ouroboros.cli import ov
from backend.core.ouroboros.governance import conversation_orchestrator as co
from backend.core.ouroboros.ui import truth_header as th

HEALTH = {"state": "degraded", "badge": "degraded", "reason": "2/3 ops completed, 1 failed",
          "funding_issue": False, "attempted": 3, "completed": 2, "failed": 1, "provenance": "measured"}
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
#: A Rich tag as an operator would see it leak: `[dim]`, `[/dim]`, `[/]`, `[bold #e3b341]`.
_TAG = re.compile(r"\[/?(dim|bold|italic|underline|reverse|strike|blink|#[0-9a-f]{3,6}|[a-z_]+ ?[a-z_#0-9 ]*)?\]")


def drawn(rows: Any) -> List[str]:
    return [_ANSI.sub("", line) for line in bl.dynamic_row_lines(rows)]


def raw(rows: Any) -> List[str]:
    return bl.dynamic_row_lines(rows)


def told(truth: Any) -> Any:
    ui = ov.AttachUI()
    ui._invalidate = lambda: None                                          # type: ignore[method-assign]
    ui.on_truth(truth)
    return ui


# ------------------------------------------------------------------ the pinned rows
def test_the_pinned_account_is_drawn_as_words_in_a_muted_tone():
    ui = told({"health": HEALTH, "mode": "observe"})
    shown = drawn(ui._truth_rows())
    assert shown == [f"  {th.line(ui._truth)}"]
    assert not _TAG.search(shown[0])
    assert raw(ui._truth_rows())[0].startswith("\x1b[2m")                  # dim, as styling


@pytest.mark.parametrize("said", [
    "lane [bold]dw[/bold] failed",
    "[dim]already dim[/dim]",
    "step [1/3] of a[0]",
    "escaped \\[not markup]",
    "a lone [ and a lone ]",
    "[/]",
    "[link=https://x]click[/link]",
    "[red]",
])
def test_brackets_in_what_the_organism_said_are_shown_exactly(said):
    ui = told({"health": {**HEALTH, "reason": said}})
    row = drawn(ui._truth_rows())[0]
    assert said in row
    assert "\x1b[1m" not in raw(ui._truth_rows())[0]                     # nothing in it became bold


def test_a_lost_organism_keeps_its_account_marked_and_unstyled_by_tags(monkeypatch):
    ui = told({"health": HEALTH})
    ui._heartbeat_arrived = 12.0
    monkeypatch.setattr(ui, "_heartbeat_age", lambda: None)
    row = drawn(ui._truth_rows())[0]
    assert row.endswith(" (as last reported)") and not _TAG.search(row)


def test_the_silent_status_row_is_words_too(monkeypatch):
    """With contact lost, the durable status line is kept below the account --
    it went through the same `[dim]` string."""
    from backend.core.ouroboros.battle_test import status_line
    ui = told({"health": HEALTH})
    ui._heartbeat_arrived = 12.0
    monkeypatch.setattr(ui, "_heartbeat_age", lambda: None)
    monkeypatch.setattr(status_line, "payload_to_snapshot", lambda payload: object())
    monkeypatch.setattr(status_line, "render_durable", lambda snap, lost_for_s: "no contact 3m · landed [2]")
    rows = drawn(ui._status_rows())
    assert rows[-1] == "  no contact 3m · landed [2]"
    assert not any(_TAG.search(r) for r in rows)


def test_nothing_reported_draws_nothing():
    assert told(None)._truth_rows() == [] and told({})._status_rows() == []


# ------------------------------------------------------------------ the seam's constructor
def test_a_styled_row_is_words_with_a_style_never_a_tag():
    row = bl.styled_row("x [bold]y[/bold]", "dim")
    assert drawn([row]) == ["  x [bold]y[/bold]"]
    assert raw([row])[0].startswith("\x1b[2m")
    assert drawn([bl.styled_row("z", indent="")]) == ["z"]
    assert drawn([bl.styled_row(None)]) == ["  "]


def test_without_rich_a_styled_row_is_the_same_words_unstyled(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_rich(name, *a, **k):
        if name.startswith("rich"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_rich)
    assert bl.styled_row("x [bold]y[/bold]") == "  x [bold]y[/bold]"


def test_a_plain_string_row_still_passes_through_byte_identical():
    """The contract the fix keeps: raw tool output is never read as markup."""
    assert raw(["  [1/3] a[0] [dim]"]) == ["  [1/3] a[0] [dim]"]


# ------------------------------------------------------------------ the rule, stated once
def test_the_rule_is_the_prefix_the_cockpit_enforces(monkeypatch):
    assert cl.PREFIX in cl.rule() and "command" in cl.rule()
    monkeypatch.setattr(cl, "PREFIX", "!")
    assert cl.rule().startswith("commands start with !")


def _hint_surfaces() -> List[str]:
    return [ov.attach_hint_plain(), *co._SOCIAL_ACKS, bl.BipartiteLayout().render_deck().plain]


def test_the_deck_hint_states_the_rule():
    assert cl.rule() in bl.BipartiteLayout().render_deck().plain


@pytest.mark.parametrize("stale", ["verbs or plain words", "plain words both work", "type a verb or plain text",
                                   "type verbs or plain text", "Type a verb,"])
def test_no_hint_says_bare_words_are_commands(stale):
    assert not any(stale in s for s in _hint_surfaces())


def test_the_attach_greeting_and_the_organisms_greeting_state_the_rule():
    assert cl.rule() in ov.attach_hint_plain()
    assert any(cl.rule() in ack for ack in co._SOCIAL_ACKS)
    assert all(f"{cl.PREFIX}help" in ack for ack in co._SOCIAL_ACKS if "help" in ack)


def test_the_hydration_hint_states_the_rule():
    from io import StringIO
    from rich.console import Console
    out = StringIO()
    ov._render_hydration(Console(file=out, width=200, color_system=None),
                         {"status": {}, "model": "m", "truth": {}})
    assert cl.rule() in out.getvalue()
    assert "plain text" not in out.getvalue()


def test_the_attach_banner_prints_the_rule(monkeypatch):
    """The split-plane greeting (console print) reads the same composer."""
    import inspect
    src = inspect.getsource(ov)
    assert "verbs or plain" not in src and "plain words both work" not in src


# ------------------------------------------------------------------ the client's verbs, from its tables
def _primed(monkeypatch, daemon_verbs):
    monkeypatch.setattr(ov, "_daemon_owns", lambda verb: verb in daemon_verbs)


def test_the_hint_names_the_voice_and_leaving_verbs_from_the_routing_tables(monkeypatch):
    _primed(monkeypatch, set())
    assert ov.attach_hint_verbs() == [
        (cl.PREFIX + "wake", ov.CLIENT_VERB_HELP["wake"]),
        (cl.PREFIX + ov.DETACH_VERBS[0], ov.CLIENT_VERB_HELP[ov.DETACH_VERBS[0]]),
    ]


def test_a_verb_the_daemon_owns_is_shown_in_the_bare_form_that_still_reaches_the_client(monkeypatch):
    _primed(monkeypatch, {"wake", "detach"})
    assert [form for form, _ in ov.attach_hint_verbs()] == ["wake", "detach"]


def test_the_voice_verb_follows_the_audio_table(monkeypatch):
    _primed(monkeypatch, set())
    monkeypatch.setattr(ov, "AUDIO_VERBS", {"listen-up": "wake", "hush": "flush"})
    monkeypatch.setattr(ov, "CLIENT_VERB_HELP", {**ov.CLIENT_VERB_HELP, "listen-up": "arm it"})
    assert ov.attach_hint_verbs()[0] == (cl.PREFIX + "listen-up", "arm it")


def test_a_broken_table_yields_no_hint_rather_than_an_error(monkeypatch):
    monkeypatch.setattr(ov, "AUDIO_VERBS", None)
    assert ov.attach_hint_verbs() == []
    assert ov.attach_hint_plain() == cl.rule()


def test_the_rule_alone_is_said_when_the_composer_cannot_be_read(monkeypatch):
    monkeypatch.setattr(cl, "rule", lambda: (_ for _ in ()).throw(RuntimeError()))
    assert ov.attach_hint_plain() == ""


# ------------------------------------------------------------------ the leaving verb answers as shown
@pytest.mark.parametrize("line,leaves", [
    ("detach", True), ("exit", True), ("quit", True),
    ("/detach", True),                          # the form the hint shows
    ("/quit", False), ("/exit", False),         # the daemon's: they shut the organism down
    ("/detach now", False), ("detach me", False), ("", False),
])
def test_what_leaves_the_cockpit(monkeypatch, line, leaves):
    _primed(monkeypatch, {"quit", "exit"})
    assert ov._is_detach(line) is leaves


def test_a_daemon_detach_verb_is_never_taken_from_it(monkeypatch):
    _primed(monkeypatch, {"detach"})
    assert ov._is_detach("/detach") is False and ov._is_detach("detach") is True


def test_the_router_leaves_on_the_command_form(monkeypatch):
    _primed(monkeypatch, set())
    assert ov._route_operator_line(object(), None, "/detach") == "detach"


def test_with_no_voice_verb_in_the_table_only_the_leaving_verb_is_named(monkeypatch):
    _primed(monkeypatch, set())
    monkeypatch.setattr(ov, "AUDIO_VERBS", {"hush": "flush"})
    assert ov.attach_hint_verbs() == [(cl.PREFIX + ov.DETACH_VERBS[0], ov.CLIENT_VERB_HELP[ov.DETACH_VERBS[0]])]


def test_a_verb_without_its_own_help_borrows_its_aliases(monkeypatch):
    _primed(monkeypatch, set())
    monkeypatch.setattr(ov, "AUDIO_VERBS", {"wake": "wake", "listen": "wake"})
    help_ = {k: v for k, v in ov.CLIENT_VERB_HELP.items() if k != "wake"}
    help_["listen"] = "arm it"
    monkeypatch.setattr(ov, "CLIENT_VERB_HELP", help_)
    assert ov.attach_hint_verbs()[0] == (cl.PREFIX + "wake", "alias of /listen — arm it")
