"""core.global_hotkey: combos parse strictly; the service binds, dispatches presses at once, says a
taken combo / a helper that cannot run / one that ends, and starts it again after K6's wait.

The helper is a fake (a StreamReader fed lines); sleeping is recorded, never waited.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, List

import pytest

from backend.core import global_hotkey as gh


# -- combos --------------------------------------------------------------------------------------

def test_a_combo_parses_every_spelling_to_one_name() -> None:
    combo = gh.parse(" Ctrl + Opt + Command + Escape ")
    assert combo == gh.Combo("escape", frozenset({"control", "option", "command"}))
    assert gh.parse("alt+shift+f19").modifiers == frozenset({"option", "shift"})
    assert str(gh.parse("cmd+ctrl+k")) == "command+control+k"


@pytest.mark.parametrize("text, why", [
    ("escape", "joined by"), ("ctrl+", "joined by"), ("+k", "joined by"),
    ("hyper+k", "not a modifier"), ("ctrl+control+k", "twice"),
    ("shift+k", "take the operator's typing"), ("ctrl+option+cmd+nosuchkey", "not a key"),
])
def test_a_combo_that_cannot_be_a_global_hotkey_is_refused_saying_why(text: str, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        gh.parse(text)


def test_the_mac_binding_is_the_carbon_key_code_and_mask() -> None:
    assert gh.mac_binding(gh.parse("ctrl+option+cmd+escape")) == [53, 4096 + 2048 + 256]
    assert gh.mac_binding(gh.parse("shift+cmd+5")) == [23, 512 + 256]
    assert gh.mac_binding(gh.parse("ctrl+f19")) == [80, 4096]


def test_only_macos_has_a_helper_yet() -> None:
    script, encode = gh.helper_for("darwin")
    assert script.endswith("macos_helper/sight_hotkeyd.py") and encode is gh.mac_binding
    assert gh.helper_for("win32") is None and gh.helper_for("linux") is None


# -- the service ---------------------------------------------------------------------------------

class Writer:
    def __init__(self) -> None:
        self.lines: List[dict] = []

    def write(self, data: bytes) -> None:
        self.lines.append(json.loads(data.decode()))

    async def drain(self) -> None:
        return None


class Worker:
    def __init__(self, lines: List[dict], *, end_of_output: bool = True) -> None:
        self.reader, self.writer = asyncio.StreamReader(), Writer()
        for line in lines:
            self.reader.feed_data((json.dumps(line) + "\n").encode())
        if end_of_output:
            self.reader.feed_eof()


class World:
    """The service's seams: helpers it starts (scripted), ends, waits (recorded) and says."""

    def __init__(self, *sessions: Worker) -> None:
        self.sessions, self.started, self.ended = list(sessions), [], []
        self.waits: List[float] = []
        self.said: List[BaseException] = []
        self.pressed: List[str] = []
        self.idle = asyncio.Event()

    async def start(self, script: str) -> Worker:
        self.started.append(script)
        if not self.sessions:
            self.idle.set()
            await asyncio.Event().wait()             # no more helpers: hold until cancelled
        return self.sessions.pop(0)

    async def end(self, worker: Worker) -> None:
        self.ended.append(worker)

    async def sleep(self, delay: float) -> None:
        self.waits.append(delay)

    def say(self, exc: BaseException) -> float:
        self.said.append(exc)
        return 7.5

    def action(self, name: str):
        async def run() -> None:
            self.pressed.append(name)
        return run

    def service(self, combos: Any = None, platform: str = "darwin", **actions: Any) -> gh.HotkeyService:
        """The service on the macOS helper (the one there is yet, whatever OS runs the test), each
        action recorded unless *actions* names its own."""
        combos = combos or {"stop_looking": "ctrl+option+cmd+escape", "look_again": "ctrl+option+cmd+return"}
        actions = {n: actions.get(n) or self.action(n) for n in ("stop_looking", "look_again")}
        return gh.HotkeyService(actions, combos,
                                start=self.start, end=self.end, sleep=self.sleep, said=self.say, platform=platform)


async def _until_idle(world: World, service: gh.HotkeyService) -> None:
    await world.idle.wait()
    await asyncio.sleep(0)                           # let the last action task run
    await service.stop()


async def test_the_bindings_are_sent_and_each_press_runs_its_action() -> None:
    helper = Worker([{"event": "bound", "name": "stop_looking"}, {"event": "bound", "name": "look_again"},
                     {"event": "ready"}, {"event": "pressed", "name": "stop_looking"},
                     {"event": "pressed", "name": "look_again"}, {"event": "pressed", "name": "unknown"}],
                    end_of_output=False)
    world = World(helper)
    service = world.service()
    assert service.start()
    await asyncio.wait_for(service.ready.wait(), 5)
    for _ in range(3):
        await asyncio.sleep(0)
    assert helper.writer.lines == [{"bind": {"stop_looking": [53, 6400], "look_again": [36, 6400]}}]
    assert world.pressed == ["stop_looking", "look_again"] and service.presses == 2
    assert service.status()["bound"] == {"stop_looking": True, "look_again": True}
    await service.stop()
    assert world.ended == [helper] and world.said == []


async def test_a_taken_combo_is_said_and_the_other_still_works() -> None:
    world = World(Worker([{"event": "taken", "name": "stop_looking", "status": -9878},
                          {"event": "bound", "name": "look_again"}, {"event": "ready"},
                          {"event": "pressed", "name": "look_again"}], end_of_output=False))
    service = world.service()
    service.start()
    await asyncio.wait_for(service.ready.wait(), 5)
    await asyncio.sleep(0)
    assert [type(e) for e in world.said] == [gh.HotkeyTaken]
    assert "held by another app" in str(world.said[0]) and "-9878" in str(world.said[0])
    assert service.bound == {"stop_looking": False, "look_again": True} and world.pressed == ["look_again"]
    await service.stop()


async def test_a_helper_that_ends_is_said_and_started_again_after_k6s_wait() -> None:
    first = Worker([{"event": "bound", "name": "stop_looking"}, {"event": "ready"}])   # then it exits
    second = Worker([{"event": "ready"}, {"event": "pressed", "name": "stop_looking"}])
    world = World(first, second)
    service = world.service()
    service.start()
    await _until_idle(world, service)
    assert len(world.started) == 3 and world.ended == [first, second]
    assert world.waits == [7.5, 7.5] and service.restarts == 2
    assert all("ended" in str(e) for e in world.said) and world.pressed == ["stop_looking"]
    assert not service.ready.is_set() and service.bound == {}


async def test_a_helper_that_cannot_run_is_said_with_its_reason() -> None:
    world = World(Worker([{"event": "unavailable", "error": "ImportError: no AppKit"}]))
    service = world.service()
    service.start()
    await _until_idle(world, service)
    assert "cannot run: ImportError: no AppKit" in str(world.said[0]) and world.waits[0] == 7.5


async def test_a_helper_that_fails_to_start_is_said_and_tried_again() -> None:
    world = World()
    attempts = []

    async def broken(script: str) -> Worker:
        attempts.append(script)
        if len(attempts) == 1:
            raise OSError("no python")
        return await World.start(world, script)
    service = world.service()
    service._start = broken
    service.start()
    await _until_idle(world, service)
    assert "the hotkey helper failed: no python" in str(world.said[0]) and len(attempts) == 2


async def test_garbage_lines_are_ignored() -> None:
    helper = Worker([], end_of_output=False)
    helper.reader.feed_data(b"not json\n" + (json.dumps({"event": "ready"}) + "\n").encode())
    world = World(helper)
    service = world.service()
    service.start()
    await asyncio.wait_for(service.ready.wait(), 5)
    await service.stop()


async def test_an_os_without_a_helper_is_said_once_and_nothing_starts() -> None:
    world = World()
    service = world.service(platform="win32")
    assert service.start() is False
    assert world.started == [] and "no global hotkey on win32 yet" in str(world.said[0])


async def test_a_combo_that_does_not_parse_is_said_and_the_rest_are_bound(monkeypatch) -> None:
    said: List[BaseException] = []
    monkeypatch.setattr(gh, "_said", lambda exc: said.append(exc) or 0.0)
    found = gh.bindings({"stop_looking": "ctrl+option+cmd+escape", "look_again": "shift+k", "absent": None},
                        gh.mac_binding)
    assert found == {"stop_looking": [53, 6400]}
    assert len(said) == 1 and "look_again hotkey is not registered" in str(said[0])


async def test_nothing_that_parses_means_nothing_starts(monkeypatch) -> None:
    monkeypatch.setattr(gh, "_said", lambda exc: 0.0)
    world = World()
    service = world.service(combos={"stop_looking": "k"})
    assert service.start() is False and world.started == []


async def test_an_action_that_fails_is_logged_and_the_next_press_still_runs(caplog) -> None:
    helper = Worker([{"event": "ready"}, {"event": "pressed", "name": "stop_looking"},
                     {"event": "pressed", "name": "look_again"}], end_of_output=False)
    world = World(helper)

    async def broken() -> None:
        raise RuntimeError("revoke broke")
    service = world.service({"stop_looking": "ctrl+cmd+k", "look_again": "ctrl+cmd+j"}, stop_looking=broken)
    service.start()
    await asyncio.wait_for(service.ready.wait(), 5)
    for _ in range(4):
        await asyncio.sleep(0)
    assert world.pressed == ["look_again"]
    assert any("the action failed: revoke broke" in r.getMessage() for r in caplog.records)
    await service.stop()


def test_said_reaches_k6_and_the_hud_and_returns_k6s_wait(monkeypatch) -> None:
    from backend.core import recurring_failure
    from backend.hud import ipc_server
    hud, k6 = [], []
    monkeypatch.setattr(ipc_server, "publish", lambda kind, data: hud.append((kind, data)) or 1)
    monkeypatch.setattr(recurring_failure, "note", lambda exc, site: k6.append((str(exc), site)) or 4.0)
    assert gh._said(gh.HotkeyTaken("held")) == 4.0
    assert hud == [("sight_hotkey_unavailable", {"error": "held", "site": gh.SITE})]
    assert k6 == [("held", gh.SITE)]


def test_said_without_k6_waits_nothing(monkeypatch) -> None:
    from backend.core import recurring_failure

    def gone(exc, site):
        raise RuntimeError("no K6")
    monkeypatch.setattr(recurring_failure, "note", gone)
    assert gh._said(gh.HotkeyUnavailable("x")) == 0.0


# -- the kernel's boot and shutdown ----------------------------------------------------------------

class Kept:
    """HotkeyService as the boot makes it: what it was given, whether it started, whether it stopped."""
    made: List["Kept"] = []

    def __init__(self, actions: Any, combos: Any) -> None:
        self.actions, self.combos, self.stopped = actions, combos, False
        Kept.made.append(self)

    def start(self) -> bool:
        return Kept.starts

    async def stop(self) -> None:
        self.stopped = True


@pytest.fixture
def boot(monkeypatch):
    from backend.core import stop_looking
    Kept.made, Kept.starts = [], True
    calls: List[tuple] = []

    async def stop_(*, source: str, reason: str = "stop_looking") -> None:
        calls.append(("stop", source))

    async def again(*, source: str) -> bool:
        calls.append(("again", source))
        return True
    found = stop_looking.Settings("ctrl+cmd+k", "ctrl+cmd+j", "Stopped.", "Again.", "a.jsonl")
    monkeypatch.setattr(stop_looking, "settings", lambda given=None: found)
    monkeypatch.setattr(stop_looking, "stop_looking", stop_)
    monkeypatch.setattr(stop_looking, "look_again", again)
    monkeypatch.setattr(gh, "HotkeyService", Kept)
    monkeypatch.setattr(gh, "_SERVICE", None)
    yield calls


async def test_boot_binds_each_policy_combo_to_its_own_action_and_shutdown_stops_it(boot) -> None:
    kept = await gh.supervisor_boot()
    assert kept is Kept.made[0] and gh._SERVICE is kept
    assert kept.combos == {"stop_looking": "ctrl+cmd+k", "look_again": "ctrl+cmd+j"}
    await kept.actions["stop_looking"]()
    await kept.actions["look_again"]()
    assert boot == [("stop", "hotkey"), ("again", "hotkey")]
    await gh.supervisor_shutdown()
    assert kept.stopped and gh._SERVICE is None
    await gh.supervisor_shutdown()                 # twice is nothing


async def test_boot_keeps_nothing_when_the_service_cannot_start(boot) -> None:
    Kept.starts = False
    assert await gh.supervisor_boot() is None and gh._SERVICE is None


async def test_boot_without_settings_is_said_and_keeps_nothing(boot, monkeypatch) -> None:
    from backend.core import stop_looking
    said: List[BaseException] = []

    def missing(given=None):
        raise ValueError("sight.stop_looking is not declared")
    monkeypatch.setattr(stop_looking, "settings", missing)
    monkeypatch.setattr(gh, "_said", lambda exc: said.append(exc) or 0.0)
    assert await gh.supervisor_boot() is None and Kept.made == []
    assert "no stop-looking hotkey: sight.stop_looking is not declared" in str(said[0])
