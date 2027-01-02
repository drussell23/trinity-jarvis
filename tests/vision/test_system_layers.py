"""What a window's level says about sending it, from the policy."""
from __future__ import annotations

import pytest

from backend.core import policy_file
from backend.core.egress_verdict import CLEAN, sensitive, unknown
from backend.vision import system_layers as sl

LEVELS = {"desktop_icon": -100, "normal": 0, "floating": 3, "modal_panel": 8, "main_menu": 24, "status": 25}


@pytest.fixture
def shipped():
    return sl.declared(LEVELS.__getitem__)


@pytest.mark.parametrize("level, owner, verdict", [
    (-101, "com.apple.WindowManager", CLEAN), (-5000, "com.apple.WindowServer", CLEAN),
    (-101, None, unknown("unverified_layer_owner")), (-101, "com.apple.finder", unknown("unverified_layer_owner")),
    (-101, "x.com.apple.WindowServer", unknown("unverified_layer_owner")),
    (24, "com.apple.WindowServer", sensitive("system_layer")), (24, None, sensitive("system_layer")),
    (25, "com.apple.controlcenter", sensitive("system_layer")),
    (0, None, None), (3, None, None), (8, None, None), (-100, "com.apple.finder", None),
    (103, "com.apple.Terminal", unknown("unrecognized_layer")), (-99, "com.apple.WindowServer", unknown("unrecognized_layer")),
    (None, "com.apple.WindowServer", unknown("unrecognized_layer"))])
def test_the_shipped_policy(level, owner, verdict, shipped):
    assert sl.judge(level, owner, shipped) == verdict


@pytest.mark.parametrize("said", [
    None, {}, [], {"x": None}, {"x": {"then": "send"}}, {"x": {"then": "maybe", "at": ["normal"]}},
    {"x": {"then": "judge", "at": ["normal"], "below": "status"}}, {"x": {"then": "judge", "at": []}},
    {"x": {"then": "judge", "at": "normal"}}, {"x": {"then": "judge", "at": ["no_such_level"]}}, {"x": {"then": "judge", "below": 4}},
    {"x": {"then": "send", "at": ["normal"]}}, {"x": {"then": "send", "at": ["normal"], "owners": []}},
    {"x": {"then": "send", "at": ["normal"], "owners": [""]}}, {"x": {"then": "send", "at": ["normal"], "owners": "com.apple.dock"}},
    {"x": {"then": "send", "at": ["normal"], "owners": [4]}}, ["x"]])
def test_levels_that_cannot_be_read_let_nothing_be_sent(said, monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {"system_layers": said})
    with pytest.raises(sl.Unreadable):
        sl.declared(LEVELS.__getitem__)


def test_a_policy_that_cannot_be_read_lets_nothing_be_sent(monkeypatch):
    def broken(_name):
        raise OSError("scripted")
    monkeypatch.setattr(policy_file, "section", broken)
    with pytest.raises(sl.Unreadable):
        sl.declared(LEVELS.__getitem__)


def test_the_first_rule_that_holds_a_level_answers(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {"system_layers": {
        "a": {"then": "keep_home", "at": ["normal"]}, "b": {"then": "judge", "below": "status"}}})
    layers = sl.declared(LEVELS.__getitem__)
    assert sl.judge(0, None, layers) == sensitive("system_layer") and sl.judge(3, None, layers) is None


def test_levels_are_named_as_macos_names_them():
    pytest.importorskip("Quartz")
    assert sl.level_named("normal") == 0 and sl.level_named("desktop_icon") < sl.level_named("normal") < sl.level_named("main_menu")
    with pytest.raises(sl.Unreadable):
        sl._layer("x", {"then": "judge", "at": ["no_such"]}, sl.level_named)
    assert len(sl.declared()) >= 3


def test_an_owner_that_is_not_known_is_no_owner_whatever_the_policy_takes():
    anyone = (sl.Layer("wallpaper", sl.SEND, at=(0,), owners=("*",)),)
    assert sl.judge(0, "com.apple.dock", anyone) == CLEAN
    assert sl.judge(0, None, anyone) == sl.judge(0, "", anyone) == unknown("unverified_layer_owner")
