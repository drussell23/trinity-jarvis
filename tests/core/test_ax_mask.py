"""The places whose content is withheld (backend.ghost_hands.ax_mask)."""
from __future__ import annotations

import dataclasses

import pytest

from backend.ghost_hands.ax_mask import MaskSet, WindowShown, Why, touches

NOTES = WindowShown(1, (0, 0, 100, 100), False, ())
VAULT = WindowShown(2, (200, 0, 100, 100), True, ())
LOGIN = WindowShown(3, (400, 0, 100, 100), False, ((410, 10, 50, 10), (410, 40, 50, 10)))
UNREAD = WindowShown(4, (600, 0, 100, 100), False, None)
NAMELESS = WindowShown(5, (800, 0, 100, 100), None, ())
ALL = (NOTES, VAULT, LOGIN, UNREAD, NAMELESS)


def masks(*windows, secure=False):
    m = MaskSet()
    m.now(windows, secure)
    return m


@pytest.mark.parametrize("place, why", [
    ((10, 10, 5, 5), None), ((210, 10, 5, 5), Why.PROTECTED_APP), ((610, 10, 5, 5), Why.NOT_KNOWN),
    ((810, 10, 5, 5), Why.NOT_KNOWN), ((415, 12, 5, 5), Why.PASSWORD_FIELD), ((415, 45, 5, 5), Why.PASSWORD_FIELD),
    ((410, 70, 5, 5), None), ((90, 0, 300, 5), Why.PROTECTED_APP)])
def test_each_window_withholds_what_it_must_and_no_more(place, why):
    m = masks(*ALL)
    assert m.withheld(place, m.number) is why


@pytest.mark.parametrize("secure", [True, None])
def test_secure_entry_or_not_knowing_it_withholds_everything(secure):
    m = masks(NOTES, secure=secure)
    assert m.withheld((10, 10, 5, 5), m.number) is Why.SECURE_INPUT


def test_nothing_is_readable_before_the_first_look():
    m = MaskSet()
    assert m.withheld((10, 10, 5, 5), 0) is Why.OUT_OF_DATE and m.wire()["secure_input"] is True
    assert m.now((), False) == 1 and m.withheld((10, 10, 5, 5), 1) is None
    assert MaskSet().now((), None) == 1


@pytest.mark.parametrize("change", [{"frame": (1, 0, 100, 100)}, {"protected": True}, {"fields": None}, {"window_id": 9}])
def test_any_change_makes_the_older_number_out_of_date(change):
    m = masks(NOTES)
    before = m.number
    assert m.now([NOTES], False) == before and m.withheld((10, 10, 5, 5), before) is None
    after = m.now([dataclasses.replace(NOTES, **change)], False)
    assert after == before + 1 and m.withheld((900, 900, 5, 5), before) is Why.OUT_OF_DATE
    assert m.withheld((900, 900, 5, 5), after) is None


def test_the_keyboard_or_the_order_changing_counts_as_a_change():
    m = masks(NOTES, VAULT)
    assert m.now([NOTES, VAULT], None) == 2 and m.now([VAULT, NOTES], True) == 3


def test_a_number_from_ahead_is_not_believed_either():
    m = masks(NOTES)
    assert m.withheld((10, 10, 5, 5), 2) is Why.OUT_OF_DATE


def test_a_shared_edge_touches_and_a_gap_does_not():
    here = (10, 10, 10, 10)
    for beside, gap in [((20, 10, 5, 5), (21, 10, 5, 5)), ((5, 10, 5, 5), (4, 10, 5, 5)),
                        ((10, 20, 5, 5), (10, 21, 5, 5)), ((10, 5, 5, 5), (10, 4, 5, 5))]:
        assert touches(here, beside) and touches(beside, here)
        assert not touches(here, gap) and not touches(gap, here)


def test_the_helper_is_told_places_and_reasons_only():
    m = masks(VAULT, LOGIN)
    assert m.wire() == {"number": 1, "secure_input": False, "places": [
        {"box": [200, 0, 100, 100], "why": "protected_app"},
        {"box": [410, 10, 50, 10], "why": "password_field"}, {"box": [410, 40, 50, 10], "why": "password_field"}]}
