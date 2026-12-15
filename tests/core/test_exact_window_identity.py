"""A window's identity is the window server's exact id, never a frame match.

Live, 2026-12-14: a new Incognito Chrome window opened exactly on a normal
one; matched by frame, the Incognito window was given the NORMAL window's id.
Sight would then have hidden the wrong window, and the hands could act on it.
No Accessibility call is made here: the OS seams are stood in for, except in
the one test that asks this Mac for the native call itself.
"""
from __future__ import annotations

import sys

import pytest

from backend.ghost_hands import ax_windows

PID = 4242
SAME = [100, 80, 1200, 800]                            # two stacked windows share this frame


class Window:
    """An Accessibility window stand-in: what _AXUIElementGetWindow would say of it."""

    def __init__(self, wid, title="", box=SAME, minimized=False):
        self.wid, self.title, self.box, self.minimized = wid, title, list(box), minimized


def server(*entries):
    return {wid: {"kCGWindowNumber": wid, "kCGWindowOwnerPID": PID, "kCGWindowLayer": 0,
                  "kCGWindowBounds": {"X": box[0], "Y": box[1], "Width": box[2], "Height": box[3]}}
            for wid, box in entries}


@pytest.fixture
def desk(monkeypatch):
    listed = server((301, SAME), (302, SAME))
    monkeypatch.setattr(ax_windows, "server_windows", lambda pid: listed if pid == PID else {})
    monkeypatch.setattr(ax_windows, "_raw_window_id", lambda w: None if w is None else w.wid)
    monkeypatch.setattr(ax_windows, "_attr", lambda w, name: {"AXTitle": w.title, "AXMinimized": w.minimized}.get(name))
    monkeypatch.setattr(ax_windows, "frame", lambda w: list(w.box))
    return listed


def test_two_stacked_windows_each_get_their_own_exact_id(desk):
    normal, incognito = Window(301, "a"), Window(302, "b")
    assert ax_windows.describe_window(PID, normal)["window_id"] == 301
    assert ax_windows.describe_window(PID, incognito)["window_id"] == 302
    assert ax_windows.describe_window(PID, incognito)["identity"] == "exact"


@pytest.mark.parametrize("said", [None, 999, 0])
def test_a_window_with_no_verified_id_is_never_given_one_by_its_frame(desk, said):
    """No answer, or an id the server does not list for this app: unverified, even though
    a window of the app has exactly that frame."""
    got = ax_windows.describe_window(PID, Window(said))
    assert got["window_id"] is None and got["identity"] == "unverified"
    assert got["frame"] == SAME                         # where it is is still said


def test_an_id_of_another_apps_window_is_refused(desk, monkeypatch):
    monkeypatch.setattr(ax_windows, "server_windows", lambda pid: server((301, SAME)) if pid == PID + 1 else {})
    assert ax_windows.describe_window(PID, Window(301))["window_id"] is None


def test_without_the_native_call_every_window_is_unverified(desk, monkeypatch):
    monkeypatch.setattr(ax_windows, "_raw_window_id", lambda w: None)
    assert ax_windows.exact_window_id(PID, Window(301)) is None


def test_with_no_window_the_largest_is_named_by_the_servers_own_entry(desk, monkeypatch):
    monkeypatch.setattr(ax_windows, "server_windows", lambda pid: server((7, [0, 0, 10, 10]), (8, [0, 0, 900, 700])))
    got = ax_windows.describe_window(PID, None)
    assert (got["window_id"], got["frame"], got["identity"]) == (8, [0, 0, 900, 700], "exact")


def test_whose_keys_reach_a_window_is_unknown_when_the_focused_window_is_unverified(desk, monkeypatch):
    import types
    fake_as = types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: "app")
    monkeypatch.setitem(sys.modules, "ApplicationServices", fake_as)
    focused = {"value": Window(999)}
    monkeypatch.setattr(ax_windows, "_attr", lambda el, name: focused["value"] if name == "AXFocusedWindow" else None)
    assert ax_windows.keyboard_window_is(PID, 301) is None          # not "False": it cannot be told
    focused["value"] = Window(302)
    assert ax_windows.keyboard_window_is(PID, 302) is True
    assert ax_windows.keyboard_window_is(PID, 301) is False


def test_a_bound_caller_is_never_handed_the_stacked_twin(desk, monkeypatch):
    """window_by_id(strict): asked for the normal window, the Incognito one on top of it is not it."""
    import types
    fake_as = types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: "app")
    monkeypatch.setitem(sys.modules, "ApplicationServices", fake_as)
    normal, incognito = Window(301), Window(302)
    listing = {"AXFocusedWindow": incognito, "AXMainWindow": incognito, "AXWindows": [incognito, normal]}
    monkeypatch.setattr(ax_windows, "_attr", lambda el, name: listing.get(name) if el == "app" else None)
    monkeypatch.setattr(ax_windows, "shown", lambda w: True)
    assert ax_windows.window_by_id(PID, 301, strict=True) is normal
    assert ax_windows.window_by_id(PID, 303, strict=True) is None


@pytest.fixture
def app_windows(desk, monkeypatch):
    """The app's Accessibility listing, as window_by_id reads it; *shown* is never what decides."""
    import types
    monkeypatch.setitem(sys.modules, "ApplicationServices", types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: "app"))
    listing = {}

    def attr(el, name):
        if el == "app":
            return listing.get(name)
        return {"AXTitle": el.title, "AXMinimized": el.minimized}.get(name)
    monkeypatch.setattr(ax_windows, "_attr", attr)
    monkeypatch.setattr(ax_windows, "shown", lambda w: False)    # a borderless window: AXUnknown
    return listing


def test_a_window_named_by_its_exact_id_is_found_whatever_its_kind(app_windows):
    """The sight benchmark's borderless test window (AXUnknown): named by id, it is that window."""
    borderless = Window(301)
    app_windows.update({"AXFocusedWindow": None, "AXMainWindow": None, "AXWindows": [Window(302), borderless]})
    assert ax_windows.window_by_id(PID, 301, strict=True) is borderless


def test_a_minimised_window_is_not_given_even_by_its_id(app_windows):
    app_windows.update({"AXWindows": [Window(301, minimized=True)]})
    assert ax_windows.window_by_id(PID, 301, strict=True) is None


def test_an_id_the_server_does_not_list_for_the_app_is_not_given(app_windows):
    app_windows.update({"AXWindows": [Window(303)]})            # _AXUIElementGetWindow says 303; unlisted
    assert ax_windows.window_by_id(PID, 303, strict=True) is None


def test_with_no_id_the_choice_is_still_a_shown_window(app_windows, monkeypatch):
    plain, working = Window(301), Window(302)
    app_windows.update({"AXFocusedWindow": plain, "AXWindows": [plain, working]})
    monkeypatch.setattr(ax_windows, "shown", lambda w: w is working)
    assert ax_windows.window_by_id(PID, None) is working
    assert ax_windows.window_by_id(PID, 999) is working                # not strict: the app's window
    assert ax_windows.window_by_id(PID, None, strict=True) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="the window server's call is macOS's")
def test_this_mac_has_the_native_call():
    ax_windows._GET_WINDOW = None                       # loaded afresh
    assert ax_windows._get_window() is not None
    assert ax_windows._raw_window_id(None) is None
