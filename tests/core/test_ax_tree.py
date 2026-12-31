"""One app's elements as macOS gives them (backend.ghost_hands.ax_tree), with a stand-in for ApplicationServices."""
from __future__ import annotations

import pathlib
import types

import pytest

from backend.ghost_hands import ax_tree
from backend.ghost_hands.ax_resolve import Answer, Found, Limits, NoAnswer, Resolver

LIMITS = Limits.of({"probe_points": [[0.5, 0.5]], "max_climb": 4, "resolve_budget_ms": 100, "max_value_chars": 50})
SILENT = -25204
FIELD = {"AXRole": "AXTextField", "AXPosition": ("point", 10, 20), "AXSize": ("size", 200, 30),
         "AXTitle": "Name", "AXValue": "Ada"}


class Services:
    """ApplicationServices, as far as it is used: any other call is an AttributeError."""
    kAXErrorCannotComplete, kAXValueCGPointType, kAXValueCGSizeType = SILENT, "point", "size"

    def __init__(self, element, errors=()):
        self.element, self.errors, self.asked, self.timeouts = element, dict(errors), [], []

    def AXUIElementCreateApplication(self, pid): return ("app", pid)
    def AXUIElementSetMessagingTimeout(self, element, seconds): self.timeouts.append((element, seconds))

    def AXUIElementCopyElementAtPosition(self, app, x, y, _none):
        self.asked.append((app, x, y))
        return self.errors.get("at", 0), self.element

    def AXUIElementCopyAttributeValue(self, element, name, _none):
        value = element.get(name)
        return self.errors.get(name, 0 if value is not None else -25212), value

    def AXValueGetValue(self, value, kind, _none):
        if value[0] != kind:
            return False, None
        names = ("x", "y") if kind == "point" else ("width", "height")
        return True, types.SimpleNamespace(**dict(zip(names, value[1:])))


def tree(element=FIELD, **errors):
    services = Services(element, errors)
    return ax_tree.AppTree(812, 250, services), services


def resolve(t):
    return Resolver(t, LIMITS, lambda: 0.0).resolve((20, 25, 10, 10))


def test_a_control_is_read_through_and_the_app_is_given_only_so_long():
    t, services = tree()
    assert resolve(t) == Found(Answer.ELEMENT, "AXTextField", (10, 20, 200, 30), "Name", "Ada")
    assert services.asked == [(("app", 812), 25, 30)] and services.timeouts == [(("app", 812), 0.25)]


def test_a_description_stands_in_for_a_missing_title_and_a_value_that_is_no_text_is_none():
    assert tree()[0].words({"AXDescription": "Close", "AXValue": 1}) == ("Close", None)
    assert tree()[0].words({"AXTitle": "A", "AXDescription": "B"}) == ("A", None)
    assert tree()[0].words({}) == (None, None)


def test_a_password_field_is_told_by_its_subrole():
    assert resolve(tree({**FIELD, "AXSubrole": "AXSecureTextField"})[0]) == Found(Answer.WITHHELD)


def test_the_parent_is_asked_for():
    inner = {"AXRole": "AXStaticText", "AXPosition": ("point", 20, 25), "AXSize": ("size", 5, 5), "AXParent": FIELD}
    assert resolve(tree(inner)[0]).label == "Name"


@pytest.mark.parametrize("missing", ["AXPosition", "AXSize"])
def test_a_place_only_partly_known_is_not_known(missing):
    t, _ = tree()
    assert t.frame({k: v for k, v in FIELD.items() if k != missing}) is None
    assert t.frame({**FIELD, missing: ("other", 1, 1)}) is None


@pytest.mark.parametrize("name", ["at", "AXRole", "AXSubrole", "AXPosition", "AXSize", "AXTitle", "AXValue"])
def test_an_app_that_does_not_answer_is_slow_and_never_without_a_field(name):
    t, _ = tree(**{name: SILENT})
    assert resolve(t) == Found(Answer.SLOW)


def test_any_other_error_is_nothing_there():
    t, _ = tree(at=-25200)
    assert t.at(1, 1) is None and resolve(t) == Found(Answer.WINDOW)
    with pytest.raises(NoAnswer):
        tree(at=SILENT)[0].at(1, 1)


def test_nothing_is_ever_set_on_an_app():
    """Said of every file of the reader: only its docstring may name what is never done."""
    folder = pathlib.Path(ax_tree.__file__).parent
    for name in ("ax_tree", "ax_resolve", "ax_watch", "desktop_watcher"):
        source = (folder / f"{name}.py").read_text(encoding="utf-8")
        assert "AXUIElementSetAttributeValue" not in source and "AXUIElementPerformAction" not in source
        assert "AXManualAccessibility" not in source.split('"""', 2)[2]
