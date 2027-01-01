"""The kernel's side of the Accessibility reader (backend.vision.sight_controls), with a stand-in for the watcher."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from backend.core import desktop_watch as dw
from backend.core import policy_file
from backend.core.screen_text import Egress, ScreenText, _opened
from backend.ghost_hands.ax_listener import Settings
from backend.vision import capture_scope
from backend.vision import sight_controls as sc

SAID = {"event": "ax_found", "pid": 7, "answer": "element", "role": "AXButton", "box": [1, 2, 3, 4],
        "label": "Save", "value": "secret words"}


class Worker:
    """What the kernel writes to the watcher; *alive* False: it is not running."""

    def __init__(self, up=True): self.sent, self.up, self.writer = [], up, self
    def alive(self): return self.up
    def write(self, line): self.sent.append(json.loads(line))
    async def drain(self): await asyncio.sleep(0)


class Reader:
    """Lines as the watcher's process writes them, then its end."""

    def __init__(self, *lines): self.lines = [json.dumps(line).encode() + b"\n" for line in lines] + [b""]
    async def readline(self): return self.lines.pop(0)


async def never_changes(changed): await asyncio.Event().wait()


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setattr(capture_scope, "may_be_seen", lambda: frozenset({"com.apple.finder", "com.1password.mac"}))
    monkeypatch.setattr(capture_scope, "permitted", lambda name, names: "password" not in name)
    monkeypatch.setattr(capture_scope, "follow_authorities", never_changes)
    watch, changed = dw.DesktopWatch(), []
    watch._worker = Worker()
    controls = sc.SightControls(watch, changed.append)
    return watch, controls, changed


async def asked(watch, controls, *said):
    """Ask of a place; the watcher answers *said*, with the question's number."""
    question = asyncio.ensure_future(controls.at(7, (1, 1, 2, 2)))
    while not watch._worker.sent or watch._worker.sent[-1]["cmd"] != "ax_find":
        await asyncio.sleep(0)
    number = watch._worker.sent[-1]["number"]
    await watch._read(Reader(*({**one, "number": number} for one in said)))
    return await question


def test_the_shipped_numbers_are_the_readers_and_protected_apps_are_left_out(desk):
    watch, controls, _changed = desk
    assert asyncio.run(controls.start()) is True
    [sent] = watch._worker.sent
    assert sent["cmd"] == "ax" and sent["scope"] == ["com.apple.finder"] and "answer_timeout_ms" not in sent["settings"]
    assert Settings.of(sent["settings"]).max_observed_apps == sent["settings"]["max_observed_apps"]


def test_a_place_is_answered_with_its_words_sealed(desk):
    watch, controls, _changed = desk

    async def run():
        await controls.start()
        return await asked(watch, controls, SAID)
    found = asyncio.run(run())
    assert (found.pid, found.answer, found.role, found.box) == (7, "element", "AXButton", (1, 2, 3, 4))
    assert _opened(found.label) == "Save" and found.value.egress is Egress.LOCAL_ONLY
    assert "secret" not in repr(found) and "Save" not in repr(found)
    assert watch._worker.sent[-1] == {"cmd": "ax_find", "pid": 7, "place": [1, 1, 2, 2], "number": 1} and not controls._asked


@pytest.mark.parametrize("answer", ["window", "withheld", "slow", "unobserved", "too_many"])
def test_why_there_is_none_is_told(desk, answer):
    watch, controls, _changed = desk

    async def run():
        await controls.start()
        return await asked(watch, controls, {"event": "ax_found", "pid": 7, "answer": answer})
    assert asyncio.run(run()) == sc.Control(7, answer)


def test_a_control_that_changed_is_told_and_wakes_none_of_the_desktops_subscribers(desk):
    watch, controls, changed = desk
    woken = []
    watch.subscribe(woken.append)

    async def run():
        await controls.start()
        await watch._read(Reader({**SAID, "event": "ax_changed", "name": "AXValueChanged"}))
        await controls.stop()
        await watch._read(Reader({**SAID, "event": "ax_changed", "name": "AXValueChanged"}))
    asyncio.run(run())
    assert [c.role for c in changed] == ["AXButton"] and woken == [] and watch.state is None


def test_what_cannot_be_read_is_not_known_and_its_words_are_not_logged(desk, caplog):
    watch, controls, changed = desk

    async def run():
        await controls.start()
        await watch._read(Reader({**SAID, "event": "ax_changed", "box": ["secret words"] * 4}))
        return await asked(watch, controls, {**SAID, "value": None})
    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(run()) is None
    assert changed == [] and "cannot be read" in caplog.text and "secret" not in caplog.text


def test_a_question_ends_when_nobody_answers_or_the_watcher_is_not_there(desk, monkeypatch):
    watch, controls, _changed = desk
    numbers = sc.settings()
    monkeypatch.setattr(sc, "settings", lambda: {**numbers, "answer_timeout_ms": 1})

    async def run():
        assert await controls.at(7, (0, 0, 1, 1)) is None and watch._worker.sent == []      # off: nobody is asked
        await controls.start()
        assert await controls.at(7, (0, 0, 1, 1)) is None
        watch._worker.up = False
        monkeypatch.setattr(sc, "settings", lambda: {**numbers, "answer_timeout_ms": 60000})
        assert await controls.start() is False
        assert await asyncio.wait_for(controls.at(7, (0, 0, 1, 1)), 5) is None
    asyncio.run(run())
    assert not controls._asked


@pytest.mark.parametrize("how", ["stop", "restart"])
def test_a_question_ends_when_it_is_turned_off_or_the_watcher_starts_anew(desk, how):
    watch, controls, _changed = desk

    async def run():
        await controls.start()
        question = asyncio.ensure_future(controls.at(7, (0, 0, 1, 1)))
        while watch._worker.sent[-1]["cmd"] != "ax_find":
            await asyncio.sleep(0)
        await (controls.stop() if how == "stop" else watch._rewatch())
        return await asyncio.wait_for(question, 0.5)
    assert asyncio.run(run()) is None
    assert watch._worker.sent[-1]["cmd"] == ("ax_off" if how == "stop" else "ax")


def test_started_twice_it_is_told_once_and_stopped_a_new_watcher_stays_off(desk):
    watch, controls, changed = desk

    async def run():
        await controls.start(); await controls.start()
        await watch._read(Reader({**SAID, "event": "ax_changed"}))
        await controls.stop()
        sent = len(watch._worker.sent)
        await watch._rewatch()
        return len(watch._worker.sent) - sent
    assert asyncio.run(run()) == 0 and len(changed) == 1


def test_a_refusal_is_said_and_a_follower_that_fails_stops_no_other(desk, caplog):
    watch, controls, _changed = desk

    async def run():
        watch.follow_reader(lambda said: 1 / 0, lambda: None)
        await controls.start()
        await watch._read(Reader({"event": "ax_refused", "error": "queue_places is missing or unusable"}))
    asyncio.run(run())
    assert "queue_places" in caplog.text and "ZeroDivisionError" in caplog.text


def test_the_whole_desktop_is_not_served(monkeypatch):
    monkeypatch.setattr(capture_scope, "may_be_seen", lambda: capture_scope.ANY_NAME)
    with pytest.raises(capture_scope.ScopeUnsettled):
        sc.scope()


@pytest.mark.parametrize("declared, why", [(None, "controls"), ({}, "answer_timeout_ms"), ({"answer_timeout_ms": 0}, "answer_timeout_ms"),
                                           ({"answer_timeout_ms": True}, "answer_timeout_ms")])
def test_a_policy_that_does_not_say_turns_nothing_on(desk, monkeypatch, declared, why):
    watch, controls, _changed = desk
    monkeypatch.setattr(policy_file, "section", lambda _name: {"controls": declared})
    with pytest.raises(RuntimeError, match=why):
        asyncio.run(controls.start())
    assert watch._worker.sent == []


def test_a_policy_that_cannot_be_read_leaves_it_off_and_the_new_watcher_running(desk, monkeypatch, caplog):
    watch, controls, _changed = desk

    def unsettled():
        raise capture_scope.ScopeUnsettled("the list is gone")

    async def run():
        await controls.start()
        monkeypatch.setattr(capture_scope, "may_be_seen", unsettled)
        sent = len(watch._worker.sent)
        await watch._rewatch()
        return watch._worker.sent[sent:]
    assert asyncio.run(run()) == [] and "ScopeUnsettled" in caplog.text


@pytest.fixture
def policy(desk, monkeypatch):
    """Change who may be seen as the files would tell it, and wait until the reader was told (or need not be)."""
    names = {"now": frozenset({"com.apple.finder"})}
    told = []

    async def follow(changed):
        told.append(changed)
        await asyncio.Event().wait()

    def may_be_seen():
        if names["now"] is None:
            raise capture_scope.ScopeUnsettled("the list is gone")
        return names["now"]
    monkeypatch.setattr(capture_scope, "follow_authorities", follow)
    monkeypatch.setattr(capture_scope, "may_be_seen", may_be_seen)

    async def becomes(*allowed, unreadable=False):
        names["now"] = None if unreadable else frozenset(allowed)
        while not told:
            await asyncio.sleep(0)
        told[-1]()
        for _ in range(5):
            await asyncio.sleep(0)
    return becomes


def test_an_app_no_longer_allowed_is_let_go_at_once_and_what_was_asked_ends(desk, policy):
    watch, controls, _changed = desk

    async def run():
        await controls.start()
        question = asyncio.ensure_future(controls.at(7, (0, 0, 1, 1)))
        await policy("com.apple.notes")
        assert await asyncio.wait_for(question, 0.5) is None
        await policy("com.apple.notes")                            # a file changed, what it says did not
        await controls.stop()
    asyncio.run(run())
    sent = watch._worker.sent
    assert [(s["cmd"], s.get("scope")) for s in sent if s["cmd"] != "ax_find"] == [
        ("ax", ["com.apple.finder"]), ("ax", ["com.apple.notes"]), ("ax_off", None)]
    assert not controls._keeping


def test_the_policy_file_is_read_again_before_it_is_asked(desk, policy, monkeypatch):
    _watch, controls, _changed = desk
    asked = []
    monkeypatch.setattr(policy_file, "refresh", lambda: asked.append("refresh"))
    real = controls._as_declared

    async def run():
        await controls.start()
        monkeypatch.setattr(controls, "_as_declared", lambda: asked.append("declared") or real())
        await policy("com.apple.notes")
    asyncio.run(run())
    assert asked == ["refresh", "declared"]


def test_while_the_policy_cannot_be_read_it_is_off_and_then_on_again(desk, policy):
    watch, controls, _changed = desk

    async def run():
        await controls.start()
        await policy(unreadable=True)
        assert await controls.at(7, (0, 0, 1, 1)) is None
        await policy("com.apple.finder")
    asyncio.run(run())
    assert [s["cmd"] for s in watch._worker.sent] == ["ax", "ax_off", "ax"]


def test_the_policy_files_are_followed_by_captures_own_watch():
    import inspect
    assert "follow_authorities(due.set" in inspect.getsource(capture_scope.ScopeKeeper)


def test_a_late_or_second_answer_and_other_words_are_let_pass(desk, caplog):
    watch, controls, changed = desk

    async def run():
        await controls.start()
        found = await asked(watch, controls, SAID, {**SAID, "answer": "slow"})
        await watch._read(Reader({**SAID, "number": 1}, {"event": "ax_on"}, {"event": "ax_slow", "pid": 7}))
        return found
    assert asyncio.run(run()).answer == "element" and changed == [] and caplog.text == ""


def test_a_new_watcher_is_told_the_same_and_watches_the_same_apps(desk):
    watch, controls, _changed = desk

    async def run():
        await controls.start()
        await watch.watch_app(42)
        await watch._rewatch()
    asyncio.run(run())
    on, watched, *again = watch._worker.sent
    assert watched == {"cmd": "watch_app", "pid": 42} and again == [watched, on]
