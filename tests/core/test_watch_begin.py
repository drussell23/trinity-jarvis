"""One way a watch begins: ghost_watch.begin, after the visual monitor agent (Ferrari PR2-8).

"watch X for Y" -- by voice, as a planned step (the ``watch`` route) or from
J-Prime (START_SURVEILLANCE) -- asks ``ghost_watch.begin``. When JARVIS's own
display is not attached it is attached first, the one way
(``phantom_hardware_manager.ensure_ghost_display``), and only then is the
watch started; a limit is held to the policy's ceiling for one watch
(``ghost_watch.max_s``). How it ended is one of ``ghost_watch.BEGUN``.

Nothing here attaches a display or starts a real watch: the display, the
attach and ``start`` are stood in.
"""
from __future__ import annotations

import asyncio
import math
import types
from typing import Any, Dict, List

import pytest

from backend.core import agent_bindings as ab
from backend.core import ghost_geometry
from backend.core import ghost_watch as gw
from backend.core import ghost_watch_ladder as ladder

GEOMETRY = object()


class World:
    """The display (there or not), what the attach answers, and the watches started."""

    def __init__(self, monkeypatch, *, display: bool, attach: Any = (True, None), attach_brings: bool = True,
                 ceiling: float = 3600.0, start_raises: Any = None):
        self.display, self.attaches, self.started = display, 0, []
        self.attach, self.attach_brings = attach, attach_brings

        async def current(*a, **k):
            return GEOMETRY if self.display else None
        monkeypatch.setattr(ghost_geometry, "current", current)

        async def ensure_ghost_display():
            self.attaches += 1
            if isinstance(self.attach, BaseException):
                raise self.attach
            if self.attach[0] and self.attach_brings:
                self.display = True
            return self.attach
        from backend.system import phantom_hardware_manager as phm
        monkeypatch.setattr(phm, "ensure_ghost_display", ensure_ghost_display)

        real = ladder.settings()
        monkeypatch.setattr(ladder, "settings", lambda: types.SimpleNamespace(**{**vars(real), "max_s": ceiling})
                            if not isinstance(ceiling, BaseException) else (_ for _ in ()).throw(ceiling))

        def start(app, condition, **options):
            if start_raises is not None:
                raise start_raises
            self.started.append((app, condition, options))
            return gw.RunningWatch(app, condition, None, asyncio.Event(), gw.WatchStatus())
        monkeypatch.setattr(gw, "start", start)


def _begin(*a, **k):
    return asyncio.run(gw.begin(*a, **k))


# ------------------------------------------------------------------ the one path
def test_with_jarviss_display_there_the_watch_starts_at_once_and_nothing_is_attached(monkeypatch):
    world = World(monkeypatch, display=True)
    begun = _begin("Terminal", "done")
    assert begun.ok and begun.ended == gw.WATCHING and world.attaches == 0
    assert world.started == [("Terminal", "done", {"all_windows": False, "announce": False, "max_s": 3600.0})]
    assert begun.said == "Watching Terminal on my display for done. I'll tell you when I see it."
    assert begun.max_s == 3600.0 and begun.watch is not None


def test_without_it_the_display_is_attached_first_then_the_watch_starts(monkeypatch):
    world = World(monkeypatch, display=False)
    begun = _begin("Chrome", "Download complete", all_windows=True)
    assert begun.ok and world.attaches == 1
    assert world.started[0][2]["all_windows"] is True
    assert begun.said.startswith("Watching all Chrome windows on my display for Download complete.")


@pytest.mark.parametrize("attach, brings, why", [
    ((False, "BetterDisplay is not running"), False, "BetterDisplay is not running"),
    ((False, None), False, "it did not register"),
    ((True, None), False, "it did not register"),          # said ready, and still not there: not trusted
    (RuntimeError("boom"), False, "RuntimeError: boom"),
])
def test_a_display_that_cannot_be_had_is_said_and_no_watch_starts(monkeypatch, caplog, attach, brings, why):
    world = World(monkeypatch, display=False, attach=attach, attach_brings=brings)
    with caplog.at_level("WARNING"):
        begun = _begin("Terminal", "done")
    assert begun.ended == gw.FAILED and not begun.ok and world.started == []
    assert begun.said == f"I can't watch Terminal right now: my own display isn't there and I couldn't bring it up ({why})."
    assert "could not be attached" in caplog.text


@pytest.mark.parametrize("app, condition", [("", "done"), ("Terminal", ""), ("  ", "x"), (None, "x")])
def test_nothing_to_watch_is_refused_before_anything_is_asked(monkeypatch, app, condition):
    world = World(monkeypatch, display=False)
    begun = _begin(app, condition)
    assert begun.ended == gw.REFUSED and world.attaches == 0 and world.started == []
    assert begun.said == "I need the app and what to watch for."


def test_an_unreadable_watch_policy_fails_before_anything_is_attached(monkeypatch):
    world = World(monkeypatch, display=False, ceiling=ladder.WatchPolicyUnreadable("no max_s"))
    begun = _begin("Terminal", "done")
    assert begun.ended == gw.FAILED and world.attaches == 0 and world.started == []
    assert begun.said == "I can't watch Terminal: how to watch is not in my policy (no max_s)."


def test_a_watch_that_cannot_start_is_said_and_never_raised(monkeypatch, caplog):
    World(monkeypatch, display=True, start_raises=ValueError("x"))
    with caplog.at_level("WARNING"):
        begun = _begin("Terminal", "done")
    assert begun.ended == gw.FAILED and begun.said == "I couldn't start watching Terminal: ValueError."
    assert "not begun" in caplog.text and begun.max_s == 3600.0


def test_how_a_watch_began_is_one_of_the_named_endings():
    assert gw.BEGUN == (gw.WATCHING, gw.REFUSED, gw.FAILED)
    assert gw.Begun(gw.WATCHING, "").ok and not gw.Begun(gw.FAILED, "").ok and not gw.Begun(gw.REFUSED, "").ok


# ------------------------------------------------------------------ the limit: the policy's, for one watch
@pytest.mark.parametrize("asked, runs, held", [
    (None, 3600.0, False), (90, 90.0, False), ("120", 120.0, False), (3600, 3600.0, False),
    (7200, 3600.0, True), (0, 3600.0, False), (-5, 3600.0, False), ("soon", 3600.0, False),
    (math.inf, 3600.0, False), (math.nan, 3600.0, False), ([], 3600.0, False),
])
def test_a_limit_is_the_asked_one_within_the_policys_ceiling(asked, runs, held):
    assert gw._time_limit(asked, 3600.0) == (runs, held)


def test_a_limit_held_to_the_ceiling_is_said(monkeypatch):
    world = World(monkeypatch, display=True, ceiling=1800.0)
    begun = _begin("Terminal", "done", max_s=7200)
    assert world.started[0][2]["max_s"] == 1800.0 and begun.max_s == 1800.0
    assert begun.said == ("Watching Terminal on my display for done. I'll watch for at most 30 minutes, "
                          "my limit for one watch. I'll tell you when I see it.")
    assert "at most" not in _begin("Terminal", "done", max_s=60).said


@pytest.mark.parametrize("seconds, said", [
    (0, "0 seconds"), (1, "1 second"), (1.4, "1 second"), (1.5, "2 seconds"), (59.4, "59 seconds"),
    (60, "1 minute"), (89, "1 minute"), (90, "2 minutes"), (150, "3 minutes"), (3599, "1 hour"),
    (3600, "1 hour"), (3660, "1 hour and 1 minute"), (7320, "2 hours and 2 minutes"), (-3, "0 seconds"),
])
def test_a_duration_is_said_as_a_person_says_it(seconds, said):
    assert gw._spoken_duration(seconds) == said


# ------------------------------------------------------------------ who asks: the planned step, J-Prime
def test_the_retired_agents_labels_mean_the_watch_and_vision_means_looking():
    for label in ("watch_and_alert", "watch_multiple", "visual_monitor"):
        assert ab.route_for_capability(label) == "watch", label
        assert ab.resolve_action(label).contract.name == "watch_and_alert", label
    assert ab.route_for_capability("vision") == "look"
    assert ab.resolve_action("vision").contract.name == "look_at_screen"
    assert "visual_monitor_agent" not in ab.get_agent_bindings()


def test_the_watch_steps_contract_names_the_endings_begin_has():
    from backend.core import action_contract as acm
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    contract = acm.declared_actions(RuntimeTaskOrchestrator)["watch_and_alert"]
    assert " | ".join(gw.BEGUN) in contract.returns
    assert set(contract.requires) == {"app_name", "watch_for"}
    assert set(contract.optional) == {"all_windows", "max_seconds"}


def test_a_watch_that_began_goes_on_working_and_backs_a_promise():
    """The watch is the one step that keeps working after it returns: success
    means ``begin`` left a watch running (``Begun.ok`` is WATCHING only)."""
    from backend.core import action_contract as acm
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    declared = acm.declared_actions(RuntimeTaskOrchestrator)
    assert declared["watch_and_alert"].continues is True
    assert declared["look_at_screen"].continues is False
    assert RuntimeTaskOrchestrator._continues("watch_and_alert") is True
    assert RuntimeTaskOrchestrator._continues("visual_monitor") is True
    assert RuntimeTaskOrchestrator._continues("look_at_screen") is False
    assert [gw.Begun(ended, "").ok for ended in gw.BEGUN] == [True, False, False]


@pytest.mark.parametrize("args, expect", [
    ({"app_name": "Terminal", "watch_for": "done", "all_windows": True, "max_seconds": 120},
     ("Terminal", "done", True, 120)),
    ({"app_name": " Notes ", "watch_for": " saved ", "all_windows": "yes"}, ("Notes", "saved", False, None)),
    ({"watch_for": "x"}, ("", "x", False, None)),
])
def test_a_planned_watch_step_asks_begin_and_reports_how_it_began(monkeypatch, args, expect):
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    asked: List[tuple] = []

    async def begin(app, condition, **kw):
        asked.append((app, condition, kw["all_windows"], kw["max_s"]))
        return gw.Begun(gw.WATCHING, "Watching.", 120.0)
    monkeypatch.setattr(gw, "begin", begin)
    rto = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)
    out = asyncio.run(rto._dispatch_to_watch("g", {"args": args}))
    assert asked == [expect]
    assert out == {"success": True, "result": "Watching.", "app": expect[0], "ended": gw.WATCHING, "max_seconds": 120.0}


def test_a_planned_watch_step_names_its_app_from_the_step_when_args_do_not(monkeypatch):
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator

    async def begin(app, condition, **kw):
        return gw.Begun(gw.FAILED, f"no {app}")
    monkeypatch.setattr(gw, "begin", begin)
    rto = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)
    out = asyncio.run(rto._dispatch_to_watch("g", {"args": "junk", "target_app": "Safari"}))
    assert out["success"] is False and out["ended"] == gw.FAILED and out["result"] == "no Safari"


def _trinity(monkeypatch):
    from backend.system import trinity_handlers as th
    sent: Dict[str, List[str]] = {"ack": [], "nack": []}

    async def ack(command, message=""):
        sent["ack"].append(message)

    async def nack(command, error):
        sent["nack"].append(error)
    monkeypatch.setattr(th, "_send_ack", ack)
    monkeypatch.setattr(th, "_send_nack", nack)
    return th, sent


@pytest.mark.parametrize("ended, channel", [(gw.WATCHING, "ack"), (gw.FAILED, "nack"), (gw.REFUSED, "nack")])
def test_jprimes_start_surveillance_asks_begin_and_answers_with_what_it_said(monkeypatch, ended, channel):
    th, sent = _trinity(monkeypatch)
    asked = []

    async def begin(app, condition, **kw):
        asked.append((app, condition, kw))
        return gw.Begun(ended, "said")
    monkeypatch.setattr(gw, "begin", begin)
    command = types.SimpleNamespace(payload={"app_name": "Terminal", "trigger_text": "done", "all_spaces": True,
                                             "max_duration": 60})
    asyncio.run(th.handle_start_surveillance(command))
    assert asked == [("Terminal", "done", {"all_windows": True, "max_s": 60})]
    assert sent[channel] == ["said"] and sent["nack" if channel == "ack" else "ack"] == []


def test_jprimes_start_surveillance_watches_all_windows_only_when_told_so(monkeypatch):
    th, _sent = _trinity(monkeypatch)
    asked = []

    async def begin(app, condition, **kw):
        asked.append(kw["all_windows"])
        return gw.Begun(gw.WATCHING, "said")
    monkeypatch.setattr(gw, "begin", begin)
    for payload in ({"app_name": "a", "trigger_text": "b"}, {"app_name": "a", "trigger_text": "b", "all_spaces": "yes"}):
        asyncio.run(th.handle_start_surveillance(types.SimpleNamespace(payload=payload)))
    assert asked == [False, False]


@pytest.mark.parametrize("named, stopped, said", [
    ("Terminal", ["Terminal"], "Stopped watching Terminal"),
    (None, ["Terminal", "Chrome"], "Stopped watching Terminal, Chrome"),
    ("", [], "No watch was running"),
])
def test_jprimes_stop_surveillance_stops_the_named_watch_or_all(monkeypatch, named, stopped, said):
    th, sent = _trinity(monkeypatch)
    asked = []
    monkeypatch.setattr(gw, "stop_watching", lambda app=None: asked.append(app) or stopped)
    asyncio.run(th.handle_stop_surveillance(types.SimpleNamespace(payload={"app_name": named})))
    assert asked == [named or None] and sent["ack"] == [said]


def test_a_screen_command_reaches_no_legacy_agent_through_the_facade():
    from backend.core_contexts import facade
    assert "VisualMonitor" not in " ".join(facade._LEGACY_AGENT_MAP.values())
    for command in ("take a screenshot", "what's on my screen", "monitor the build"):
        assert facade._classify_to_legacy_agent(command) is None, command
