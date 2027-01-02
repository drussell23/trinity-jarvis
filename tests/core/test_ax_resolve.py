"""Which control a changed place belongs to (backend.ghost_hands.ax_resolve), on trees that are only data."""
from __future__ import annotations

import pytest

from backend.ghost_hands.ax_resolve import Answer, Found, Limits, Resolver, holds

GIVEN = {"probe_points": [[0.5, 0.5], [0, 0], [1, 1]], "max_climb": 3, "resolve_budget_ms": 100, "max_value_chars": 5}


class Element:
    def __init__(self, role, frame, *children, subrole=None, label=None, value=None):
        self.role, self.subrole, self.frame, self.label, self.value = role, subrole, frame, label, value
        self.children, self.parent = children, None
        for child in children:
            child.parent = self


class Tree:
    """*cost*: seconds each question takes."""

    def __init__(self, root, cost=0.0):
        self.root, self.cost, self.now, self.read = root, cost, 50.0, []

    def clock(self): return self.now

    def _asked(self, answer):
        self.now += self.cost
        return answer

    def at(self, x, y):
        def deepest(e):
            if not (e.frame and e.frame[0] <= x <= e.frame[0] + e.frame[2] and e.frame[1] <= y <= e.frame[1] + e.frame[3]):
                return None
            return next((d for d in map(deepest, e.children) if d is not None), e)
        return self._asked(deepest(self.root))

    def parent(self, e): return self._asked(e.parent)
    def frame(self, e): return self._asked(e.frame)
    def role(self, e): return self._asked((e.role, e.subrole))

    def words(self, e):
        self.read.append(e.role)
        return self._asked((e.label, e.value))


def resolve(tree, place, **over):
    return Resolver(tree, Limits.of({**GIVEN, **over}), tree.clock).resolve(place)


def window(*children):
    return Tree(Element("AXWindow", (0, 0, 1000, 1000), *children))


def test_the_control_that_holds_the_place_is_found_with_its_words_cut_short():
    tree = window(Element("AXTextArea", (100, 100, 200, 50), label="Message", value="hello there"))
    assert resolve(tree, (110, 110, 20, 10)) == Found(Answer.ELEMENT, "AXTextArea", (100, 100, 200, 50), "Messa", "hello")


def test_one_without_words_says_none():
    assert resolve(window(Element("AXImage", (0, 0, 50, 50))), (1, 1, 5, 5)) == Found(Answer.ELEMENT, "AXImage", (0, 0, 50, 50))


def test_it_climbs_until_all_of_the_place_is_held():
    word = Element("AXStaticText", (0, 0, 40, 20), value="a")
    tree = window(Element("AXGroup", (0, 0, 300, 300), word))
    assert resolve(tree, (0, 0, 40, 20)).role == "AXStaticText"
    assert resolve(tree, (0, 0, 41, 20)).role == "AXGroup"


def test_the_smallest_of_what_the_points_give_is_taken():
    inner = Element("AXButton", (0, 0, 60, 60))
    far = Element("AXGroup", (0, 0, 500, 500), inner)
    tree = window(far)
    real = tree.at
    tree.at = lambda x, y: far if (x, y) == (15, 15) else real(x, y)       # the centre answers with the larger one
    assert resolve(tree, (10, 10, 10, 10)).role == "AXButton"
    tree.at = lambda x, y: far if (x, y) == (20, 20) else real(x, y)       # and so does the last point
    assert resolve(tree, (10, 10, 10, 10)).role == "AXButton"


@pytest.mark.parametrize("large, small", [((0, 0, 20, 500), (0, 0, 100, 30)), ((0, 0, 500, 20), (0, 0, 30, 100)),
                                          ((900, 900, 50, 50), (0, 0, 49, 50)), ((0, 0, 50, 50), (900, 900, 50, 49))])
def test_smaller_is_by_area(large, small):
    """*place* is within neither by chance: each point answers with one, and both are said to hold it."""
    big, little = Element("AXGroup", large), Element("AXButton", small)
    place = (1, 1, 5, 5)
    tree = window(big, little)
    tree.frame = lambda e: e.frame if e.frame[0] == 0 else (1, 1, *e.frame[2:])
    for first, then in ((big, little), (little, big)):
        answers = iter((first, then))
        tree.at = lambda x, y, answers=answers: next(answers)
        assert resolve(tree, place, probe_points=[[0, 0], [1, 1]]).role == "AXButton"


def test_nothing_finer_than_the_window_is_said_as_that():
    tree = window(Element("AXGroup", (0, 0, 10, 10)))
    assert resolve(tree, (500, 500, 10, 10)) == Found(Answer.WINDOW)
    assert resolve(tree, (5, 5, 100, 100)) == Found(Answer.WINDOW)
    assert resolve(tree, (5000, 5000, 5, 5)) == Found(Answer.WINDOW) and tree.read == []


def test_the_climb_is_bounded_and_stops_at_what_does_not_say_what_it_is():
    deep = Element("AXStaticText", (0, 0, 5, 5))
    for size in (6, 7):
        deep = Element("AXGroup", (0, 0, size, size), deep)
    assert resolve(window(deep), (0, 0, 7, 7), probe_points=[[0.1, 0.1]]).answer is Answer.ELEMENT
    deep = Element("AXGroup", (0, 0, 8, 8), deep)
    assert resolve(window(deep), (0, 0, 8, 8), probe_points=[[0.1, 0.1]]).answer is Answer.WINDOW
    assert resolve(window(Element(None, (0, 0, 9, 9))), (0, 0, 1, 1)).answer is Answer.WINDOW


@pytest.mark.parametrize("how", [{"role": "AXSecureTextField"}, {"role": "AXTextField", "subrole": "AXSecureTextField"}])
@pytest.mark.parametrize("at", [(14, 14), (10, 10), (20, 20)])
def test_a_password_field_met_at_any_point_withholds_everything(how, at):
    field = Element(how["role"], (at[0] - 1, at[1] - 1, 2, 2), subrole=how.get("subrole"), label="Password", value="hunter2")
    tree = window(Element("AXGroup", (0, 0, 100, 100), field, label="Sign in", value="x"))
    assert resolve(tree, (10, 10, 10, 10), probe_points=[[0.4, 0.4], [0, 0], [1, 1]]) == Found(Answer.WITHHELD)
    assert "AXTextField" not in tree.read and "AXSecureTextField" not in tree.read


def test_a_password_field_above_what_was_hit_counts():
    field = Element("AXTextField", (0, 0, 50, 20), Element("AXStaticText", (0, 0, 5, 5), value="****"),
                    subrole="AXSecureTextField")
    assert resolve(window(field), (0, 0, 20, 20)) == Found(Answer.WITHHELD)


def test_an_app_that_takes_too_long_is_slow_whatever_it_said():
    tree = window(Element("AXButton", (0, 0, 50, 50), label="OK"))
    questions = 4                                      # what is there, what it is, where it is, its words
    tree.cost = 0.101 / questions
    assert resolve(tree, (1, 1, 5, 5), probe_points=[[0.5, 0.5]]) == Found(Answer.SLOW)
    tree.cost = 0.099 / questions
    assert resolve(tree, (1, 1, 5, 5), probe_points=[[0.5, 0.5]]).answer is Answer.ELEMENT
    tree.cost = 0.101
    assert resolve(tree, (900, 900, 5, 5), probe_points=[[0.5, 0.5]]) == Found(Answer.SLOW)


def test_a_place_is_held_edge_to_edge_and_not_past_any_edge():
    assert holds((0, 0, 10, 10), (0, 0, 10, 10)) and not holds(None, (0, 0, 1, 1))
    for past in [(-1, 0, 5, 5), (0, -1, 5, 5), (6, 0, 5, 5), (0, 6, 5, 5)]:
        assert not holds((0, 0, 10, 10), past)


@pytest.mark.parametrize("name, wrong", [
    *(("probe_points", w) for w in (None, [], "ab", [[0.5]], [[0.5, 1.1]], [[-0.1, 0]], [["x", 0]], [[1.1, 0]], [[0, -1]], [3])),
    *((n, w) for n in ("max_climb", "resolve_budget_ms", "max_value_chars") for w in (None, 0, True, "3", float("inf")))])
def test_a_limit_missing_or_unusable_is_named(name, wrong):
    with pytest.raises(ValueError, match=name):
        Limits.of({**GIVEN, name: wrong})


def test_a_control_that_says_it_changed_is_described_itself():
    button = Element("AXButton", (1, 2, 3, 4), label="Save")
    tree = window(Element("AXGroup", (0, 0, 9, 9), button, label="Bar"))
    ask = Resolver(tree, Limits.of(GIVEN), tree.clock).describe
    assert ask(button) == Found(Answer.ELEMENT, "AXButton", (1, 2, 3, 4), "Save")
    assert ask(tree.root) == Found(Answer.WINDOW) == ask(Element(None, (0, 0, 1, 1))) == ask(Element("AXButton", None))


def test_one_within_a_password_field_is_withheld_and_a_silent_app_is_slow():
    typed = Element("AXStaticText", (0, 0, 1, 1), value="hunter2")
    tree = window(Element("AXTextField", (0, 0, 9, 9), Element("AXGroup", (0, 0, 5, 5), typed), subrole="AXSecureTextField"))
    assert Resolver(tree, Limits.of(GIVEN), tree.clock).describe(typed) == Found(Answer.WITHHELD) and tree.read == []
    tree.cost = 0.2
    plain = Element("AXButton", (0, 0, 1, 1))
    assert Resolver(tree, Limits.of(GIVEN), tree.clock).describe(plain) == Found(Answer.SLOW)
