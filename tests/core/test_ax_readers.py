"""Each app is read beside the others (backend.ghost_hands.ax_readers)."""
from __future__ import annotations

import queue
import threading

import pytest

from backend.ghost_hands.ax_readers import AppReader, Readers
from backend.ghost_hands.ax_resolve import Answer, Found

#: A reader that dies of an error is a failure, not a warning.
pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
WAIT_S = 10                      # only ever waited out when something is broken
SLOW = Found(Answer.SLOW)


def place(n): return (float(n), 0.0, 1.0, 1.0)
def button(where): return Found(Answer.ELEMENT, "AXButton", where)


class Apps:
    """Every app answers at once, but those in *stuck*, which wait to be let go."""

    def __init__(self, most=3, answer=button):
        self.told, self.slow, self.reading = queue.Queue(), queue.Queue(), queue.Queue()
        self.go, self.stuck, self.made, self.answer = threading.Event(), set(), [], answer
        self.readers = Readers(self.make, most, lambda *said: self.told.put(said), self.slow.put)

    def make(self, pid):
        self.made.append((pid, threading.current_thread().name))

        def resolve(where):
            self.reading.put(where)
            if pid in self.stuck:
                assert self.go.wait(WAIT_S)
            return self.answer(where)
        return resolve

    def said(self, n): return [self.told.get(timeout=WAIT_S) for _ in range(n)]

    def held_at_the_first(self, pid):
        """*pid* is reading place 0 and does not come back until ``go``."""
        self.stuck.add(pid)
        self.readers.attach(pid)
        assert self.readers.ask(pid, place(0), "q0")
        assert self.reading.get(timeout=WAIT_S) == place(0)


@pytest.fixture
def apps():
    made = []

    def build(**how):
        made.append(Apps(**how))
        return made[-1]
    yield build
    for one in made:
        one.go.set()
        for pid in (1, 2):
            one.readers.detach(pid)


def ended(pid):
    for thread in threading.enumerate():
        if thread.name == f"ax-reader-{pid}":
            thread.join(WAIT_S)
            assert not thread.is_alive()


def test_places_are_answered_in_turn_by_one_reader_on_the_apps_own_thread(apps):
    a = apps()
    a.readers.attach(1); a.readers.attach(1)
    for n in (1, 2):
        assert a.readers.ask(1, place(n), f"q{n}")
    assert a.said(2) == [(1, "q1", button(place(1))), (1, "q2", button(place(2)))]
    assert a.made == [(1, "ax-reader-1")]


def test_an_app_that_hangs_holds_up_no_other(apps):
    a = apps()
    a.held_at_the_first(1)
    a.readers.attach(2)
    assert a.readers.ask(2, place(5), "other")
    assert a.said(1) == [(2, "other", button(place(5)))] and a.told.empty()


def test_a_place_asked_again_is_read_once_and_the_oldest_gives_way_and_is_told(apps):
    a = apps(most=2)
    a.held_at_the_first(1)
    for where, question in ((1, "old"), (2, "q2"), (1, "new")):
        assert a.readers.ask(1, place(where), question)
    assert a.told.empty()
    assert a.readers.ask(1, place(3), "q3")
    assert a.said(1) == [(1, "q2", None)]
    a.go.set()
    assert [q for _pid, q, _found in a.said(3)] == ["q0", "new", "q3"]


@pytest.mark.parametrize("how", ["slow", "broken"])
def test_an_app_that_does_not_answer_is_slow_for_all_that_waits_and_is_told_once(apps, how):
    def answer(_where):
        if how == "broken":
            raise OSError("gone")
        return SLOW
    a = apps(answer=answer)
    a.held_at_the_first(1)
    a.readers.ask(1, place(1), "q1")
    a.go.set()
    assert a.said(2) == [(1, "q0", SLOW), (1, "q1", SLOW)] and a.slow.get(timeout=WAIT_S) == 1
    ended(1)
    assert not a.readers.ask(1, place(2), "q2")
    assert a.told.empty() and a.slow.empty() and a.reading.qsize() == 0


@pytest.mark.parametrize("answer", [button, lambda _where: SLOW])
def test_an_app_let_go_while_it_reads_says_nothing_more(apps, answer):
    a = apps(answer=answer)
    a.held_at_the_first(1)
    a.readers.ask(1, place(1), "q1")
    a.readers.detach(1)
    assert not a.readers.ask(1, place(2), "q2")
    a.go.set(); ended(1)
    assert a.told.empty() and a.slow.empty()
    a.readers.detach(1)


def test_one_that_never_read_ends_when_let_go_and_may_come_back(apps):
    a = apps()
    a.readers.attach(1); a.readers.detach(1); ended(1)
    a.readers.attach(1)
    assert a.readers.ask(1, place(1), "q") and a.said(1) == [(1, "q", button(place(1)))]


def test_a_queue_holds_at_least_one():
    with pytest.raises(ValueError, match="queue_places"):
        AppReader(1, lambda pid: button, 0, lambda *said: None, lambda pid: None)


def test_a_queue_of_one_keeps_the_newest(apps):
    a = apps(most=1)
    a.held_at_the_first(1)
    a.readers.ask(1, place(1), "q1"); a.readers.ask(1, place(2), "q2")
    assert a.said(1) == [(1, "q1", None)]
    a.go.set()
    assert [q for _pid, q, _found in a.said(2)] == ["q0", "q2"]
