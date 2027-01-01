"""The apps in the pool are listened to, and what they say is told (backend.ghost_hands.ax_listener)."""
from __future__ import annotations

import queue

import pytest

from backend.ghost_hands.ax_listener import Listener, Settings
from backend.ghost_hands.ax_resolve import Answer, Found
from backend.ghost_hands.ax_watch import AppShown

WAIT_S = 10                      # only ever waited out when something is broken
GIVEN = {"probe_points": [[0.5, 0.5]], "max_climb": 3, "resolve_budget_ms": 100, "max_value_chars": 5,
         "notifications": ["AXValueChanged"], "max_observed_apps": 2, "queue_places": 4, "messaging_timeout_ms": 250}
SAVE = Found(Answer.ELEMENT, "AXButton", (1, 2, 3, 4), "Save", "")
SAID = {"answer": "element", "role": "AXButton", "box": [1, 2, 3, 4], "label": "Save", "value": ""}


class Desk:
    """What a reader's thread says waits in ``later`` until the run loop's turn (``turn``)."""

    def __init__(self, answer=SAVE, refused=(), **over):
        self.events, self.later, self.log, self.heard, self.refused = [], queue.Queue(), [], {}, refused
        self.listener = Listener(Settings.of({**GIVEN, **over}), self, lambda pid: lambda what: answer,
                                 self.events.append, lambda fn, *a: self.later.put((fn, a)))

    def start(self, pid, names, heard):
        self.log.append(("start", pid, names))
        if pid in self.refused:
            return None
        self.heard[pid] = heard
        return f"observer {pid}"

    def stop(self, handle): self.log.append(("stop", handle))

    def show(self, *pids): self.listener.shown([AppShown(pid, True, True) for pid in pids])

    def turn(self, n=1):
        for _ in range(n):
            fn, args = self.later.get(timeout=WAIT_S)
            fn(*args)
        said, self.events[:] = list(self.events), []
        return said


@pytest.fixture
def desk():
    made = []

    def build(**how):
        made.append(Desk(**how))
        return made[-1]
    yield build
    for d in made:
        d.show()


NAMES = ("AXValueChanged",)


def test_an_app_on_screen_is_listened_to_and_what_changed_is_told(desk):
    d = desk()
    d.show(7)
    d.heard[7]("the element", "AXValueChanged")
    assert d.turn() == [{"event": "ax_changed", "pid": 7, "name": "AXValueChanged", **SAID}]
    d.listener.find(7, (0, 0, 1, 1), 31)
    assert d.turn() == [{"event": "ax_found", "pid": 7, "number": 31, **SAID}]


def test_an_app_that_leaves_the_pool_is_stopped_before_another_starts(desk):
    d = desk(max_observed_apps=1)
    d.show(1, 2)
    d.listener.focused(2)
    assert d.log == [("start", 1, NAMES), ("stop", "observer 1"), ("start", 2, NAMES)]
    d.heard[1]("late", "AXValueChanged")                       # one it had already sent: nobody reads it
    d.listener.find(1, (0, 0, 1, 1), 5)
    assert d.events == [{"event": "ax_found", "pid": 1, "number": 5, "answer": "unobserved"}] and d.later.empty()


def test_a_slow_app_is_said_and_let_go(desk):
    d = desk(answer=Found(Answer.SLOW))
    d.show(1)
    d.listener.find(1, (0, 0, 1, 1), 5)
    assert d.turn(2) == [{"event": "ax_found", "pid": 1, "number": 5, "answer": "slow"}, {"event": "ax_slow", "pid": 1}]
    d.listener.focused(1)
    assert d.log == [("start", 1, NAMES), ("stop", "observer 1")]


def test_an_app_that_cannot_be_observed_gives_its_place_to_the_next(desk):
    d = desk(refused=(1,), max_observed_apps=1)
    d.show(1, 2)
    assert d.events == [{"event": "ax_slow", "pid": 1}]
    assert d.log == [("start", 1, NAMES), ("start", 2, NAMES)]
    d.listener.find(2, (0, 0, 1, 1), 1)
    assert d.turn()[-1]["answer"] == "element"


@pytest.mark.parametrize("answer", [Answer.WITHHELD, Answer.WINDOW])
def test_what_has_no_place_is_told_by_its_answer_alone(desk, answer):
    d = desk(answer=Found(answer))
    d.show(1)
    d.listener.find(1, (0, 0, 1, 1), 2)
    assert d.turn() == [{"event": "ax_found", "pid": 1, "number": 2, "answer": answer.value}]


def test_places_given_up_unread_are_said(desk):
    d = desk()
    d.listener._told(1, ("ax_found", 9), None)
    assert d.events == [{"event": "ax_found", "pid": 1, "number": 9, "answer": "too_many"}]


@pytest.mark.parametrize("name, wrong", [
    *(("notifications", w) for w in (None, [], "AXValueChanged", [""], [3])),
    *((n, w) for n in ("max_observed_apps", "queue_places", "messaging_timeout_ms", "max_climb") for w in (None, 0))])
def test_a_number_missing_or_unusable_is_named(name, wrong):
    with pytest.raises(ValueError, match=name):
        Settings.of({**GIVEN, name: wrong})
