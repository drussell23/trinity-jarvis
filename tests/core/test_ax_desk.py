"""The Accessibility reader inside the desktop watcher (backend.ghost_hands.ax_desk), with stand-ins for macOS."""
from __future__ import annotations

import queue
import sys
import types

import pytest

from backend.ghost_hands.ax_desk import AxDesk, MacObservers, Running, visible_pids

WAIT_S = 10                      # only ever waited out when something is broken
SETTINGS = {"probe_points": [[0.5, 0.5]], "max_climb": 3, "resolve_budget_ms": 5000, "max_value_chars": 50,
            "notifications": ["AXValueChanged"], "max_observed_apps": 2, "queue_places": 4, "messaging_timeout_ms": 250}
ON = {"cmd": "ax", "settings": SETTINGS, "scope": ["com.apple.notes", "com.apple.safari", "x.helper"]}
NOTES, SAFARI, HELPER = Running(1, "com.apple.Notes", True), Running(2, "com.apple.Safari", True), Running(3, "x.helper", False)


class Tree:
    """One button, whoever asks."""

    def __init__(self, pid, timeout_ms): self.made = (pid, timeout_ms)
    def at(self, x, y): return "button"
    def parent(self, e): return None
    def role(self, e): return "AXButton", None
    def frame(self, e): return (0.0, 0.0, 10.0, 10.0)
    def words(self, e): return ("Save" if e == "button" else str(e)), None


class Mac:
    def __init__(self, trusted=True, running=(NOTES, SAFARI, HELPER), visible=(1, 2, 3)):
        self.events, self.later, self.started, self.stopped, self.heard = [], queue.Queue(), [], [], {}
        self.running, self.visible, self.looks = list(running), set(visible), 0
        self.desk = AxDesk(self.events.append, lambda fn, *a: self.later.put((fn, a)), lambda: self.running, trusted,
                           observers=lambda: self, tree=Tree, visible=self.seen)

    def seen(self):
        self.looks += 1
        return self.visible

    def start(self, pid, names, heard):
        self.started.append(pid)
        self.heard[pid] = heard
        return pid

    def stop(self, handle): self.stopped.append(handle)

    def turn(self):
        fn, args = self.later.get(timeout=WAIT_S)
        fn(*args)
        return self.events.pop()


@pytest.fixture
def mac():
    made = []

    def build(**how):
        made.append(Mac(**how))
        return made[-1]
    yield build
    for m in made:
        m.desk.take({"cmd": "ax_off"})


def test_it_is_off_and_asks_macos_nothing_until_it_is_turned_on(mac):
    m = mac()
    m.desk.look(1)
    m.desk.take({"cmd": "state"})
    m.desk.take({"cmd": "ax_find", "pid": 1, "place": [0, 0, 1, 1], "number": 4})
    assert m.events == [{"event": "ax_found", "pid": 1, "number": 4, "answer": "unobserved"}]
    assert m.looks == 0 and m.started == []


def test_turned_on_it_listens_and_answers_places_and_elements(mac):
    m = mac()
    m.desk.take(ON)
    assert m.events == [{"event": "ax_on"}] and sorted(m.started) == [1, 2]          # the helper has no Dock icon
    m.desk.take({"cmd": "ax_find", "pid": 1, "place": [0, 0, 1, 1], "number": 4})
    said = m.turn()
    assert (said["event"], said["number"], said["label"]) == ("ax_found", 4, "Save")
    m.heard[1]("the field", "AXValueChanged")
    said = m.turn()
    assert (said["event"], said["name"], said["label"]) == ("ax_changed", "AXValueChanged", "the field")


def test_the_app_in_front_before_it_was_turned_on_has_the_place(mac):
    m = mac()
    m.desk.look(2)
    m.desk.take({**ON, "settings": {**SETTINGS, "max_observed_apps": 1}})
    assert m.started[-1] == 2 and set(m.started) - set(m.stopped) == {2}
    m.desk.look()                                               # something else changed: the front is as it was
    assert set(m.started) - set(m.stopped) == {2}


def test_an_app_outside_the_scope_is_never_listened_to_even_in_front(mac):
    m = mac()
    m.desk.take({**ON, "scope": ["com.apple.notes"]})
    m.desk.look(2)
    assert m.started == [1]


def test_an_app_that_quits_is_let_go_and_off_ends_all(mac):
    m = mac()
    m.desk.take(ON)
    m.running.remove(NOTES); m.desk.look()
    assert m.stopped == [1]
    m.desk.take({"cmd": "ax_off"})
    assert sorted(m.stopped) == [1, 2]
    looks = m.looks
    m.desk.look(2)
    assert m.looks == looks


def test_turned_on_again_the_older_one_ends_first(mac):
    m = mac(running=(NOTES,))
    m.desk.take(ON); m.desk.take(ON)
    assert m.started == [1, 1] and m.stopped == [1]


@pytest.mark.parametrize("cmd, why", [({"cmd": "ax", "settings": SETTINGS}, "scope"), ({**ON, "scope": [3]}, "scope"),
                                      ({**ON, "scope": "com.apple.Notes"}, "scope"), ({**ON, "settings": None}, "notifications")])
def test_what_is_missing_is_refused_and_named(mac, cmd, why):
    m = mac()
    m.desk.take(cmd)
    [said] = m.events
    assert said["event"] == "ax_refused" and why in said["error"] and m.started == []


def test_without_the_permission_it_is_refused(mac):
    m = mac(trusted=False)
    m.desk.take(ON)
    assert m.events == [{"event": "ax_refused", "error": "no Accessibility permission"}]


class Services:
    def __init__(self, create=0, add=(0, 0)):
        self.create, self.add, self.log = create, list(add), []

    def AXObserverCreate(self, pid, said, _none):
        self.said = said
        return self.create, f"observer {pid}"

    def AXUIElementCreateApplication(self, pid): return f"app {pid}"

    def AXObserverAddNotification(self, observer, app, name, _none):
        self.log.append((observer, app, name))
        return self.add.pop(0)

    def AXObserverGetRunLoopSource(self, observer): return f"source of {observer}"


def macos(**how):
    services = Services(**how)
    loop = []
    quartz = types.SimpleNamespace(CFRunLoopGetCurrent=lambda: "loop", kCFRunLoopDefaultMode="mode",
                                   CFRunLoopAddSource=lambda *a: loop.append(("add", *a)),
                                   CFRunLoopRemoveSource=lambda *a: loop.append(("remove", *a)))
    return MacObservers(services, quartz, lambda fn: fn), services, loop


def test_an_observer_is_put_on_the_run_loop_and_taken_off():
    observers, services, loop = macos(add=(-25207, 0))          # an app need not know every notification
    heard = []
    handle = observers.start(8, ("A", "B"), lambda *said: heard.append(said))
    assert services.log == [("observer 8", "app 8", "A"), ("observer 8", "app 8", "B")]
    services.said("observer 8", "element", "B", None)
    assert heard == [("element", "B")]
    observers.stop(handle)
    assert loop == [(act, "loop", "source of observer 8", "mode") for act in ("add", "remove")]


@pytest.mark.parametrize("how", [{"create": -25204}, {"add": (-1, -1)}])
def test_an_app_that_cannot_be_observed_has_none(how):
    observers, _services, loop = macos(**how)
    assert observers.start(8, ("A", "B"), lambda *said: None) is None and loop == []


def test_the_watcher_tells_it_of_every_change_and_who_is_in_front_from_the_start():
    import inspect

    from backend.ghost_hands import desktop_watcher
    source = inspect.getsource(desktop_watcher.main)
    for after in ("def activated_", "def terminated_", "def spaceChanged_", "def windowQuiet_", "observe(in_front)"):
        assert "ax.look(" in source.split(after)[1].split("        def ")[0], after
    assert "AppHelper.callAfter(ax.take, cmd)" in source


@pytest.mark.parametrize("listed, pids", [
    ([{"kCGWindowOwnerPID": 5, "kCGWindowLayer": 0}, {"kCGWindowOwnerPID": 6, "kCGWindowLayer": 25},
      {"kCGWindowOwnerPID": 7}, {"kCGWindowOwnerPID": 8, "kCGWindowLayer": 0}], {5, 8}), (None, set())])
def test_an_app_is_visible_by_an_ordinary_window_on_screen(monkeypatch, listed, pids):
    asked = []
    monkeypatch.setitem(sys.modules, "Quartz", types.SimpleNamespace(
        kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=16, kCGNullWindowID=0,
        CGWindowListCopyWindowInfo=lambda *how: asked.append(how) or listed))
    assert visible_pids() == pids and asked == [(17, 0)]


def test_an_observer_that_was_not_made_is_none_whatever_the_code():
    observers, services, loop = macos()
    services.AXObserverCreate = lambda *_a: (0, None)
    assert observers.start(8, ("A",), lambda *said: None) is None and loop == []
