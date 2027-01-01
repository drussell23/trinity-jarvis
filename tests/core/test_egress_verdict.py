"""The one three-state answer about what may leave the Mac."""
from __future__ import annotations

import pytest

from backend.core import egress_verdict as ev
from backend.core.egress_verdict import CLEAN, State, Verdict, sensitive, unknown


def test_a_verdict_cannot_be_used_as_true_or_false():
    for verdict in (CLEAN, sensitive("password_field"), unknown("not_read")):
        with pytest.raises(TypeError):
            bool(verdict)
        with pytest.raises(TypeError):
            not verdict


@pytest.mark.parametrize("state, reason", [
    (State.UNKNOWN, ""), (State.CONFIRMED_SENSITIVE, ""), (State.CONFIRMED_CLEAN, "why"), (State.UNKNOWN, None),
    (State.UNKNOWN, "My Bank - Accounts"), (State.UNKNOWN, "https://chase.com"), (State.UNKNOWN, "a\n"), (State.UNKNOWN, "a" * 65)])
def test_only_a_clean_verdict_says_nothing_and_no_other_says_a_title(state, reason):
    with pytest.raises(ValueError):
        Verdict(state, reason)


def test_a_state_that_is_not_one_of_the_three_is_refused():
    for state in (True, False, None, "unknown"):
        with pytest.raises(TypeError):
            Verdict(state, "x")


@pytest.mark.parametrize("found, state", [
    (True, State.CONFIRMED_SENSITIVE), (False, State.CONFIRMED_CLEAN), (None, State.UNKNOWN), (0, State.UNKNOWN),
    (1, State.UNKNOWN), ("", State.UNKNOWN)])
def test_only_a_real_yes_or_no_is_an_answer(found, state):
    verdict = ev.of_flag(found, private="found", unread="not_read")
    assert verdict.state is state and verdict.reason == {"confirmed_sensitive": "found", "unknown": "not_read"}.get(state.value, "")


def test_the_strictest_wins_and_the_first_of_a_kind_is_named():
    assert ev.strictest([CLEAN, CLEAN]) == CLEAN
    assert ev.strictest([CLEAN, unknown("a"), unknown("b")]) == unknown("a")
    assert ev.strictest([unknown("a"), CLEAN, sensitive("s"), sensitive("t")]) == sensitive("s")
    assert ev.strictest([]) == unknown("nothing_checked")


def test_a_verdict_survives_the_trip_and_nothing_else_becomes_one():
    for verdict in (CLEAN, sensitive("s"), unknown("u")):
        assert ev.from_wire(ev.to_wire(verdict), unread="bad") == verdict
    for said in (None, True, False, "confirmed_clean", {}, {"state": "confirmed_clean"}, {"state": "clean", "reason": ""},
                 {"state": "unknown", "reason": ""}, {"state": "confirmed_clean", "reason": "My Bank"}, ["confirmed_clean", ""]):
        assert ev.from_wire(said, unread="bad") == unknown("bad")


def test_the_states_have_the_names_every_process_and_record_reads():
    assert [state.value for state in State] == ["confirmed_clean", "confirmed_sensitive", "unknown"]


@pytest.mark.parametrize("where, name", [
    ("backend.core.egress_verdict", "Verdict"), ("backend.vision.capture_bracket", "Limits"), ("backend.vision.capture_bracket", "Shot"),
    ("backend.vision.capture_bracket", "Bracketed"), ("backend.vision.sending_rule", "App"), ("backend.vision.sending_rule", "Rule"),
    ("backend.vision.window_facts", "Placed"), ("backend.vision.window_facts", "Glance"), ("backend.vision.system_layers", "Layer"),
    ("backend.vision.sending_mask", "Window"), ("backend.vision.outgoing_picture", "Painted"), ("backend.vision.capture_mask", "Before")])
def test_nothing_that_was_read_can_be_changed_afterwards(where, name):
    import importlib
    assert getattr(importlib.import_module(where), name).__dataclass_params__.frozen is True
